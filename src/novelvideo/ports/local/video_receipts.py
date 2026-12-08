"""Local file storage for video acceptance receipts."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, BinaryIO

import portalocker

from novelvideo.ports.video_receipts import (
    VideoReceiptConflict,
    VideoReceiptLeaseLost,
    VideoReceiptUnreadable,
    VideoSubmissionInProgress,
)
from novelvideo.utils.state_index_files import (
    VIDEO_RECEIPT_MAX_BYTES,
    read_video_receipt_bytes,
    write_json_atomic,
)


def _receipt_path(project: Any, job_id: str) -> Path:
    if not job_id or Path(job_id).name != job_id:
        raise ValueError("invalid video job id")
    return project.state_dir / "freezone" / "accepted_video_jobs" / f"{job_id}.json"


def _lock(path: Path, job_id: str) -> BinaryIO:
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = path.open("a+b")
    try:
        portalocker.lock(stream, portalocker.LOCK_EX | portalocker.LOCK_NB)
    except portalocker.exceptions.AlreadyLocked as exc:
        stream.close()
        raise VideoSubmissionInProgress(job_id) from exc
    except BaseException:
        stream.close()
        raise
    return stream


def _read(path: Path, job_id: str) -> dict[str, Any] | None:
    try:
        data = read_video_receipt_bytes(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise VideoReceiptUnreadable(job_id, "unavailable") from exc
    except ValueError as exc:
        raise VideoReceiptUnreadable(job_id, "too_large") from exc
    try:
        receipt = json.loads(data)
    except (ValueError, RecursionError) as exc:
        raise VideoReceiptUnreadable(job_id, "malformed") from exc
    if not isinstance(receipt, dict):
        raise VideoReceiptUnreadable(job_id, "not_object")
    return receipt


class FileVideoReceiptStore:
    receipts_are_node_local = True

    def claim(self, project: Any, job_id: str) -> FileVideoReceiptClaim:
        path = _receipt_path(project, job_id)
        return FileVideoReceiptClaim(
            job_id, path, _lock(path.with_suffix(".lock"), job_id)
        )

    def read(self, project: Any, job_id: str) -> dict[str, Any] | None:
        return _read(_receipt_path(project, job_id), job_id)

    def exists(self, project: Any, job_id: str) -> bool:
        return _receipt_path(project, job_id).is_file()


class FileVideoReceiptClaim:
    """A file lock cannot be taken away from a live holder.

    Only release and process death end the hold.
    """

    def __init__(self, job_id: str, path: Path, stream: BinaryIO) -> None:
        self.job_id = job_id
        self._path = path
        self._stream = stream

    def renew(self) -> None:
        if self._stream.closed:
            raise VideoReceiptLeaseLost(self.job_id)

    def read(self) -> dict[str, Any] | None:
        self.renew()
        return _read(self._path, self.job_id)

    def _check_task_id(self, stored: dict | None, attempted: Any) -> None:
        recorded = (stored or {}).get("task_id")
        if isinstance(recorded, str) and recorded and recorded != attempted:
            raise VideoReceiptConflict(self.job_id, recorded, str(attempted or ""))

    def write(self, receipt: dict[str, Any]) -> None:
        stored = self.read()
        if stored == receipt:
            return
        self._check_task_id(stored, receipt.get("task_id"))
        limit = VIDEO_RECEIPT_MAX_BYTES
        if receipt.get("state") == "submitting":
            limit //= 2
        write_json_atomic(self._path, receipt, max_bytes=limit)
        if os.name == "posix":
            fd = os.open(self._path.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def discard(self) -> None:
        self._check_task_id(self.read(), "")
        self._path.unlink(missing_ok=True)

    def release(self) -> None:
        self._stream.close()

    def __enter__(self) -> FileVideoReceiptClaim:
        self.renew()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


@contextmanager
def video_recovery_mutex(project: Any, job_id: str) -> Iterator[None]:
    path = _receipt_path(project, job_id)
    with _lock(path.parent / "recovery_locks" / path.with_suffix(".lock").name, job_id):
        yield
