"""Per-node Freezone generation history storage.

The canvas graph is still owned by the frontend.  This module keeps a small
backend-side append-only history keyed by (canvas_id, node_id) so a frontend can
later recover completed/failed generation attempts without bloating canvas JSON.
"""

from __future__ import annotations

import copy
import hashlib
import heapq
import json
import logging
import os
import re
import sqlite3
import threading
import time
from collections import deque
from collections.abc import Iterator
from contextlib import ExitStack, closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from novelvideo.freezone.paths import (
    CANVAS_ID_RE,
    freezone_root,
    project_path_for_url,
)

# Imported as a module, not by name: the prewarm call below must resolve through
# it at call time. Import-safe without Pillow — the renderer loads PIL lazily.
from novelvideo.utils import thumbnails

logger = logging.getLogger("novelvideo.freezone.history")

_SAFE_ID_RE = re.compile(r"[^a-zA-Z0-9_.-]+")
_DEFAULT_LIMIT = 100

# Cap the prompt stored per history attempt. An uncapped prompt would bloat
# disk and the read response
# on heavily-regenerated nodes. The frontend only needs enough to identify the
# version, not the full multi-KB prompt.
MAX_HISTORY_PROMPT_CHARS = 4000
HISTORY_IDEMPOTENCY_LIMIT = 50
HISTORY_IDEMPOTENCY_TTL_SECONDS = 24 * 60 * 60

# Retention. Every write takes the node's history lock. A file is rewritten in
# place, without deleted records and their tombstones, keeping the newest
# HISTORY_RETENTION_RECORDS live records (the most the per-node API returns).
# The rewrite runs once the file passes HISTORY_COMPACT_AT_BYTES *and* twice the
# estimated size of the records it keeps, so nodes with large records (story
# scripts carry their rows) still keep a full page and do not rewrite on every
# append.
HISTORY_RETENTION_RECORDS = 500
HISTORY_COMPACT_AT_BYTES = 1024 * 1024
_HISTORY_SIZE_SAMPLE_BYTES = 256 * 1024


def build_node_history_record(
    *,
    task_type: str,
    job_id: str,
    task_key: str,
    status: str,
    media_type: str,
    result: dict[str, Any] | None = None,
    error: str | None = None,
    prompt: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the canonical per-node generation-history record.

    Single owner of the record schema so every producer (image/text/video
    runners, the API-route helper, 3GS) stays consistent — a new field is added
    here once instead of in each call site. ``prompt`` is the text that produced
    this version; it is capped (see ``MAX_HISTORY_PROMPT_CHARS``) and is the
    field the frontend reads to show each version's own prompt.
    """
    record: dict[str, Any] = {
        "id": f"{task_type}:{job_id}",
        "task_type": task_type,
        "task_key": task_key,
        "job_id": job_id,
        "status": status,
        "media_type": media_type,
        **(extra or {}),
        "result": copy.deepcopy(result) if result else None,
        "error": error,
    }
    prompt = str(prompt or "").strip()
    if prompt:
        record["prompt"] = prompt[:MAX_HISTORY_PROMPT_CHARS]
    return record


def _safe_part(value: str) -> str:
    text = _SAFE_ID_RE.sub("_", str(value or "").strip()).strip("._-")
    return text[:128] or "unknown"


def generation_history_dir(project_dir: Path) -> Path:
    return freezone_root(project_dir) / "_generation_history"


def generation_history_path(project_dir: Path, canvas_id: str, node_id: str) -> Path:
    canvas = canvas_id.strip() or "default"
    if not CANVAS_ID_RE.match(canvas):
        raise ValueError(f"invalid canvas_id: {canvas_id!r}")
    node = _safe_part(node_id)
    return generation_history_dir(project_dir) / canvas / f"{node}.jsonl"


def append_generation_history(
    *,
    project_dir: Path,
    canvas_id: str | None,
    node_id: str | None,
    record: dict[str, Any],
    idempotency_key: str | None = None,
) -> dict[str, Any] | None:
    """Append one generation attempt for a canvas node.

    Returns the normalized record, or None when no node_id is supplied.  Missing
    node_id means the caller is an older frontend or a non-node job.
    """

    if not node_id:
        return None
    normalized = {
        "schema_version": 1,
        "canvas_id": canvas_id or "default",
        "node_id": node_id,
        "recorded_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        **record,
    }
    path = generation_history_path(project_dir, normalized["canvas_id"], node_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    project_dir = Path(project_dir)
    if idempotency_key is not None:
        key = str(idempotency_key).strip()
        if not key or len(key) > 512:
            raise ValueError("invalid generation history idempotency key")
        return _append_generation_history_once(
            project_dir=project_dir,
            path=path,
            node_id=node_id,
            normalized=normalized,
            key=key,
        )
    from novelvideo.freezone.canvas_lock import CanvasLockBusy

    appended = False
    try:
        with _history_write_lock(project_dir, path) as guard:
            guard.reassert()
            _append_line(path, normalized)
            appended = True
            _compact_if_large(path, fence=guard.reassert)
    except CanvasLockBusy:
        # The lock only guards compaction. A generation that already succeeded
        # must not fail over its history line: append unlocked and leave the
        # compaction to the next write. A wait this long means the holder is
        # stuck, not mid-rewrite, so the unlocked append is not lost.
        logger.warning("history lock busy for %s; appending without compaction", path)
        if not appended:
            _append_line(path, normalized)
    prewarm_history_thumbnail(project_dir, normalized)
    return normalized


def _history_write_lock(project_dir: Path, path: Path):
    """The per-file lock every history write holds, so compaction never drops an append."""
    from novelvideo.ports import get_canvas_write_mutex

    key = f"{path.parent.name}/{path.name}"
    lock_id = "history_" + hashlib.sha256(key.encode()).hexdigest()[:40]
    return get_canvas_write_mutex().write_mutex(project_dir, lock_id)


def _append_line(path: Path, value: dict[str, Any], *, fsync: bool = False) -> None:
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n")
        if fsync:
            stream.flush()
            os.fsync(stream.fileno())


def _average_line_bytes(path: Path, size: int) -> int:
    """Estimate one record's size from the file's tail, without reading it all."""
    with path.open("rb") as stream:
        stream.seek(max(0, size - _HISTORY_SIZE_SAMPLE_BYTES))
        sample = stream.read()
    return max(1, len(sample) // max(1, sample.count(b"\n")))


def _compact_if_large(path: Path, *, fence) -> bool:
    """Rewrite an oversized history file down to its newest live records.

    Caller holds the node's history lock. Returns True when the file was rewritten.
    """
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        return False
    if size <= HISTORY_COMPACT_AT_BYTES:
        return False
    if size <= 2 * HISTORY_RETENTION_RECORDS * _average_line_bytes(path, size):
        return False
    kept = [
        json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        for record in deque(_read_history_file(path), maxlen=HISTORY_RETENTION_RECORDS)
    ]
    tmp = path.with_name(f".{path.name}.{os.getpid()}.compact.tmp")
    try:
        with tmp.open("w", encoding="utf-8") as stream:
            stream.writelines(kept)
            stream.flush()
            os.fsync(stream.fileno())
        fence()
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    return True


def _history_idempotency_path(path: Path) -> Path:
    return path.with_name(path.name + ".idempotency.json")


def _recent_history_idempotency_entries(path: Path, now: float) -> list[dict]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return []
    entries = payload.get("entries") if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        return []
    fresh = [
        entry
        for entry in entries
        if isinstance(entry, dict)
        and isinstance(entry.get("key"), str)
        and isinstance(entry.get("seen_at"), (int, float))
        and now - float(entry["seen_at"]) <= HISTORY_IDEMPOTENCY_TTL_SECONDS
    ]
    fresh.sort(key=lambda entry: float(entry["seen_at"]), reverse=True)
    return fresh[:HISTORY_IDEMPOTENCY_LIMIT]


def _last_history_record_id(path: Path) -> str | None:
    """Read only a bounded tail to recover an append-before-index crash."""
    try:
        with path.open("rb") as stream:
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            stream.seek(max(0, size - 65536))
            lines = stream.read().splitlines()
    except FileNotFoundError:
        return None
    for line in reversed(lines):
        try:
            value = json.loads(line)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if isinstance(value, dict) and isinstance(value.get("id"), str):
            return value["id"]
    return None


def _append_generation_history_once(
    *,
    project_dir: Path,
    path: Path,
    node_id: str,
    normalized: dict[str, Any],
    key: str,
) -> dict[str, Any]:
    from novelvideo.freezone.canvas_store import atomic_write_json

    with _history_write_lock(project_dir, path) as guard:
        index_path = _history_idempotency_path(path)
        now = time.time()
        entries = _recent_history_idempotency_entries(index_path, now)
        if any(entry["key"] == key for entry in entries):
            return normalized
        if _last_history_record_id(path) != key:
            guard.reassert()
            _append_line(path, normalized, fsync=True)
            _compact_if_large(path, fence=guard.reassert)
            prewarm_history_thumbnail(project_dir, normalized)
        entries = [entry for entry in entries if entry["key"] != key]
        entries.insert(0, {"key": key, "seen_at": now})
        atomic_write_json(
            index_path,
            {"entries": entries[:HISTORY_IDEMPOTENCY_LIMIT]},
            fence=guard.reassert,
        )
    return normalized


# Keep this allowlist aligned with the one generated image the history strip
# displays. Video, audio, 3D and text records do not enter this path.
_IMAGE_OUTPUT_KEYS = ("output_url", "image_url", "master_url", "url")


def prewarm_history_thumbnail(project_dir: Path, record: dict[str, Any]) -> int:
    """Queue one 320px thumbnail for a newly written history record.

    This is intentionally narrow: one record produces at most one background
    job and only the ``thumb`` variant. Existing records are never scanned or
    backfilled while being read, so opening a large history cannot fan out into
    CPU-bound image decodes. Best-effort and never allowed to break the history
    write.
    """

    if (
        record.get("status") not in {"completed", "succeeded"}
        or record.get("media_type") != "image"
    ):
        return 0

    result = record.get("result")
    if not isinstance(result, dict):
        return 0

    try:
        for key in _IMAGE_OUTPUT_KEYS:
            value = result.get(key)
            if not isinstance(value, str):
                continue
            url = value.strip()
            if not url or not thumbnails.is_thumbnailable(Path(urlsplit(url).path)):
                continue
            try:
                # This cache only accepts paths inside the project directory.
                source = project_path_for_url(url, project_dir)
            except (OSError, ValueError):
                continue
            return thumbnails.prewarm(project_dir, source, ["thumb"])
    except Exception:
        logger.debug(
            "thumbnail prewarm skipped for %s", record.get("id"), exc_info=True
        )
    return 0


@dataclass
class _HistoryScan:
    files: int = 0
    records: int = 0
    bytes_read: int = 0


class HistoryScanLimit(Exception):
    """A bounded reader could not establish the complete tombstone snapshot."""


@dataclass(frozen=True)
class HistoryScanLimits:
    file_bytes: int
    line_bytes: int
    lines: int


# Remember only rejected inode versions, never delivery decisions or history content.
_rejected_snapshots = deque(maxlen=128)
_rejected_lock = threading.Lock()


def _defer_history_snapshot(version, reason):
    from novelvideo.freezone.workflow_diagnostics import workflow_log_context

    with _rejected_lock:
        if version in _rejected_snapshots:
            raise HistoryScanLimit("snapshot")
        _rejected_snapshots.append(version)
    logger.warning("workflow_history stage=history_scan_deferred reason=%s %s",
                   reason, workflow_log_context())
    raise HistoryScanLimit(reason)


def _read_history_file(
    path: Path, scan: _HistoryScan | None = None, limits: HistoryScanLimits | None = None,
) -> Iterator[dict[str, Any]]:
    """Stream a single inode snapshot, applying tombstones anywhere in that snapshot."""
    with ExitStack() as stack:
        try:
            stream = stack.enter_context(path.open("rb"))
        except FileNotFoundError:
            return
        info = os.fstat(stream.fileno())
        end = info.st_size
        if scan is not None:
            scan.files += 1
        if limits is not None:
            version = (info.st_dev, info.st_ino, end, info.st_mtime_ns, info.st_ctime_ns, limits)
            with _rejected_lock:
                if version in _rejected_snapshots:
                    raise HistoryScanLimit("snapshot")
            if end > limits.file_bytes:
                _defer_history_snapshot(version, "file_bytes")

        def rows(*, tombstones_only: bool = False):
            stream.seek(0)
            remaining = end
            lines = 0
            while remaining:
                if limits is None:
                    line = stream.readline(remaining)
                else:
                    lines += 1
                    if lines > limits.lines:
                        _defer_history_snapshot(version, "lines")
                    line = stream.readline(min(remaining, limits.line_bytes + 1))
                if not line:
                    break
                remaining -= len(line)
                if scan is not None:
                    scan.bytes_read += len(line)
                    if not tombstones_only:
                        scan.records += 1
                if limits is not None and len(line) > limits.line_bytes:
                    _defer_history_snapshot(version, "line_bytes")
                if tombstones_only and b'"_deleted_record_id"' not in line and b"\\u" not in line:
                    continue
                try:
                    value = json.loads(line)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if isinstance(value, dict):
                    yield value

        # Tombstones apply even to subsequent records with the same ID. Spill
        # the index to a temporary database so a legacy file with many deletes
        # cannot consume one Python object per tombstone.
        deleted = None
        for value in rows(tombstones_only=True):
            key = value.get("_deleted_record_id")
            if isinstance(key, str) and key:
                if deleted is None:
                    deleted = stack.enter_context(closing(sqlite3.connect("")))
                    deleted.execute("CREATE TABLE tombstone (id TEXT PRIMARY KEY) WITHOUT ROWID")
                deleted.execute("INSERT OR IGNORE INTO tombstone VALUES (?)", (key,))
        for value in rows():
            key = value.get("_deleted_record_id")
            if isinstance(key, str) and key:
                continue
            record_id = value.get("id")
            if deleted is not None and isinstance(record_id, str):
                if deleted.execute("SELECT 1 FROM tombstone WHERE id=?", (record_id,)).fetchone():
                    continue
            yield value


def delete_generation_history_record(
    *,
    project_dir: Path,
    canvas_id: str,
    node_id: str,
    record_id: str,
) -> bool:
    """Hide one history record by appending a tombstone that all readers apply.

    The tombstone and the record it hides are dropped at the next compaction
    (see HISTORY_RETENTION_RECORDS). The generated media itself is deliberately
    retained: another canvas node may still reference the same output URL.
    """

    normalized_record_id = str(record_id or "").strip()
    if not normalized_record_id:
        raise ValueError("record_id is required")
    path = generation_history_path(project_dir, canvas_id, node_id)
    with _history_write_lock(Path(project_dir), path) as guard:
        if not any(
            record.get("id") == normalized_record_id
            for record in _read_history_file(path)
        ):
            return False
        guard.reassert()
        _append_line(path, {"_deleted_record_id": normalized_record_id})
    return True


def read_generation_history(
    *,
    project_dir: Path,
    canvas_id: str,
    node_id: str,
    limit: int = _DEFAULT_LIMIT,
) -> list[dict[str, Any]]:
    records = _read_history_file(
        generation_history_path(project_dir, canvas_id, node_id)
    )
    if limit <= 0:
        return list(records)
    return list(deque(records, maxlen=limit))


def read_canvas_generation_history(
    *,
    project_dir: Path,
    canvas_id: str,
    limit: int = _DEFAULT_LIMIT,
) -> list[dict[str, Any]]:
    """Aggregate every node's generation history for a whole canvas.

    Reads all per-node JSONL files under the canvas history dir and merges them,
    newest first. Unlike the per-node read, this is *not* scoped to nodes still
    present on the canvas — a node deleted from the canvas keeps its history file,
    so its past attempts stay recoverable here. Malformed lines/files are skipped.
    """
    records = iter_canvas_history_records(project_dir, canvas_id)

    def timestamp(record: dict[str, Any]) -> str:
        return str(record.get("recorded_at") or "")

    if limit <= 0:
        return sorted(records, key=timestamp, reverse=True)
    return heapq.nlargest(limit, records, key=timestamp)


def iter_canvas_history_records(
    project_dir: Path, canvas_id: str, *, node_ids=None, limits: HistoryScanLimits | None = None,
):
    """Stream retained records; recovery only needs files for admitted actions."""
    from novelvideo.freezone.workflow_diagnostics import workflow_log_context, worker_peak_rss_bytes

    canvas = (canvas_id or "").strip() or "default"
    if not CANVAS_ID_RE.match(canvas):
        raise ValueError(f"invalid canvas_id: {canvas_id!r}")
    if node_ids is None:
        paths = (generation_history_dir(project_dir) / canvas).glob("*.jsonl")
    else:
        paths = sorted({generation_history_path(project_dir, canvas, node) for node in node_ids})
    started = time.monotonic()
    scan = _HistoryScan()
    try:
        for path in paths:
            yield from _read_history_file(path, scan, limits)
    finally:
        logger.info(
            "workflow_history stage=history_scan %s scan_files=%d scan_records=%d "
            "read_bytes=%d duration_ms=%.1f pid=%d worker_peak_rss_bytes=%s",
            workflow_log_context(), scan.files, scan.records, scan.bytes_read,
            (time.monotonic() - started) * 1000, os.getpid(), worker_peak_rss_bytes(),
        )
