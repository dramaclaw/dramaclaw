"""The storage of video acceptance receipts is replaceable."""

import os
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from novelvideo import config
from novelvideo.egress_context import TrustedEgressContext
from novelvideo.freezone.video_submission import single_video_job_id
from novelvideo.generators import video_generator as video
from novelvideo.model_gateway_settings import save_custom_newapi_gateway
from novelvideo.ports import registry
from novelvideo.ports.authz import BillingPrincipal
from novelvideo.ports.model_credentials import CredentialReference
from novelvideo.ports.testing.video_receipts import InMemoryVideoReceiptStore
from novelvideo.ports.video_receipts import (
    VideoReceiptLeaseLost,
    VideoReceiptRef,
    VideoSubmissionInProgress,
)
from novelvideo.task_backend.runners import video as runners
from tests.test_task_state_celery_zombie_ttl import _ctx
from tests.test_video_archive_delivery import _ArchiveDelivery, _archive_payload


def _setup(tmp_path, monkeypatch):
    ctx = _ctx(tmp_path)
    ctx.state_dir.mkdir()
    monkeypatch.setattr(config, "STATE_DIR", str(tmp_path / "instance"))
    save_custom_newapi_gateway(
        base_url="https://gateway.invalid/v1", api_key="test-key"
    )
    monkeypatch.setattr(registry, "_PORTS", registry._PORTS.copy())
    registry._PORTS.pop("video_receipts", None)

    post = AsyncMock(return_value={"id": "provider-1"})
    poll = AsyncMock(
        return_value={
            "data": {
                "id": "provider-1",
                "status": "success",
                "archive": _archive_payload("success", retryable=False),
            }
        }
    )
    refund = AsyncMock()
    monkeypatch.setattr(video.NewApiVideoGenerator, "_post_json", post)
    monkeypatch.setattr(video.NewApiVideoGenerator, "_get_json", poll)
    monkeypatch.setattr(video, "get_video_result_delivery", _ArchiveDelivery)
    monkeypatch.setattr(
        video, "_reserve_video_model_call", AsyncMock(return_value="reservation-1")
    )
    monkeypatch.setattr(video, "_confirm_video_model_call", AsyncMock())
    monkeypatch.setattr(video, "_refund_video_model_call", refund)
    return ctx, post, poll, refund


def _tree(directory):
    return sorted(
        (p.relative_to(directory), p.stat().st_size) for p in directory.rglob("*")
    )


@contextmanager
def _read_only_freezone(tmp_path, monkeypatch):
    if os.geteuid() == 0:
        pytest.skip("Root can write through read-only directory modes")
    ctx, post, poll, _ = _setup(tmp_path, monkeypatch)
    registry.register_port("task_backend", object())
    manager = Mock(spec=["update_progress_for_project"])
    monkeypatch.setattr(runners, "get_task_manager", lambda: manager)
    poll.side_effect = [
        {"data": {"id": "provider-1", "status": "running"}},
        poll.return_value,
    ]
    envelope = {
        "task_type": "freezone_video_gen",
        "__trusted_egress_context": TrustedEgressContext(
            envelope_id="envelope-1",
            project_id=ctx.project_id,
            task_type="freezone_video_gen",
            requester_user_id=ctx.requester_user_id,
            root_task_id="root-1",
            admission_id="admission-1",
            admitted_at="2026-01-01T00:00:00Z",
            membership_id=None,
            authz_version=1,
            billing_principal=BillingPrincipal("local", ctx.requester_user_id),
            credential=CredentialReference("local", "gateway", 1),
        ),
        "__video_resume": {"root_task_id": "root-1", "project_id": ctx.project_id},
        "payload": {
            "job_id": "job-1",
            "node_id": "node-1",
            "prompt": "A cup on a table",
            "backend": "newapi_video-model",
            "video_submission_version": 1,
        },
    }

    (ctx.state_dir / "marker").write_bytes(b"original")
    ctx.state_dir.chmod(0o555)
    try:
        with pytest.raises(PermissionError):
            (ctx.state_dir / "probe").write_bytes(b"probe")
        before = _tree(ctx.state_dir)
        yield ctx, envelope, post, poll
        assert _tree(ctx.state_dir) == before
    finally:
        ctx.state_dir.chmod(0o755)


async def test_freezone_platform_video_runs_on_read_only_state_with_injected_store(
    tmp_path, monkeypatch
):
    with _read_only_freezone(tmp_path, monkeypatch) as (ctx, envelope, post, poll):
        store = InMemoryVideoReceiptStore()
        registry.register_port("video_receipts", store)
        acquire = store.claim
        renewals = 0

        def claim(project, job_id):
            nonlocal renewals
            held = acquire(project, job_id)
            renew = held.renew

            def counted_renew():
                nonlocal renewals
                renew()
                renewals += 1

            monkeypatch.setattr(held, "renew", counted_renew)
            return held

        monkeypatch.setattr(store, "claim", claim)
        result = await runners._run_freezone_video_gen_async(envelope, ctx)
        assert result["job_id"] == "job-1"
        assert Path(result["output_path"]).read_bytes() == b"archived-video"
        assert result["generation_history_record"]["status"] == "completed"
        assert post.await_count == 1
        assert poll.await_count == 2
        receipt = store.receipts()[(ctx.project_id, "job-1")]
        assert receipt["task_id"] == "provider-1"
        assert receipt["reservation_id"] == "reservation-1"
        assert receipt["delivery_state"] == "completed"
        assert receipt["resume"] == envelope["__video_resume"]
        assert renewals >= 2
        assert list(tmp_path.rglob("accepted_video_jobs")) == []


async def test_same_run_on_read_only_state_fails_with_the_default_file_store(
    tmp_path, monkeypatch
):
    with _read_only_freezone(tmp_path, monkeypatch) as (ctx, envelope, post, _):
        with pytest.raises(PermissionError):
            await runners._run_freezone_video_gen_async(envelope, ctx)
        assert post.await_count == 0


async def test_single_video_receipt_goes_through_the_store(tmp_path, monkeypatch):
    ctx, post, _, _ = _setup(tmp_path, monkeypatch)
    store = InMemoryVideoReceiptStore()
    registry.register_port("video_receipts", store)
    envelope = {
        "task_type": "single_video",
        "episode": 3,
        "beat_num": 2,
        "__video_resume": {"root_task_id": "root-1"},
        "payload": {
            "video_submission_version": 1,
            "config": {
                "video_backend": "newapi_video-model",
                "prompt": "A cup on a table",
            },
        },
    }
    await runners._run_single_video_async(envelope, ctx)
    assert post.await_count == 1
    key = (ctx.project_id, single_video_job_id("root-1", 3, 2))
    receipt = store.receipts()[key]
    assert receipt["task_id"] == "provider-1"
    assert receipt["delivery_state"] == "completed"

    await runners._run_single_video_async(envelope, ctx)
    assert post.await_count == 1
    assert store.receipts()[key]["task_id"] == "provider-1"
    assert list(tmp_path.rglob("accepted_video_jobs")) == []


async def test_lost_claim_during_polling_stops_the_worker_without_resubmitting(
    tmp_path, monkeypatch
):
    ctx, post, poll, refund = _setup(tmp_path, monkeypatch)
    now = 0.0
    store = InMemoryVideoReceiptStore(ttl_seconds=10, clock=lambda: now)
    registry.register_port("video_receipts", store)
    other_worker = None

    def take_over(url):
        nonlocal now, other_worker
        if other_worker is None:
            now += 11
            other_worker = store.claim(ctx, "job-1")
            return {"data": {"id": "provider-1", "status": "running"}}
        return poll.return_value

    poll.side_effect = take_over
    model = video.NewApiVideoGenerator(model="video-model")
    try:
        with pytest.raises(VideoSubmissionInProgress) as exc:
            await model.generate(
                image_path=None,
                prompt="A cup on a table",
                output_path=str(tmp_path / "video.mp4"),
                accepted_job_receipt=VideoReceiptRef(ctx, "job-1"),
                video_resume={"root_task_id": "root-1"},
                poll_interval=0,
                max_polls=2,
            )
        assert isinstance(exc.value, VideoReceiptLeaseLost)
        assert post.await_count == 1
        assert poll.await_count == 1
        refund.assert_not_awaited()
        assert store.receipts()[(ctx.project_id, "job-1")]["task_id"] == "provider-1"
    finally:
        if other_worker is not None:
            other_worker.release()
