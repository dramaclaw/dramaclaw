"""Backend-neutral project task execution core."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import time
from typing import Any, Mapping
import uuid

from novelvideo.egress_context import (
    TRUSTED_EGRESS_CONTEXT_KEY,
    TrustedEgressContext,
    TrustedRunnerEnvelope,
)
from novelvideo.model_gateway_runtime import model_gateway_scope_for_runner
from novelvideo.ports import get_usage_meter, get_video_receipt_store
from novelvideo.ports.authz import AdmissionContext
from novelvideo.ports.usage import (
    FeatureCreditSettlementConflict,
    FeatureSettlementResolution,
    FeatureSettlementResolutionRejected,
    VerifiedTaskSettlementIdentity,
)
from novelvideo.ports.video_receipts import video_receipts_are_node_local
from novelvideo.project_context import require_project_home_node
from novelvideo.shared.billing_errors import (
    INSUFFICIENT_CREDITS_MESSAGE,
    billing_error_payload,
    find_billing_error,
    insufficient_credits_payload,
    is_insufficient_credits_error,
)
from novelvideo.shared.failure_signals import exception_failure_signal
from novelvideo.task_backend.consumer import VerifiedTaskDelivery
from novelvideo.task_backend.envelope import (
    InvalidTaskEnvelope,
    RunningTaskAuthorityIndeterminate,
)
from novelvideo.task_backend.cancel import (
    TaskCancelled,
    TaskTimedOut,
    is_cancel_requested,
)
from novelvideo.task_backend.registry import (
    get_project_task_runner,
    project_task_requires_home_node,
)
from novelvideo.task_backend.projection import PROJECTION_REQUIREMENTS, read_projection
from novelvideo.task_backend.subprocesses import project_task_subprocess_context
from novelvideo.task_state import TaskState, project_task_run_context
from novelvideo.utils.document_parsers import count_billable_text_chars

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SettlementIntentResult:
    """Whether the canonical usage adapter accepted a settlement intent."""

    accepted: bool
    retryable: bool
    completed: bool = False


_PROJECT_TASK_RESOURCE_KINDS = {
    "ingest_fast": "ingest",
    "build_characters": "script",
    "build_scenes": "script",
    "build_props": "script",
    "build_episodes": "script",
    "script_writer": "script",
    "beat_video_prompt": "script",
    "identity_planner": "portrait",
    "episode_scene_planner": "script",
    "episode_prop_planner": "script",
    "character_portrait": "portrait",
    "identity_image": "portrait",
    "scene_reference_asset": "render",
    "prop_reference_asset": "render",
    "stage_asset": "render",
    "freezone_image_to_3gs": "render",
    "sketch_generation": "sketch",
    "director_control_to_sketch": "sketch",
    "sketch_grid_generation": "sketch",
    "sketch_regen": "sketch",
    "mainline_sketch_from_context": "sketch",
    "mainline_frame_from_context": "render",
    "mainline_director_control_sketch": "sketch",
    "sketch_edit_execute": "sketch",
    "action_sketch": "sketch",
    "selected_regen": "render",
    "grid_regenerate": "render",
    "single_video": "video",
    "compose_episode": "video",
    "global_optimize_video": "script",
    "audio_generation": "tts",
    "indextts2_audio_generation": "tts",
    "audio_generation_indextts2": "tts",
    "system_voice_setup": "tts",
    "freezone_agent_workflow_result": "workflow",
    "freezone_agent_recipe_result": "recipe",
    "freezone_agent_workflow_generate": "workflow",
    "freezone_agent_recipe_generate": "recipe",
    "freezone_video_gen": "video",
    "freezone_image_animate_gif": "ffmpeg",
    "freezone_image_vectorize": "ffmpeg",
    "freezone_analyze": "video",
    "freezone_video_story": "video",
    "freezone_video_breakdown": "video",
    "freezone_image_reverse_prompt": "script",
    "freezone_image_to_blockout": "script",
    "freezone_text_generate": "script",
    "freezone_story_script": "script",
}


def _resource_kind_for_task(task_type: str) -> str:
    return _PROJECT_TASK_RESOURCE_KINDS.get(task_type, "")


def _metrics_user_id_for_project_context(ctx: Any) -> str:
    requester_user_id = str(getattr(ctx, "requester_user_id", "") or "").strip()
    if requester_user_id:
        return requester_user_id
    return str(getattr(ctx, "owner_id", "") or "").strip()


def _positive_int(value: Any) -> int | None:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _episode_ref(episode: int) -> str:
    return f"ep{episode:03d}" if episode > 0 else "project"


def _beat_ref(episode: int, beat_num: int, *, scope: Any = None) -> str:
    ref = f"{_episode_ref(episode)}:beat{beat_num:03d}"
    clean_scope = str(scope or "").strip()
    return f"{ref}:{clean_scope}" if clean_scope else ref


def _int_list(value: Any) -> list[int]:
    if value is None:
        return []
    if isinstance(value, (str, bytes)):
        values: list[Any] = [value]
    else:
        try:
            values = list(value)
        except TypeError:
            values = [value]
    out: list[int] = []
    for item in values:
        parsed = _positive_int(item)
        if parsed is not None and parsed not in out:
            out.append(parsed)
    return out


def _beat_numbers_from_result(result: Any) -> list[int]:
    if not isinstance(result, dict):
        return []
    for key in ("beat_numbers", "updated_beats", "generated_beats"):
        beats = _int_list(result.get(key))
        if beats:
            return beats
    beat_num = _positive_int(result.get("beat_num") or result.get("beat"))
    if beat_num:
        return [beat_num]
    items = result.get("items")
    if isinstance(items, list):
        beats: list[int] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            for key in ("beat_num", "beat"):
                parsed = _positive_int(item.get(key))
                if parsed is not None and parsed not in beats:
                    beats.append(parsed)
        return beats
    return []


def _resource_refs_for_task_success(
    *,
    task_type: str,
    episode: int,
    beat_num: Any = None,
    scope: Any = None,
    result: Any = None,
) -> list[str]:
    kind = _resource_kind_for_task(task_type)
    if not kind:
        return []
    if kind == "ingest":
        return []
    if kind == "script":
        return [_episode_ref(episode)]

    explicit_beat = _positive_int(beat_num)
    if explicit_beat is not None:
        return [_beat_ref(episode, explicit_beat, scope=scope)]

    beats = _beat_numbers_from_result(result)
    if beats:
        return [_beat_ref(episode, beat, scope=scope) for beat in beats]

    clean_scope = str(scope or "").strip()
    if clean_scope:
        return [f"{_episode_ref(episode)}:{clean_scope}"]
    return [f"{_episode_ref(episode)}:{task_type}"]


def _clean_billing_metadata(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    cleaned: dict[str, Any] = {}
    for key, item in value.items():
        clean_key = str(key or "").strip()
        if not clean_key or item is None:
            continue
        if isinstance(item, str):
            clean_item = item.strip()
            if not clean_item:
                continue
            cleaned[clean_key] = clean_item
        else:
            cleaned[clean_key] = item
    return cleaned


def _trusted_result_billing_metadata(
    task_type: str,
    result: Any,
) -> dict[str, Any]:
    """Derive output-priced quantities only from a trusted runner result.

    The signed enqueue payload is intentionally not consulted here: for text
    generation it contains the user's instruction, while the billable product
    is the text that was actually delivered by the runner.
    """
    if task_type != "freezone_text_generate" or not isinstance(result, dict):
        return {}
    generated_text = result.get("generated_text")
    if not isinstance(generated_text, str):
        return {}
    billable_chars = count_billable_text_chars(generated_text)
    if billable_chars <= 0:
        return {}
    return {
        "actual_billing": {
            "operation": "text_generate",
            "billable_chars": billable_chars,
            "pricing_quantity": billable_chars,
            "pricing_metrics": {
                "call_count": 1,
                "item_count": 1,
                "billable_chars": billable_chars,
            },
            "quantity_source": "trusted_runner_result",
        }
    }


def _without_settlement_handles(metadata: Mapping[str, Any]) -> dict[str, Any]:
    """Keep delivery metadata observable without trusting it to move money."""
    return {
        key: value
        for key, value in metadata.items()
        if key not in {"feature_credit_reservation_id", "feature_credit_charge_id"}
    }


def signed_billing_feature_key(payload: Any) -> str:
    """Extract the feature key carried by the signed task payload."""
    payload = payload if type(payload) is dict else {}
    billing = payload.get("billing")
    return (
        str(billing.get("feature_key") or "").strip()
        if type(billing) is dict and type(billing.get("feature_key")) is str
        else ""
    )


async def _resolve_feature_reservation_id(
    delivery: VerifiedTaskDelivery,
    *,
    task_type: str,
    episode: int,
    beat_num: Any,
    scope: Any,
) -> FeatureSettlementResolution:
    identity = VerifiedTaskSettlementIdentity(
        root_task_id=delivery.admission.root_task_id,
        project_id=delivery.project_id,
        requester_user_id=delivery.requester_user_id,
        task_type=task_type,
        episode=episode,
        beat_num=beat_num if type(beat_num) is int else None,
        scope=scope if type(scope) is str else None,
        feature_key=signed_billing_feature_key(delivery.payload),
    )
    resolution = await get_usage_meter().resolve_feature_credit_reservation(identity)
    if resolution.outcome == "resolved":
        resolution.trusted_billing_metadata()
        return resolution
    if resolution.outcome == "not_applicable":
        return resolution
    raise FeatureSettlementResolutionRejected(resolution.outcome)


def _build_trusted_egress_context(
    delivery: VerifiedTaskDelivery,
    ctx: Any,
    *,
    run_task_id: str,
) -> TrustedEgressContext:
    admission = delivery.admission
    if type(admission) is not AdmissionContext:
        raise InvalidTaskEnvelope() from None
    if (
        type(run_task_id) is not str
        or not run_task_id
        or admission.requester_user_id != delivery.requester_user_id
        or admission.root_task_id != run_task_id
        or getattr(ctx, "project_id", None) != delivery.project_id
        or getattr(ctx, "requester_user_id", None) != delivery.requester_user_id
    ):
        raise InvalidTaskEnvelope() from None
    try:
        return TrustedEgressContext(
            envelope_id=delivery.envelope_id,
            project_id=delivery.project_id,
            task_type=delivery.task_type,
            requester_user_id=delivery.requester_user_id,
            root_task_id=admission.root_task_id,
            admission_id=admission.admission_id,
            admitted_at=admission.admitted_at,
            membership_id=admission.membership_id,
            authz_version=admission.authz_version,
            billing_principal=admission.billing_principal,
            credential=admission.credential,
        )
    except (TypeError, ValueError):
        raise InvalidTaskEnvelope() from None


def _set_project_task_metrics_context(
    ctx: Any,
    task_type: str,
    billing_metadata: dict[str, Any] | None = None,
) -> None:
    billing_user_id = _metrics_user_id_for_project_context(ctx)
    context_metadata = {
        "billing_user_id": billing_user_id,
        "requester_user_id": str(getattr(ctx, "requester_user_id", "") or "").strip(),
        "project_owner_id": str(getattr(ctx, "owner_id", "") or "").strip(),
        "billing_task_type": task_type,
    }
    context_metadata.update(_clean_billing_metadata(billing_metadata))
    get_usage_meter().set_llm_usage_context(
        billing_user_id,
        project_id=str(getattr(ctx, "project_id", "") or ""),
        resource_kind=_resource_kind_for_task(task_type),
        billing_metadata={
            key: value for key, value in context_metadata.items() if value
        },
    )


def _clear_project_task_metrics_context() -> None:
    get_usage_meter().clear_llm_usage_context()


def feature_credit_reservation_id(metadata: Mapping[str, Any]) -> str:
    """Read the enqueue-side reservation id a delivery carries, if any."""
    return str(
        metadata.get("feature_credit_reservation_id")
        or metadata.get("feature_credit_charge_id")
        or ""
    ).strip()


_feature_credit_reservation_id = feature_credit_reservation_id


async def _confirm_feature_credit_reservation(
    reservation_id: str,
    *,
    metadata: dict[str, Any] | None = None,
) -> str | None:
    if not reservation_id:
        return None
    try:
        settlement = await get_usage_meter().settle_feature_credit_reservation(
            reservation_id,
            action="confirm",
            metadata=metadata,
        )
        if (
            isinstance(settlement, dict)
            and settlement.get("status") in {"pending", "completed"}
            and settlement.get("action") in {None, "confirm"}
            and settlement.get("reservation_id", reservation_id) == reservation_id
        ):
            return settlement["status"]
    except FeatureCreditSettlementConflict as exc:
        logger.warning(
            "feature_credit_settlement_conflict",
            extra={
                "settlement_action": "confirm",
                "safe_error_type": type(exc).__name__,
                "error_id": uuid.uuid4().hex,
            },
        )
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "feature_credit_settlement_adapter_failure",
            extra={
                "settlement_action": "confirm",
                "safe_error_type": type(exc).__name__,
                "error_id": uuid.uuid4().hex,
            },
        )
    return None


async def _refund_feature_credit_reservation(
    reservation_id: str,
    *,
    metadata: dict[str, Any] | None = None,
) -> None:
    if not reservation_id:
        return
    try:
        await get_usage_meter().settle_feature_credit_reservation(
            reservation_id,
            action="refund",
            metadata=metadata,
        )
    except FeatureCreditSettlementConflict as exc:
        logger.warning(
            "feature_credit_settlement_conflict",
            extra={
                "settlement_action": "refund",
                "safe_error_type": type(exc).__name__,
                "error_id": uuid.uuid4().hex,
            },
        )
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "feature_credit_settlement_adapter_failure",
            extra={
                "settlement_action": "refund",
                "safe_error_type": type(exc).__name__,
                "error_id": uuid.uuid4().hex,
            },
        )


async def refund_undelivered_feature_credit_reservation(
    reservation_id: str,
    *,
    metadata: dict[str, Any] | None = None,
) -> SettlementIntentResult:
    """Refund a failed or cancelled task that delivered no usable result.

    Paid provider attempts are recorded independently for platform cost
    accounting and do not turn an undelivered user task into a billable result.

    Public because the reservation is taken on the enqueue side while this
    refund lives in the worker: callers that refuse a delivery *between* those
    two points (the inline backend below, the EE celery entrypoint) must settle
    through this one path rather than growing a second refund.
    """
    if not reservation_id:
        return SettlementIntentResult(accepted=True, retryable=False)
    try:
        response = await get_usage_meter().settle_cancelled_feature_credit_reservation(
            reservation_id,
            metadata=metadata,
        )
    except FeatureCreditSettlementConflict:
        logger.warning(
            "feature_credit_settlement_conflict",
            extra={
                "settlement_action": "refund",
                "failure_kind": "settlement_action_conflict",
            },
        )
        return SettlementIntentResult(accepted=False, retryable=False)
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "undelivered feature credit refund remains awaiting retry",
            extra={
                "failure_kind": "settlement_adapter_failure",
                "safe_error_type": type(exc).__name__,
                "error_id": uuid.uuid4().hex,
            },
        )
        return SettlementIntentResult(accepted=False, retryable=True)
    completed = bool(isinstance(response, dict) and response.get("status") == "completed"
                     and response.get("action", response.get("decision", "refund")) == "refund"
                     and response.get("reservation_id", reservation_id) == reservation_id)
    return SettlementIntentResult(accepted=True, retryable=False, completed=completed)


async def release_interrupted_inline_task_reservation(task: TaskState) -> None:
    """Refund an interrupted inline task whose owner cannot settle it anymore."""
    feature_key = (task.metadata or {}).get("billing_feature_key")
    identity = VerifiedTaskSettlementIdentity(
        root_task_id=task.task_id,
        project_id=task.project_id,
        requester_user_id=task.requester_user_id,
        task_type=task.task_type,
        episode=task.episode,
        beat_num=task.beat_num if type(task.beat_num) is int else None,
        scope=task.scope if type(task.scope) is str else None,
        feature_key=feature_key if type(feature_key) is str else "",
    )
    try:
        resolution = await get_usage_meter().resolve_feature_credit_reservation(identity)
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "feature_credit_settlement_adapter_failure",
            extra={
                "settlement_action": "refund",
                "safe_error_type": type(exc).__name__,
                "error_id": uuid.uuid4().hex,
            },
        )
        return
    if resolution.outcome == "resolved":
        await refund_undelivered_feature_credit_reservation(
            resolution.reservation_id, metadata={"source": "task_owner_exited"},
        )
    elif resolution.outcome != "not_applicable":
        logger.warning("interrupted inline task reservation resolution rejected")


_refund_undelivered_feature_credit_reservation = (
    refund_undelivered_feature_credit_reservation
)


async def _emit_project_task_metrics(
    ctx: Any,
    task_type: str,
    *,
    episode: int,
    beat_num: Any = None,
    scope: Any = None,
    result: Any = None,
    outcome: str = "success",
) -> None:
    try:
        usage_meter = get_usage_meter()
        user_id = _metrics_user_id_for_project_context(ctx)
        project_id = str(getattr(ctx, "project_id", "") or "")
        kind = _resource_kind_for_task(task_type)
        clean_outcome = "failed" if outcome == "failed" else "success"

        if task_type == "ingest_fast":
            # Source ingest validates and chunks text locally.
            model = ""
            if clean_outcome == "success":
                await usage_meter.bump_content_counter(
                    user_id=user_id,
                    metric="ingests_completed",
                    value=1,
                    model=model,
                    project_id=project_id,
                    resource_kind="ingest",
                )
            await usage_meter.log_resource_attempts(
                user_id=user_id,
                project_id=project_id,
                kind="ingest",
                refs=[f"project:{project_id}"],
                outcome=clean_outcome,
                model=model,
            )
            return

        if clean_outcome == "success" and task_type == "script_writer":
            beats = _positive_int(
                (result or {}).get("beats") if isinstance(result, dict) else None
            )
            await usage_meter.bump_content_counter(
                user_id=user_id,
                metric="scripts_written",
                value=1,
                project_id=project_id,
            )
            if beats:
                await usage_meter.bump_content_counter(
                    user_id=user_id,
                    metric="beats_written",
                    value=beats,
                    project_id=project_id,
                )

        refs = _resource_refs_for_task_success(
            task_type=task_type,
            episode=episode,
            beat_num=beat_num,
            scope=scope,
            result=result,
        )
        if not refs or not kind:
            return
        model = ""
        if isinstance(result, dict):
            model = str(result.get("model") or "").strip()
        await usage_meter.log_resource_attempts(
            user_id=user_id,
            project_id=project_id,
            kind=kind,
            refs=refs,
            outcome=clean_outcome,
            model=model,
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("project task metrics emit failed: %s", exc)


def _project_task_timeout_seconds() -> int:
    raw_value = os.environ.get("ST_PROJECT_TASK_TIMEOUT_S")
    if raw_value:
        try:
            return int(raw_value)
        except ValueError:
            logger.warning(
                "Invalid ST_PROJECT_TASK_TIMEOUT_S=%r; using default", raw_value
            )
    return 30 * 60


def _project_task_failure_for_exception(
    exc: BaseException,
) -> tuple[str, dict[str, Any], bool]:
    from novelvideo.freezone.audio_node import VoicePrerequisiteError
    from novelvideo.generators.render_identity_guard import RenderIdentityDetectionRequired
    from novelvideo.identity_prerequisites import IdentityPlanningPrerequisiteError
    from novelvideo.novel_source import NovelImportRequiredError
    from novelvideo.scene_prerequisites import ScenePlanningPrerequisiteError
    from novelvideo.video_prompt_prerequisite import VideoPromptPrerequisiteError

    if isinstance(exc, VoicePrerequisiteError):
        return str(exc), {"error_code": exc.error_code}, True

    if isinstance(exc, RenderIdentityDetectionRequired):
        return str(exc), {"error_code": exc.error_code}, True

    if isinstance(exc, IdentityPlanningPrerequisiteError):
        return str(exc), {"error_code": exc.error_code}, True

    if isinstance(exc, ScenePlanningPrerequisiteError):
        return str(exc), {"error_code": exc.error_code}, True

    if isinstance(exc, NovelImportRequiredError):
        return str(exc), {"error_code": exc.error_code}, True

    if isinstance(exc, VideoPromptPrerequisiteError):
        return str(exc), {"error_code": exc.error_code}, True

    if isinstance(exc, TaskTimedOut):
        timeout_seconds = int(getattr(exc, "timeout_seconds", None) or 30 * 60)
        timeout_minutes = max(round(timeout_seconds / 60), 1)
        return (
            f"任务超过 {timeout_minutes} 分钟未完成，已自动放弃",
            {"error_code": "TASK_TIMEOUT", "timeout_seconds": timeout_seconds},
            True,
        )

    try:
        from celery.exceptions import SoftTimeLimitExceeded

        if isinstance(exc, SoftTimeLimitExceeded):
            timeout_seconds = _project_task_timeout_seconds()
            timeout_minutes = max(round(timeout_seconds / 60), 1)
            return (
                f"任务超过 {timeout_minutes} 分钟未完成，已自动放弃",
                {"error_code": "TASK_TIMEOUT", "timeout_seconds": timeout_seconds},
                True,
            )
    except Exception:
        pass

    if is_insufficient_credits_error(exc):
        return INSUFFICIENT_CREDITS_MESSAGE, insufficient_credits_payload(exc), True

    billing_error = find_billing_error(exc)
    if billing_error is not None:
        logger.warning(
            "typed billing failure in project task: %s", billing_error, exc_info=exc
        )
        return (
            billing_error.user_message,
            billing_error_payload(billing_error),
            True,
        )

    try:
        from novelvideo.director_world.pano_sharp import Sharp3DUnavailable

        if isinstance(exc, Sharp3DUnavailable):
            return str(exc), {"error_code": exc.error_code}, True
    except Exception:
        pass

    try:
        from novelvideo.director_world.block_world_builder import BlockWorldUnavailable

        if isinstance(exc, BlockWorldUnavailable):
            return str(exc), {"error_code": exc.error_code}, True
    except Exception:
        pass

    try:
        from novelvideo.shared.provider_errors import (
            content_moderation_payload,
            is_content_moderation_error,
        )

        if is_content_moderation_error(exc):
            payload = content_moderation_payload(exc)
            return str(payload.get("message") or ""), payload, True
    except Exception:
        pass

    try:
        from novelvideo.shared.provider_errors import provider_video_error_payload

        provider_payload = provider_video_error_payload(exc)
        if provider_payload is not None:
            return (
                str(provider_payload.get("message") or ""),
                provider_payload,
                True,
            )
    except Exception:
        pass

    if not isinstance(exc, Exception):
        raise exc
    from novelvideo.utils.error_redaction import safe_exception_message

    return safe_exception_message(exc), {}, False


def _completion_metadata_with_provider_task_id(
    metadata: dict[str, Any],
    result: Any,
) -> dict[str, Any]:
    completion_metadata = dict(metadata)
    if isinstance(result, dict):
        provider_task_id = (
            result.get("provider_task_id")
            or result.get("huimeng_task_id")
            or result.get("newapi_task_id")
        )
        if provider_task_id:
            completion_metadata["provider_task_id"] = str(provider_task_id)
    return completion_metadata


def _ensure_builtin_runners_registered() -> None:
    from novelvideo.task_backend.runners import (  # noqa: F401
        audio,
        character_image,
        episode_assets,
        freezone,
        graph_build,
        identity,
        ingest,
        prop_reference,
        render,
        scene_reference,
        script,
        sketch,
        sketch_edit_execute,
        stage_asset,
        video,
    )


def run_project_task_core_sync(
    delivery: VerifiedTaskDelivery,
    ctx: Any,
    manager: Any,
    *,
    run_task_id: str,
    metadata: dict[str, Any] | None = None,
    local_recovery_stop=None,
    poll_video_once: bool = False,
) -> dict[str, Any]:
    if type(delivery) is not VerifiedTaskDelivery:
        raise InvalidTaskEnvelope() from None

    trusted_egress_context = _build_trusted_egress_context(
        delivery,
        ctx,
        run_task_id=run_task_id,
    )

    task_type = str(delivery.task_type)
    # Placement is checked once, here, before anything is started. Until now a
    # misrouted task only tripped over the guard inside the first progress
    # write, i.e. after it had already taken the dedup slot and begun working.
    # The registry is populated lazily, so make sure it is loaded before asking
    # it — an empty registry would read as "unregistered", not as "free".
    _ensure_builtin_runners_registered()
    requires_home_node = project_task_requires_home_node(task_type)
    if requires_home_node:
        require_project_home_node(ctx, operation="run project task")
    elif not ctx.is_home_node and task_type in PROJECTION_REQUIREMENTS:
        projection = read_projection(delivery.payload)
        if projection is None or projection.task_type != task_type:
            # Projection is optional for the inline/home-node rollback path,
            # but a foreign worker must never fall back to project-local state.
            require_project_home_node(ctx, operation="run unprojected project task")
    episode = int(delivery.episode or 0)
    beat_num = delivery.beat_num
    scope = delivery.scope
    envelope = TrustedRunnerEnvelope(
        {
            "project_id": delivery.project_id,
            "requester_user_id": delivery.requester_user_id,
            "task_type": task_type,
            "episode": episode,
            "beat_num": beat_num,
            "scope": scope,
            "queue_kind": delivery.queue_kind,
            "payload": delivery.payload,
            TRUSTED_EGRESS_CONTEXT_KEY: trusted_egress_context,
        }
    )
    run_metadata = _without_settlement_handles(dict(metadata or {}))
    recovery = None
    if task_type in {"freezone_video_gen", "single_video"}:
        from novelvideo.freezone.video_reconciliation import (
            video_resume_digest,
            video_resume_spec,
        )

        recovery = video_resume_spec(delivery)
        if recovery is not None:
            if video_receipts_are_node_local(get_video_receipt_store()):
                require_project_home_node(ctx, operation="run state-backed video")
            envelope["__video_resume"] = recovery
            if poll_video_once:
                envelope["__poll_video_once"] = True
            if local_recovery_stop is not None:
                envelope["__local_recovery_stop"] = local_recovery_stop
            run_metadata["video_recovery_digest"] = video_resume_digest(recovery)
    try:
        feature_settlement_resolution = asyncio.run(
            _resolve_feature_reservation_id(
                delivery,
                task_type=task_type,
                episode=episode,
                beat_num=beat_num,
                scope=scope,
            )
        )
    except FeatureSettlementResolutionRejected as exc:
        try:
            manager.fail_task_for_project(
                ctx,
                task_type,
                episode,
                beat_num=beat_num,
                scope=scope,
                error=str(exc),
                metadata={**run_metadata, "error_code": exc.code},
                expected_task_id=run_task_id,
            )
        except Exception as terminalization_exc:  # noqa: BLE001
            logger.error(
                "feature_settlement_resolution_rejected_fast_path_failed",
                extra={
                    "safe_error_type": type(terminalization_exc).__name__,
                    "error_id": uuid.uuid4().hex,
                },
            )
        asyncio.run(
            _emit_project_task_metrics(
                ctx,
                task_type,
                episode=episode,
                beat_num=beat_num,
                scope=scope,
                outcome="failed",
            )
        )
        return {"failed": True, "error_code": exc.code}
    except Exception as exc:  # noqa: BLE001
        error_code = "FEATURE_SETTLEMENT_RESOLUTION_FAILED"
        logger.error(
            "feature_settlement_resolution_failed",
            extra={
                "safe_error_type": type(exc).__name__,
                "error_id": uuid.uuid4().hex,
            },
        )
        try:
            manager.fail_task_for_project(
                ctx,
                task_type,
                episode,
                beat_num=beat_num,
                scope=scope,
                error="feature settlement resolution failed",
                metadata={**run_metadata, "error_code": error_code},
                expected_task_id=run_task_id,
            )
        except Exception as terminalization_exc:  # noqa: BLE001
            logger.error(
                "feature_settlement_resolution_fast_path_failed",
                extra={
                    "safe_error_type": type(terminalization_exc).__name__,
                    "error_id": uuid.uuid4().hex,
                },
            )
        asyncio.run(
            _emit_project_task_metrics(
                ctx,
                task_type,
                episode=episode,
                beat_num=beat_num,
                scope=scope,
                outcome="failed",
            )
        )
        return {"failed": True, "error_code": error_code}
    feature_reservation_id = feature_settlement_resolution.reservation_id
    trusted_billing_metadata: dict[str, Any] = (
        feature_settlement_resolution.trusted_billing_metadata()
    )
    payload = delivery.payload if type(delivery.payload) is dict else {}
    billing = payload.get("billing")
    result_billing_version = (
        billing.get("result_billing_version") if type(billing) is dict else None
    )
    # Reconstruct the output-pricing handshake from the verified request and
    # authoritative EE policy. Unsigned delivery hints cannot authorize money
    # movement; a durable enqueue reservation keeps legacy EE on its old path.
    if (
        task_type == "freezone_text_generate"
        and type(result_billing_version) is int
        and result_billing_version == 2
        and feature_settlement_resolution.outcome == "not_applicable"
        and feature_settlement_resolution.feature_key == "freezone.text_generate"
        and feature_settlement_resolution.model_call_credit_policy == "feature_included"
    ):
        trusted_billing_metadata["result_billing_version_ack"] = 2
    if trusted_billing_metadata:
        envelope["billing_metadata"] = trusted_billing_metadata
    timeout_seconds = _project_task_timeout_seconds()
    deadline_monotonic = (
        time.monotonic() + timeout_seconds if timeout_seconds > 0 else None
    )

    _clear_project_task_metrics_context()

    refund_before_execution = (
        refund_undelivered_feature_credit_reservation
        if recovery is not None
        else _refund_feature_credit_reservation
    )
    if asyncio.run(
        is_cancel_requested(
            project_id=str(envelope["project_id"]),
            task_type=task_type,
            episode=episode,
            task_id=run_task_id,
            beat_num=beat_num,
            scope=scope,
        )
    ):
        if recovery is not None:
            current = manager.get_task_for_project(
                ctx, task_type, episode, beat_num=beat_num, scope=scope
            )
            if (
                current is None
                or current.task_id != run_task_id
                or current.status == "completed"
            ):
                return {"skipped": True}
            if (current.metadata or {}).get(
                "settlement_status"
            ) == "awaiting_reconciliation":
                return {"pending": True, "operation_status": "submission_unknown"}
        settlement = asyncio.run(
            refund_before_execution(
                feature_reservation_id,
                metadata={"source": "task_cancelled_before_start"},
            )
        )
        if recovery is not None and not settlement.accepted:
            # A dispatch may have been registered before this worker ever saw
            # its receipt. Preserve the original order while the ledger resolves it.
            return {"pending": True, "operation_status": "submission_unknown"}
        manager.update_progress_for_project(
            ctx,
            task_type,
            episode,
            beat_num=beat_num,
            scope=scope,
            progress=0.0,
            current_task="任务已取消",
            metadata=run_metadata,
            status="cancelled",
            expected_task_id=run_task_id,
        )
        return {"cancelled": True}

    try:
        with (
            project_task_run_context(run_task_id),
            project_task_subprocess_context(
                project_id=str(envelope["project_id"]),
                task_type=task_type,
                episode=episode,
                task_id=run_task_id,
                beat_num=beat_num,
                scope=scope,
                deadline_monotonic=deadline_monotonic,
                timeout_seconds=timeout_seconds,
            ),
        ):
            _set_project_task_metrics_context(
                ctx,
                task_type,
                billing_metadata=trusted_billing_metadata,
            )
            execution_started = manager.begin_task_execution_for_project(
                ctx,
                task_type,
                episode,
                beat_num=beat_num,
                scope=scope,
                expected_task_id=run_task_id,
                metadata=run_metadata,
                **(
                    {"immutable_metadata_keys": ("video_recovery_digest",)}
                    if recovery is not None
                    else {}
                ),
            )
            if not execution_started:
                logger.info(
                    "Skip project task whose queued state was cancelled or replaced: "
                    "project=%s task_type=%s task_id=%s",
                    ctx.project_id,
                    task_type,
                    run_task_id,
                )
                if recovery is not None:
                    recorded = manager.get_task_for_project(
                        ctx, task_type, episode, beat_num=beat_num, scope=scope
                    )
                    if (
                        recorded is None
                        or recorded.task_id != run_task_id
                        or recorded.status != "cancelled"
                    ):
                        return {"skipped": True}
                asyncio.run(
                    refund_before_execution(
                        feature_reservation_id,
                        metadata={
                            "source": "task_cancelled_before_execution",
                            "cancel_requested": True,
                            "business_outcome": "cancelled",
                        },
                    )
                )
                return {"cancelled": True, "cancelled_before_execution": True}

            _ensure_builtin_runners_registered()
            runner = get_project_task_runner(task_type)
            if runner is None:
                error = f"No project task runner registered for task_type={task_type}"
                asyncio.run(
                    _refund_feature_credit_reservation(
                        feature_reservation_id,
                        metadata={"source": "task_runner_missing", "error": error},
                    )
                )
                manager.fail_task_for_project(
                    ctx,
                    task_type,
                    episode,
                    beat_num=beat_num,
                    scope=scope,
                    error=error,
                    metadata=run_metadata,
                    expected_task_id=run_task_id,
                )
                raise RuntimeError(error)

            try:
                envelope["__run_task_id"] = run_task_id
                if deadline_monotonic is not None:
                    envelope["__deadline_monotonic"] = deadline_monotonic
                    envelope["__timeout_seconds"] = timeout_seconds
                # 唯一派发点，绑定本次投递的身份，使闸门总有一个请求作用域的
                # 身份可读——否则「平台任务，允许」与「调用点漏传参数」都是 None。
                # 5 个 runner 在自己函数体内另有绑定，嵌套安全（set/reset 成对）。
                from novelvideo.freezone.library_task_inputs import materialize_library_inputs

                with model_gateway_scope_for_runner(envelope), materialize_library_inputs(
                    envelope, ctx.output_dir
                ) as worker_envelope:
                    result = runner(worker_envelope, ctx)
                if task_type == "freezone_text_generate" and isinstance(result, dict):
                    result = dict(result)
                    result_reservation_id = str(
                        result.pop("__feature_credit_reservation_id", "") or ""
                    ).strip()
                    if result_reservation_id:
                        if (
                            feature_reservation_id
                            and feature_reservation_id != result_reservation_id
                        ):
                            raise RuntimeError(
                                "text result produced a conflicting credit reservation"
                            )
                        feature_reservation_id = result_reservation_id
            except BaseException as exc:
                from novelvideo.freezone.agent_product_operations import (
                    AgentProductSettlementPending,
                )

                from novelvideo.freezone.video_submission import (
                    VideoSubmissionInProgress,
                    VideoSubmissionUnknown,
                )

                if isinstance(exc, VideoSubmissionInProgress):
                    # The owning worker publishes the authoritative task outcome.
                    return {"pending": True, "operation_status": "worker_active"}
                if isinstance(exc, VideoSubmissionUnknown):
                    review = exc.review_metadata()
                    if task_type == "single_video":
                        review["source"] = "single_video_submission_unknown"
                    pending = {
                        "error_code": exc.code,
                        "operation_id": exc.operation_id,
                        "operation_status": review["operation_status"],
                        "reason": exc.reason,
                        **(
                            {"provider_task_id": exc.provider_task_id}
                            if exc.provider_task_id
                            else {}
                        ),
                        "settlement_status": "awaiting_reconciliation",
                    }
                    manager.update_progress_for_project(
                        ctx,
                        task_type,
                        episode,
                        beat_num=beat_num,
                        scope=scope,
                        status="running",
                        current_task="正在核对视频生成结果，无需重复提交",
                        metadata={**run_metadata, **pending},
                        expected_task_id=run_task_id,
                    )
                    meter = get_usage_meter()
                    for reservation_id, method in (
                        (
                            feature_reservation_id,
                            meter.mark_feature_credit_settlement_for_review,
                        ),
                        (
                            exc.reservation_id,
                            meter.mark_model_call_credit_settlement_for_review,
                        ),
                    ):
                        if reservation_id:
                            try:
                                asyncio.run(method(reservation_id, metadata=review))
                            except Exception:
                                logger.exception(
                                    "video settlement review deferred operation_id=%s",
                                    exc.operation_id,
                                )
                    asyncio.run(
                        _emit_project_task_metrics(
                            ctx,
                            task_type,
                            episode=episode,
                            beat_num=beat_num,
                            scope=scope,
                            outcome="pending",
                        )
                    )
                    return {"pending": True, **pending}
                if isinstance(exc, AgentProductSettlementPending):
                    from novelvideo.chat import evidence_metrics

                    evidence_metrics.observe("agent_product_awaiting_reconciliation")
                    if feature_reservation_id:
                        try:
                            asyncio.run(
                                get_usage_meter().mark_feature_credit_settlement_for_review(
                                    feature_reservation_id,
                                    metadata={
                                        "source": "agent_product_late_reconciliation",
                                        "error_code": exc.code,
                                        "operation_id": exc.operation_id,
                                        "operation_status": exc.status,
                                    },
                                )
                            )
                        except Exception:  # noqa: BLE001
                            logger.error(
                                "failed to preserve agent product settlement",
                                extra={"operation_id": exc.operation_id},
                            )
                    failure_payload = {
                        "error_code": exc.code,
                        "operation_id": exc.operation_id,
                        "operation_status": exc.status,
                        "settlement_status": "awaiting_reconciliation",
                    }
                    if task_type in {
                        "freezone_agent_workflow_result",
                        "freezone_agent_recipe_result",
                    }:
                        # The worker is intentionally released while the Agent or
                        # workflow runtime prepares and delivers the product. This is
                        # a durable waiting state, not a task failure. Agent-product
                        # waiters are excluded from lane counters, so keeping the
                        # logical task running does not block the work that will
                        # produce its delivery receipt.
                        logger.info(
                            "agent_product_pending.projecting_task_running "
                            "task_type=%s task_id=%s operation_id=%s "
                            "operation_status=%s settlement_status=%s",
                            task_type,
                            run_task_id,
                            exc.operation_id,
                            exc.status,
                            failure_payload["settlement_status"],
                        )
                        manager.update_progress_for_project(
                            ctx,
                            task_type,
                            episode,
                            beat_num=beat_num,
                            scope=scope,
                            status="running",
                            current_task="等待 Agent 交付工作流草稿",
                            metadata={**run_metadata, **failure_payload},
                            expected_task_id=run_task_id,
                        )
                    else:
                        logger.warning(
                            "agent_product_pending.projecting_task_failed "
                            "task_type=%s task_id=%s operation_id=%s "
                            "operation_status=%s settlement_status=%s",
                            task_type,
                            run_task_id,
                            exc.operation_id,
                            exc.status,
                            failure_payload["settlement_status"],
                        )
                        manager.fail_task_for_project(
                            ctx,
                            task_type,
                            episode,
                            beat_num=beat_num,
                            scope=scope,
                            error="产品结果仍在等待对账",
                            metadata={**run_metadata, **failure_payload},
                            expected_task_id=run_task_id,
                        )
                    asyncio.run(
                        _emit_project_task_metrics(
                            ctx,
                            task_type,
                            episode=episode,
                            beat_num=beat_num,
                            scope=scope,
                            outcome="pending",
                        )
                    )
                    return {"pending": True, **failure_payload}
                if isinstance(exc, RunningTaskAuthorityIndeterminate):
                    logger.warning(
                        "running_task_authz_outcome_indeterminate",
                        extra={"failure_kind": exc.failure_kind},
                    )
                    if feature_reservation_id:
                        try:
                            asyncio.run(
                                get_usage_meter().mark_feature_credit_settlement_for_review(
                                    feature_reservation_id,
                                    metadata={
                                        "source": "task_authz_revalidation_indeterminate",
                                        "error_code": exc.code,
                                        "failure_kind": exc.failure_kind,
                                    },
                                )
                            )
                        except Exception:  # noqa: BLE001
                            logger.error(
                                "failed to persist post-start settlement review",
                                extra={"failure_kind": exc.failure_kind},
                            )
                    failure_payload = {
                        "error_code": exc.code,
                        "failure_kind": exc.failure_kind,
                    }
                    logger.info(
                        "task_refund_deferred_to_review",
                        extra={"failure_kind": exc.failure_kind},
                    )
                    manager.fail_task_for_project(
                        ctx,
                        task_type,
                        episode,
                        beat_num=beat_num,
                        scope=scope,
                        error=str(exc),
                        metadata={**run_metadata, **failure_payload},
                        expected_task_id=run_task_id,
                    )
                    asyncio.run(
                        _emit_project_task_metrics(
                            ctx,
                            task_type,
                            episode=episode,
                            beat_num=beat_num,
                            scope=scope,
                            outcome="failed",
                        )
                    )
                    return {"failed": True, **failure_payload}
                if isinstance(exc, TaskCancelled):
                    asyncio.run(
                        _refund_undelivered_feature_credit_reservation(
                            feature_reservation_id,
                            metadata={"source": "task_cancelled"},
                        )
                    )
                    manager.update_progress_for_project(
                        ctx,
                        task_type,
                        episode,
                        beat_num=beat_num,
                        scope=scope,
                        progress=0.0,
                        current_task="任务已取消",
                        metadata=run_metadata,
                        status="cancelled",
                        expected_task_id=run_task_id,
                    )
                    return {"cancelled": True}
                error, failure_payload, handled = _project_task_failure_for_exception(
                    exc
                )
                asyncio.run(
                    _refund_undelivered_feature_credit_reservation(
                        feature_reservation_id,
                        metadata={
                            "source": "task_failed",
                            "error": error,
                            **failure_payload,
                        },
                    )
                )
                manager.fail_task_for_project(
                    ctx,
                    task_type,
                    episode,
                    beat_num=beat_num,
                    scope=scope,
                    error=error,
                    metadata={
                        **run_metadata,
                        **failure_payload,
                        **exception_failure_signal(exc),
                    },
                    expected_task_id=run_task_id,
                )
                asyncio.run(
                    _emit_project_task_metrics(
                        ctx,
                        task_type,
                        episode=episode,
                        beat_num=beat_num,
                        scope=scope,
                        outcome="failed",
                    )
                )
                if handled:
                    return {"failed": True, **failure_payload}
                raise

            if recovery is not None:
                run_metadata.update(
                    operation_status="delivered",
                    error_code=None,
                    settlement_status=(
                        "awaiting_confirmation"
                        if feature_reservation_id
                        else "not_applicable"
                    ),
                )
            completion_error: BaseException | None = None
            completion_message = "完成"
            if task_type == "freezone_agent_recipe_result" and isinstance(result, dict):
                completion_message = str(result.get("message") or completion_message)
            try:
                manager.complete_task_for_project(
                    ctx,
                    task_type,
                    episode,
                    beat_num=beat_num,
                    scope=scope,
                    result=result or {"ok": True},
                    current_task=completion_message,
                    logs=[completion_message],
                    metadata=_completion_metadata_with_provider_task_id(
                        run_metadata, result
                    ),
                    expected_task_id=run_task_id,
                )
            except BaseException as exc:
                # Runner results are the delivery evidence.  The task-center
                # SQLite row is only an observability/read-model write and may
                # fail after an asset has already been durably saved.
                completion_error = exc

            credit_confirmed = asyncio.run(
                _confirm_feature_credit_reservation(
                    feature_reservation_id,
                    metadata={
                        "source": "task_completed",
                        "business_outcome": "delivered",
                        **_trusted_result_billing_metadata(task_type, result),
                    },
                )
            )
            if credit_confirmed and recovery is not None:
                manager.update_task_metadata_for_project(
                    ctx,
                    task_type,
                    episode,
                    scope=scope,
                    beat_num=beat_num,
                    expected_task_id=run_task_id,
                    metadata={"settlement_status": "confirmation_recorded"},
                )
            if credit_confirmed and task_type in {
                "freezone_agent_recipe_result",
                "freezone_agent_workflow_result",
            }:
                try:
                    manager.update_task_metadata_for_project(
                        ctx,
                        task_type,
                        episode,
                        beat_num=beat_num,
                        scope=scope,
                        expected_task_id=run_task_id,
                        metadata={
                            "feature_credit_confirmed_reservation_id": feature_reservation_id,
                            "feature_credit_confirm_state": credit_confirmed,
                        },
                    )
                except Exception:
                    # The durable delivery remains recoverable by polling.
                    logger.warning("Product credit confirmation marker deferred", exc_info=True)
            if completion_error is not None:
                raise completion_error
            asyncio.run(
                _emit_project_task_metrics(
                    ctx,
                    task_type,
                    episode=episode,
                    beat_num=beat_num,
                    scope=scope,
                    result=result,
                )
            )
        return result or {"ok": True}
    finally:
        _clear_project_task_metrics_context()
        canvas_id = delivery.payload.get("canvas_id")
        if canvas_id and getattr(ctx, "is_home_node", False) and task_type.startswith("freezone_"):
            from novelvideo.freezone.workflow_diagnostics import log_workflow_error
            from novelvideo.freezone.workflow_recovery import wake_for_task
            from novelvideo.task_identity import project_task_state_key

            try:
                task = manager.get_task_for_project(ctx, task_type, episode, beat_num, scope)
                if task is not None and task.task_id == run_task_id and task.status in {"completed", "failed", "cancelled"}:
                    wake_for_task(
                        Path(ctx.state_dir), canvas_id=str(canvas_id),
                        task_key=project_task_state_key(task_type, ctx.project_id, episode, beat_num, scope),
                        operation_id=str(delivery.payload.get("product_operation_id") or ""),
                    )
            except Exception as exc:
                # Wakeup is optional. The durable recovery queue will retry.
                log_workflow_error("task_recovery_wakeup", exc)
