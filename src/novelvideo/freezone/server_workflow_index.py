"""Durable index and recovery sweeper for server workflows with cross-process locking."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

import portalocker
from fastapi import HTTPException

from novelvideo import config
from novelvideo.freezone import workflow_runs as store
from novelvideo.freezone.recovery_review import hold_for_manual_review, is_held_for_manual_review
from novelvideo.freezone.workflow_diagnostics import current_request_id, log_workflow_error, workflow_execution
from novelvideo.ports import get_project_registry
from novelvideo.project_context import ProjectContext, is_record_home_node

logger = logging.getLogger(__name__)
_INDEX_LOCK_TIMEOUT_SECONDS = 30.0
_INDEX_LOCK_RETRY_INTERVAL_SECONDS = 0.02
SERVER_WORKFLOW_DELIVERY_GRACE_SECONDS = 3600


def _path() -> Path:
    return Path(config.STATE_DIR) / "server_workflow_runs.json"


@contextmanager
def _index_lock() -> Iterator[None]:
    """Serialize index reads and read-modify-write transactions."""
    # Host-level lock, like the other file locks here; leave the lock file in place.
    # Separate opens also exclude other threads, so no threading lock is needed.
    lock_path = _path().with_name("server_workflow_runs.json.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + _INDEX_LOCK_TIMEOUT_SECONDS
    with lock_path.open("a+", encoding="utf-8") as lock_file:
        while True:
            try:
                portalocker.lock(lock_file, portalocker.LOCK_EX | portalocker.LOCK_NB)
                break
            except portalocker.exceptions.AlreadyLocked as exc:
                if time.monotonic() >= deadline:
                    raise TimeoutError("server workflow index lock busy") from exc
                time.sleep(_INDEX_LOCK_RETRY_INTERVAL_SECONDS)
        try:
            yield
        finally:
            portalocker.unlock(lock_file)


def _read() -> list[dict]:
    path = _path()
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(entries, list) or any(
            not isinstance(entry, dict)
            or not all(entry.get(key) for key in (
                "project_id", "state_dir", "canvas_id", "run_id", "requester",
            ))
            or not isinstance(entry["requester"], dict)
            for entry in entries
        ):
            raise ValueError("invalid server workflow index")
        return entries
    except FileNotFoundError:
        return []
    except (ValueError, OSError) as exc:
        log_workflow_error("read_server_index", exc)
        return []


def _write(entries: list[dict]) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         delete=False) as stream:
            temporary = stream.name
            json.dump(entries, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None and os.path.exists(temporary):
            os.unlink(temporary)


def register_server_workflow_run(
    *, project_id: str, state_dir: str | Path, canvas_id: str, run_id: str, requester: dict,
    only_if_missing: bool = False, request_id: str | None = None,
) -> None:

    with _index_lock():
        entries = _read()
        if only_if_missing and any(entry["run_id"] == run_id for entry in entries):
            return
        entries = [entry for entry in entries if entry["run_id"] != run_id]
        entry = dict(project_id=project_id, state_dir=str(state_dir), canvas_id=canvas_id,
                     run_id=run_id, requester=requester)
        request_id = request_id or current_request_id()
        if request_id:
            entry["request_id"] = request_id
        entries.append(entry)
        _write(entries)


def list_server_workflow_runs() -> list[dict]:
    with _index_lock():
        return _read()


def unregister_server_workflow_run(run_id: str, *, expected_entry: dict | None = None) -> bool:
    with _index_lock():
        entries = _read()
        remaining = [
            entry for entry in entries if entry["run_id"] != run_id
            or (expected_entry is not None and entry != expected_entry)
        ]
        if len(remaining) == len(entries):
            return False
        _write(remaining)
        return True


async def enqueue_server_workflow_drive(
    ctx: ProjectContext, *, canvas_id: str, run_id: str, attempt: int, enqueue=None,
) -> None:
    from novelvideo.task_backend.client import enqueue_project_task

    enqueue = enqueue or enqueue_project_task
    await enqueue(
        ctx, task_type="freezone_workflow_drive", product_surface="freezone_assistant",
        queue_kind="default", scope=f"{run_id}:d{attempt}",
        payload={"canvas_id": canvas_id, "run_id": run_id, "drive_attempt": attempt,
                 "request_id": current_request_id()},
    )


@dataclass
class RecoveryDiscovery:
    """A sweep visits at most eight registry projects and 128 workflow rows per project."""
    after_project: str = ""
    row_by_project: dict[str, int] = field(default_factory=dict)

    async def find_missing_runs(self, indexed: dict[str, dict]) -> None:
        from novelvideo.ports.project import workflow_recovery_project_pager

        page = workflow_recovery_project_pager(get_project_registry())

        projects = await asyncio.wait_for(
            page(after=self.after_project, limit=8),
            timeout=5,
        )
        if not projects:
            self.after_project = ""
            return
        for project in projects:
            self.after_project = project.id
            if not is_record_home_node(project) or project.status != "active" or project.purged_at:
                continue
            try:
                entries, cursor = await asyncio.to_thread(
                    store.discover_server_run_page, Path(project.state_dir), project_id=project.id,
                    after_row=self.row_by_project.pop(project.id, 0),
                    limit=128,
                )
                for entry in entries:
                    current = indexed.get(entry["run_id"], {})
                    if any(current.get(key) != value for key, value in entry.items()):
                        await asyncio.to_thread(register_server_workflow_run, **entry)
                if cursor:
                    self.row_by_project[project.id] = cursor
            except Exception as exc:
                log_workflow_error("discover_project", exc, include_message=False)


def _waiting_for_video_receipt(ctx, run, task_manager) -> bool:
    from novelvideo.freezone.server_workflow_driver import workflow_levels

    for level in workflow_levels(run):
        unfinished = [run["actions"][n] for n in level
                      if run["actions"][n]["status"] in {"pending", "running"}]
        if not unfinished:
            continue
        if any(item.get("phase") != "awaiting_reconciliation" for item in unfinished):
            return False
        tasks = task_manager.get_tasks_for_project(
            ctx, [item["task_key"] for item in unfinished], include_logs=False,
        )
        from novelvideo.freezone.workflow_video_receipts import archived_video_status

        for item in unfinished:
            snapshot = tasks.get(item["task_key"])
            if snapshot and (not item.get("receipt_task_id") or snapshot.task_id == item["receipt_task_id"]):
                if snapshot.status in store.TERMINAL_TASK_STATUSES:
                    return False
            elif archived_video_status(ctx, run["canvas_id"], item, task_manager):
                return False
        return True
    return False


async def sweep_server_workflow_runs(
    *, now: datetime | None = None, enqueue=None, discovery: RecoveryDiscovery | None = None,
) -> list[dict]:
    from novelvideo.project_context import resolve_project_context
    from novelvideo.api.freezone_server_workflow_host import clear_server_generation_markers
    from novelvideo.task_state import get_task_manager
    from novelvideo.api.routes.freezone import maintain_server_workflow_canvas
    from novelvideo.freezone.agent_product_operations import (
        PENDING_STATUSES,
        read_agent_product_operation,
    )

    from novelvideo.api.freezone_server_workflow_start import prepare_server_workflow_run

    current = now or datetime.now(timezone.utc)
    results = []
    try:
        indexed = await asyncio.to_thread(list_server_workflow_runs)
        await (discovery or RecoveryDiscovery()).find_missing_runs({e["run_id"]: e for e in indexed})
    except Exception as exc:
        log_workflow_error("discover_projects", exc, include_message=False)
    for entry in await asyncio.to_thread(list_server_workflow_runs):

        with workflow_execution(request_id=entry.get("request_id") or uuid.uuid5(uuid.NAMESPACE_OID, entry["run_id"]), canvas_id=entry["canvas_id"],
                                run_id=entry["run_id"]):
            run_id = entry["run_id"]
            scope = dict(project_dir=Path(entry["state_dir"]), canvas_id=entry["canvas_id"],
                         run_id=run_id)
            try:
                record = await get_project_registry().get_project(entry["project_id"])
                if (
                    record is None or record.id != entry["project_id"]
                    or not is_record_home_node(record)
                    or Path(record.state_dir) != scope["project_dir"]
                ):
                    results.append(dict(run_id=run_id, action="skipped"))
                    continue
                if record.purged_at:
                    removed = await asyncio.to_thread(
                        unregister_server_workflow_run, run_id, expected_entry=entry,
                    )
                    results.append(dict(run_id=run_id, action="unregistered" if removed else "skipped"))
                    continue
                if record.status != "active":
                    results.append(dict(run_id=run_id, action="skipped"))
                    continue
                run = await asyncio.to_thread(store.read_workflow_run, **scope)
                if run is None:
                    removed = await asyncio.to_thread(unregister_server_workflow_run, run_id, expected_entry=entry)
                    results.append(dict(run_id=run_id, action="unregistered" if removed else "skipped"))
                    continue
                if run["project_id"] != entry["project_id"]:
                    raise ValueError("server recovery project identity mismatch")
                project_dir = Path(entry["state_dir"])
                actor = run.get("actor_id") or ""
                terminal = run["status"] != "running"
                expiry = run.get("lease_expires_at")
                expires = datetime.fromisoformat(expiry.replace("Z", "+00:00")) if expiry else None
                if run.get("runner_id") and expires and expires > current:
                    results.append(dict(run_id=run_id, action="skipped"))
                    continue
                if not terminal and not store.server_workflow_drive_due(run, current):
                    results.append(dict(run_id=run_id, action="skipped"))
                    continue
                held = await asyncio.to_thread(is_held_for_manual_review, project_dir, run_id=run_id)
                reason = "missing_actor" if not actor else None
                if not held and not reason:
                    try:
                        requester = entry["requester"]
                        user = {"id": actor}
                        if requester.get("user_id") == actor and requester.get("username"):
                            user["username"] = requester["username"]
                        ctx = await resolve_project_context(
                            user=user, project_id=entry["project_id"], required_role="editor",
                        )
                    except HTTPException as exc:
                        if exc.status_code not in {403, 404}:
                            raise
                        reason = "actor_forbidden" if exc.status_code == 403 else "project_not_found"
                if held or reason:
                    if not held:
                        held = await asyncio.to_thread(
                            hold_for_manual_review, project_dir, project_id=entry["project_id"],
                            canvas_id=entry["canvas_id"], run_id=run_id, actor_id=actor, reason=reason,
                        )
                    removed = await asyncio.to_thread(
                        unregister_server_workflow_run, run_id, expected_entry=entry,
                    )
                    action = "manual_review" if held else "unregistered"
                    results.append(dict(run_id=run_id, action=action if removed else "skipped"))
                    continue
                if ctx.project_id != record.id or not ctx.is_home_node or Path(ctx.state_dir) != project_dir:
                    results.append(dict(run_id=run_id, action="skipped"))
                    continue
                if not terminal:
                    if await asyncio.to_thread(_waiting_for_video_receipt, ctx, run, get_task_manager()):
                        results.append(dict(run_id=run_id, action="skipped"))
                        continue
                    if not await prepare_server_workflow_run(ctx=ctx, state_dir=project_dir, run=run):
                        results.append(dict(run_id=run_id, action="skipped"))
                        continue
                    attempt = await asyncio.to_thread(
                        store.mark_server_workflow_drive_enqueued, **scope, now=current,
                    )
                    if attempt is None:
                        results.append(dict(run_id=run_id, action="skipped"))
                        continue
                try:
                    # Fail tasks of a dead process first, so the next drive does not wait on them.
                    await asyncio.to_thread(get_task_manager().sweep_stale_tasks_for_project, ctx)
                except Exception as exc:
                    log_workflow_error("server_recovery", exc)
                if terminal:
                    try:
                        await maintain_server_workflow_canvas(ctx, entry["canvas_id"], run_id=run_id)
                    except Exception as exc:
                        log_workflow_error("server_recovery", exc)
                    run = await asyncio.to_thread(store.read_workflow_run, **scope)
                    pending = 0
                    for action in (run or {}).get("actions", []):
                        operation_id = action.get("product_operation_id")
                        if operation_id:
                            operation = await asyncio.to_thread(
                                read_agent_product_operation,
                                project_dir=Path(entry["state_dir"]), operation_id=operation_id,
                            )
                            if operation and operation["status"] in PENDING_STATUSES:
                                pending += 1
                    ended_at = (run or {}).get("completed_at") or (run or {}).get("updated_at")
                    awaiting_delivery = pending and ended_at and (
                        current - datetime.fromisoformat(ended_at.replace("Z", "+00:00"))
                    ).total_seconds() < SERVER_WORKFLOW_DELIVERY_GRACE_SECONDS
                    await clear_server_generation_markers(
                        ctx=ctx, canvas_id=entry["canvas_id"], run_id=run_id,
                    )
                    if awaiting_delivery:
                        results.append(dict(run_id=run_id, action="awaiting_delivery"))
                        continue
                    if pending:
                        logger.warning("Server workflow delivery grace expired run_id=%s pending=%s",
                                       run_id, pending)
                    if any(action.get("product_operation_id") for action in (run or {}).get("actions", [])):
                        await asyncio.to_thread(store.queue_workflow_recovery, **scope)
                    removed = await asyncio.to_thread(unregister_server_workflow_run, run_id, expected_entry=entry)
                    results.append(dict(run_id=run_id, action="unregistered" if removed else "skipped"))
                else:
                    try:
                        await enqueue_server_workflow_drive(
                            ctx, canvas_id=entry["canvas_id"], run_id=run_id, attempt=attempt,
                            enqueue=enqueue,
                        )
                    except Exception as exc:
                        try:
                            await asyncio.to_thread(
                                store.record_server_workflow_drive_enqueue_failed,
                                **scope, attempt=attempt, error_kind=type(exc).__name__,
                            )
                        except Exception as record_error:
                            log_workflow_error("record_enqueue_failure", record_error, include_message=False)
                        log_workflow_error("enqueue_drive", exc, include_message=False)
                        results.append(dict(run_id=run_id, action="skipped"))
                    else:
                        try:
                            await asyncio.to_thread(
                                store.acknowledge_server_workflow_drive, **scope, attempt=attempt,
                            )
                        except Exception as exc:
                            log_workflow_error("acknowledge_drive", exc, include_message=False)
                        results.append(dict(run_id=run_id, action="enqueued"))
            except Exception as exc:
                log_workflow_error("server_recovery", exc)
                results.append(dict(run_id=run_id, action="skipped"))
    return results


async def run_server_workflow_sweeper(interval_seconds: float = 30.0) -> None:
    discovery = RecoveryDiscovery()
    while True:
        try:
            await sweep_server_workflow_runs(discovery=discovery)
        except Exception as exc:
            log_workflow_error("server_sweep", exc)
        try:
            from novelvideo.freezone.workflow_recovery import sweep_workflow_recovery
            await sweep_workflow_recovery()
        except Exception as exc:
            log_workflow_error("discover_projects", exc)
        try:
            from novelvideo.ports import get_task_backend

            recover = getattr(get_task_backend(), "recover_video_history_tickets", None)
            if recover is not None:
                await recover()
        except Exception as exc:
            log_workflow_error("video_history_recovery", exc)
        await asyncio.sleep(interval_seconds)
