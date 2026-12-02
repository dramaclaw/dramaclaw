import asyncio
import logging
import threading

import pytest

from novelvideo.freezone import video_submission
from novelvideo.freezone.video_submission import VideoSubmissionUnknown
from novelvideo.generators import video_generator as video
from novelvideo.ports import get_video_receipt_store, registry
from novelvideo.ports.testing.video_receipts import InMemoryVideoReceiptStore
from novelvideo.ports.video_receipts import (
    VideoReceiptLeaseLost,
    VideoReceiptRef,
    VideoSubmissionInProgress,
)
from novelvideo.task_backend.run_core import run_project_task_core_sync
from test_freezone_video_submission_recovery import _signed_video_job, generator
from test_video_receipt_store_injection import _setup


class _TransientRenewErrorStore(InMemoryVideoReceiptStore):
    def __init__(self, *, fail_on_inline_renew):
        super().__init__()
        self.fail_on_inline_renew = fail_on_inline_renew
        self.inline_renews = 0

    def _before_renew(self):
        if threading.current_thread().name.startswith("video-receipt-keepalive"):
            return
        self.inline_renews += 1
        if self.inline_renews == self.fail_on_inline_renew:
            raise ConnectionError("blip")

    def claim(self, project, job_id):
        claim = super().claim(project, job_id)
        real_renew = claim.renew

        def renew():
            self._before_renew()
            real_renew()

        claim.renew = renew
        return claim


@pytest.fixture
def video_order(tmp_path, monkeypatch):
    return _setup(tmp_path, monkeypatch)


@pytest.fixture
def expire_hold(video_order):
    now = 0.0
    store = InMemoryVideoReceiptStore(ttl_seconds=10, clock=lambda: now)
    registry.register_port("video_receipts", store)

    def expire():
        nonlocal now
        now += 11

    return expire


def _generate(ctx, tmp_path, *, max_polls=2):
    return video.NewApiVideoGenerator(model="video-model").generate(
        image_path=None,
        prompt="A cup on a table",
        output_path=str(tmp_path / "video.mp4"),
        accepted_job_receipt=VideoReceiptRef(ctx, "job-1"),
        video_resume={"root_task_id": "root-1"},
        poll_interval=0,
        max_polls=max_polls,
    )


@pytest.fixture
def slow_post(video_order, expire_hold):
    _, post, _, _ = video_order

    async def submit(*args, **kwargs):
        expire_hold()
        return {"id": "provider-1"}

    post.side_effect = submit
    return post


async def test_slow_upstream_does_not_lose_a_short_hold(
    tmp_path, monkeypatch, video_order
):
    ctx, post, poll, refund = video_order
    store = InMemoryVideoReceiptStore(ttl_seconds=0.4)
    registry.register_port("video_receipts", store)
    monkeypatch.setattr(video_submission, "VIDEO_RECEIPT_RENEW_INTERVAL_SECONDS", 0.05)

    async def submit(*args, **kwargs):
        await asyncio.sleep(1.0)
        return {"id": "provider-1"}

    async def check_status(*args, **kwargs):
        await asyncio.sleep(1.0)
        if poll.await_count == 1:
            return {"data": {"id": "provider-1", "status": "running"}}
        return poll.return_value

    post.side_effect = submit
    poll.side_effect = check_status
    await _generate(ctx, tmp_path, max_polls=3)
    assert post.await_count == 1
    assert poll.await_count == 2
    receipt = store.read(ctx, "job-1")
    assert receipt["task_id"] == "provider-1"
    assert receipt["delivery_state"] == "completed"
    refund.assert_not_awaited()
    store.claim(ctx, "job-1").release()
    assert all(t.name != "video-receipt-keepalive-job-1" for t in threading.enumerate())


async def test_transient_renew_error_before_a_poll_does_not_abandon_the_generation(
    tmp_path, video_order, caplog
):
    ctx, post, poll, refund = video_order
    store = _TransientRenewErrorStore(fail_on_inline_renew=2)
    registry.register_port("video_receipts", store)

    with caplog.at_level(logging.WARNING, logger=video.__name__):
        await _generate(ctx, tmp_path)

    assert post.await_count == 1
    poll.assert_awaited()
    receipt = store.read(ctx, "job-1")
    assert receipt["task_id"] == "provider-1"
    assert receipt["delivery_state"] == "completed"
    refund.assert_not_awaited()
    assert any(
        record.name == video.__name__ and record.levelno == logging.WARNING
        for record in caplog.records
    )


async def test_transient_renew_error_before_the_post_allows_generation_to_complete(
    tmp_path, video_order
):
    ctx, post, _, refund = video_order
    store = _TransientRenewErrorStore(fail_on_inline_renew=1)
    registry.register_port("video_receipts", store)

    await _generate(ctx, tmp_path)

    assert post.await_count == 1
    receipt = store.read(ctx, "job-1")
    assert receipt["task_id"] == "provider-1"
    assert receipt["delivery_state"] == "completed"
    refund.assert_not_awaited()


async def test_keepalive_stops_quietly_when_the_hold_is_lost(
    tmp_path, monkeypatch, video_order, expire_hold, caplog
):
    ctx, post, _, refund = video_order
    monkeypatch.setattr(video_submission, "VIDEO_RECEIPT_RENEW_INTERVAL_SECONDS", 0.02)

    async def submit(*args, **kwargs):
        assert any(
            t.name == "video-receipt-keepalive-job-1" for t in threading.enumerate()
        )
        expire_hold()
        await asyncio.sleep(0.2)
        assert all(
            t.name != "video-receipt-keepalive-job-1" for t in threading.enumerate()
        )
        return {"id": "provider-1"}

    post.side_effect = submit
    with pytest.raises(VideoSubmissionUnknown) as error:
        await _generate(ctx, tmp_path)
    assert error.value.reason == "receipt_write_failed"
    assert error.value.provider_task_id == "provider-1"
    assert post.await_count == 1
    refund.assert_not_awaited()
    assert not any(
        record.name == video_submission.__name__ for record in caplog.records
    )
    assert all(t.name != "video-receipt-keepalive-job-1" for t in threading.enumerate())


async def test_hold_lost_during_the_paid_post_keeps_the_upstream_task_id(
    tmp_path, video_order, slow_post
):
    ctx, post, _, refund = video_order
    with pytest.raises(VideoSubmissionUnknown) as error:
        await _generate(ctx, tmp_path)
    exc = error.value
    assert not isinstance(exc, VideoSubmissionInProgress)
    assert exc.reason == "receipt_write_failed"
    assert exc.provider_task_id == "provider-1"
    assert exc.reservation_id == "reservation-1"
    assert exc.review_metadata()["provider_task_id"] == "provider-1"
    assert post.await_count == 1
    refund.assert_not_awaited()

    with pytest.raises(VideoSubmissionUnknown, match="no_acceptance_receipt"):
        await _generate(ctx, tmp_path)
    assert post.await_count == 1
    refund.assert_not_awaited()


async def test_hold_lost_while_reserving_refunds_the_unrecorded_reservation(
    tmp_path, monkeypatch, video_order, expire_hold
):
    ctx, post, _, refund = video_order

    async def reserve(*args, **kwargs):
        expire_hold()
        return "reservation-1"

    monkeypatch.setattr(video, "_reserve_video_model_call", reserve)
    with pytest.raises(VideoReceiptLeaseLost):
        await _generate(ctx, tmp_path)
    assert post.await_count == 0
    refund.assert_awaited_once()
    assert refund.await_args.args[0] == "reservation-1"


async def test_hold_lost_before_the_post_releases_the_recorded_reservation(
    tmp_path, monkeypatch, video_order, expire_hold
):
    ctx, post, _, refund = video_order

    async def update_log(**kwargs):
        expire_hold()

    monkeypatch.setattr(video, "update_current_model_call_log", update_log)
    with pytest.raises(VideoReceiptLeaseLost):
        await _generate(ctx, tmp_path)

    assert post.await_count == 0
    receipt = get_video_receipt_store().read(ctx, "job-1")
    assert receipt["state"] == "submitting"
    assert receipt["reservation_id"] == "reservation-1"
    assert "task_id" not in receipt
    refund.assert_awaited_once()
    assert refund.await_args.args[0] == "reservation-1"

    with pytest.raises(VideoSubmissionUnknown, match="no_acceptance_receipt"):
        await _generate(ctx, tmp_path)
    assert post.await_count == 0
    refund.assert_awaited_once()


async def test_hold_lost_when_a_pre_post_step_fails_releases_the_recorded_reservation(
    tmp_path, monkeypatch, video_order, expire_hold
):
    ctx, post, _, refund = video_order

    async def update_log(**kwargs):
        expire_hold()
        raise RuntimeError("log unavailable")

    monkeypatch.setattr(video, "update_current_model_call_log", update_log)
    with pytest.raises(VideoReceiptLeaseLost):
        await _generate(ctx, tmp_path)

    assert post.await_count == 0
    receipt = get_video_receipt_store().read(ctx, "job-1")
    assert receipt["state"] == "submitting"
    assert receipt["reservation_id"] == "reservation-1"
    refund.assert_awaited_once()
    assert refund.await_args.args[0] == "reservation-1"


async def test_hold_lost_during_post_keeps_provider_id_in_task_result(
    tmp_path, monkeypatch, slow_post
):
    ctx, manager, task, _, delivery = await _signed_video_job(monkeypatch, tmp_path)
    model = generator()
    monkeypatch.setattr(video, "create_video_generator", lambda **kwargs: model)
    outcome = await asyncio.to_thread(
        run_project_task_core_sync, delivery, ctx, manager, run_task_id=task.task_id
    )
    assert slow_post.await_count == 1
    assert outcome["provider_task_id"] == "provider-1"
    row = manager.get_task_for_project(ctx, delivery.task_type, 0, scope="job")
    assert row.metadata["provider_task_id"] == "provider-1"
