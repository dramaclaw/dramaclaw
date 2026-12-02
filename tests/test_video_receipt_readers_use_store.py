import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from novelvideo.freezone.video_reconciliation import (
    reconcile_freezone_video_job,
    video_resume_digest,
    video_resume_spec,
)
from novelvideo.freezone.workflow_video_receipts import archived_video_status
from novelvideo.ports import registry
from novelvideo.ports.local import video_history
from novelvideo.ports.testing.video_receipts import InMemoryVideoReceiptStore
from novelvideo.ports.video_receipts import VideoReceiptUnreadable
from novelvideo.task_identity import project_task_state_key
from novelvideo.task_state import TaskStateManager
from tests.test_freezone_video_submission_recovery import _signed_video_job
from tests.test_task_state_celery_zombie_ttl import _backdate, _ctx


@pytest.fixture
def store(monkeypatch):
    monkeypatch.setattr(registry, "_PORTS", registry._PORTS.copy())
    store = InMemoryVideoReceiptStore()
    registry.register_port("video_receipts", store)
    return store


@pytest.fixture
def archive(tmp_path):
    ctx = _ctx(tmp_path)
    task_type = "freezone_video_gen"
    action = {
        "task_type": task_type,
        "task_key": project_task_state_key(task_type, ctx.project_id, 0, scope="job"),
        "node_id": "node",
        "job_id": "job",
        "receipt_task_id": "run",
    }
    return ctx, action


def test_archived_delivery(store, archive):
    ctx, action = archive
    relative = "freezone/_outputs/freezone_video_gen/job.mp4"
    output = ctx.output_dir / relative
    output.parent.mkdir(parents=True)
    output.write_bytes(b"video")
    with store.claim(ctx, "job") as claim:
        claim.write(
            {
                "delivery_state": "completed",
                "delivery_size": 5,
                "delivery_sha256": hashlib.sha256(b"video").hexdigest(),
                "task_id": "upstream",
                "route": "route",
                "resume": {
                    "root_task_id": "run",
                    "project_id": ctx.project_id,
                    "flat": {
                        "scope": "job",
                        "payload": {
                            "job_id": "job",
                            "node_id": "node",
                            "canvas_id": "canvas",
                        },
                    },
                },
            }
        )
    version = output.stat().st_mtime_ns
    assert archived_video_status(ctx, "canvas", action, None) == {
        "status": "completed",
        "result": {
            "output_url": f"/static/projects/{ctx.project_id}/{relative}?v={version}"
        },
    }


def test_archived_size_limit(store, archive, monkeypatch):
    ctx, action = archive

    def too_large(project, job_id):
        raise VideoReceiptUnreadable(job_id, "too_large")

    monkeypatch.setattr(store, "read", too_large)
    assert archived_video_status(ctx, "canvas", action, None, include_pending=True) == {
        "status": "running",
        "awaiting_reconciliation": True,
        "receipt_task_id": "run",
        "reason": "video_receipt_size_limit",
    }


async def test_history_recovers_recorded_provider(store, tmp_path, monkeypatch):
    ctx = _ctx(tmp_path)
    monkeypatch.setattr(
        video_history, "resolve_project_context", AsyncMock(return_value=ctx)
    )
    manager = Mock()
    manager.get_task_for_project.return_value = SimpleNamespace(
        task_id="run",
        status="running",
        metadata={"settlement_status": "awaiting_reconciliation"},
    )
    monkeypatch.setattr(video_history, "get_task_manager", lambda: manager)
    reconcile = AsyncMock(return_value={"status": "pending"})
    monkeypatch.setattr(video_history, "reconcile_freezone_video_job", reconcile)
    with store.claim(ctx, "job") as claim:
        claim.write({"task_id": "upstream", "route": "recorded-route"})
    await video_history._recover(
        ("run", ctx.project_id, ctx.requester_user_id, "job"), None, None
    )
    reconcile.assert_awaited_once_with(
        ctx=ctx,
        job_id="job",
        run_task_id="run",
        provider_task_id="upstream",
        route_fingerprint="recorded-route",
        producer=None,
        local_recovery_stop=None,
    )


async def test_reconciliation_binds_provider(store, tmp_path, monkeypatch):
    ctx, manager, task, producer, delivery = await _signed_video_job(
        monkeypatch, tmp_path
    )
    spec = video_resume_spec(delivery)
    manager.update_progress_for_project(
        ctx,
        delivery.task_type,
        0,
        scope="job",
        metadata={"video_recovery_digest": video_resume_digest(spec)},
    )
    route = "a" * 64
    intent = {
        "state": "submitting",
        "route": route,
        "reservation_id": "reservation",
        "resume": spec,
    }
    with store.claim(ctx, "job") as claim:
        claim.write(intent)
    monkeypatch.setattr(
        "novelvideo.task_backend.run_core.run_project_task_core_sync",
        Mock(return_value={}),
    )
    await reconcile_freezone_video_job(
        ctx=ctx,
        run_task_id=task.task_id,
        job_id="job",
        provider_task_id="upstream",
        route_fingerprint=route,
        producer=producer,
    )
    assert store.read(ctx, "job") == {
        "route": route,
        "reservation_id": "reservation",
        "resume": spec,
        "task_id": "upstream",
        "provider_request_id": "",
    }


def test_sweep_preserves_only_recorded_job(store, tmp_path, monkeypatch):
    ctx = _ctx(tmp_path)
    manager = TaskStateManager()
    for job in ("recorded", "missing"):
        task = manager.create_task_for_project(
            ctx,
            "freezone_video_gen",
            0,
            scope=job,
            metadata={
                "backend": "inline",
                "owner": {"pid": 123},
                "video_recovery_digest": "verified",
            },
        )
        manager.update_progress_for_project(ctx, "freezone_video_gen", 0, scope=job)
        _backdate(manager, ctx, task.task_id, minutes=3000)
    with store.claim(ctx, "recorded") as claim:
        claim.write({"state": "submitting"})
    monkeypatch.setattr("novelvideo.task_state.owner_alive", lambda owner: False)
    manager.sweep_stale_tasks_for_project(ctx)
    assert (
        manager.get_task_for_project(
            ctx, "freezone_video_gen", 0, scope="missing"
        ).status
        == "failed"
    )
    recorded = manager.get_task_for_project(
        ctx, "freezone_video_gen", 0, scope="recorded"
    )
    assert recorded.status == "running"
    assert recorded.metadata["settlement_status"] == "awaiting_reconciliation"
