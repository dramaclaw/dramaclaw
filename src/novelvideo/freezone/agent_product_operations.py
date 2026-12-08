"""Durable CE-side identities for billable Agent product generation.

This store contains product execution evidence only. Prices, balances,
reservations and settlement remain owned by the external usage meter (EE).
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from pathlib import Path
from typing import Any

from novelvideo.i18n_message import lmsg
from novelvideo.sqlite_pragmas import configure_sqlite_connection
from novelvideo.task_backend.run_core import (
    refund_undelivered_feature_credit_reservation,
)
from novelvideo.task_state import get_task_manager

SCHEMA_VERSION = "freezone_agent_product_operation.v1"
PRODUCT_TASK_TYPES = {
    "workflow_result": "freezone_agent_workflow_result",
    "recipe_result": "freezone_agent_recipe_result",
    "workflow_generate": "freezone_agent_workflow_generate",
    "recipe_generate": "freezone_agent_recipe_generate",
}


def agent_product_price_key(kind: str) -> str:
    return f"freezone.agent.{kind}"


AGENT_PRODUCT_PRICE_REFERENCE = tuple(
    {
        "key": agent_product_price_key(kind),
        "label": label,
        "billing": "admin_configured",
        "reference_display": "由管理员配置，可显式设为免费",
        "charge_timing": "delivered_result",
    }
    for kind, label in (
        ("workflow_result", "Workflow 结果"),
        ("recipe_result", "Recipe 节点结果"),
        ("workflow_generate", "Workflow Skill 定义生成"),
        ("recipe_generate", "Recipe 定义生成"),
    )
)
# Kinds whose product only an Agent turn produces: the server records their
# model evidence when it observes the turn's result tool call, so no evidence
# means the Agent did no work. Result kinds wait on an external provider and
# may have incurred cost without such evidence.
AGENT_TURN_PRODUCT_KINDS = frozenset({"workflow_generate", "recipe_generate"})
PENDING_STATUSES = {"admitting", "reserved", "running", "accepted", "submitted"}
TERMINAL_STATUSES = {"delivered", "failed", "cancelled"}
OPERATION_ID_RE = re.compile(r"^agent_product_[a-zA-Z0-9_-]{1,96}$")


RECIPE_COMPILE_MESSAGES = {
    "timeout_fallback": "Recipe 提示词优化超时，已使用备用提示词；本次 Recipe 正常计费",
    "memory_cache": "Recipe 已复用缓存提示词；本次 Recipe 正常计费",
    "persistent_cache": "Recipe 已复用缓存提示词；本次 Recipe 正常计费",
    "deterministic": "Recipe 已使用模板提示词；本次 Recipe 正常计费",
}

DIRECT_VOICE_RECIPE_ID = "drama-shot-voice"


def is_direct_voice_recipe_action(
    *, recipe_id: str, action: str, task_type: str
) -> bool:
    """The built-in voice Recipe sends literal text to TTS without an LLM compile."""
    return (
        recipe_id == DIRECT_VOICE_RECIPE_ID
        and action == "generate_audio"
        and task_type == "freezone_audio_speech"
    )


def is_recipe_compile_receipt(
    product_kind: str, operation_id: str, result: dict[str, Any]
) -> bool:
    """Validate a server-owned Recipe delivery without inventing model evidence."""
    reason = result.get("reason")
    content = result.get("content")
    return (
        product_kind == "recipe_result"
        and result.get("kind") == "recipe_compile_result"
        and result.get("id") == operation_id
        and isinstance(reason, str)
        and reason in RECIPE_COMPILE_MESSAGES
        and isinstance(content, str)
        and bool(content.strip())
    )


def workflow_result_attempt_required(operation_id: str) -> dict[str, Any]:
    """Tell workflow callers how to recover from an undelivered terminal operation."""
    code = "workflow_result_generation_attempt_required"
    return {
        "ok": False,
        "status": code,
        "code": code,
        "error": "The workflow_result operation is already terminal.",
        "message": (
            "Call freezone_begin_agent_product_generation with a new "
            "generation_session_id, then submit the draft with its new operation_id."
        ),
        "operation_id": operation_id,
        "retryable": False,
        "next_action": "begin_workflow_result_generation",
    }


class AgentProductOperationTerminal(ValueError):
    """Model evidence cannot be added to a terminal operation."""

    def __init__(self, status: str) -> None:
        self.status = status
        super().__init__("agent product operation is already terminal")


class AgentProductSettlementPending(RuntimeError):
    """The product may still arrive, so its credit reservation must stay open."""

    code = "AGENT_PRODUCT_SETTLEMENT_PENDING"

    def __init__(self, *, operation_id: str, status: str) -> None:
        self.operation_id = operation_id
        self.status = status
        super().__init__(
            f"agent product operation awaits late reconciliation: {status}"
        )


_SCHEMA_READY_PATHS: set[Path] = set()
_SCHEMA_READY_LOCK = threading.Lock()

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS freezone_agent_product_operations (
    operation_id          TEXT PRIMARY KEY,
    schema_version        TEXT NOT NULL,
    idempotency_key       TEXT NOT NULL UNIQUE,
    product_kind          TEXT NOT NULL,
    task_type             TEXT NOT NULL,
    project_id            TEXT NOT NULL,
    canvas_id             TEXT NOT NULL DEFAULT '',
    generation_session_id TEXT NOT NULL,
    artifact_id           TEXT NOT NULL DEFAULT '',
    status                TEXT NOT NULL,
    task_id               TEXT NOT NULL DEFAULT '',
    root_task_id          TEXT NOT NULL DEFAULT '',
    metadata_json         TEXT NOT NULL DEFAULT '{}',
    model_evidence_json   TEXT NOT NULL DEFAULT '{}',
    result_ref_json       TEXT NOT NULL DEFAULT '{}',
    created_at            REAL NOT NULL,
    updated_at            REAL NOT NULL,
    completed_at          REAL
);
CREATE INDEX IF NOT EXISTS idx_agent_product_session
ON freezone_agent_product_operations(generation_session_id, product_kind);
CREATE TABLE IF NOT EXISTS freezone_recipe_model_prompts (
    operation_id          TEXT PRIMARY KEY,
    model_call_id         TEXT NOT NULL,
    prompt                TEXT NOT NULL,
    created_at            REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS freezone_agent_generation_sessions (
    generation_session_id TEXT PRIMARY KEY,
    project_id            TEXT NOT NULL,
    canvas_id             TEXT NOT NULL DEFAULT '',
    manifest_json         TEXT NOT NULL,
    draft_json            TEXT NOT NULL,
    created_at            REAL NOT NULL,
    updated_at            REAL NOT NULL
);
"""


def _db_path(project_dir: Path) -> Path:
    return Path(project_dir) / "data.db"


@contextmanager
def _connect(project_dir: Path):
    db_path = _db_path(project_dir).resolve()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    if db_path not in _SCHEMA_READY_PATHS:
        with _SCHEMA_READY_LOCK:
            if db_path not in _SCHEMA_READY_PATHS:
                configure_sqlite_connection(conn)
                conn.executescript(_SCHEMA_SQL)
                conn.commit()
                _SCHEMA_READY_PATHS.add(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return deepcopy(value)
    try:
        decoded = json.loads(str(value or "{}"))
    except json.JSONDecodeError:
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _payload(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "schema_version": row["schema_version"],
        "operation_id": row["operation_id"],
        "idempotency_key": row["idempotency_key"],
        "product_kind": row["product_kind"],
        "task_type": row["task_type"],
        "project_id": row["project_id"],
        "canvas_id": row["canvas_id"],
        "generation_session_id": row["generation_session_id"],
        "artifact_id": row["artifact_id"],
        "status": row["status"],
        "task_id": row["task_id"],
        "root_task_id": row["root_task_id"],
        "metadata": _json_object(row["metadata_json"]),
        "model_evidence": _json_object(row["model_evidence_json"]),
        "result_ref": _json_object(row["result_ref_json"]),
        "created_at": float(row["created_at"]),
        "updated_at": float(row["updated_at"]),
        "completed_at": row["completed_at"],
    }


def create_agent_product_operation(
    *,
    project_dir: Path,
    project_id: str,
    product_kind: str,
    idempotency_key: str,
    generation_session_id: str,
    canvas_id: str = "",
    artifact_id: str = "",
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    kind = str(product_kind or "").strip()
    task_type = PRODUCT_TASK_TYPES.get(kind)
    if task_type is None:
        raise ValueError("unsupported agent product kind")
    clean_key = str(idempotency_key or "").strip()
    clean_session = str(generation_session_id or "").strip()
    clean_canvas = str(canvas_id or "").strip()
    if not clean_key or not clean_session:
        raise ValueError("idempotency_key and generation_session_id are required")
    if kind == "workflow_result" and not clean_canvas:
        raise ValueError("canvas_id is required for workflow_result operations")
    now = time.time()
    operation_id = f"agent_product_{uuid.uuid4().hex}"
    with _connect(project_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT * FROM freezone_agent_product_operations WHERE idempotency_key = ?",
            (clean_key,),
        ).fetchone()
        if existing is not None:
            payload = _payload(existing)
            if (
                payload["project_id"] != project_id
                or payload["product_kind"] != kind
                or payload["generation_session_id"] != clean_session
                or payload["canvas_id"] != clean_canvas
                or payload["artifact_id"] != str(artifact_id or "").strip()
            ):
                raise ValueError(
                    "agent product idempotency key is bound to another operation"
                )
            if payload["status"] in TERMINAL_STATUSES:
                raise ValueError(
                    "agent product operation is already terminal; "
                    "use a new generation_attempt_id"
                )
            return payload
        conn.execute(
            """
            INSERT INTO freezone_agent_product_operations(
                operation_id, schema_version, idempotency_key, product_kind, task_type,
                project_id, canvas_id, generation_session_id, artifact_id, status,
                metadata_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'admitting', ?, ?, ?)
            """,
            (
                operation_id,
                SCHEMA_VERSION,
                clean_key,
                kind,
                task_type,
                project_id,
                clean_canvas,
                clean_session,
                str(artifact_id or "").strip(),
                json.dumps(metadata or {}, ensure_ascii=False, separators=(",", ":")),
                now,
                now,
            ),
        )
        row = conn.execute(
            "SELECT * FROM freezone_agent_product_operations WHERE operation_id = ?",
            (operation_id,),
        ).fetchone()
    assert row is not None
    return _payload(row)


def read_agent_product_operation(
    *,
    project_dir: Path,
    operation_id: str,
    connection: sqlite3.Connection | None = None,
) -> dict[str, Any] | None:
    clean_id = str(operation_id or "").strip()
    if not OPERATION_ID_RE.match(clean_id):
        raise ValueError("invalid agent product operation id")
    with (nullcontext(connection) if connection is not None else _connect(project_dir)) as conn:
        row = conn.execute(
            "SELECT * FROM freezone_agent_product_operations WHERE operation_id = ?",
            (clean_id,),
        ).fetchone()
    return _payload(row) if row is not None else None


def list_undelivered_agent_product_operations(
    *, project_dir: Path, operation_ids: list[str]
) -> list[dict[str, Any]]:
    """Return those of the given operations that ended failed or cancelled."""
    ids = sorted({str(item or "").strip() for item in operation_ids} - {""})
    operations: list[dict[str, Any]] = []
    with _connect(project_dir) as conn:
        for offset in range(0, len(ids), 500):
            batch = ids[offset : offset + 500]
            rows = conn.execute(
                "SELECT * FROM freezone_agent_product_operations "
                "WHERE status IN ('failed', 'cancelled') "
                f"AND operation_id IN ({','.join('?' for _ in batch)})",
                batch,
            ).fetchall()
            operations.extend(_payload(row) for row in rows)
    return operations


def list_agent_product_operations_for_session(
    *, project_dir: Path, generation_session_id: str
) -> list[dict[str, Any]]:
    """Return the durable operations admitted for one generation session."""
    session_id = str(generation_session_id or "").strip()
    if not session_id:
        raise ValueError("generation_session_id is required")
    with _connect(project_dir) as conn:
        rows = conn.execute(
            """
            SELECT * FROM freezone_agent_product_operations
             WHERE generation_session_id = ?
             ORDER BY created_at ASC, operation_id ASC
            """,
            (session_id,),
        ).fetchall()
    return [_payload(row) for row in rows]


def bind_agent_product_task(
    *, project_dir: Path, operation_id: str, task_id: str, root_task_id: str
) -> dict[str, Any]:
    clean_task_id = str(task_id or "").strip()
    clean_root_id = str(root_task_id or "").strip()
    if not clean_task_id or not clean_root_id:
        raise ValueError("task identity is required")
    with _connect(project_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = conn.execute(
            "SELECT * FROM freezone_agent_product_operations WHERE operation_id = ?",
            (operation_id,),
        ).fetchone()
        if current is None:
            raise ValueError("agent product operation not found")
        payload = _payload(current)
        if payload["task_id"] and payload["task_id"] != clean_task_id:
            raise ValueError("agent product operation is bound to another task")
        conn.execute(
            """
            UPDATE freezone_agent_product_operations
               SET task_id = ?, root_task_id = ?, status = 'reserved', updated_at = ?
             WHERE operation_id = ?
            """,
            (clean_task_id, clean_root_id, time.time(), operation_id),
        )
        row = conn.execute(
            "SELECT * FROM freezone_agent_product_operations WHERE operation_id = ?",
            (operation_id,),
        ).fetchone()
    assert row is not None
    return _payload(row)


def bind_agent_product_model_execution(
    *,
    project_dir: Path,
    operation_id: str,
    model_call_id: str,
    executed_at: float,
    source: str,
    turn_id: str = "",
    tool_call_id: str = "",
    compile_mode: str = "",
    compiled_prompt: str = "",
) -> dict[str, Any]:
    """Persist model execution observed by trusted server-side orchestration.

    Result submission routes deliberately cannot write this record.  They may
    only consume evidence that the chat runtime or Recipe compiler recorded
    after observing the actual model/tool call. ``compiled_prompt`` keeps the
    Recipe compiler's output so a media retry replays it (issue #681).
    """
    clean_model_call_id = str(model_call_id or "").strip()
    clean_source = str(source or "").strip()
    if not clean_model_call_id or not clean_source or not executed_at:
        raise ValueError("trusted model execution identity is required")
    evidence = {
        "model_call_id": clean_model_call_id,
        "executed_at": float(executed_at),
        "source": clean_source,
        **({"turn_id": str(turn_id).strip()} if str(turn_id).strip() else {}),
        **(
            {"tool_call_id": str(tool_call_id).strip()}
            if str(tool_call_id).strip()
            else {}
        ),
        **(
            {"compile_mode": str(compile_mode).strip()}
            if str(compile_mode).strip()
            else {}
        ),
    }
    with _connect(project_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = conn.execute(
            "SELECT * FROM freezone_agent_product_operations WHERE operation_id = ?",
            (operation_id,),
        ).fetchone()
        if current is None:
            raise ValueError("agent product operation not found")
        payload = _payload(current)
        if payload["status"] in TERMINAL_STATUSES:
            raise AgentProductOperationTerminal(payload["status"])
        existing = payload["model_evidence"]
        if existing:
            # A replay observes the same execution at a different time.
            if existing != {**evidence, "executed_at": existing.get("executed_at")}:
                raise ValueError(
                    "agent product operation is bound to another model execution"
                )
            return payload
        now = time.time()
        conn.execute(
            """
            UPDATE freezone_agent_product_operations
               SET model_evidence_json = ?, updated_at = ?
             WHERE operation_id = ?
            """,
            (
                json.dumps(evidence, ensure_ascii=False, separators=(",", ":")),
                now,
                operation_id,
            ),
        )
        if str(compiled_prompt or "").strip():
            conn.execute(
                """
                INSERT OR IGNORE INTO freezone_recipe_model_prompts (
                    operation_id, model_call_id, prompt, created_at
                ) VALUES (?, ?, ?, ?)
                """,
                (operation_id, clean_model_call_id, compiled_prompt, now),
            )
        row = conn.execute(
            "SELECT * FROM freezone_agent_product_operations WHERE operation_id = ?",
            (operation_id,),
        ).fetchone()
    assert row is not None
    return _payload(row)


def read_recipe_model_prompt(*, project_dir: Path, operation_id: str) -> str:
    """Return the Recipe compiler prompt bound to the operation's model execution."""
    with _connect(project_dir) as conn:
        row = conn.execute(
            """
            SELECT p.prompt, p.model_call_id, o.model_evidence_json
              FROM freezone_recipe_model_prompts AS p
              JOIN freezone_agent_product_operations AS o
                ON o.operation_id = p.operation_id
             WHERE p.operation_id = ?
            """,
            (operation_id,),
        ).fetchone()
    if row is None:
        return ""
    evidence = _json_object(row["model_evidence_json"])
    if (
        evidence.get("source") != "server_recipe_compiler"
        or evidence.get("compile_mode") != "model"
        or evidence.get("model_call_id") != row["model_call_id"]
    ):
        return ""
    return str(row["prompt"] or "")


def _is_recipe_direct_audio_receipt(
    conn: sqlite3.Connection, operation: dict[str, Any], result: dict[str, Any]
) -> bool:
    metadata = operation["metadata"]
    if not (
        operation["product_kind"] == "recipe_result"
        and metadata.get("recipe_id") == DIRECT_VOICE_RECIPE_ID
        and result.get("kind") == "recipe_result"
        and result.get("workflow_run_id") == metadata.get("workflow_run_id")
        and result.get("node_id") == metadata.get("node_id")
        and result.get("recipe_id") == DIRECT_VOICE_RECIPE_ID
        and bool(result.get("id"))
    ):
        return False
    linked_action = conn.execute(
        """SELECT job_id, task_type, recipe_id, recipe_version
           FROM workflow_run_actions
           WHERE run_id = ? AND node_id = ? AND product_operation_id = ?""",
        (result["workflow_run_id"], result["node_id"], operation["operation_id"]),
    ).fetchone()
    return bool(
        linked_action
        and linked_action["job_id"] == result["id"]
        and linked_action["task_type"] == "freezone_audio_speech"
        and linked_action["recipe_id"] == DIRECT_VOICE_RECIPE_ID
        and linked_action["recipe_version"] == metadata.get("recipe_version")
    )


def is_recipe_direct_audio_receipt(
    *, project_dir: Path, operation: dict[str, Any]
) -> bool:
    """Revalidate a persisted direct TTS receipt against its server-claimed action."""
    with _connect(project_dir) as conn:
        return _is_recipe_direct_audio_receipt(
            conn, operation, operation.get("result_ref") or {}
        )


def finish_agent_product_operation(
    *,
    project_dir: Path,
    operation_id: str,
    outcome: str,
    expected_task_id: str,
    result_ref: dict[str, Any] | None = None,
    server_recipe_compile: bool = False,
    server_recipe_direct_audio: bool = False,
    keep_pending_if_model_executed: bool = False,
    workflow_attempt: dict[str, str] | None = None,
    connection: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Write an operation outcome in one transaction.

    With ``keep_pending_if_model_executed``, a cancelled/failed outcome is not
    written when the operation already holds model execution evidence; the
    operation stays pending and ``AgentProductSettlementPending`` is raised so
    the caller keeps the reservation for reconciliation. The check runs inside
    the write transaction, so evidence recorded after the caller's own read is
    still seen.

    Workflow draft delivery may supply its authenticated tool attempt and share
    the caller's transaction with the draft insert.
    """
    status = str(outcome or "").strip()
    if status not in PENDING_STATUSES | TERMINAL_STATUSES:
        raise ValueError("invalid agent product operation outcome")
    with (nullcontext(connection) if connection is not None else _connect(project_dir)) as conn:
        if connection is None:
            conn.execute("BEGIN IMMEDIATE")
        current = conn.execute(
            "SELECT * FROM freezone_agent_product_operations WHERE operation_id = ?",
            (operation_id,),
        ).fetchone()
        if current is None:
            raise ValueError("agent product operation not found")
        payload = _payload(current)
        if payload["task_id"] != str(expected_task_id or "").strip():
            raise ValueError("agent product operation task identity mismatch")
        result = result_ref if isinstance(result_ref, dict) else {}
        recipe_delivery = is_recipe_compile_receipt(
            payload["product_kind"], operation_id, result
        )
        direct_audio_delivery = (
            server_recipe_direct_audio
            and _is_recipe_direct_audio_receipt(conn, payload, result)
        )
        if result.get("kind") == "recipe_compile_result" and (
            not server_recipe_compile or not recipe_delivery or status != "delivered"
        ):
            raise ValueError("Recipe compile receipts require trusted server delivery")
        if payload["status"] in TERMINAL_STATUSES:
            if payload["status"] != status:
                raise ValueError(
                    "agent product operation already has another terminal outcome"
                )
            if payload["result_ref"] != result:
                raise ValueError(
                    "agent product operation terminal result reference mismatch"
                )
            return payload
        evidence = payload["model_evidence"]
        if workflow_attempt is not None:
            if (
                payload["product_kind"] != "workflow_result"
                or status != "delivered"
                or result.get("kind") != "workflow_draft"
            ):
                raise ValueError("workflow tool attempt requires workflow draft delivery")
            call_id = workflow_attempt["id"]
            turn_id = workflow_attempt["turn_id"]
            evidence = {
                "model_call_id": f"agent-turn:{turn_id}:workflow-tool:{call_id}",
                "tool_call_id": call_id,
                "turn_id": turn_id,
                "executed_at": time.time(),
                "source": "hosted_workflow_tool",
            }
        if (
            keep_pending_if_model_executed
            and status in {"cancelled", "failed"}
            and evidence.get("model_call_id")
        ):
            raise AgentProductSettlementPending(
                operation_id=operation_id, status=payload["status"]
            )
        if status == "delivered":
            if (
                not recipe_delivery
                and not direct_audio_delivery
                and (
                    not evidence.get("model_call_id") or not evidence.get("executed_at")
                )
            ):
                raise ValueError(
                    "delivered result requires trusted model execution evidence"
                )
            if (
                payload["product_kind"] == "recipe_result"
                and not recipe_delivery
                and not direct_audio_delivery
                and evidence.get("compile_mode") != "model"
            ):
                raise ValueError(
                    "delivered Recipe result requires a model Recipe compilation"
                )
            if not result.get("kind") or not result.get("id"):
                raise ValueError(
                    "delivered result requires a durable product result reference"
                )
        now = time.time()
        conn.execute(
            """
            UPDATE freezone_agent_product_operations
               SET status = ?, model_evidence_json = ?, result_ref_json = ?,
                   updated_at = ?, completed_at = ?
             WHERE operation_id = ?
            """,
            (
                status,
                json.dumps(evidence, ensure_ascii=False, separators=(",", ":")),
                json.dumps(result, ensure_ascii=False, separators=(",", ":")),
                now,
                now if status in TERMINAL_STATUSES else None,
                operation_id,
            ),
        )
        row = conn.execute(
            "SELECT * FROM freezone_agent_product_operations WHERE operation_id = ?",
            (operation_id,),
        ).fetchone()
    assert row is not None
    return _payload(row)


def workflow_operation_matches(ctx, run, action, operation) -> bool:
    if not operation or operation.get("project_id") != ctx.project_id:
        return False
    ref = operation.get("result_ref") or {}
    metadata = operation.get("metadata") or {}
    return (
        operation.get("operation_id") == action.get("product_operation_id")
        and operation.get("canvas_id") == run["canvas_id"]
        and operation.get("product_kind") == "recipe_result"
        and operation.get("task_type") == PRODUCT_TASK_TYPES["recipe_result"]
        and (not operation.get("artifact_id") or operation["artifact_id"] == action["node_id"])
        and (not metadata.get("workflow_run_id") or metadata["workflow_run_id"] == run["run_id"])
        and (not ref.get("workflow_run_id") or ref["workflow_run_id"] == run["run_id"])
        and (not ref.get("node_id") or ref["node_id"] == action["node_id"])
    )


def matched_product_task(ctx, operation, task) -> bool:
    return bool(
        operation and task and operation.get("project_id") == ctx.project_id
        and operation.get("task_id") and getattr(task, "task_id", None) == operation["task_id"]
        and getattr(task, "project_id", ctx.project_id) in ("", ctx.project_id)
        and getattr(task, "scope", operation["operation_id"]) in (None, "", operation["operation_id"])
        and getattr(task, "task_type", operation["task_type"]) == operation["task_type"]
    )


async def product_reservation(ctx, operation, task, manager) -> str | None:
    """Return a verified reservation, an authoritative no-charge decision, or None to retry."""
    from novelvideo.freezone.workflow_diagnostics import log_workflow_error
    from novelvideo.ports import get_usage_meter
    from novelvideo.ports.usage import VerifiedTaskSettlementIdentity

    meta = task.metadata or {}
    saved = meta.get("feature_credit_reservation_id") or meta.get("feature_credit_charge_id")
    if saved:
        return str(saved)
    if meta.get("feature_credit_applicability") == "not_applicable":
        return ""
    try:
        resolution = await get_usage_meter().resolve_feature_credit_reservation(
            VerifiedTaskSettlementIdentity(
                root_task_id=operation.get("root_task_id") or task.task_id, project_id=ctx.project_id,
                requester_user_id=getattr(task, "requester_user_id", ""),
                task_type=operation["task_type"], episode=getattr(task, "episode", 0),
                beat_num=getattr(task, "beat_num", None), scope=operation["operation_id"],
                feature_key=meta.get("billing_feature_key") or "",
            )
        )
        if resolution.outcome == "not_applicable":
            return ""
        if resolution.outcome == "resolved" and resolution.reservation_id and manager.update_task_metadata_for_project(
            ctx, operation["task_type"], 0, scope=operation["operation_id"], expected_task_id=task.task_id,
            metadata={"feature_credit_reservation_id":resolution.reservation_id},
        ):
            return resolution.reservation_id
        raise ValueError("reservation ownership is unresolved")
    except Exception as exc:
        log_workflow_error("resolve_product_reservation", exc, include_message=False)
        return None


def product_settlement_complete(operation, task) -> bool:
    metadata = task.metadata or {}
    reservation = metadata.get("feature_credit_reservation_id") or metadata.get("feature_credit_charge_id")
    if operation["status"] == "delivered":
        ref = operation.get("result_ref") or {}
        return bool(ref.get("id") and ref.get("kind") and task.status == "completed" and (
            (reservation and metadata.get("feature_credit_confirmed_reservation_id") == reservation
             and metadata.get("feature_credit_confirm_state") == "completed")
            or (not reservation and metadata.get("feature_credit_applicability") == "not_applicable"
                and metadata.get("settlement_status") in {"reconciled", "not_applicable"})
        ))
    expected_state = operation["status"]
    return bool(expected_state in {"failed", "cancelled"} and task.status == expected_state and (
        (reservation and metadata.get("feature_credit_refunded_reservation_id") == reservation
         and metadata.get("settlement_status") == "refunded")
        or (not reservation and metadata.get("feature_credit_applicability") == "not_applicable"
            and metadata.get("settlement_status") == "not_applicable")
    ))


async def terminalize_undelivered_agent_product_task(
    *, ctx: Any, operation: dict[str, Any]
) -> None:
    """Project a failed/cancelled product operation to its task and refund it."""
    outcome = str(operation.get("status") or "")
    if outcome not in {"failed", "cancelled"}:
        return
    task_type = str(operation.get("task_type") or "")
    operation_id = str(operation.get("operation_id") or "")
    expected_task_id = str(operation.get("task_id") or "")
    if (
        operation.get("project_id") != getattr(ctx, "project_id", None)
        or PRODUCT_TASK_TYPES.get(operation.get("product_kind")) != task_type
        or not operation_id
        or not expected_task_id
    ):
        return
    manager = get_task_manager()
    task = manager.get_task_for_project(ctx, task_type, 0, scope=operation_id)
    if not matched_product_task(ctx, operation, task) or product_settlement_complete(operation, task):
        return
    metadata = task.metadata if isinstance(task.metadata, dict) else {}
    if task.status == "completed" or metadata.get("settlement_status") == "refund_conflict":
        return  # Conflicting terminal receipts require manual resolution.
    if task.status in {"failed", "cancelled"} and task.status != outcome:
        return
    reservation_id = await product_reservation(ctx, operation, task, manager)
    if reservation_id is None:
        return
    settlement_status = "not_applicable"
    if reservation_id:
        settlement = await refund_undelivered_feature_credit_reservation(
            reservation_id,
            metadata={
                "source": f"agent_product_{outcome}",
                "operation_id": operation_id,
                "business_outcome": outcome,
            },
        )
        settlement_status = (
            "refunded"
            if settlement.completed
            else "refund_pending" if settlement.accepted or settlement.retryable else "refund_conflict"
        )
    task_metadata = {
        "operation_status": outcome,
        "settlement_status": settlement_status,
        "error_code": None,
    }
    if not reservation_id:
        task_metadata["feature_credit_applicability"] = "not_applicable"
    if settlement_status == "refunded":
        task_metadata["feature_credit_refunded_reservation_id"] = reservation_id
    if task.status in {"failed", "cancelled"}:
        manager.update_task_metadata_for_project(
            ctx, task_type, 0, scope=operation_id, metadata=task_metadata, expected_task_id=expected_task_id,
        )
        return
    if settlement_status == "refund_pending":
        # Closing the task would end the retries: this function skips closed
        # tasks. Leave it open so the next call attempts the refund again.
        manager.update_task_metadata_for_project(
            ctx,
            task_type,
            0,
            scope=operation_id,
            metadata=task_metadata,
            expected_task_id=expected_task_id,
        )
        return
    if outcome == "cancelled":
        manager.update_progress_for_project(
            ctx,
            task_type,
            0,
            scope=operation_id,
            progress=task.progress,
            current_task=lmsg("tasks.progress.cancelled", "任务已取消"),
            metadata=task_metadata,
            status="cancelled",
            expected_task_id=expected_task_id,
        )
        return
    manager.fail_task_for_project(
        ctx,
        task_type,
        0,
        scope=operation_id,
        error="Agent 产品未交付",
        current_task=lmsg(
            "tasks.progress.agentProductDeliveryFailed",
            "Agent 产品交付失败",
        ),
        metadata=task_metadata,
        expected_task_id=expected_task_id,
    )


async def cancel_pending_agent_product_operation(
    *, project_dir: Path, ctx: Any, operation_id: str
) -> dict[str, Any] | None:
    """Cancel one still-pending turn-owned operation and settle its task."""
    operation = read_agent_product_operation(
        project_dir=project_dir,
        operation_id=operation_id,
    )
    if operation is None or operation.get("status") in TERMINAL_STATUSES:
        return operation
    if operation.get("status") not in PENDING_STATUSES:
        raise ValueError("agent product operation is not pending")
    cancelled = finish_agent_product_operation(
        project_dir=project_dir,
        operation_id=operation_id,
        outcome="cancelled",
        expected_task_id=str(operation.get("task_id") or ""),
    )
    await terminalize_undelivered_agent_product_task(ctx=ctx, operation=cancelled)
    return cancelled


def save_agent_generation_session(
    *,
    project_dir: Path,
    generation_session_id: str,
    project_id: str,
    canvas_id: str,
    manifest: dict[str, Any],
    draft: dict[str, Any],
) -> dict[str, Any]:
    session_id = str(generation_session_id or "").strip()
    if not session_id:
        raise ValueError("generation_session_id is required")
    now = time.time()
    with _connect(project_dir) as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT project_id FROM freezone_agent_generation_sessions WHERE generation_session_id = ?",
            (session_id,),
        ).fetchone()
        if existing is not None and str(existing["project_id"]) != str(project_id):
            raise ValueError("generation session belongs to another project")
        conn.execute(
            """
            INSERT INTO freezone_agent_generation_sessions(
                generation_session_id, project_id, canvas_id, manifest_json,
                draft_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(generation_session_id) DO UPDATE SET
                canvas_id = excluded.canvas_id,
                manifest_json = excluded.manifest_json,
                draft_json = excluded.draft_json,
                updated_at = excluded.updated_at
            """,
            (
                session_id,
                project_id,
                canvas_id,
                json.dumps(manifest, ensure_ascii=False, separators=(",", ":")),
                json.dumps(draft, ensure_ascii=False, separators=(",", ":")),
                now,
                now,
            ),
        )
    return {
        "generation_session_id": session_id,
        "project_id": project_id,
        "canvas_id": canvas_id,
        "manifest": deepcopy(manifest),
        "draft": deepcopy(draft),
        "updated_at": now,
    }


def read_agent_generation_session(
    *, project_dir: Path, generation_session_id: str
) -> dict[str, Any] | None:
    session_id = str(generation_session_id or "").strip()
    if not session_id:
        raise ValueError("generation_session_id is required")
    with _connect(project_dir) as conn:
        row = conn.execute(
            "SELECT * FROM freezone_agent_generation_sessions WHERE generation_session_id = ?",
            (session_id,),
        ).fetchone()
    if row is None:
        return None
    return {
        "generation_session_id": session_id,
        "project_id": row["project_id"],
        "canvas_id": row["canvas_id"],
        "manifest": _json_object(row["manifest_json"]),
        "draft": _json_object(row["draft_json"]),
        "created_at": float(row["created_at"]),
        "updated_at": float(row["updated_at"]),
    }
