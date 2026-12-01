"""Recover parked workflow videos from the original home after task snapshot expiry."""

import json
import re
from contextlib import closing
from pathlib import Path

from novelvideo.freezone.history import HistoryScanLimit, HistoryScanLimits, iter_canvas_history_records
from novelvideo.freezone.paths import outputs_dir
from novelvideo.task_identity import project_task_state_key
from novelvideo.utils.ref_image_hash import file_sha256
from novelvideo.utils.state_index_files import read_video_receipt_bytes


# Typical retained video histories contain 500 entries with at most 4,000 prompt characters.
_LEGACY_HISTORY_LIMITS = HistoryScanLimits(file_bytes=16 << 20, line_bytes=256 << 10, lines=8192)


def _history_confirms_job(project_dir, canvas_id, action):
    # Earlier workers recorded successful deliveries in per-node history.
    records = iter_canvas_history_records(
        project_dir, canvas_id, node_ids=[action["node_id"]], limits=_LEGACY_HISTORY_LIMITS,
    )
    with closing(records):
        return any(
            record.get("status") == "completed" and record.get("media_type") == "video"
            and record.get("canvas_id") == canvas_id
            and all(record.get(k) == action[k] for k in ("node_id", "task_key", "task_type", "job_id"))
            and (record.get("result") or {}).get("job_id") == action["job_id"]
            for record in records
        )


def _bound_receipt(ctx, canvas_id, action):
    """A legacy job may have no receipt. A conflicting or unreadable receipt cannot prove delivery."""
    job_id = action["job_id"]
    path = Path(ctx.state_dir) / "freezone" / "accepted_video_jobs" / f"{job_id}.json"
    try:
        data = read_video_receipt_bytes(path)
    except FileNotFoundError:
        return {}
    except OSError:
        return None
    try:
        receipt = json.loads(data)
    except (ValueError, RecursionError):
        return None
    if not isinstance(receipt, dict):
        return None
    spec = receipt.get("resume")
    if spec is None and not receipt.get("delivery_state"):
        return receipt
    if not isinstance(spec, dict):
        return None
    flat = spec.get("flat")
    payload = flat.get("payload") if isinstance(flat, dict) else None
    if not isinstance(payload, dict):
        return None
    if (not spec.get("root_task_id") or not receipt.get("route")
            or spec.get("project_id") != ctx.project_id
            or action.get("receipt_task_id") not in {None, spec["root_task_id"]}
            or flat.get("scope") != job_id or payload.get("job_id") != job_id
            or payload.get("node_id") != action["node_id"] or payload.get("canvas_id") != canvas_id):
        return None
    return receipt


def _delivered_video_url(ctx, canvas_id, action, receipt):
    from novelvideo.api.deps import make_static_url_for_context

    project_dir = Path(ctx.output_dir)
    output = outputs_dir(project_dir, action["task_type"]) / f"{action['job_id']}.mp4"
    if (not output.is_file() or output.is_symlink()
            or not output.resolve().is_relative_to(project_dir.resolve())):
        return None
    if receipt.get("delivery_state") == "completed":
        size = receipt.get("delivery_size")
        if (not receipt.get("task_id") or type(size) is not int or size <= 0
                or output.stat().st_size != size or file_sha256(output) != receipt.get("delivery_sha256")):
            return None
    else:
        if receipt.get("delivery_state") or not _history_confirms_job(project_dir, canvas_id, action):
            return None
        with output.open("rb") as media:
            if not media.read(1):
                return None
    return make_static_url_for_context(ctx, output.relative_to(project_dir).as_posix())


def archived_video_status(ctx, canvas_id, action, manager, *, include_pending=False):
    task_type = action.get("task_type")
    job_id = action.get("job_id") or ""
    if task_type != "freezone_video_gen" or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.:-]{0,199}", job_id):
        return None
    if action.get("task_key") != project_task_state_key(task_type, ctx.project_id, 0, scope=job_id):
        return None

    root_task_id = action.get("receipt_task_id")
    deferred_reason = None
    try:
        receipt = _bound_receipt(ctx, canvas_id, action)
    except ValueError:  # The receipt exceeded the local JSON read limit.
        receipt = None
        deferred_reason = "video_receipt_size_limit"
    if receipt is not None:
        root_task_id = (receipt.get("resume") or {}).get("root_task_id") or root_task_id
        outcome = receipt.get("delivery_state")
        if outcome in {"failed", "cancelled"} and receipt.get("task_id"):
            return {"status": outcome, "error": "VIDEO_PROVIDER_" + outcome.upper()}
        try:
            url = _delivered_video_url(ctx, canvas_id, action, receipt)
        except HistoryScanLimit:
            deferred_reason = "legacy_video_history_limit"
        else:
            if url:
                return {"status": "completed", "result": {"output_url": url}}
    expired = getattr(manager, "get_expired_video_review_for_project", None)
    if root_task_id and expired and expired(ctx, job_id=job_id, task_id=root_task_id):
        return {"status": "failed", "error": "VIDEO_REVIEW_EXPIRED"}
    if deferred_reason and include_pending:
        # An incomplete scan is neither a delivery nor permission to resubmit.
        return {"status": "running", "awaiting_reconciliation": True, "receipt_task_id": root_task_id,
                "reason": deferred_reason}
    if (include_pending and receipt and receipt.get("resume")
            and (receipt.get("state") == "submitting" or receipt.get("task_id"))):
        # Only a bound submission intent or provider receipt proves a possible
        # external call. A queue binding alone may precede the worker starting.
        return {"status": "running", "awaiting_reconciliation": True, "receipt_task_id": root_task_id}
    return None
