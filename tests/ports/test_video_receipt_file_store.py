import json
import shutil
import subprocess
import sys
from functools import cache
from pathlib import Path
from types import SimpleNamespace

import pytest

from novelvideo.ports import get_video_receipt_store, registry
from novelvideo.ports.local.video_receipts import (
    FileVideoReceiptStore,
    video_recovery_mutex,
)
from novelvideo.ports.testing.video_receipts import (
    VideoReceiptStoreContract,
    VideoReceiptStoreHarness,
)
from novelvideo.ports.video_receipts import (
    VideoReceiptConflict,
    VideoReceiptUnreadable,
    VideoSubmissionInProgress,
)
from novelvideo.utils.state_index_files import VIDEO_RECEIPT_MAX_BYTES


class TestFileVideoReceiptStore(VideoReceiptStoreContract):
    @pytest.fixture
    def harness(self, tmp_path):
        @cache
        def project(name):
            return SimpleNamespace(project_id=name, state_dir=tmp_path / name / "state")

        def lapse(claim):
            # The subprocess test below covers real process death.
            claim._stream.close()

        return VideoReceiptStoreHarness(
            FileVideoReceiptStore(), project, lapse, elapse=None
        )


@pytest.fixture
def project(tmp_path):
    return SimpleNamespace(project_id="p", state_dir=tmp_path / "state")


@pytest.fixture
def receipt_dir(project):
    return project.state_dir / "freezone" / "accepted_video_jobs"


@pytest.mark.parametrize("job_id", ["job-1", "single.0.3.run-2"])
def test_disk_layout_matches_baseline(project, receipt_dir, job_id):
    receipt = {
        "route": "r",
        "task_id": "t1",
        "provider_request_id": "q1",
        "reservation_id": "v1",
        "resume": {"prompt": "猫"},
    }
    with FileVideoReceiptStore().claim(project, job_id) as claim:
        claim.write(receipt)
    path = receipt_dir / f"{job_id}.json"
    assert path.read_text(encoding="utf-8") == json.dumps(
        receipt, ensure_ascii=False, indent=2
    )
    lock = receipt_dir / f"{job_id}.lock"
    assert lock.is_file()
    assert set(receipt_dir.iterdir()) == {path, lock}


def test_reads_receipts_written_by_the_baseline_writer(project, receipt_dir):
    baseline = (
        Path(__file__).resolve().parents[1] / "fixtures" / "video_receipts_baseline"
    )
    source = baseline / "accepted_video_jobs"
    shutil.copytree(source, receipt_dir)
    store = FileVideoReceiptStore()
    accepted = store.read(project, "legacy-accepted")
    assert accepted["task_id"] == "task-legacy-1"
    assert accepted["reservation_id"] == "res-legacy-1"
    assert accepted["provider_request_id"] == "req-legacy-1"
    assert accepted["resume"]["root_task_id"] == "run-1"
    assert accepted["resume"]["flat"]["payload"]["prompt"] == "一只猫 walks"
    submitting = store.read(project, "legacy-submitting")
    assert submitting["state"] == "submitting"
    assert submitting["reservation_id"] == "res-legacy-0"
    completed = store.read(project, "single.0.3.run-2")
    assert completed["delivery_state"] == "completed"
    assert completed["delivery_size"] == 3

    path = receipt_dir / "legacy-accepted.json"
    original = (source / path.name).read_bytes()
    with store.claim(project, "legacy-accepted") as claim:
        inode = path.stat().st_ino
        claim.write(accepted)
        assert path.stat().st_ino == inode
        assert path.read_bytes() == original
        with pytest.raises(VideoReceiptConflict):
            claim.write({**accepted, "task_id": "other"})
        assert path.read_bytes() == original


@pytest.mark.parametrize("reason", ["malformed", "not_object", "too_large"])
def test_unreadable_receipts_report_a_reason(project, receipt_dir, reason):
    store = FileVideoReceiptStore()
    with store.claim(project, "job-1") as claim:
        path = receipt_dir / "job-1.json"
        data = {"malformed": b"{not json", "not_object": b"[1]"}.get(reason)
        if data is None:
            data = b" " * (VIDEO_RECEIPT_MAX_BYTES + 1)
        path.write_bytes(data)
        assert store.exists(project, "job-1")
        for operation in (
            lambda: store.read(project, "job-1"),
            claim.read,
            lambda: claim.write({}),
            claim.discard,
        ):
            with pytest.raises(VideoReceiptUnreadable) as error:
                operation()
            assert error.value.reason == reason
        assert path.read_bytes() == data


def test_submitting_intent_is_limited_to_half_the_receipt_budget(project, receipt_dir):
    with FileVideoReceiptStore().claim(project, "job-1") as claim:
        with pytest.raises(ValueError):
            claim.write(
                {"state": "submitting", "prompt": "x" * (VIDEO_RECEIPT_MAX_BYTES // 2)}
            )
    assert list(receipt_dir.iterdir()) == [receipt_dir / "job-1.lock"]


@pytest.mark.parametrize("job_id", ["../x", "a/b", ""])
def test_invalid_job_id_is_rejected(project, job_id):
    store = FileVideoReceiptStore()
    for operation in (store.claim, store.read, store.exists):
        with pytest.raises(ValueError, match="^invalid video job id$"):
            operation(project, job_id)


def test_hold_is_released_when_the_holding_process_dies(project):
    script = """
import sys
from pathlib import Path
from types import SimpleNamespace

from novelvideo.ports.local.video_receipts import FileVideoReceiptStore

project = SimpleNamespace(project_id="p", state_dir=Path(sys.argv[1]))
with FileVideoReceiptStore().claim(project, "job-1") as claim:
    claim.write({"state": "submitting", "route": "r"})
    print("held", flush=True)
    sys.stdin.read()
"""
    store = FileVideoReceiptStore()
    with subprocess.Popen(
        [sys.executable, "-c", script, project.state_dir],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as proc:
        try:
            assert proc.stdout.readline().strip() == "held"
            with pytest.raises(VideoSubmissionInProgress):
                store.claim(project, "job-1")
        finally:
            proc.kill()
            proc.wait()
    with store.claim(project, "job-1") as claim:
        assert claim.read() == {"state": "submitting", "route": "r"}


def test_recovery_mutex_is_separate_from_the_job_claim(project, receipt_dir):
    with FileVideoReceiptStore().claim(project, "job-1"):
        with video_recovery_mutex(project, "job-1"):
            with pytest.raises(VideoSubmissionInProgress):
                with video_recovery_mutex(project, "job-1"):
                    pytest.fail("acquired a busy recovery lock")
        with video_recovery_mutex(project, "job-1"):
            pass
    assert (receipt_dir / "recovery_locks" / "job-1.lock").is_file()


def test_default_accessor_returns_the_file_store(monkeypatch):
    monkeypatch.setattr(registry, "_PORTS", registry._PORTS.copy())
    registry._PORTS.pop("video_receipts", None)
    assert isinstance(get_video_receipt_store(), FileVideoReceiptStore)
    sentinel = object()
    registry.register_port("video_receipts", sentinel)
    assert get_video_receipt_store() is sentinel
