"""Serialize ordinary Freezone video submissions and retain ambiguous outcomes."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import threading
from contextlib import contextmanager
from functools import wraps
from typing import Any

from novelvideo.ports import get_video_receipt_store
from novelvideo.ports.video_receipts import (
    VIDEO_RECEIPT_RENEW_INTERVAL_SECONDS,
    VideoReceiptClaim,
    VideoReceiptLeaseLost,
    VideoReceiptRef,
    VideoReceiptUnreadable,
    VideoSubmissionInProgress as VideoSubmissionInProgress,
)

logger = logging.getLogger(__name__)


class _SerializedClaim:
    def __init__(self, claim: VideoReceiptClaim) -> None:
        self.job_id = claim.job_id
        self._claim = claim
        self._lock = threading.Lock()

    def renew(self) -> None:
        with self._lock:
            self._claim.renew()

    def read(self) -> dict[str, Any] | None:
        with self._lock:
            return self._claim.read()

    def write(self, receipt: dict[str, Any]) -> None:
        with self._lock:
            self._claim.write(receipt)

    def discard(self) -> None:
        with self._lock:
            self._claim.discard()

    def release(self) -> None:
        with self._lock:
            self._claim.release()

    def __enter__(self) -> _SerializedClaim:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


@contextmanager
def _keep_alive(claim: VideoReceiptClaim):
    held = _SerializedClaim(claim)
    stop = threading.Event()
    interval = VIDEO_RECEIPT_RENEW_INTERVAL_SECONDS

    def renew_until_stopped():
        while not stop.wait(interval):
            try:
                held.renew()
            except VideoReceiptLeaseLost:
                return
            except Exception as exc:
                logger.warning(
                    "Receipt renewal failed for %s (%s)",
                    held.job_id,
                    type(exc).__name__,
                )

    thread = threading.Thread(
        target=renew_until_stopped,
        name=f"video-receipt-keepalive-{held.job_id}",
        daemon=True,
    )
    thread.start()
    try:
        yield held
    finally:
        stop.set()
        thread.join()


def single_video_job_id(run_task_id: str, episode: int, beat_num: int) -> str:
    if (
        not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", run_task_id)
        or episode < 0
        or beat_num < 0
    ):
        raise ValueError("invalid single-video task coordinates")
    return f"single.{episode}.{beat_num}.{run_task_id}"


def video_task_coordinates(job_id: str, run_task_id: str):
    # Freezone orders keep their existing raw scope. A single-shot order also
    # carries the unique admission id, so a later regeneration gets a fresh order.
    match = re.fullmatch(
        r"single\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.([a-zA-Z0-9_-]{1,100})", job_id
    )
    if match and match[3] == run_task_id:
        return "single_video", int(match[1]), {"beat_num": int(match[2])}
    return "freezone_video_gen", 0, {"scope": job_id}


def video_route_fingerprints(base_url: str, model: str, api_key: str) -> dict[str, str]:
    # The route digest preserves the format of accepted receipts written before
    # submission intents. The account digest also fences task IDs across models.
    def digest(parts):
        return hashlib.sha256(json.dumps(parts).encode()).hexdigest()

    return {
        "freezone_video_route": "ordinary_newapi_video",
        "freezone_video_route_fingerprint": digest([base_url, model, api_key]),
        "freezone_video_account_fingerprint": digest([base_url, api_key]),
    }


class VideoSubmissionUnknown(RuntimeError):
    code = "VIDEO_SUBMISSION_UNKNOWN"

    def __init__(
        self,
        job_id: str,
        reason: str,
        reservation_id: str = "",
        provider_task_id: str = "",
    ) -> None:
        self.operation_id = job_id
        self.provider_task_id = provider_task_id
        self.route_metadata: dict[str, str] = {}
        self.reason = reason
        self.reservation_id = reservation_id
        super().__init__(f"{self.code}: {self.operation_id} ({reason})")

    def review_metadata(self) -> dict[str, str]:
        return {
            "source": "freezone_video_submission_unknown",
            "error_code": self.code,
            "operation_id": self.operation_id,
            "operation_status": "submission_unknown",
            "reason": self.reason,
            **self.route_metadata,
            **(
                {"provider_task_id": self.provider_task_id}
                if self.provider_task_id
                else {}
            ),
        }


async def _register_local_history_ticket(
    ref: VideoReceiptRef, claim: VideoReceiptClaim, context, kwargs
):
    if context is None or context.billing_principal.kind != "local":
        return
    if not kwargs.get("video_resume"):
        return
    from novelvideo.ports import get_task_backend

    try:
        remember = getattr(get_task_backend(), "remember_video_history_ticket", None)
        if remember is not None:
            await asyncio.to_thread(remember, context, context.root_task_id, ref.job_id)
    except Exception:
        # An older order may already be paid. A local index failure cannot
        # settle it as a failed generation or authorize another submission.
        try:
            exists = claim.read() is not None
        except VideoReceiptUnreadable:
            exists = True
        if exists or not kwargs.get("allow_new_video_submission", True):
            raise VideoSubmissionUnknown(
                ref.job_id, "history_ticket_unavailable"
            ) from None
        raise


def serialize_video_job(generate):
    @wraps(generate)
    async def guarded(self, *args, **kwargs):
        ref = kwargs.get("accepted_job_receipt")
        context = self._request_egress_context(kwargs) if ref else None
        if not ref or (context is not None and context.is_organization):
            return await generate(self, *args, **kwargs)
        with (
            get_video_receipt_store().claim(ref.project, ref.job_id) as raw_claim,
            _keep_alive(raw_claim) as claim,
        ):
            await _register_local_history_ticket(ref, claim, context, kwargs)
            try:
                return await generate(self, *args, video_receipt_claim=claim, **kwargs)
            except VideoSubmissionUnknown as exc:
                if kwargs.get("task_type") != "single_video" and exc.reason not in {
                    "legacy_job_without_receipt",
                    "unreadable_receipt",
                    "invalid_receipt",
                    "route_changed",
                }:
                    exc.route_metadata = video_route_fingerprints(
                        self.base_url, self.model, self.api_key
                    )
                raise

    return guarded


def read_video_submission(
    claim: VideoReceiptClaim, route: str, *, allow_new: bool
) -> dict | None:
    try:
        receipt = claim.read()
    except VideoReceiptUnreadable as exc:
        reason = (
            "invalid_receipt" if exc.reason == "not_object" else "unreadable_receipt"
        )
        raise VideoSubmissionUnknown(claim.job_id, reason) from exc
    if receipt is None:
        if allow_new:
            return None
        raise VideoSubmissionUnknown(claim.job_id, "legacy_job_without_receipt")
    reservation = receipt.get("reservation_id")
    reservation = reservation if isinstance(reservation, str) else ""
    if receipt.get("route") != route:
        raise VideoSubmissionUnknown(claim.job_id, "route_changed")
    if receipt.get("state") == "submitting":
        raise VideoSubmissionUnknown(claim.job_id, "no_acceptance_receipt", reservation)
    if not all(
        isinstance(receipt.get(k), str)
        for k in ("provider_request_id", "reservation_id")
    ):
        raise VideoSubmissionUnknown(claim.job_id, "invalid_receipt", reservation)
    if not isinstance(receipt.get("task_id"), str) or not receipt["task_id"]:
        raise VideoSubmissionUnknown(claim.job_id, "invalid_receipt", reservation)
    return receipt
