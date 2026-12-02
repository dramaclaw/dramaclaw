"""The storage of video acceptance receipts is replaceable.

All operations are synchronous. Each job belongs to its owning ProjectContext
(novelvideo.project_context.ProjectContext or an object with the same attributes).
A store may use only project.project_id. The default local store locates the
project's own state. Equal job IDs in different projects are independent.

A receipt is one JSON object, stored and returned unchanged. Before the upstream
answers, state is "submitting". Other fields include route, reservation_id,
task_id (the upstream task), provider_request_id, and resume (data needed to
continue the same order). Delivery adds delivery_state ("completed", "failed",
or "cancelled"), delivery_size, and delivery_sha256.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


class VideoSubmissionInProgress(RuntimeError):
    """Another live worker is submitting or delivering this exact job."""


class VideoReceiptLeaseLost(VideoSubmissionInProgress):
    """This claim ended. Nothing was written and the caller must stop."""

    def __init__(self, job_id: str, reason: str = "claim is no longer held") -> None:
        self.job_id = job_id
        self.reason = reason
        super().__init__(f"video receipt claim lost: {job_id} ({reason})")


class VideoReceiptConflict(RuntimeError):
    """The write contradicts the upstream task already recorded for this job."""

    def __init__(
        self, job_id: str, recorded_task_id: str, attempted_task_id: str
    ) -> None:
        self.job_id = job_id
        self.recorded_task_id = recorded_task_id
        self.attempted_task_id = attempted_task_id
        super().__init__(f"a different upstream task is already recorded for {job_id}")


class VideoReceiptUnreadable(RuntimeError):
    """An existing receipt could not be returned as a JSON object.

    Reasons are "unavailable" for a storage read failure, "too_large",
    "malformed" for invalid JSON, and "not_object" for other JSON values.
    """

    def __init__(self, job_id: str, reason: str) -> None:
        self.job_id = job_id
        self.reason = reason
        super().__init__(f"video receipt unreadable: {job_id} ({reason})")


@dataclass(frozen=True)
class VideoReceiptRef:
    """Names one job's receipt: the owning project context and the job id.

    Callers pass it down to the video generator, which claims the receipt
    through the registered store for the duration of one generate call.
    """

    project: Any
    job_id: str


class VideoReceiptClaim(Protocol):
    """Exclusive hold on one job's receipt.

    Leaving the context is the same as calling release() and never raises
    because the hold was already lost.
    """

    job_id: str

    def renew(self) -> None:
        """Extend the hold or raise VideoReceiptLeaseLost if it ended.

        Call at every generation poll (up to about 30 minutes per generation).
        Renewal must be cheap. Implementations may coalesce calls.
        """
        ...

    def read(self) -> dict[str, Any] | None:
        """Read as the store would, including errors, or raise VideoReceiptLeaseLost."""
        ...

    def write(self, receipt: dict[str, Any]) -> None:
        """Durably replace the object before returning. Equal writes succeed.

        An expired, released, or superseded claim raises VideoReceiptLeaseLost.
        Once stored, a non-empty task_id must be present and equal on every write,
        including submitting intents, or VideoReceiptConflict is raised. Neither
        error changes the receipt. Storage failures raise OSError and objects
        exceeding the implementation's size limit raise ValueError.
        """
        ...

    def discard(self) -> None:
        """Remove an intent when no upstream request was sent. Absence is a no-op.

        Fence lost claims as in write. A stored non-empty task_id prevents
        deletion and raises VideoReceiptConflict.
        """
        ...

    def release(self) -> None:
        """End the hold idempotently. Further claim operations raise VideoReceiptLeaseLost."""
        ...

    def __enter__(self) -> "VideoReceiptClaim": ...

    def __exit__(self, exc_type, exc, tb) -> None: ...


class VideoReceiptStore(Protocol):
    def claim(self, project: Any, job_id: str) -> VideoReceiptClaim:
        """Acquire the sole hold or raise VideoSubmissionInProgress while it is held.

        Another worker may claim after release, holder death, or expiry without
        renewal. The implementation determines the bound and its duration.
        """
        ...

    def read(self, project: Any, job_id: str) -> dict[str, Any] | None:
        """Read without a claim for history, archive status, or reconciliation discovery.

        Return None when absent. Raise VideoReceiptUnreadable for unreadable receipts.
        """
        ...

    def exists(self, project: Any, job_id: str) -> bool:
        """Return True for any stored receipt, including an unreadable one."""
        ...
