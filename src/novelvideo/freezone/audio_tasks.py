"""DC-Media optional audio task profile. Never dispatch to a speech endpoint."""

from __future__ import annotations

import asyncio
import math
import re
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import httpx
from httpx import AsyncClient
from pydantic import BaseModel, ConfigDict, Field

from novelvideo.audio.voice_design_service import download_public_media
from novelvideo.config import get_newapi_runtime_credentials
from novelvideo.egress_context import TrustedEgressContext
from novelvideo.ports.egress_operations import HandleKind, OperationSpec, canonical_request_digest
from novelvideo.freezone.audio_node import resolve_user_audio_voice
from novelvideo.freezone.library_files import library_file_scope
from novelvideo.freezone.paths import outputs_dir, resolve_static_url_to_path
from novelvideo.freezone.reference_validation import _ffprobe
from novelvideo.seedance2_i2v.voice_clone import relay_audio_task_reference
from novelvideo.shared.runtime_env import is_ce_effective

Operation = Literal["video", "dubbing", "separation"]
LANGUAGES = "zh en ja ko de fr pt-BR th id vi ms fil it ru nl pl tr sv es-ES es-MX ar pt-PT fi da no cs hu el ro hi".split()
TASK_TYPE = "freezone_audio_creation"
FEATURE_KEYS = {
    "video": "freezone.video_voiceover",
    "dubbing": "freezone.video_dubbing",
    "separation": "freezone.audio_stem_separation",
}
SAFE_ID = re.compile(r"[a-zA-Z0-9_-]{1,128}")


class AudioTaskQuoteInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    operation: Operation
    model_id: str = Field(min_length=1, max_length=128)
    source_url: str = Field(min_length=1, max_length=2048)


class AudioTaskInput(AudioTaskQuoteInput):
    input: str = Field(default="", max_length=4096)
    target_language: str = Field(default="", max_length=10)
    voice_url: str = Field(default="", max_length=2048)
    account_voice_id: str = Field(default="", max_length=128)

    def validate_inputs(self):
        if self.account_voice_id and (self.voice_url or self.operation != "video"):
            raise ValueError("Choose only one reference voice, for video scoring only")
        if self.operation == "dubbing":
            if self.input or self.voice_url or self.target_language not in LANGUAGES:
                raise ValueError(
                    "Dubbing requires only a video and supported target language"
                )
        elif (
            not self.input
            or self.target_language
            or (self.voice_url and self.operation != "video")
        ):
            raise ValueError(
                "Provide a script or separation instruction and compatible references"
            )


def audio_task_models(entries, *, local: bool, operation: Operation):
    return [
        {
            "id": str(entry["id"]),
            "catalog_id": str(entry.get("catalogId") or entry.get("catalog_id") or entry["id"]),
            "label": entry.get("label") or entry["id"],
            "model": entry["id"]
            if local
            else (entry.get("gatewayModel") or entry["id"]),
        }
        for entry in entries
        if entry.get("id")
        and entry.get("enabled") is not False
        and (entry.get("request") or {}).get("endpoint") == "audio/tasks"
        and operation in (entry.get("audioTaskOperations") or [])
    ]


def inspect_source(root: Path, url: str, media: str, voice: bool = False):
    path = resolve_static_url_to_path(url, root)
    return inspect_media_path(path, media, voice)


def inspect_media_path(path: Path, media: str, voice: bool):
    path, limit, _ = _inspect_media(path, media, voice)
    return path, limit


def _inspect_media(path: Path, media: str, voice: bool):
    video = media == "video"
    max_bytes = 200 * 1024**2 if video else (15 if voice else 90) * 1_000_000
    allowed = {"mp4", "mov"} if video else {"wav", "mp3"}
    if (
        path.suffix.lower()[1:] not in allowed
        or not path.is_file()
        or not 0 < path.stat().st_size <= max_bytes
    ):
        raise ValueError("Invalid input media file or size")
    info = _ffprobe(path)
    fmt = info["format"]
    stream = next((s for s in info["streams"] if s.get("codec_type") == media), {})
    duration = float(fmt.get("duration") or 0)
    if (
        not stream
        or not allowed.intersection(fmt["format_name"].split(","))
        or not (4 if video else 2) <= duration <= (30 if voice else 360)
    ):
        raise ValueError("Invalid input media format or duration")
    if video:
        w, h = stream["width"], stream["height"]
        prefix = f"视频未提交：输入尺寸为 {w} × {h}。"
        if not (300 <= w <= 6000 and 300 <= h <= 6000):
            raise ValueError(prefix + "宽和高均须在 300–6000 像素之间，请调整后重试。")
        if not 0.4 <= w / h <= 2.5:
            raise ValueError(prefix + "宽高比须在 2:5 到 5:2 之间，请裁剪或补边后重试。")
        pixels = w * h
        min_pixels, max_pixels = 407_696, 2_086_876
        if not min_pixels <= pixels <= max_pixels:
            limit = f"低于下限 {min_pixels:,}" if pixels < min_pixels else f"超过上限 {max_pixels:,}"
            # A 720px short edge fits the pixel budget for every supported aspect ratio.
            short = min(w, h)
            sw, sh = 2 * (360 * w // short), 2 * (360 * h // short)
            raise ValueError(
                prefix + f"总像素 {pixels:,}，{limit}。"
                f"建议按原比例导出为 {sw} × {sh} 后重试。"
            )
    return path, max_bytes, math.ceil(duration)


def audio_task_billing(root: Path, request: AudioTaskQuoteInput, choice: dict) -> dict:
    # Never trust a browser duration or the model's display name for pricing.
    with library_file_scope():
        _, _, seconds = _inspect_media(
            resolve_static_url_to_path(request.source_url, root),
            "audio" if request.operation == "separation" else "video",
            False,
        )
    return {
        "feature_key": FEATURE_KEYS[request.operation],
        "catalog_id": choice["catalog_id"],
        "pricing_kind": "audio",
        "pricing_model": choice["model"],
        "pricing_params": {},
        "pricing_metrics": {
            "duration_seconds": seconds,
            "call_count": 1,
            "item_count": 1,
        },
    }


async def dispatch(client, base, key, body, job_id, receipt: Path, *, on_submit=None):
    headers = {"Authorization": f"Bearer {key}"}
    endpoint = base.rstrip("/") + "/audio/tasks"
    if receipt.is_file():
        task_id = receipt.read_text().strip()
    else:

        async def submit():
            response = await client.post(
                endpoint, headers={**headers, "Idempotency-Key": job_id}, json=body
            )
            if response.status_code in (404, 405, 501):
                raise ValueError(
                    "当前虾驿未提供 DC-Media 异步音频任务接口（audio/tasks）。"
                )
            response.raise_for_status()
            value = response.json().get("id")
            if not isinstance(value, str) or not SAFE_ID.fullmatch(value):
                raise ValueError("Invalid audio task receipt")
            temp = receipt.with_suffix(".tmp")
            temp.write_text(value)
            temp.replace(receipt)
            return value

        task_id = await on_submit(submit) if on_submit else await submit()
    if not SAFE_ID.fullmatch(task_id):
        raise ValueError("Invalid audio task receipt")
    async with asyncio.timeout(1200):
        while True:
            try:
                response = await client.get(f"{endpoint}/{task_id}", headers=headers)
            except httpx.TransportError:
                # Lost polls are safe to repeat; submitting another task is not.
                await asyncio.sleep(4)
                continue
            if response.status_code in (429, 502, 503, 504):
                await asyncio.sleep(4)
                continue
            response.raise_for_status()
            result = response.json()
            if result.get("id") != task_id:
                raise ValueError("Mismatched audio task receipt")
            status = result.get("status")
            if status == "succeeded":
                return result.get("results")
            if status not in ("queued", "running"):
                raise ValueError(f"Audio task not completed: {status}")
            await asyncio.sleep(3)


async def run_audio_task(ctx, payload, *, context=None):
    from novelvideo.generators.tts_generator import (
        _trusted_admission,
        resolve_audio_gateway_credential,
    )
    from novelvideo.ports import get_egress_operation_port, get_model_credentials

    if context is not None and (
        type(context) is not TrustedEgressContext
        or context.project_id != ctx.project_id
        or context.requester_user_id != ctx.requester_user_id
        or context.task_type != TASK_TYPE
    ):
        raise ValueError("Invalid audio task identity")
    org = context if context is not None and context.is_organization else None
    if (
        ctx.owner_type == "organization"
        and (not org or org.billing_principal.id != ctx.owner_id)
        or not is_ce_effective()
        and context is None
    ):
        raise ValueError("Audio task requires verified project identity")
    request = AudioTaskInput.model_validate(payload["request"])
    request.validate_inputs()
    job_id = str(payload["job_id"])
    if not SAFE_ID.fullmatch(job_id):
        raise ValueError("Invalid job ID")
    if org:
        credential = await resolve_audio_gateway_credential(org)
        key, base = credential.api_key, credential.base_url
    elif not is_ce_effective():
        credential = await get_model_credentials().resolve(_trusted_admission(context))
        if credential.reference != context.credential:
            raise ValueError("Audio task gateway credential mismatch")
        key, base = credential.api_key, credential.base_url
    else:
        key, base = get_newapi_runtime_credentials()
    if not key or not base:
        raise ValueError("Model gateway is not configured")
    root = Path(ctx.output_dir)
    private = Path(ctx.state_dir) / "audio-task-receipts"
    if org:
        private /= canonical_request_digest(
            [
                org.billing_principal.id,
                org.credential.credential_id,
                org.credential.key_version,
                org.root_task_id,
            ]
        )
    private.mkdir(parents=True, exist_ok=True)
    receipt = private / job_id
    body = {"model": payload["gateway_model"], "operation": request.operation}
    if request.input:
        body["input"] = request.input
    if request.target_language:
        body["target_language"] = request.target_language
    if not receipt.exists():
        from novelvideo.storage.media_preflight import require_ce_media_storage

        await require_ce_media_storage()
        media = "audio" if request.operation == "separation" else "video"
        sources = [(media, request.source_url, False)]
        if request.voice_url:
            sources.append(("audio", request.voice_url, True))
        with library_file_scope():
            refs = [
                (kind, *await asyncio.to_thread(inspect_source, root, url, kind, voice))
                for kind, url, voice in sources
            ]
            if request.account_voice_id:
                if not ctx.requester_username:
                    raise ValueError("Account voice requires an authenticated user")
                # Resolve the opaque ID in the caller's own library, never a client path.
                saved = await asyncio.to_thread(
                    resolve_user_audio_voice,
                    ctx.requester_username,
                    request.account_voice_id,
                )
                refs.append(
                    (
                        "audio",
                        *await asyncio.to_thread(
                            inspect_media_path, saved.audio_path, "audio", True
                        ),
                    )
                )
            body["references"] = [
                {
                    "type": kind,
                    "url": await relay_audio_task_reference(
                        path, object_id=job_id, max_bytes=limit, context=org
                    ),
                }
                for kind, path, limit in refs
            ]

    async def submit_for_org(submit):
        port = get_egress_operation_port()
        claim = await port.claim(
            spec=OperationSpec(
                organization_id=org.billing_principal.id,
                project_id=org.project_id,
                root_task_id=org.root_task_id,
                business_task_id=job_id,
                capability=f"audio.tasks.submit.{request.operation}",
                credential_id=org.credential.credential_id,
                credential_version=org.credential.key_version,
                request_digest=canonical_request_digest(
                    [payload["gateway_model"], request.model_dump()]
                ),
                handle_kind=HandleKind.PROVIDER_JOB,
            )
        )
        if not claim.won:
            raise RuntimeError("EGRESS_OPERATION_REPLAYED")
        transition = dict(
            operation_id=claim.operation.operation_id,
            transition_token=claim.transition_token,
            expected_version=claim.operation.version,
        )
        try:
            task_id = await submit()
        except BaseException:
            await port.mark_unknown(**transition)
            raise
        # This operation owns only the outbound POST. Its durable result is the
        # provider receipt, not a finished media file. Polls have no submit right;
        # task-level billing still settles only after all outputs are archived.
        snapshot = await port.mark_accepted(**transition, provider_job_id=task_id)
        await port.mark_completed(
            **{**transition, "expected_version": snapshot.version},
            result_ref=receipt.relative_to(ctx.state_dir).as_posix(),
        )
        return task_id

    async with AsyncClient(timeout=60, follow_redirects=False) as client:
        results = await dispatch(
            client,
            base,
            key,
            body,
            job_id,
            receipt,
            on_submit=submit_for_org if org else None,
        )
    if not isinstance(results, list) or not 1 <= len(results) <= 32:
        raise ValueError("Audio task returned no usable results")
    from novelvideo.api.deps import make_static_url_for_context

    directory = outputs_dir(root, TASK_TYPE) / job_id
    directory.mkdir(parents=True, exist_ok=True)
    artifacts = []
    remaining = 350 * 1024**2
    formats = {
        "audio": {"wav", "mp3", "ogg"},
        "video": {"mp4", "mov"},
        "subtitle": {"srt", "jsonl"},
    }
    for i, item in enumerate(results):
        if not isinstance(item, dict):
            raise ValueError("Unexpected audio task result")
        kind, url = item.get("type"), item.get("url")
        if (
            not isinstance(url, str)
            or kind not in formats
            or (request.operation != "dubbing" and kind != "audio")
        ):
            raise ValueError("Unexpected audio task result")
        ext = item.get("format") or Path(urlsplit(url).path).suffix[1:].lower()
        if ext not in formats[kind]:
            raise ValueError("Missing or unsupported result format")
        path = directory / f"{i + 1}.{ext}"
        limit = min(
            remaining, {"video": 200, "audio": 90, "subtitle": 2}[kind] * 1024**2
        )
        if limit <= 0:
            raise ValueError("Audio task outputs exceed total size limit")
        try:
            data = await download_public_media(url, max_bytes=limit)
        except Exception:
            # Do not persist exception messages containing signed URLs in project tasks.
            raise ValueError("Could not retrieve audio task result") from None
        if not data:
            raise ValueError("Empty audio task result")
        remaining -= len(data)
        await asyncio.to_thread(path.write_bytes, data)
        artifacts.append(
            {
                "type": kind,
                "format": ext,
                "label": str(item.get("label") or "")[:100],
                **({"language": request.target_language}
                   if kind == "subtitle" and item.get("label") == "subtitles" else {}),
                "url": make_static_url_for_context(
                    ctx, path.relative_to(root).as_posix()
                ),
            }
        )
    return {"results": artifacts, "job_id": job_id}
