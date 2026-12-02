"""Receipt-backed video placement on a worker that is not the project home node."""

import os
import stat
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from novelvideo.ports import registry
from novelvideo.ports.authz import BillingPrincipal
from novelvideo.ports.model_credentials import CredentialReference
from novelvideo.ports.testing.video_receipts import InMemoryVideoReceiptStore
from novelvideo.task_backend import run_core
from novelvideo.task_backend.runners import video
from tests.test_task_runner_home_node_placement import (
    _ctx,
    _FakeTaskManager,
    _verified_delivery,
)
from tests.test_video_receipt_store_injection import _setup


@pytest.fixture
def worker(tmp_path, monkeypatch):
    if os.geteuid() == 0:
        pytest.skip("Root can write through read-only directory modes")

    _, post, _, _ = _setup(tmp_path, monkeypatch)
    ctx = _ctx(tmp_path, is_home_node=False)
    ctx.output_dir.mkdir()
    delivery = _verified_delivery(
        task_type="freezone_video_gen",
        payload={
            "job_id": "job-1",
            "node_id": "node-1",
            "prompt": "A cup on a table",
            "backend": "newapi_video-model",
            "video_submission_version": 1,
        },
    )
    delivery = replace(
        delivery,
        scope=delivery.payload["job_id"],
        admission=replace(
            delivery.admission,
            billing_principal=BillingPrincipal(kind="platform", id="platform"),
            credential=CredentialReference("platform", "gateway", 1),
        ),
    )
    manager = _FakeTaskManager()
    monkeypatch.setattr(video, "get_task_manager", lambda: manager)
    monkeypatch.setattr(run_core, "is_cancel_requested", AsyncMock(return_value=False))
    monkeypatch.setattr(run_core, "_emit_project_task_metrics", AsyncMock())

    assert list(ctx.state_dir.iterdir()) == []
    mode = stat.S_IMODE(ctx.state_dir.stat().st_mode)
    ctx.state_dir.chmod(0o555)
    try:
        yield delivery, ctx, manager, post
    finally:
        ctx.state_dir.chmod(mode)


def test_receipt_backed_canvas_video_completes_off_home_with_a_store_that_is_not_node_local(
    worker,
):
    delivery, ctx, manager, post = worker
    store = InMemoryVideoReceiptStore()
    store.receipts_are_node_local = False
    registry.register_port("video_receipts", store)

    result = run_core.run_project_task_core_sync(
        delivery, ctx, manager, run_task_id=delivery.admission.root_task_id
    )

    assert len(manager.completed) == 1
    assert manager.failed == []
    post.assert_awaited_once()
    receipt = store.receipts()[(ctx.project_id, delivery.scope)]
    assert receipt["task_id"] == "provider-1"
    output = Path(result["output_path"]).resolve()
    assert output.is_relative_to(ctx.output_dir.resolve())
    assert output.is_file()
    assert list(ctx.state_dir.rglob("*")) == []


def assert_home_required(worker):
    delivery, ctx, manager, post = worker
    with pytest.raises(HTTPException) as exc:
        run_core.run_project_task_core_sync(
            delivery, ctx, manager, run_task_id=delivery.admission.root_task_id
        )

    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "project_not_on_this_node"
    post.assert_not_awaited()
    assert manager.updates == []
    assert manager.completed == []
    assert manager.failed == []


def test_receipt_backed_canvas_video_still_requires_home_with_the_file_store(worker):
    assert_home_required(worker)


def test_receipt_backed_canvas_video_requires_home_when_a_store_does_not_declare_locality(
    worker,
):
    class StoreWithoutLocality:
        def __init__(self):
            store = InMemoryVideoReceiptStore()
            self.claim = store.claim
            self.read = store.read
            self.exists = store.exists

    registry.register_port("video_receipts", StoreWithoutLocality())
    assert_home_required(worker)
