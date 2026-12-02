from functools import cache
from types import SimpleNamespace

import pytest

from novelvideo.ports.testing.video_receipts import (
    InMemoryVideoReceiptStore,
    VideoReceiptStoreContract,
    VideoReceiptStoreHarness,
)
from novelvideo.ports.video_receipts import VideoSubmissionInProgress


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def memory_harness(store_type=InMemoryVideoReceiptStore):
    ttl = 10
    now = 0.0
    store = store_type(ttl_seconds=ttl, clock=lambda: now)

    @cache
    def project(name):
        return SimpleNamespace(project_id=name)

    def elapse(fraction):
        nonlocal now
        now += fraction * ttl

    return VideoReceiptStoreHarness(
        store, project, lapse=lambda claim: elapse(1.1), elapse=elapse
    )


class TestInMemoryVideoReceiptStore(VideoReceiptStoreContract):
    @pytest.fixture
    def harness(self):
        return memory_harness()


def test_in_memory_hold_expires_only_after_ttl_without_renewal():
    clock = _Clock()
    store = InMemoryVideoReceiptStore(ttl_seconds=10, clock=clock)
    project = SimpleNamespace(project_id="a")
    first = store.claim(project, "job-1")
    clock.now += 9
    first.renew()
    clock.now += 9
    with pytest.raises(VideoSubmissionInProgress):
        store.claim(project, "job-1")
    clock.now += 11
    with store.claim(project, "job-1") as second:
        second.write({"task_id": "task-b"})
    assert store.receipts() == {("a", "job-1"): {"task_id": "task-b"}}
