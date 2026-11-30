"""Durable operator handoff for workflow recovery without an authorized actor."""

from __future__ import annotations

import logging
import time
from pathlib import Path

from novelvideo.freezone import workflow_runs as store
from novelvideo.freezone.workflow_diagnostics import workflow_log_context

logger = logging.getLogger(__name__)


def hold_for_manual_review(
    project_dir: Path, *, project_id: str, canvas_id: str, run_id: str, actor_id: str, reason: str,
    expected_claim: tuple[str, int] | None = None,
) -> None:
    """Preserve the original obligation and record one handoff for the exact run identity."""
    if reason not in {"missing_actor", "actor_forbidden", "project_not_found"}:
        raise ValueError("unsupported workflow recovery hold reason")
    with store._connect(project_dir) as db:
        db.execute("BEGIN IMMEDIATE")
        if expected_claim is not None and not db.execute(
            "SELECT 1 FROM workflow_recovery_queue WHERE run_id=? AND claim=? AND revision=?",
            (run_id, *expected_claim),
        ).fetchone():
            return
        row = db.execute(
            """SELECT 1 FROM workflow_runs WHERE run_id=? AND project_id=? AND canvas_id=?
               AND COALESCE(actor_id,'')=?""", (run_id, project_id, canvas_id, actor_id),
        ).fetchone()
        if row is None:
            raise ValueError("workflow recovery hold identity mismatch")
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
