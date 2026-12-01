"""Local recovery tickets for ordinary accepted video jobs and their delivery."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time
from concurrent.futures import Future
from contextlib import closing, contextmanager
from pathlib import Path

from fastapi import HTTPException

from novelvideo import config
from novelvideo.freezone.video_reconciliation import reconcile_freezone_video_job
from novelvideo.freezone.video_submission import (
    VideoSubmissionInProgress,
    exclusive_video_job,
    video_task_coordinates,
)
from novelvideo.project_context import resolve_project_context
from novelvideo.sqlite_schema import ensure_sqlite_schema
from novelvideo.task_state import TERMINAL_TASK_STATUSES, get_task_manager
from novelvideo.utils.state_index_files import read_video_receipt_bytes

logger = logging.getLogger(__name__)


def _path() -> Path:
    return Path(config.STATE_DIR) / "local" / "video_history_tickets.db"


def _initialize(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS tickets (run_task_id TEXT PRIMARY KEY, "
        "project_id TEXT NOT NULL, requester_id TEXT NOT NULL, job_id TEXT NOT NULL, "
        "due REAL NOT NULL DEFAULT 0)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS requester_due ON tickets(requester_id, due)"
    )


@contextmanager
def _connect():
    path = _path()
    ensure_sqlite_schema(
        path, component="local_video_history_tickets", version=2, initialize=_initialize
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


_MAX_RECOVERIES = 4


def _claim_due(limit, active_requesters, cursor):
    if not _path().is_file():
        return [], ""
    now = time.time()
    visited = set()
    claimed = []
    with _connect() as conn:
        # Seek past a whole requester backlog, then lease its oldest due job.
        # The cursor also advances through users whose tickets are not due yet.
        for _ in range(4 * _MAX_RECOVERIES):
            row = conn.execute(
                "SELECT requester_id FROM tickets WHERE requester_id > ? "
                "ORDER BY requester_id LIMIT 1",
                (cursor,),
            ).fetchone()
            if row is None:
                if not cursor:
                    break
                cursor = ""
                continue
            cursor = row[0]
            if cursor in visited:
                break
            visited.add(cursor)
            if cursor in active_requesters:
                continue
            ticket = conn.execute(
                "UPDATE tickets SET due=? WHERE run_task_id = "
                "(SELECT run_task_id FROM tickets WHERE requester_id=? AND due<=? "
                "ORDER BY due LIMIT 1) RETURNING run_task_id, project_id, requester_id, job_id",
                (now + 60, cursor, now),
            ).fetchone()
            if ticket is not None:
                claimed.append(ticket)
                if len(claimed) == limit:
                    break
    return claimed, cursor


async def _recover(ticket, producer, stop):
    run_id, project_id, user_id, job_id = ticket
    try:
        ctx = await resolve_project_context(
            user={"user_id": user_id}, project_id=project_id, required_role="editor"
        )
        task_type, episode, coordinates = video_task_coordinates(job_id, run_id)
        task = await asyncio.to_thread(
            get_task_manager().get_task_for_project, ctx, task_type, episode, **coordinates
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
            receipt = json.loads(
                await asyncio.to_thread(read_video_receipt_bytes, receipt_path)
            )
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
        # A long storage delivery can outlive its SQLite claim. A process lock
        # keeps the ticket exclusive until its worker really returns or dies.
        with exclusive_video_job(
            receipt_path.parent / "recovery_locks" / receipt_path.name
        ):
            result = await reconcile_freezone_video_job(
                ctx=ctx,
                run_task_id=run_id,
                job_id=job_id,
                provider_task_id=receipt["task_id"],
                route_fingerprint=receipt["route"],
                producer=producer,
                local_recovery_stop=stop,
            )
        if result["status"] in TERMINAL_TASK_STATUSES:
            await asyncio.to_thread(forget_ticket, run_id)
    except VideoSubmissionInProgress:
        return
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


class VideoHistoryRecovery:
    def __init__(self, producer):
        self.producer = producer
        self.active: dict[str, tuple[asyncio.Task, Future[None], str]] = {}
        self.lock = asyncio.Lock()
        self.cursor = ""

    async def schedule(self):
        async with self.lock:
            capacity = _MAX_RECOVERIES - len(self.active)
            if capacity:
                tickets, self.cursor = await asyncio.to_thread(
                    _claim_due,
                    capacity,
                    {user for _, _, user in self.active.values()},
                    self.cursor,
                )
                for ticket in tickets:
                    stop = Future()
                    task = asyncio.create_task(self._run(ticket, stop))
                    self.active[ticket[0]] = (task, stop, ticket[2])

    async def _run(self, ticket, stop):
        try:
            await _recover(ticket, self.producer, stop)
        except Exception:
            logger.exception("Local video ticket cleanup deferred task=%s", ticket[0])
        finally:
            self.active.pop(ticket[0], None)

    async def drain(self, *, stop=False):
        async with self.lock:
            jobs = list(self.active.values())
            if stop:
                for task, signal, _ in jobs:
                    signal.set_result(None)
                    task.cancel()
            await asyncio.gather(*(task for task, _, _ in jobs), return_exceptions=True)
            self.active.clear()
