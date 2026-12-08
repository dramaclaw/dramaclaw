import asyncio
import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from support.video_receipts import receipt_file, receipt_ref

from novelvideo import config, ports
from novelvideo.ports import registry
from novelvideo.ports.local.tasks import InlineTaskBackend
from novelvideo.freezone.video_reconciliation import reconcile_freezone_video_job
from novelvideo.freezone.video_submission import (
    VideoSubmissionInProgress,
    VideoSubmissionUnknown,
)
from novelvideo.generators import video_generator as video
from novelvideo.ports.local import LocalAuthz
from novelvideo.project_context import ProjectContext
from novelvideo.task_backend.consumer import TaskEnvelopeConsumer
from novelvideo.task_backend.producer import TaskEnvelopeProducer
from novelvideo.task_backend.run_core import run_project_task_core_sync
from novelvideo.task_state import get_task_manager


def generator():
    return video.NewApiVideoGenerator(
        api_key="test-key", endpoint="https://gateway.invalid/v1", model="video-model"
    )


@pytest.mark.asyncio
async def test_concurrent_delivery_and_legacy_replay_cannot_send_again(
    monkeypatch, tmp_path
):
    model = generator()
    reserve = AsyncMock(return_value="reservation")
    monkeypatch.setattr(video, "_reserve_video_model_call", reserve)
    refund = AsyncMock()
    monkeypatch.setattr(video, "_refund_video_model_call", refund)
    entered, release = asyncio.Event(), asyncio.Event()

    async def post(*args):
        entered.set()
        await release.wait()
        raise video.NewApiVideoError("last channel rejected", status_code=429)

    submit = AsyncMock(side_effect=post)
    monkeypatch.setattr(model, "_post_json", submit)
    kwargs = dict(
        image_path=None,
        prompt="cup",
        output_path=str(tmp_path / "result.mp4"),
        accepted_job_receipt=receipt_ref(tmp_path, "job"),
    )
    with pytest.raises(VideoSubmissionUnknown, match="legacy_job_without_receipt"):
        await model.generate(**kwargs, allow_new_video_submission=False)
    submit.assert_not_awaited()
    original = asyncio.create_task(model.generate(**kwargs))
    await asyncio.wait_for(entered.wait(), timeout=3)
    try:
        with pytest.raises(VideoSubmissionInProgress):
            await model.generate(**kwargs)
    finally:
        release.set()
    with pytest.raises(VideoSubmissionUnknown, match="ambiguous_submit"):
        await original
    with pytest.raises(VideoSubmissionUnknown, match="no_acceptance_receipt"):
        await model.generate(**kwargs)
    submit.assert_awaited_once()
    reserve.assert_awaited_once()
    refund.assert_not_awaited()


@pytest.mark.asyncio
async def test_connection_refused_allows_a_fresh_submission(monkeypatch, tmp_path):
    import aiohttp
    from aiohttp.client_reqrep import ConnectionKey

    model = generator()
    connection = ConnectionKey("gateway.invalid", 443, True, True, None, None, None)
    error = aiohttp.ClientConnectorError(connection, ConnectionRefusedError("refused"))
    submit = AsyncMock(side_effect=[error, TimeoutError("lost reply")])
    monkeypatch.setattr(model, "_post_json", submit)
    monkeypatch.setattr(
        video, "_reserve_video_model_call", AsyncMock(return_value="reservation")
    )
    refund = AsyncMock()
    monkeypatch.setattr(video, "_refund_video_model_call", refund)
    receipt = receipt_ref(tmp_path, "job")
    args = dict(
        image_path=None,
        prompt="test",
        output_path=str(tmp_path / "out.mp4"),
        accepted_job_receipt=receipt,
    )
    result = await model.generate(**args)
    assert result.status == video.VideoGenStatus.FAILED
    assert not receipt_file(receipt).exists()
    refund.assert_awaited_once()
    with pytest.raises(VideoSubmissionUnknown):
        await model.generate(**args)
    assert receipt_file(receipt).exists()
    assert submit.await_count == 2


@pytest.mark.parametrize("poll_task_id", ["task_abc", "task_other"])
async def test_receipt_poll_checks_public_task_id(monkeypatch, tmp_path, poll_task_id):
    model = generator()
    monkeypatch.setattr(video, "_reserve_video_model_call", AsyncMock(return_value="reserved"))
    monkeypatch.setattr(video, "_confirm_video_model_call", AsyncMock())
    monkeypatch.setattr(video, "get_video_result_delivery", lambda: None)
    identity = {"id": 4821, "task_id": "task_abc"}
    monkeypatch.setattr(model, "_post_json", AsyncMock(return_value={"data": identity}))
    polled = {**identity, "task_id": poll_task_id}
    polls = [
        {"data": {**polled, "status": "IN_PROGRESS"}},
        {"data": {**polled, "status": "SUCCESS", "url": "data:video/mp4;base64,dmlkZW8="}},
    ]
    monkeypatch.setattr(model, "_get_json", AsyncMock(side_effect=polls))
    output = tmp_path / "video.mp4"
    generation = model.generate(
        image_path=None,
        prompt="cup",
        output_path=str(output),
        accepted_job_receipt=receipt_ref(tmp_path, "job"),
        poll_interval=0,
        max_polls=2,
    )
    if poll_task_id != identity["task_id"]:
        with pytest.raises(VideoSubmissionUnknown, match="poll_identity_mismatch"):
            await generation
        return

    result = await generation
    assert result.status is video.VideoGenStatus.DONE
    assert result.task_id == poll_task_id
    assert output.read_bytes() == b"video"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "poll_result", [{"data": {"status": "running"}}, OSError("poll dropped")]
)
async def test_accepted_poll_failure_retains_original_provider_identity(
    monkeypatch, tmp_path, poll_result
):
    model = generator()
    monkeypatch.setattr(
        video, "_reserve_video_model_call", AsyncMock(return_value="reserved")
    )
    refund = AsyncMock()
    monkeypatch.setattr(video, "_refund_video_model_call", refund)
    submit = AsyncMock(return_value={"id": "provider-1"})
    monkeypatch.setattr(model, "_post_json", submit)
    poll = AsyncMock(side_effect=[poll_result, poll_result])
    monkeypatch.setattr(model, "_get_json", poll)
    for _ in range(2):
        with pytest.raises(VideoSubmissionUnknown) as pending:
            await model.generate(
                image_path=None,
                prompt="cup",
                output_path=str(tmp_path / "r.mp4"),
                accepted_job_receipt=receipt_ref(tmp_path, "job"),
                max_polls=1,
                poll_interval=0,
            )
        assert pending.value.review_metadata()["provider_task_id"] == "provider-1"
        assert pending.value.reason == "accepted_poll_incomplete"
    assert poll.await_count == 2
    submit.assert_awaited_once()
    refund.assert_not_awaited()


@pytest.mark.parametrize("backend", ["inline", "celery"])
@pytest.mark.parametrize("stage", ["before_intent", "after_intent", "parked"])
@pytest.mark.parametrize("task_type", ["freezone_video_gen", "single_video"])
def test_dead_worker_preserves_only_dispatched_video_orders(
    tmp_path, monkeypatch, backend, stage, task_type
):
    from test_task_state_celery_zombie_ttl import _ctx
    from novelvideo.task_state import TaskStateManager

    ctx = _ctx(tmp_path)
    manager = TaskStateManager()
    meta = {
        "backend": backend,
        "video_recovery_digest": "verified",
        "owner": {"pid": 123},
    }
    if stage == "parked":
        meta.update(
            error_code="VIDEO_SUBMISSION_UNKNOWN",
            settlement_status="awaiting_reconciliation",
        )
    episode = 3 if task_type == "single_video" else 0
    coordinates = (
        {"beat_num": 2} if task_type == "single_video" else {"scope": "original"}
    )
    task = manager.create_task_for_project(
        ctx, task_type, episode, **coordinates, metadata=meta
    )
    manager.update_progress_for_project(
        ctx, task_type, episode, **coordinates, status="running"
    )
    if stage == "after_intent":
        job_id = (
            f"single.3.2.{task.task_id}" if task_type == "single_video" else "original"
        )
        path = ctx.state_dir / "freezone" / "accepted_video_jobs" / f"{job_id}.json"
        path.parent.mkdir(parents=True)
        path.write_text('{"state": "submitting"}')
    with manager._connect_context(ctx, skip_auto_sweep=True) as conn:
        conn.execute(
            "UPDATE task_states SET updated_at = '2000-01-01T01:00:00Z' WHERE task_id = ?",
            (task.task_id,),
        )
    monkeypatch.setattr("novelvideo.task_state.owner_alive", lambda owner: False)
    manager.sweep_stale_tasks_for_project(ctx)
    row = manager.get_task_for_project(ctx, task_type, episode, **coordinates)
    if stage == "before_intent":
        assert row.status == "failed"
    else:
        assert row.status == "running"
        assert row.metadata["error_code"] == "VIDEO_SUBMISSION_UNKNOWN"
        assert row.metadata["settlement_status"] == "awaiting_reconciliation"
        assert not row.expires_at


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "upstream,terminal", [("failed", "failed"), ("canceled", "cancelled")]
)
async def test_poll_confirmed_failure_is_durable(
    monkeypatch, tmp_path, upstream, terminal
):
    model = generator()
    submit = AsyncMock(return_value={"id": "provider-1"})
    poll = AsyncMock(return_value={"data": {"id": "provider-1", "status": upstream}})
    monkeypatch.setattr(model, "_post_json", submit)
    monkeypatch.setattr(model, "_get_json", poll)
    monkeypatch.setattr(
        video, "_reserve_video_model_call", AsyncMock(return_value="reservation")
    )

    class WorkerDied(BaseException):
        pass

    refund = AsyncMock(side_effect=[WorkerDied(), None])
    monkeypatch.setattr(video, "_refund_video_model_call", refund)
    receipt = receipt_ref(tmp_path, "job")
    args = dict(
        image_path=None,
        prompt="cup",
        output_path=str(tmp_path / "job.mp4"),
        video_resume={"root_task_id": "order"},
        accepted_job_receipt=receipt,
    )
    with pytest.raises(WorkerDied):
        await model.generate(**args)
    result = await model.generate(**args)
    assert result.status == video.VideoGenStatus.FAILED
    assert refund.await_count == 2
    assert refund.await_args.args == ("reservation",)
    assert refund.await_args.kwargs["provider_task_id"] == "provider-1"
    assert json.loads(receipt_file(receipt).read_text())["delivery_state"] == terminal
    submit.assert_awaited_once()
    poll.assert_awaited_once()


def _try_video_with_blocked_ticket(state_dir, root, pipe):
    from types import SimpleNamespace
    from novelvideo import config
    from novelvideo.ports.local.tasks import InlineTaskBackend
    from novelvideo.ports.registry import register_port

    config.STATE_DIR = state_dir
    backend = InlineTaskBackend()
    remember = backend.remember_video_history_ticket

    def enter_sqlite(*args):
        pipe.send("before_insert")
        remember(*args)

    backend.remember_video_history_ticket = enter_sqlite
    register_port("task_backend", backend)
    model = generator()
    model._request_egress_context = lambda _: SimpleNamespace(
        billing_principal=SimpleNamespace(kind="local"),
        is_organization=False,
        root_task_id="new",
        project_id="project",
        requester_user_id="user",
    )

    async def post(*args):
        (root / "submitted").touch()
        return {"id": "provider-1"}

    model._post_json = post
    asyncio.run(
        model.generate(
            image_path=None,
            prompt="cup",
            output_path=str(root / "job.mp4"),
            accepted_job_receipt=receipt_ref(root, "job"),
            max_polls=0,
            video_resume={"flat": {"payload": {"node_id": "node"}}},
        )
    )


def test_worker_killed_before_first_ticket_cannot_create_paid_job(
    tmp_path, monkeypatch
):
    import multiprocessing
    from novelvideo import config
    from novelvideo.ports.local import video_history

    monkeypatch.setattr(config, "STATE_DIR", str(tmp_path / "instance-state"))
    spawn = multiprocessing.get_context("spawn")
    parent_pipe, child_pipe = spawn.Pipe()
    process = spawn.Process(
        target=_try_video_with_blocked_ticket,
        args=(config.STATE_DIR, tmp_path, child_pipe),
    )
    with video_history._connect() as conn:
        conn.execute("BEGIN EXCLUSIVE")
        process.start()
        child_pipe.close()
        try:
            assert parent_pipe.poll(15) and parent_pipe.recv() == "before_insert"
        finally:
            process.kill()
            process.join(10)
            parent_pipe.close()
    assert process.exitcode != 0
    assert video_history._claim_due(4, set(), "")[0] == []
    assert not receipt_file(receipt_ref(tmp_path, "job")).exists()
    for name in ("submitted", "job.mp4"):
        assert not (tmp_path / name).exists()


@pytest.mark.asyncio
async def test_pending_or_missing_receipts_yield_to_the_next_due_ticket(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace
    from novelvideo import config
    from novelvideo.ports.local import video_history

    ctx = SimpleNamespace(project_id="p", requester_user_id="u", state_dir=tmp_path)
    monkeypatch.setattr(config, "STATE_DIR", str(tmp_path))
    monkeypatch.setattr(
        video_history, "resolve_project_context", AsyncMock(return_value=ctx)
    )
    manager = Mock()
    manager.get_task_for_project.side_effect = lambda *args, scope: SimpleNamespace(
        task_id=scope,
        status="running",
        metadata={"settlement_status": "awaiting_reconciliation"},
    )
    monkeypatch.setattr(video_history, "get_task_manager", lambda: manager)
    reconcile = AsyncMock(return_value={"status": "completed"})
    monkeypatch.setattr(video_history, "reconcile_freezone_video_job", reconcile)
    path = tmp_path / "freezone" / "accepted_video_jobs"
    path.mkdir(parents=True)
    for n in range(4):
        job = f"unknown-{n}"
        video_history.remember_ticket(ctx, job, job)
        if n:
            (path / f"{job}.json").write_text('{"state":"submitting"}')
    video_history.remember_ticket(ctx, "delivered", "delivered")
    (path / "delivered.json").write_text(
        json.dumps(
            {"delivery_state": "completed", "task_id": "upstream", "route": "route"}
        )
    )
    recovery = video_history.VideoHistoryRecovery(None)
    for _ in range(4):
        await recovery.schedule()
        await recovery.drain()
    reconcile.assert_not_awaited()
    await recovery.schedule()
    await recovery.drain()
    reconcile.assert_awaited_once()
    assert reconcile.await_args.kwargs["job_id"] == "delivered"


@pytest.mark.asyncio
async def test_recovery_slots_refill_while_other_tickets_are_blocked(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace
    from novelvideo import config
    from novelvideo.ports.local import video_history

    monkeypatch.setattr(config, "STATE_DIR", str(tmp_path))
    ctx = SimpleNamespace(project_id="p", requester_user_id="u")
    recovery = video_history.VideoHistoryRecovery(None)
    started = []
    exited = []
    first_four = asyncio.Event()
    fifth = asyncio.Event()
    release = asyncio.Event()

    async def process(ticket, producer, stop):
        run_id = ticket[0]
        started.append(run_id)
        if len(started) == 4:
            first_four.set()
        if len(started) == 5:
            fifth.set()
        try:
            if run_id == "1":
                await release.wait()
                video_history.forget_ticket(run_id)
            else:
                await asyncio.Event().wait()
        finally:
            exited.append(run_id)

    monkeypatch.setattr(video_history, "_recover", process)
    for index in range(5):
        ctx.requester_user_id = f"user-{index}"
        video_history.remember_ticket(ctx, str(index), str(index))
    try:
        await asyncio.gather(recovery.schedule(), recovery.schedule())
        await asyncio.wait_for(first_four.wait(), 2)
        assert set(started) == {"0", "1", "2", "3"}
        # Even an expired SQLite claim cannot locally re-enter an active job.
        with video_history._connect() as conn:
            conn.execute("UPDATE tickets SET due=0")
        release.set()
        await recovery.active["1"][0]
        await recovery.schedule()
        await asyncio.wait_for(fifth.wait(), 2)
        assert started[-1] == "4" and len(recovery.active) == 4
    finally:
        await asyncio.wait_for(recovery.drain(stop=True), 2)
    assert sorted(exited) == sorted(started) and not recovery.active


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["failed", "cancelled"])
async def test_inline_worker_retires_its_terminal_ticket(
    tmp_path, monkeypatch, terminal
):
    from types import SimpleNamespace
    from novelvideo import config
    from novelvideo.ports.local import tasks, video_history

    ctx = SimpleNamespace(project_id="p", requester_user_id="u")
    monkeypatch.setattr(config, "STATE_DIR", str(tmp_path))
    backend = tasks.InlineTaskBackend(consumer=SimpleNamespace(consume=AsyncMock()))
    row = SimpleNamespace(task_id="job", status=terminal)
    manager = Mock(get_task_for_project=Mock(return_value=row))
    job = tasks._InlineLaneJob(
        envelope={"task_type": "freezone_video_gen", "scope": "job"},
        ctx=ctx,
        manager=manager,
        run_task_id="job",
        metadata={},
    )
    video_history.remember_ticket(ctx, "job", "job")

    def execute(*args, **kwargs):
        if terminal == "failed":
            raise RuntimeError("provider rejected")
        return {"cancelled": True}

    monkeypatch.setattr(tasks, "run_project_task_core_sync", execute)
    if terminal == "failed":
        with pytest.raises(RuntimeError, match="provider rejected"):
            await backend._run_inline(backend._lanes["video"], job)
    else:
        await backend._run_inline(backend._lanes["video"], job)
    assert video_history._claim_due(4, set(), "")[0] == []


def _remember_ticket_in_worker(state_dir, runtime_dir, project, user, run_id, pipe):
    from types import SimpleNamespace
    from novelvideo import config
    from novelvideo.ports.local.video_history import remember_ticket
    from novelvideo.task_owner import current_owner

    config.STATE_DIR, config.RUNTIME_DIR = state_dir, runtime_dir
    ctx = SimpleNamespace(project_id=project, requester_user_id=user)
    owner = current_owner()
    remember_ticket(ctx, run_id, "job")
    pipe.send(owner)
    pipe.recv()  # The parent terminates this worker before it can park.


async def _run_one_maintenance_tick(backend, monkeypatch):
    from novelvideo.freezone import server_workflow_index, workflow_recovery

    recover = backend.recover_video_history_tickets

    async def stop_after_recovery():
        await recover()
        await backend.drain_video_history_tickets()
        raise asyncio.CancelledError

    with monkeypatch.context() as patch:
        patch.setattr(server_workflow_index, "sweep_server_workflow_runs", AsyncMock())
        patch.setattr(workflow_recovery, "sweep_workflow_recovery", AsyncMock())
        patch.setattr(backend, "recover_video_history_tickets", stop_after_recovery)
        with pytest.raises(asyncio.CancelledError):
            await server_workflow_index.run_server_workflow_sweeper()


async def _signed_video_job(monkeypatch, tmp_path, *, include_node=True):
    ctx = ProjectContext(
        project_id="project",
        project_name="demo",
        owner_type="user",
        owner_id="u",
        owner_username="user",
        requester_user_id="u",
        requester_username="user",
        requester_principals=(("user", "u"),),
        effective_role="editor",
        home_node_id="local",
        output_dir=tmp_path / "output",
        state_dir=tmp_path / "state",
        runtime_dir=tmp_path / "runtime",
        is_home_node=True,
    )
    from novelvideo.ports.local.tasks import InMemoryCancellationStore

    monkeypatch.setitem(
        registry._PORTS, "cancellation_store", InMemoryCancellationStore()
    )
    manager = get_task_manager()
    task_type = "freezone_video_gen"
    task = manager.create_task_for_project(
        ctx, task_type, 0, scope="job", queue_kind="video"
    )
    keyring = {"test": bytes(range(32))}
    authz = LocalAuthz()

    def clock():
        return datetime.now(timezone.utc)

    producer = TaskEnvelopeProducer(
        authz=authz,
        active_key_id="test",
        keyring=keyring,
        clock=clock,
        envelope_id_factory=lambda: uuid4().hex,
    )
    consumer = TaskEnvelopeConsumer(authz=authz, keyring=keyring, clock=clock)
    monkeypatch.setattr(ports, "get_task_envelope_consumer", lambda: consumer)

    monkeypatch.setattr(config, "STATE_DIR", str(tmp_path / "instance-state"))
    monkeypatch.setitem(
        registry._PORTS, "task_backend", InlineTaskBackend(producer=producer)
    )
    monkeypatch.setattr(
        "novelvideo.ports.local.video_history.resolve_project_context",
        AsyncMock(return_value=ctx),
    )
    flat = dict(
        episode=0,
        beat_num=None,
        scope="job",
        queue_kind="video",
        payload=dict(
            job_id="job",
            prompt="red cup",
            node_id="node",
            backend="newapi_video-model",
            video_submission_version=1,
        ),
    )
    if not include_node:
        flat["payload"].pop("node_id")
    signed = await producer.sign_top_level(
        user_id="u",
        root_task_id=task.task_id,
        task_type=task_type,
        project_id=ctx.project_id,
        payload=flat,
    )
    delivery = await consumer.consume(
        dict(
            task_envelope_v2=signed.to_dict(),
            project_id=ctx.project_id,
            requester_user_id="u",
            task_type=task_type,
            **flat,
        ),
        expected_root_task_id=task.task_id,
    )
    return ctx, manager, task, producer, delivery


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "restart_at",
    [
        "after_parking",
        "before_parking",
        "registration_locked",
        "accepted_poll",
        "accepted_no_node",
        "slow_recovery",
    ],
)
async def test_verified_receipt_recovers_original_signed_job_and_readable_output(
    monkeypatch, tmp_path, restart_at
):
    from test_video_archive_delivery import _ArchiveDelivery, _archive_payload

    ctx, manager, task, producer, delivery = await _signed_video_job(
        monkeypatch, tmp_path, include_node=restart_at != "accepted_no_node"
    )
    task_type = delivery.task_type
    model = generator()
    submit = AsyncMock(side_effect=TimeoutError("lost reply"))
    poll = AsyncMock(
        return_value={
            "data": {
                "status": "success",
                "id": "upstream-1",
                "archive": _archive_payload("success", retryable=False),
            }
        }
    )
    monkeypatch.setattr(model, "_post_json", submit)
    monkeypatch.setattr(model, "_get_json", poll)
    monkeypatch.setattr(video, "create_video_generator", lambda **kwargs: model)
    monkeypatch.setattr(video, "get_video_result_delivery", _ArchiveDelivery)
    # Check the durable local ticket at the actual paid POST boundary.
    from novelvideo.ports.local import video_history

    tickets_at_submit = []

    async def submit_without_response(*args):
        with video_history._connect() as conn:
            tickets_at_submit.append(
                conn.execute(
                    "SELECT job_id FROM tickets WHERE run_task_id=?", (task.task_id,)
                ).fetchone()
            )
        if restart_at in {"accepted_poll", "accepted_no_node", "slow_recovery"}:
            return {"id": "upstream-1"}
        raise TimeoutError("lost reply")

    submit.side_effect = submit_without_response
    if restart_at == "registration_locked":
        import sqlite3

        with video_history._connect() as conn:
            conn.execute("BEGIN EXCLUSIVE")
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                await asyncio.to_thread(
                    run_project_task_core_sync,
                    delivery,
                    ctx,
                    manager,
                    run_task_id=task.task_id,
                )
        submit.assert_not_awaited()
        poll.assert_not_awaited()
        assert not (
            ctx.state_dir / "freezone" / "accepted_video_jobs" / "job.json"
        ).exists()
        assert (
            manager.get_task_for_project(ctx, task_type, 0, scope="job").status
            == "failed"
        )
        return
    if restart_at in {"accepted_poll", "accepted_no_node", "slow_recovery"}:
        poll.side_effect = [
            TimeoutError("provider read timed out"),
            {"data": {"status": "running", "id": "upstream-1"}},
            poll.return_value,
        ]
    outcome = await asyncio.to_thread(
        run_project_task_core_sync, delivery, ctx, manager, run_task_id=task.task_id
    )
    assert outcome["pending"]
    assert tickets_at_submit == [("job",)]
    row = manager.get_task_for_project(ctx, task_type, 0, scope="job")
    assert row.status == "running"
    assert row.metadata["error_code"] == "VIDEO_SUBMISSION_UNKNOWN"
    assert manager.count_active_tasks_for_project_lane(ctx, "video") == 0
    assert manager.count_active_tasks_for_project_user_lane(ctx, " Video ") == 0
    path = ctx.state_dir / "freezone" / "accepted_video_jobs" / "job.json"
    receipt = json.loads(path.read_text())
    if restart_at in {"accepted_poll", "accepted_no_node", "slow_recovery"}:
        assert row.metadata["reason"] == "accepted_poll_incomplete"
        assert receipt["task_id"] == "upstream-1"
        backend = ports.get_task_backend()
        if restart_at == "accepted_poll":
            for suspect in (
                {**receipt, "task_id": "different-order"},
                {**receipt, "state": "submitting"},
                {k: v for k, v in receipt.items() if k != "task_id"},
                {**receipt, "resume": {**receipt["resume"], "project_id": "other"}},
            ):
                path.write_text(json.dumps(suspect))
                await _run_one_maintenance_tick(backend, monkeypatch)
                assert poll.await_count == 1 and submit.await_count == 1
                assert (
                    manager.get_task_for_project(ctx, task_type, 0, scope="job").status
                    == "running"
                )
                with video_history._connect() as conn:
                    conn.execute(
                        "UPDATE tickets SET due=0 WHERE run_task_id=?", (task.task_id,)
                    )
            path.write_text(json.dumps(receipt))
        if restart_at == "accepted_no_node":
            with monkeypatch.context() as patch:
                patch.setattr(
                    video,
                    "create_video_generator",
                    Mock(side_effect=ValueError("no gateway key")),
                )
                await _run_one_maintenance_tick(backend, monkeypatch)
            assert (
                manager.get_task_for_project(ctx, task_type, 0, scope="job").status
                == "running"
            )
            assert poll.await_count == 1 and submit.await_count == 1
            with video_history._connect() as conn:
                conn.execute(
                    "UPDATE tickets SET due=0 WHERE run_task_id=?", (task.task_id,)
                )
        if restart_at == "slow_recovery":
            import threading
            from novelvideo.freezone import server_workflow_index, workflow_recovery

            entered, exited = threading.Event(), threading.Event()

            async def slow_get(url):
                entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    exited.set()

            poll.side_effect = slow_get
            # The deadline runs on the provider's event loop, including when
            # the usual timeout for the overall task is disabled.
            with monkeypatch.context() as patch:
                patch.setenv("ST_PROJECT_TASK_TIMEOUT_S", "0")
                patch.setattr(video, "_STATUS_GET_TIMEOUT_SECONDS", 0.1)
                await asyncio.wait_for(_run_one_maintenance_tick(backend, patch), 3)
            assert entered.is_set() and exited.is_set()
            assert (
                manager.get_task_for_project(ctx, task_type, 0, scope="job").status
                == "running"
            )
            with video_history._connect() as conn:
                conn.execute(
                    "UPDATE tickets SET due=0 WHERE run_task_id=?", (task.task_id,)
                )
            entered.clear()
            exited.clear()
            unrelated_tick = asyncio.Event()

            async def normal_stage(**kwargs):
                if entered.is_set():
                    unrelated_tick.set()

            with monkeypatch.context() as patch:
                patch.setattr(
                    server_workflow_index, "sweep_server_workflow_runs", normal_stage
                )
                patch.setattr(workflow_recovery, "sweep_workflow_recovery", AsyncMock())
                loop = asyncio.create_task(
                    server_workflow_index.run_server_workflow_sweeper(0.02)
                )
                try:
                    await asyncio.wait_for(unrelated_tick.wait(), 3)
                    assert not exited.is_set()
                    # Another API worker sees an expired lease while the first
                    # worker is still in the GET. It must not enter that ticket.
                    with video_history._connect() as conn:
                        conn.execute(
                            "UPDATE tickets SET due=0 WHERE run_task_id=?",
                            (task.task_id,),
                        )
                    other = InlineTaskBackend(producer=producer)
                    await other.recover_video_history_tickets()
                    await asyncio.wait_for(other.drain_video_history_tickets(), 2)
                    assert poll.await_count == 3 and not exited.is_set()
                finally:
                    from fastapi import FastAPI
                    from novelvideo.api.app import _stop_server_workflow_sweeper

                    application = FastAPI()
                    application.state.server_workflow_sweeper = loop
                    await asyncio.wait_for(
                        _stop_server_workflow_sweeper(application), 3
                    )
                    assert loop.cancelled()
            assert exited.is_set() and not backend._video_history.active
            parked = manager.get_task_for_project(ctx, task_type, 0, scope="job")
            assert (
                parked.status == "running"
                and parked.metadata["reason"] == "recovery_interrupted"
            )
            assert poll.await_count == 3 and submit.await_count == 1
            with video_history._connect() as conn:
                conn.execute(
                    "UPDATE tickets SET due=0 WHERE run_task_id=?", (task.task_id,)
                )
            poll.side_effect = None
            await _run_one_maintenance_tick(backend, monkeypatch)
            assert (
                manager.get_task_for_project(ctx, task_type, 0, scope="job").status
                == "completed"
            )
            assert poll.await_count == 4 and submit.await_count == 1
            return
        # First sweep sees a running upstream job and returns the worker slot.
        await _run_one_maintenance_tick(backend, monkeypatch)
        assert poll.await_count == 2 and submit.await_count == 1
        assert (
            manager.get_task_for_project(ctx, task_type, 0, scope="job").status
            == "running"
        )
        with video_history._connect() as conn:
            conn.execute(
                "UPDATE tickets SET due=0 WHERE run_task_id=?", (task.task_id,)
            )
        await _run_one_maintenance_tick(backend, monkeypatch)
        recovered = manager.get_task_for_project(ctx, task_type, 0, scope="job")
        assert recovered.status == "completed"
        assert Path(recovered.result["output_path"]).read_bytes() == b"archived-video"
        assert poll.await_count == 3 and submit.await_count == 1
        assert all(
            call.args[0].endswith("/video/generations/upstream-1")
            for call in poll.await_args_list
        )
        assert video_history._claim_due(4, set(), "")[0] == []
        return
    args = dict(
        ctx=ctx,
        run_task_id=task.task_id,
        job_id="job",
        provider_task_id="upstream-1",
        route_fingerprint=receipt["route"],
        producer=producer,
    )
    with ports.get_video_receipt_store().claim(ctx, "job"):
        assert await reconcile_freezone_video_job(**args) == dict(
            status="pending",
            task_id=task.task_id,
            attempt_started=False,
        )
    if restart_at == "after_parking":
        # An order admitted before the local index existed has a provider receipt
        # but no ticket. Registration I/O must not terminally fail that paid order.
        video_history.forget_ticket(task.task_id)
        with video_history._connect() as conn:
            conn.execute("BEGIN EXCLUSIVE")
            assert await reconcile_freezone_video_job(**args) == dict(
                status="pending", task_id=task.task_id
            )
        assert (
            manager.get_task_for_project(ctx, task_type, 0, scope="job").status
            == "running"
        )
        assert json.loads(path.read_text())["task_id"] == "upstream-1"
        submit.assert_awaited_once()
        poll.assert_not_awaited()
    for substitutions in (
        dict(ctx=replace(ctx, requester_user_id="other")),
        dict(run_task_id="stale"),
        dict(route_fingerprint="0" * 64),
        dict(provider_task_id="../different"),
    ):
        with pytest.raises(ValueError):
            await reconcile_freezone_video_job(**{**args, **substitutions})
    with monkeypatch.context() as patch:
        patch.setattr(
            "novelvideo.task_backend.run_core.is_cancel_requested",
            AsyncMock(return_value=True),
        )
        cancelled = await asyncio.to_thread(
            run_project_task_core_sync, delivery, ctx, manager, run_task_id=task.task_id
        )
        assert cancelled["pending"]
        assert (
            manager.get_task_for_project(ctx, task_type, 0, scope="job").status
            == "running"
        )
    # A fresh signature alone cannot replace the binding of an active order.
    changed = replace(
        delivery, payload={**delivery.payload, "prompt": "different order"}
    )
    replay = await asyncio.to_thread(
        run_project_task_core_sync, changed, ctx, manager, run_task_id=task.task_id
    )
    assert replay == {"skipped": True}
    assert (
        manager.get_task_for_project(ctx, task_type, 0, scope="job").metadata[
            "video_recovery_digest"
        ]
        == row.metadata["video_recovery_digest"]
    )
    from novelvideo.freezone.canvas_lock import CanvasLockBusy
    from novelvideo.freezone import history

    with monkeypatch.context() as patch:
        patch.setattr(
            "novelvideo.freezone.history._history_write_lock",
            Mock(side_effect=asyncio.CancelledError),
        )
        assert await reconcile_freezone_video_job(**args) == dict(
            status="pending", task_id=task.task_id
        )
    assert json.loads(path.read_text())["delivery_state"] == "completed"
    parked = manager.get_task_for_project(ctx, task_type, 0, scope="job")
    assert parked.metadata["provider_task_id"] == "upstream-1"

    # Two failed lock acquisitions release the slot even when the task has no
    # overall deadline. A fresh local backend recovers from the persisted ticket.
    busy = Mock(
        side_effect=[CanvasLockBusy("history")] * 2 + [AssertionError("slot held")]
    )
    with monkeypatch.context() as patch:
        patch.setattr(history, "_history_write_lock", busy)
        assert await reconcile_freezone_video_job(**args) == dict(
            status="pending", task_id=task.task_id
        )
    assert busy.call_count == 2

    from novelvideo import task_state
    from novelvideo.ports.local.video_history import forget_ticket

    with manager._connect_context(ctx, skip_auto_sweep=True) as conn:
        row = conn.execute(
            "SELECT expires_at FROM task_states WHERE task_id = ?", (task.task_id,)
        ).fetchone()
        assert row["expires_at"] is None
        conn.execute(
            "UPDATE task_states SET updated_at = '2000-01-01T00:00:00Z' WHERE task_id = ?",
            (task.task_id,),
        )
    if restart_at == "before_parking":
        import multiprocessing
        from novelvideo.task_owner import owner_alive

        forget_ticket(task.task_id)
        monkeypatch.setattr(config, "RUNTIME_DIR", str(tmp_path / "owner-runtime"))
        spawn = multiprocessing.get_context("spawn")
        parent_pipe, child_pipe = spawn.Pipe()
        process = spawn.Process(
            target=_remember_ticket_in_worker,
            args=(
                config.STATE_DIR,
                config.RUNTIME_DIR,
                ctx.project_id,
                ctx.requester_user_id,
                task.task_id,
                child_pipe,
            ),
        )
        process.start()
        child_pipe.close()
        try:
            assert parent_pipe.poll(15)
            owner = parent_pipe.recv()
            assert owner_alive(owner)
            with manager._connect_context(ctx, skip_auto_sweep=True) as conn:
                conn.execute(
                    "UPDATE task_states SET result_json=json_set("
                    "json_remove(result_json, '$.task_metadata.settlement_status', "
                    "'$.task_metadata.error_code'), '$.task_metadata.backend', 'inline', "
                    "'$.task_metadata.owner', json(?)) WHERE task_id=?",
                    (json.dumps(owner), task.task_id),
                )
        finally:
            process.kill()
            process.join(10)
            parent_pipe.close()
        assert process.exitcode != 0 and owner_alive(owner) is False
    monkeypatch.setattr(task_state, "_task_manager", task_state.TaskStateManager())

    write_lock = history._history_write_lock
    with monkeypatch.context() as patch:

        def release_after_contention(*args):
            patch.setattr(history, "_history_write_lock", write_lock)
            raise CanvasLockBusy("history")

        patch.setattr(history, "_history_write_lock", release_after_contention)
        restarted = InlineTaskBackend(producer=producer)
        monkeypatch.setitem(registry._PORTS, "task_backend", restarted)
        await _run_one_maintenance_tick(restarted, patch)
    assert (
        manager.get_task_for_project(ctx, task_type, 0, scope="job").status
        == "completed"
    )
    for _ in range(2):
        assert await reconcile_freezone_video_job(**args) == dict(
            status="completed", task_id=task.task_id
        )
    row = manager.get_task_for_project(ctx, task_type, 0, scope="job")
    assert row.status == "completed"
    assert row.metadata["operation_status"] == "delivered"
    records = history.read_generation_history(
        project_dir=ctx.output_dir, canvas_id="default", node_id="node"
    )
    assert [record["id"] for record in records] == ["freezone_video_gen:job"]
    assert Path(row.result["output_path"]).read_bytes() == b"archived-video"
    with pytest.raises(ValueError, match="conflicts with the recorded acceptance"):
        await reconcile_freezone_video_job(
            **{**args, "provider_task_id": "another-task"}
        )
    terminal = json.loads(path.read_text())
    import hashlib

    assert terminal["delivery_sha256"] == hashlib.sha256(b"archived-video").hexdigest()
    assert terminal["delivery_state"] == "completed"
    assert terminal["delivery_size"] == len(b"archived-video")
    assert terminal["resume"]["root_task_id"] == task.task_id
    assert terminal["resume"]["project_id"] == ctx.project_id
    submit.assert_awaited_once()
    poll.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "encoding,chunks,valid",
    [
        ("identity", [b'{"status":', b'"ok"}'], True),
        ("identity", [b" " * 12, b" " * 12], False),
        ("gzip", [], False),
    ],
)
async def test_status_metadata_stream_budget(
    monkeypatch, tmp_path, encoding, chunks, valid
):
    from contextlib import asynccontextmanager

    monkeypatch.setattr(video, "_STATUS_MAX_BYTES", 16)
    seen = []

    class Response:
        status = 200
        headers = {"Content-Encoding": encoding}
        content_length = None

        @property
        def content(self):
            return self

        async def iter_chunked(self, size):
            assert encoding == "identity"
            for chunk in chunks:
                seen.append(chunk)
                yield chunk

    class Session:
        @asynccontextmanager
        async def get(self, url, *, headers):
            assert headers["Accept-Encoding"] == "identity"
            yield Response()

    @asynccontextmanager
    async def session(*, timeout, auto_decompress):
        assert (
            timeout.total == video.NEWAPI_VIDEO_HTTP_TIMEOUT_SECONDS
            and not auto_decompress
        )
        yield Session()

    monkeypatch.setattr(video.aiohttp, "ClientSession", session)
    if valid:
        assert await generator()._get_json("https://example.invalid") == {
            "status": "ok"
        }
    else:
        with pytest.raises(ValueError):
            await generator()._get_json("https://example.invalid")
    assert seen == chunks
    if valid:
        return

    model = generator()
    submit = AsyncMock(return_value={"id": "original"})
    refund = AsyncMock()
    monkeypatch.setattr(model, "_post_json", submit)
    monkeypatch.setattr(video, "_refund_video_model_call", refund)
    monkeypatch.setattr(
        video, "_reserve_video_model_call", AsyncMock(return_value="reserved")
    )
    for _ in range(2):
        with pytest.raises(VideoSubmissionUnknown, match="accepted_poll_incomplete"):
            await model.generate(
                image_path=None,
                prompt="cup",
                output_path=str(tmp_path / "r.mp4"),
                accepted_job_receipt=receipt_ref(tmp_path, "job"),
                max_polls=1,
                poll_interval=0,
            )
        assert (
            json.loads(receipt_file(receipt_ref(tmp_path, "job")).read_bytes())[
                "task_id"
            ]
            == "original"
        )
    submit.assert_awaited_once()
    refund.assert_not_awaited()


def test_video_receipt_read_is_bounded(monkeypatch, tmp_path):
    from novelvideo.utils import state_index_files

    monkeypatch.setattr(state_index_files, "VIDEO_RECEIPT_MAX_BYTES", 16)
    path = tmp_path / "order.json"
    path.write_bytes(b" " * 17)
    with pytest.raises(ValueError, match="size"):
        state_index_files.read_video_receipt_bytes(path)


@pytest.mark.asyncio
async def test_one_requester_leaves_recovery_capacity_for_a_later_requester(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace
    from novelvideo import config
    from novelvideo.ports.local import video_history

    monkeypatch.setattr(config, "STATE_DIR", str(tmp_path))
    recovery = video_history.VideoHistoryRecovery(None)
    entered = asyncio.Event()

    async def process(ticket, *_):
        if ticket[2] == "second":
            entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(video_history, "_recover", process)
    first = SimpleNamespace(project_id="project", requester_user_id="first")
    second = SimpleNamespace(project_id="other", requester_user_id="second")
    for index in range(6):
        video_history.remember_ticket(first, str(index), str(index))
    try:
        await recovery.schedule()
        video_history.remember_ticket(second, "later", "later")
        await recovery.schedule()
        await asyncio.wait_for(entered.wait(), 1)
        assert "later" in recovery.active
    finally:
        await recovery.drain(stop=True)


def test_ticket_claim_seeks_past_requester_backlog(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from novelvideo import config
    from novelvideo.ports.local import video_history

    monkeypatch.setattr(config, "STATE_DIR", str(tmp_path))
    with video_history._connect() as conn:
        conn.executemany(
            "INSERT INTO tickets VALUES (?,?,?,?,0)",
            ((str(i), "p", "first", str(i)) for i in range(5000)),
        )
        conn.execute("INSERT INTO tickets VALUES ('next','p','second','next',0)")

    connect = video_history._connect
    steps = []

    @contextmanager
    def counted():
        with connect() as conn:
            conn.set_progress_handler(lambda: steps.append(1) or 0, 100)
            yield conn

    monkeypatch.setattr(video_history, "_connect", counted)
    claimed, _ = video_history._claim_due(4, {"first"}, "")
    assert [t[0] for t in claimed] == ["next"]
    assert len(steps) < 10  # Under 1000 SQLite VM instructions, independent of backlog.


@pytest.mark.asyncio
async def test_platform_recovery_requests_one_poll_and_parks_without_credentials(
    tmp_path, monkeypatch
):
    from novelvideo.freezone.jobs import run_freezone_video_gen

    args = dict(
        project_dir=tmp_path,
        job_id="order",
        prompt="cup",
        backend="newapi_model",
        accepted_job_receipt=receipt_ref(tmp_path, "order"),
        poll_once=True,
    )
    model = Mock()
    model.generate = AsyncMock(
        side_effect=VideoSubmissionUnknown(args["job_id"], "waiting")
    )
    monkeypatch.setattr(video, "create_video_generator", lambda **_: model)
    with pytest.raises(VideoSubmissionUnknown, match="waiting"):
        await run_freezone_video_gen(**args)
    assert model.generate.await_args.kwargs["max_polls"] == 1
    assert model.generate.await_args.kwargs["poll_interval"] == 0

    monkeypatch.setattr(
        video, "create_video_generator", Mock(side_effect=ValueError("missing key"))
    )
    with pytest.raises(VideoSubmissionUnknown, match="poll_configuration_unavailable"):
        await run_freezone_video_gen(**args)


@pytest.mark.asyncio
@pytest.mark.parametrize("eventual_success", [False, True])
@pytest.mark.parametrize(
    "last_read", [TimeoutError(), {"data": {"id": "accepted", "status": "running"}}]
)
async def test_receiptless_poll_errors_preserve_original_paid_order(
    tmp_path, monkeypatch, eventual_success, last_read
):
    from test_video_archive_delivery import _ArchiveDelivery, _archive_payload

    model = generator()
    submit = AsyncMock(return_value={"id": "accepted"})
    refund = AsyncMock()
    review = AsyncMock()
    meter = Mock(
        mark_model_call_credit_settlement_for_review=review,
        mark_current_paid_execution_attempt=AsyncMock(),
    )
    monkeypatch.setattr(video, "get_usage_meter", lambda: meter)
    monkeypatch.setattr(video, "get_video_result_delivery", _ArchiveDelivery)
    monkeypatch.setattr(model, "_post_json", submit)
    monkeypatch.setattr(video, "_refund_video_model_call", refund)
    monkeypatch.setattr(
        video, "_reserve_video_model_call", AsyncMock(return_value="reserved")
    )
    monkeypatch.setattr(video, "_confirm_video_model_call", AsyncMock())
    outcomes = [TimeoutError(), last_read]
    if eventual_success:
        outcomes.append(
            {
                "data": {
                    "status": "success",
                    "id": "accepted",
                    "archive": _archive_payload("success", retryable=False),
                }
            }
        )
    poll = AsyncMock(side_effect=outcomes)
    monkeypatch.setattr(model, "_get_json", poll)
    result = await model.generate(
        image_path=None,
        prompt="cup",
        output_path=str(tmp_path / "video.mp4"),
        poll_interval=0,
        max_polls=len(outcomes),
    )
    assert result.status is (
        video.VideoGenStatus.DONE
        if eventual_success
        else video.VideoGenStatus.PROCESSING
    )
    assert result.task_id == "accepted"
    assert poll.await_count == len(outcomes)
    assert {call.args[0] for call in poll.await_args_list} == {
        f"{model.base_url}/video/generations/accepted"
    }
    assert review.await_count == (0 if eventual_success else 1)
    submit.assert_awaited_once()
    refund.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("restart_with", ["local_ticket", "original_delivery"])
async def test_single_video_api_retry_and_restart_poll_the_same_order(
    tmp_path, monkeypatch, restart_with
):
    from types import SimpleNamespace
    from novelvideo import config
    from novelvideo.api.routes import generation
    from novelvideo.api.schemas import SingleVideoRequest
    from novelvideo.ports import registry
    from novelvideo.ports.local import video_history
    from novelvideo.ports.local.tasks import (
        InlineTaskBackend,
        InMemoryCancellationStore,
    )
    from test_task_state_celery_zombie_ttl import _ctx
    from test_video_archive_delivery import _ArchiveDelivery, _archive_payload

    ctx = _ctx(tmp_path)
    monkeypatch.setattr(config, "STATE_DIR", str(tmp_path / "instance"))
    monkeypatch.setattr(
        generation,
        "_resolve_generation_project",
        AsyncMock(
            return_value=SimpleNamespace(
                ctx=ctx,
                username="bob",
                project_name="demo",
                output_dir=str(ctx.output_dir),
            )
        ),
    )
    monkeypatch.setattr(
        generation, "_api_audio_duration_seconds", AsyncMock(return_value=0.0)
    )
    store = AsyncMock()
    store.get_beats_as_dicts.return_value = [
        {"beat_number": 2, "video_mode": "first_frame", "video_prompt": "cup"}
    ]
    monkeypatch.setattr(
        generation, "make_sqlite_store_for_context", AsyncMock(return_value=store)
    )
    frame = ctx.output_dir / "frames/ep003/beat_02.png"
    frame.parent.mkdir(parents=True)
    frame.write_bytes(b"frame")
    keyring = {"test": bytes(range(32))}
    authz = LocalAuthz()

    def clock():
        return datetime.now(timezone.utc)

    producer = TaskEnvelopeProducer(
        authz=authz,
        active_key_id="test",
        keyring=keyring,
        clock=clock,
        envelope_id_factory=lambda: uuid4().hex,
    )
    consumer = TaskEnvelopeConsumer(authz=authz, keyring=keyring, clock=clock)
    deliveries = []
    consume = consumer.consume

    async def capture(*args, **kwargs):
        delivery = await consume(*args, **kwargs)
        deliveries.append(delivery)
        return delivery

    monkeypatch.setattr(consumer, "consume", capture)
    monkeypatch.setattr(ports, "get_task_envelope_consumer", lambda: consumer)
    monkeypatch.setitem(
        registry._PORTS, "cancellation_store", InMemoryCancellationStore()
    )

    def restart():
        backend = InlineTaskBackend(producer=producer, consumer=consumer)
        monkeypatch.setitem(registry._PORTS, "task_backend", backend)
        monkeypatch.setattr(generation, "get_task_backend", lambda: backend)
        return backend

    backend = restart()
    monkeypatch.setattr(
        video_history, "resolve_project_context", AsyncMock(return_value=ctx)
    )
    model = generator()
    monkeypatch.setattr(
        model,
        "_relay_frame_input",
        AsyncMock(return_value="https://example.invalid/frame"),
    )
    monkeypatch.setattr(video, "create_video_generator", lambda **_: model)
    monkeypatch.setattr(video, "get_video_result_delivery", _ArchiveDelivery)
    post = AsyncMock(side_effect=[{"id": "original"}, {"id": "regeneration"}])
    monkeypatch.setattr(model, "_post_json", post)
    state = {"available": False}

    async def poll(url):
        if not state["available"]:
            raise TimeoutError("not yet readable")
        return {
            "data": {
                "id": url.rsplit("/", 1)[-1],
                "status": "success",
                "archive": _archive_payload("success", retryable=False),
            }
        }

    get = AsyncMock(side_effect=poll)
    monkeypatch.setattr(model, "_get_json", get)
    reserve = AsyncMock(return_value="model-order")
    refund = AsyncMock()
    confirm = AsyncMock()
    monkeypatch.setattr(video, "_reserve_video_model_call", reserve)
    monkeypatch.setattr(video, "_refund_video_model_call", refund)
    monkeypatch.setattr(video, "_confirm_video_model_call", confirm)
    model_review = AsyncMock()
    meter = ports.get_usage_meter()
    monkeypatch.setitem(registry._PORTS, "usage_meter", meter)
    monkeypatch.setattr(
        meter,
        "mark_model_call_credit_settlement_for_review",
        model_review,
    )
    original_generate = model.generate

    async def short_poll(**kwargs):
        return await original_generate(**{**kwargs, "max_polls": 1, "poll_interval": 0})

    monkeypatch.setattr(model, "generate", short_poll)

    async def enqueue():
        return await generation.generate_single_video(
            "demo",
            3,
            2,
            SingleVideoRequest(video_backend="newapi_custom-video"),
            {"username": "bob"},
        )

    first = await enqueue()
    await asyncio.gather(*backend._background_tasks, return_exceptions=True)
    manager = get_task_manager()

    def task():
        return manager.get_task_for_project(ctx, "single_video", 3, beat_num=2)

    # Retry through the API after the first worker has fully exited.
    retry = await enqueue()
    await asyncio.gather(*backend._background_tasks, return_exceptions=True)
    assert post.await_count == 1, (post.await_count, task())
    assert retry["task_id"] == first["task_id"]
    assert (
        task().status == "running" and task().metadata["provider_task_id"] == "original"
    )
    assert manager.count_active_tasks_for_project_lane(ctx, "video") == 0
    assert (
        model_review.await_args.kwargs["metadata"]["source"]
        == "single_video_submission_unknown"
    )
    assert model_review.await_args.kwargs["metadata"]["provider_task_id"] == "original"
    assert "submission_metadata" not in reserve.await_args.kwargs
    job_id = task().metadata["operation_id"]
    receipt_path = ctx.state_dir / "freezone" / "accepted_video_jobs" / f"{job_id}.json"
    accepted = json.loads(receipt_path.read_bytes())
    submitting = {**accepted, "state": "submitting"}
    submitting.pop("task_id")
    receipt_path.write_text(json.dumps(submitting))
    assert (
        await reconcile_freezone_video_job(
            ctx=ctx,
            run_task_id=first["task_id"],
            job_id=job_id,
            provider_task_id="original",
            route_fingerprint=accepted["route"],
            producer=producer,
        )
    )["status"] == "pending"
    assert "task_id" not in json.loads(receipt_path.read_bytes())
    receipt_path.write_text(json.dumps(accepted))
    refund.assert_not_awaited()
    confirm.assert_not_awaited()
    state["available"] = True
    backend = restart()
    if restart_with == "original_delivery":
        await asyncio.to_thread(
            run_project_task_core_sync,
            deliveries[0],
            ctx,
            manager,
            run_task_id=first["task_id"],
        )
    else:
        await backend.recover_video_history_tickets()
        await backend.drain_video_history_tickets()
    confirm.assert_awaited_once()
    refund.assert_not_awaited()
    assert (
        task().status == "completed" and task().result["provider_task_id"] == "original"
    )
    assert Path(task().result["video_path"]).read_bytes() == b"archived-video"
    assert post.await_count == 1 and all(
        call.args[0].endswith("/original") for call in get.await_args_list
    )
    regenerated = await enqueue()
    await asyncio.gather(*backend._background_tasks, return_exceptions=True)
    assert regenerated["task_id"] != first["task_id"]
    assert post.await_count == 2 and task().result["provider_task_id"] == "regeneration"


@pytest.mark.asyncio
async def test_batch_video_beats_do_not_share_a_single_shot_order(
    tmp_path, monkeypatch
):
    from test_task_state_celery_zombie_ttl import _ctx
    from novelvideo.task_backend.runners import video as runner
    from novelvideo.utils.path_resolver import PathResolver

    ctx = _ctx(tmp_path)
    paths = PathResolver(str(ctx.output_dir), 3)
    for index in (1, 2):
        frame = paths.first_frame_for_video(index, use_director_render=False)
        frame.parent.mkdir(parents=True, exist_ok=True)
        frame.write_bytes(b"frame")

    model = Mock()

    async def generate(**settings):
        assert "accepted_job_receipt" not in settings
        Path(settings["output_path"]).write_bytes(b"video")
        return video.VideoGenResult(
            status=video.VideoGenStatus.DONE,
            provider_task_id=f"id-{settings['beat_num']}",
        )

    model.generate = AsyncMock(side_effect=generate)
    monkeypatch.setattr(video, "create_video_generator", lambda **_: model)
    monkeypatch.setattr(runner, "get_task_manager", Mock())
    result = await runner._run_video_generation_async(
        {
            "episode": 3,
            "__run_task_id": "batch",
            "payload": {
                "video_backend": "newapi_custom-video",
                "beats": [{"beat_number": i, "video_prompt": "cup"} for i in (1, 2)],
            },
        },
        ctx,
    )
    assert result["generated"] == 2
    assert [entry["provider_task_id"] for entry in result["items"]] == [
        "id-1",
        "id-2",
    ]
    assert model.generate.await_count == 2
