"""Reusable video receipt store contract and reference implementation.

Copy this into a pytest test module and substitute your store and its clock::

    from types import SimpleNamespace

    import pytest

    from novelvideo.ports.testing.video_receipts import (
        InMemoryVideoReceiptStore, VideoReceiptStoreContract, VideoReceiptStoreHarness,
    )

    class TestMyStore(VideoReceiptStoreContract):
        @pytest.fixture
        def harness(self, tmp_path):
            ttl = 10
            now = 0.0
            store = InMemoryVideoReceiptStore(ttl_seconds=ttl, clock=lambda: now)

            def project(name):
                return SimpleNamespace(project_id=name, state_dir=tmp_path / name)

            def elapse(fraction):
                nonlocal now
                now += fraction * ttl

            return VideoReceiptStoreHarness(
                store, project, lapse=lambda claim: elapse(1.1), elapse=elapse,
            )

For an expiring hold, lapse advances the clock past expiry. For a process-bound
hold, pass elapse=None and simulate the holder's death in lapse. In both cases
the old claim must lose its authority without calling release(), and another
holder must be able to take over.

From your novelvideo.ports_bootstrap entry point, import register_port from
novelvideo.ports.registry and call register_port("video_receipts", store).
"""

from __future__ import annotations

import json
import math
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

import pytest

from novelvideo.ports.video_receipts import (
    VIDEO_RECEIPT_MIN_HOLD_SECONDS,
    VideoReceiptClaim,
    VideoReceiptConflict,
    VideoReceiptLeaseLost,
    VideoReceiptStore,
    VideoSubmissionInProgress,
)
from novelvideo.utils.state_index_files import VIDEO_RECEIPT_MAX_BYTES


@dataclass
class _Entry:
    holder: object | None = None
    expires_at: float = 0.0
    version: int = 0
    receipt: dict[str, Any] | None = None


class InMemoryVideoReceiptStore:
    """Reference store with expiring claims and an injectable monotonic clock."""

    receipts_are_node_local = False

    def __init__(
        self,
        *,
        ttl_seconds: float = VIDEO_RECEIPT_MIN_HOLD_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not math.isfinite(ttl_seconds) or ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive and finite")
        self._clock = clock
        self._ttl = ttl_seconds
        self._lock = threading.Lock()
        self._entries: dict[tuple[str, str], _Entry] = {}

    def claim(self, project: Any, job_id: str) -> VideoReceiptClaim:
        with self._lock:
            entry = self._entries.setdefault((project.project_id, job_id), _Entry())
            now = self._clock()
            if entry.holder is not None and entry.expires_at > now:
                raise VideoSubmissionInProgress(job_id)
            token = object()
            entry.holder = token
            entry.expires_at = now + self._ttl
            entry.version += 1
            return _Claim(self, job_id, entry, token)

    def read(self, project: Any, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            entry = self._entries.get((project.project_id, job_id))
            return json.loads(json.dumps(entry.receipt)) if entry else None

    def exists(self, project: Any, job_id: str) -> bool:
        with self._lock:
            entry = self._entries.get((project.project_id, job_id))
            return entry is not None and entry.receipt is not None

    def receipts(self) -> dict[tuple[str, str], dict]:
        with self._lock:
            return {
                key: json.loads(json.dumps(entry.receipt))
                for key, entry in self._entries.items()
                if entry.receipt is not None
            }


class _Claim:
    def __init__(
        self,
        store: InMemoryVideoReceiptStore,
        job_id: str,
        entry: _Entry,
        token: object,
    ) -> None:
        self.job_id = job_id
        self._store = store
        self._entry = entry
        self._token = token
        self._version = entry.version

    def _is_live(self, now: float) -> bool:
        return (
            self._entry.holder is self._token
            and self._entry.version == self._version
            and now < self._entry.expires_at
        )

    def _check(self) -> float:
        now = self._store._clock()
        if not self._is_live(now):
            raise VideoReceiptLeaseLost(self.job_id)
        return now

    def _advance_version(self) -> None:
        self._entry.version += 1
        self._version = self._entry.version

    def renew(self) -> None:
        with self._store._lock:
            self._entry.expires_at = self._check() + self._store._ttl
            self._advance_version()

    def read(self) -> dict[str, Any] | None:
        with self._store._lock:
            self._check()
            return json.loads(json.dumps(self._entry.receipt))

    def _check_task_id(self, attempted: str) -> None:
        recorded = (self._entry.receipt or {}).get("task_id")
        if recorded and recorded != attempted:
            raise VideoReceiptConflict(self.job_id, recorded, attempted)

    def write(self, receipt: dict[str, Any]) -> None:
        with self._store._lock:
            self._check()
            if not isinstance(receipt, dict):
                raise ValueError("expected a JSON object")
            encoded = json.dumps(receipt, allow_nan=False)
            if len(encoded) > VIDEO_RECEIPT_MAX_BYTES:
                raise ValueError("video receipt too large")
            snapshot = json.loads(encoded)
            self._check_task_id(snapshot.get("task_id") or "")
            self._check()
            self._entry.receipt = snapshot
            self._advance_version()

    def discard(self) -> None:
        with self._store._lock:
            self._check()
            self._check_task_id("")
            if self._entry.receipt is not None:
                self._entry.receipt = None
                self._advance_version()

    def _end_hold(self) -> None:
        self._entry.holder = None
        self._entry.expires_at = 0.0
        self._advance_version()

    def release(self) -> None:
        with self._store._lock:
            if self._is_live(self._store._clock()):
                self._end_hold()

    def __enter__(self) -> VideoReceiptClaim:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


@dataclass
class VideoReceiptStoreHarness:
    """project(name) returns a context for the same project on every call.

    lapse ends the hold without cooperative release. Advance a lease clock past
    expiry or simulate holder death for a process-lifetime lock.
    elapse(fraction) advances the clock by that fraction of the hold duration.
    Pass None if holds have no time bound and end only on release or holder death.
    """

    store: VideoReceiptStore
    project: Callable[[str], Any]
    lapse: Callable[[VideoReceiptClaim], None]
    elapse: Callable[[float], None] | None


class VideoReceiptStoreContract:
    """Subclass and provide a harness fixture to check a store."""

    def test_absent_receipt_reads_none_and_does_not_exist(self, harness):
        store, project = harness.store, harness.project("a")
        assert store.read(project, "job-1") is None
        assert store.exists(project, "job-1") is False
        with store.claim(project, "job-1") as claim:
            assert claim.read() is None

    def test_second_claim_is_refused_while_first_is_held(self, harness):
        store, project = harness.store, harness.project("a")
        first = store.claim(project, "job-1")
        try:
            with pytest.raises(VideoSubmissionInProgress):
                store.claim(project, "job-1")
        finally:
            first.release()
        with store.claim(project, "job-1") as second:
            assert second.job_id == "job-1"

    def test_concurrent_claims_admit_exactly_one(self, harness):
        store, project = harness.store, harness.project("a")
        barrier = threading.Barrier(8)

        def attempt():
            barrier.wait()
            return store.claim(project, "job-1")

        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(attempt) for _ in range(8)]
        winners = [future.result() for future in futures if future.exception() is None]
        try:
            assert len(winners) == 1
            assert winners[0].job_id == "job-1"
            assert (
                sum(type(f.exception()) is VideoSubmissionInProgress for f in futures)
                == 7
            )
        finally:
            for claim in winners:
                claim.release()

    def test_claim_is_a_context_manager_that_releases(self, harness):
        store, project = harness.store, harness.project("a")
        with store.claim(project, "job-1") as first:
            assert first.job_id == "job-1"
        with store.claim(project, "job-1") as second:
            with pytest.raises(VideoReceiptLeaseLost):
                first.write({"task_id": "task-a"})
            assert second.read() is None

    def test_leaving_the_context_after_losing_the_hold_does_not_raise(self, harness):
        store, project = harness.store, harness.project("a")
        with store.claim(project, "job-1") as first:
            harness.lapse(first)
            second = store.claim(project, "job-1")
            second.write({"task_id": "task-b"})
        try:
            second.renew()
            with pytest.raises(VideoSubmissionInProgress):
                store.claim(project, "job-1")
            assert store.read(project, "job-1") == {"task_id": "task-b"}
        finally:
            second.release()

    def test_release_is_idempotent_and_fences_the_released_holder(self, harness):
        claim = harness.store.claim(harness.project("a"), "job-1")
        claim.release()
        claim.release()
        for operation in (
            claim.renew,
            claim.read,
            lambda: claim.write({}),
            claim.discard,
        ):
            with pytest.raises(VideoReceiptLeaseLost):
                operation()

    def test_renew_keeps_a_live_hold(self, harness):
        store, project = harness.store, harness.project("a")
        with store.claim(project, "job-1") as claim:
            claim.renew()
            with pytest.raises(VideoSubmissionInProgress):
                store.claim(project, "job-1")

    def test_renewed_hold_outlives_its_original_deadline(self, harness):
        if harness.elapse is None:
            pytest.skip(
                "This store's holds have no time bound, so there is no deadline for a renewal "
                "to extend. The hold ends only at release or holder death, which the lapse "
                "tests cover."
            )
        store, project = harness.store, harness.project("a")
        with store.claim(project, "job-1") as claim:
            claim.write({"state": "submitting", "route": "r"})
            harness.elapse(0.6)
            claim.renew()
            harness.elapse(0.6)
            claim.write({"task_id": "task-a"})
            assert claim.read() == {"task_id": "task-a"}
            with pytest.raises(VideoSubmissionInProgress):
                store.claim(project, "job-1")

    def test_expired_hold_is_fenced_before_anyone_takes_over(self, harness):
        store, project = harness.store, harness.project("a")
        claim = store.claim(project, "job-1")
        claim.write({"state": "submitting", "route": "r"})
        harness.lapse(claim)
        with pytest.raises(VideoReceiptLeaseLost):
            claim.write({"task_id": "task-a"})
        with pytest.raises(VideoReceiptLeaseLost):
            claim.discard()
        with pytest.raises(VideoReceiptLeaseLost):
            claim.renew()
        assert store.read(project, "job-1") == {"state": "submitting", "route": "r"}
        with store.claim(project, "job-1") as second:
            assert second.job_id == "job-1"

    def test_lapsed_hold_can_be_taken_over(self, harness):
        store, project = harness.store, harness.project("a")
        first = store.claim(project, "job-1")
        harness.lapse(first)
        with store.claim(project, "job-1") as second:
            second.write({"task_id": "task-b"})
            assert store.read(project, "job-1") == {"task_id": "task-b"}

    def test_late_write_from_superseded_holder_is_rejected(self, harness):
        store, project = harness.store, harness.project("a")
        first = store.claim(project, "job-1")
        first.write({"state": "submitting", "route": "r"})
        harness.lapse(first)
        accepted = {
            "route": "r",
            "task_id": "task-b",
            "provider_request_id": "req-b",
            "reservation_id": "res-1",
        }
        with store.claim(project, "job-1") as second:
            second.write(accepted)
            with pytest.raises(VideoReceiptLeaseLost):
                first.write({**accepted, "task_id": "task-a"})
            with pytest.raises(VideoReceiptLeaseLost):
                first.renew()
            with pytest.raises(VideoReceiptLeaseLost):
                first.discard()
            assert store.read(project, "job-1") == accepted

    def test_acceptance_write_is_idempotent(self, harness):
        store, project = harness.store, harness.project("a")
        accepted = {"route": "r", "task_id": "task-a"}
        with store.claim(project, "job-1") as claim:
            claim.write(accepted)
            claim.write(accepted)
        with store.claim(project, "job-1") as claim:
            claim.write(accepted)
        assert store.read(project, "job-1") == accepted
        assert store.exists(project, "job-1") is True

    def test_conflicting_upstream_task_is_rejected(self, harness):
        store, project = harness.store, harness.project("a")
        with store.claim(project, "job-1") as claim:
            claim.write({"task_id": "task-a"})
            with pytest.raises(VideoReceiptConflict) as error:
                claim.write({"task_id": "task-b"})
            assert error.value.recorded_task_id == "task-a"
            assert error.value.attempted_task_id == "task-b"
            with pytest.raises(VideoReceiptConflict):
                claim.write({"state": "submitting"})
            assert claim.read() == {"task_id": "task-a"}
        with store.claim(project, "job-1") as claim:
            with pytest.raises(VideoReceiptConflict):
                claim.write({"task_id": "task-b"})
        assert store.read(project, "job-1") == {"task_id": "task-a"}

    def test_submitting_intent_then_acceptance_then_delivery_round_trips(self, harness):
        store, project = harness.store, harness.project("a")
        order = {"route": "r", "reservation_id": "res-1", "resume": {"beat": 2}}
        intent = {**order, "state": "submitting"}
        accepted = {**order, "task_id": "task-a", "provider_request_id": "req-a"}
        completed = {
            **accepted,
            "delivery_state": "completed",
            "delivery_size": 3,
            "delivery_sha256": "ab",
        }
        with store.claim(project, "job-1") as claim:
            claim.write(intent)
            assert claim.read() == intent
            claim.write(accepted)
            observed = claim.read()
            assert observed == accepted
            assert observed["task_id"] == "task-a"
            assert observed["reservation_id"] == "res-1"
            assert observed["resume"] == {"beat": 2}
            claim.write(completed)
        assert store.read(project, "job-1") == completed
        failed = {"task_id": "task-b", "delivery_state": "failed"}
        with store.claim(project, "job-2") as claim:
            claim.write(failed)
        assert store.read(project, "job-2") == failed

    def test_stored_receipt_is_isolated_from_caller_mutation(self, harness):
        store, project = harness.store, harness.project("a")
        receipt = {"resume": {"beat": 2}}
        with store.claim(project, "job-1") as claim:
            claim.write(receipt)
            receipt["resume"]["beat"] = 3
            claim.read()["resume"]["beat"] = 4
            store.read(project, "job-1")["resume"]["beat"] = 5
            assert claim.read() == {"resume": {"beat": 2}}
        assert store.read(project, "job-1") == {"resume": {"beat": 2}}

    def test_discard_removes_an_unsubmitted_intent(self, harness):
        store, project = harness.store, harness.project("a")
        with store.claim(project, "job-1") as claim:
            claim.write({"state": "submitting"})
            claim.discard()
            assert store.read(project, "job-1") is None
            assert store.exists(project, "job-1") is False
            claim.discard()
            assert claim.read() is None

    def test_discard_refuses_an_accepted_receipt(self, harness):
        store, project = harness.store, harness.project("a")
        with store.claim(project, "job-1") as claim:
            claim.write({"task_id": "task-a"})
            with pytest.raises(VideoReceiptConflict):
                claim.discard()
        assert store.read(project, "job-1") == {"task_id": "task-a"}

    def test_projects_do_not_share_receipts(self, harness):
        store, a, b = harness.store, harness.project("a"), harness.project("b")
        with store.claim(a, "job-1") as first, store.claim(b, "job-1") as second:
            first.write({"task_id": "task-a"})
            assert second.read() is None
            assert store.exists(b, "job-1") is False
            second.write({"task_id": "task-b"})
            assert first.read() == {"task_id": "task-a"}
            assert second.read() == {"task_id": "task-b"}
        assert store.read(a, "job-1") == {"task_id": "task-a"}
        assert store.read(b, "job-1") == {"task_id": "task-b"}

    def test_jobs_do_not_share_claims(self, harness):
        store, project = harness.store, harness.project("a")
        with (
            store.claim(project, "job-1") as first,
            store.claim(project, "job-2") as second,
        ):
            first.write({"task_id": "task-a"})
            assert second.read() is None
            second.write({"task_id": "task-b"})
            assert first.read() == {"task_id": "task-a"}
