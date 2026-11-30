"""Durable operator handoff for workflow recovery without an authorized actor."""

from __future__ import annotations

import logging
import time
from pathlib import Path

from novelvideo.freezone import workflow_runs as store
from novelvideo.freezone.workflow_diagnostics import workflow_log_context

logger = logging.getLogger(__name__)


def _proves_completed(db, *, project_id: str, canvas_id: str, run_id: str) -> bool:
    """Check durable evidence in the caller's transaction, including pre-migration runs."""
    completed = db.execute(
        """SELECT 1 FROM workflow_runs r
            WHERE r.run_id=? AND r.canvas_id=? AND r.project_id=? AND r.status='completed'
              AND NOT EXISTS (SELECT 1 FROM workflow_recovery_manual_review WHERE run_id=r.run_id)
              AND NOT EXISTS (SELECT 1 FROM workflow_recovery_queue
                               WHERE run_id=r.run_id AND ready_since IS NOT NULL)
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
        (run_id, canvas_id, project_id),
    ).fetchone()
    if not completed:
        return False
    # A legacy product operation may exist before the action link was persisted.
    has_product_table = db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='freezone_agent_product_operations'"
    ).fetchone()
    if not has_product_table:
        return True
    return db.execute(
        "SELECT 1 FROM freezone_agent_product_operations WHERE generation_session_id=? LIMIT 1",
        (run_id,),
    ).fetchone() is None


def retire_completed_claim(project_dir: Path, row: dict) -> bool:
    with store._connect(project_dir) as db:
        db.execute("BEGIN IMMEDIATE")
        if not _proves_completed(
            db, project_id=row["project_id"], canvas_id=row["canvas_id"], run_id=row["run_id"]
        ):
            return False
        return bool(db.execute(
            "DELETE FROM workflow_recovery_queue WHERE run_id=? AND revision=? AND claim=?",
            (row["run_id"], row["revision"], row["claim"]),
        ).rowcount)


def hold_for_manual_review(
    project_dir: Path, *, project_id: str, canvas_id: str, run_id: str, actor_id: str, reason: str,
    expected_claim: tuple[str, int] | None = None,
) -> bool:
    """Return whether the exact run needs or already has a durable operator handoff."""
    if reason not in {"missing_actor", "actor_forbidden", "project_not_found"}:
        raise ValueError("unsupported workflow recovery hold reason")
    with store._connect(project_dir) as db:
        db.execute("BEGIN IMMEDIATE")
        if expected_claim is not None and not db.execute(
            "SELECT 1 FROM workflow_recovery_queue WHERE run_id=? AND claim=? AND revision=?",
            (run_id, *expected_claim),
        ).fetchone():
            return False
        row = db.execute(
            """SELECT 1 FROM workflow_runs WHERE run_id=? AND project_id=? AND canvas_id=?
               AND COALESCE(actor_id,'')=?""", (run_id, project_id, canvas_id, actor_id),
        ).fetchone()
        if row is None:
            raise ValueError("workflow recovery hold identity mismatch")
        if _proves_completed(db, project_id=project_id, canvas_id=canvas_id, run_id=run_id):
            return False
        inserted = db.execute(
            """INSERT OR IGNORE INTO workflow_recovery_manual_review
               (run_id,project_id,canvas_id,actor_id,reason,created_at) VALUES(?,?,?,?,?,?)""",
            (run_id, project_id, canvas_id, actor_id, reason, time.time()),
        ).rowcount
        if inserted:
            db.execute(
                "UPDATE workflow_recovery_queue SET revision=revision+1, claim=NULL WHERE run_id=?",
                (run_id,),
            )
    if inserted:
        logger.warning("workflow_recovery stage=manual_review reason=%s %s", reason, workflow_log_context())
    return True


def is_held_for_manual_review(project_dir: Path, *, run_id: str) -> bool:
    """Honor a durable handoff even if a process exited before unindexing the run."""
    with store._read_connection(project_dir) as db:
        if db is None or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='workflow_recovery_manual_review'"
        ).fetchone():
            return False
        return db.execute(
            "SELECT 1 FROM workflow_recovery_manual_review WHERE run_id=?", (run_id,)
        ).fetchone() is not None
