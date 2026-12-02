"""Previous-release receipts resume the original order with the default store."""

import json
import shutil
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from novelvideo.freezone.video_submission import VideoSubmissionUnknown
from novelvideo.generators import video_generator as video
from novelvideo.ports import get_video_receipt_store, registry
from tests.support.video_receipts import receipt_file, receipt_ref
from tests.test_video_archive_delivery import _ArchiveDelivery, _archive_payload

BASELINE = (
    Path(__file__).parent
    / "fixtures"
    / "video_receipts_baseline"
    / "accepted_video_jobs"
)


@pytest.fixture(autouse=True)
def default_store(monkeypatch):
    monkeypatch.delitem(registry._PORTS, "video_receipts", raising=False)


@pytest.fixture
def generator(monkeypatch):
    model = video.NewApiVideoGenerator(
        api_key="test-key", endpoint="http://127.0.0.1:9/v1", model="test-video-model"
    )
    monkeypatch.setattr(
        model, "_post_json", AsyncMock(side_effect=AssertionError("unexpected POST"))
    )
    monkeypatch.setattr(
        model,
        "_get_json",
        AsyncMock(
            return_value={
                "data": {
                    "id": "task-legacy-1",
                    "status": "success",
                    "archive": _archive_payload("success", retryable=False),
                }
            }
        ),
    )
    monkeypatch.setattr(video, "get_video_result_delivery", _ArchiveDelivery)
    monkeypatch.setattr(video, "_reserve_video_model_call", AsyncMock())
    monkeypatch.setattr(video, "_confirm_video_model_call", AsyncMock())
    monkeypatch.setattr(video, "_refund_video_model_call", AsyncMock())
    return model


def _restore(tmp_path, job_id):
    ref = receipt_ref(tmp_path, job_id)
    shutil.copytree(BASELINE, receipt_file(ref).parent)
    return ref


async def _resume(generator, ref, output):
    return await generator.generate(
        image_path=None,
        prompt="一只猫 walks",
        output_path=str(output),
        accepted_job_receipt=ref,
        allow_new_video_submission=False,
        poll_interval=0,
        max_polls=1,
    )


async def test_baseline_accepted_receipt_polls_the_original_order(tmp_path, generator):
    ref = _restore(tmp_path, "legacy-accepted")
    original = json.loads(receipt_file(ref).read_bytes())
    output = tmp_path / "video.mp4"

    result = await _resume(generator, ref, output)

    generator._post_json.assert_not_called()
    generator._get_json.assert_awaited_once_with(
        "http://127.0.0.1:9/v1/video/generations/task-legacy-1"
    )
    assert result.status is video.VideoGenStatus.DONE
    assert output.read_bytes() == b"archived-video"
    video._reserve_video_model_call.assert_not_called()
    video._confirm_video_model_call.assert_awaited_once_with(
        model="test-video-model",
        reservation_id="res-legacy-1",
        provider_request_id="req-legacy-1",
        provider_task_id="task-legacy-1",
    )
    saved = json.loads(receipt_file(ref).read_bytes())
    assert saved["task_id"] == "task-legacy-1"
    assert {key: saved[key] for key in original} == original


async def test_baseline_submitting_intent_is_not_resubmitted(tmp_path, generator):
    ref = _restore(tmp_path, "legacy-submitting")
    original = receipt_file(ref).read_bytes()

    with pytest.raises(VideoSubmissionUnknown) as error:
        await _resume(generator, ref, tmp_path / "video.mp4")

    assert error.value.reason == "no_acceptance_receipt"
    assert error.value.reservation_id == "res-legacy-0"
    generator._post_json.assert_not_called()
    generator._get_json.assert_not_called()
    assert receipt_file(ref).read_bytes() == original


@pytest.mark.parametrize(
    "source", sorted(BASELINE.glob("*.json")), ids=lambda path: path.stem
)
def test_baseline_receipt_bytes_are_what_the_store_writes(tmp_path, source):
    ref = receipt_ref(tmp_path, source.stem)
    original = source.read_bytes()
    with get_video_receipt_store().claim(ref.project, ref.job_id) as claim:
        claim.write(json.loads(original))
    assert receipt_file(ref).read_bytes() == original
