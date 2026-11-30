"""Discover and recover durable canvas work independently of status requests."""

from __future__ import annotations

import asyncio
import logging
from functools import lru_cache
import sqlite3
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime
import time
import uuid
from pathlib import Path

from novelvideo.freezone import workflow_runs as store
from novelvideo.freezone.workflow_diagnostics import (
    log_workflow_error,
    workflow_execution,
    workflow_log_context,
)
from novelvideo.freezone.agent_product_operations import (
    PENDING_STATUSES,
    read_agent_product_operation,
)
from novelvideo.ports import get_project_registry
from novelvideo.project_context import is_record_home_node, resolve_project_context
from novelvideo.task_state import get_task_manager

logger = logging.getLogger(__name__)
BATCH_SIZE = 64
CHECK_INTERVAL = 30


@contextmanager
def maintenance_locks(project_dir: Path, canvas_id: str):
    """One pass per canvas and at most two heavy passes on the home node."""
    import hashlib
    from novelvideo import config
    from novelvideo.freezone.canvas_lock import CanvasLockBusy, canvas_write_lock
    from novelvideo.ports import get_canvas_write_mutex

    key = "maintenance_" + hashlib.sha256(canvas_id.encode()).hexdigest()[:40]
    with ExitStack() as held:
        held.enter_context(
            get_canvas_write_mutex().write_mutex(project_dir, key, timeout_seconds=0)
        )
        for slot in range(2):
            try:
                held.enter_context(
                    canvas_write_lock(
                        Path(config.STATE_DIR),
                        f"workflow_recovery_slot_{slot}",
                        timeout_seconds=0,
                    )
                )
                break
            except CanvasLockBusy:
                if slot == 1:
                    raise
        yield


def observed_task_status(task) -> str:
    status = str(task.status or "")
    if (
        status in {"submitting", "queued", "running"}
        and task.progress >= 1.0
        and str(task.current_task or "").strip().lower() in {"完成", "completed", "done"}
    ):
        return "completed"
    return status


def recovery_history(ctx, *, canvas_id: str, manager):
    """Keep one latest receipt per linked task, or two distinct keys to prove ambiguity."""
    from novelvideo.freezone.history import iter_canvas_history_records

    linked, missing = store.workflow_history_links(
        project_dir=Path(ctx.state_dir), canvas_id=canvas_id
    )
    node_ids = {node for _, node in linked} | {node for _, _, node in missing}
    keys = {key for key, _ in linked}
    latest = {}
    confirmed = {}

    @lru_cache(maxsize=64)
    def completed(key):
        task = manager.get_tasks_for_project(ctx, {key}, include_logs=False).get(key)
        return task is not None and observed_task_status(task) == "completed"

    def keep_newest(bucket, key, row):
        previous = bucket.get(key)
        if previous is None or str(row.get("recorded_at") or "") > str(
            previous.get("recorded_at") or ""
        ):
            bucket[key] = row

    for row in iter_canvas_history_records(Path(ctx.output_dir), canvas_id, node_ids=node_ids):
        key = row.get("task_key")
        node = row.get("node_id")
        if not isinstance(key, str) or not key or not isinstance(node, str):
            continue
        if (key, node) in linked:
            keep_newest(latest, (key, node), row)
        target = tuple(
            str(row.get(field) or "")
            for field in ("product_operation_id", "generation_attempt_id", "node_id")
        )
        if row.get("status") != "completed" or row.get("task_type") not in missing.get(target, ()):
            continue
        candidates = confirmed.setdefault(target, {})
        if (key in candidates or len(candidates) < 2) and completed(key):
            keys.add(key)
            keep_newest(candidates, key, row)
    late = {}
    for target, candidates in confirmed.items():
        if len(candidates) == 1:
            key, row = next(iter(candidates.items()))
            late[target] = row
            keep_newest(latest, (key, target[2]), row)
    return keys, latest, late


def _due_runs(project_dir: Path, *, now: float) -> list[dict]:
    db_path = store.workflow_runs_db_path(project_dir)
    if not db_path.is_file():
        return []
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='workflow_runs'").fetchone():
            return []
    with store._connect(project_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute("SELECT after_rowid FROM workflow_recovery_migration").fetchone()
        old = conn.execute(
            "SELECT rowid, run_id FROM workflow_runs WHERE rowid > ? ORDER BY rowid LIMIT ?",
            (cursor[0] if cursor else 0, BATCH_SIZE),
        ).fetchall()
        if old:
            conn.executemany(
                "INSERT OR IGNORE INTO workflow_recovery_queue(run_id) VALUES (?)",
                [(row["run_id"],) for row in old],
            )
            conn.execute(
                "INSERT OR REPLACE INTO workflow_recovery_migration VALUES(1,?)",
                (old[-1]["rowid"],),
            )
        rows = conn.execute(
            """SELECT q.run_id, q.revision, q.next_check, q.ready_since, r.lease_expires_at, r.status,
                      CASE WHEN json_valid(r.metadata_json) THEN
                          json_extract(r.metadata_json, '$.recovery_request_id') END AS request_id, r.canvas_id, r.actor_id, r.project_id
               FROM workflow_recovery_queue q JOIN workflow_runs r ON r.run_id=q.run_id
               WHERE next_check <= ? ORDER BY next_check, q.run_id LIMIT ?""",
            (now, BATCH_SIZE),
        ).fetchall()
        # A dead worker releases its batch automatically on the next interval.
        conn.executemany(
            "UPDATE workflow_recovery_queue SET next_check=? WHERE run_id=?",
            [(now + CHECK_INTERVAL, row["run_id"]) for row in rows],
        )
        return [dict(row) for row in rows]


def wake_for_task(project_dir: Path, *, canvas_id: str, task_key: str, operation_id: str) -> None:
    """Advance the due time in the same project that durably finished the task."""
    path = store.workflow_runs_db_path(project_dir)
    if not path.is_file():
        return
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True)) as conn:
        if not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name='workflow_recovery_queue'"
        ).fetchone():
            return  # Migration will discover pre-upgrade rows.
        conn.execute(
            """INSERT INTO workflow_recovery_queue(run_id, ready_since)
               SELECT DISTINCT r.run_id, ? FROM workflow_runs r
               JOIN workflow_run_actions a ON a.run_id=r.run_id WHERE r.canvas_id=?
               AND (a.task_key=? OR (? <> '' AND a.product_operation_id=?))
               ON CONFLICT(run_id) DO UPDATE SET next_check=0, revision=revision+1,
                   ready_since=COALESCE(workflow_recovery_queue.ready_since, excluded.ready_since)""",
            (time.time(), canvas_id, task_key, operation_id, operation_id),
        )
        conn.commit()


def _retire(project_dir: Path, row: dict) -> None:
    with store._connect(project_dir) as conn:
        conn.execute(
            "DELETE FROM workflow_recovery_queue WHERE run_id=? AND revision=?",
            (row["run_id"], row["revision"]),
        )


def _needs_recovery(ctx, run: dict, *, first_check: bool) -> bool:
    if run["status"] == "running":
        return True
    if run["status"] in {"failed", "interrupted"}:
        if first_check:
            return True
        keys = {
            action["task_key"]
            for action in run["actions"]
            if action.get("task_key") and action.get("artifact_status") != "valid"
        }
        if keys and get_task_manager().get_tasks_for_project(ctx, keys, include_logs=False):
            return True
    for action in run["actions"]:
        operation_id = action.get("product_operation_id")
        if not operation_id:
            continue
        op = read_agent_product_operation(
            project_dir=Path(ctx.state_dir), operation_id=operation_id
        )
        if not op:
            continue
        if op["status"] in PENDING_STATUSES:
            return True
        if op["task_id"]:
            task = get_task_manager().get_task_for_project(
                ctx,
                op["task_type"],
                0,
                scope=operation_id,
            )
            if task is None:
                return True  # Absence of the receipt cannot prove settlement.
            if task.task_id == op["task_id"]:
                if op["status"] == "delivered":
                    if (
                        task.status != "completed"
                        or (task.metadata or {}).get("settlement_status") != "reconciled"
                    ):
                        return True
                elif task.status not in {"failed", "cancelled", "completed"}:
                    return True
    return False


async def recover_project(record, *, now: float) -> None:
    from novelvideo.api.routes.freezone import maintain_server_workflow_canvas

    if not is_record_home_node(record) or record.status != "active" or record.purged_at:
        return
    project_dir = Path(record.state_dir)
    rows = await asyncio.to_thread(_due_runs, project_dir, now=now)
    maintained = set()
    for row in rows:
        with workflow_execution(
            request_id=row["request_id"] or uuid.uuid5(uuid.NAMESPACE_OID, row["run_id"]),
            canvas_id=row["canvas_id"],
            run_id=row["run_id"],
        ):
            try:
                if row["project_id"] != record.id:
                    continue
                ready_since = row["ready_since"]
                if row["lease_expires_at"] and row["status"] == "running":
                    expires = datetime.fromisoformat(
                        row["lease_expires_at"].replace("Z", "+00:00")
                    ).timestamp()
                    if expires <= now:
                        ready_since = min(ready_since or expires, expires)
                if ready_since is not None and now - ready_since > 600:
                    logger.warning(
                        "workflow_recovery stage=overdue age_seconds=%.1f %s",
                        now - ready_since,
                        workflow_log_context(),
                    )
                actor = row["actor_id"]
                if not actor and record.owner_type == "user":
                    actor = record.owner_id
                if not actor:
                    raise ValueError("missing workflow recovery principal")
                ctx = await resolve_project_context(
                    project_id=record.id,
                    required_role="editor",
                    user={"id": actor},
                )
                if not ctx.is_home_node or Path(ctx.state_dir) != project_dir:
                    continue
                run = await asyncio.to_thread(
                    store.read_workflow_run,
                    project_dir=project_dir,
                    canvas_id=row["canvas_id"],
                    run_id=row["run_id"],
                )
                if run and run["owner_kind"] == "server" and run["status"] == "running":
                    from novelvideo.freezone.server_workflow_index import (
                        register_server_workflow_run,
                    )

                    await asyncio.to_thread(
                        register_server_workflow_run,
                        project_id=ctx.project_id,
                        state_dir=project_dir,
                        canvas_id=row["canvas_id"],
                        run_id=row["run_id"],
                        only_if_missing=True,
                        requester={
                            "user_id": ctx.requester_user_id,
                            "username": ctx.requester_username,
                        },
                    )
                if run and await asyncio.to_thread(
                    _needs_recovery, ctx, run, first_check=row["next_check"] == 0
                ):
                    if row["canvas_id"] not in maintained:
                        await maintain_server_workflow_canvas(ctx, row["canvas_id"])
                        maintained.add(row["canvas_id"])
                else:
                    await asyncio.to_thread(_retire, project_dir, row)
            except Exception as exc:
                log_workflow_error("recover_project", exc)


async def sweep_workflow_recovery() -> None:

    registry = get_project_registry()
    list_page = getattr(registry, "list_workflow_recovery_projects", None)
    if list_page is None:
        return
    after = ""
    while True:
        records = await list_page(after=after, limit=BATCH_SIZE)
        for record in records:
            try:
                await recover_project(record, now=time.time())
            except Exception as exc:
                log_workflow_error("discover_project", exc)
        if len(records) < BATCH_SIZE:
            return
        after = records[-1].id
