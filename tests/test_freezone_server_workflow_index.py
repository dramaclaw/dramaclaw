"""Workflow recovery fails a dead process's tasks before it enqueues the next drive."""

import multiprocessing
import socket
import threading
from datetime import datetime, timezone
from pathlib import Path

import pytest

from task_context_helper import mock_recovery_registry, task_context
from novelvideo import config, project_context, task_state
from novelvideo.freezone import server_workflow_index as index
from novelvideo.freezone import workflow_runs as store


@pytest.fixture(autouse=True)
def project_registry(tmp_path, monkeypatch):
    return mock_recovery_registry(monkeypatch, tmp_path)


@pytest.mark.asyncio
@pytest.mark.parametrize("leased", [False, True])
async def test_recovery_sweeps_project_before_enqueueing_next_drive(tmp_path, monkeypatch, leased):
    monkeypatch.setattr(config, "STATE_DIR", tmp_path / "index")
    monkeypatch.setattr(config, "RUNTIME_DIR", str(tmp_path / "runtime"))
    ctx = task_context(tmp_path)
    manager = task_state.TaskStateManager()
    # Only the recovery's explicit sweep may fail the dead row in this test.
    manager.SWEEP_INTERVAL_SECONDS = 3600
    monkeypatch.setattr(task_state, "_task_manager", manager)
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    scope = dict(project_dir=ctx.state_dir, canvas_id="default")
    run = store.create_workflow_run(
        **scope, project_id=ctx.project_id, owner_kind="server", actor_id="requester",
        actions=[{"node_id": "one", "action": "save"}], now=now,
    )
    scope["run_id"] = run["run_id"]
    if leased:
        store.acquire_server_workflow_run(**scope, runner_id="drive", now=now)
    index.register_server_workflow_run(
        project_id=ctx.project_id, state_dir=ctx.state_dir, canvas_id="default",
        run_id=run["run_id"], requester={"user_id": "requester", "username": "requester"},
    )
    manager.reserve_task_for_project(
        ctx, "freezone_workflow_drive", 0, scope="dead",
        # A well-formed owner on this host whose lock no longer exists: its process is gone.
        metadata={"backend": "inline", "owner": {
            "host": socket.gethostname(), "pid": 1, "token": "0" * 32,
        }},
    )

    resolved = []

    async def resolve(**kwargs):
        resolved.append(kwargs["project_id"])
        return ctx

    monkeypatch.setattr(project_context, "resolve_project_context", resolve)
    enqueued = []

    async def enqueue(context, **kwargs):
        assert context == ctx
        enqueued.append(manager.get_task_for_project(
            ctx, "freezone_workflow_drive", 0, scope="dead",
        ).status)

    result = await index.sweep_server_workflow_runs(now=now, enqueue=enqueue)
    status = manager.get_task_for_project(ctx, "freezone_workflow_drive", 0, scope="dead").status
    if leased:
        # A live drive holds the lease: nothing is decided, resolved or swept.
        assert result == [{"run_id": run["run_id"], "action": "skipped"}]
        assert (resolved, enqueued, status) == ([], [], "submitting")
    else:
        # The dead process's task is failed before the next drive is enqueued.
        assert result == [{"run_id": run["run_id"], "action": "enqueued"}]
        assert (resolved, enqueued, status) == ([ctx.project_id], ["failed"], "failed")


@pytest.mark.asyncio
async def test_recovery_still_enqueues_when_task_sweep_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STATE_DIR", tmp_path / "index")
    ctx = task_context(tmp_path)
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    run = store.create_workflow_run(
        project_dir=ctx.state_dir, canvas_id="default", project_id=ctx.project_id,
        owner_kind="server", actor_id="requester", actions=[{"node_id": "one", "action": "save"}], now=now,
    )
    index.register_server_workflow_run(
        project_id=ctx.project_id, state_dir=ctx.state_dir, canvas_id="default",
        run_id=run["run_id"], requester={"user_id": "requester", "username": "requester"},
    )

    class BrokenSweep:
        def sweep_stale_tasks_for_project(self, context):
            raise RuntimeError("sweep unavailable")

    async def resolve(**kwargs):
        return ctx

    monkeypatch.setattr(task_state, "_task_manager", BrokenSweep())
    monkeypatch.setattr(project_context, "resolve_project_context", resolve)
    enqueued = []

    async def enqueue(context, **kwargs):
        enqueued.append(kwargs["scope"])

    result = await index.sweep_server_workflow_runs(now=now, enqueue=enqueue)
    assert result == [{"run_id": run["run_id"], "action": "enqueued"}]
    assert enqueued == [f"{run['run_id']}:d1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("delivered,elapsed,broken,expected", [
    (False, 180, False, "awaiting_delivery"), (True, 180, False, "unregistered"),
    (False, 3601, False, "unregistered"), (False, 180, True, "awaiting_delivery"),
])
async def test_terminal_recovery_keeps_pending_delivery(
    tmp_path, monkeypatch, caplog, delivered, elapsed, broken, expected,
):
    from datetime import timedelta
    from novelvideo.api import freezone_server_workflow_host as host
    from novelvideo.api.routes import freezone as routes
    from novelvideo.freezone import agent_product_operations as products

    monkeypatch.setattr(config, "STATE_DIR", tmp_path / "index")
    ctx = task_context(tmp_path)
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    run = store.create_workflow_run(
        project_dir=tmp_path, canvas_id="default", project_id=ctx.project_id,
        owner_kind="server", actor_id="requester", actions=[{"node_id": "one", "action": "generate_image"}], now=now,
    )
    scope = dict(project_dir=tmp_path, canvas_id="default", run_id=run["run_id"])
    operation = products.create_agent_product_operation(
        project_dir=tmp_path, project_id=ctx.project_id, product_kind="recipe_result",
        idempotency_key="delivery", generation_session_id=run["run_id"], canvas_id="default",
    )
    operation_id = operation["operation_id"]
    store.bind_workflow_action_product_operation(
        **scope, node_id="one", action="generate_image", operation_id=operation_id,
    )
    products.bind_agent_product_task(
        project_dir=tmp_path, operation_id=operation_id, task_id="product-task",
        root_task_id="product-task",
    )
    store.update_workflow_run(
        **scope, status="completed", owner_kind="server", now=now, action_updates=[{
            "node_id": "one", "action": "generate_image", "status": "completed",
            "result": {"output_url": "/static/image.png"},
        }],
    )
    index.register_server_workflow_run(
        project_id=ctx.project_id, state_dir=tmp_path, canvas_id="default", run_id=run["run_id"],
        requester={"user_id": "requester", "username": "requester"},
    )
    maintained, cleared = [], []

    async def resolve(**kwargs):
        return ctx

    async def maintain(context, canvas_id, *, run_id):
        maintained.append((context, canvas_id, run_id))
        if broken:
            raise RuntimeError("delivery unavailable")
        if delivered:
            products.bind_agent_product_model_execution(
                project_dir=tmp_path, operation_id=operation_id, model_call_id="compile",
                executed_at=1.0, source="server_recipe_compiler", compile_mode="model",
            )
            products.finish_agent_product_operation(
                project_dir=tmp_path, operation_id=operation_id, outcome="delivered",
                expected_task_id="product-task",
                result_ref={"kind": "recipe_result", "id": "image"},
            )

    async def clear(**kwargs):
        cleared.append(kwargs)

    monkeypatch.setattr(project_context, "resolve_project_context", resolve)
    monkeypatch.setattr(routes, "maintain_server_workflow_canvas", maintain, raising=False)
    monkeypatch.setattr(host, "clear_server_generation_markers", clear)
    assert await index.sweep_server_workflow_runs(now=now + timedelta(seconds=elapsed)) == [
        {"run_id": run["run_id"], "action": expected},
    ]
    assert maintained == [(ctx, "default", run["run_id"])]
    assert cleared == [{"ctx": ctx, "canvas_id": "default", "run_id": run["run_id"]}]
    assert [entry["run_id"] for entry in index.list_server_workflow_runs()] == (
        [run["run_id"]] if expected == "awaiting_delivery" else []
    )
    if elapsed > 3600:
        assert f"run_id={run['run_id']}" in caplog.text
        assert "pending=1" in caplog.text


READ_GATE_TIMEOUT_SECONDS = 2


def _register_index_run(state_dir: Path, run_id: str) -> None:
    index.register_server_workflow_run(
        project_id="project", state_dir=state_dir, canvas_id="default", run_id=run_id,
        requester={"user_id": "requester", "username": "requester"},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("case,removed", [
    ("purged", True), ("soft_deleted", False), ("foreign_home", False),
    ("different_project", False), ("different_directory", False),
])
async def test_index_purge_requires_matching_project_and_home(
    tmp_path, monkeypatch, project_registry, case, removed,
):
    monkeypatch.setattr(config, "STATE_DIR", tmp_path / "index")
    _register_index_run(tmp_path, "run")
    project_registry.status = "deleted"
    if case != "soft_deleted":
        project_registry.purged_at = "2026-01-01T00:00:00Z"
    if case == "foreign_home":
        project_registry.home_node_id = "remote"
    elif case == "different_project":
        project_registry.id = "different"
    elif case == "different_directory":
        project_registry.state_dir = tmp_path / "moved"
    lookup = index.get_project_registry().get_project
    monkeypatch.setattr(store, "read_workflow_run", lambda **kw: pytest.fail("opened project"))
    expected = [{"run_id": "run", "action": "unregistered" if removed else "skipped"}]
    assert await index.sweep_server_workflow_runs() == expected
    assert await index.sweep_server_workflow_runs() == ([] if removed else expected)
    assert lookup.await_count == (1 if removed else 2)
    assert bool(index.list_server_workflow_runs()) is not removed


@pytest.mark.asyncio
async def test_purge_keeps_index_replacement_during_registry_lookup(
    tmp_path, monkeypatch, project_registry,
):
    monkeypatch.setattr(config, "STATE_DIR", tmp_path / "index")
    _register_index_run(tmp_path, "run")
    project_registry.purged_at = "2026-01-01T00:00:00Z"

    async def replace(project_id):
        index.register_server_workflow_run(
            project_id="replacement", state_dir=tmp_path / "new", canvas_id="default",
            run_id="run", requester={"user_id": "new"},
        )
        return project_registry

    index.get_project_registry().get_project.side_effect = replace
    assert await index.sweep_server_workflow_runs() == [{"run_id": "run", "action": "skipped"}]
    assert [entry["project_id"] for entry in index.list_server_workflow_runs()] == ["replacement"]


def _update_index_runs(
    state_dir: Path, run_ids: tuple[str, ...], ready, read_gate=None, *, unregister=False,
) -> None:
    config.STATE_DIR = state_dir
    if read_gate is not None:
        real_read = index._read

        def gated_read():
            entries = real_read()
            try:
                read_gate.wait(timeout=READ_GATE_TIMEOUT_SECONDS)
            except threading.BrokenBarrierError:
                pass
            return entries

        index._read = gated_read

    ready.wait(timeout=30)
    for run_id in run_ids:
        if unregister:
            index.unregister_server_workflow_run(run_id)
        else:
            _register_index_run(state_dir, run_id)


def _run_index_processes(processes) -> None:
    started = []
    try:
        for process in processes:
            process.start()
            started.append(process)
        for process in started:
            process.join(timeout=60)
        for process in started:
            assert not process.is_alive()
            assert process.exitcode == 0
    finally:
        for process in started:
            if process.is_alive():
                process.terminate()
                process.join(timeout=10)


def test_concurrent_register_across_processes_keeps_both_runs(tmp_path, monkeypatch):
    state_dir = tmp_path / "index"
    monkeypatch.setattr(config, "STATE_DIR", state_dir)
    context = multiprocessing.get_context("spawn")
    ready = context.Barrier(2)
    read_gate = context.Barrier(2)
    processes = [
        context.Process(
            target=_update_index_runs, args=(state_dir, (run_id,), ready, read_gate),
        )
        for run_id in ("r0", "r1")
    ]
    _run_index_processes(processes)

    assert sorted(entry["run_id"] for entry in index.list_server_workflow_runs()) == ["r0", "r1"]


def test_register_and_unregister_across_processes_keep_both_changes(tmp_path, monkeypatch):
    state_dir = tmp_path / "index"
    monkeypatch.setattr(config, "STATE_DIR", state_dir)
    _register_index_run(state_dir, "r0")
    context = multiprocessing.get_context("spawn")
    ready = context.Barrier(2)
    read_gate = context.Barrier(2)
    processes = [
        context.Process(
            target=_update_index_runs, args=(state_dir, ("r1",), ready, read_gate),
        ),
        context.Process(
            target=_update_index_runs, args=(state_dir, ("r0",), ready, read_gate),
            kwargs={"unregister": True},
        ),
    ]
    _run_index_processes(processes)

    assert [entry["run_id"] for entry in index.list_server_workflow_runs()] == ["r1"]


def test_many_processes_register_without_losing_runs(tmp_path, monkeypatch):
    state_dir = tmp_path / "index"
    monkeypatch.setattr(config, "STATE_DIR", state_dir)
    context = multiprocessing.get_context("spawn")
    ready = context.Barrier(4)
    run_ids_by_worker = [
        tuple(f"r{worker}-{number}" for number in range(20)) for worker in range(4)
    ]
    processes = [
        context.Process(target=_update_index_runs, args=(state_dir, run_ids, ready))
        for run_ids in run_ids_by_worker
    ]
    _run_index_processes(processes)

    actual = sorted(entry["run_id"] for entry in index.list_server_workflow_runs())
    expected = sorted(run_id for run_ids in run_ids_by_worker for run_id in run_ids)
    assert actual == expected


def test_discovery_keysets_through_old_rows_without_creating_empty_project_databases(tmp_path):
    untouched = tmp_path / "unused-project"
    page = store.discover_server_run_page
    assert page(untouched, project_id="p", after_row=0, limit=1) == ([], 0)
    assert not untouched.exists()

    scope = dict(project_dir=tmp_path, project_id="p", actions=[{"node_id": "n", "action": "save"}])
    store.create_workflow_run(**scope, canvas_id="browser")
    run = store.create_workflow_run(**scope, canvas_id="server", owner_kind="server",
                                    metadata={"requester": {"user_id": "u", "username": "user"}})
    first, cursor = page(tmp_path, project_id="p", after_row=0, limit=1)
    assert first == [] and cursor > 0
    second, cursor = page(tmp_path, project_id="p", after_row=cursor, limit=1)
    assert [item["canvas_id"] for item in second] == ["server"]
    assert page(tmp_path, project_id="p", after_row=cursor, limit=1) == ([], 0)
    assert page(tmp_path, project_id="other", after_row=0, limit=5) == ([], 0)

    from novelvideo.freezone.recovery_review import hold_for_manual_review

    assert hold_for_manual_review(tmp_path, project_id="p", canvas_id="server", run_id=run["run_id"],
                                  actor_id="", reason="missing_actor")
    assert page(tmp_path, project_id="p", after_row=0, limit=5) == ([], 0)

    # Read a pre-upgrade row before a writer can add the receipt or review schema.
    import sqlite3
    with sqlite3.connect(store.workflow_runs_db_path(tmp_path)) as db:
        db.execute("DROP TABLE workflow_recovery_manual_review")
        db.execute("ALTER TABLE workflow_run_actions DROP COLUMN receipt_task_id")
    assert page(tmp_path, project_id="p", after_row=0, limit=5)[0] == second
    restored = store.read_workflow_run(project_dir=tmp_path, canvas_id="server", run_id=run["run_id"])
    assert "receipt_task_id" not in restored["actions"][0]


@pytest.mark.asyncio
async def test_moved_project_does_not_reserve_drive_in_old_home(tmp_path, monkeypatch):
    from dataclasses import replace

    monkeypatch.setattr(config, "STATE_DIR", tmp_path / "index")
    scope = dict(project_dir=tmp_path, canvas_id="default")
    run = store.create_workflow_run(**scope, project_id="project", owner_kind="server", actor_id="u",
                                    actions=[{"node_id": "one", "action": "save"}])
    index.register_server_workflow_run(project_id="project", state_dir=tmp_path, canvas_id="default",
                                       run_id=run["run_id"], requester=dict(user_id="u", username="u"))
    async def moved(**kwargs):
        return replace(task_context(tmp_path), state_dir=tmp_path / "moved")
    monkeypatch.setattr(project_context, "resolve_project_context", moved)
    assert await index.sweep_server_workflow_runs() == [dict(run_id=run["run_id"], action="skipped")]
    assert "drive_attempt" not in store.read_workflow_run(**scope, run_id=run["run_id"])["metadata"]
