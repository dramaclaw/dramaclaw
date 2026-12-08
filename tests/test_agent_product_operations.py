from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import pytest

from novelvideo.freezone.agent_product_operations import (
    AgentProductSettlementPending,
    bind_agent_product_model_execution,
    bind_agent_product_task,
    create_agent_product_operation,
    finish_agent_product_operation,
    read_agent_generation_session,
    read_agent_product_operation,
    save_agent_generation_session,
)
from novelvideo.i18n_message import message_payload


def _create(project_dir, *, key="stable-key", kind="workflow_result"):
    return create_agent_product_operation(
        project_dir=project_dir,
        project_id="project-a",
        product_kind=kind,
        idempotency_key=key,
        generation_session_id="generation-a",
        canvas_id="canvas-a",
        artifact_id="artifact-a",
        metadata={"source": "agent"},
    )


def _workflow_tool_args(operation_id, *, exact_plan=False):
    if exact_plan:
        return {
            "operation_id": operation_id,
            "plan": {
                "schema_version": "freezone_workflow_plan.v1",
                "skill": {"id": "video-ad", "version": "1.0.0"},
                "nodes": [{
                    "id": "intro",
                    "node_type": "textAnnotationNode",
                    "data": {
                        "displayName": "Intro",
                        "content": "Intro",
                        "workflowCatalog": {"recipeId": "intro"},
                    },
                }],
                "edges": [],
            },
        }
    return {
        "operation_id": operation_id,
        "intent": {
            "schema_version": "freezone_workflow_intent.v1",
            "skill_id": "video-ad",
            "user_goal": "Create a clip",
        },
    }


def test_agent_product_operation_is_durable_and_idempotent(tmp_path):
    first = _create(tmp_path)
    second = _create(tmp_path)

    assert second["operation_id"] == first["operation_id"]
    assert second["status"] == "admitting"
    assert (
        read_agent_product_operation(
            project_dir=tmp_path, operation_id=first["operation_id"]
        )
        == second
    )


def test_workflow_result_requires_canvas_and_rejects_canvas_rebinding(tmp_path):
    with pytest.raises(ValueError, match="canvas_id is required"):
        create_agent_product_operation(
            project_dir=tmp_path,
            project_id="project-a",
            product_kind="workflow_result",
            idempotency_key="missing-canvas",
            generation_session_id="generation-a",
            artifact_id="video-ad@1",
        )

    _create(tmp_path, key="canvas-bound")
    with pytest.raises(ValueError, match="bound to another operation"):
        create_agent_product_operation(
            project_dir=tmp_path,
            project_id="project-a",
            product_kind="workflow_result",
            idempotency_key="canvas-bound",
            generation_session_id="generation-a",
            canvas_id="canvas-b",
            artifact_id="artifact-a",
            metadata={"source": "agent"},
        )


@pytest.mark.parametrize(
    "mode", ["timeout_fallback", "memory_cache", "persistent_cache", "deterministic"]
)
def test_server_recipe_delivery_is_immutable_and_requires_server_authority(
    tmp_path, mode
):
    operation = _create(tmp_path, kind="recipe_result")
    operation_id = operation["operation_id"]
    bind_agent_product_task(
        project_dir=tmp_path,
        operation_id=operation_id,
        task_id="task-a",
        root_task_id="task-a",
    )
    receipt = {
        "kind": "recipe_compile_result",
        "id": operation_id,
        "reason": mode,
        "content": "usable prompt",
    }
    kwargs = {
        "project_dir": tmp_path,
        "operation_id": operation_id,
        "outcome": "delivered",
        "expected_task_id": "task-a",
        "result_ref": receipt,
    }
    with pytest.raises(ValueError, match="trusted server delivery"):
        finish_agent_product_operation(**kwargs)
    delivered = finish_agent_product_operation(**kwargs, server_recipe_compile=True)
    assert delivered["model_evidence"] == {}
    assert delivered["status"] == "delivered"
    assert (
        finish_agent_product_operation(**kwargs, server_recipe_compile=True)
        == delivered
    )
    with pytest.raises(ValueError, match="result reference mismatch"):
        finish_agent_product_operation(
            **{**kwargs, "result_ref": {**receipt, "content": "different"}},
            server_recipe_compile=True,
        )


@pytest.mark.parametrize("kind", ["recipe_result", "workflow_result"])
@pytest.mark.parametrize(
    "bad_field,value",
    [
        ("content", "   "),
        ("reason", "unknown"),
        ("id", "another-operation"),
    ],
)
def test_invalid_server_recipe_receipt_cannot_be_delivered(
    tmp_path, kind, bad_field, value
):
    operation = _create(tmp_path, kind=kind)
    operation_id = operation["operation_id"]
    bind_agent_product_task(
        project_dir=tmp_path,
        operation_id=operation_id,
        task_id="task-a",
        root_task_id="task-a",
    )
    receipt = {
        "kind": "recipe_compile_result",
        "id": operation_id,
        "reason": "timeout_fallback",
        "content": "usable prompt",
        bad_field: value,
    }
    with pytest.raises(ValueError, match="trusted server delivery"):
        finish_agent_product_operation(
            project_dir=tmp_path,
            operation_id=operation_id,
            outcome="delivered",
            expected_task_id="task-a",
            result_ref=receipt,
            server_recipe_compile=True,
        )


def test_agent_product_operation_rejects_idempotency_key_rebinding(tmp_path):
    _create(tmp_path)

    with pytest.raises(ValueError, match="bound to another operation"):
        create_agent_product_operation(
            project_dir=tmp_path,
            project_id="project-a",
            product_kind="recipe_result",
            idempotency_key="stable-key",
            generation_session_id="generation-a",
            artifact_id="artifact-a",
        )


def test_delivered_operation_requires_execution_evidence_and_result(tmp_path):
    operation = _create(tmp_path)
    bound = bind_agent_product_task(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        task_id="task-a",
        root_task_id="task-a",
    )
    assert bound["status"] == "reserved"

    with pytest.raises(ValueError, match="execution evidence"):
        finish_agent_product_operation(
            project_dir=tmp_path,
            operation_id=operation["operation_id"],
            outcome="delivered",
            expected_task_id="task-a",
            result_ref={"kind": "workflow_draft", "id": "draft-a"},
        )

    bind_agent_product_model_execution(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        model_call_id="response-a",
        executed_at=1.0,
        source="server_observed_agent_turn",
    )

    delivered = finish_agent_product_operation(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        outcome="delivered",
        expected_task_id="task-a",
        result_ref={"kind": "workflow_draft", "id": "draft-a"},
    )
    repeated = finish_agent_product_operation(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        outcome="delivered",
        expected_task_id="task-a",
        result_ref={"kind": "workflow_draft", "id": "draft-a"},
    )

    assert delivered["status"] == "delivered"
    assert repeated == delivered

    with pytest.raises(ValueError, match="result reference mismatch"):
        finish_agent_product_operation(
            project_dir=tmp_path,
            operation_id=operation["operation_id"],
            outcome="delivered",
            expected_task_id="task-a",
            result_ref={"kind": "workflow_draft", "id": "different-draft"},
        )


def test_terminal_operation_requires_a_new_generation_attempt(tmp_path):
    operation = _create(tmp_path, key="completed-attempt", kind="workflow_generate")
    bind_agent_product_task(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        task_id="task-a",
        root_task_id="task-a",
    )
    bind_agent_product_model_execution(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        model_call_id="response-a",
        executed_at=1.0,
        source="server_observed_agent_turn",
    )
    finish_agent_product_operation(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        outcome="delivered",
        expected_task_id="task-a",
        result_ref={"kind": "workflow_skill_definition", "id": "skill-a"},
    )

    with pytest.raises(ValueError, match="new generation_attempt_id"):
        _create(tmp_path, key="completed-attempt", kind="workflow_generate")


@pytest.mark.asyncio
async def test_cancel_pending_operation_terminalizes_task_and_refunds_reservation(
    tmp_path, monkeypatch
):
    from novelvideo.freezone import agent_product_operations as operations

    operation = _create(tmp_path, key="cancel-awaiting-user")
    operation = bind_agent_product_task(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        task_id="task-a",
        root_task_id="task-a",
    )
    task = SimpleNamespace(
        task_id="task-a",
        task_type=operation["task_type"],
        status="running",
        progress=0.01,
        metadata={
            "error_code": "AGENT_PRODUCT_SETTLEMENT_PENDING",
            "feature_credit_reservation_id": "reservation-a",
        },
    )
    updates = []

    class Manager:
        def get_task_for_project(self, *_args, **_kwargs):
            return task

        def update_progress_for_project(self, *_args, **kwargs):
            updates.append(kwargs)
            task.status = kwargs["status"]

    refunds = []

    async def refund(reservation_id, *, metadata):
        refunds.append((reservation_id, metadata))
        return SimpleNamespace(accepted=True, retryable=False, completed=True)

    monkeypatch.setattr(operations, "get_task_manager", lambda: Manager(), raising=False)
    monkeypatch.setattr(
        operations,
        "refund_undelivered_feature_credit_reservation",
        refund,
        raising=False,
    )

    cancelled = await operations.cancel_pending_agent_product_operation(
        project_dir=tmp_path,
        ctx=SimpleNamespace(project_id="project-a"),
        operation_id=operation["operation_id"],
    )

    assert cancelled["status"] == "cancelled"
    assert task.status == "cancelled"
    assert updates[0]["expected_task_id"] == "task-a"
    assert updates[0]["metadata"]["settlement_status"] == "refunded"
    assert message_payload(updates[0]["current_task"]) == {
        "code": "tasks.progress.cancelled"
    }
    assert refunds == [
        (
            "reservation-a",
            {
                "source": "agent_product_cancelled",
                "operation_id": operation["operation_id"],
                "business_outcome": "cancelled",
            },
        )
    ]


@pytest.mark.asyncio
async def test_failed_operation_terminalizes_task_with_localized_progress(monkeypatch):
    from novelvideo.freezone import agent_product_operations as operations

    task = SimpleNamespace(
        task_id="task-a",
        status="running",
        metadata={},
    )
    failures = []

    class Manager:
        def get_task_for_project(self, *_args, **_kwargs):
            return task

        def fail_task_for_project(self, *_args, **kwargs):
            failures.append(kwargs)

    monkeypatch.setattr(operations, "get_task_manager", lambda: Manager())

    await operations.terminalize_undelivered_agent_product_task(
        ctx=SimpleNamespace(project_id="project-a"),
        operation={
            "status": "failed",
            "product_kind": "workflow_result",
            "task_type": "freezone_agent_workflow_result",
            "project_id": "project-a",
            "operation_id": "agent_product_failed",
            "task_id": "task-a",
        },
    )

    assert message_payload(failures[0]["current_task"]) == {
        "code": "tasks.progress.agentProductDeliveryFailed"
    }


@pytest.mark.asyncio
async def test_cancel_pending_operation_preserves_delivered_operation(
    tmp_path, monkeypatch
):
    from novelvideo.freezone import agent_product_operations as operations

    operation = _create(tmp_path, key="already-delivered")
    operation = bind_agent_product_task(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        task_id="task-a",
        root_task_id="task-a",
    )
    bind_agent_product_model_execution(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        model_call_id="model-call-a",
        executed_at=1.0,
        source="server_observed_agent_turn",
    )
    delivered = finish_agent_product_operation(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        outcome="delivered",
        expected_task_id="task-a",
        result_ref={"kind": "workflow_skill_definition", "id": "skill-a"},
    )

    async def unexpected_terminalize(**_kwargs):
        raise AssertionError("delivered operations must not be terminalized again")

    monkeypatch.setattr(
        operations,
        "terminalize_undelivered_agent_product_task",
        unexpected_terminalize,
    )

    result = await operations.cancel_pending_agent_product_operation(
        project_dir=tmp_path,
        ctx=SimpleNamespace(project_id="project-a"),
        operation_id=operation["operation_id"],
    )

    assert result == delivered
    assert result["status"] == "delivered"


def test_recipe_delivery_requires_fresh_model_compile_evidence(tmp_path):
    operation = _create(tmp_path, key="recipe-key", kind="recipe_result")
    bind_agent_product_task(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        task_id="task-recipe",
        root_task_id="task-recipe",
    )
    bind_agent_product_model_execution(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        model_call_id="cached-result",
        executed_at=1.0,
        source="server_recipe_compiler",
        compile_mode="memory_cache",
    )

    with pytest.raises(ValueError, match="model Recipe compilation"):
        finish_agent_product_operation(
            project_dir=tmp_path,
            operation_id=operation["operation_id"],
            outcome="delivered",
            expected_task_id="task-recipe",
            result_ref={"kind": "recipe_result", "id": "result-a"},
        )


@pytest.mark.parametrize("pending", ["accepted", "submitted", "running"])
def test_late_provider_states_remain_non_terminal(tmp_path, pending):
    operation = _create(tmp_path, key=f"key-{pending}", kind="recipe_result")
    bind_agent_product_task(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        task_id=f"task-{pending}",
        root_task_id=f"task-{pending}",
    )

    result = finish_agent_product_operation(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        outcome=pending,
        expected_task_id=f"task-{pending}",
    )

    assert result["status"] == pending
    assert result["completed_at"] is None


def test_generation_manifest_and_draft_survive_process_memory_loss(tmp_path):
    saved = save_agent_generation_session(
        project_dir=tmp_path,
        generation_session_id="generation-a",
        project_id="project-a",
        canvas_id="canvas-a",
        manifest={"artifact_mode": "recipe_only", "recipes": [{"id": "recipe-a"}]},
        draft={"recipes": {"0": {"id": "recipe-a"}}},
    )
    loaded = read_agent_generation_session(
        project_dir=tmp_path, generation_session_id="generation-a"
    )

    assert loaded is not None
    assert loaded["manifest"] == saved["manifest"]
    assert loaded["draft"] == saved["draft"]


@pytest.mark.asyncio
async def test_invalid_workflow_plan_does_not_claim_operation(tmp_path, monkeypatch):
    from novelvideo.chat import dramaclaw_mcp, service

    def unexpected_diagnostics(*args, **kwargs):
        pytest.fail("the chat observer must not build tool diagnostics")

    monkeypatch.setattr(dramaclaw_mcp, "_tool_validation_error", unexpected_diagnostics)
    operation = _create(tmp_path)
    operation_id = operation["operation_id"]
    event = SimpleNamespace(
        type="tool_started",
        name="freezone_prepare_workflow",
        turn_id="turn-a",
        call_id="invalid-call",
        input={"operation_id": operation_id, "plan": "a plain string"},
    )
    await service._bind_server_observed_agent_product_execution(
        event, project_dir=tmp_path, project_state_dir=tmp_path
    )
    assert read_agent_product_operation(
        project_dir=tmp_path, operation_id=operation_id
    )["model_evidence"] == {}

    event.call_id = "corrected-call"
    event.input = _workflow_tool_args(operation_id, exact_plan=True)
    await service._bind_server_observed_agent_product_execution(
        event, project_dir=tmp_path, project_state_dir=tmp_path
    )
    assert read_agent_product_operation(
        project_dir=tmp_path, operation_id=operation_id
    )["model_evidence"]["tool_call_id"] == "corrected-call"


def test_model_execution_replay_keeps_original_timestamp(tmp_path):
    operation = _create(tmp_path)
    binding = {
        "project_dir": tmp_path,
        "operation_id": operation["operation_id"],
        "model_call_id": "agent-turn:a:tool:b",
        "source": "server_observed_agent_turn",
    }

    first = bind_agent_product_model_execution(**binding, executed_at=1.0)
    replay = bind_agent_product_model_execution(**binding, executed_at=2.0)

    assert replay == first
    assert replay["model_evidence"]["executed_at"] == 1.0


@pytest.mark.asyncio
async def test_cancelled_workflow_observation_does_not_count_as_failure(tmp_path, monkeypatch):
    from novelvideo.chat import evidence_metrics, service

    metrics = []
    monkeypatch.setattr(evidence_metrics, "observe", metrics.append)
    operation_id = _create(tmp_path)["operation_id"]
    cancelled = finish_agent_product_operation(
        project_dir=tmp_path, operation_id=operation_id, outcome="cancelled",
        expected_task_id="",
    )
    await service._bind_server_observed_agent_product_execution(
        SimpleNamespace(
            type="tool_started", name="freezone_prepare_workflow_draft", turn_id="late",
            call_id="late-call",
            input=_workflow_tool_args(operation_id),
        ),
        project_dir=tmp_path, project_state_dir=tmp_path,
    )
    assert metrics == []
    assert read_agent_product_operation(
        project_dir=tmp_path, operation_id=operation_id
    ) == cancelled


@pytest.mark.asyncio
async def test_admission_tool_call_is_not_model_generation_evidence(tmp_path):
    from novelvideo.chat import service

    operation = _create(tmp_path, key="observed-turn")
    await service._bind_server_observed_agent_product_execution(
        SimpleNamespace(
            type="tool_updated",
            name="freezone_begin_agent_product_generation",
            status="completed",
            error=None,
            turn_id="turn-a",
            call_id="call-a",
            input={"operation_id": operation["operation_id"]},
            structured={"ok": True, "operation_id": operation["operation_id"]},
            output=None,
        ),
        project_dir=tmp_path,
        project_state_dir=tmp_path,
    )

    stored = read_agent_product_operation(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
    )
    assert not stored["model_evidence"]


@pytest.mark.asyncio
async def test_admission_cannot_deliver_until_result_tool_binds_evidence(tmp_path):
    from novelvideo.chat import service

    operation = _create(tmp_path, key="admission-then-result")
    bind_agent_product_task(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        task_id="task-a",
        root_task_id="task-a",
    )

    await service._bind_server_observed_agent_product_execution(
        SimpleNamespace(
            type="tool_updated",
            name="freezone_begin_agent_product_generation",
            status="completed",
            error=None,
            turn_id="turn-admission",
            call_id="call-admission",
            input={"operation_id": operation["operation_id"]},
            structured={"ok": True, "operation_id": operation["operation_id"]},
            output=None,
        ),
        project_dir=tmp_path,
        project_state_dir=tmp_path,
    )

    with pytest.raises(ValueError, match="execution evidence"):
        finish_agent_product_operation(
            project_dir=tmp_path,
            operation_id=operation["operation_id"],
            outcome="delivered",
            expected_task_id="task-a",
            result_ref={"kind": "workflow_draft", "id": "draft-a"},
        )

    await service._bind_server_observed_agent_product_execution(
        SimpleNamespace(
            type="tool_started",
            name="freezone_prepare_workflow_draft",
            status="pending",
            error=None,
            turn_id="turn-result",
            call_id="call-result",
            input=_workflow_tool_args(operation["operation_id"]),
            structured=None,
            output=None,
        ),
        project_dir=tmp_path,
        project_state_dir=tmp_path,
    )

    delivered = finish_agent_product_operation(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        outcome="delivered",
        expected_task_id="task-a",
        result_ref={"kind": "workflow_draft", "id": "draft-a"},
    )
    repeated = finish_agent_product_operation(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        outcome="delivered",
        expected_task_id="task-a",
        result_ref={"kind": "workflow_draft", "id": "draft-a"},
    )

    assert delivered["model_evidence"]["tool_call_id"] == "call-result"
    assert delivered["model_evidence"]["turn_id"] == "turn-result"
    assert repeated == delivered


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "error", "structured"),
    [
        ("running", None, None),
        ("completed", None, {"ok": False}),
        ("failed", "provider error", {"ok": False}),
    ],
)
async def test_unsuccessful_result_update_does_not_bind_model_evidence(
    tmp_path, status, error, structured
):
    from novelvideo.chat import service

    operation = _create(tmp_path, key=f"result-{status}-{bool(error)}")
    await service._bind_server_observed_agent_product_execution(
        SimpleNamespace(
            type="tool_updated",
            name="freezone_prepare_workflow_draft",
            status=status,
            error=error,
            turn_id="turn-result",
            call_id="call-result",
            input={"operation_id": operation["operation_id"], "intent": {"title": "A"}},
            structured=structured,
            output=None,
        ),
        project_dir=tmp_path,
        project_state_dir=tmp_path,
    )

    stored = read_agent_product_operation(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
    )
    assert not stored["model_evidence"]


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", [
    "freezone_prepare_workflow", "freezone_prepare_workflow_draft",
    "freezone_prepare_workflow_plan_draft",
])
async def test_workflow_result_tool_binds_server_observed_model_execution(
    tmp_path, tool_name, monkeypatch
):
    import threading

    from novelvideo.chat import dramaclaw_mcp, service

    loop_thread = threading.get_ident()
    validation_threads = []
    validate = dramaclaw_mcp.workflow_draft_arguments_are_valid

    def record_validation_thread(name, arguments):
        validation_threads.append(threading.get_ident())
        return validate(name, arguments)

    monkeypatch.setattr(
        dramaclaw_mcp, "workflow_draft_arguments_are_valid", record_validation_thread
    )
    operation = _create(tmp_path, key="observed-workflow-result")
    await service._bind_server_observed_agent_product_execution(
        SimpleNamespace(
            type="tool_started",
            name=tool_name,
            status="pending",
            error=None,
            turn_id="turn-a",
            call_id="call-result",
            input=_workflow_tool_args(
                operation["operation_id"],
                exact_plan=tool_name == "freezone_prepare_workflow_plan_draft",
            ),
            structured=None,
            output=None,
        ),
        project_dir=tmp_path,
        project_state_dir=tmp_path,
    )

    stored = read_agent_product_operation(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
    )
    assert len(validation_threads) == 1
    assert validation_threads[0] != loop_thread
    assert stored["model_evidence"] == {
        "model_call_id": "agent-turn:turn-a:tool:call-result",
        "executed_at": stored["model_evidence"]["executed_at"],
        "source": "server_observed_agent_turn",
        "turn_id": "turn-a",
        "tool_call_id": "call-result",
    }


@pytest.mark.asyncio
async def test_conflicting_model_evidence_binding_is_counted(tmp_path, monkeypatch):
    from novelvideo.chat import evidence_metrics, service

    observed_metrics: list[str] = []
    monkeypatch.setattr(evidence_metrics, "observe", observed_metrics.append)
    operation = _create(tmp_path, key="conflicting-evidence")
    bind_agent_product_model_execution(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        model_call_id="agent-turn:first",
        executed_at=1.0,
        source="server_observed_agent_turn",
    )

    await service._bind_server_observed_agent_product_execution(
        SimpleNamespace(
            type="tool_started",
            name="freezone_prepare_workflow_draft",
            status="pending",
            error=None,
            turn_id="turn-second",
            call_id="call-second",
            input=_workflow_tool_args(operation["operation_id"]),
            structured=None,
            output=None,
        ),
        project_dir=tmp_path,
        project_state_dir=tmp_path,
    )

    assert observed_metrics == ["agent_product_binding_failed"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "kind", "operation_key", "tool_input"),
    [
        (
            "freezone_put_agent_catalog_skill",
            "workflow_generate",
            "skill",
            {
                "skill_studio_session_id": "generation-a",
                "skill": {"id": "artifact-a"},
            },
        ),
        (
            "freezone_put_agent_catalog_recipe",
            "recipe_generate",
            "recipe",
            {
                "skill_studio_session_id": "generation-a",
                "index": 0,
                "recipe": {"id": "artifact-a"},
            },
        ),
    ],
)
async def test_catalog_result_tool_binds_its_generation_operation(
    tmp_path, tool_name, kind, operation_key, tool_input
):
    from novelvideo.chat import service

    operation = _create(tmp_path, key=f"observed-{kind}", kind=kind)
    operations = (
        {"skill": operation, "recipes": {}}
        if operation_key == "skill"
        else {"recipes": {0: operation}}
    )
    save_agent_generation_session(
        project_dir=tmp_path,
        generation_session_id="generation-a",
        project_id="project-a",
        canvas_id="canvas-a",
        manifest={"artifact_mode": "recipe_only"},
        draft={"operations": operations},
    )

    await service._bind_server_observed_agent_product_execution(
        SimpleNamespace(
            type="tool_started",
            name=tool_name,
            status="pending",
            error=None,
            turn_id="turn-catalog",
            call_id=f"call-{operation_key}",
            input=tool_input,
            structured=None,
            output=None,
        ),
        project_dir=tmp_path,
        project_state_dir=tmp_path,
    )

    stored = read_agent_product_operation(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
    )
    assert stored["model_evidence"]["model_call_id"] == (
        f"agent-turn:turn-catalog:tool:call-{operation_key}"
    )


@pytest.mark.asyncio
async def test_workflow_result_waiter_releases_slot_before_late_delivery(
    tmp_path, monkeypatch, caplog
):
    from novelvideo.task_backend.runners import freezone as freezone_runner

    operation = _create(tmp_path)
    bind_agent_product_task(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        task_id="task-a",
        root_task_id="task-a",
    )

    async def must_not_wait(_seconds):
        raise AssertionError("workflow result waiter held the default worker slot")

    monkeypatch.setattr(freezone_runner.asyncio, "sleep", must_not_wait)
    envelope = {
        "task_type": "freezone_agent_workflow_result",
        "__run_task_id": "task-a",
        "payload": {
            "operation_id": operation["operation_id"],
            "product_kind": "workflow_result",
        },
    }
    with pytest.raises(AgentProductSettlementPending) as exc_info:
        await freezone_runner._run_freezone_agent_product_async(
            envelope, SimpleNamespace(state_dir=tmp_path)
        )
    assert exc_info.value.status == "awaiting_delivery"
    assert "agent_product_waiter.deferred" in caplog.text
    assert operation["operation_id"] in caplog.text
    assert "task_projection=running" in caplog.text
    assert (
        read_agent_product_operation(
            project_dir=tmp_path, operation_id=operation["operation_id"]
        )["status"]
        == "reserved"
    )

    bind_agent_product_model_execution(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        model_call_id="response-a",
        executed_at=1.0,
        source="server_observed_agent_turn",
    )
    finish_agent_product_operation(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        outcome="delivered",
        expected_task_id="task-a",
        result_ref={"kind": "workflow_draft", "id": "draft-a"},
    )
    result = await freezone_runner._run_freezone_agent_product_async(
        envelope, SimpleNamespace(state_dir=tmp_path)
    )
    assert result["delivery_status"] == "delivered"
    assert result["result_ref"]["id"] == "draft-a"


@pytest.mark.asyncio
async def test_product_task_fails_when_operation_has_no_result(tmp_path):
    from novelvideo.task_backend.runners import freezone as freezone_runner

    operation = _create(tmp_path)
    bind_agent_product_task(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        task_id="task-a",
        root_task_id="task-a",
    )
    finish_agent_product_operation(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        outcome="failed",
        expected_task_id="task-a",
    )

    with pytest.raises(RuntimeError, match="without delivery"):
        await freezone_runner._run_freezone_agent_product_async(
            {
                "task_type": "freezone_agent_workflow_result",
                "__run_task_id": "task-a",
                "payload": {
                    "operation_id": operation["operation_id"],
                    "product_kind": "workflow_result",
                },
            },
            SimpleNamespace(state_dir=tmp_path),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("run_status", "pending_status"),
    [
        ("cancelled", "workflow_cancelled"),
        ("interrupted", "workflow_interrupted"),
        ("failed", "workflow_failed"),
        ("completed", "workflow_completed"),
        ("running", "workflow_lease_expired"),
    ],
)
async def test_recipe_waiter_releases_worker_after_workflow_ends(
    tmp_path, monkeypatch, run_status, pending_status
):
    from novelvideo.freezone import workflow_runs
    from novelvideo.task_backend.runners import freezone as freezone_runner

    operation = create_agent_product_operation(
        project_dir=tmp_path,
        project_id="project-a",
        product_kind="recipe_result",
        idempotency_key=f"recipe-{run_status}",
        generation_session_id="run-a",
        canvas_id="canvas-a",
        artifact_id="image-a",
        metadata={"workflow_run_id": "run-a", "node_id": "image-a"},
    )
    bind_agent_product_task(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        task_id="task-a",
        root_task_id="task-a",
    )
    monkeypatch.setattr(
        workflow_runs,
        "read_workflow_run",
        lambda **_kwargs: {
            "status": run_status,
            "lease_expires_at": "2000-01-01T00:00:00Z",
        },
    )
    envelope = {
        "task_type": "freezone_agent_recipe_result",
        "__run_task_id": "task-a",
        "payload": {
            "operation_id": operation["operation_id"],
            "product_kind": "recipe_result",
        },
    }

    with pytest.raises(AgentProductSettlementPending) as exc_info:
        await freezone_runner._run_freezone_agent_product_async(
            envelope, SimpleNamespace(state_dir=tmp_path)
        )
    assert exc_info.value.status == pending_status
    assert read_agent_product_operation(
        project_dir=tmp_path, operation_id=operation["operation_id"]
    )["status"] == "reserved"

    # A provider result can still arrive after the worker has freed its slot.
    bind_agent_product_model_execution(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        model_call_id="recipe-compiler:late-result",
        executed_at=1.0,
        source="server_recipe_compiler",
        compile_mode="model",
    )
    finish_agent_product_operation(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        outcome="delivered",
        expected_task_id="task-a",
        result_ref={"kind": "recipe_result", "id": "image-a"},
    )
    result = await freezone_runner._run_freezone_agent_product_async(
        envelope, SimpleNamespace(state_dir=tmp_path)
    )
    assert result["delivery_status"] == "delivered"


@pytest.mark.asyncio
async def test_recipe_waiter_does_not_hold_worker_slot_while_run_is_live(
    tmp_path, monkeypatch
):
    # Issue #700: the waiter shares the default lane with the media task it
    # waits for. Holding the slot while the Run is live deadlocks small lanes.
    from novelvideo.freezone import workflow_runs
    from novelvideo.task_backend.runners import freezone as freezone_runner

    operation = create_agent_product_operation(
        project_dir=tmp_path,
        project_id="project-a",
        product_kind="recipe_result",
        idempotency_key="recipe-live-run",
        generation_session_id="run-a",
        canvas_id="canvas-a",
        artifact_id="image-a",
        metadata={"workflow_run_id": "run-a", "node_id": "image-a"},
    )
    bind_agent_product_task(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        task_id="task-a",
        root_task_id="task-a",
    )
    monkeypatch.setattr(
        workflow_runs,
        "read_workflow_run",
        lambda **_kwargs: {
            "status": "running",
            "lease_expires_at": "2999-01-01T00:00:00Z",
        },
    )

    async def must_not_wait(_seconds):
        raise AssertionError("recipe waiter held its worker slot")

    monkeypatch.setattr(freezone_runner.asyncio, "sleep", must_not_wait)

    with pytest.raises(AgentProductSettlementPending) as exc_info:
        await freezone_runner._run_freezone_agent_product_async(
            {
                "task_type": "freezone_agent_recipe_result",
                "__run_task_id": "task-a",
                "payload": {
                    "operation_id": operation["operation_id"],
                    "product_kind": "recipe_result",
                },
            },
            SimpleNamespace(state_dir=tmp_path),
        )
    assert exc_info.value.status == "awaiting_delivery"
    assert read_agent_product_operation(
        project_dir=tmp_path, operation_id=operation["operation_id"]
    )["status"] == "reserved"


def _interrupt_product_task(monkeypatch, tmp_path, operation, exc):
    """Run the product task entrypoint with its wait interrupted by ``exc``."""
    from novelvideo.task_backend.runners import freezone as freezone_runner

    def interrupted(_envelope, coro, **_kwargs):
        coro.close()
        raise exc

    monkeypatch.setattr(freezone_runner, "_run_cancellable", interrupted)
    return freezone_runner.run_freezone_agent_product(
        {
            "task_type": operation["task_type"],
            "__run_task_id": "task-a",
            "payload": {
                "operation_id": operation["operation_id"],
                "product_kind": operation["product_kind"],
            },
        },
        SimpleNamespace(state_dir=tmp_path),
    )


@pytest.mark.parametrize(
    ("kind", "status"),
    [
        ("recipe_result", "submitted"),
        ("recipe_result", "reserved"),
        ("workflow_result", "reserved"),
    ],
)
def test_product_task_timeout_preserves_pending_operation(
    tmp_path, monkeypatch, kind, status
):
    # Result operations wait on an external provider: without model evidence
    # they may still have incurred cost, so a timeout never refunds them.
    from novelvideo.task_backend.cancel import TaskTimedOut

    operation = _create(tmp_path, kind=kind)
    bind_agent_product_task(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        task_id="task-a",
        root_task_id="task-a",
    )
    if status != "reserved":
        finish_agent_product_operation(
            project_dir=tmp_path,
            operation_id=operation["operation_id"],
            outcome=status,
            expected_task_id="task-a",
        )

    with pytest.raises(AgentProductSettlementPending) as exc_info:
        _interrupt_product_task(
            monkeypatch, tmp_path, operation, TaskTimedOut(timeout_seconds=1)
        )

    assert exc_info.value.operation_id == operation["operation_id"]
    assert exc_info.value.status == status
    assert read_agent_product_operation(
        project_dir=tmp_path, operation_id=operation["operation_id"]
    )["status"] == status


@pytest.mark.parametrize("kind", ["workflow_generate", "recipe_generate"])
def test_generate_timeout_without_agent_work_fails_operation(
    tmp_path, monkeypatch, kind
):
    from novelvideo.task_backend.cancel import TaskTimedOut

    operation = _create(tmp_path, kind=kind)
    bind_agent_product_task(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        task_id="task-a",
        root_task_id="task-a",
    )

    # The ordinary timeout reaches the generic failure path, which refunds once.
    with pytest.raises(TaskTimedOut):
        _interrupt_product_task(
            monkeypatch, tmp_path, operation, TaskTimedOut(timeout_seconds=1)
        )

    stored = read_agent_product_operation(
        project_dir=tmp_path, operation_id=operation["operation_id"]
    )
    assert stored["status"] == "failed"
    assert stored["model_evidence"] == {}


@pytest.mark.parametrize("kind", ["workflow_generate", "recipe_generate"])
def test_generate_timeout_with_agent_work_preserves_pending_operation(
    tmp_path, monkeypatch, kind
):
    from novelvideo.task_backend.cancel import TaskTimedOut

    operation = _create(tmp_path, kind=kind)
    bind_agent_product_task(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        task_id="task-a",
        root_task_id="task-a",
    )
    bind_agent_product_model_execution(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        model_call_id="turn-a:call-a",
        executed_at=1.0,
        source="server_chat_turn",
    )

    with pytest.raises(AgentProductSettlementPending) as exc_info:
        _interrupt_product_task(
            monkeypatch, tmp_path, operation, TaskTimedOut(timeout_seconds=1)
        )

    assert exc_info.value.status == "reserved"
    assert read_agent_product_operation(
        project_dir=tmp_path, operation_id=operation["operation_id"]
    )["status"] == "reserved"


@pytest.mark.parametrize("kind", ["workflow_generate", "recipe_generate"])
def test_generate_cancel_without_agent_work_cancels_operation(
    tmp_path, monkeypatch, kind
):
    # Same rule as the timeout branch: no Agent work means nothing is owed, so
    # the operation ends cancelled and the generic cancel path refunds once.
    from novelvideo.task_backend.cancel import TaskCancelled

    operation = _create(tmp_path, kind=kind)
    bind_agent_product_task(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        task_id="task-a",
        root_task_id="task-a",
    )

    with pytest.raises(TaskCancelled):
        _interrupt_product_task(monkeypatch, tmp_path, operation, TaskCancelled())

    stored = read_agent_product_operation(
        project_dir=tmp_path, operation_id=operation["operation_id"]
    )
    assert stored["status"] == "cancelled"
    assert stored["model_evidence"] == {}


@pytest.mark.parametrize("kind", ["workflow_generate", "recipe_generate"])
def test_generate_cancel_with_agent_work_preserves_pending_operation(
    tmp_path, monkeypatch, kind
):
    # Same rule as the timeout branch: observed Agent work means the outcome
    # is not "no work done", so the reservation is kept for reconciliation.
    from novelvideo.task_backend.cancel import TaskCancelled

    operation = _create(tmp_path, kind=kind)
    bind_agent_product_task(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        task_id="task-a",
        root_task_id="task-a",
    )
    bind_agent_product_model_execution(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        model_call_id="turn-a:call-a",
        executed_at=1.0,
        source="server_chat_turn",
    )

    with pytest.raises(AgentProductSettlementPending) as exc_info:
        _interrupt_product_task(monkeypatch, tmp_path, operation, TaskCancelled())

    assert exc_info.value.status == "reserved"
    assert read_agent_product_operation(
        project_dir=tmp_path, operation_id=operation["operation_id"]
    )["status"] == "reserved"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["recipe_result", "workflow_result", "recipe_generate"])
async def test_non_voice_waiter_rejects_delivery_without_model_evidence(tmp_path, kind):
    from novelvideo.task_backend.runners.freezone import _run_freezone_agent_product_async

    operation = _create(tmp_path, kind=kind)
    bind_agent_product_task(
        project_dir=tmp_path,
        operation_id=operation["operation_id"],
        task_id="task-a",
        root_task_id="task-a",
    )
    # Simulate an invalid persisted row; the delivery API would reject it as well.
    with sqlite3.connect(tmp_path / "data.db") as conn:
        conn.execute(
            "UPDATE freezone_agent_product_operations "
            "SET status = 'delivered', result_ref_json = ? WHERE operation_id = ?",
            (json.dumps({"kind": kind, "id": "result-a"}), operation["operation_id"]),
        )
    with pytest.raises(RuntimeError, match="lacks trusted delivery evidence"):
        await _run_freezone_agent_product_async(
            {
                "task_type": operation["task_type"],
                "__run_task_id": "task-a",
                "payload": {
                    "operation_id": operation["operation_id"],
                    "product_kind": kind,
                },
            },
            SimpleNamespace(state_dir=tmp_path),
        )


_GENERATE_KINDS = ["workflow_generate", "recipe_generate"]


def _generate_waiter_fixture(tmp_path, monkeypatch, kind, *, deliver_after, running_after=None):
    """Drive a generate waiter with a fake sleep; returns (envelope, delays)."""
    from novelvideo.task_backend.runners import freezone as freezone_runner

    operation = _create(tmp_path, kind=kind)
    operation_id = operation["operation_id"]
    bind_agent_product_task(
        project_dir=tmp_path,
        operation_id=operation_id,
        task_id="task-a",
        root_task_id="task-a",
    )
    delays: list[float] = []

    async def fake_sleep(seconds):
        delays.append(seconds)
        if running_after is not None and len(delays) == running_after:
            finish_agent_product_operation(
                project_dir=tmp_path,
                operation_id=operation_id,
                outcome="running",
                expected_task_id="task-a",
            )
        if len(delays) == deliver_after:
            bind_agent_product_model_execution(
                project_dir=tmp_path,
                operation_id=operation_id,
                model_call_id="response-a",
                executed_at=1.0,
                source="server_observed_agent_turn",
            )
            finish_agent_product_operation(
                project_dir=tmp_path,
                operation_id=operation_id,
                outcome="delivered",
                expected_task_id="task-a",
                result_ref={"kind": kind, "id": "result-a"},
            )
        if len(delays) > deliver_after + 5:
            raise AssertionError("generate waiter did not observe the delivery")

    monkeypatch.setattr(freezone_runner.asyncio, "sleep", fake_sleep)
    envelope = {
        "task_type": operation["task_type"],
        "__run_task_id": "task-a",
        "payload": {"operation_id": operation_id, "product_kind": kind},
    }
    return envelope, delays


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", _GENERATE_KINDS)
async def test_generate_waiter_logs_observed_only_when_state_changes(
    tmp_path, monkeypatch, caplog, kind
):
    from novelvideo.task_backend.runners import freezone as freezone_runner

    caplog.set_level("INFO", logger=freezone_runner.logger.name)
    envelope, delays = _generate_waiter_fixture(
        tmp_path, monkeypatch, kind, running_after=3, deliver_after=8
    )

    result = await freezone_runner._run_freezone_agent_product_async(
        envelope, SimpleNamespace(state_dir=tmp_path)
    )

    assert result["delivery_status"] == "delivered"
    assert len(delays) == 8  # nine polls
    observed = [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("agent_product_waiter.observed")
    ]
    assert len(observed) == 3
    assert "operation_status=reserved" in observed[0]
    assert "operation_status=running" in observed[1]
    assert "operation_status=delivered" in observed[2]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", _GENERATE_KINDS)
async def test_generate_waiter_backs_off_poll_interval_to_cap(
    tmp_path, monkeypatch, kind
):
    from novelvideo.task_backend.runners import freezone as freezone_runner

    envelope, delays = _generate_waiter_fixture(
        tmp_path, monkeypatch, kind, deliver_after=7
    )

    result = await freezone_runner._run_freezone_agent_product_async(
        envelope, SimpleNamespace(state_dir=tmp_path)
    )

    assert result["delivery_status"] == "delivered"
    assert delays == pytest.approx([0.2, 0.4, 0.8, 1.6, 2.0, 2.0, 2.0])
