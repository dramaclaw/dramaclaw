"""Discover and recover durable canvas work independently of status requests."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field
import logging
from functools import lru_cache
import sqlite3
from contextlib import ExitStack, closing, contextmanager
import time
import uuid
from pathlib import Path

from fastapi import HTTPException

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
from novelvideo.task_state import get_task_manager, parse_task_timestamp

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


def recovery_history(ctx, *, canvas_id: str, manager, run_id: str | None = None):
    """Keep one latest receipt per linked task, or two distinct keys to prove ambiguity."""
    from novelvideo.freezone.history import iter_canvas_history_records

    linked, missing = store.workflow_history_links(
        project_dir=Path(ctx.state_dir), canvas_id=canvas_id, run_id=run_id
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
            bucket[key] = {
                field: row.get(field) for field in ("task_key", "node_id", "job_id", "recorded_at")
            }
            # The same compact receipt may be reused for task and attempt lookup.
            bucket[key]["artifact_proof"] = row.get("artifact_proof")
            if not isinstance(bucket[key]["artifact_proof"], store.HistoryArtifactProof):
                bucket[key]["artifact_proof"] = store.history_artifact_proof(
                    row.get("result"), Path(ctx.state_dir)
                )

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
    if late:
        with store._connect(Path(ctx.state_dir)) as conn:
            for (op_id, attempt, node), receipt in late.items():
                conn.execute(
                    """INSERT INTO workflow_recovery_ready(run_id,obligation,ready_since)
                       SELECT a.run_id, ?, ? FROM workflow_run_actions a
                       JOIN workflow_recovery_queue q ON q.run_id=a.run_id
                       JOIN freezone_agent_product_operations op ON op.operation_id=a.product_operation_id
                       WHERE (? IS NULL OR a.run_id=?) AND a.product_operation_id=? AND a.generation_attempt_id=? AND a.node_id=?
                         AND op.project_id=? AND op.canvas_id=? AND op.status NOT IN ('delivered','failed','cancelled')
                       ON CONFLICT(run_id,obligation) DO UPDATE SET ready_since=min(ready_since,excluded.ready_since)""",
                    (
                        "operation:" + op_id,
                        _timestamp(receipt.get("recorded_at"), time.time()),
                        run_id, run_id, op_id,
                        attempt,
                        node,
                        ctx.project_id,
                        canvas_id,
                    ),
                )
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
            """SELECT q.run_id, q.revision, q.checked_revision, q.next_check, q.ready_since, r.lease_expires_at, r.status,
                      CASE WHEN json_valid(r.metadata_json) THEN
                          json_extract(r.metadata_json, '$.recovery_request_id') END AS request_id, r.canvas_id, r.actor_id, r.project_id
               FROM workflow_recovery_queue q JOIN workflow_runs r ON r.run_id=q.run_id
               WHERE next_check <= ? AND NOT EXISTS (
                   SELECT 1 FROM workflow_recovery_manual_review h WHERE h.run_id=q.run_id
               ) ORDER BY next_check, q.run_id LIMIT ?""",
            (now, BATCH_SIZE),
        ).fetchall()
        # A dead worker releases its batch automatically on the next interval.
        claim = uuid.uuid4().hex
        conn.executemany(
            "UPDATE workflow_recovery_queue SET next_check=?, claim=? WHERE run_id=?",
            [(now + CHECK_INTERVAL, claim, row["run_id"]) for row in rows],
        )
        return [dict(row, claim=claim) for row in rows]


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
            "DELETE FROM workflow_recovery_queue WHERE run_id=? AND revision=? AND claim=?",
            (row["run_id"], row["revision"], row["claim"]),
        )


def _retire_completed_if_proven(project_dir, row):
    """Release a queue claim only when local records prove there is no recovery work."""
    with store._connect(project_dir) as db:
        db.execute("BEGIN IMMEDIATE")
        run_id = row["run_id"]
        completed = db.execute(
            """SELECT 1 FROM workflow_runs r JOIN workflow_recovery_queue q USING(run_id)
                WHERE r.run_id=? AND r.canvas_id=? AND r.project_id=? AND r.status='completed'
                  AND q.revision=? AND q.claim=? AND q.ready_since IS NULL
                  AND (r.lease_expires_at IS NULL OR julianday(r.lease_expires_at)<=julianday('now'))
                  AND NOT EXISTS (SELECT 1 FROM workflow_recovery_ready WHERE run_id=r.run_id)
                  AND EXISTS (SELECT 1 FROM workflow_run_actions WHERE run_id=r.run_id)
                  AND NOT EXISTS (
                      SELECT 1 FROM workflow_run_actions a WHERE a.run_id=r.run_id AND (
                          a.status!='completed' OR coalesce(a.artifact_status,'')!='valid'
                          OR coalesce(a.product_operation_id,'')!='' OR coalesce(a.task_key,'')!=''
                          OR coalesce(a.job_id,'')!='' OR a.media_claimed_at IS NOT NULL
                          OR coalesce(a.generation_attempt_id,'')!=''
                          OR coalesce(a.media_request_fingerprint,'')!=''
                      )
                  )""",
            (run_id, row["canvas_id"], row["project_id"], row["revision"], row["claim"]),
        ).fetchone()
        if not completed:
            return False
        # A legacy product operation may exist before the action link was persisted.
        has_product_table = db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='freezone_agent_product_operations'"
        ).fetchone()
        if has_product_table and db.execute(
            "SELECT 1 FROM freezone_agent_product_operations WHERE generation_session_id=? LIMIT 1",
            (run_id,),
        ).fetchone():
            return False
        db.execute("DELETE FROM workflow_recovery_queue WHERE run_id=?", (run_id,))
        return True


def _timestamp(value, default=None):
    if isinstance(value, (int, float)) and value > 0:
        return float(value)
    stamp = parse_task_timestamp(value)
    return stamp.timestamp() if stamp else default


@dataclass
class RecoveryWork:
    pending: bool = False
    ready: dict[str, float] = field(default_factory=dict)

    def mark(self, key, since):
        self.pending = True
        self.ready[key] = min(self.ready.get(key, since), since)


def _assess(ctx, run, *, first_check, now, recorded):
    from novelvideo.freezone.agent_product_operations import (
        matched_product_task,
        product_settlement_complete,
        workflow_operation_matches,
    )

    if not run:
        return RecoveryWork()
    running = run["status"] == "running"
    work = RecoveryWork(running or (first_check and run["status"] in {"failed", "interrupted"}))
    if running:
        expiry = _timestamp(run.get("lease_expires_at"))
        if expiry is None and run["owner_kind"] != "server":
            try:
                stale = max(60, int(os.getenv("ST_WORKFLOW_RUN_STALE_SECONDS", "300")))
            except ValueError:
                stale = 300
            expiry = _timestamp(run.get("updated_at"), now) + stale
        if expiry is not None and expiry <= now:
            work.mark("lease", expiry)

    manager = get_task_manager()
    keys = {a["task_key"] for a in run["actions"] if a.get("task_key")}
    media = manager.get_tasks_for_project(ctx, keys, include_logs=False) if keys else {}
    for action in run["actions"]:
        key = action.get("task_key")
        task = media.get(key)
        terminal = task and observed_task_status(task) in store.TERMINAL_TASK_STATUSES
        media_ready = None
        if terminal:
            media_ready = _timestamp(getattr(task, "completed_at", None)) or _timestamp(
                getattr(task, "updated_at", None), now
            )
        op_id = action.get("product_operation_id")
        if not op_id:
            if run["status"] == "cancelled" or task is None:
                continue
            if not terminal:
                work.pending = True
            elif action["status"] not in {"completed", "failed", "skipped"} or (
                observed_task_status(task) == "completed"
                and action.get("artifact_status")
                not in {"valid", "unverified", "missing", "not_required"}
            ):
                work.mark("task:" + key, media_ready)
            continue

        identity = "operation:" + op_id
        op = read_agent_product_operation(project_dir=Path(ctx.state_dir), operation_id=op_id)
        if not workflow_operation_matches(ctx, run, action, op):
            work.mark(identity, recorded.get(identity, now))
            logger.warning(
                "workflow_recovery stage=operation_identity_unverified %s", workflow_log_context()
            )
            continue
        if op["status"] in PENDING_STATUSES:
            work.pending = True
            if media_ready is not None:
                work.mark(identity, media_ready)
            elif identity in recorded:
                work.mark(identity, recorded[identity])
            elif (
                run["status"] in {"failed", "cancelled"}
                and action["status"] in {"failed", "blocked"}
                and not action.get("job_id")
            ):
                work.mark(identity, _timestamp(action.get("updated_at"), now))
            continue

        fee = (
            manager.get_task_for_project(ctx, op["task_type"], 0, scope=op_id)
            if op["task_id"]
            else None
        )
        if not matched_product_task(ctx, op, fee) or not product_settlement_complete(op, fee):
            since = _timestamp(op.get("completed_at")) or _timestamp(op.get("updated_at"), now)
            work.mark(identity, min(media_ready or since, since))
            if not matched_product_task(ctx, op, fee):
                logger.warning(
                    "workflow_recovery stage=settlement_identity_unverified %s",
                    workflow_log_context(),
                )
    return work


def _recorded(project_dir, run_id):
    with store._connect(project_dir) as conn:
        return dict(
            conn.execute(
                "SELECT obligation, ready_since FROM workflow_recovery_ready WHERE run_id=?",
                (run_id,),
            )
        )


def _checkpoint(project_dir, row, work, now, *, checked):
    """Fence retirement against both concurrent mutations and a newer worker claim."""
    with store._connect(project_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        match = conn.execute(
            "SELECT revision FROM workflow_recovery_queue WHERE run_id=? AND claim=?",
            (row["run_id"], row["claim"]),
        ).fetchone()
        if not match or match[0] != row["revision"]:
            return False
        old = dict(
            conn.execute(
                "SELECT obligation,ready_since FROM workflow_recovery_ready WHERE run_id=?",
                (row["run_id"],),
            )
        )
        current = {key: min(old.get(key, since), since) for key, since in work.ready.items()}
        conn.executemany(
            "INSERT OR REPLACE INTO workflow_recovery_ready VALUES(?,?,?)",
            [(row["run_id"], key, since) for key, since in current.items()],
        )
        cleared = old.keys() - current.keys()
        conn.executemany(
            "DELETE FROM workflow_recovery_ready WHERE run_id=? AND obligation=?",
            [(row["run_id"], key) for key in cleared],
        )
        if not work.pending:
            conn.execute("DELETE FROM workflow_recovery_queue WHERE run_id=?", (row["run_id"],))
        else:
            conn.execute(
                "UPDATE workflow_recovery_queue SET ready_since=?, "
                "checked_revision=CASE WHEN ? THEN revision ELSE checked_revision END WHERE run_id=?",
                (min(current.values(), default=None), checked, row["run_id"]),
            )
    for key in cleared:
        logger.info(
            "workflow_recovery stage=recovered duration_seconds=%.3f %s",
            max(0, now - old[key]),
            workflow_log_context(),
        )
    if current and now - min(current.values()) > 600:
        logger.warning(
            "workflow_recovery stage=overdue age_seconds=%.1f %s",
            now - min(current.values()),
            workflow_log_context(),
        )
    return True


async def _recover_run(ctx, row, run, clock, maintain):
    project_dir = Path(ctx.state_dir)
    recorded = await asyncio.to_thread(_recorded, project_dir, row["run_id"])
    work = await asyncio.to_thread(
        _assess,
        ctx,
        run,
        first_check=row["checked_revision"] != row["revision"],
        now=clock(),
        recorded=recorded,
    )
    if (
        not await asyncio.to_thread(_checkpoint, project_dir, row, work, clock(), checked=False)
        or not work.pending
    ):
        return
    await maintain(ctx, row["canvas_id"], run_id=row["run_id"])

    # Recheck durable facts after delivery/settlement. A new task event or
    # another worker claiming this row must invalidate this retirement.
    def latest():
        with store._connect(project_dir) as conn:
            current = conn.execute(
                "SELECT revision,checked_revision,next_check FROM workflow_recovery_queue WHERE run_id=? AND claim=?",
                (row["run_id"], row["claim"]),
            ).fetchone()
            return dict(current) if current is not None else None

    update = await asyncio.to_thread(latest)
    if update is None or update["next_check"] == 0:
        return
    current_run = await asyncio.to_thread(
        store.read_workflow_run,
        project_dir=project_dir,
        canvas_id=row["canvas_id"],
        run_id=row["run_id"],
    )
    recorded = await asyncio.to_thread(_recorded, project_dir, row["run_id"])
    current = await asyncio.to_thread(
        _assess, ctx, current_run, first_check=False, now=clock(), recorded=recorded
    )
    await asyncio.to_thread(_checkpoint, project_dir, {**row, **update}, current, clock(), checked=True)


async def _authorized_recovery_context(record, row):
    actor = row["actor_id"] or ""
    reason = "missing_actor"
    if actor:
        try:
            return await resolve_project_context(
                project_id=record.id, required_role="editor", user={"id": actor}
            )
        except HTTPException as exc:
            if exc.status_code not in {403, 404}:
                raise
            reason = "actor_forbidden" if exc.status_code == 403 else "project_not_found"
    from novelvideo.freezone.recovery_review import hold_for_manual_review

    await asyncio.to_thread(
        hold_for_manual_review, Path(record.state_dir), project_id=record.id,
        canvas_id=row["canvas_id"], run_id=row["run_id"], actor_id=actor, reason=reason,
        expected_claim=(row["claim"], row["revision"]),
    )
    return None


async def recover_project(record, *, now: float) -> None:
    from novelvideo.api.routes.freezone import maintain_server_workflow_canvas

    if not is_record_home_node(record) or record.status != "active" or record.purged_at:
        return
    project_dir = Path(record.state_dir)
    started = time.monotonic()

    def clock():
        return now + (time.monotonic() - started)

    rows = await asyncio.to_thread(_due_runs, project_dir, now=now)
    for row in rows:
        with workflow_execution(
            request_id=row["request_id"] or uuid.uuid5(uuid.NAMESPACE_OID, row["run_id"]),
            canvas_id=row["canvas_id"],
            run_id=row["run_id"],
        ):
            try:
                if row["project_id"] != record.id:
                    continue
                if row["status"] == "completed" and await asyncio.to_thread(
                    _retire_completed_if_proven, project_dir, row
                ):
                    continue
                ctx = await _authorized_recovery_context(record, row)
                if (ctx is None or ctx.project_id != record.id or not ctx.is_home_node
                        or Path(ctx.state_dir) != project_dir):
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
                await _recover_run(ctx, row, run, clock, maintain_server_workflow_canvas)
            except Exception as exc:
                log_workflow_error("recover_project", exc)


async def sweep_workflow_recovery() -> None:

    registry = get_project_registry()
    after = ""
    while True:
        records = await registry.list_workflow_recovery_projects(after=after, limit=BATCH_SIZE)
        for record in records:
            try:
                await recover_project(record, now=time.time())
            except Exception as exc:
                log_workflow_error("discover_project", exc)
        if len(records) < BATCH_SIZE:
            return
        after = records[-1].id
