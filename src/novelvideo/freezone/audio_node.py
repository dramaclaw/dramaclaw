"""Freezone audio-node helpers backed by the project's IndexTTS2 flow."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
import time
from contextlib import contextmanager
import re
import subprocess
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import portalocker

from novelvideo.shared.failure_signals import with_upstream_status
from novelvideo.config import INDEXTTS2_RECORD_MODEL, OUTPUT_DIR
from novelvideo.media_archive_copy import copy_archived_result
from novelvideo.generators.indextts2_fal import IndexTTS2FalClient
from novelvideo.egress_context import (
    TrustedEgressContext,
    ambient_organization_egress_context,
)
from novelvideo.generators.tts_generator import (
    claim_audio_operation,
    complete_audio_operation,
    mark_audio_operation_unknown,
    reject_audio_operation,
    resolve_audio_gateway_credential,
)
from novelvideo.ports.model_credentials import ModelCredentialError
from novelvideo.project_config import (
    load_effective_narration_style_for_voice_from_state_dir,
    load_narrator_reference_audio_from_state_dir,
)
from novelvideo.seedance2_i2v.voice_clone import (
    file_sha256,
    generate_reference_speech,
    narration_style_prompt,
    resolve_character_voice,
    resolve_narrator_source,
)
from novelvideo.freezone.paths import outputs_dir

USER_VOICE_EXTENSIONS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".webm"}
USER_VOICE_SCOPE = "user_custom"
DEFAULT_PRESET_TTS_MODEL = "edge-tts"
LEGACY_PRESET_TTS_MODELS = {"qwen3-tts-flash", "LingShan-TTS-2"}
EDGE_PRESET_VOICE_ALIASES = {
    "Serena": "zh-CN-XiaoxiaoNeural",
}
VOICE_FILE_UNREADABLE_MESSAGE = "声线文件无法读取，请重新选择或检查文件是否完整"


@dataclass
class FreezoneAudioSpeechResult:
    audio_path: Path
    duration_ms: int
    mime_type: str
    model: str
    voice_source: str
    voice_sha256: str


@dataclass
class FreezoneVoiceRefResolution:
    audio_path: Path
    sha256: str
    source: str


class VoicePrerequisiteError(RuntimeError):
    error_code = "voice_prereq_required"


def freezone_audio_speech_output_path(project_dir: Path, job_id: str) -> Path:
    return outputs_dir(project_dir, "freezone_audio_speech") / f"{job_id}.mp3"


def freezone_audio_eleven_music_output_path(project_dir: Path, job_id: str) -> Path:
    return outputs_dir(project_dir, "freezone_audio_eleven_music") / f"{job_id}.mp3"


def freezone_audio_music_billing_seconds(music_length_ms: int) -> int:
    try:
        value = int(music_length_ms or 0)
    except (TypeError, ValueError):
        value = 0
    return max((max(value, 0) + 999) // 1000, 1)


async def _reserve_music_model_call(
    model: str,
    *,
    music_length_ms: int,
    source: str,
) -> str:
    from novelvideo.ports import get_usage_meter

    billing_seconds = freezone_audio_music_billing_seconds(music_length_ms)
    return await get_usage_meter().reserve_current_model_call_credit(
        model=model,
        billing_kind="audio",
        billing_quantity=billing_seconds,
        metadata={
            "source": source,
            "music_length_ms": int(music_length_ms or 0),
            "billing_seconds": billing_seconds,
        },
    )


async def _refund_music_model_call(
    reservation_id: str,
    *,
    source: str,
    error: str,
) -> None:
    try:
        from novelvideo.ports import get_usage_meter

        await get_usage_meter().refund_model_call_credit_reservation(
            reservation_id,
            metadata={"source": source, "error": error[:200]},
        )
    except Exception:
        pass


async def _confirm_music_model_call(
    *,
    model: str,
    reservation_id: str,
) -> None:
    try:
        from novelvideo.ports import get_usage_meter

        if not reservation_id:
            await get_usage_meter().mark_current_paid_execution_attempt(
                status="completed",
            )
            return
        await get_usage_meter().bump_model_call(
            user_id=None,
            model=model,
            credit_reservation_id=reservation_id,
        )
    except Exception:
        pass


def user_audio_voices_dir(username: str) -> Path:
    return Path(OUTPUT_DIR) / username / "_account" / "freezone" / "audio" / "voices"


def user_audio_voices_index_path(username: str) -> Path:
    return user_audio_voices_dir(username) / "voices.json"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_voice_name(value: str) -> str:
    return re.sub(r"[\x00-\x1f]", "", str(value or "").strip())[:80] or "未命名音色"


class DuplicateVoiceNameError(ValueError):
    """同一账号下「我的音色」名称必须唯一。"""

    def __init__(self, name: str):
        super().__init__(f"已有同名音色「{name}」，请换一个名称")
        self.name = name


def _voice_name_key(value: str) -> str:
    return _safe_voice_name(value).casefold()


def _taken_voice_names(records: list[dict]) -> set[str]:
    return {
        _voice_name_key(str(record.get("name") or record.get("label") or ""))
        for record in records
    }


def user_audio_voice_name_taken(username: str, name: str) -> bool:
    return _voice_name_key(name) in _taken_voice_names(
        _load_user_voice_records(username)
    )


def _unique_voice_name(name: str, taken: set[str]) -> str:
    """重名时自动加序号：「可莉」→「可莉 (2)」→「可莉 (3)」。"""
    base = _safe_voice_name(name)
    candidate, index = base, 2
    while _voice_name_key(candidate) in taken:
        candidate = f"{base[:74]} ({index})"
        index += 1
    return candidate


def _safe_extension(filename: str | None) -> str:
    suffix = Path(str(filename or "")).suffix.lower()
    if suffix not in USER_VOICE_EXTENSIONS:
        raise ValueError("unsupported voice audio format; use mp3/wav/m4a/aac/ogg/webm")
    return suffix


def _load_user_voice_records(username: str, *, strict: bool = False) -> list[dict]:
    path = user_audio_voices_index_path(username)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        if strict:
            raise ValueError("invalid user voice index") from None
        return []
    if isinstance(data, dict):
        records = data.get("voices")
    else:
        records = data
    if not isinstance(records, list) or any(
        not isinstance(item, dict) for item in records
    ):
        if strict:
            raise ValueError("invalid user voice index")
        return []
    return records


_USER_AUDIO_VOICE_LOCK_TIMEOUT_SECONDS = 30.0


@contextmanager
def _user_audio_voice_lock(username: str):
    directory = user_audio_voices_dir(username)
    directory.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + _USER_AUDIO_VOICE_LOCK_TIMEOUT_SECONDS
    with (directory / ".voices.lock").open("a+b") as stream:
        try:
            while True:
                try:
                    portalocker.lock(stream, portalocker.LOCK_EX | portalocker.LOCK_NB)
                    break
                except portalocker.exceptions.AlreadyLocked:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.01)
            try:
                yield
            finally:
                portalocker.unlock(stream)
        except portalocker.exceptions.LockException as exc:
            raise OSError("account voice storage lock failed") from exc


def _atomic_voice_write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".voice-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _write_user_voice_records(username: str, records: list[dict]) -> None:
    _atomic_voice_write(
        user_audio_voices_index_path(username),
        json.dumps({"voices": records}, ensure_ascii=False, indent=2).encode(),
    )


def recover_user_audio_voice_save(
    username: str, identity: dict[str, str]
) -> dict | None:
    """The atomically published index is recovery evidence if a receipt was interrupted."""
    with _user_audio_voice_lock(username):
        for record in _load_user_voice_records(username, strict=True):
            previous = record.get("generated_save")
            if previous and previous["key"] == identity["key"]:
                if previous != identity:
                    from novelvideo.audio.voice_design_storage import (
                        CandidateStorageError,
                    )

                    raise CandidateStorageError("idempotency_conflict")
                if not is_readable_audio_file(_user_voice_abs_path(username, record)):
                    raise OSError("saved user voice file is missing")
                return public_user_voice_payload(username, record)
    return None


def _user_voice_abs_path(username: str, record: dict) -> Path:
    return Path(OUTPUT_DIR) / username / str(record.get("path") or "")


def is_readable_audio_file(path: Path) -> bool:
    """Return whether ``path`` is a regular file that can actually be opened."""
    if not path.is_file():
        return False
    with path.open("rb") as stream:
        stream.read(1)
    return True


def public_user_voice_payload(username: str, record: dict) -> dict:
    voice_id = str(record.get("voice_id") or "")
    label = str(record.get("name") or record.get("label") or voice_id or "未命名音色")
    path = str(record.get("path") or "")
    abs_path = _user_voice_abs_path(username, record)
    try:
        exists = bool(path and is_readable_audio_file(abs_path))
    except OSError:
        exists = False
    return {
        "scope": USER_VOICE_SCOPE,
        "voice_id": voice_id,
        "label": label,
        "name": label,
        "path": path,
        "url": "",
        "exists": exists,
        "sha256": str(record.get("sha256") or ""),
        "duration_ms": int(record.get("duration_ms") or 0),
        "mime_type": str(record.get("mime_type") or ""),
        "created_at": str(record.get("created_at") or ""),
        "updated_at": str(record.get("updated_at") or ""),
        "source_filename": str(record.get("source_filename") or ""),
    }


def list_user_audio_voices(username: str) -> list[dict]:
    return [
        public_user_voice_payload(username, record)
        for record in _load_user_voice_records(username)
    ]


def create_user_audio_voice(
    *,
    username: str,
    name: str,
    filename: str | None,
    content: bytes,
    mime_type: str = "",
    save_identity: dict[str, str] | None = None,
    auto_rename: bool = False,
) -> dict:
    """写入账号级音色。

    名称在账号锁内校验：`auto_rename=True`（上传克隆，名字取自文件名、用户没机会改）
    时重名自动加序号；否则重名抛 `DuplicateVoiceNameError`（手动保存，提示用户改名）。
    选名与写入同在一把锁里，并发同名上传不会互相撞名。
    """
    if not content:
        raise ValueError("voice audio file is empty")
    extension = _safe_extension(filename)
    with _user_audio_voice_lock(username):
        records = _load_user_voice_records(username, strict=True)
        taken = _taken_voice_names(records)
        safe_name = _safe_voice_name(name)
        if auto_rename:
            safe_name = _unique_voice_name(safe_name, taken)
        elif _voice_name_key(safe_name) in taken:
            raise DuplicateVoiceNameError(safe_name)
        voice_id = f"fv_{uuid.uuid4().hex[:16]}"
        rel_path = f"_account/freezone/audio/voices/{voice_id}/reference{extension}"
        abs_path = Path(OUTPUT_DIR) / username / rel_path
        _atomic_voice_write(abs_path, content)
        now = _utc_now()
        record = {
            "voice_id": voice_id,
            "name": safe_name,
            "path": rel_path,
            "sha256": file_sha256(abs_path),
            "duration_ms": _duration_ms(abs_path),
            "mime_type": mime_type or "application/octet-stream",
            "source_filename": Path(str(filename or "reference")).name,
            "created_at": now,
            "updated_at": now,
        }
        if save_identity is not None:
            record["generated_save"] = save_identity
        records.append(record)
        _write_user_voice_records(username, records)
        return public_user_voice_payload(username, record)


def delete_user_audio_voice(username: str, voice_id: str) -> bool:
    """删除账号级音色：先从索引摘掉，再删它自己的音频目录。

    返回 False 表示没有这个音色。引用它的节点之后会按「音色缺失」处理，需要重新选择。
    """
    target = str(voice_id or "").strip()
    if not target:
        return False
    with _user_audio_voice_lock(username):
        records = _load_user_voice_records(username, strict=True)
        remaining = [r for r in records if str(r.get("voice_id") or "") != target]
        if len(remaining) == len(records):
            return False
        _write_user_voice_records(username, remaining)
    voices_root = user_audio_voices_dir(username).resolve()
    voice_dir = (voices_root / target).resolve()
    # voice_id 来自请求，只删音色库目录下、恰好以它命名的那一层。
    if voice_dir.parent == voices_root and voice_dir.is_dir():
        shutil.rmtree(voice_dir, ignore_errors=True)
    return True


def resolve_user_audio_voice(
    username: str, voice_id: str
) -> FreezoneVoiceRefResolution:
    target = str(voice_id or "").strip()
    if not target:
        raise RuntimeError("user_custom voice_id is required")
    for record in _load_user_voice_records(username):
        if str(record.get("voice_id") or "") != target:
            continue
        path = _user_voice_abs_path(username, record)
        if not is_readable_audio_file(path):
            raise RuntimeError(f"用户音色文件不存在: {target}")
        sha = str(record.get("sha256") or "") or file_sha256(path)
        return FreezoneVoiceRefResolution(path, sha, USER_VOICE_SCOPE)
    raise RuntimeError(f"用户音色不存在: {target}")


def _duration_ms(audio_path: Path) -> int:
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(audio_path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        return int(float(result.stdout.strip()) * 1000)
    except Exception:
        return 0


async def _project_path(project_dir: Path, stored_path: str) -> Path | None:
    value = str(stored_path or "").strip()
    if not value:
        return None
    path = Path(value)
    if not path.is_absolute():
        path = project_dir / path
    return path if await asyncio.to_thread(is_readable_audio_file, path) else None


@dataclass(frozen=True)
class _PathOnlyStore:
    """Stands in for the project store where only ``project_dir`` is ever read.

    ``resolve_narrator_source`` takes a store for exactly two things: the
    project directory, and -- if no character rows are handed to it -- a lookup
    of every character in the database.  Once the rows travel with the task the
    second use is gone, and passing this instead of a real store keeps that
    function unchanged while making the difference impossible to lose: any
    attribute other than ``project_dir`` fails loudly instead of quietly
    reopening project state.
    """

    project_dir: str


def _projected_character_rows(row: Any) -> list[Any]:
    """Rebuild the character rows the projection carried as plain JSON.

    The resolution below reads characters as model objects, so they are
    validated back into the model here rather than teaching four call sites to
    accept a row in two shapes.  An absent row becomes an empty list, never
    ``None``: ``None`` is what the callee reads as "go look them up yourself".
    """
    from novelvideo.models import NovelCharacter

    if not isinstance(row, dict):
        return []
    return [NovelCharacter.model_validate(dict(row))]


async def _resolve_voice_ref(
    *,
    store,
    username: str,
    account_voice_username: str | None = None,
    project_dir: Path,
    voice_ref: dict | None,
    characters: list[Any] | None = None,
) -> FreezoneVoiceRefResolution | None:
    if not isinstance(voice_ref, dict):
        return None

    scope = str(voice_ref.get("scope") or "").strip()
    character_name = str(voice_ref.get("character_name") or "").strip()
    identity_id = str(voice_ref.get("identity_id") or "").strip()
    slot = str(voice_ref.get("slot") or "").strip()

    if scope == USER_VOICE_SCOPE:
        return await asyncio.to_thread(
            resolve_user_audio_voice,
            account_voice_username or username,
            str(voice_ref.get("voice_id") or ""),
        )

    if characters is None:
        characters = list(await store.list_characters())
    else:
        characters = list(characters)

    def _find_character():
        return next(
            (
                item
                for item in characters
                if str(getattr(item, "name", "") or "") == character_name
            ),
            None,
        )

    if scope == "character_default":
        character = _find_character()
        path = await _project_path(
            project_dir,
            getattr(character, "reference_audio_path", "") if character else "",
        )
        if path is None:
            raise RuntimeError(f"角色默认声线不可用: {character_name or '<空>'}")
        sha = str(
            getattr(character, "reference_audio_sha256", "") or ""
        ) or await asyncio.to_thread(file_sha256, path)
        return FreezoneVoiceRefResolution(path, sha, "character_default")

    if scope == "character_age_group":
        character = _find_character()
        samples = (
            getattr(character, "voice_samples_by_age_group", None) or {}
            if character
            else {}
        )
        entry = samples.get(slot) if isinstance(samples, dict) else None
        path = await _project_path(
            project_dir, entry.get("path", "") if isinstance(entry, dict) else ""
        )
        if path is None:
            raise RuntimeError(
                f"角色年龄段声线不可用: {character_name or '<空>'}/{slot or '<空>'}"
            )
        sha = str(entry.get("sha256", "") or "") if isinstance(entry, dict) else ""
        return FreezoneVoiceRefResolution(
            path, sha or await asyncio.to_thread(file_sha256, path), "character_age_group"
        )

    if scope in {"identity", "identity_resolved"}:
        character = _find_character()
        identity = None
        if character is not None:
            identity = next(
                (
                    item
                    for item in list(getattr(character, "identities", None) or [])
                    if str(getattr(item, "identity_id", "") or "") == identity_id
                ),
                None,
            )
        if character is None or identity is None:
            raise RuntimeError(
                f"身份声线不可用: {character_name or '<空>'}/{identity_id or '<空>'}"
            )
        if scope == "identity":
            path = await _project_path(
                project_dir, getattr(identity, "reference_audio_path", "")
            )
            if path is None:
                raise RuntimeError(f"身份声线未配置: {identity_id}")
            sha = str(
                getattr(identity, "reference_audio_sha256", "") or ""
            ) or await asyncio.to_thread(file_sha256, path)
            return FreezoneVoiceRefResolution(path, sha, "identity")
        resolved = await asyncio.to_thread(
            resolve_character_voice,
            project_dir=project_dir,
            character=character,
            identity=identity,
        )
        if resolved.audio_path is None:
            raise RuntimeError(f"身份实际声线不可用: {identity_id}")
        if not await asyncio.to_thread(is_readable_audio_file, resolved.audio_path):
            raise RuntimeError(f"身份实际声线不可用: {identity_id}")
        return FreezoneVoiceRefResolution(
            resolved.audio_path,
            resolved.sha256
            or await asyncio.to_thread(file_sha256, resolved.audio_path),
            f"identity_resolved:{resolved.tier or 'unknown'}",
        )

    return None


async def resolve_speech_voice(
    *,
    store,
    username: str,
    project: str,
    account_voice_username: str | None = None,
    project_dir: Path,
    voice_ref: dict | None = None,
    projection: Any = None,
) -> tuple[str, FreezoneVoiceRefResolution]:
    """Resolve narration style + reference voice for one speech job.

    Without a projection this reads project-bound state exactly as it always
    has: ``load_effective_narration_style_for_voice`` /
    ``load_narrator_reference_audio`` read the project state directory and
    ``store.list_characters()`` reads the project database, all of which only
    exist on the machine that holds the project.

    With a projection those same values arrive with the task, pinned when it was
    submitted, and nothing project-bound is read here.  A projection that is
    present but missing a field raises rather than falling back to the database:
    a silent fallback would hide the very thing the projection exists to make
    visible.
    """
    if projection is None:
        narration_style = load_effective_narration_style_for_voice_from_state_dir(
            store.state_dir
        )
        voice_characters = None
        narrator_store = store
    else:
        narration_style = str(projection.require("narration_style") or "")
        voice_characters = _projected_character_rows(projection.require("voice_character"))
        narrator_store = _PathOnlyStore(str(project_dir))

    try:
        selected_voice = await _resolve_voice_ref(
            store=store,
            username=username,
            account_voice_username=account_voice_username,
            project_dir=project_dir,
            voice_ref=voice_ref,
            characters=voice_characters,
        )
    except OSError as exc:
        raise VoicePrerequisiteError(VOICE_FILE_UNREADABLE_MESSAGE) from exc
    except RuntimeError as exc:
        raise VoicePrerequisiteError(str(exc)) from exc
    if selected_voice is None:
        if projection is None:
            descriptor = load_narrator_reference_audio_from_state_dir(store.state_dir)
            characters = (
                await store.list_characters() if narration_style == "first_person" else None
            )
        else:
            descriptor = dict(projection.require("narrator_reference_audio") or {})
            characters = (
                _projected_character_rows(projection.require("narrator_main_character"))
                if narration_style == "first_person"
                else None
            )
        narrator_descriptor_present = bool(str(descriptor.get("path") or "").strip())
        try:
            voice = await asyncio.to_thread(
                resolve_narrator_source,
                store=narrator_store,
                narration_style=narration_style,
                project_narrator_stored_path=descriptor.get("path", ""),
                characters=characters,
            )
        except OSError as exc:
            raise VoicePrerequisiteError(VOICE_FILE_UNREADABLE_MESSAGE) from exc
        if voice.audio_path is not None:
            try:
                readable = await asyncio.to_thread(
                    is_readable_audio_file,
                    voice.audio_path,
                )
            except OSError as exc:
                raise VoicePrerequisiteError(VOICE_FILE_UNREADABLE_MESSAGE) from exc
            if not readable:
                raise VoicePrerequisiteError(VOICE_FILE_UNREADABLE_MESSAGE)
        if voice.audio_path is None:
            if voice.source == "project_narrator":
                message = (
                    "解说人声线文件无法读取，请检查文件是否完整"
                    if narrator_descriptor_present
                    else "项目解说人声线未配置，请上传或录制解说人音频"
                )
            else:
                message = voice.error or "解说声线缺失"
            raise VoicePrerequisiteError(message)
        selected_voice = FreezoneVoiceRefResolution(
            voice.audio_path,
            voice.sha256,
            voice.source or "project_narrator",
        )
    return narration_style, selected_voice


async def generate_freezone_audio_speech(
    *,
    store=None,
    username: str,
    project: str,
    account_voice_username: str | None = None,
    project_dir: Path,
    job_id: str,
    text: str,
    emotion_prompt: str = "",
    voice_ref: dict | None = None,
    speech_mode: str = "clone",
    clone_model: str | None = None,
    preset_model: str = DEFAULT_PRESET_TTS_MODEL,
    preset_voice: str = "Serena",
    projection: Any = None,
    egress_context: TrustedEgressContext | None = None,
) -> FreezoneAudioSpeechResult:
    """Generate speech with either a zero-config preset or a cloned reference voice.

    ``projection`` is the payload projection pinned when the task was submitted
    (``task_backend.projection.read_projection``). When it is supplied nothing
    project-bound is read here and ``store`` may be ``None``; when it is absent
    the voice is resolved from project state exactly as before.
    """
    clean_text = str(text or "").strip()
    if not clean_text:
        raise ValueError("text is required")

    if egress_context is None:
        egress_context = ambient_organization_egress_context()

    mode = str(speech_mode or "clone").strip().lower()
    output_path = freezone_audio_speech_output_path(project_dir, job_id)
    if mode == "preset":
        model_name = str(preset_model or DEFAULT_PRESET_TTS_MODEL).strip()
        if not model_name or model_name in LEGACY_PRESET_TTS_MODELS:
            model_name = DEFAULT_PRESET_TTS_MODEL
        voice_name = str(preset_voice or "Serena").strip() or "Serena"
        if model_name == DEFAULT_PRESET_TTS_MODEL:
            await _write_edge_tts_speech(
                output_path=output_path,
                input_text=clean_text,
                voice=EDGE_PRESET_VOICE_ALIASES.get(voice_name, voice_name),
                egress_context=egress_context,
            )
        else:
            await _write_newapi_audio_speech(
                output_path=output_path,
                model=model_name,
                input_text=clean_text,
                response_format="mp3",
                voice=voice_name,
                metadata={
                    "speech_mode": "preset",
                    "emotion_prompt": str(emotion_prompt or "").strip(),
                },
                egress_context=egress_context,
                business_task_id=f"freezone-audio-speech:{job_id}",
            )
        if not output_path.exists() or output_path.stat().st_size <= 0:
            raise RuntimeError("NewAPI preset speech audio file was not created")
        return FreezoneAudioSpeechResult(
            audio_path=output_path,
            duration_ms=_duration_ms(output_path),
            mime_type="audio/mpeg",
            model=model_name,
            voice_source=f"preset:{voice_name}",
            voice_sha256="",
        )
    if mode != "clone":
        raise ValueError(f"unsupported speech_mode: {speech_mode}")

    narration_style, selected_voice = await resolve_speech_voice(
        store=store,
        username=username,
        project=project,
        account_voice_username=account_voice_username,
        project_dir=project_dir,
        voice_ref=voice_ref,
        projection=projection,
    )

    # A validated catalog choice always routes through the configured gateway.
    # Old queued jobs without a snapshot retain their original IndexTTS2 path.
    if clone_model:
        generator = IndexTTS2FalClient(
            provider="newapi", model=clone_model, egress_context=egress_context
        )
    elif egress_context is None:
        generator = IndexTTS2FalClient()
    else:
        generator = IndexTTS2FalClient(
            provider="newapi",
            egress_context=egress_context,
        )
    result = await generate_reference_speech(
        generator,
        prompt=clean_text,
        reference_path=selected_voice.audio_path,
        output_path=output_path,
        emotion_prompt=str(emotion_prompt or "").strip()
        or narration_style_prompt(narration_style),
    )
    if not result.success:
        raise with_upstream_status(
            RuntimeError(result.error or "Reference speech generation failed"),
            result,
        )

    duration_ms = int((result.duration_seconds or 0) * 1000) or _duration_ms(
        output_path
    )
    return FreezoneAudioSpeechResult(
        audio_path=output_path,
        duration_ms=duration_ms,
        mime_type="audio/mpeg",
        model=clone_model or INDEXTTS2_RECORD_MODEL,
        voice_source=selected_voice.source,
        voice_sha256=selected_voice.sha256,
    )


async def _write_edge_tts_speech(
    *,
    output_path: Path,
    input_text: str,
    voice: str,
    egress_context: TrustedEgressContext | None = None,
) -> None:
    from novelvideo.generators.tts_generator import EdgeTTSGenerator

    result = await EdgeTTSGenerator(
        voice=voice,
        egress_context=egress_context,
    ).generate(
        text=input_text,
        output_path=str(output_path),
        generate_subtitle=False,
    )
    if not result.success:
        raise with_upstream_status(
            RuntimeError(result.error or "Edge TTS generation failed"),
            result,
        )


def _newapi_audio_endpoint(base_url: str | None = None) -> str:
    if base_url is None:
        from novelvideo.config import get_newapi_runtime_credentials

        _api_key, resolved_base_url = get_newapi_runtime_credentials()
    else:
        resolved_base_url = base_url
    endpoint = str(resolved_base_url or "http://localhost:3000/v1").rstrip("/")
    if not endpoint.endswith("/audio/speech"):
        endpoint = f"{endpoint}/audio/speech"
    return endpoint


def _audio_mime_type(response_format: str) -> str:
    fmt = str(response_format or "mp3").strip().lower()
    return {
        "mp3": "audio/mpeg",
        "opus": "audio/opus",
        "pcm": "audio/L16",
        "ulaw": "audio/basic",
        "alaw": "audio/x-alaw-basic",
    }.get(fmt, "audio/mpeg")


def _audio_suffix(response_format: str) -> str:
    fmt = str(response_format or "mp3").strip().lower()
    return {
        "mp3": ".mp3",
        "opus": ".opus",
        "pcm": ".pcm",
        "ulaw": ".ulaw",
        "alaw": ".alaw",
    }.get(fmt, ".mp3")


async def _write_newapi_audio_speech(
    *,
    output_path: Path,
    model: str,
    input_text: str,
    response_format: str = "mp3",
    voice: str | None = None,
    metadata: dict[str, Any] | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    timeout_seconds: float = 600.0,
    egress_context: TrustedEgressContext | None = None,
    business_task_id: str | None = None,
) -> dict[str, Any]:
    import base64

    import httpx

    lease = None
    if egress_context is not None and type(egress_context) is not TrustedEgressContext:
        raise RuntimeError("ORG_EGRESS_DENIED")
    if egress_context is None:
        egress_context = ambient_organization_egress_context()
    if egress_context is not None and egress_context.is_organization:
        lease = await claim_audio_operation(
            egress_context,
            capability="audio.tts.gateway",
            business_task_id=(
                str(business_task_id or "").strip()
                or f"{egress_context.task_type}:newapi-audio:{output_path.name}"
            ),
            request={
                "model": str(model or "").strip(),
                "input": str(input_text or ""),
                "response_format": str(response_format or "mp3").strip() or "mp3",
                "voice": str(voice or "").strip(),
                "metadata": metadata or {},
            },
        )
        if lease.replay_error:
            raise RuntimeError(lease.replay_error)
        try:
            request_credential = await resolve_audio_gateway_credential(egress_context)
        except ModelCredentialError as exc:
            await reject_audio_operation(lease)
            raise RuntimeError(exc.code) from None
        key = request_credential.api_key
        resolved_base_url = request_credential.base_url
    else:
        from novelvideo.config import get_newapi_runtime_credentials

        key, resolved_base_url = get_newapi_runtime_credentials(
            api_key_override=api_key,
            base_url_override=base_url,
        )
    key = str(key or "").strip()
    if not key:
        raise RuntimeError("NEWAPI_API_KEY is required for NewAPI audio generation")

    from novelvideo.storage.media_preflight import require_ce_media_storage

    await require_ce_media_storage()

    body: dict[str, Any] = {
        "model": str(model or "").strip(),
        "input": str(input_text or ""),
        "response_format": str(response_format or "mp3").strip() or "mp3",
    }
    clean_voice = str(voice or "").strip()
    if clean_voice:
        body["voice"] = clean_voice
    if metadata:
        body["metadata"] = metadata

    transport_started = False
    response_log_payload: dict[str, Any] = {}
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        async with httpx.AsyncClient(
            timeout=timeout_seconds, follow_redirects=True
        ) as client:
            endpoint = _newapi_audio_endpoint(resolved_base_url)
            transport_started = True
            response = None
            max_attempts = 1 if lease is not None else 3
            for attempt in range(max_attempts):
                try:
                    response = await client.post(
                        endpoint,
                        headers={
                            "Authorization": f"Bearer {key}",
                            "Content-Type": "application/json",
                        },
                        json=body,
                    )
                    response.raise_for_status()
                    break
                except httpx.HTTPStatusError as exc:
                    if (
                        exc.response.status_code in {408, 425, 429, 500, 502, 503, 504}
                        and attempt < max_attempts - 1
                    ):
                        await asyncio.sleep(2**attempt)
                        continue
                    raise
                except (httpx.TransportError, httpx.TimeoutException) as exc:
                    if attempt < max_attempts - 1:
                        await asyncio.sleep(2**attempt)
                        continue
                    raise RuntimeError(
                        f"NewAPI audio request failed after {max_attempts} attempts: {exc}"
                    ) from exc
            if response is None:
                raise RuntimeError("NewAPI audio request failed without a response")
            content_type = str(response.headers.get("content-type") or "").lower()
            if "application/json" not in content_type:
                response_log_payload = {
                    "content_type": content_type,
                    "content_length": len(response.content),
                }
                output_path.write_bytes(response.content)
            else:
                payload = response.json()
                response_log_payload = payload
                audio = (
                    payload.get("audio")
                    if isinstance(payload.get("audio"), dict)
                    else {}
                )
                result_url = str(
                    payload.get("url")
                    or payload.get("audio_url")
                    or payload.get("audioUrl")
                    or audio.get("url")
                    or ""
                ).strip()
                if not result_url:
                    data = payload.get("data")
                    if isinstance(data, list) and data and isinstance(data[0], dict):
                        first = data[0]
                        result_url = str(
                            first.get("url")
                            or first.get("audio_url")
                            or first.get("audioUrl")
                            or ""
                        ).strip()
                        audio_b64 = str(
                            first.get("b64_json") or first.get("audio") or ""
                        ).strip()
                    else:
                        audio_b64 = str(
                            payload.get("b64_json") or payload.get("audio") or ""
                        ).strip()
                    if audio_b64:
                        if audio_b64.startswith("data:") and "," in audio_b64:
                            audio_b64 = audio_b64.split(",", 1)[1]
                        output_path.write_bytes(base64.b64decode(audio_b64))
                if not output_path.exists() and not result_url:
                    raise RuntimeError(
                        "NewAPI audio response missing audio bytes or URL"
                    )
                if result_url:
                    if not await copy_archived_result(payload.get("archive"), output_path):
                        audio_response = None
                        for attempt in range(max_attempts):
                            try:
                                audio_response = await client.get(result_url)
                                audio_response.raise_for_status()
                                break
                            except (httpx.TransportError, httpx.TimeoutException):
                                if attempt >= max_attempts - 1:
                                    raise
                                await asyncio.sleep(2**attempt)
                            except httpx.HTTPStatusError as exc:
                                if (
                                    exc.response.status_code
                                    not in {408, 425, 429, 500, 502, 503, 504}
                                    or attempt >= max_attempts - 1
                                ):
                                    raise
                                await asyncio.sleep(2**attempt)
                        if audio_response is None:
                            raise RuntimeError(
                                "NewAPI audio download failed without a response"
                            )
                        output_path.write_bytes(audio_response.content)
        if lease is not None:
            await complete_audio_operation(lease, result_ref="audio:newapi:completed")
        return response_log_payload
    except BaseException as exc:
        if lease is not None:
            if transport_started:
                await mark_audio_operation_unknown(lease)
            else:
                await reject_audio_operation(lease)
        if isinstance(exc, Exception):
            raise with_upstream_status(
                RuntimeError("NewAPI audio generation failed"),
                exc,
            ) from None
        raise


async def generate_freezone_audio_eleven_music(
    *,
    project_dir: Path,
    job_id: str,
    prompt: str,
    music_length_ms: int = 30_000,
    force_instrumental: bool = True,
    respect_sections_durations: bool = True,
    output_format: str = "mp3_44100_128",
    response_format: str = "mp3",
    model: str = "LingShan-MU-11",
    egress_context: TrustedEgressContext | None = None,
) -> FreezoneAudioSpeechResult:
    """Generate standalone Freezone music through NewAPI's audio/speech endpoint."""
    from novelvideo.ports import update_current_model_call_log

    clean_prompt = str(prompt or "").strip()
    if not clean_prompt:
        raise ValueError("prompt is required")
    length = int(music_length_ms or 0)
    if length < 3_000 or length > 600_000:
        raise ValueError("music_length_ms must be between 3000 and 600000")

    fmt = str(response_format or "mp3").strip() or "mp3"
    output_path = freezone_audio_eleven_music_output_path(project_dir, job_id)
    if _audio_suffix(fmt) != ".mp3":
        output_path = output_path.with_suffix(_audio_suffix(fmt))

    metadata: dict[str, Any] = {
        "music_length_ms": length,
        "force_instrumental": bool(force_instrumental),
        "respect_sections_durations": bool(respect_sections_durations),
        "output_format": str(output_format or "mp3_44100_128").strip()
        or "mp3_44100_128",
    }

    model_name = str(model or "LingShan-MU-11").strip() or "LingShan-MU-11"
    reservation_id = ""
    try:
        reservation_id = await _reserve_music_model_call(
            model_name,
            music_length_ms=length,
            source="freezone_audio_music",
        )
        request_payload = {
            "model": model_name,
            "input": clean_prompt,
            "response_format": fmt,
            "metadata": metadata,
        }
        await update_current_model_call_log(
            request_payload=request_payload,
        )
        write_kwargs: dict[str, Any] = {
            "output_path": output_path,
            "model": model_name,
            "input_text": clean_prompt,
            "response_format": fmt,
            "metadata": metadata,
            "timeout_seconds": 900.0,
        }
        if egress_context is not None:
            write_kwargs.update(
                egress_context=egress_context,
                business_task_id=f"freezone-audio-music:{job_id}",
            )
        response_payload = await _write_newapi_audio_speech(
            **write_kwargs,
        )
        await update_current_model_call_log(
            response_payload=response_payload,
        )
        if not output_path.exists() or output_path.stat().st_size <= 0:
            raise RuntimeError("NewAPI music audio file was not created")
        await _confirm_music_model_call(model=model_name, reservation_id=reservation_id)
    except Exception as exc:
        await update_current_model_call_log(
            error_message=type(exc).__name__,
        )
        await _refund_music_model_call(
            reservation_id,
            source="freezone_audio_music",
            error=type(exc).__name__,
        )
        raise
    return FreezoneAudioSpeechResult(
        audio_path=output_path,
        duration_ms=_duration_ms(output_path) or length,
        mime_type=_audio_mime_type(fmt),
        model=model_name,
        voice_source=model_name,
        voice_sha256="",
    )
