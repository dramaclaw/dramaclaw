import pytest

from novelvideo.ports.testing.video_receipts import (
    InMemoryVideoReceiptStore,
    VideoReceiptStoreContract,
)
from novelvideo.ports.video_receipts import VideoReceiptLeaseLost
from tests.ports.test_video_receipt_store_contract import memory_harness


class _RenewOnlyChecksLiveness(InMemoryVideoReceiptStore):
    def claim(self, project, job_id):
        claim = super().claim(project, job_id)

        def renew():
            with self._lock:
                claim._check()

        claim.renew = renew
        return claim


class _IgnoresExpiry(InMemoryVideoReceiptStore):
    def claim(self, project, job_id):
        claim = super().claim(project, job_id)

        def is_live(now):
            return (
                claim._entry.holder is claim._token
                and claim._entry.version == claim._version
            )

        claim._is_live = is_live
        return claim


def contract_failures(store_type):
    suite = VideoReceiptStoreContract()
    failures = []
    for name in dir(suite):
        if name.startswith("test_"):
            harness = memory_harness(store_type)
            try:
                getattr(suite, name)(harness)
            except (AssertionError, pytest.fail.Exception, VideoReceiptLeaseLost):
                failures.append(name)
    return failures


@pytest.mark.parametrize(
    ("store_type", "expected"),
    [
        (InMemoryVideoReceiptStore, []),
        (
            _RenewOnlyChecksLiveness,
            ["test_renewed_hold_outlives_its_original_deadline"],
        ),
        (_IgnoresExpiry, ["test_expired_hold_is_fenced_before_anyone_takes_over"]),
    ],
)
def test_contract_failures(store_type, expected):
    assert contract_failures(store_type) == expected
