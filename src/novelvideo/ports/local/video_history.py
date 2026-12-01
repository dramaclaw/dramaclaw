"""Local recovery tickets for ordinary accepted video jobs and their delivery."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

from fastapi import HTTPException

from novelvideo import config
from novelvideo.freezone.video_reconciliation import reconcile_freezone_video_job
from novelvideo.project_context import resolve_project_context
from novelvideo.sqlite_schema import ensure_sqlite_schema
from novelvideo.task_state import TERMINAL_TASK_STATUSES, get_task_manager

logger = logging.getLogger(__name__)


def _path() -> Path:
    return Path(config.STATE_DIR) / "local" / "video_history_tickets.db"


def _initialize(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS tickets (run_task_id TEXT PRIMARY KEY, "
        "project_id TEXT NOT NULL, requester_id TEXT NOT NULL, job_id TEXT NOT NULL, "
        "due REAL NOT NULL DEFAULT 0)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS due_tickets ON tickets(due)")


@contextmanager
def _connect():
    path = _path()
    ensure_sqlite_schema(
        path, component="local_video_history_tickets", version=1, initialize=_initialize
    )
    with closing(sqlite3.connect(path, timeout=5)) as conn, conn:
        yield conn


def remember_ticket(ctx, run_task_id: str, job_id: str) -> None:
    with _connect() as conn:
        # A WAL reader can reuse an already-committed ticket while an unrelated
        # writer owns the database. Order identity is immutable.
        if conn.execute(
            "SELECT 1 FROM tickets WHERE run_task_id=?", (run_task_id,)
        ).fetchone():
            return
        conn.execute(
            "INSERT INTO tickets(run_task_id, project_id, requester_id, job_id, due) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(run_task_id) DO NOTHING",
            (run_task_id, ctx.project_id, ctx.requester_user_id, job_id, time.time()),
        )


def forget_ticket(run_task_id: str) -> None:
    if _path().is_file():
        with _connect() as conn:
            conn.execute("DELETE FROM tickets WHERE run_task_id = ?", (run_task_id,))


def _claim_due():
    if not _path().is_file():
        return []
    now = time.time()
    with _connect() as conn:
        # Advance the due time atomically so multiple API processes share the
        # work. A process crash leaves a retryable ticket at the next interval.
        return conn.execute(
            "UPDATE tickets SET due = ? WHERE run_task_id IN "
            "(SELECT run_task_id FROM tickets WHERE due <= ? ORDER BY due LIMIT 4) "
            "RETURNING run_task_id, project_id, requester_id, job_id",
            (now + 60, now),
        ).fetchall()


async def _recover(ticket, producer):
    run_id, project_id, user_id, job_id = ticket
    try:
        ctx = await resolve_project_context(
            user={"user_id": user_id}, project_id=project_id, required_role="editor"
        )
        task = await asyncio.to_thread(
            get_task_manager().get_task_for_project,
            ctx,
            "freezone_video_gen",
            0,
            scope=job_id,
        )
        if not task or task.task_id != run_id or task.status in TERMINAL_TASK_STATUSES:
            await asyncio.to_thread(forget_ticket, run_id)
            return
        if (task.metadata or {}).get("settlement_status") != "awaiting_reconciliation":
            return  # The original worker still owns the delivery.
        receipt_path = (
            ctx.state_dir / "freezone" / "accepted_video_jobs" / f"{job_id}.json"
        )
        try:
            receipt = json.loads(await asyncio.to_thread(receipt_path.read_bytes))
        except FileNotFoundError:
            return  # An early ticket does not prove the provider has accepted anything.
        if (
            not isinstance(receipt, dict)
            or receipt.get("state") == "submitting"
            or not isinstance(receipt.get("task_id"), str)
            or not receipt["task_id"]
            or not isinstance(receipt.get("route"), str)
        ):
            return
        result = await reconcile_freezone_video_job(
            ctx=ctx,
            run_task_id=run_id,
            job_id=job_id,
            provider_task_id=receipt["task_id"],
            route_fingerprint=receipt["route"],
            producer=producer,
            local_poll_only=True,
        )
        if result["status"] in TERMINAL_TASK_STATUSES:
            await asyncio.to_thread(forget_ticket, run_id)
    except HTTPException as exc:
        if exc.status_code == 404:
            await asyncio.to_thread(forget_ticket, run_id)
        else:
            logger.warning(
                "Video history authorization deferred task=%s status=%s",
                run_id,
                exc.status_code,
            )
    except Exception:
        logger.exception("Video history recovery deferred task=%s", run_id)


async def recover_tickets(producer) -> None:
    tickets = await asyncio.to_thread(_claim_due)
    await asyncio.gather(*(_recover(ticket, producer) for ticket in tickets))
