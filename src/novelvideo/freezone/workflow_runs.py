"""Persistent execution records for Freezone canvas workflows."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import stat
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from novelvideo.freezone.agent_canvas_metrics import count
from novelvideo.freezone.paths import CANVAS_ID_RE
from novelvideo.freezone.server_workflow_actions import IMAGE_TOOL_SERVER_ACTIONS
from novelvideo.freezone.workflow_contract_generated import GENERATION_ACTION_TYPES
from novelvideo.shared.failure_signals import CONFIGURATION, SERVER_FAULT, sanitize_failure_signal
from novelvideo.sqlite_pragmas import configure_sqlite_connection

logger = logging.getLogger(__name__)

_SERVER_WORKFLOW_MEDIA_LINK: ContextVar[dict[str, str] | None] = ContextVar(
    "server_workflow_media_link", default=None,
)


@contextmanager
def server_workflow_media_link(link: dict[str, str] | None):
    """Scope an in-process media submission to its server-owned action."""
    token = _SERVER_WORKFLOW_MEDIA_LINK.set(dict(link) if link is not None else None)
    try:
        yield
    finally:
        _SERVER_WORKFLOW_MEDIA_LINK.reset(token)


def get_server_workflow_media_link() -> dict[str, str] | None:
    return _SERVER_WORKFLOW_MEDIA_LINK.get()


_WORKFLOW_MEDIA_ACTIONS = {
    "freezone_image_to_3gs": {"generate_3gs_world"},
    "freezone_edit": IMAGE_TOOL_SERVER_ACTIONS,
    "freezone_gen": {"generate_image"},
    "freezone_video_gen": {"generate_video", "generate_text_video"},
    "freezone_video_upscale": {"generate_video"},
    "freezone_audio_speech": {"generate_audio"},
    "freezone_audio_eleven_music": {"generate_audio"},
    "freezone_text_translate": {"translate_text"},
}

RUN_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,80}$")
IDEMPOTENCY_KEY_RE = re.compile(r"^[a-zA-Z0-9._:-]{1,160}$")
RUNNER_ID_RE = re.compile(r"^[a-zA-Z0-9._:-]{1,160}$")
RUN_STATUSES = {"running", "completed", "failed", "cancelled", "interrupted"}
NODE_STATUSES = {"pending", "running", "completed", "failed", "blocked", "skipped"}
NODE_PHASES = {
    "waiting_dependencies",
    "waiting_slot",
    "waiting_capacity",
    "preparing",
    "compiling_recipe",
    "submitting",
    "generating",
    "syncing_result",
    "retrying",
    "awaiting_reconciliation",
}
RESUMABLE_RUN_STATUSES = {"running", "failed", "interrupted"}
RESUMABLE_ACTION_STATUSES = {"pending", "running", "failed", "blocked"}
TERMINAL_RUN_STATUSES = {"completed", "failed", "cancelled", "interrupted"}
# Browsers throttle background-tab timers to about once per minute, so the
# lease must outlive several missed 15s heartbeats (issue #730).
WORKFLOW_RUN_LEASE_SECONDS = 180
ACTIVE_TASK_STATUSES = {"pending", "starting", "submitting", "queued", "running"}
TERMINAL_TASK_STATUSES = {"completed", "failed", "cancelled"}
# Mirrors the canvas runner's WORKFLOW_ACTION_MAX_RETRIES (canvasChatCommands.ts).
WORKFLOW_ACTION_MAX_RETRIES = 2
GENERATION_ACTIONS = set(GENERATION_ACTION_TYPES)
NON_RETRYABLE_ERROR_MARKERS = {
    "invalid token",
    "model_not_found",
    "sensitivecontent",
    "privacyinformation",
    "audio_url is required",
    "quota has been exhausted",
}
RETRYABLE_ERROR_MARKERS = {
    "timed out",
    "timeout",
    "超时",
    "econnreset",
    "connection reset",
    "bad_response_body",
}
# A failed/cancelled Recipe operation never reopens: its credit reservation is
# settled. Resubmitting the same attempt can only 409, so the runner stops and
# the node must be rerun, which admits a new attempt and operation.
RECIPE_ATTEMPT_ENDED_MARKER = "recipe attempt ended"
RECIPE_ATTEMPT_ENDED_STATUSES = frozenset({"failed", "cancelled"})
REQUEST_ID_RE = re.compile(
    r"(?:request[_\s-]*id\s*[=:]\s*|request\s+id\s*:\s*)" r"([a-zA-Z0-9._:-]+)",
    re.IGNORECASE,
)
WORKFLOW_RUN_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS workflow_runs (
    run_id              TEXT PRIMARY KEY,
    schema_version      TEXT NOT NULL,
    project_id          TEXT NOT NULL,
    canvas_id           TEXT NOT NULL,
    status              TEXT NOT NULL,
    resumable           INTEGER NOT NULL DEFAULT 1,
    actor_id             TEXT,
    runner_id            TEXT,
    lease_expires_at     TEXT,
    idempotency_key      TEXT,
    metadata_json        TEXT NOT NULL DEFAULT '{}',
    created_at           TEXT NOT NULL,
    started_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL,
    completed_at         TEXT
);
CREATE INDEX IF NOT EXISTS idx_workflow_runs_active_project
ON workflow_runs(project_id) WHERE status = 'running';
CREATE INDEX IF NOT EXISTS idx_workflow_runs_canvas_created
ON workflow_runs(canvas_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_workflow_runs_canvas_status
ON workflow_runs(canvas_id, status, updated_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_workflow_runs_canvas_idempotency
ON workflow_runs(canvas_id, idempotency_key)
WHERE idempotency_key IS NOT NULL AND idempotency_key <> '';


-- The migration cursor and its queued rows commit together. Per-run revisions
-- fence retirement against concurrent worker or browser updates.
CREATE TABLE IF NOT EXISTS workflow_recovery_queue (
    run_id TEXT PRIMARY KEY REFERENCES workflow_runs(run_id) ON DELETE CASCADE,
    revision INTEGER NOT NULL DEFAULT 1,
    next_check REAL NOT NULL DEFAULT 0,
    ready_since REAL,
    claim TEXT,
    checked_revision INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS workflow_recovery_manual_review (
    run_id TEXT PRIMARY KEY REFERENCES workflow_runs(run_id) ON DELETE CASCADE,
    project_id TEXT NOT NULL, canvas_id TEXT NOT NULL, actor_id TEXT NOT NULL,
    reason TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS workflow_recovery_ready (
    run_id TEXT NOT NULL REFERENCES workflow_runs(run_id) ON DELETE CASCADE,
    obligation TEXT NOT NULL, ready_since REAL NOT NULL,
    PRIMARY KEY(run_id, obligation)
);
CREATE INDEX IF NOT EXISTS idx_workflow_recovery_due ON workflow_recovery_queue(next_check);
CREATE TABLE IF NOT EXISTS workflow_recovery_migration (
    id INTEGER PRIMARY KEY CHECK(id = 1), after_rowid INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS workflow_run_actions (
    run_id              TEXT NOT NULL,
    node_id             TEXT NOT NULL,
    action              TEXT NOT NULL,
    sequence_no         INTEGER NOT NULL,
    status              TEXT NOT NULL,
    phase               TEXT,
    updated_at           TEXT,
    error               TEXT,
    error_category      TEXT,
    retryable           INTEGER,
    error_request_id    TEXT,
    failure_signal      TEXT,
    error_fingerprint   TEXT,
    user_error           TEXT,
    task_key             TEXT,
    task_type            TEXT,
    job_id               TEXT,
    receipt_task_id      TEXT,
    retry_count          INTEGER NOT NULL DEFAULT 0,
    artifact_status      TEXT,
    recipe_id            TEXT,
    recipe_version       TEXT,
    generation_attempt_id TEXT,
    product_operation_id TEXT,
    media_request_fingerprint TEXT,
    media_claimed_at REAL,
    media_claim_retry_count INTEGER,
    PRIMARY KEY (run_id, node_id, action),
    FOREIGN KEY (run_id) REFERENCES workflow_runs(run_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_workflow_run_actions_task_key
ON workflow_run_actions(task_key);
CREATE INDEX IF NOT EXISTS idx_workflow_run_actions_status
ON workflow_run_actions(run_id, status, sequence_no);
"""
_SCHEMA_READY_PATHS: set[Path] = set()
_SCHEMA_READY_LOCK = threading.Lock()


class WorkflowRunLeaseConflict(RuntimeError):
    """Raised when another live runner owns the canvas workflow lease."""


class WorkflowRunOwnerConflict(WorkflowRunLeaseConflict):
    """Raised when an executor tries to drive another executor's run."""


class WorkflowRunIdempotencyConflict(RuntimeError):
    """Raised when an idempotency key is reused for a different workflow."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _timestamp(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def _parse_timestamp(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def _lease_expires_at(now: datetime) -> str:
    return _timestamp(now + timedelta(seconds=WORKFLOW_RUN_LEASE_SECONDS))


def recipe_attempt_ended_message(status: str) -> str:
    return f"{RECIPE_ATTEMPT_ENDED_MARKER} ({status}); rerun the node to start a new attempt"


def classify_workflow_error(error: str | None) -> tuple[str, bool]:
    normalized = str(error or "").strip().lower()
    if not normalized:
        return "unknown", False
    if normalized.startswith("generation_input_missing["):
        return "input_missing", False
    if RECIPE_ATTEMPT_ENDED_MARKER in normalized:
        return "attempt_ended", False
    if (
        "invalidparameter" in normalized
        or "invalid parameter" in normalized
        or "parameter `content`" in normalized
        or "parameter video total duration" in normalized
    ):
        return "invalid_request", False
    status_match = re.search(
        r"(?:\bhttp(?:/\d(?:\.\d)?)?\s*|\bstatus(?:[_ ]code)?\s*[:=]?\s*|^)([45]\d{2})\b",
        normalized,
    )
    status_code = int(status_match.group(1)) if status_match else None
    if status_code in {401, 403} or any(
        marker in normalized for marker in NON_RETRYABLE_ERROR_MARKERS
    ):
        if "sensitivecontent" in normalized or "privacyinformation" in normalized:
            return "content_policy", False
        if "model_not_found" in normalized:
            return "model_unavailable", False
        if "quota has been exhausted" in normalized:
            return "quota_exhausted", False
        if "audio_url is required" in normalized:
            return "invalid_request", False
        return "authentication", False
    if status_code in {408, 429, 502, 503, 504} or any(
        marker in normalized for marker in RETRYABLE_ERROR_MARKERS
    ):
        return "transient_upstream", True
    if "产物" in normalized and ("不存在" in normalized or "缺失" in normalized):
        return "artifact_missing", False
    return "execution", False


def workflow_error_diagnostics(
    error: str | None, signal: dict[str, Any] | None = None
) -> dict[str, Any]:
    raw_error = str(error or "").strip()
    category, retryable = classify_workflow_error(raw_error)
    request_match = REQUEST_ID_RE.search(raw_error)
    request_id = request_match.group(1).rstrip(")}],;") if request_match else None
    normalized_message = re.sub(r"\s+", " ", raw_error).strip().lower()
    transient_message = "上游模型服务暂时不可用，系统可稍后重试。"
    if category == "input_missing":
        user_message = "节点缺少生成所需的输入：" + raw_error.partition("]:")[2].strip()[:500]
    elif category == "authentication":
        user_message = "模型服务认证失败，请检查渠道地址和密钥后重试。"
    elif category == "model_unavailable":
        user_message = "当前渠道没有可用的目标模型，请更换模型或配置渠道。"
    elif category == "quota_exhausted":
        user_message = "当前模型渠道额度已用尽，请补充额度或切换渠道。"
    elif category == "content_policy":
        if "outputvideosensitivecontentdetected" in normalized_message:
            user_message = (
                "内容安全审核未通过（输出视频）：模型拒绝了本次生成结果，"
                "请调整敏感情节或画面描述后重试。"
            )
        elif "outputimagesensitivecontentdetected" in normalized_message:
            user_message = (
                "内容安全审核未通过（输出图片）：模型拒绝了本次生成结果，"
                "请调整敏感内容描述后重试。"
            )
        elif "inputimagesensitivecontentdetected" in normalized_message:
            user_message = (
                "内容安全审核未通过（输入图片）：如包含已获授权的真人，"
                "请开启真人素材审核后重试。"
            )
        else:
            user_message = (
                "内容安全审核未通过：模型拒绝了本次生成请求，"
                "请调整提示词或更换素材后重试。"
            )
    elif category == "invalid_request":
        if "video total duration" in normalized_message:
            user_message = "输入视频总时长超过当前模型限制，请缩短素材或拆分生成。"
        elif "audio_url is required" in normalized_message:
            user_message = (
                "当前音频模型需要参考音频，请上传样音或切换为无需样音的模型。"
            )
        else:
            user_message = "生成参数不符合当前模型要求，请调整节点参数后重试。"
    elif category == "artifact_missing":
        user_message = "任务已结束但没有找到有效产物，请重新生成该节点。"
    elif category == "attempt_ended":
        user_message = "本次节点执行已结束，无法继续提交，请重新运行该节点。"
    elif category == "transient_upstream":
        user_message = transient_message
    elif category == "unknown":
        user_message = "生成任务失败，但没有返回具体错误。"
    else:
        user_message = "节点生成失败，原因未知。"
    signal = sanitize_failure_signal(signal)
    kind = signal.get("failure_kind")
    upstream_status = signal.get("upstream_status")
    generic = category in {"execution", "unknown"}
    accepts_status = generic or category in {"authentication", "transient_upstream"}
    if generic and kind == CONFIGURATION:
        category, retryable = CONFIGURATION, False
        user_message = (
            "服务端配置或部署问题导致生成失败，不是节点输入的问题；"
            "重试或修改画布都无法解决，需要管理员或部署方处理。"
        )
    elif generic and kind == SERVER_FAULT:
        category, retryable = SERVER_FAULT, False
        user_message = "服务端处理本次生成时发生内部错误；可稍后重试，持续出现请联系管理员或部署方。"
    elif accepts_status and upstream_status is not None:
        if upstream_status in {408, 429} or upstream_status >= 500:
            category, retryable = "transient_upstream", True
            user_message = transient_message
        else:
            category, retryable = "upstream_rejected", False
            user_message = f"上游服务拒绝了本次请求（HTTP {upstream_status}）。"
    fingerprint = (
        f"request:{request_id.lower()}"
        if request_id
        else f"{category}:{normalized_message[:500]}"
    )
    return {
        "error_category": category,
        "retryable": retryable,
        "error_request_id": request_id,
        "error_fingerprint": fingerprint,
        "user_error": user_message,
    }


def _artifact_values(value: Any, *, key: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(value, dict):
        for child_key, child in value.items():
            yield from _artifact_values(child, key=str(child_key))
    elif isinstance(value, list):
        for child in value:
            yield from _artifact_values(child, key=key)
    elif isinstance(value, str):
        key = key.lower()
        if key in {"url", "path", "content", "text"} or key.endswith(("_url", "_path")):
            if candidate := value.strip():
                yield key, candidate


def _is_output_artifact_key(key: str) -> bool:
    lowered = key.lower()
    if any(marker in lowered for marker in ("input", "source", "reference", "prompt")):
        return False
    return (
        lowered in {"url", "path"}
        or lowered.startswith(("output_", "result_"))
        or lowered.endswith(("_url", "_path"))
    )


@dataclass(frozen=True)
class HistoryArtifactProof:
    text_present: bool
    media_status: str
    media_error: str | None


def history_artifact_proof(result: Any, project_dir: Path) -> HistoryArtifactProof:
    """Summarize the actual artifact markers without retaining the original result."""
    text_present = False
    media_valid = False
    first_missing = None
    unreadable = False
    for key, value in _artifact_values(result if isinstance(result, dict) else {}):
        if key in {"content", "text"}:
            text_present = True
        if media_valid or not _is_output_artifact_key(key):
            continue
        if value[:8].lower().startswith(("http://", "https://", "blob:", "data:", "/static/", "/api/")):
            media_valid = True
            continue
        try:
            info = (project_dir / value).stat()
        except (FileNotFoundError, NotADirectoryError):
            info = None
        except (OSError, ValueError):
            # Unreadable and malformed paths provide no proof; later candidates still can.
            unreadable = True
            continue
        if info and stat.S_ISREG(info.st_mode) and info.st_size > 0:
            media_valid = True
        elif first_missing is None:
            first_missing = value[:500]
    if media_valid:
        return HistoryArtifactProof(text_present, "valid", None)
    if first_missing is not None and not unreadable:
        return HistoryArtifactProof(text_present, "missing", f"任务完成但产物文件不存在：{first_missing}")
    return HistoryArtifactProof(text_present, "unverified", "任务已结束但没有可核验的持久化产物。")


def _validate_action_artifact(
    *,
    action: str,
    task_result: dict[str, Any] | None,
    history_record: dict[str, Any] | None,
    project_dir: Path,
) -> tuple[str, str | None]:
    if action not in GENERATION_ACTIONS:
        return "not_required", None
    record = history_record if isinstance(history_record, dict) else {}
    history = record.get("artifact_proof")
    if action in {"generate_text", "generate_story_script"}:
        if isinstance(history, HistoryArtifactProof) and history.text_present:
            return "valid", None
        for result in (task_result, record.get("result")):
            if isinstance(result, dict) and any(
                key in {"text", "content"} for key, _ in _artifact_values(result)
            ):
                return "valid", None
    task = history_artifact_proof(task_result, project_dir)
    if task.media_status == "valid":
        return "valid", None
    if not isinstance(history, HistoryArtifactProof):
        history = history_artifact_proof(record.get("result"), project_dir)
    if history.media_status == "valid":
        return "valid", None
    failure = task if task.media_status == "missing" else history
    return failure.media_status, failure.media_error


def workflow_runs_db_path(project_dir: Path) -> Path:
    return Path(project_dir) / "data.db"


def _configure_existing_connection(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")


@contextmanager
def _connect(project_dir: Path):
    db_path = workflow_runs_db_path(project_dir).resolve()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    if db_path not in _SCHEMA_READY_PATHS:
        with _SCHEMA_READY_LOCK:
            if db_path not in _SCHEMA_READY_PATHS:
                configure_sqlite_connection(conn)
                conn.executescript(WORKFLOW_RUN_SCHEMA_SQL)
                queue_columns = {row[1] for row in conn.execute("PRAGMA table_info(workflow_recovery_queue)")}
                if "claim" not in queue_columns:
                    conn.execute("ALTER TABLE workflow_recovery_queue ADD COLUMN claim TEXT")
                if "checked_revision" not in queue_columns:
                    conn.execute("ALTER TABLE workflow_recovery_queue ADD COLUMN checked_revision INTEGER NOT NULL DEFAULT 0")
                columns = {
                    str(row[1])
                    for row in conn.execute("PRAGMA table_info(workflow_run_actions)")
                }
                for column in (
                    "recipe_id",
                    "recipe_version",
                    "generation_attempt_id",
                    "product_operation_id",
                    "media_request_fingerprint",
                    "media_claimed_at",
                    "media_claim_retry_count",
                    "failure_signal",
                    "receipt_task_id",
                ):
                    if column not in columns:
                        column_type = {
                            "media_claimed_at": "REAL",
                            "media_claim_retry_count": "INTEGER",
                        }.get(column, "TEXT")
                        conn.execute(
                            f"ALTER TABLE workflow_run_actions ADD COLUMN {column} "
                            + column_type
                        )
                conn.commit()
                _SCHEMA_READY_PATHS.add(db_path)
            else:
                _configure_existing_connection(conn)
    else:
        _configure_existing_connection(conn)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def _read_connection(project_dir: Path):
    """Observe a consistent snapshot without creating or migrating a project's database."""
    path = workflow_runs_db_path(project_dir)
    if not path.is_file():
        yield None
        return
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        present = conn.execute("SELECT 1 FROM sqlite_master WHERE name='workflow_runs'").fetchone()
        yield conn if present else None


def _validate_scope(canvas_id: str, run_id: str | None = None) -> None:
    if not CANVAS_ID_RE.match(canvas_id):
        raise ValueError(f"invalid canvas_id: {canvas_id!r}")
    if run_id is not None and not RUN_ID_RE.match(run_id):
        raise ValueError(f"invalid run_id: {run_id!r}")


def _decode_metadata(value: Any) -> dict[str, Any]:
    try:
        decoded = json.loads(str(value or "{}"))
    except json.JSONDecodeError:
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _action_from_row(row: sqlite3.Row) -> dict[str, Any]:
    optional = dict(row)  # A read may precede the first post-upgrade writer.
    action: dict[str, Any] = {
        "node_id": row["node_id"],
        "action": row["action"],
        "status": row["status"],
        "phase": row["phase"],
        "updated_at": row["updated_at"],
        "error": row["error"],
        "task_key": row["task_key"],
        "task_type": row["task_type"],
        "job_id": row["job_id"],
        "retry_count": int(row["retry_count"] or 0),
        "recipe_id": optional.get("recipe_id"),
        "recipe_version": optional.get("recipe_version"),
        "generation_attempt_id": optional.get("generation_attempt_id"),
        "product_operation_id": optional.get("product_operation_id"),
        "media_request_fingerprint": optional.get("media_request_fingerprint"),
        "media_claimed_at": optional.get("media_claimed_at"),
    }
    for field in (
        "error_category",
        "error_request_id",
        "error_fingerprint",
        "user_error",
        "artifact_status",
        "receipt_task_id",
    ):
        if optional.get(field) is not None:
            action[field] = optional[field]
    if row["retryable"] is not None:
        action["retryable"] = bool(row["retryable"])
    if signal := _decode_metadata(optional.get("failure_signal")):
        action["failure_signal"] = signal
    return action


def _read_run(
    conn: sqlite3.Connection,
    *,
    canvas_id: str,
    run_id: str,
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM workflow_runs WHERE canvas_id = ? AND run_id = ?",
        (canvas_id, run_id),
    ).fetchone()
    if row is None:
        return None
    action_rows = conn.execute(
        """
        SELECT * FROM workflow_run_actions
        WHERE run_id = ?
        ORDER BY sequence_no ASC
        """,
        (run_id,),
    ).fetchall()
    return _run_from_rows(row, action_rows)


def _run_from_rows(row: sqlite3.Row, action_rows: list[sqlite3.Row]) -> dict[str, Any]:
    metadata = _decode_metadata(row["metadata_json"])
    return {
        "schema_version": row["schema_version"],
        "run_id": row["run_id"],
        "project_id": row["project_id"],
        "canvas_id": row["canvas_id"],
        "status": row["status"],
        "owner_kind": metadata.get("owner_kind", "browser_legacy"),
        "resumable": bool(row["resumable"]),
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "updated_at": row["updated_at"],
        "completed_at": row["completed_at"],
        "actor_id": row["actor_id"],
        "runner_id": row["runner_id"],
        "lease_expires_at": row["lease_expires_at"],
        "actions": [_action_from_row(action_row) for action_row in action_rows],
        "metadata": metadata,
    }


def _write_run(conn: sqlite3.Connection, payload: dict[str, Any]) -> None:
    metadata = payload.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    idempotency_key = str(metadata.get("idempotency_key") or "").strip() or None
    conn.execute(
        """
        INSERT INTO workflow_runs (
            run_id, schema_version, project_id, canvas_id, status, resumable,
            actor_id, runner_id, lease_expires_at, idempotency_key, metadata_json,
            created_at, started_at, updated_at, completed_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(run_id) DO UPDATE SET
            status = excluded.status,
            resumable = excluded.resumable,
            actor_id = excluded.actor_id,
            runner_id = excluded.runner_id,
            lease_expires_at = excluded.lease_expires_at,
            idempotency_key = excluded.idempotency_key,
            metadata_json = excluded.metadata_json,
            updated_at = excluded.updated_at,
            completed_at = excluded.completed_at
        """,
        (
            payload["run_id"],
            payload["schema_version"],
            payload["project_id"],
            payload["canvas_id"],
            payload["status"],
            int(bool(payload.get("resumable"))),
            payload.get("actor_id"),
            payload.get("runner_id"),
            payload.get("lease_expires_at"),
            idempotency_key,
            json.dumps(metadata, ensure_ascii=False, separators=(",", ":")),
            payload["created_at"],
            payload["started_at"],
            payload["updated_at"],
            payload.get("completed_at"),
        ),
    )
    conn.execute(
        "INSERT INTO workflow_recovery_queue(run_id) VALUES (?) "
        "ON CONFLICT(run_id) DO UPDATE SET revision = revision + 1",
        (payload["run_id"],),
    )
    for sequence_no, item in enumerate(payload.get("actions") or []):
        conn.execute(
            """
            INSERT INTO workflow_run_actions (
                run_id, node_id, action, sequence_no, status, phase, updated_at,
                error, error_category, retryable, error_request_id,
                error_fingerprint, user_error, task_key, task_type, job_id,
                retry_count, artifact_status, recipe_id, recipe_version,
                generation_attempt_id, product_operation_id,
                media_request_fingerprint, media_claimed_at, failure_signal, receipt_task_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id, node_id, action) DO UPDATE SET
                sequence_no = excluded.sequence_no,
                status = excluded.status,
                phase = excluded.phase,
                updated_at = excluded.updated_at,
                error = excluded.error,
                error_category = excluded.error_category,
                retryable = excluded.retryable,
                error_request_id = excluded.error_request_id,
                error_fingerprint = excluded.error_fingerprint,
                user_error = excluded.user_error,
                failure_signal = excluded.failure_signal,
                receipt_task_id = excluded.receipt_task_id,
                task_key = excluded.task_key,
                task_type = excluded.task_type,
                job_id = excluded.job_id,
                retry_count = excluded.retry_count,
                artifact_status = excluded.artifact_status
                ,recipe_id = excluded.recipe_id
                ,recipe_version = excluded.recipe_version
                ,generation_attempt_id = excluded.generation_attempt_id
                ,product_operation_id = excluded.product_operation_id
                ,media_request_fingerprint = excluded.media_request_fingerprint
                ,media_claimed_at = excluded.media_claimed_at
            """,
            (
                payload["run_id"],
                item["node_id"],
                item["action"],
                sequence_no,
                item["status"],
                item.get("phase"),
                item.get("updated_at"),
                item.get("error"),
                item.get("error_category"),
                (
                    int(bool(item["retryable"]))
                    if item.get("retryable") is not None
                    else None
                ),
                item.get("error_request_id"),
                item.get("error_fingerprint"),
                item.get("user_error"),
                item.get("task_key"),
                item.get("task_type"),
                item.get("job_id"),
                int(item.get("retry_count") or 0),
                item.get("artifact_status"),
                item.get("recipe_id"),
                item.get("recipe_version"),
                item.get("generation_attempt_id"),
                item.get("product_operation_id"),
                item.get("media_request_fingerprint"),
                item.get("media_claimed_at"),
                (
                    json.dumps(signal, separators=(",", ":"))
                    if item["status"] == "failed" and (signal := item.get("failure_signal"))
                    else None
                ),
                item.get("receipt_task_id"),
            ),
        )


def _list_runs_in_transaction(
    conn: sqlite3.Connection,
    *,
    canvas_id: str | None = None,
    run_id: str | None = None,
    statuses: set[str] | None = None,
    limit: int = 0,
) -> list[dict[str, Any]]:
    parameters: list[Any] = []
    where = "1 = 1"
    if canvas_id is not None:
        where += " AND canvas_id = ?"
        parameters.append(canvas_id)
    if run_id is not None:
        where += " AND run_id = ?"
        parameters.append(run_id)
    if statuses:
        placeholders = ",".join("?" for _ in statuses)
        where += f" AND status IN ({placeholders})"
        parameters.extend(sorted(statuses))
    sql = f"SELECT * FROM workflow_runs WHERE {where} ORDER BY created_at DESC"
    if limit > 0:
        sql += " LIMIT ?"
        parameters.append(limit)
    rows = conn.execute(sql, parameters).fetchall()
    actions_by_run: dict[str, list[sqlite3.Row]] = {}
    for offset in range(0, len(rows), 200):
        run_ids = [row["run_id"] for row in rows[offset : offset + 200]]
        placeholders = ",".join("?" for _ in run_ids)
        for action in conn.execute(
            "SELECT * FROM workflow_run_actions "
            f"WHERE run_id IN ({placeholders}) ORDER BY run_id, sequence_no ASC",
            run_ids,
        ):
            actions_by_run.setdefault(action["run_id"], []).append(action)
    return [_run_from_rows(row, actions_by_run.get(row["run_id"], [])) for row in rows]


def _normalize_actions(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in actions:
        if not isinstance(item, dict):
            raise ValueError("each workflow action must be an object")
        node_id = str(item.get("node_id") or "").strip()
        action = str(item.get("action") or "").strip()
        if not node_id or not action:
            raise ValueError("each workflow action requires node_id and action")
        recipe_id = str(item.get("recipe_id") or "").strip()
        key = (node_id, action)
        if key in seen:
            continue
        seen.add(key)
        normalized.append(
            {
                "node_id": node_id,
                "action": action,
                "status": "pending",
                "phase": "waiting_dependencies",
                "updated_at": None,
                "error": None,
                "task_key": None,
                "task_type": None,
                "job_id": None,
                "retry_count": 0,
                "recipe_id": recipe_id or None,
                "recipe_version": str(item.get("recipe_version") or "").strip() or None,
                "generation_attempt_id": (
                    str(item.get("generation_attempt_id") or "").strip() or None
                ),
                "product_operation_id": None,
            }
        )
    if not normalized:
        raise ValueError("workflow run requires at least one action")
    return normalized


def _workflow_request_fingerprint(
    *, project_id: str, canvas_id: str, actions: list[dict[str, Any]]
) -> str:
    identity = {
        "project_id": project_id,
        "canvas_id": canvas_id,
        "actions": [
            {
                "node_id": item.get("node_id"),
                "action": item.get("action"),
                "recipe_id": item.get("recipe_id"),
                "recipe_version": item.get("recipe_version"),
                "generation_attempt_id": item.get("generation_attempt_id"),
            }
            for item in actions
        ],
    }
    encoded = json.dumps(
        identity, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def bind_workflow_action_product_operation(
    *,
    project_dir: Path,
    canvas_id: str,
    run_id: str,
    node_id: str,
    action: str,
    operation_id: str,
) -> dict[str, Any]:
    _validate_scope(canvas_id, run_id)
    with _connect(project_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = conn.execute(
            """
            SELECT product_operation_id FROM workflow_run_actions
             WHERE run_id = ? AND node_id = ? AND action = ?
            """,
            (run_id, node_id, action),
        ).fetchone()
        if current is None:
            raise ValueError("workflow action not found")
        existing = str(current["product_operation_id"] or "")
        if existing and existing != operation_id:
            raise ValueError("workflow action is bound to another product operation")
        conn.execute(
            """
            UPDATE workflow_run_actions SET product_operation_id = ?
             WHERE run_id = ? AND node_id = ? AND action = ?
            """,
            (operation_id, run_id, node_id, action),
        )
        payload = _read_run(conn, canvas_id=canvas_id, run_id=run_id)
    if payload is None:
        raise ValueError("workflow run not found")
    return payload


def claim_workflow_media_action(
    *,
    project_dir: Path,
    project_id: str,
    canvas_id: str,
    node_id: str,
    operation_id: str,
    attempt_id: str,
    task_type: str,
    fingerprint: str,
    run_id: str = "",
) -> dict[str, Any]:
    """Atomically admit one media request for a Recipe or server-owned action."""
    from novelvideo.freezone.agent_product_operations import (
        PENDING_STATUSES,
        is_direct_voice_recipe_action,
        is_recipe_compile_receipt,
    )
    from novelvideo.task_state import project_task_state_key

    if task_type not in _WORKFLOW_MEDIA_ACTIONS or len(fingerprint) != 64:
        raise ValueError("invalid workflow media claim")
    with _connect(project_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        operation = None
        metadata = {}
        if operation_id:
            operation = conn.execute(
                "SELECT * FROM freezone_agent_product_operations WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
            if operation is None:
                raise ValueError(
                    "workflow media link does not match admitted Recipe attempt"
                )
            metadata = _decode_metadata(operation["metadata_json"])
            run_id = str(metadata.get("workflow_run_id") or "")
        elif not run_id or not attempt_id:
            raise ValueError("invalid server workflow media link")
        _validate_scope(canvas_id, run_id)
        run = conn.execute(
            "SELECT * FROM workflow_runs WHERE run_id = ? AND project_id = ? AND canvas_id = ?",
            (run_id, project_id, canvas_id),
        ).fetchone()
        action = conn.execute(
            """SELECT * FROM workflow_run_actions
               WHERE run_id = ? AND node_id = ? AND COALESCE(product_operation_id, '') = ?
                 AND generation_attempt_id = ?""",
            (run_id, node_id, operation_id, attempt_id),
        ).fetchone()
        if (
            run is None
            or action is None
            or action["action"] not in _WORKFLOW_MEDIA_ACTIONS[task_type]
            or (
                not operation_id
                and _decode_metadata(run["metadata_json"]).get("owner_kind") != "server"
            )
            or (operation is not None and (
                operation["product_kind"] != "recipe_result"
                or operation["project_id"] != project_id
                or operation["canvas_id"] != canvas_id
                or operation["artifact_id"] != node_id
                or metadata.get("generation_attempt_id") != attempt_id
                or metadata.get("node_id") != node_id
            ))
        ):
            message = (
                "workflow media link does not match admitted Recipe attempt" if operation_id
                else "server workflow media link does not match admitted action"
            )
            raise ValueError(message)
        if operation is not None and operation["status"] in RECIPE_ATTEMPT_ENDED_STATUSES:
            raise ValueError(recipe_attempt_ended_message(operation["status"]))
        existing = str(action["media_request_fingerprint"] or "")
        if run["status"] != "running" and (not operation_id or not existing):
            raise ValueError(
                f"workflow run is {run['status']}; continue the workflow to submit media"
            )
        if existing:
            if existing != fingerprint or action["task_type"] not in (None, task_type):
                raise ValueError(
                    "workflow media attempt already claimed by another request"
                )
            if operation is not None:
                result_ref = _decode_metadata(operation["result_ref_json"])
                if (
                    operation["status"] == "delivered"
                    and not is_recipe_compile_receipt("recipe_result", operation_id, result_ref)
                    and (
                        result_ref.get("kind") != "recipe_result"
                        or result_ref.get("id") != action["job_id"]
                        or result_ref.get("workflow_run_id") != run_id
                        or result_ref.get("node_id") != node_id
                    )
                ):
                    raise ValueError("delivered Recipe result belongs to another media task")
            return {
                "job_id": action["job_id"],
                "claimed_at": action["media_claimed_at"],
                "created": False,
                "run_id": run_id,
            }
        if operation is not None:
            receipt = _decode_metadata(operation["result_ref_json"])
            evidence = _decode_metadata(operation["model_evidence_json"])
            compiled = is_recipe_compile_receipt("recipe_result", operation_id, receipt)
            modeled = (
                operation["status"] in PENDING_STATUSES
                and evidence.get("source") == "server_recipe_compiler"
                and evidence.get("compile_mode") == "model"
                and bool(evidence.get("model_call_id"))
                and bool(evidence.get("executed_at"))
            )
            direct_voice = (
                operation["status"] in PENDING_STATUSES
                and is_direct_voice_recipe_action(
                    recipe_id=str(action["recipe_id"] or ""),
                    action=str(action["action"] or ""),
                    task_type=task_type,
                )
                and metadata.get("recipe_id") == action["recipe_id"]
                and metadata.get("recipe_version") == action["recipe_version"]
            )
        if action["status"] not in {"pending", "running"}:
            raise ValueError(
                f"workflow action is {action['status']} and cannot submit media"
            )
        if operation is not None and not (
            compiled and operation["status"] == "delivered" or modeled or direct_voice
        ):
            raise ValueError("Recipe compilation is not ready for media submission")
        job_id = uuid.uuid4().hex[:16]
        task_key = project_task_state_key(task_type, project_id, 0, scope=job_id)
        claimed_at = time.time()
        conn.execute(
            """UPDATE workflow_run_actions
               SET media_request_fingerprint = ?, media_claimed_at = ?,
                   job_id = ?, task_type = ?, task_key = ?,
                   media_claim_retry_count = retry_count
               WHERE run_id = ? AND node_id = ? AND action = ?""",
            (
                fingerprint,
                claimed_at,
                job_id,
                task_type,
                task_key,
                run_id,
                node_id,
                action["action"],
            ),
        )
        return {
            "job_id": job_id,
            "claimed_at": claimed_at,
            "created": True,
            "run_id": run_id,
        }


def bind_workflow_media_task(
    *,
    project_dir: Path,
    run_id: str,
    node_id: str,
    operation_id: str,
    job_id: str,
    task_type: str,
    task_key: str,
    receipt_task_id: str | None = None,
) -> None:
    with _connect(project_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = conn.execute(
            """SELECT task_key, receipt_task_id FROM workflow_run_actions
               WHERE run_id = ? AND node_id = ? AND COALESCE(product_operation_id, '') = ?
                 AND media_request_fingerprint IS NOT NULL AND job_id = ?
                 AND task_type = ?
                 AND (? <> '' OR EXISTS (
                     SELECT 1 FROM workflow_runs r
                     WHERE r.run_id = workflow_run_actions.run_id
                       AND json_extract(r.metadata_json, '$.owner_kind') = 'server'
                 ))""",
            (run_id, node_id, operation_id, job_id, task_type, operation_id),
        ).fetchone()
        if (current is None or current["task_key"] not in (None, task_key)
                or (receipt_task_id and current["receipt_task_id"] not in (None, receipt_task_id))):
            raise ValueError("workflow media task claim changed")
        conn.execute(
            """UPDATE workflow_run_actions
               SET task_key = ?, receipt_task_id = COALESCE(receipt_task_id, ?)
               WHERE run_id = ? AND node_id = ? AND COALESCE(product_operation_id, '') = ?
                 AND job_id = ? AND task_type = ?""",
            (task_key, receipt_task_id, run_id, node_id, operation_id, job_id, task_type),
        )


def renew_workflow_media_claim(
    *,
    project_dir: Path,
    run_id: str,
    node_id: str,
    operation_id: str,
    job_id: str,
    claimed_at: float,
) -> bool:
    """Give one caller ownership of a stale claim whose task was never reserved."""
    with _connect(project_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        updated = conn.execute(
            """UPDATE workflow_run_actions SET media_claimed_at = ?, receipt_task_id = NULL
               WHERE run_id = ? AND node_id = ? AND COALESCE(product_operation_id, '') = ?
                 AND job_id = ? AND media_claimed_at = ?
                 AND status IN ('pending', 'running')
                 AND EXISTS (
                     SELECT 1 FROM workflow_runs
                      WHERE workflow_runs.run_id = workflow_run_actions.run_id
                        AND workflow_runs.status = 'running'
                        AND (? <> '' OR json_extract(
                            workflow_runs.metadata_json, '$.owner_kind'
                        ) = 'server')
                 )""",
            (time.time(), run_id, node_id, operation_id, job_id, claimed_at, operation_id),
        )
        return updated.rowcount == 1


def reclaim_failed_workflow_media_action(
    *,
    project_dir: Path,
    project_id: str,
    canvas_id: str,
    run_id: str,
    node_id: str,
    operation_id: str,
    attempt_id: str,
    task_type: str,
    fingerprint: str,
    failed_job_id: str,
) -> dict[str, Any] | None:
    """Move a claim off a failed media task for the runner's next retry.

    The same request (fingerprint) may be resubmitted once per recorded
    workflow retry after its bound task failed; every other replay keeps
    returning the original task. Returns ``None`` when not eligible.
    """
    from novelvideo.task_state import project_task_state_key

    with _connect(project_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        action = conn.execute(
            """SELECT a.* FROM workflow_run_actions AS a
                 JOIN workflow_runs AS r ON r.run_id = a.run_id
               WHERE a.run_id = ? AND a.node_id = ? AND COALESCE(a.product_operation_id, '') = ?
                 AND a.generation_attempt_id = ? AND r.project_id = ?
                 AND r.canvas_id = ? AND r.status = 'running'
                 AND (? <> '' OR json_extract(r.metadata_json, '$.owner_kind') = 'server')""",
            (run_id, node_id, operation_id, attempt_id, project_id, canvas_id, operation_id),
        ).fetchone()
        if (
            action is None
            or action["action"] not in _WORKFLOW_MEDIA_ACTIONS.get(task_type, set())
            or action["status"] not in {"pending", "running"}
            or action["job_id"] != failed_job_id
            or action["task_type"] != task_type
            or action["media_request_fingerprint"] != fingerprint
            or int(action["retry_count"] or 0)
            <= int(action["media_claim_retry_count"] or 0)
        ):
            return None
        job_id = uuid.uuid4().hex[:16]
        claimed_at = time.time()
        conn.execute(
            """UPDATE workflow_run_actions
               SET job_id = ?, task_key = ?, media_claimed_at = ?, receipt_task_id = NULL,
                   media_claim_retry_count = retry_count
               WHERE run_id = ? AND node_id = ? AND action = ?""",
            (
                job_id,
                project_task_state_key(task_type, project_id, 0, scope=job_id),
                claimed_at,
                run_id,
                node_id,
                action["action"],
            ),
        )
        return {
            "job_id": job_id,
            "claimed_at": claimed_at,
            "created": True,
            "run_id": run_id,
        }


def _run_is_active(run: dict, now: datetime) -> bool:
    expires = _parse_timestamp(run.get("lease_expires_at"))
    return run["status"] == "running" and (
        run["owner_kind"] == "server"
        or bool(str(run.get("runner_id") or "").strip() and expires and expires > now)
    )


def active_workflow_run(
    *, project_dir: Path, canvas_id: str, now: datetime | None = None,
) -> dict | None:
    """Return the run that prevents starting another workflow on this canvas."""
    _validate_scope(canvas_id)
    current = now or datetime.now(timezone.utc)
    with _connect(project_dir) as conn:
        return next((run for run in _list_runs_in_transaction(conn, canvas_id=canvas_id)
                     if _run_is_active(run, current)), None)


def create_workflow_run(
    *,
    project_dir: Path,
    project_id: str,
    canvas_id: str,
    actions: list[dict[str, Any]],
    actor_id: str = "",
    metadata: dict[str, Any] | None = None,
    idempotency_key: str = "",
    runner_id: str = "",
    owner_kind: str = "browser_legacy",
    now: datetime | None = None,
) -> dict[str, Any]:
    _validate_scope(canvas_id)
    if owner_kind not in {"server", "browser_legacy"}:
        raise ValueError(f"invalid workflow run owner_kind: {owner_kind!r}")
    checked_idempotency_key = idempotency_key.strip()
    if checked_idempotency_key and not IDEMPOTENCY_KEY_RE.match(
        checked_idempotency_key
    ):
        raise ValueError("invalid workflow run idempotency_key")
    checked_runner_id = runner_id.strip()
    if checked_runner_id and not RUNNER_ID_RE.match(checked_runner_id):
        raise ValueError("invalid workflow run runner_id")
    run_id = f"run_{uuid.uuid4().hex}"
    current = now or datetime.now(timezone.utc)
    timestamp = _timestamp(current)
    normalized_actions = _normalize_actions(actions)
    request_fingerprint = _workflow_request_fingerprint(
        project_id=project_id,
        canvas_id=canvas_id,
        actions=normalized_actions,
    )
    from novelvideo.freezone.workflow_diagnostics import current_request_id

    run_metadata = dict(metadata or {})
    run_metadata.pop("recovery_request_id", None)
    if request_id := current_request_id():
        run_metadata["recovery_request_id"] = request_id
    run_metadata["owner_kind"] = owner_kind
    if owner_kind == "server":
        run_metadata["takeover_count"] = 0
    run_metadata["request_fingerprint"] = request_fingerprint
    if checked_idempotency_key:
        run_metadata["idempotency_key"] = checked_idempotency_key
    payload: dict[str, Any] = {
        "schema_version": "freezone_workflow_run.v1",
        "run_id": run_id,
        "project_id": project_id,
        "canvas_id": canvas_id,
        "status": "running",
        "owner_kind": owner_kind,
        "resumable": True,
        "created_at": timestamp,
        "started_at": timestamp,
        "updated_at": timestamp,
        "completed_at": None,
        "actor_id": actor_id or None,
        "runner_id": checked_runner_id or None,
        "lease_expires_at": _lease_expires_at(current) if checked_runner_id else None,
        "actions": normalized_actions,
        "metadata": run_metadata,
    }
    with _connect(project_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if checked_idempotency_key:
            existing_row = conn.execute(
                """
                SELECT run_id FROM workflow_runs
                WHERE canvas_id = ? AND idempotency_key = ?
                """,
                (canvas_id, checked_idempotency_key),
            ).fetchone()
            if existing_row is not None:
                existing = _read_run(
                    conn,
                    canvas_id=canvas_id,
                    run_id=existing_row["run_id"],
                )
                if existing is not None:
                    existing_metadata = existing.get("metadata")
                    existing_metadata = (
                        existing_metadata if isinstance(existing_metadata, dict) else {}
                    )
                    existing_fingerprint = str(
                        existing_metadata.get("request_fingerprint") or ""
                    )
                    if not existing_fingerprint:
                        existing_fingerprint = _workflow_request_fingerprint(
                            project_id=str(existing.get("project_id") or ""),
                            canvas_id=str(existing.get("canvas_id") or ""),
                            actions=existing.get("actions") or [],
                        )
                    if existing_fingerprint != request_fingerprint:
                        raise WorkflowRunIdempotencyConflict(
                            "workflow run idempotency key reused for a different request"
                        )
                    return existing
        existing_runs = _list_runs_in_transaction(conn, canvas_id=canvas_id)
        if any(_run_is_active(existing, current) for existing in existing_runs):
            raise WorkflowRunLeaseConflict("another workflow runner is active on this canvas")
        for existing in existing_runs:
            if existing.get("status") not in RESUMABLE_RUN_STATUSES:
                continue
            was_leased_running = existing.get("status") == "running" and bool(
                str(existing.get("runner_id") or "").strip()
            )
            existing["status"] = "interrupted" if was_leased_running else "cancelled"
            existing["resumable"] = was_leased_running
            existing["updated_at"] = timestamp
            existing["completed_at"] = timestamp
            existing_metadata = existing.get("metadata")
            existing_metadata = (
                existing_metadata if isinstance(existing_metadata, dict) else {}
            )
            if was_leased_running:
                existing_metadata["interrupt_reason"] = "runner_lease_expired"
            else:
                existing_metadata["superseded_by_run_id"] = run_id
            existing["metadata"] = existing_metadata
            _write_run(conn, existing)
        _write_run(conn, payload)
    count(f"workflow_run.created.owner_kind.{owner_kind}")
    logger.info(
        "workflow_run_created run_id=%s owner_kind=%s actions=%d",
        run_id, owner_kind, len(normalized_actions),
    )
    return payload


def acquire_server_workflow_run(
    *,
    project_dir: Path,
    canvas_id: str,
    run_id: str,
    runner_id: str,
    now: datetime | None = None,
    lease_seconds: int = WORKFLOW_RUN_LEASE_SECONDS,
) -> dict[str, Any] | None:
    """Acquire or renew a server driver's lease, taking over expired drivers."""
    _validate_scope(canvas_id, run_id)
    checked_runner_id = runner_id.strip()
    if not RUNNER_ID_RE.match(checked_runner_id):
        raise ValueError("invalid workflow run runner_id")
    current = now or datetime.now(timezone.utc)
    with _connect(project_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        payload = _read_run(conn, canvas_id=canvas_id, run_id=run_id)
        if payload is None:
            return None
        if payload["owner_kind"] != "server":
            raise WorkflowRunOwnerConflict("workflow run is driven by another executor")
        if payload["status"] in TERMINAL_RUN_STATUSES:
            return {"run": payload, "acquired": False, "took_over": False}
        stored_runner_id = str(payload.get("runner_id") or "").strip()
        lease_expires_at = _parse_timestamp(payload.get("lease_expires_at"))
        if (
            stored_runner_id
            and stored_runner_id != checked_runner_id
            and (lease_expires_at is None or lease_expires_at > current)
        ):
            raise WorkflowRunLeaseConflict(
                "workflow run lease is not owned by this active runner"
            )
        took_over = bool(stored_runner_id and stored_runner_id != checked_runner_id)
        timestamp = _timestamp(current)
        if took_over:
            payload["metadata"]["takeover_count"] += 1
            payload["metadata"]["last_takeover_at"] = timestamp
        payload["runner_id"] = checked_runner_id
        payload["lease_expires_at"] = _timestamp(current + timedelta(seconds=lease_seconds))
        payload["updated_at"] = timestamp
        _write_run(conn, payload)
        return {"run": payload, "acquired": True, "took_over": took_over}


def server_workflow_drive_due(
    run: dict, current: datetime, lease_seconds: int = WORKFLOW_RUN_LEASE_SECONDS,
) -> bool:
    if run["owner_kind"] != "server" or run["status"] != "running":
        return False
    expires = _parse_timestamp(run.get("lease_expires_at"))
    if run.get("runner_id") and (expires is None or expires > current):
        return False
    marked = _parse_timestamp(run["metadata"].get("drive_enqueued_at"))
    return marked is None or current >= marked + timedelta(seconds=lease_seconds)


def mark_server_workflow_drive_enqueued(
    *,
    project_dir: Path,
    canvas_id: str,
    run_id: str,
    now: datetime | None = None,
    lease_seconds: int = WORKFLOW_RUN_LEASE_SECONDS,
) -> int | None:
    """Reserve a drive attempt number used as the drive task scope, once per lease window."""
    _validate_scope(canvas_id, run_id)
    current = now or datetime.now(timezone.utc)
    with _connect(project_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        run = _read_run(conn, canvas_id=canvas_id, run_id=run_id)
        if run is None or not server_workflow_drive_due(run, current, lease_seconds):
            return None
        metadata = run["metadata"]
        attempt = max(
            int(metadata.get("drive_attempt") or 0),
            int(metadata.get("drive_generation") or 0),
        ) + 1
        metadata["drive_attempt"] = attempt
        metadata["drive_enqueued_at"] = _timestamp(current)
        _write_run(conn, run)
        return attempt


def acknowledge_server_workflow_drive(
    *, project_dir: Path, canvas_id: str, run_id: str, attempt: int,
) -> int | None:
    """Count an enqueued drive once, ignoring already acknowledged or older attempts."""
    _validate_scope(canvas_id, run_id)
    with _connect(project_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        run = _read_run(conn, canvas_id=canvas_id, run_id=run_id)
        if run is None or run["owner_kind"] != "server":
            return None
        metadata = run["metadata"]
        if attempt <= int(metadata.get("drive_acknowledged_attempt") or 0):
            return None
        generation = int(metadata.get("drive_generation") or 0) + 1
        metadata["drive_generation"] = generation
        metadata["drive_acknowledged_attempt"] = attempt
        _write_run(conn, run)
        return generation


def record_server_workflow_drive_enqueue_failed(
    *, project_dir: Path, canvas_id: str, run_id: str, attempt: int, error_kind: str,
) -> None:
    """Record the exception class for the current unacknowledged enqueue attempt."""
    _validate_scope(canvas_id, run_id)
    with _connect(project_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        run = _read_run(conn, canvas_id=canvas_id, run_id=run_id)
        if run is None:
            return
        metadata = run["metadata"]
        if (
            metadata.get("drive_attempt") != attempt
            or attempt <= int(metadata.get("drive_acknowledged_attempt") or 0)
        ):
            return
        metadata["drive_enqueue_failures"] = int(metadata.get("drive_enqueue_failures") or 0) + 1
        metadata["drive_last_enqueue_error"] = error_kind
        _write_run(conn, run)


def discover_server_run_page(
    project_dir: Path, *, project_id: str, after_row: int, limit: int,
) -> tuple[list[dict], int]:
    """Bound the number of rows read even for projects with a long terminal history."""
    with _read_connection(project_dir) as conn:
        if conn is None:
            return [], 0
        # Older project databases get their review table on the first write.
        exclude_held = ""
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='workflow_recovery_manual_review'"
        ).fetchone():
            exclude_held = """AND NOT EXISTS (
                SELECT 1 FROM workflow_recovery_manual_review h WHERE h.run_id=workflow_runs.run_id
            )"""
        rows = conn.execute(
            f"""SELECT rowid, run_id, canvas_id, metadata_json
               FROM workflow_runs WHERE project_id=? AND status='running'
               AND rowid > ? {exclude_held} ORDER BY rowid LIMIT ?""",
            (project_id, after_row, limit),
        ).fetchall()
    entries = []
    for _, run_id, canvas_id, raw in rows:
        metadata = _decode_metadata(raw)
        requester = metadata.get("requester")
        if (metadata.get("owner_kind") == "server" and isinstance(requester, dict)
                and requester.get("user_id") and "username" in requester):
            entries.append(dict(project_id=project_id, state_dir=str(project_dir),
                                canvas_id=canvas_id, run_id=run_id, requester=requester,
                                **({"request_id": metadata["recovery_request_id"]}
                                   if metadata.get("recovery_request_id") else {})))
    return entries, rows[-1][0] if len(rows) == limit else 0


def mark_server_workflow_prepared(*, project_dir: Path, canvas_id: str, run_id: str) -> bool:
    with _connect(project_dir) as conn:
        changed = conn.execute(
            """UPDATE workflow_runs SET metadata_json=json_set(metadata_json,'$.prepared',1)
               WHERE canvas_id=? AND run_id=? AND status='running'
               AND json_extract(metadata_json,'$.owner_kind')='server'""",
            (canvas_id, run_id),
        )
        return changed.rowcount == 1


def list_server_workflow_runs_needing_driver(
    *, project_dir: Path, now: datetime | None = None
) -> list[dict[str, Any]]:
    """List running server runs awaiting an initial driver or lease takeover."""
    current = now or datetime.now(timezone.utc)
    with _connect(project_dir) as conn:
        runs = _list_runs_in_transaction(conn, statuses={"running"})
    return [
        run for run in runs
        if run["owner_kind"] == "server"
        and (
            not run.get("runner_id")
            or (
                (expires_at := _parse_timestamp(run.get("lease_expires_at"))) is not None
                and expires_at <= current
            )
        )
    ]


def reconcile_workflow_runs_with_canvas_nodes(
    *,
    project_dir: Path,
    canvas_id: str,
    run_id: str | None = None,
    existing_node_ids: set[str],
    run_statuses: set[str] | None = None,
) -> list[str]:
    """Cancel resumable runs after all of their unfinished nodes are deleted."""
    _validate_scope(canvas_id)
    now = _now()
    cancelled: list[str] = []
    eligible_statuses = run_statuses or RESUMABLE_RUN_STATUSES
    with _connect(project_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for payload in _list_runs_in_transaction(
            conn,
            canvas_id=canvas_id,
            run_id=run_id,
            statuses=eligible_statuses,
        ):
            if payload["owner_kind"] == "server":
                continue
            actions = payload.get("actions")
            actions = actions if isinstance(actions, list) else []
            unfinished_node_ids = {
                str(item.get("node_id") or "")
                for item in actions
                if isinstance(item, dict)
                and item.get("status") in RESUMABLE_ACTION_STATUSES
                and str(item.get("node_id") or "")
            }
            if not unfinished_node_ids or unfinished_node_ids & existing_node_ids:
                continue
            payload["status"] = "cancelled"
            payload["resumable"] = False
            payload["updated_at"] = now
            payload["completed_at"] = now
            metadata = payload.get("metadata")
            metadata = metadata if isinstance(metadata, dict) else {}
            metadata["cancel_reason"] = "workflow_nodes_deleted"
            payload["metadata"] = metadata
            _write_run(conn, payload)
            cancelled.append(str(payload.get("run_id") or ""))
    return cancelled


def _has_durable_taskless_canvas_result(*, action: str, data: Any) -> bool:
    """Recognize synchronous generation results persisted in the canvas store."""
    if not isinstance(data, dict):
        return False
    if action == "generate_text":
        return data.get("workflowTextGenerated") is True and bool(
            str(data.get("content") or "").strip()
        )
    if action == "generate_story_script":
        script_result = data.get("scriptResult")
        return (
            isinstance(script_result, dict)
            and isinstance(script_result.get("rows"), list)
            and len(script_result["rows"]) > 0
        )
    return False


def reconcile_workflow_runs_with_canvas_results(
    *,
    project_dir: Path,
    canvas_id: str,
    run_id: str | None = None,
    canvas_nodes: list[dict[str, Any]],
) -> list[str]:
    """Reconcile taskless text actions from results durably saved on the canvas.

    Media generation remains task-authoritative: a URL in browser canvas state is
    not sufficient artifact proof.  Text and story-script generation are local,
    synchronous actions without a task identity, so their explicit generated-result
    markers in the durable canvas store are their completion authority.
    """
    _validate_scope(canvas_id)
    node_data_by_id = {
        str(node.get("id") or ""): node.get("data")
        for node in canvas_nodes
        if isinstance(node, dict) and str(node.get("id") or "")
    }
    timestamp = _now()
    changed_run_ids: list[str] = []
    with _connect(project_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for payload in _list_runs_in_transaction(
            conn,
            canvas_id=canvas_id,
            run_id=run_id,
            statuses={"running", "failed", "interrupted"},
        ):
            if payload["owner_kind"] == "server":
                continue
            actions = payload.get("actions")
            actions = actions if isinstance(actions, list) else []
            changed = False
            for item in actions:
                if not isinstance(item, dict) or item.get("status") == "skipped":
                    continue
                if str(item.get("task_key") or "").strip():
                    continue
                action = str(item.get("action") or "")
                node_id = str(item.get("node_id") or "")
                if not _has_durable_taskless_canvas_result(
                    action=action,
                    data=node_data_by_id.get(node_id),
                ):
                    continue
                updates = {
                    "status": "completed",
                    "error": None,
                    "artifact_status": "valid",
                }
                if all(item.get(key) == value for key, value in updates.items()):
                    continue
                item.update(updates)
                item["updated_at"] = timestamp
                for field in (
                    "error_category",
                    "retryable",
                    "error_request_id",
                    "error_fingerprint",
                    "user_error",
                    "failure_signal",
                ):
                    item.pop(field, None)
                changed = True
            if not changed:
                continue
            action_statuses = {
                str(item.get("status") or "")
                for item in actions
                if isinstance(item, dict)
            }
            if action_statuses and action_statuses <= {"completed", "skipped"}:
                payload["status"] = "completed"
                payload["resumable"] = False
                payload["completed_at"] = timestamp
            payload["updated_at"] = timestamp
            metadata = payload.get("metadata")
            metadata = metadata if isinstance(metadata, dict) else {}
            metadata["last_canvas_result_reconciliation_at"] = timestamp
            payload["metadata"] = metadata
            _write_run(conn, payload)
            changed_run_ids.append(str(payload.get("run_id") or ""))
    return changed_run_ids


def interrupt_stale_workflow_runs(
    *,
    project_dir: Path,
    canvas_id: str,
    run_id: str | None = None,
    stale_after_seconds: int,
    now: datetime | None = None,
) -> list[str]:
    """Mark running records without a recent runner heartbeat as interrupted."""
    _validate_scope(canvas_id)
    current = now or datetime.now(timezone.utc)
    cutoff = current - timedelta(seconds=max(stale_after_seconds, 1))
    interrupted: list[str] = []
    with _connect(project_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for payload in _list_runs_in_transaction(
            conn,
            canvas_id=canvas_id,
            run_id=run_id,
            statuses={"running"},
        ):
            if payload["owner_kind"] == "server":
                continue
            lease_expires_at = _parse_timestamp(payload.get("lease_expires_at"))
            updated_at = _parse_timestamp(payload.get("updated_at"))
            stale = (
                lease_expires_at <= current
                if lease_expires_at is not None
                else (updated_at or datetime.min.replace(tzinfo=timezone.utc)) <= cutoff
            )
            if not stale:
                continue
            timestamp = _timestamp(current)
            payload["status"] = "interrupted"
            payload["resumable"] = True
            payload["updated_at"] = timestamp
            payload["completed_at"] = timestamp
            metadata = payload.get("metadata")
            metadata = metadata if isinstance(metadata, dict) else {}
            metadata["interrupt_reason"] = "runner_heartbeat_expired"
            payload["metadata"] = metadata
            _write_run(conn, payload)
            interrupted.append(str(payload.get("run_id") or ""))
    return interrupted


def read_workflow_run(
    *, project_dir: Path, canvas_id: str, run_id: str
) -> dict[str, Any] | None:
    _validate_scope(canvas_id, run_id)
    with _read_connection(project_dir) as conn:
        if conn is None:
            return None
        return _read_run(conn, canvas_id=canvas_id, run_id=run_id)


def list_workflow_runs(
    *, project_dir: Path, canvas_id: str, limit: int = 20, run_id: str | None = None
) -> list[dict[str, Any]]:
    _validate_scope(canvas_id)
    with _read_connection(project_dir) as conn:
        if conn is None:
            return []
        return _list_runs_in_transaction(conn, canvas_id=canvas_id, limit=limit, run_id=run_id)


WORKFLOW_RECOVERY_MEDIA_TYPES = {
    "generate_image": {"freezone_gen"},
    "generate_video": {"freezone_video_gen"},
    "generate_text_video": {"freezone_video_gen"},
    "generate_audio": {"freezone_audio_speech", "freezone_audio_eleven_music"},
}


def queue_workflow_recovery(*, project_dir: Path, canvas_id: str, run_id: str) -> None:
    """Transfer responsibility durably before dropping the server drive index entry."""
    with _connect(project_dir) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO workflow_recovery_queue(run_id) "
            "SELECT run_id FROM workflow_runs WHERE run_id=? AND canvas_id=?", (run_id, canvas_id),
        )


def workflow_history_links(*, project_dir: Path, canvas_id: str, run_id: str | None = None):
    """Read trusted links before opening the history for matching nodes."""
    _validate_scope(canvas_id)
    with _connect(project_dir) as conn:
        actions = conn.execute(
            "SELECT a.task_key, a.product_operation_id, a.generation_attempt_id, "
            "a.node_id, a.action FROM workflow_run_actions a "
            "JOIN workflow_runs r ON r.run_id = a.run_id WHERE r.canvas_id = ?"
            + (" AND a.run_id = ?" if run_id is not None else ""),
            (canvas_id, run_id) if run_id is not None else (canvas_id,),
        ).fetchall()
    linked = {(row["task_key"], row["node_id"]) for row in actions if row["task_key"]}
    missing = {
        (row["product_operation_id"], row["generation_attempt_id"], row["node_id"]):
        WORKFLOW_RECOVERY_MEDIA_TYPES[row["action"]]
        for row in actions if not row["task_key"] and row["product_operation_id"]
        and row["action"] in WORKFLOW_RECOVERY_MEDIA_TYPES
    }
    return linked, missing


def prune_workflow_runs(
    *,
    project_dir: Path,
    canvas_id: str,
    retention_days: int = 30,
    max_terminal_records: int = 200,
    delete_limit: int = -1,
    now: datetime | None = None,
) -> list[str]:
    """Delete old non-resumable workflow records while preserving recovery state."""
    _validate_scope(canvas_id)
    current = now or datetime.now(timezone.utc)
    cutoff = current - timedelta(days=max(retention_days, 1))
    # Rank compact headers in SQLite without loading historical actions or metadata.
    with _connect(project_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            """WITH ranked AS (
                   SELECT run_id, rowid AS run_rowid,
                          coalesce(julianday(completed_at), julianday(updated_at), 0) AS ended,
                          row_number() OVER (
                              ORDER BY coalesce(julianday(completed_at), julianday(updated_at), 0) DESC,
                                       created_at DESC
                          ) AS rank
                     FROM workflow_runs WHERE canvas_id=? AND status IN ('completed','cancelled')
               )
               SELECT run_id FROM ranked
                WHERE (ended <= julianday(?) OR rank > ?)
                  AND NOT EXISTS (SELECT 1 FROM workflow_recovery_manual_review h WHERE h.run_id=ranked.run_id)
                  AND NOT (EXISTS (SELECT 1 FROM workflow_run_actions a
                                    WHERE a.run_id=ranked.run_id AND a.product_operation_id!='')
                           AND (run_rowid > coalesce((SELECT after_rowid FROM workflow_recovery_migration),0)
                                OR EXISTS (SELECT 1 FROM workflow_recovery_queue q
                                            WHERE q.run_id=ranked.run_id)))
                ORDER BY rank LIMIT ?""",
            (canvas_id, cutoff.isoformat(), max(max_terminal_records, 1), delete_limit),
        )
        deleted = [row[0] for row in rows]
        conn.executemany("DELETE FROM workflow_runs WHERE run_id=?", ((key,) for key in deleted))
    return deleted


def update_workflow_run(
    *,
    project_dir: Path,
    canvas_id: str,
    run_id: str,
    status: str | None = None,
    action_updates: list[dict[str, Any]] | None = None,
    story_attach_warnings: list[str] | None = None,
    runner_id: str = "",
    owner_kind: str = "browser_legacy",
    now: datetime | None = None,
) -> dict[str, Any] | None:
    _validate_scope(canvas_id, run_id)
    if status is not None and status not in RUN_STATUSES:
        raise ValueError(f"invalid workflow run status: {status!r}")
    checked_runner_id = runner_id.strip()
    if checked_runner_id and not RUNNER_ID_RE.match(checked_runner_id):
        raise ValueError("invalid workflow run runner_id")
    current = now or datetime.now(timezone.utc)
    timestamp = _timestamp(current)
    with _connect(project_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        payload = _read_run(conn, canvas_id=canvas_id, run_id=run_id)
        if payload is None:
            return None
        if payload["owner_kind"] != owner_kind and (
            status != "cancelled" or action_updates
        ):
            raise WorkflowRunOwnerConflict("workflow run is driven by another executor")
        current_status = str(payload.get("status") or "")
        stored_runner_id = str(payload.get("runner_id") or "").strip()
        lease_expires_at = _parse_timestamp(payload.get("lease_expires_at"))
        if (
            current_status == "running"
            and stored_runner_id
            and (
                checked_runner_id != stored_runner_id
                or (
                    status != "cancelled"
                    and lease_expires_at is not None
                    and lease_expires_at <= current
                )
            )
            and status != "cancelled"
        ):
            raise WorkflowRunLeaseConflict(
                "workflow run lease is not owned by this active runner"
            )
        if current_status == "cancelled":
            return payload
        if current_status in TERMINAL_RUN_STATUSES:
            # A heartbeat or delayed node callback may arrive after the final update.
            # Never reopen a terminal run; recovery starts a fresh run and explicitly
            # cancels the old failed/interrupted record.
            if status == "cancelled" and current_status in {"failed", "interrupted"}:
                payload["status"] = "cancelled"
                payload["resumable"] = False
                payload["updated_at"] = timestamp
                payload["completed_at"] = timestamp
                _write_run(conn, payload)
            return payload
        actions = payload.get("actions")
        actions = actions if isinstance(actions, list) else []
        by_key = {
            (str(item.get("node_id") or ""), str(item.get("action") or "")): item
            for item in actions
            if isinstance(item, dict)
        }
        for update in action_updates or []:
            if not isinstance(update, dict):
                raise ValueError("each workflow action update must be an object")
            node_id = str(update.get("node_id") or "").strip()
            action = str(update.get("action") or "").strip()
            node_status = str(update.get("status") or "").strip()
            if node_status not in NODE_STATUSES:
                raise ValueError(f"invalid workflow node status: {node_status!r}")
            item = by_key.get((node_id, action))
            if item is None:
                raise ValueError(f"workflow action not found: {node_id}:{action}")
            current_node_status = str(item.get("status") or "")
            if current_node_status in {"completed", "skipped"} and (
                node_status != current_node_status
            ):
                if node_status in {"pending", "running"}:
                    # Task reconciliation may finish an action while a delayed
                    # browser progress callback is still in flight. Treat that
                    # stale non-terminal update as an idempotent no-op instead
                    # of rejecting the whole workflow update.
                    continue
                raise ValueError(
                    f"terminal workflow action cannot transition from "
                    f"{current_node_status} to {node_status}"
                )
            artifact_error = None
            if action in GENERATION_ACTIONS and node_status == "completed":
                if owner_kind == "server":
                    artifact_status, artifact_error = _validate_action_artifact(
                        action=action,
                        task_result=update.get("result"),
                        history_record=None,
                        project_dir=project_dir,
                    )
                    item["artifact_status"] = artifact_status
                    if artifact_status != "valid":
                        node_status = "failed"
                elif item.get("artifact_status") != "valid":
                    # Browser callbacks are delivery hints, not completion authority.
                    node_status = "running"
            item["status"] = node_status
            item["updated_at"] = timestamp
            item["error"] = artifact_error or str(update.get("error") or "").strip() or None
            if "phase" in update:
                phase = str(update.get("phase") or "").strip()
                if phase and phase not in NODE_PHASES:
                    raise ValueError(f"invalid workflow node phase: {phase!r}")
                item["phase"] = phase or None
            if node_status == "failed":
                # Only the server driver reports signals; browser callbacks are raw client input.
                signal = sanitize_failure_signal(
                    update.get("failure_signal") if owner_kind == "server" else None
                )
                if signal:
                    item["failure_signal"] = signal
                else:
                    item.pop("failure_signal", None)
                item.update(workflow_error_diagnostics(item["error"], signal))
            else:
                for field in (
                    "error_category",
                    "retryable",
                    "error_request_id",
                    "error_fingerprint",
                    "user_error",
                    "failure_signal",
                ):
                    item.pop(field, None)
            for field in ("task_key", "task_type", "job_id"):
                if field not in update:
                    continue
                value = str(update.get(field) or "").strip()
                if item.get("media_request_fingerprint") and value != str(
                    item.get(field) or ""
                ):
                    raise ValueError(
                        "claimed workflow media task identity cannot change"
                    )
                item[field] = value[:256] or None
            if owner_kind == "server" and update.get("receipt_task_id"):
                receipt_id = str(update["receipt_task_id"])
                if item.get("receipt_task_id") not in {None, receipt_id}:
                    raise WorkflowRunLeaseConflict("video receipt task identity changed")
                item["receipt_task_id"] = receipt_id
            if "retry_count" in update:
                try:
                    item["retry_count"] = max(0, min(int(update["retry_count"]), 10))
                except (TypeError, ValueError):
                    raise ValueError("workflow retry_count must be an integer")
        if status is not None:
            accepted_status = status
            if status == "completed":
                action_statuses = {
                    str(item.get("status") or "")
                    for item in actions
                    if isinstance(item, dict)
                }
                if not action_statuses or not action_statuses <= {
                    "completed",
                    "skipped",
                }:
                    accepted_status = "running"
            payload["status"] = accepted_status
            if accepted_status in TERMINAL_RUN_STATUSES:
                payload["completed_at"] = timestamp
                payload["resumable"] = accepted_status in {"failed", "interrupted"}
            if accepted_status == "failed":
                for item in actions:
                    if isinstance(item, dict) and item.get("status") in {
                        "pending",
                        "running",
                    }:
                        item["status"] = "blocked"
                        item["updated_at"] = timestamp
                        item["error"] = item.get("error") or "workflow failed"
            if accepted_status == "cancelled":
                for item in actions:
                    if isinstance(item, dict) and item.get("status") not in {
                        "completed",
                        "skipped",
                    }:
                        item["status"] = "skipped"
                        item["updated_at"] = timestamp
                        item["error"] = "workflow cancelled"
                metadata = payload.get("metadata")
                metadata = metadata if isinstance(metadata, dict) else {}
                metadata["cancel_requested_at"] = timestamp
                payload["metadata"] = metadata
        if story_attach_warnings:
            metadata = payload.get("metadata")
            metadata = metadata if isinstance(metadata, dict) else {}
            metadata["story_attach_warnings"] = list(story_attach_warnings)
            payload["metadata"] = metadata
        if checked_runner_id and payload.get("status") == "running":
            payload["lease_expires_at"] = _lease_expires_at(current)
        payload["updated_at"] = timestamp
        _write_run(conn, payload)
        return payload


def workflow_media_failure_awaits_retry(
    *, project_dir: Path, run: dict[str, Any], action: dict[str, Any], error: str | None
) -> bool:
    """Whether a failed media task still belongs to its live runner's retry loop.

    The runner either resubmits or records the final outcome itself, so
    reconciliation and product settlement must not end the action or its
    Recipe operation first (issue #681). An expired lease, a non-retryable
    error or exhausted media claims all fall through to the usual failure.
    """
    lease_expires_at = _parse_timestamp(run.get("lease_expires_at"))
    if not (
        run.get("status") == "running"
        and bool(str(run.get("runner_id") or "").strip())
        and lease_expires_at is not None
        and lease_expires_at > datetime.now(timezone.utc)
        and action.get("status") in {"pending", "running"}
        and bool(workflow_error_diagnostics(error)["retryable"])
    ):
        return False
    retry_count = int(action.get("retry_count") or 0)
    if retry_count < WORKFLOW_ACTION_MAX_RETRIES:
        return True
    if retry_count != WORKFLOW_ACTION_MAX_RETRIES:
        return False
    # The runner records the final retry before compiling/submitting media.
    # Read the internal claim counter only at this boundary; it is not part
    # of the public workflow action response.
    with _connect(project_dir) as conn:
        claim = conn.execute(
            "SELECT media_claim_retry_count FROM workflow_run_actions "
            "WHERE run_id = ? AND node_id = ?",
            (run["run_id"], action["node_id"]),
        ).fetchone()
    return claim is not None and claim["media_claim_retry_count"] == retry_count - 1


def reconcile_workflow_runs_with_tasks(
    *,
    project_dir: Path,
    canvas_id: str,
    run_id: str | None = None,
    tasks_by_key: dict[str, dict[str, Any]],
    generation_history: list[dict[str, Any]] | None = None,
) -> list[str]:
    """Reconcile persisted workflow actions with durable project task state."""
    _validate_scope(canvas_id)
    history_by_task_node: dict[tuple[str, str], dict[str, Any]] = {}
    for record in generation_history or []:
        if not isinstance(record, dict):
            continue
        task_key = str(record.get("task_key") or "").strip()
        node_id = str(record.get("node_id") or "").strip()
        if task_key and node_id:
            history_by_task_node.setdefault((task_key, node_id), record)

    changed_run_ids: list[str] = []
    timestamp = _now()
    with _connect(project_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for payload in _list_runs_in_transaction(conn, canvas_id=canvas_id, run_id=run_id):
            if payload["owner_kind"] == "server" or payload.get("status") == "cancelled":
                continue
            actions = payload.get("actions")
            actions = actions if isinstance(actions, list) else []
            changed = False
            for item in actions:
                if not isinstance(item, dict) or item.get("status") == "skipped":
                    continue
                # Frontend completion is not a durable artifact validation.
                # Reconcile completed actions too when their proof is pending.
                if (
                    item.get("status") == "completed"
                    and item.get("artifact_status") == "valid"
                ):
                    continue
                task_key = str(item.get("task_key") or "").strip()
                task = tasks_by_key.get(task_key) if task_key else None
                if not isinstance(task, dict):
                    continue
                task_status = str(task.get("status") or "").strip().lower()
                if task_status in ACTIVE_TASK_STATUSES:
                    if item.get("status") != "running":
                        item["status"] = "running"
                        item.pop("failure_signal", None)
                        item["updated_at"] = timestamp
                        changed = True
                    continue
                if task_status not in TERMINAL_TASK_STATUSES:
                    continue
                if task_status in {"failed", "cancelled"}:
                    error = str(task.get("error") or "生成任务失败").strip()
                    if task_status == "failed" and workflow_media_failure_awaits_retry(
                        project_dir=project_dir, run=payload, action=item, error=error
                    ):
                        continue
                    signal = sanitize_failure_signal(task.get("metadata"))
                    updates = {
                        "status": "failed",
                        "error": error,
                        "failure_signal": signal or None,
                        **workflow_error_diagnostics(error, signal),
                    }
                else:
                    artifact_status, artifact_error = _validate_action_artifact(
                        action=str(item.get("action") or ""),
                        task_result=(
                            task.get("result")
                            if isinstance(task.get("result"), dict)
                            else None
                        ),
                        history_record=history_by_task_node.get(
                            (task_key, str(item.get("node_id") or ""))
                        ),
                        project_dir=project_dir,
                    )
                    if artifact_status != "valid":
                        updates = {
                            "status": "failed",
                            "error": artifact_error,
                            "failure_signal": None,
                            **workflow_error_diagnostics(artifact_error),
                            "artifact_status": artifact_status,
                        }
                    else:
                        updates = {
                            "status": "completed",
                            "error": None,
                            "failure_signal": None,
                            "artifact_status": artifact_status,
                        }
                if any(item.get(key) != value for key, value in updates.items()):
                    item.update(updates)
                    item["updated_at"] = timestamp
                    changed = True
            if not changed:
                continue
            action_statuses = {
                str(item.get("status") or "")
                for item in actions
                if isinstance(item, dict)
            }
            if action_statuses and action_statuses <= {"completed", "skipped"}:
                payload["status"] = "completed"
                payload["resumable"] = False
                payload["completed_at"] = timestamp
            elif "failed" in action_statuses and not action_statuses & {
                "running",
                "pending",
            }:
                payload["status"] = "failed"
                payload["resumable"] = True
                payload["completed_at"] = timestamp
            payload["updated_at"] = timestamp
            metadata = payload.get("metadata")
            metadata = metadata if isinstance(metadata, dict) else {}
            metadata["last_task_reconciliation_at"] = timestamp
            payload["metadata"] = metadata
            _write_run(conn, payload)
            changed_run_ids.append(str(payload.get("run_id") or ""))
    return changed_run_ids
