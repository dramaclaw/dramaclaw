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

VIDEO_RECEIPT_RENEW_INTERVAL_SECONDS = 30.0
VIDEO_RECEIPT_MIN_HOLD_SECONDS = 4 * VIDEO_RECEIPT_RENEW_INTERVAL_SECONDS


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

    The caller serializes all operations on this claim. A different thread
    from the one that acquired the claim may call renew().
    Leaving the context is the same as calling release() and never raises
    because the hold was already lost.
    """

    job_id: str

    def renew(self) -> None:
        """Extend the hold or raise VideoReceiptLeaseLost if it ended.

        During generation a keep-alive starts a renewal at least every
        VIDEO_RECEIPT_RENEW_INTERVAL_SECONDS, independently of network calls.
        Renewal must be cheap. A transient storage failure may raise OSError,
        leaving the hold unchanged. The keep-alive retries at the next interval.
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
    # True when only the project home node can read or claim receipts in its state.
    # False when any worker can reach them.
    receipts_are_node_local: bool = True

    def claim(self, project: Any, job_id: str) -> VideoReceiptClaim:
        """Acquire the sole hold or raise VideoSubmissionInProgress while it is held.

        Another worker may claim after release, holder death, or expiry without
        renewal. A store whose holds expire must keep the hold alive for at
        least VIDEO_RECEIPT_MIN_HOLD_SECONDS after claim() and each successful
        renew(). This allows the hold to survive missed renewals when a
        renewal is slow or fails transiently.
        """
        ...

    def read(self, project: Any, job_id: str) -> dict[str, Any] | None:
        """Read without a claim for history, archive status, or reconciliation discovery.

        Return None when absent. Raise VideoReceiptUnreadable for unreadable receipts.
        """
        ...

    def exists(self, project: Any, job_id: str) -> bool:
        """Return True for any stored receipt, including an unreadable one.

        A store that cannot answer must raise (for example, OSError) because returning
        False lets the caller treat the job as never submitted.
        """
        ...


def video_receipts_are_node_local(store: VideoReceiptStore) -> bool:
    return getattr(store, "receipts_are_node_local", True) is not False
