"""Carry project-relative library inputs between an API request and a task worker."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from copy import copy, deepcopy
from pathlib import Path
from typing import Any

from novelvideo.freezone.library_files import library_file_scope, resolve_library_file

# Each resolver lookup associates its local working copy with the originating
# project path. The dictionary is shared with threads spawned by asyncio.to_thread.
_input_paths: ContextVar[dict[Path, dict[str, str]] | None] = ContextVar(
    "library_task_inputs", default=None
)
_MANIFEST = "_library_input_slots"


@contextmanager
def library_request_scope():
    token = _input_paths.set({})
    try:
        with library_file_scope():
            yield
    finally:
        _input_paths.reset(token)


class LibraryRequestMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            with library_request_scope():
                return await self.app(scope, receive, send)
        return await self.app(scope, receive, send)


def remember_library_path(root: Path, logical: Path, local: Path) -> None:
    paths = _input_paths.get()
    if paths is not None:
        root = root.resolve()
        known = paths.setdefault(root, {})
        relative = logical.relative_to(root).as_posix()
        known[str(local)] = relative
        known[str(local.resolve())] = relative


def library_input_for(root: Path, local: Path) -> str | None:
    paths = _input_paths.get()
    return paths.get(root.resolve(), {}).get(str(local)) if paths else None


# Enumerate only the task contracts that consume files. Never substitute into
# user text, provider parameters, output destinations or a nested arbitrary object.
_INPUT_FIELDS = (
    "source_path", "video_path", "image_path", "audio_path", "base_path", "mask_path",
    "last_frame_path", "control_frame_path", "render_anchor_path", "pano_path",
)
_INPUT_LISTS = (
    "reference_paths", "extra_reference_paths", "character_image_paths", "frame_paths",
)


def _slots(payload: dict) -> Iterator[tuple[str, Any, Any]]:
    for field in _INPUT_FIELDS:
        if isinstance(payload.get(field), str):
            yield field, payload, field
    for field in _INPUT_LISTS:
        entries = payload.get(field)
        if isinstance(entries, list):
            for i, path in enumerate(entries):
                if isinstance(path, str):
                    yield f"{field}/{i}", entries, i
    params = payload.get("params")
    if isinstance(params, dict):
        for field in ("image_path", "pano_path", "master_path", "reverse_master_path"):
            if isinstance(params.get(field), str):
                yield f"params/{field}", params, field
    for index, ref in enumerate(payload.get("reference_items") or []):
        if isinstance(ref, dict) and isinstance(ref.get("path"), str):
            yield f"reference_items/{index}/path", ref, "path"
    for t, track in enumerate(payload.get("tracks") or []):
        if isinstance(track, dict):
            for i, item in enumerate(track.get("items") or []):
                if isinstance(item, dict) and isinstance(item.get("source_path"), str):
                    yield f"tracks/{t}/items/{i}/source_path", item, "source_path"
    config = payload.get("config")
    if isinstance(config, dict):
        sketch_paths = config.get("canvas_sketch_paths") or {}
        if isinstance(sketch_paths, dict):
            for beat, path in sketch_paths.items():
                if isinstance(beat, str) and beat.isdigit() and isinstance(path, str):
                    yield f"config/canvas_sketch_paths/{beat}", sketch_paths, beat
        for field in ("canvas_identity_refs", "canvas_scene_refs", "canvas_prop_refs"):
            for i, ref in enumerate(config.get(field) or []):
                if isinstance(ref, dict) and isinstance(ref.get("image_path"), str):
                    yield f"config/{field}/{i}/image_path", ref, "image_path"


def prepare_library_inputs(payload: dict, ctx) -> dict:
    if _MANIFEST in payload:
        raise ValueError("Unexpected library input manifest")
    paths = _input_paths.get()
    if not paths:
        return payload
    known = paths.get(Path(ctx.output_dir).resolve(), {})
    prepared = deepcopy(payload)
    manifest = []
    for name, holder, key in _slots(prepared):
        if (relative := known.get(holder[key])) is not None:
            holder[key] = relative
            manifest.append(name)
    # New task types must declare their media fields before sending cache paths.
    # This also rejects accidentally carrying a path resolved for a different project.
    pending = [prepared]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            pending.extend(item.values())
        elif isinstance(item, (list, tuple)):
            pending.extend(item)
        elif isinstance(item, str) and any(item in recorded for recorded in paths.values()):
            raise ValueError("Unexpected library file in task payload")
    if manifest:
        prepared[_MANIFEST] = sorted(manifest)
        return prepared
    return payload


@contextmanager
def materialize_library_inputs(envelope: dict, ctx):
    """Keep all inputs leased through completion, including nested async model calls."""
    with library_request_scope():
        payload = envelope.get("payload") or {}
        if _MANIFEST not in payload:
            yield envelope
            return
        payload = deepcopy(payload)
        manifest = payload.pop(_MANIFEST)
        if not isinstance(manifest, list) or not all(isinstance(name, str) for name in manifest):
            raise ValueError("Invalid library input manifest")
        if not manifest or len(manifest) != len(set(manifest)):
            raise ValueError("Invalid library input manifest")
        slots = {name: (holder, key) for name, holder, key in _slots(payload)}
        root = Path(ctx.output_dir).resolve()
        materialized: dict[str, str] = {}
        for name in manifest:
            if name not in slots:
                raise ValueError("Unknown library input field")
            holder, key = slots[name]
            relative = holder[key]
            if not isinstance(relative, str) or not relative.startswith(
                ("freezone/_oss/", "freezone/_uploads/")
            ) or "\\" in relative or any(part in ("", ".", "..") for part in relative.split("/")):
                raise ValueError("Invalid library input path")
            if relative not in materialized:
                logical = root / relative
                if logical.resolve() != logical:
                    raise ValueError("Invalid library input path")
                local = resolve_library_file(root, logical, redirect=False)
                if not isinstance(local, Path) or not local.is_file():
                    raise FileNotFoundError(f"Library input is unavailable: {relative}")
                remember_library_path(root, logical, local)
                materialized[relative] = str(local)
            holder[key] = materialized[relative]
        # Preserve the type and verified identity attached by the task core.
        worker_envelope = copy(envelope)
        worker_envelope["payload"] = payload
        yield worker_envelope
