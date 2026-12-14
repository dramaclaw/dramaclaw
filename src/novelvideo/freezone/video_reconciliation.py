"""Resume a verified ordinary video order on its home after operator reconciliation."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from dataclasses import asdict

from novelvideo.freezone.video_submission import video_task_coordinates
from novelvideo.ports import get_video_receipt_store
from novelvideo.ports.video_receipts import (
    VideoReceiptUnreadable,
    VideoSubmissionInProgress,
)
from novelvideo.project_context import require_project_home_node, require_project_role

_TASK = "freezone_video_gen"
_SAFE_ID = re.compile(r"[a-zA-Z0-9_-][a-zA-Z0-9_.:-]{0,199}\Z")


def video_resume_digest(value) -> str:
    data = json.dumps(value, separators=(",", ":"), sort_keys=True).encode()
    return hashlib.sha256(data).hexdigest()


def _authority(admission):
    return video_resume_digest(
        [
            admission.requester_user_id,
            admission.root_task_id,
            asdict(admission.billing_principal),
            asdict(admission.credential),
            admission.membership_id,
            admission.authz_version,
        ]
    )


def video_resume_spec(delivery):
    """Derive only the fields needed to poll, deliver and settle the original order."""
    if delivery.admission.billing_principal.kind not in {"platform", "local"}:
        return None
    from novelvideo.generators.video_generator import parse_newapi_video_backend

    payload = delivery.payload
    if delivery.task_type == "single_video":
        config = payload.get("config") or {}
        if not parse_newapi_video_backend(config.get("video_backend")):
            return None
        if delivery.scope or delivery.beat_num is None:
            return None
        values = {
            "config": {
                k: config[k]
                for k in (
                    "video_backend",
                    "prompt",
                    "video_duration",
                    "video_mode",
                    "resolution",
                    "ratio",
                )
                if k in config
            },
        }
    elif delivery.task_type == _TASK:
        if not parse_newapi_video_backend(payload.get("backend")):
            return None
        job_id = payload.get("job_id")
        if (
            not isinstance(job_id, str)
            or not _SAFE_ID.fullmatch(job_id)
            or job_id != delivery.scope
        ):
            raise ValueError("video job does not match its admitted scope")
        values = {
            k: payload[k]
            for k in (
                "job_id",
                "backend",
                "model_id",
                "catalog_id",
                "canvas_id",
                "node_id",
                "resolution",
                "duration_seconds",
                "generation_attempt_id",
                "product_operation_id",
                "requested_gen_mode",
                "image_animate_gif",
                "prompt",
            )
            if k in payload
        }
    else:
        return None
    billing = payload.get("billing") or {}
    if billing.get("feature_key"):
        values["billing"] = {"feature_key": billing["feature_key"]}
    # The renewed command is always poll-only. Exclude input asset paths, external
    # URLs, caller-controlled destinations, feature settlement handles and keys.
    return {
        "project_id": delivery.project_id,
        "root_task_id": delivery.admission.root_task_id,
        "authority": _authority(delivery.admission),
        "flat": {
            "episode": delivery.episode,
            "beat_num": delivery.beat_num,
            "scope": delivery.scope,
            "queue_kind": delivery.queue_kind,
            "payload": values,
        },
    }


def _read_recovery_receipt(claim):
    try:
        receipt = claim.read()
    except VideoReceiptUnreadable as exc:
        if exc.reason == "unavailable":
            if isinstance(exc.__cause__, OSError):
                raise exc.__cause__
            raise OSError(str(exc)) from exc
        raise ValueError("video submission lacks a verified recovery binding") from exc
    if receipt is None:
        raise ValueError("video submission lacks a verified recovery binding")
    return receipt


async def reconcile_freezone_video_job(
    *,
    ctx,
    run_task_id: str,
    job_id: str,
    provider_task_id: str,
    route_fingerprint: str,
    provider_request_id: str = "",
    producer,
    local_recovery_stop=None,
) -> dict:
    """Called by the privileged home consumer after it verifies the order and provider evidence."""
    from novelvideo.ports import get_task_envelope_consumer
    from novelvideo.task_backend.run_core import run_project_task_core_sync
    from novelvideo.task_state import get_task_manager

    require_project_home_node(ctx, operation="reconcile video submission")
    await require_project_role(ctx, "editor")
    if not _SAFE_ID.fullmatch(job_id) or not _SAFE_ID.fullmatch(provider_task_id):
        raise ValueError("invalid video reconciliation identity")
    manager = get_task_manager()
    store = get_video_receipt_store()
    task_type, episode, coordinates = video_task_coordinates(job_id, run_task_id)
    task = await asyncio.to_thread(
        manager.get_task_for_project, ctx, task_type, episode, **coordinates
    )
    if (
        task is None
        or task.task_id != run_task_id
        or task.project_id != ctx.project_id
        or task.requester_user_id != ctx.requester_user_id
    ):
        raise ValueError("video reconciliation task identity changed")
    try:
        with store.claim(ctx, job_id) as claim:
            receipt = _read_recovery_receipt(claim)
            if (
                not re.fullmatch("[a-f0-9]{64}", route_fingerprint)
                or receipt.get("route") != route_fingerprint
            ):
                raise ValueError(
                    "provider route conflicts with the recorded submission"
                )
            spec = receipt.get("resume") or {}
            if (
                not spec
                or video_resume_digest(spec)
                != (task.metadata or {}).get("video_recovery_digest")
                or spec.get("root_task_id") != run_task_id
                or spec.get("project_id") != ctx.project_id
                or spec["flat"]["episode"] != episode
                or spec["flat"]["beat_num"] != coordinates.get("beat_num")
                or spec["flat"]["scope"] != coordinates.get("scope")
                or (task_type == _TASK and spec["flat"]["payload"]["job_id"] != job_id)
            ):
                raise ValueError("video submission lacks a verified recovery binding")
            if local_recovery_stop is not None or task_type == "single_video":
                # Automated recovery can only act on existing provider evidence.
                # Only the previously accepted job on the current bound route
                # can be polled, even if the receipt changed after discovery.
                known = (task.metadata or {}).get("provider_task_id")
                if (
                    receipt.get("state") == "submitting"
                    or receipt.get("task_id") != provider_task_id
                    or (known and known != provider_task_id)
                ):
                    return {"status": "pending", "task_id": run_task_id}
            if receipt.get("task_id") and receipt["task_id"] != provider_task_id:
                raise ValueError("provider task conflicts with the recorded acceptance")
            if task.status in {"completed", "failed", "cancelled"}:
                return {"status": task.status, "task_id": run_task_id}
            if task.status != "running":
                raise ValueError("video task is not awaiting delivery")
    except VideoSubmissionInProgress:
        return {"status": "pending", "task_id": run_task_id, "attempt_started": False}
    except (FileNotFoundError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError("video submission lacks a verified recovery binding") from exc

    # Renew authorization using the original requester and task, then let the
    # normal consumer verify both the signature and the current account binding.
    flat = spec["flat"]
    signed = await producer.sign_top_level(
        user_id=ctx.requester_user_id,
        root_task_id=run_task_id,
        task_type=task_type,
        project_id=ctx.project_id,
        payload=flat,
    )
    raw = dict(
        project_id=ctx.project_id,
        requester_user_id=ctx.requester_user_id,
        task_type=task_type,
        task_envelope_v2=signed.to_dict(),
        **flat,
    )
    verified = await get_task_envelope_consumer().consume(
        raw, expected_root_task_id=run_task_id
    )
    if video_resume_spec(verified) != spec:
        raise ValueError("original video authority no longer matches")
    try:
        with store.claim(ctx, job_id) as claim:
            if receipt != _read_recovery_receipt(claim):
                return {
                    "status": "pending",
                    "task_id": run_task_id,
                    "attempt_started": False,
                }
            if not receipt.get("task_id"):
                if receipt.get("state") != "submitting" or not receipt.get("route"):
                    raise ValueError("video job lacks a submitted route")
                receipt.update(
                    task_id=provider_task_id,
                    provider_request_id=provider_request_id,
                    reservation_id=receipt.get("reservation_id", ""),
                )
                receipt.pop("state")
                claim.write(receipt)
    except VideoSubmissionInProgress:
        return {"status": "pending", "task_id": run_task_id, "attempt_started": False}

    run = asyncio.to_thread(
        run_project_task_core_sync,
        verified,
        ctx,
        manager,
        run_task_id=run_task_id,
        local_recovery_stop=local_recovery_stop,
        poll_video_once=True,
    )
    if local_recovery_stop is None:
        outcome = await run
    else:
        # Cancelling to_thread's waiter does not stop the worker. Keep the
        # recovery claim until the signalled runner has unwound on its own loop.
        worker = asyncio.create_task(run)
        try:
            outcome = await asyncio.shield(worker)
        except asyncio.CancelledError:
            await worker
            raise
    # Read task state because a duplicate runner or a cancellation can win the
    # race after the receipt has been bound.
    current = await asyncio.to_thread(
        manager.get_task_for_project, ctx, task_type, episode, **coordinates
    )
    if current is None or current.task_id != run_task_id:
        raise ValueError("video reconciliation task identity changed")
    if (
        current.status not in {"completed", "failed", "cancelled"}
        and outcome.get("operation_status") == "worker_active"
    ):
        return {"status": "pending", "task_id": run_task_id, "attempt_started": False}
    return {
        "status": (
            current.status
            if current.status in {"completed", "failed", "cancelled"}
            else "pending"
        ),
        "task_id": run_task_id,
    }
