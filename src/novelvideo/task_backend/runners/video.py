"""Celery runners for video-generation tasks."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from novelvideo.ports import get_video_receipt_store
from novelvideo.ports.video_receipts import VideoReceiptRef, VideoReceiptUnreadable
from novelvideo.shared.failure_signals import with_upstream_status
from novelvideo.project_context import ProjectContext
from novelvideo.task_backend.cancel import (
    TaskTimedOut,
    await_envelope_with_cancel_watch,
    raise_if_envelope_cancel_requested,
    remaining_timeout_seconds,
)
from novelvideo.task_backend.registry import register_project_task_runner
from novelvideo.task_backend.subprocesses import run_project_subprocess
from novelvideo.task_identity import project_task_state_key
from novelvideo.task_state import get_task_manager

logger = logging.getLogger(__name__)


def _log(manager, ctx: ProjectContext, envelope: dict[str, Any], message: str) -> None:
    manager.update_progress_for_project(
        ctx,
        str(envelope["task_type"]),
        int(envelope.get("episode") or 0),
        beat_num=envelope.get("beat_num"),
        scope=envelope.get("scope"),
        current_task=message,
        logs=[message],
    )


def _resolve_video_aspect_ratio(value: object, frame_path: object) -> str:
    """Use the provider's adaptive mode when I2V should follow its first frame.

    Legacy Seedance 1.x tasks historically omitted ``ratio`` and were forced to
    9:16.  Seedance does not expose a fixed 2:3 output preset, but its I2V API
    supports ``adaptive`` specifically for following the supplied first frame.
    """
    requested = str(value or "").strip()
    if requested and requested.lower() != "auto":
        return requested
    return "adaptive" if str(frame_path or "").strip() else "9:16"


def _append_freezone_video_node_history(
    *,
    ctx: ProjectContext,
    project_dir: Path,
    payload: dict[str, Any],
    job_id: str,
    result: dict[str, Any] | None = None,
    error: str | None = None,
    deduplicate: bool = False,
) -> dict[str, Any] | None:
    node_id = str(payload.get("node_id") or "").strip()
    if not node_id:
        return None

    from novelvideo.freezone.history import (
        append_generation_history,
        build_node_history_record,
    )

    extra: dict[str, Any] = {}
    if payload.get("model_id"):
        extra["model"] = str(payload["model_id"])
    history_mode = payload.get("requested_gen_mode") or payload.get("gen_mode")
    if history_mode:
        extra["gen_mode"] = str(history_mode)
    for key in ("generation_attempt_id", "product_operation_id"):
        if payload.get(key):
            extra[key] = str(payload[key])

    record = build_node_history_record(
        task_type="freezone_video_gen",
        job_id=job_id,
        task_key=project_task_state_key(
            "freezone_video_gen", ctx.project_id, 0, scope=job_id
        ),
        status="failed" if error else "completed",
        media_type="video",
        result=result,
        error=error,
        prompt=payload.get("prompt"),
        extra=extra or None,
    )

    return append_generation_history(
        project_dir=project_dir,
        canvas_id=str(payload.get("canvas_id") or "default"),
        node_id=node_id,
        record=record,
        idempotency_key=record["id"] if deduplicate else None,
    )


async def _append_delivered_video_history(receipt_ref: VideoReceiptRef | None, **fields):
    from novelvideo.freezone.canvas_lock import CanvasLockBusy
    from novelvideo.freezone.video_submission import VideoSubmissionUnknown

    if receipt_ref is None:
        return _append_freezone_video_node_history(**fields)
    try:
        for attempt in range(2):
            try:
                return await asyncio.to_thread(
                    _append_freezone_video_node_history, deduplicate=True, **fields
                )
            except CanvasLockBusy:
                if attempt == 0:
                    await asyncio.sleep(0.25)
    except asyncio.CancelledError:
        pass
    # The mutex itself bounds each acquisition. Release the worker independently
    # of the task timeout; the home recovery ticket will retry this projection.

    try:
        receipt = get_video_receipt_store().read(receipt_ref.project, receipt_ref.job_id)
        task_id = (receipt or {}).get("task_id")
        provider_task_id = task_id if isinstance(task_id, str) else ""
    except (VideoReceiptUnreadable, OSError):
        provider_task_id = ""
    raise VideoSubmissionUnknown(
        receipt_ref.job_id, "delivery_history_pending", provider_task_id=provider_task_id
    ) from None


async def _run_single_video_async(
    envelope: dict[str, Any], ctx: ProjectContext
) -> dict[str, Any]:
    task_type = "single_video"
    episode = int(envelope.get("episode") or 0)
    beat_num = int(envelope.get("beat_num") or 0)
    payload = envelope.get("payload") or {}
    config = dict(payload.get("config") or {})
    recovery = envelope.get("__video_resume")
    output_dir = str(ctx.output_dir if recovery else payload.get("output_dir") or ctx.output_dir)

    manager = get_task_manager()
    _log(manager, ctx, envelope, f"开始生成 Beat {beat_num} 视频")

    from novelvideo.generators.video_generator import (
        ShotReference,
        create_video_generator,
    )
    from novelvideo.seedance2_i2v.pipeline import is_huimeng_seedance2_backend
    from novelvideo.utils.path_resolver import PathResolver

    beat = config.get("beat", {})
    frame_path = config.get("frame_path")
    video_mode = config.get("video_mode", "first_frame")
    prompt = config.get("prompt", "")
    video_duration = config.get("video_duration", 5.0)
    backend_str = config.get("video_backend", "comfyui")
    last_frame_path = config.get("last_frame_path")
    seedance2_config = config.get("seedance2_config") or beat.get(
        "seedance2_config_json"
    )
    is_seedance2_backend = is_huimeng_seedance2_backend(backend_str)

    paths = PathResolver(output_dir, episode)
    videos_dir = paths.videos_dir()
    videos_dir.mkdir(parents=True, exist_ok=True)
    video_path = paths.video(beat_num)
    gen_kwargs: dict[str, Any] = {}
    egress_context = envelope.get("__trusted_egress_context")
    if egress_context is not None:
        gen_kwargs["egress_context"] = egress_context
    # 非 seedance2 后端（含 seedance-1.5-pro）的清晰度走构造参数透传；
    # seedance2 的清晰度在 prepare 阶段并入 seedance2_config，无需在此重复。
    single_resolution = config.get("resolution")
    if single_resolution and not is_seedance2_backend:
        gen_kwargs["resolution"] = str(single_resolution)
    receipt_ref = None
    poll_only = False
    if recovery:
        from novelvideo.freezone.video_node import create_freezone_video_generator
        from novelvideo.freezone.video_submission import single_video_job_id

        job_id = single_video_job_id(recovery["root_task_id"], episode, beat_num)
        receipt_ref = VideoReceiptRef(ctx, job_id)
        poll_only = bool(envelope.get("__poll_video_once")) or get_video_receipt_store().exists(
            ctx, job_id
        )
        video_gen = create_freezone_video_generator(
            backend=backend_str, poll_once=poll_only, accepted_job_receipt=receipt_ref, **gen_kwargs
        )
    else:
        video_gen = create_video_generator(backend=backend_str, **gen_kwargs)

    def on_log(msg: str) -> None:
        _log(manager, ctx, envelope, msg)

    def on_progress(value: float) -> None:
        manager.update_progress_for_project(
            ctx,
            task_type,
            episode,
            beat_num=beat_num,
            progress=value,
            current_task=f"生成 Beat {beat_num} 视频",
        )

    if video_mode == "keyframe" and last_frame_path and not is_seedance2_backend:
        video_duration = 5.0

    seedance2_references = []
    if is_seedance2_backend and not poll_only:
        from novelvideo.seedance2_i2v.models import Seedance2I2VMode
        from novelvideo.seedance2_i2v.pipeline import (
            prepare_seedance2_generation_inputs,
        )

        prepared = await prepare_seedance2_generation_inputs(
            project_output=output_dir,
            state_dir=ctx.state_dir,
            episode=episode,
            beat={**beat, "seedance2_config_json": seedance2_config or "{}"},
            next_beat=config.get("next_beat"),
            video_mode=video_mode,
            prompt=prompt,
            duration=video_duration,
            resolution=(
                str(config["resolution"])
                if config.get("resolution") is not None
                else None
            ),
            ratio=str(config["ratio"]) if config.get("ratio") is not None else None,
            prop_menu=config.get("prop_menu"),
        )
        prompt = prepared.prompt
        video_duration = prepared.duration
        frame_path = prepared.image_path
        last_frame_path = prepared.last_frame_path
        seedance2_config = prepared.seedance2_config_json
        seedance2_references = prepared.references
        video_mode = (
            "keyframe"
            if prepared.mode == Seedance2I2VMode.FIRST_LAST_FRAME
            else "first_frame"
        )

    model_references = seedance2_references
    if not is_seedance2_backend:
        model_references = [
            ShotReference(
                str(item.get("type") or "image"),
                str(item.get("path") or ""),
                str(item.get("role") or ""),
            )
            for item in config.get("references") or []
            if isinstance(item, dict) and str(item.get("path") or "").strip()
        ]

    generate_kwargs = {
        "image_path": frame_path,
        "prompt": prompt,
        "output_path": video_path.as_posix(),
        "aspect_ratio": _resolve_video_aspect_ratio(config.get("ratio"), frame_path),
        "duration": video_duration,
        "on_log": on_log,
        "on_progress": on_progress,
        "last_frame_path": last_frame_path,
        "project_output_dir": output_dir,
        "episode": episode,
        "beat_num": beat_num,
        "task_type": task_type,
        "scope": str(envelope.get("scope") or "beat"),
    }
    if egress_context is not None:
        generate_kwargs["egress_context"] = egress_context
    if model_references:
        generate_kwargs["references"] = model_references
    if config.get("audio_setting"):
        generate_kwargs["audio_setting"] = str(config["audio_setting"])
    if is_seedance2_backend:
        generate_kwargs["seedance2_config"] = seedance2_config

    if receipt_ref is not None:
        generate_kwargs.update(
            accepted_job_receipt=receipt_ref,
            video_resume=recovery,
            allow_new_video_submission=not poll_only and payload.get("video_submission_version") == 1,
        )
        if poll_only:
            generate_kwargs.update(max_polls=1, poll_interval=0, recovery_poll_once=True)

    result = await video_gen.generate(**generate_kwargs)
    if receipt_ref is not None and result.status.value == "processing":
        from novelvideo.freezone.video_submission import VideoSubmissionUnknown

        raise VideoSubmissionUnknown(
            receipt_ref.job_id, "accepted_poll_incomplete",
            provider_task_id=result.provider_task_id or result.task_id or "",
        )
    if result.status.value != "done":
        raise with_upstream_status(RuntimeError(result.error or "视频生成失败"), result)

    video_pool_id = None
    try:
        from novelvideo.generators.video_pool_indexer import add_video_to_pool

        entry = add_video_to_pool(
            videos_ep_dir=videos_dir,
            episode=episode,
            beat_num=beat_num,
            source_video_path=Path(video_path),
            duration=video_duration,
            video_mode=video_mode,
            backend=backend_str,
            prompt=prompt,
            **({"generation_id": recovery["root_task_id"]} if recovery else {}),
        )
        video_pool_id = entry.id
    except Exception as exc:  # noqa: BLE001
        on_log(f"添加到视频池失败 (非致命): {exc}")

    task_result = {
        "video_path": video_path.as_posix(),
        "beat_num": beat_num,
        "video_pool_id": video_pool_id,
    }
    provider_task_id = getattr(result, "provider_task_id", None) or getattr(
        result, "task_id", None
    )
    if provider_task_id:
        task_result["provider_task_id"] = provider_task_id
    if result.last_frame_path:
        task_result["last_frame_path"] = result.last_frame_path
    if result.last_frame_url:
        task_result["last_frame_url"] = result.last_frame_url
    return task_result


def run_single_video(envelope: dict[str, Any], ctx: ProjectContext) -> dict[str, Any]:
    return asyncio.run(_run_video_until_stopped(envelope, ctx, _run_single_video_async))


register_project_task_runner("single_video", run_single_video)


def _audio_duration(
    audio_path: Path, *, timeout_seconds: int | None = 30
) -> float | None:
    if not audio_path.exists():
        return None
    import subprocess

    try:
        result = run_project_subprocess(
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
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired as exc:
        raise TaskTimedOut(timeout_seconds=timeout_seconds) from exc
    try:
        return float(result.stdout.strip())
    except Exception:
        return None


def _video_has_audio_stream(
    video_path: Path, *, timeout_seconds: int | None = 30
) -> bool:
    if not video_path.exists():
        return False
    import subprocess

    try:
        result = run_project_subprocess(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=index",
                "-of",
                "csv=p=0",
                str(video_path),
            ],
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired as exc:
        raise TaskTimedOut(timeout_seconds=timeout_seconds) from exc
    return result.returncode == 0 and bool(result.stdout.strip())


async def _run_video_generation_async(
    envelope: dict[str, Any],
    ctx: ProjectContext,
) -> dict[str, Any]:
    from novelvideo.manual_shots import resolve_target_video_duration
    from novelvideo.utils.path_resolver import PathResolver

    payload = envelope.get("payload") or {}
    episode = int(envelope.get("episode") or payload.get("episode") or 0)
    output_dir = str(payload.get("output_dir") or ctx.output_dir)
    beats = list(payload.get("beats") or [])
    requested_beat_numbers = {
        int(value) for value in payload.get("beat_numbers") or [] if int(value) > 0
    }
    if requested_beat_numbers:
        beats = [
            beat
            for beat in beats
            if int(beat.get("beat_number") or 0) in requested_beat_numbers
        ]
    video_backend = str(payload.get("video_backend") or "mock")
    resolution = str(payload.get("resolution") or "720p")
    ratio = str(payload.get("ratio") or "9:16")
    prop_menu = payload.get("prop_menu")
    use_director_render = bool(payload.get("use_director_render"))
    manager = get_task_manager()
    paths = PathResolver(output_dir, episode)
    generated: list[dict[str, Any]] = []

    for index, beat in enumerate(beats):
        beat_num = int(beat.get("beat_number") or index + 1)
        manager.update_progress_for_project(
            ctx,
            "video_generation",
            episode,
            progress=index / max(1, len(beats)),
            current_task=f"生成 Beat {beat_num} 视频...",
        )
        frame_path = paths.first_frame_for_video(
            beat_num,
            use_director_render=use_director_render,
        )
        if not frame_path.exists():
            manager.update_progress_for_project(
                ctx,
                "video_generation",
                episode,
                logs=[f"Beat {beat_num} 缺少首帧，跳过: {frame_path}"],
            )
            continue

        video_mode = str(beat.get("video_mode") or "first_frame")
        prompt = str(
            beat.get("keyframe_prompt")
            if video_mode == "keyframe"
            else beat.get("video_prompt") or ""
        )
        audio_path = paths.audio(beat_num)
        duration = resolve_target_video_duration(
            beat,
            _audio_duration(
                audio_path,
                timeout_seconds=remaining_timeout_seconds(envelope, default_seconds=30),
            ),
        )
        last_frame_path = None
        if video_mode == "keyframe":
            next_frame = paths.first_frame_for_video(
                beat_num + 1,
                use_director_render=use_director_render,
            )
            if next_frame.exists():
                last_frame_path = str(next_frame)
            else:
                video_mode = "first_frame"

        single_envelope = {
            "task_type": "single_video",
            "episode": episode,
            "beat_num": beat_num,
            "payload": {
                "output_dir": output_dir,
                "config": {
                    "beat": beat,
                    "next_beat": beats[index + 1] if index + 1 < len(beats) else None,
                    "frame_path": str(frame_path),
                    "video_mode": video_mode,
                    "prompt": prompt,
                    "video_duration": duration,
                    "video_backend": video_backend,
                    "last_frame_path": last_frame_path,
                    "resolution": resolution,
                    "ratio": ratio,
                    "prop_menu": prop_menu,
                },
            },
        }
        generated.append(await _run_single_video_async(single_envelope, ctx))

    return {"generated": len(generated), "items": generated}


def run_video_generation(
    envelope: dict[str, Any], ctx: ProjectContext
) -> dict[str, Any]:
    return asyncio.run(
        await_envelope_with_cancel_watch(
            _run_video_generation_async(envelope, ctx),
            envelope,
            task_type="video_generation",
        )
    )


def run_compose_episode(
    envelope: dict[str, Any], ctx: ProjectContext
) -> dict[str, Any]:
    import subprocess
    import tempfile

    from novelvideo.utils.path_resolver import PathResolver

    payload = envelope.get("payload") or {}
    episode = int(envelope.get("episode") or payload.get("episode") or 0)
    output_dir = str(payload.get("output_dir") or ctx.output_dir)
    beats = list(payload.get("beats") or [])
    resolution = str(payload.get("resolution") or "720x1280")
    add_subtitles = bool(payload.get("add_subtitles"))
    manager = get_task_manager()
    paths = PathResolver(output_dir, episode)
    final_dir = Path(output_dir) / "videos" / "episodes"
    final_dir.mkdir(parents=True, exist_ok=True)
    output_path = final_dir / f"ep{episode:03d}_final.mp4"

    def check_cancel() -> None:
        raise_if_envelope_cancel_requested(
            envelope,
            task_type="compose_episode",
            episode=episode,
        )

    def subprocess_timeout(default_seconds: int) -> int | None:
        return remaining_timeout_seconds(envelope, default_seconds=default_seconds)

    def run_checked(cmd: list[str], *, default_timeout_seconds: int):
        try:
            return run_project_subprocess(
                cmd,
                envelope=envelope,
                capture_output=True,
                text=True,
                timeout=subprocess_timeout(default_timeout_seconds),
            )
        except subprocess.TimeoutExpired as exc:
            raise TaskTimedOut(
                timeout_seconds=int(envelope.get("__timeout_seconds") or 30 * 60)
            ) from exc

    try:
        target_width, target_height = map(int, resolution.split("x"))
    except Exception:
        target_width, target_height = 720, 1280

    video_clips: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        for index, beat in enumerate(beats):
            check_cancel()
            beat_num = int(beat.get("beat_number") or index + 1)
            video_path = paths.video(beat_num)
            audio_path = paths.audio(beat_num)
            if not video_path.exists():
                continue
            duration_probe = run_checked(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=duration",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    str(video_path),
                ],
                default_timeout_seconds=30,
            )
            try:
                video_duration = float(duration_probe.stdout.strip())
            except ValueError as exc:
                raise RuntimeError("Cannot determine video stream duration") from exc
            if duration_probe.returncode != 0 or not 0 < video_duration < float("inf"):
                raise RuntimeError("Cannot determine video stream duration")
            clip_path = tmp_dir / f"beat_{beat_num:04d}.mp4"
            manager.update_progress_for_project(
                ctx,
                "compose_episode",
                episode,
                progress=index / max(1, len(beats)),
                current_task=f"合成 Beat {beat_num}...",
            )
            cmd = ["ffmpeg", "-y", "-i", str(video_path)]
            has_embedded_audio = False
            if audio_path.exists():
                cmd.extend(["-i", str(audio_path)])
                cmd.extend(
                    [
                        "-map",
                        "0:v:0",
                        "-map",
                        "1:a:0",
                        "-c:v",
                        "libx264",
                        "-preset",
                        "fast",
                        "-crf",
                        "23",
                        "-c:a",
                        "aac",
                        "-b:a",
                        "128k",
                        "-pix_fmt",
                        "yuv420p",
                        "-af",
                        "apad",
                        "-shortest",
                    ]
                )
                manager.update_progress_for_project(
                    ctx,
                    "compose_episode",
                    episode,
                    logs=[f"Beat {beat_num} 使用独立音频: {audio_path.name}"],
                )
            else:
                has_embedded_audio = _video_has_audio_stream(
                    video_path,
                    timeout_seconds=subprocess_timeout(30),
                )
                check_cancel()
            if has_embedded_audio:
                cmd.extend(
                    [
                        "-map",
                        "0:v:0",
                        "-map",
                        "0:a:0",
                        "-c:v",
                        "libx264",
                        "-preset",
                        "fast",
                        "-crf",
                        "23",
                        "-c:a",
                        "aac",
                        "-b:a",
                        "128k",
                        "-pix_fmt",
                        "yuv420p",
                        "-af",
                        "apad",
                        "-shortest",
                    ]
                )
                manager.update_progress_for_project(
                    ctx,
                    "compose_episode",
                    episode,
                    logs=[f"Beat {beat_num} 使用视频内置音轨"],
                )
            elif not audio_path.exists():
                cmd.extend(
                    [
                        "-f",
                        "lavfi",
                        "-i",
                        "anullsrc=r=44100:cl=stereo",
                        "-map",
                        "0:v:0",
                        "-map",
                        "1:a:0",
                        "-c:v",
                        "libx264",
                        "-preset",
                        "fast",
                        "-crf",
                        "23",
                        "-c:a",
                        "aac",
                        "-b:a",
                        "128k",
                        "-pix_fmt",
                        "yuv420p",
                        "-shortest",
                    ]
                )
            # Bound padded audio explicitly; -shortest can retain buffered audio
            # beyond the last video frame on some FFmpeg builds.
            cmd.extend(["-t", str(video_duration), str(clip_path)])
            result = run_checked(cmd, default_timeout_seconds=30 * 60)
            check_cancel()
            if result.returncode == 0:
                video_clips.append(str(clip_path))
            else:
                manager.update_progress_for_project(
                    ctx,
                    "compose_episode",
                    episode,
                    logs=[f"Beat {beat_num} 合成失败: {result.stderr[:500]}"],
                )

        if not video_clips:
            raise RuntimeError("没有可用的视频片段")

        check_cancel()
        cmd = ["ffmpeg", "-y"]
        for clip in video_clips:
            cmd.extend(["-i", clip])
        filter_parts = []
        for index in range(len(video_clips)):
            filter_parts.append(
                f"[{index}:v]scale={target_width}:{target_height}:"
                f"force_original_aspect_ratio=decrease,"
                f"pad={target_width}:{target_height}:(ow-iw)/2:(oh-ih)/2:black,"
                f"setsar=1,format=yuv420p[v{index}]"
            )
            filter_parts.append(f"[{index}:a]aresample=44100[a{index}]")
        concat_inputs = "".join(
            f"[v{index}][a{index}]" for index in range(len(video_clips))
        )
        filter_parts.append(
            f"{concat_inputs}concat=n={len(video_clips)}:v=1:a=1[outv][outa]"
        )
        cmd.extend(
            [
                "-filter_complex",
                ";".join(filter_parts),
                "-map",
                "[outv]",
                "-map",
                "[outa]",
                "-c:v",
                "libx264",
                "-preset",
                "fast",
                "-crf",
                "23",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
                str(output_path),
            ]
        )
        result = run_checked(cmd, default_timeout_seconds=30 * 60)
        check_cancel()
        if result.returncode != 0:
            raise RuntimeError(f"拼接失败: {result.stderr[:500]}")

    return {
        "video_path": output_path.as_posix(),
        "add_subtitles_requested": add_subtitles,
    }


register_project_task_runner("compose_episode", run_compose_episode)


async def _run_global_optimize_video_async(
    envelope: dict[str, Any],
    ctx: ProjectContext,
) -> dict[str, Any]:
    import os

    from novelvideo.agents.global_video_optimizer import (
        get_global_video_optimizer,
        prepare_global_optimizer_input,
    )
    from novelvideo.cognee import CogneeStore
    from novelvideo.utils.path_resolver import PathResolver

    payload = envelope.get("payload") or {}
    episode = int(envelope.get("episode") or payload.get("episode") or 0)
    beats = list(payload.get("beats") or [])
    characters = list(payload.get("characters") or [])
    output_dir = str(payload.get("output_dir") or ctx.output_dir)
    language = str(payload.get("language") or "zh")
    manager = get_task_manager()

    def log(message: str, *, progress: float | None = None) -> None:
        manager.update_progress_for_project(
            ctx,
            "global_optimize_video",
            episode,
            progress=progress,
            current_task=message,
            logs=[message],
        )

    log("开始全局视频提示词优化（仅 first_frame）...", progress=0.02)
    store = CogneeStore(
        ctx.owner_project_label,
        output_dir=output_dir,
        state_dir=str(ctx.state_dir),
    )
    try:
        await store.initialize()
        await store.load_graph_state()

        sketch_paths, color_map, _total_beats = prepare_global_optimizer_input(
            beats=beats,
            characters=characters,
            output_dir=output_dir,
            episode=episode,
            project=ctx.project_name,
        )
        if not sketch_paths:
            raise RuntimeError("找不到草图网格，请先生成草图")

        resolver = PathResolver(output_dir, episode)
        sketches_dir = str(resolver.sketches_dir())
        optimizer = get_global_video_optimizer()
        sorted_beats = sorted(beats, key=lambda beat: beat.get("beat_number", 0))
        updated_count = 0
        failure_messages: list[str] = []
        prev_prompt = None

        for index, beat in enumerate(sorted_beats):
            beat_num = int(beat.get("beat_number") or 0)
            log(
                f"Beat {beat_num}/{len(sorted_beats)}: 生成视频提示词...",
                progress=0.2 + 0.7 * index / max(1, len(sorted_beats)),
            )
            sketch_path = None
            for ext in ("png", "jpg"):
                candidate = os.path.join(sketches_dir, f"beat_{beat_num:02d}.{ext}")
                if os.path.exists(candidate):
                    sketch_path = candidate
                    break
            if not sketch_path:
                log(f"Beat {beat_num}: 无草图帧，跳过")
                continue

            prev_beat = sorted_beats[index - 1] if index > 0 else None
            next_beat = (
                sorted_beats[index + 1] if index < len(sorted_beats) - 1 else None
            )
            try:
                result = await optimizer.optimize_single_beat(
                    beat=beat,
                    sketch_image_path=sketch_path,
                    character_color_map=color_map,
                    language=language,
                    prev_beat=prev_beat,
                    next_beat=next_beat,
                    prev_prompt=prev_prompt,
                    total_beats=len(sorted_beats),
                )
                prompt = result["prompt"]
                beat["video_mode"] = "first_frame"
                beat["video_prompt"] = prompt
                beat["keyframe_prompt"] = None
                await store.update_beat_asset(
                    episode_number=episode,
                    beat_number=beat_num,
                    video_mode="first_frame",
                    video_prompt=prompt,
                    keyframe_prompt=None,
                )
                updated_count += 1
                prev_prompt = prompt
            except Exception as exc:  # noqa: BLE001
                failure_messages.append(f"Beat {beat_num}: {exc}")
                log(f"Beat {beat_num}: 生成失败 ({exc})")

        if updated_count == 0:
            error = f"全局优化失败：0/{len(sorted_beats)} 个 Beat 生成成功"
            if failure_messages:
                error = f"{error}；最后错误：{failure_messages[-1]}"
            raise RuntimeError(error)

        log(
            f"全局优化完成：成功更新 {updated_count}/{len(sorted_beats)} 个 Beat",
            progress=1.0,
        )
        return {"optimized": updated_count, "beats": beats}
    finally:
        await store.close()


def run_global_optimize_video(
    envelope: dict[str, Any], ctx: ProjectContext
) -> dict[str, Any]:
    return asyncio.run(
        await_envelope_with_cancel_watch(
            _run_global_optimize_video_async(envelope, ctx),
            envelope,
            task_type="global_optimize_video",
        )
    )


register_project_task_runner("global_optimize_video", run_global_optimize_video)


def _omni_video_edit_hint(payload: dict[str, Any], error: Exception) -> str | None:
    mode = str(payload.get("gen_mode") or "").strip()
    if mode not in {"all_reference", "allReference"}:
        return None
    if not any(
        str(item.get("type") or "").lower() == "video"
        for item in payload.get("reference_items") or []
        if isinstance(item, dict)
    ):
        return None
    message = str(error).lower().replace("`", "")
    if not all(
        marker in message
        for marker in (
            "seedance identified your task as video editing",
            "ratio must be adaptive",
            "duration must be -1",
        )
    ):
        return None
    return (
        "Seedance 将该提示词判定为视频编辑，输出比例和时长需跟随源视频。"
        "请改用「视频编辑」模式，或改写提示词以明确生成新视频。"
        "用于编辑的源视频需为 4–30 秒。"
    )


async def _run_freezone_video_gen_async(
    envelope: dict[str, Any], ctx: ProjectContext
) -> dict[str, Any]:
    from novelvideo.api.deps import make_static_url_for_context
    from novelvideo.freezone.jobs import ensure_freezone_dirs, run_freezone_video_gen
    from novelvideo.freezone.video_submission import (
        VideoSubmissionInProgress,
        VideoSubmissionUnknown,
    )

    payload = envelope.get("payload") or {}
    job_id = str(payload["job_id"])
    project_dir = Path(str(payload.get("project_dir") or ctx.output_dir))
    ensure_freezone_dirs(project_dir)

    manager = get_task_manager()
    manager.update_progress_for_project(
        ctx,
        "freezone_video_gen",
        0,
        scope=job_id,
        progress=0.1,
        current_task="调用视频生成器...",
        logs=["开始 freezone 视频生成"],
    )

    trusted_context = envelope.get("__trusted_egress_context")
    video_leaf = run_freezone_video_gen
    submission_kwargs = {
        "allow_new_video_submission": payload.get("video_submission_version") == 1,
        "video_resume": envelope.get("__video_resume"),
        "accepted_job_receipt": VideoReceiptRef(ctx, job_id),
    }
    if envelope.get("__poll_video_once"):
        submission_kwargs["poll_once"] = True
    trusted_kwargs = submission_kwargs
    if trusted_context is not None and trusted_context.billing_principal.kind in {
        "organization",
        "local",
    }:
        from novelvideo.freezone.video_node import run_trusted_freezone_video_gen

        video_leaf = run_trusted_freezone_video_gen
        trusted_kwargs = {
            "egress_context": trusted_context,
            "task_type": str(envelope.get("task_type") or "freezone_video_gen"),
            "episode": int(envelope.get("episode") or 0),
            "beat_num": int(envelope.get("beat_num") or 0),
            "scope": str(envelope.get("scope") or job_id),
        }

        if trusted_context.billing_principal.kind == "local" and envelope.get(
            "__video_resume"
        ):
            trusted_kwargs.update(submission_kwargs)

    try:
        out_path = await video_leaf(
            project_dir=project_dir,
            job_id=job_id,
            prompt=str(payload.get("prompt") or ""),
            reference_items=payload.get("reference_items") or None,
            aspect_ratio=str(payload.get("aspect_ratio") or "16:9"),
            resolution=str(payload.get("resolution") or "720p"),
            duration_seconds=int(payload.get("duration_seconds") or 5),
            generate_audio=bool(payload.get("generate_audio")),
            human_review=bool(payload.get("human_review")),
            scene_optimize=str(payload.get("scene_optimize") or ""),
            backend=str(payload.get("backend") or ""),
            last_frame_path=payload.get("last_frame_path"),
            audio_setting=payload.get("audio_setting") or None,
            gen_mode=payload.get("gen_mode") or None,
            model_params=payload.get("model_params") or None,
            request_schema=payload.get("request_schema") or None,
            **trusted_kwargs,
        )
    except (VideoSubmissionInProgress, VideoSubmissionUnknown):
        raise
    except Exception as exc:
        user_hint = _omni_video_edit_hint(payload, exc)
        _append_freezone_video_node_history(
            ctx=ctx,
            project_dir=project_dir,
            payload=payload,
            job_id=job_id,
            error=user_hint or str(exc),
        )
        if user_hint:
            raise RuntimeError(user_hint) from exc
        raise

    rel = out_path.relative_to(project_dir).as_posix()
    result = {
        "job_id": job_id,
        "output_path": str(out_path),
        "output_url": make_static_url_for_context(ctx, rel),
    }
    if bool(payload.get("image_animate_gif")):
        from novelvideo.task_backend.client import enqueue_project_task

        gif_job_id = f"{job_id}-gif"
        try:
            queued = await enqueue_project_task(
                ctx,
                task_type="freezone_image_animate_gif",
                product_surface="freezone",
                queue_kind="ffmpeg",
                episode=0,
                scope=gif_job_id,
                payload={
                    "job_id": gif_job_id,
                    "project_dir": str(project_dir),
                    "video_path": str(out_path),
                },
            )
            result.update(
                {
                    "gif_task_type": "freezone_image_animate_gif",
                    "gif_job_id": gif_job_id,
                    "gif_task_key": project_task_state_key(
                        "freezone_image_animate_gif", ctx.project_id, 0, scope=gif_job_id
                    ),
                    "gif_queue": queued.queue,
                }
            )
        except Exception as exc:
            # Preserve the paid video so the canvas can retry only local conversion.
            logger.warning(
                "automatic GIF dispatch failed project=%s video_job=%s: %s",
                ctx.project_id,
                job_id,
                exc,
            )
            result["gif_enqueue_error"] = "GIF 转换任务未能启动，请重试转换。"
    recovery = envelope.get("__video_resume")
    history_record = await _append_delivered_video_history(
        submission_kwargs["accepted_job_receipt"] if recovery else None,
        ctx=ctx,
        project_dir=project_dir,
        payload=payload,
        job_id=job_id,
        result=result,
    )
    if history_record:
        result["generation_history_record"] = history_record
    return result


async def _run_video_until_stopped(envelope, ctx, runner):
    run = await_envelope_with_cancel_watch(
        runner(envelope, ctx), envelope, task_type=envelope["task_type"]
    )
    signal = envelope.get("__local_recovery_stop")
    if signal is None:
        return await run

    from novelvideo.freezone.video_submission import VideoSubmissionUnknown

    worker = asyncio.create_task(run)
    try:
        done, _ = await asyncio.wait(
            (worker, asyncio.wrap_future(signal)), return_when=asyncio.FIRST_COMPLETED
        )
        if worker in done:
            return await worker
        if envelope["task_type"] == "single_video":
            from novelvideo.freezone.video_submission import single_video_job_id

            job_id = single_video_job_id(envelope["__run_task_id"], envelope["episode"], envelope["beat_num"])
        else:
            job_id = envelope["payload"]["job_id"]
        raise VideoSubmissionUnknown(job_id, "recovery_interrupted")
    finally:
        if not worker.done():
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)


def run_freezone_video_gen(
    envelope: dict[str, Any], ctx: ProjectContext
) -> dict[str, Any]:
    return asyncio.run(_run_video_until_stopped(envelope, ctx, _run_freezone_video_gen_async))


register_project_task_runner(
    "freezone_video_gen", run_freezone_video_gen, requires_home_node=False
)
