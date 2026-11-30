"""Restart, ownership and timing regressions for durable workflow recovery."""

import asyncio
import multiprocessing
import os
import signal
import sqlite3
import time
from types import SimpleNamespace

import pytest

from novelvideo.freezone import agent_product_operations as products
from novelvideo.freezone import workflow_recovery as recovery
from novelvideo.freezone import workflow_runs as store
from novelvideo.project_context import ProjectContext
from novelvideo.task_state import get_task_manager


def _context(root):
    return ProjectContext(
        project_id="test-project",
        project_name="test",
        owner_type="user",
        owner_id="local",
        owner_username="local",
        requester_user_id="local",
        requester_username="local",
        requester_principals=(("user", "local"),),
        effective_role="owner",
        home_node_id="local",
        output_dir=root,
        state_dir=root,
        runtime_dir=root,
        is_home_node=True,
    )


def _record(root):
    return SimpleNamespace(
        id="test-project",
        state_dir=root,
        status="active",
        purged_at=None,
        home_node_id="local",
        owner_type="user",
        owner_id="local",
    )


def _charged_run(root):
    ctx = _context(root)
    run = store.create_workflow_run(
        project_dir=root,
        project_id=ctx.project_id,
        canvas_id="default",
        actor_id="local",
        actions=[{"node_id": "image", "action": "generate_image"}],
    )
    scope = dict(project_dir=root, canvas_id="default", run_id=run["run_id"])
    operation = products.create_agent_product_operation(
        project_dir=root,
        project_id=ctx.project_id,
        canvas_id="default",
        artifact_id="image",
        generation_session_id=run["run_id"],
        product_kind="recipe_result",
        idempotency_key="attempt",
    )
    op_id = operation["operation_id"]
    store.bind_workflow_action_product_operation(
        **scope, node_id="image", action="generate_image", operation_id=op_id
    )
    fee = get_task_manager().create_task_for_project(
        ctx,
        operation["task_type"],
        0,
        scope=op_id,
        status="failed",
        metadata={
            "feature_credit_reservation_id": "reservation-123",
            "error_code": "AGENT_PRODUCT_SETTLEMENT_PENDING",
        },
    )
    products.bind_agent_product_task(
        project_dir=root, operation_id=op_id, task_id=fee.task_id, root_task_id=fee.task_id
    )
    products.bind_agent_product_model_execution(
        project_dir=root,
        operation_id=op_id,
        model_call_id="model-receipt",
        executed_at=time.time(),
        source="server_recipe_compiler",
        compile_mode="model",
    )
    products.finish_agent_product_operation(
        project_dir=root,
        operation_id=op_id,
        expected_task_id=fee.task_id,
        outcome="delivered",
        result_ref={
            "kind": "recipe_result",
            "id": "delivered-image",
            "node_id": "image",
            "workflow_run_id": run["run_id"],
        },
    )
    store.update_workflow_run(**scope, status="cancelled")
    return scope, operation, fee


def _recover_in_process(root, instant, crash):
    from novelvideo import config
    from novelvideo.api.routes import freezone

    config.STATE_DIR = str(root / "system")
    ctx = _context(root)

    async def resolve(**kwargs):
        assert kwargs["required_role"] == "editor"
        return ctx

    class DurableMeter:
        async def settle_feature_credit_reservation(self, reservation_id, *, action, metadata):
            # Simulate a remote accounting service with durable, idempotent reservation IDs.
            with sqlite3.connect(root / "meter.db") as db:
                db.execute("INSERT INTO calls VALUES (?,?)", (reservation_id, action))
                db.execute("INSERT OR IGNORE INTO charges VALUES (?,?)", (reservation_id, action))
            if crash:
                os.kill(os.getpid(), signal.SIGKILL)
            return {"status": "completed", "action": action}

    recovery.resolve_project_context = resolve
    freezone.get_usage_meter = lambda: DurableMeter()
    asyncio.run(recovery.recover_project(_record(root), now=instant))


def test_worker_dies_after_settlement_before_local_receipt(tmp_path):
    root = tmp_path
    scope, op, fee = _charged_run(root)
    op_id = op["operation_id"]
    with sqlite3.connect(root / "meter.db") as db:
        db.execute("CREATE TABLE calls(reservation TEXT, action TEXT)")
        db.execute("CREATE TABLE charges(reservation TEXT PRIMARY KEY, action TEXT)")
    instant = time.time()
    processes = multiprocessing.get_context("spawn")
    for crash, when in ((True, instant), (False, instant + 31)):
        proc = processes.Process(target=_recover_in_process, args=(root, when, crash))
        proc.start()
        proc.join(40)
        if proc.is_alive():
            proc.kill()
            proc.join()
            pytest.fail("recovery worker did not finish")
        assert proc.exitcode == (-signal.SIGKILL if crash else 0)
        with sqlite3.connect(root / "meter.db") as db:
            assert db.execute("SELECT * FROM charges").fetchall() == [
                ("reservation-123", "confirm")
            ]
            assert db.execute("SELECT count(*) FROM calls").fetchone()[0] == (1 if crash else 2)
        task = get_task_manager().get_task_for_project(
            _context(root), op["task_type"], 0, scope=op_id
        )
        with sqlite3.connect(root / "data.db") as db:
            queued = db.execute(
                "SELECT count(*) FROM workflow_recovery_queue WHERE run_id=?", (scope["run_id"],)
            ).fetchone()[0]
            assert queued == int(crash)
        if crash:
            assert not task.metadata.get("feature_credit_confirmed_reservation_id")
        else:
            assert task.task_id == fee.task_id and task.status == "completed"
            assert task.metadata["feature_credit_confirmed_reservation_id"] == "reservation-123"


def test_mismatched_fee_task_and_missing_operation_stay_tracked(tmp_path, monkeypatch):
    ctx = _context(tmp_path)
    scope, op, fee = _charged_run(tmp_path)
    run = store.read_workflow_run(**scope)
    intruder = SimpleNamespace(task_id="different", status="completed", metadata={})
    manager = SimpleNamespace(get_task_for_project=lambda *args, **kwargs: intruder)
    monkeypatch.setattr(recovery, "get_task_manager", lambda: manager)
    for missing in (False, True):
        if missing:
            monkeypatch.setattr(recovery, "read_agent_product_operation", lambda **kwargs: None)
        state = recovery._assess(ctx, run, first_check=False, now=time.time(), recorded={})
        assert state.pending and "operation:" + op["operation_id"] in state.ready


@pytest.mark.parametrize(
    ("status", "artifact"),
    [("failed", None), ("completed", "unverified"), ("completed", "missing")],
)
def test_terminal_media_without_delivery_obligation_is_retired(monkeypatch, status, artifact):
    task = SimpleNamespace(status=status, completed_at="2025-01-01T00:00:00Z")
    manager = SimpleNamespace(get_tasks_for_project=lambda *args, **kwargs: {"k": task})
    monkeypatch.setattr(recovery, "get_task_manager", lambda: manager)
    run = {
        "status": "failed",
        "actions": [{"status": "failed", "artifact_status": artifact, "task_key": "k"}],
    }
    work = recovery._assess(None, run, first_check=False, now=time.time(), recorded={})
    assert not work.pending and not work.ready


def test_legacy_missing_wakeup_alert_and_receipt_clear(tmp_path, caplog):
    scope, op, fee = _charged_run(tmp_path)
    now = time.time()
    with sqlite3.connect(tmp_path / "data.db") as db:
        db.execute("UPDATE freezone_agent_product_operations SET completed_at=?", (now - 700,))
    ctx = _context(tmp_path)
    (row,) = recovery._due_runs(tmp_path, now=now)
    run = store.read_workflow_run(**scope)
    due = recovery._assess(ctx, run, first_check=False, now=now, recorded={})
    assert recovery._checkpoint(tmp_path, row, due, now, checked=False)
    assert "stage=overdue" in caplog.text
    fee_meta = {
        "feature_credit_confirmed_reservation_id": "reservation-123",
        "feature_credit_confirm_state":"completed",
        "settlement_status": "reconciled",
    }
    get_task_manager().complete_task_for_project(
        ctx,
        op["task_type"],
        0,
        scope=op["operation_id"],
        expected_task_id=fee.task_id,
        metadata=fee_meta,
    )
    recorded = recovery._recorded(tmp_path, row["run_id"])
    assert recorded == {"operation:" + op["operation_id"]: now - 700}
    done = recovery._assess(ctx, run, first_check=False, now=now, recorded=recorded)
    with caplog.at_level("INFO"):
        assert recovery._checkpoint(tmp_path, row, done, now, checked=True)
    assert "stage=recovered duration_seconds=700" in caplog.text
    assert not recovery._recorded(tmp_path, row["run_id"])


def test_old_browser_without_lease_is_due_only_after_stale_window(monkeypatch):
    monkeypatch.setenv("ST_WORKFLOW_RUN_STALE_SECONDS", "300")
    run = {
        "status": "running",
        "owner_kind": "browser_legacy",
        "updated_at": "2025-01-01T00:00:00Z",
        "actions": [],
    }
    stamp = recovery._timestamp(run["updated_at"])
    assert not recovery._assess(None, run, first_check=False, now=stamp + 299, recorded={}).ready
    assert recovery._assess(None, run, first_check=False, now=stamp + 1000, recorded={}).ready == {
        "lease": stamp + 300
    }


def test_completed_legacy_run_without_obligations_prunes_while_unsettled_fee_is_held(tmp_path):
    fee_scope, _, _ = _charged_run(tmp_path)
    ids = [
        store.create_workflow_run(
            project_dir=tmp_path, project_id="test-project", actor_id="old", canvas_id="default",
            actions=[{"node_id": "image", "action": "generate_image"}],
        )["run_id"] for _ in range(2)
    ]
    closed, unknown = ids
    with sqlite3.connect(tmp_path / "data.db") as db:
        db.execute("UPDATE workflow_runs SET actor_id='', status='completed', lease_expires_at=NULL, completed_at='2000-01-01'")
        db.execute("UPDATE workflow_run_actions SET status='completed', artifact_status='valid'")
        db.execute("UPDATE workflow_run_actions SET artifact_status=NULL WHERE run_id=?", (unknown,))
        db.execute("DELETE FROM workflow_recovery_queue")
        db.execute("DELETE FROM workflow_recovery_migration")
    asyncio.run(recovery.recover_project(_record(tmp_path), now=time.time()))
    with sqlite3.connect(tmp_path / "data.db") as db:
        reviews = dict(db.execute("SELECT run_id,reason FROM workflow_recovery_manual_review"))
        assert reviews == {fee_scope["run_id"]: "missing_actor", unknown: "missing_actor"}
        assert not db.execute("SELECT 1 FROM workflow_recovery_queue WHERE run_id=?", (closed,)).fetchone()
    assert store.prune_workflow_runs(project_dir=tmp_path, canvas_id="default") == [closed]


def test_obsolete_claim_cannot_park_new_work_after_authorization_fails(tmp_path, monkeypatch):
    from fastapi import HTTPException

    scope, _, _ = _charged_run(tmp_path)
    async def revoke(**kwargs):
        with sqlite3.connect(tmp_path / "data.db") as db:
            db.execute("UPDATE workflow_recovery_queue SET revision=revision+1,next_check=0")
        raise HTTPException(403)

    monkeypatch.setattr(recovery, "resolve_project_context", revoke)
    asyncio.run(recovery.recover_project(_record(tmp_path), now=time.time()))
    with sqlite3.connect(tmp_path / "data.db") as db:
        assert not db.execute("SELECT 1 FROM workflow_recovery_manual_review").fetchone()
    assert [r["run_id"] for r in recovery._due_runs(tmp_path, now=time.time())] == [scope["run_id"]]


@pytest.mark.parametrize("race", [None, "replacement", "new_obligation"])
def test_index_first_recovery_preserves_only_real_obligations(tmp_path, monkeypatch, race):
    from fastapi import HTTPException
    from novelvideo import config, project_context
    from novelvideo.freezone import server_workflow_index as index

    monkeypatch.setattr(config, "STATE_DIR", tmp_path / "system")
    ctx = _context(tmp_path)
    fee_scope, _, _ = _charged_run(tmp_path)
    closed, held = [
        store.create_workflow_run(
            project_dir=tmp_path, project_id=ctx.project_id, actor_id="local", canvas_id="default",
            actions=[{"node_id": "image", "action": "generate_image"}],
        )["run_id"] for _ in range(2)
    ]
    unpaid = fee_scope["run_id"]
    with sqlite3.connect(tmp_path / "data.db") as db:
        db.execute("UPDATE workflow_runs SET status='completed', metadata_json=json_set(metadata_json,'$.owner_kind','server'), "
                   "lease_expires_at=NULL, completed_at='2000-01-01'")
        db.execute("UPDATE workflow_run_actions SET status='completed', artifact_status='valid'")
        db.execute("DELETE FROM workflow_recovery_queue")
        db.execute("DELETE FROM workflow_recovery_migration")
        db.execute("INSERT INTO workflow_recovery_manual_review VALUES(?,?,?,?,?,?)",
                   (held, ctx.project_id, "default", "local", "actor_forbidden", 42))
    for run_id in (closed, unpaid, held):
        index.register_server_workflow_run(project_id=ctx.project_id, state_dir=tmp_path,
                                           run_id=run_id, canvas_id="default", requester={"user_id":"local"})

    async def registry_get(project_id):
        assert project_id == ctx.project_id
        return _record(tmp_path)

    changed = False

    async def denied(**kwargs):
        nonlocal changed
        assert kwargs["user"]["id"] == "local" and kwargs["required_role"] == "editor"
        if not changed and race == "new_obligation":
            products.create_agent_product_operation(
                project_dir=tmp_path, project_id=ctx.project_id, canvas_id="default",
                artifact_id="image", generation_session_id=closed, product_kind="recipe_result",
                idempotency_key="concurrent-operation",
            )
        if not changed and race == "replacement":
            index.register_server_workflow_run(project_id="replacement", state_dir=tmp_path / "other",
                                               run_id=closed, canvas_id="default", requester={"user_id":"other"})
        changed = True
        raise HTTPException(403)

    monkeypatch.setattr(index, "get_project_registry", lambda: SimpleNamespace(get_project=registry_get))
    monkeypatch.setattr(project_context, "resolve_project_context", denied)
    monkeypatch.setattr(recovery, "resolve_project_context", denied)
    result = {r["run_id"]: r["action"] for r in asyncio.run(index.sweep_server_workflow_runs())}
    closed_action = {None: "unregistered", "replacement": "skipped", "new_obligation": "manual_review"}[race]
    assert result == {closed: closed_action,
                      unpaid: "manual_review", held: "manual_review"}
    assert [entry["project_id"] for entry in index.list_server_workflow_runs()] == (
        ["replacement"] if race == "replacement" else []
    )
    asyncio.run(recovery.recover_project(_record(tmp_path), now=time.time()))
    with sqlite3.connect(tmp_path / "data.db") as db:
        reviews = dict(db.execute("SELECT run_id,reason FROM workflow_recovery_manual_review"))
        expected = {held: "actor_forbidden", unpaid: "actor_forbidden"}
        if race == "new_obligation":
            expected[closed] = "actor_forbidden"
        assert reviews == expected
        assert db.execute("SELECT created_at FROM workflow_recovery_manual_review WHERE run_id=?",
                          (held,)).fetchone() == (42,)
    assert store.prune_workflow_runs(project_dir=tmp_path, canvas_id="default") == ([] if race == "new_obligation" else [closed])
