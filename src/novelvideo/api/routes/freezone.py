"""Freezone REST 接口。

所有接口统一挂在 `/api/v1/projects/{project}/freezone/*` 下，并沿用
SuperTale 现有鉴权约定（`Depends(get_api_user)`）。
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import logging
import math
import os
import re
import shutil
import time
import uuid
from collections.abc import Mapping
from contextvars import ContextVar
from copy import deepcopy
from functools import partial
from pathlib import Path
from typing import Annotated, Any, Awaitable, Callable, Literal, Optional
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit

from fastapi import (
    APIRouter,
    Body,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

from novelvideo.api.routes.product_surfaces import require_world_generation_access
from novelvideo.api.routes.voice_design import (
    SaveUserVoiceRequest,
    UserVoiceResponse,
    VoiceDesignRoute,
    _required_candidate,
)
from novelvideo.audio.voice_design_storage import (
    CandidateStorageError,
    VoiceDesignStorage,
)
from novelvideo.seedance2_i2v.character_voice_storage import (
    persistent_voice_lock,
    run_voice_media_operation,
)
from novelvideo.freezone.audio_node import recover_user_audio_voice_save
from novelvideo.api.auth import (
    _EFFECTIVE_ACCESS_DENIED,
    get_api_user,
    is_external_agent_key_session,
    require_project_scope,
)
from novelvideo.api.workflow_reads import (
    WorkflowReadBusy,
    workflow_read_executor,
    workflow_read_maintenance,
    workflow_read_stage,
    WorkflowDiagnosticsRoute,
)
from novelvideo.chat import evidence_metrics
from novelvideo.chat import service as chat_service
from novelvideo.api.deps import (
    make_cognee_store_for_context,
    make_sqlite_store,
    make_sqlite_store_for_context,
    make_static_url_for_context,
    sqlite_store_for_context_scope,
)
from novelvideo.api.schemas import (
    FreezoneImageAnimateRequest,
    FreezoneImageVectorizeRequest,
    FreezoneImageAnimateGifRequest,
    CanvasCreateRequest,
    CanvasLocale,
    CanvasPayload,
    AgentCanvasCommandsRequest,
    AgentCanvasContextRequest,
    CanvasConfirmationRequest,
    CanvasConfirmationDecisionRequest,
    CreateIdentityAssetRequest,
    FreezoneAnalyzeShotsRequest,
    FreezoneAnalyzeVideoStoryRequest,
    FreezoneAssetCopyRequest,
    FreezoneAssetLibraryFolderPatchRequest,
    FreezoneAssetLibraryFolderRequest,
    FreezoneAssetLibraryItemPatchRequest,
    FreezoneAudioMusicRequest,
    FreezoneAudioSeparateRequest,
    FreezoneAudioSpeechRequest,
    FreezoneCharacterMultiViewRequest,
    FreezoneEditRequest,
    FreezoneExtractFramesRequest,
    FreezoneFrameFromContextRequest,
    FreezoneGenRequest,
    FreezoneImageCameraConfig,
    FreezoneImageReversePromptRequest,
    FreezoneImageToBlockoutRequest,
    FreezoneImageStyleConfig,
    FreezoneImageTemplateMode,
    FreezoneImageTo3GSRequest,
    FreezoneImageToVideoRequest,
    FreezoneJobAcceptedResponse,
    FreezoneKeyframeVideoRequest,
    FreezoneMarkDetectRequest,
    FreezoneMarkDetectResponse,
    FreezoneOutpaintRequest,
    FreezoneRecipeCompileBatchRequest,
    FreezoneRecipeCompileBatchResponse,
    FreezoneRecipeCompileRequest,
    FreezoneRecipeCompileResponse,
    FreezoneRecipeTextGenerateResponse,
    FreezoneRedrawRequest,
    FreezoneRelightRequest,
    FreezoneScene360Request,
    FreezoneSketchFromContextRequest,
    FreezoneStageAssetAcceptedResponse,
    FreezoneStoryScriptCharacterRef,
    FreezoneStoryScriptGenerateRequest,
    FreezoneTemplateEditRequest,
    FreezoneTextGenerateRequest,
    FreezoneTextTranslateRequest,
    FreezoneThreeDViewerScreenshotRequest,
    FreezoneUpscaleRequest,
    FreezoneVideoBreakdownRequest,
    FreezoneVideoCharacterLibraryItemRequest,
    FreezoneVideoComposeRequest,
    FreezoneVideoComposeStudioRequest,
    FreezoneStudioExportRequest,
    FreezoneStudioFilmEditRequest,
    FreezoneStudioMediaImportRequest,
    FreezoneVideoEditRequest,
    FreezoneVideoExtendRequest,
    FreezoneVideoEraseRequest,
    FreezoneVideoGenRequest,
    FreezoneVideoOmniGenRequest,
    FreezoneVideoUpscaleRequest,
    ImpactRequest,
    OkResponse,
    PresetCanvasRequest,
    ProjectionPresetCanvasRequest,
    ProjectionRemoveRequest,
    ProjectionStatusRequest,
    PushRequest,
)
from novelvideo.chat.hermes_workspace import (
    list_freezone_hermes_workflow_skills,
    sync_freezone_hermes_workflow_skills,
)
from novelvideo.api.task_start_errors import handle_task_start_runtime_error
from novelvideo.api.upload_workers import run_asset_upload_operation
from novelvideo.config import (
    IMAGE_GENERATION_SELECTIONS,
    image_generation_selection_options,
    infer_image_generation_selection,
)
from novelvideo.director_world import DirectorWorldService
from novelvideo.director_world.staging_prop_ai import generate_ai_staging_prop
from novelvideo.generators.render_identity_guard import render_ai_detection_error
from novelvideo.freezone import canvas_store
from novelvideo.freezone.agent_canvas import (
    CanvasInlineMediaError,
    CanvasNotFoundError,
    answer_agent_canvas_context,
    dispatch_agent_canvas,
)
from novelvideo.freezone.agent_canvas_config import agent_canvas_executor
from novelvideo.freezone.agent_canvas_metrics import count as count_canvas_metric
from novelvideo.freezone.canvas_core_client import CanvasCoreServiceError
from novelvideo.freezone.canvas_core_pool import CanvasCoreError
from novelvideo.freezone.canvas_creation import create_user_canvas, describe_project_canvases
from novelvideo.freezone.canvas_links import canvas_page_url, public_origin
from novelvideo.freezone.canvas_presence import canvas_browser_open
from novelvideo.freezone import canvas_confirmations, upload_tickets
from novelvideo.freezone.canvas_command_bridge import (
    canvas_command_idempotency_key,
    put_pending_canvas_command,
)
from novelvideo.freezone.canvas_ui_locale import recorded_ui_locale
from novelvideo.freezone.agent_bundle_store import (
    export_agent_bundle,
    install_agent_bundle,
    validate_agent_bundle,
)
from novelvideo.freezone.agent_config_store import (
    delete_user_agent_config_item,
    list_user_agent_config_items,
    save_user_agent_config_item,
)
from novelvideo.freezone.asset_copy import (
    AssetCopyError,
    allocate_target_path,
    copy_project_file,
    copy_project_snapshot,
    parse_project_asset_url,
    resolve_source_file,
)
from novelvideo.i18n_message import lmsg, log_lines_text
from novelvideo.media_model_request_schema import (
    MediaModelSchemaError,
    media_model_request_endpoint,
    media_request_schema_for_mode,
    normalize_media_model_mode,
    validate_media_model_params,
    validate_media_request_schema,
)
from novelvideo.ports.authz import find_authz_error
from novelvideo.freezone.audio_node import (
    VOICE_FILE_UNREADABLE_MESSAGE,
    DuplicateVoiceNameError,
    VoicePrerequisiteError,
    create_user_audio_voice,
    delete_user_audio_voice,
    user_audio_voice_name_taken,
    freezone_audio_eleven_music_output_path,
    freezone_audio_speech_output_path,
    generate_freezone_audio_speech,
    is_readable_audio_file,
    list_user_audio_voices,
    resolve_speech_voice,
    resolve_user_audio_voice,
)
from novelvideo.freezone.canvas_events import append_canvas_event, canvas_event_actor
from novelvideo.freezone.canvas_inline_media import inline_media_fields
from novelvideo.freezone.canvas_lock import CanvasLockBusy
from novelvideo.freezone.canvas_media_scope import (
    CanvasMediaScopeError,
    reject_new_foreign_media_refs,
    scan_foreign_media_refs,
)
from novelvideo.freezone.canvas_static_urls import (
    migrate_canvas_static_urls_in_memory,
    sanitize_project_local_paths_in_memory,
)
from novelvideo.freezone.history import (
    append_generation_history,
    build_node_history_record,
    delete_generation_history_record,
    generation_history_path,
    read_canvas_generation_history,
    read_generation_history,
)
from novelvideo.freezone.workflow_draft_delivery import (
    canvas_receipt_delivered,
    record_workflow_draft_delivery,
    release_unapplied_workflow_draft,
    workflow_draft_identity,
)
from novelvideo.freezone.workflow_drafts import (
    bind_workflow_draft_task,
    cancel_workflow_draft,
    claim_workflow_draft_confirmation,
    create_workflow_draft,
    finish_workflow_draft_confirmation,
    patch_workflow_draft,
    prune_expired_workflow_drafts,
    read_workflow_draft,
    record_workflow_draft_revision_conflict,
    workflow_draft_revision_conflict_pending,
)
from novelvideo.freezone.agent_product_operations import (
    AgentProductOperationTerminal,
    PRODUCT_TASK_TYPES,
    bind_agent_product_model_execution,
    bind_agent_product_task,
    create_agent_product_operation,
    finish_agent_product_operation,
    is_direct_voice_recipe_action,
    list_agent_product_operations_for_session,
    matched_product_task,
    product_settlement_complete,
    product_reservation,
    workflow_operation_matches,
    is_recipe_compile_receipt,
    read_agent_generation_session,
    read_agent_product_operation,
    read_recipe_model_prompt,
    save_agent_generation_session,
    terminalize_undelivered_agent_product_task,
    workflow_result_attempt_required,
)
from novelvideo.freezone.workflow_runs import (
    RECIPE_ATTEMPT_ENDED_MARKER,
    RECIPE_ATTEMPT_ENDED_STATUSES,
    _validate_action_artifact,
    WorkflowRunIdempotencyConflict,
    WorkflowRunLeaseConflict,
    WorkflowRunOwnerConflict,
    bind_workflow_action_product_operation,
    bind_workflow_media_task,
    claim_workflow_media_action,
    create_workflow_run,
    get_server_workflow_media_link,
    interrupt_stale_workflow_runs,
    list_workflow_runs,
    prune_workflow_runs,
    read_workflow_run,
    reclaim_failed_workflow_media_action,
    renew_workflow_media_claim,
    reconcile_workflow_runs_with_canvas_nodes,
    reconcile_workflow_runs_with_canvas_results,
    reconcile_workflow_runs_with_tasks,
    recipe_attempt_ended_message,
    update_workflow_run,
    workflow_media_failure_awaits_retry,
)
from novelvideo.freezone.image_node import (
    DEFAULT_IMAGE_REVERSE_PROMPT_INSTRUCTION,
    reverse_prompt_from_image,
)
from novelvideo.freezone.mark_node import detect_freezone_mark
from novelvideo.freezone.library_files import library_file_scope
from novelvideo.freezone.library_task_inputs import prepare_library_inputs
from novelvideo.freezone.paths import (
    CANVAS_ID_RE,
    canvases_dir,
    freezone_root,
    is_writable_canvas_id,
    output_path_for_job,
    outputs_dir,
    resolve_static_url_to_path,
    safe_upload_filename,
    uploads_dir,
)
from novelvideo.freezone.presets import (
    build_asset_preset_context,
    build_beat_preset_context,
    build_canvas_payload_from_context,
    build_episode_preset_context,
    canvas_id_for_preset,
    preset_key_for_request,
)
from novelvideo.freezone.route_helpers import (
    FREEZONE_DEFAULT_IMAGE_MODEL,
)
from novelvideo.freezone.recipe_runtime import (
    RecipeCompileResult,
    RecipeRuntimeError,
    compile_recipe_prompt_batch,
    compile_recipe_prompt_result,
    generate_recipe_text,
)
from novelvideo.freezone.studio import (
    STUDIO_FILM_MISSING,
    StudioError,
    build_studio_film,
    edit_studio_film,
    ensure_studio_session,
    film_dir_for_node,
    import_media_to_film,
    openfilm_studio_enabled,
    read_studio_film,
    studio_export_film_dir,
    studio_film_for_node,
    studio_film_exists,
)
from novelvideo.ports import get_usage_meter
from novelvideo.ports.local.usage import NoOpUsageMeter
from novelvideo.freezone.route_helpers import (
    accepted_job_response as _accepted_job_response,
)
from novelvideo.freezone.route_helpers import (
    build_erase_prompt as _build_erase_prompt,
)
from novelvideo.freezone.route_helpers import (
    build_multi_view_prompt as _build_multi_view_prompt,
)
from novelvideo.freezone.route_helpers import (
    build_outpaint_prompt as _build_outpaint_prompt,
)
from novelvideo.freezone.route_helpers import (
    build_redraw_prompt as _build_redraw_prompt,
)
from novelvideo.freezone.route_helpers import (
    build_relight_prompt as _build_relight_prompt,
)
from novelvideo.freezone.route_helpers import (
    build_scene_360_prompt as _build_scene_360_prompt,
)
from novelvideo.freezone.route_helpers import (
    build_image_template_prompt,
    build_template_edit_prompt as _build_template_edit_prompt,
)
from novelvideo.freezone.route_helpers import (
    build_upscale_prompt as _build_upscale_prompt,
)
from novelvideo.freezone.route_helpers import (
    get_freezone_image_camera_options as _get_freezone_image_camera_options,
)
from novelvideo.freezone.route_helpers import (
    get_freezone_image_style_asset_base as _get_freezone_image_style_asset_base,
)
from novelvideo.freezone.route_helpers import (
    get_freezone_image_style_manifest_version as _get_freezone_image_style_manifest_version,
)
from novelvideo.freezone.route_helpers import (
    get_freezone_image_style_templates as _get_freezone_image_style_templates,
)
from novelvideo.freezone.route_helpers import (
    infer_scene_id_from_master_path as _infer_scene_id_from_master_path,
)
from novelvideo.freezone.route_helpers import (
    load_video_character_items_by_ids as _load_video_character_items_by_ids,
)
from novelvideo.freezone.route_helpers import (
    merge_prompt_with_style_and_camera as _merge_prompt_with_style_and_camera,
)
from novelvideo.freezone.route_helpers import (
    new_freezone_job_id as _new_job_id,
)
from novelvideo.freezone.route_helpers import (
    prepare_padded_outpaint_base as _prepare_padded_outpaint_base,
)
from novelvideo.freezone.route_helpers import (
    resolve_freezone_image_provider as _resolve_freezone_image_provider,
)
from novelvideo.freezone.route_helpers import (
    resolve_outpaint_aspect_ratio as _resolve_outpaint_aspect_ratio,
)
from novelvideo.freezone.route_helpers import (
    resolve_url_list as _resolve_url_list,
)
from novelvideo.freezone.route_helpers import (
    split_provider_and_model as _split_provider_and_model,
)
from novelvideo.freezone.route_helpers import (
    template_edit_aspect_ratio as _template_edit_aspect_ratio,
)
from novelvideo.freezone.skill_registry import (
    ResolvedSkillInput,
    SkillDefinition,
    SkillErrorEnvelope,
    SkillInputAcceptSpec,
    SkillRunOutput,
    SkillRunRequest,
    SkillRunResponse,
    SkillRunResult,
    find_skill,
    list_skills,
)
from novelvideo.freezone.slots import (
    AUDIO_SUFFIXES,
    SCENE_ASSET_KINDS,
    VIDEO_SUFFIXES,
    IdentityTarget,
    PushTarget,
    backup_slot_if_exists,
    compute_slot_impact,
    is_global_asset_slot,
    record_slot_stale_marks,
    slot_target_path,
    sync_slot_after_write,
    validate_source_for_slot,
)
from novelvideo.freezone.text_node import (
    bind_story_script_assets,
    generate_freezone_text,
    generate_freezone_story_script,
    generate_freezone_story_script_with_vision,
    translate_freezone_text,
)
from novelvideo.freezone.video_node import (
    MAINLINE_FOLDER_KEY,
    add_video_character_folder,
    add_video_character_library_item,
    build_freezone_image_to_video_prompt,
    build_freezone_keyframe_video_prompt,
    build_freezone_omni_video_prompt,
    build_freezone_video_extend_prompt,
    build_freezone_video_prompt,
    delete_video_character_folder,
    delete_video_character_library_item,
    get_freezone_video_model_options,
    get_video_camera_template,
    get_video_camera_templates,
    is_freezone_happyhorse_backend,
    is_freezone_seedance2_backend,
    is_retired_video_node_model,
    library_folder_keys,
    load_video_character_folders,
    load_video_character_library,
    sync_mainline_assets_into_library,
    normalize_freezone_seedance2_scene_optimize,
    normalize_video_aspect_ratio,
    normalize_video_duration_for_backend,
    normalize_video_resolution_for_backend,
    rename_video_character_library_item,
    resolve_freezone_video_backend,
    supported_image_aspect_ratio,
    summarize_omni_reference_counts,
    update_video_character_folder,
    validate_omni_reference_audio_durations,
    validate_omni_reference_limits,
    MAX_OMNI_REFERENCE_AUDIO_SECONDS,
    MAX_OMNI_REFERENCE_AUDIO_TOTAL_SECONDS,
    MIN_OMNI_REFERENCE_AUDIO_SECONDS,
)
from novelvideo.models import CharacterIdentity, beat_scene_id, real_detected_identities
from novelvideo.project_config import (
    load_effective_narration_style_for_voice_from_state_dir,
    load_narrator_reference_audio_from_state_dir,
)
from novelvideo.project_context import (
    ProjectContext,
    is_record_home_node,
    require_project_home_node,
    resolve_project_context,
)
from novelvideo.seedance2_i2v.voice_clone import resolve_character_voice
from novelvideo.ports import (
    get_auth_port,
    get_auth_session_port,
    get_project_registry,
    get_task_backend,
)
from novelvideo.ports.auth_contract import AuthError, AuthFailureReason
from novelvideo.ports.registry import PortNotRegistered
from novelvideo.task_backend.signing import TaskEnvelopeSigningConfigError
from novelvideo.task_identity import (
    project_task_state_key,
    selection_scope,
    task_config_scope,
    task_state_key,
)
from novelvideo.video_billing import (
    probe_total_video_duration_seconds,
    probe_video_duration_seconds,
)
from novelvideo.task_state import get_task_manager, read_task_failure_details
from novelvideo.utils.background_anchor import copy_to_beat_selected_background
from novelvideo.utils.document_parsers import count_billable_text_chars
from novelvideo.utils.path_resolver import (
    PathResolver,
    canonical_beat_director_env_only_path,
    canonical_beat_selected_background_path,
    canonical_identity_costume_path,
    canonical_identity_path,
    canonical_identity_portrait_path,
    canonical_portrait_path,
    canonical_prop_reference_path,
    canonical_scene_master_path,
    canonical_scene_reverse_master_path,
)
from novelvideo.utils.static_urls import project_static_url
from novelvideo.freezone.audio_tasks import AudioTaskInput, AudioTaskQuoteInput, Operation, TASK_TYPE as AUDIO_CREATION_TASK
from novelvideo.utils.upload_safety import MAX_PROJECT_UPLOAD_BYTES, create_staged_upload_file


async def _resolve_freezone_project(
    project: str,
    user: dict,
    *,
    required_role: str = "editor",
    require_home_node: bool = True,
) -> tuple[ProjectContext, str, str, Path, str]:
    """解析 freezone 项目上下文。

    `require_home_node=False` 只给画布那 13 条路由用（B2 步 11，按 `TCP-P60` 收窄）。
    这一道守卫是**全部 72 条 freezone 路由**共用的，删掉它等于连另外 58 条读写
    `Path(ctx.output_dir)` 本地文件、既无租约也无共享存储交代的路由一起放开，
    与 B2 §6.3「逐个撤、不批量撤」冲突；故默认值保持 `True`，逐个调用点撤。
    """
    ctx = await resolve_project_context(
        user=user,
        project_id=project,
        required_role=required_role,
    )
    if require_home_node:
        require_project_home_node(ctx, operation="access freezone project files")
    return (
        ctx,
        ctx.owner_username,
        ctx.project_name,
        Path(ctx.output_dir),
        str(ctx.output_dir),
    )


async def _resolve_media_path(url: str, project_dir: Path) -> Path:
    # A library reference may need to be downloaded before its path can be used.
    return await asyncio.to_thread(resolve_static_url_to_path, url, project_dir)


async def _resolve_media_paths(project_dir: Path, urls: list[str]) -> list[str]:
    return await asyncio.to_thread(_resolve_url_list, project_dir, urls)


async def _enqueue_project_task(ctx: ProjectContext, *, payload: dict, **kwargs):
    return await get_task_backend().enqueue_project_task(
        ctx, payload=prepare_library_inputs(payload, ctx), **kwargs
    )


def _raise_project_context_required(task_type: str) -> None:
    raise HTTPException(
        503,
        f"Project context required for {task_type}.",
    )


def _handle_task_start_runtime_error(message: str, exc: RuntimeError) -> None:
    handle_task_start_runtime_error(logger, message, exc)


def _raise_if_recipe_attempt_ended(operation: dict[str, Any]) -> None:
    """Refuse further work on a settled Recipe attempt; only a rerun can proceed."""
    status = str(operation.get("status") or "")
    if status in RECIPE_ATTEMPT_ENDED_STATUSES:
        raise HTTPException(409, recipe_attempt_ended_message(status))


async def _raise_if_recipe_attempt_ended_now(state_dir: Path, operation_id: str) -> None:
    """Re-read the operation so a concurrently settled attempt reports as ended."""
    current = await asyncio.to_thread(
        read_agent_product_operation, project_dir=state_dir, operation_id=operation_id
    )
    if current is not None:
        _raise_if_recipe_attempt_ended(current)


def _is_recipe_attempt_ended(exc: HTTPException) -> bool:
    return exc.status_code == 409 and RECIPE_ATTEMPT_ENDED_MARKER in str(exc.detail)


def _verified_workflow_media_link(
    *,
    ctx: ProjectContext,
    project_dir: Path,
    canvas_id: str | None,
    node_id: str | None,
    operation_id: str,
    attempt_id: str,
) -> dict[str, str]:
    """Bind a media submission to its admitted Recipe attempt before enqueue."""
    if not operation_id and not attempt_id:
        return {}
    if not all((operation_id, attempt_id, canvas_id, node_id)):
        raise HTTPException(400, "incomplete workflow media link")
    operation = read_agent_product_operation(
        project_dir=_canvas_state_project_dir(ctx, project_dir),
        operation_id=operation_id,
    )
    metadata = (operation or {}).get("metadata") or {}
    if (
        operation is None
        or operation.get("product_kind") != "recipe_result"
        or operation.get("project_id") != ctx.project_id
        or operation.get("canvas_id") != canvas_id
        or operation.get("artifact_id") != node_id
        or metadata.get("generation_attempt_id") != attempt_id
        or metadata.get("node_id") != node_id
        or not metadata.get("workflow_run_id")
    ):
        raise HTTPException(
            409, "workflow media link does not match admitted Recipe attempt"
        )
    _raise_if_recipe_attempt_ended(operation)
    return {
        "product_operation_id": operation_id,
        "generation_attempt_id": attempt_id,
    }


async def _enqueue_claimed_workflow_media(
    *,
    ctx: ProjectContext,
    project_dir: Path,
    task_type: str,
    queue_kind: str,
    payload: dict[str, Any],
    job_id: str,
    claim_canvas_id: str | None = None,
    claim_node_id: str | None = None,
) -> dict:
    """Use the durable workflow claim and task scope for one media submission."""
    payload = prepare_library_inputs(payload, ctx)
    canvas_id = claim_canvas_id if claim_canvas_id is not None else str(payload.get("canvas_id") or "")
    node_id = claim_node_id if claim_node_id is not None else str(payload.get("node_id") or "")
    operation_id = str(payload.get("product_operation_id") or "")
    server_link = get_server_workflow_media_link() if not operation_id else None
    attempt_id = str(payload.get("generation_attempt_id") or "")
    if server_link is not None:
        try:
            run = await asyncio.to_thread(
                read_workflow_run,
                project_dir=_canvas_state_project_dir(ctx, project_dir),
                canvas_id=canvas_id,
                run_id=server_link["run_id"],
            )
        except ValueError:
            run = None
        if (
            run is None
            or run["canvas_id"] != canvas_id
            or server_link["node_id"] != node_id
        ):
            raise HTTPException(
                409, "server workflow media link does not match the submitted node"
            )
        attempt_id = server_link["generation_attempt_id"]
    if operation_id or server_link is not None:
        identity = {
            key: value
            for key, value in payload.items()
            if key
            not in {
                "job_id",
                "project_dir",
                "billing",
                "task_family",
                "task_label",
                "display_name",
                "task_summary",
            }
        }
        fingerprint = hashlib.sha256(
            json.dumps(
                {"task_type": task_type, "payload": identity},
                sort_keys=True,
                ensure_ascii=False,
                separators=(",", ":"),
                default=str,
            ).encode("utf-8")
        ).hexdigest()
        async def current_claim() -> dict[str, Any]:
            try:
                return await asyncio.to_thread(
                    claim_workflow_media_action,
                    project_dir=_canvas_state_project_dir(ctx, project_dir),
                    project_id=ctx.project_id,
                    canvas_id=canvas_id,
                    node_id=node_id,
                    operation_id=operation_id,
                    attempt_id=attempt_id,
                    run_id=server_link["run_id"] if server_link is not None else "",
                    task_type=task_type,
                    fingerprint=fingerprint,
                )
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc

        async def claimed_task(claimed: dict[str, Any]) -> Any:
            scope = str(claimed["job_id"])
            task = await asyncio.to_thread(
                get_task_manager().get_task_for_project, ctx, task_type, 0, scope=scope
            )
            if task is None and not claimed["created"]:
                deadline = time.monotonic() + 1.0
                while task is None and time.monotonic() < deadline:
                    await asyncio.sleep(0.05)
                    task = await asyncio.to_thread(
                        get_task_manager().get_task_for_project,
                        ctx, task_type, 0, scope=scope,
                    )
            return task

        claim = await current_claim()
        existing = await claimed_task(claim)
        for _ in range(3):
            if existing is None or str(existing.status or "") != "failed":
                break
            # A retryable provider failure leaves the claim on a failed task;
            # the runner's next recorded retry gets a fresh job (issue #681).
            retry_claim = await asyncio.to_thread(
                reclaim_failed_workflow_media_action,
                project_dir=_canvas_state_project_dir(ctx, project_dir),
                project_id=ctx.project_id,
                canvas_id=canvas_id,
                run_id=claim["run_id"],
                node_id=node_id,
                operation_id=operation_id,
                attempt_id=attempt_id,
                task_type=task_type,
                fingerprint=fingerprint,
                failed_job_id=str(claim["job_id"]),
            )
            if retry_claim is not None:
                claim, existing = retry_claim, None
                break
            # A concurrent duplicate may have just moved the claim; follow it
            # instead of handing back the failed task it replaced.
            latest = await current_claim()
            if latest["job_id"] == claim["job_id"]:
                break
            claim = latest
            existing = await claimed_task(claim)
        job_id = str(claim["job_id"])
        payload["job_id"] = job_id
        task_key = project_task_state_key(task_type, ctx.project_id, 0, scope=job_id)
        if existing is not None:
            await _cancel_claimed_media_if_run_cancelled(
                ctx=ctx,
                project_dir=project_dir,
                canvas_id=canvas_id,
                run_id=claim["run_id"],
                task=existing,
            )
            return _project_job_response(
                task_type=task_type,
                ctx=ctx,
                job_id=job_id,
                backend=str((existing.metadata or {}).get("backend") or "celery"),
                queue=(existing.metadata or {}).get("queue"),
                task_id=existing.task_id,
            )
        run = await workflow_read_executor().run(
            "response_detail", read_workflow_run,
            project_dir=_canvas_state_project_dir(ctx, project_dir),
            canvas_id=canvas_id,
            run_id=claim["run_id"],
        )
        if run is None or run.get("status") != "running":
            raise HTTPException(409, "workflow run is no longer active")
        if not claim["created"]:
            if task_type == "freezone_video_gen":
                from novelvideo.freezone.workflow_video_receipts import archived_video_status

                action = next((row for row in run["actions"] if row["node_id"] == node_id
                               and row["job_id"] == job_id and row["task_key"] == task_key), None)
                if action is None:
                    raise HTTPException(409, "workflow media task claim changed")
                archived = await asyncio.to_thread(
                    archived_video_status, ctx, canvas_id, action, get_task_manager(),
                    include_pending=True,
                )
                if archived:
                    return _project_job_response(
                        ctx=ctx, task_type=task_type, job_id=job_id, backend="archive", queue=None,
                        task_id=action.get("receipt_task_id") or archived.get("receipt_task_id"),
                    )
            age = time.time() - float(claim["claimed_at"] or 0)
            if age < 10:
                raise HTTPException(503, "workflow media submission is still starting")
            if age > 600:
                raise HTTPException(409, "workflow media claim needs recovery")
            renewed = await asyncio.to_thread(
                renew_workflow_media_claim,
                project_dir=_canvas_state_project_dir(ctx, project_dir),
                run_id=claim["run_id"],
                node_id=node_id,
                operation_id=operation_id,
                job_id=job_id,
                claimed_at=float(claim["claimed_at"]),
            )
            if not renewed:
                raise HTTPException(503, "workflow media submission is being recovered")
    queued = await get_task_backend().enqueue_project_task(
        ctx,
        product_surface="freezone",
        task_type=task_type,
        queue_kind=queue_kind,
        episode=0,
        scope=job_id,
        payload=payload,
    )
    if operation_id or server_link is not None:
        await asyncio.to_thread(
            bind_workflow_media_task,
            project_dir=_canvas_state_project_dir(ctx, project_dir),
            run_id=claim["run_id"],
            node_id=node_id,
            operation_id=operation_id,
            job_id=job_id,
            task_type=task_type,
            task_key=task_key,
            receipt_task_id=(queued.task_state.task_id if task_type == "freezone_video_gen" else None),
        )
        await _cancel_claimed_media_if_run_cancelled(
            ctx=ctx,
            project_dir=project_dir,
            canvas_id=canvas_id,
            run_id=claim["run_id"],
            task=queued.task_state,
        )
    return _project_job_response(
        task_type=task_type,
        ctx=ctx,
        job_id=job_id,
        backend=queued.backend,
        queue=queued.queue,
        task_id=queued.task_state.task_id,
    )


async def _cancel_claimed_media_if_run_cancelled(
    *,
    ctx: ProjectContext,
    project_dir: Path,
    canvas_id: str,
    run_id: str,
    task: Any,
) -> None:
    run = await asyncio.to_thread(
        read_workflow_run,
        project_dir=_canvas_state_project_dir(ctx, project_dir),
        canvas_id=canvas_id,
        run_id=run_id,
    )
    if run is None or run.get("status") != "cancelled":
        return
    if task.status not in {"pending", "starting", "submitting", "queued", "running"}:
        return
    try:
        await get_task_backend().cancel_project_task(ctx, task)
    except Exception as exc:
        logger.exception("failed to cancel media task after workflow cancellation")
        raise HTTPException(503, "workflow media task cancellation is pending") from exc


_generation_billing_probe = ContextVar("freezone_generation_billing_probe", default=False)


class _GenerationBillingProbe(Exception):
    def __init__(self, feature_key: str, params: dict, quantity: int):
        self.feature_key = feature_key
        self.params = params
        self.quantity = quantity


async def _start_or_enqueue_freezone_video_gen(
    *,
    ctx: ProjectContext | None,
    username: str,
    project: str,
    project_dir: Path,
    output_dir: str,
    job_id: str,
    prompt: str,
    reference_items: list[dict],
    aspect_ratio: str,
    resolution: str,
    duration_seconds: int | None,
    generate_audio: bool,
    human_review: bool,
    scene_optimize: str | None,
    backend: str,
    last_frame_path: str | None = None,
    audio_setting: str | None = None,
    canvas_id: str | None = None,
    node_id: str | None = None,
    product_operation_id: str = "",
    generation_attempt_id: str = "",
    model_id: str | None = None,
    catalog_id: str | None = None,
    gen_mode: str | None = None,
    requested_gen_mode: str | None = None,
    model_params: dict[str, Any] | None = None,
    request_schema: dict[str, Any] | None = None,
    capabilities: dict[str, Any] | None = None,
    image_animate_gif: bool = False,
) -> dict:
    from novelvideo.api.routes.model_credits import (
        freezone_video_generate_task_billing,
    )
    from novelvideo.freezone.video_node import effective_video_human_review

    human_review = effective_video_human_review(
        human_review,
        gen_mode=gen_mode,
        reference_items=reference_items,
        last_frame_path=last_frame_path,
    )

    workflow_link: dict[str, str] = {}
    if ctx is not None:
        await _require_scoped_media_model(
            "video",
            catalog_id or model_id or backend,
            requester_user_id=ctx.requester_user_id,
        )
        workflow_link = _verified_workflow_media_link(
            ctx=ctx,
            project_dir=project_dir,
            canvas_id=canvas_id,
            node_id=node_id,
            operation_id=product_operation_id,
            attempt_id=generation_attempt_id,
        )

    from novelvideo.freezone.reference_validation import validate_reference_media

    validation_items = list(reference_items)
    if last_frame_path and not any(
        item.get("path") == last_frame_path for item in validation_items
    ):
        validation_items.append(
            {"type": "image", "path": last_frame_path, "role": "last_frame"}
        )
    reference_errors = await asyncio.to_thread(
        validate_reference_media, validation_items, capabilities or {}, project_dir
    )
    if reference_errors:
        raise HTTPException(
            400, detail={"code": "REFERENCE_MEDIA_INVALID", "errors": reference_errors}
        )

    # Catalog fields are optional for backward compatibility. Missing means
    # the legacy behavior (native audio supported); an explicit false is an
    # authoritative capability boundary and cannot be bypassed by old clients.
    effective_generate_audio = bool(generate_audio)
    if (capabilities or {}).get("supportsGenerateAudio") is False:
        effective_generate_audio = False

    video_input_paths = [
        str(item.get("path") or "").strip()
        for item in reference_items
        if str(item.get("type") or "").strip().lower() == "video"
        and str(item.get("path") or "").strip()
    ]
    video_duration_bounds = _catalog_reference_duration_bounds(capabilities, "video")
    measured_video_durations: list[tuple[str, float]] | None = None
    try:
        if video_input_paths and any(
            value is not None for value in video_duration_bounds
        ):
            video_seconds = await asyncio.gather(
                *(probe_video_duration_seconds(path) for path in video_input_paths)
            )
            measured_video_durations = [
                (Path(path).name or f"video{index}", seconds)
                for index, (path, seconds) in enumerate(
                    zip(video_input_paths, video_seconds), start=1
                )
            ]
            input_video_duration_seconds = sum(video_seconds)
        else:
            input_video_duration_seconds = await probe_total_video_duration_seconds(
                video_input_paths
            )
    except (OSError, ValueError) as exc:
        raise HTTPException(
            400, f"unable to read reference video duration: {exc}"
        ) from exc
    if measured_video_durations is not None:
        try:
            validate_omni_reference_audio_durations(
                measured_video_durations,
                min_seconds=video_duration_bounds[0],
                max_seconds=video_duration_bounds[1],
                total_min_seconds=video_duration_bounds[2],
                total_max_seconds=video_duration_bounds[3],
                media_label="video",
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    normalized_mode = str(gen_mode or "").strip()
    if normalized_mode == "video_edit":
        if not video_input_paths or input_video_duration_seconds <= 0:
            raise HTTPException(400, "video editing requires a readable source video")
        # 视频编辑的输出时长跟随主输入视频。输入和输出沿用同一套整秒
        # 计费口径，不为视频编辑额外引入向上取整规则；发给 NewAPI 的
        # 最终协议仍会强制使用 duration=auto。
        effective_duration_seconds = max(
            int(math.floor(input_video_duration_seconds)),
            1,
        )
    elif duration_seconds is not None:
        effective_duration_seconds = max(int(duration_seconds), 1)
    else:
        raise HTTPException(400, "duration_seconds is required for this video mode")

    # Duration probing above may await external media inspection. Recheck the
    # authoritative organization scope after that asynchronous boundary so a
    # model revoked in the meantime cannot be billed or enqueued.
    if ctx is not None:
        await _require_scoped_media_model(
            "video",
            catalog_id or model_id or backend,
            requester_user_id=ctx.requester_user_id,
        )

    raw_params = {
        "video_backend": backend,
        "resolution": resolution,
        "pricing_quantity": effective_duration_seconds,
        "operation": requested_gen_mode or gen_mode or "textToVideo",
        "generate_audio": effective_generate_audio,
        "video_input_present": bool(video_input_paths),
        "input_video_duration_seconds": input_video_duration_seconds,
        **({"catalog_id": catalog_id} if catalog_id else {}),
    }
    if _generation_billing_probe.get():
        raise _GenerationBillingProbe("freezone.video_generate", raw_params, 1)
    from novelvideo.generators.video_generator import parse_newapi_video_backend

    billing = freezone_video_generate_task_billing(raw_params)
    payload = {
        "job_id": job_id,
        **(
            {"video_submission_version": 1}
            if parse_newapi_video_backend(backend)
            else {}
        ),
        "canvas_id": canvas_id or "",
        "node_id": node_id or "",
        **workflow_link,
        "model_id": model_id or "",
        "catalog_id": catalog_id or "",
        "gen_mode": gen_mode or "",
        "requested_gen_mode": requested_gen_mode or gen_mode or "",
        "prompt": prompt,
        "reference_items": reference_items,
        "aspect_ratio": aspect_ratio,
        "resolution": resolution,
        "duration_seconds": effective_duration_seconds,
        "generate_audio": effective_generate_audio,
        "human_review": human_review,
        "scene_optimize": normalize_freezone_seedance2_scene_optimize(
            backend, scene_optimize
        ),
        "backend": backend,
        "last_frame_path": last_frame_path,
        "audio_setting": audio_setting or "",
        "project_dir": str(project_dir),
        "billing": billing,
        "model_params": model_params or {},
        "request_schema": request_schema or {},
        "image_animate_gif": image_animate_gif,
    }
    if ctx is not None:
        return await _enqueue_claimed_workflow_media(
            ctx=ctx,
            project_dir=project_dir,
            task_type="freezone_video_gen",
            queue_kind="video",
            payload=payload,
            job_id=job_id,
        )

    _raise_project_context_required("freezone_video_gen")


async def _start_or_enqueue_freezone_image_to_3gs(
    *,
    ctx: ProjectContext | None,
    username: str,
    project: str,
    project_dir: Path,
    job_id: str,
    scene_id: str,
    source_path: Path,
    source_kind: str,
    params: dict,
    canvas_id: str | None = None,
    node_id: str | None = None,
) -> dict:
    task_type = "freezone_image_to_3gs"
    payload = {
        "job_id": job_id,
        "scene_id": scene_id,
        "source_path": source_path.as_posix(),
        "source_kind": source_kind,
        "params": params,
        "project_dir": str(project_dir),
        "canvas_id": canvas_id or "",
        "node_id": node_id or "",
        "billing": {
            "feature_key": "freezone.image_to_3gs",
            "operation": source_kind,
        },
    }
    if ctx is not None and (link := get_server_workflow_media_link()) is not None:
        data = (await _enqueue_claimed_workflow_media(
            ctx=ctx, project_dir=project_dir, task_type=task_type, queue_kind="world",
            payload=payload, job_id=job_id,
            claim_canvas_id=link["canvas_id"], claim_node_id=link["node_id"],
        ))["data"]
        return {
            "task_id": data.get("task_id"), "task_key": data["task_key"],
            "backend": data["backend"], "queue": data["queue"], "job_id": data["job_id"],
        }
    if ctx is not None:
        queued = await _enqueue_project_task(
            ctx,
            product_surface="freezone",
            task_type=task_type,
            queue_kind="world",
            episode=0,
            scope=job_id,
            payload=payload,
        )
        return {
            "task_id": queued.task_state.task_id,
            "task_key": project_task_state_key(
                task_type, ctx.project_id, 0, scope=job_id
            ),
            "backend": queued.backend,
            "queue": queued.queue,
        }

    _raise_project_context_required(task_type)


async def _start_or_enqueue_freezone_gen_job(
    *,
    ctx: ProjectContext | None,
    username: str,
    project: str,
    project_dir: Path,
    output_dir: str,
    prompt: str,
    aspect_ratio: str,
    image_size: str,
    reference_urls: list[str],
    camera: FreezoneImageCameraConfig | None,
    style: FreezoneImageStyleConfig | None,
    provider: str | None,
    model: str | None,
    quality: str | None,
    canvas_id: str | None = None,
    node_id: str | None = None,
    product_operation_id: str = "",
    generation_attempt_id: str = "",
    variant_count: int = 1,
    template_mode: FreezoneImageTemplateMode | None = None,
    model_id: str | None = None,
    catalog_id: str | None = None,
    gen_mode: str | None = None,
    task_display: dict[str, str] | None = None,
    model_params: dict[str, Any] | None = None,
    request_schema: dict[str, Any] | None = None,
) -> dict:
    if ctx is not None:
        await _require_scoped_media_model(
            "image",
            catalog_id or model_id or model or FREEZONE_DEFAULT_IMAGE_MODEL,
            requester_user_id=ctx.requester_user_id,
        )
        workflow_link = _verified_workflow_media_link(
            ctx=ctx,
            project_dir=project_dir,
            canvas_id=canvas_id,
            node_id=node_id,
            operation_id=product_operation_id,
            attempt_id=generation_attempt_id,
        )
    reference_paths = await _resolve_media_paths(project_dir, reference_urls)
    for path_text in reference_paths:
        if not Path(path_text).exists():
            raise HTTPException(404, f"reference file not found: {path_text}")
    job_id = _new_job_id()
    resolved_provider, resolved_model = _split_provider_and_model(provider, model)
    normalized_provider = _resolve_freezone_image_provider(resolved_provider)
    image_selection = infer_image_generation_selection(
        normalized_provider,
        resolved_model,
        fallback=model,
    )
    from novelvideo.api.routes.model_credits import (
        freezone_image_generate_billing_params,
    )

    raw_params = {
        "image_selection": image_selection,
        "size": image_size,
        "pricing_quantity": variant_count,
        **({"quality": quality} if quality else {}),
        **({"catalog_id": catalog_id} if catalog_id else {}),
        **({"pricing_model": resolved_model} if catalog_id else {}),
    }
    if _generation_billing_probe.get():
        raise _GenerationBillingProbe("freezone.image_generate", raw_params, variant_count)
    billing = freezone_image_generate_billing_params(raw_params)
    # Expand once, after recipe compilation. Retries reuse the queued prompt;
    # node history keeps the editable text, even when the user left it blank.
    template_metadata = {}
    if template_mode:
        template_metadata = {"template_mode": template_mode, "history_prompt": prompt}
        prompt = build_image_template_prompt(template_mode, prompt, aspect_ratio=aspect_ratio)
    prompt_text = _merge_prompt_with_style_and_camera(prompt, style, camera)
    display_payload = {
        "task_family": "freezone_canvas",
        "task_label": "自由生成图片",
        "display_name": "自由生成图片",
        **(task_display or {}),
    }
    if ctx is not None:
        return await _enqueue_claimed_workflow_media(
            ctx=ctx,
            project_dir=project_dir,
            task_type="freezone_gen",
            queue_kind="default",
            job_id=job_id,
            payload={
                "job_id": job_id,
                "project_dir": str(project_dir),
                "prompt": prompt_text,
                **template_metadata,
                **({"variant_count": variant_count} if variant_count > 1 else {}),
                "aspect_ratio": aspect_ratio,
                "image_size": image_size,
                "reference_paths": reference_paths,
                "provider": normalized_provider,
                "model": resolved_model,
                "quality": quality,
                "billing": billing,
                "canvas_id": canvas_id or "",
                "node_id": node_id or "",
                **workflow_link,
                "model_id": model_id or "",
                "catalog_id": catalog_id or "",
                "gen_mode": gen_mode or "",
                "model_params": model_params or {},
                "request_schema": request_schema or {},
                **display_payload,
            },
        )

    _raise_project_context_required("freezone_gen")


async def _load_freezone_beat_context(
    *,
    ctx: ProjectContext | None,
    username: str,
    project: str,
    episode: int,
    beat: int,
) -> dict:
    store = (
        await make_sqlite_store_for_context(ctx)
        if ctx is not None
        else make_sqlite_store(username, project)
    )
    beats = await store.get_beats_as_dicts(int(episode))
    for row in beats:
        if int(row.get("beat_number") or 0) == int(beat):
            return row
    raise HTTPException(404, f"beat not found: ep={episode} beat={beat}")


def _scene_ref_label(beat: dict) -> str:
    scene_ref = beat.get("scene_ref")
    if isinstance(scene_ref, dict):
        return str(scene_ref.get("name") or scene_ref.get("scene_name") or "").strip()
    if scene_ref:
        return str(scene_ref).strip()
    return ""


async def _collect_mainline_typed_reference_urls(
    *,
    ctx: ProjectContext,
    username: str,
    project_name: str,
    project_dir: Path,
    beat: dict,
    include_identities: bool = True,
    include_props: bool = True,
    include_scene_master: bool = False,
    include_scene_reverse: bool = False,
) -> list[str]:
    """Auto-inject mainline-authoritative reference images for typed actions.

    Design contract: mainline canvas projection = DB live mirror. Whatever
    references this beat declares (detected_identities / detected_props /
    scene_ref) should be passed to the LLM as visual references, not just
    mentioned in the prompt text. Source of truth is the DB; this helper
    derives URLs from canonical asset paths so the LLM "sees" the same set
    of refs the canvas projects visually (identity nodes / prop nodes /
    scene nodes connected to the mainline skill node).

    Without this, prior behavior was:
      - prompt text included "角色身份: A, B" but no PNG was uploaded,
      - LLM had no visual anchor for identity / prop -> identity drift,
      - users found this surprising ("我标了 detected_identities 为什么没用").
    """
    from novelvideo.freezone.presets import _identity_character, _identity_name

    refs: list[str] = []

    store = await make_sqlite_store_for_context(ctx)

    if include_identities:
        known_character_names: list[str] = []
        character_age_by_name: dict[str, str] = {}
        identity_age_by_id: dict[str, str] = {}
        try:
            characters = await store.list_characters()  # type: ignore[attr-defined]
            for c in characters or []:
                name = getattr(c, "name", None) or (
                    c.get("name") if isinstance(c, dict) else None
                )
                if not name:
                    continue
                name = str(name)
                known_character_names.append(name)
                # 记录 character 默认 age_group + 每个 identity 自己的 age_group,
                # 用于判定 age variant(identity.age_group ≠ character.age_group 即变体)。
                char_age = str(
                    getattr(c, "age_group", "")
                    or (c.get("age_group") if isinstance(c, dict) else "")
                    or ""
                ).strip()
                if char_age:
                    character_age_by_name[name] = char_age
                identities_iter = (
                    getattr(c, "identities", None)
                    or (c.get("identities") if isinstance(c, dict) else None)
                    or []
                )
                for ident in identities_iter:
                    ident_id = str(
                        getattr(ident, "identity_id", "")
                        or (ident.get("identity_id") if isinstance(ident, dict) else "")
                        or ""
                    ).strip()
                    ident_age = str(
                        getattr(ident, "age_group", "")
                        or (ident.get("age_group") if isinstance(ident, dict) else "")
                        or ""
                    ).strip()
                    if ident_id and ident_age:
                        identity_age_by_id[ident_id] = ident_age
        except Exception:
            pass

        for identity_id in beat.get("detected_identities") or []:
            identity_id = str(identity_id or "").strip()
            if not identity_id:
                continue
            character = _identity_character(identity_id, known_character_names)
            identity_name = _identity_name(identity_id, character)
            path = canonical_identity_path(project_dir, character, identity_name)
            if not path.exists() or not path.is_file():
                # Age variant identity (identity.age_group ≠ character.age_group)
                # 缺自己的 canonical 时,**不** fallback 到主 character portrait —
                # 主 portrait 通常是 youth 形态,中年/老年变体拿它当 reference 会
                # 触发 identity drift (LLM 看到 youth 脸 → 产出 youth-like)。
                # 跟 presets.py:4229 age-variant fallback 规则保持一致。
                identity_age = identity_age_by_id.get(identity_id, "")
                char_age = character_age_by_name.get(character, "")
                is_age_variant = bool(identity_age and identity_age != char_age)
                if is_age_variant:
                    continue  # 这次 inject 跳过这个 identity ref;LLM 靠 prompt 文字解析
                # fallback to character portrait so LLM at least has a face
                path = canonical_portrait_path(project_dir, character)
            if path.exists() and path.is_file():
                try:
                    rel = path.relative_to(project_dir).as_posix()
                except ValueError:
                    continue
                url = make_static_url_for_context(ctx, rel, local_path=path)
                if url:
                    refs.append(url)

    if include_props:
        for prop_id in beat.get("detected_props") or []:
            prop_id = str(prop_id or "").strip()
            if not prop_id:
                continue
            path = canonical_prop_reference_path(project_dir, prop_id)
            if path.exists() and path.is_file():
                try:
                    rel = path.relative_to(project_dir).as_posix()
                except ValueError:
                    continue
                url = make_static_url_for_context(ctx, rel, local_path=path)
                if url:
                    refs.append(url)

    if include_scene_master or include_scene_reverse:
        scene_name = ""
        scene_ref = beat.get("scene_ref")
        if isinstance(scene_ref, dict):
            scene_name = str(
                scene_ref.get("scene_id")
                or scene_ref.get("name")
                or scene_ref.get("scene_name")
                or ""
            ).strip()
        elif scene_ref:
            scene_name = str(scene_ref).strip()
        if scene_name:
            scene_paths: list[Path] = []
            if include_scene_master:
                scene_paths.append(canonical_scene_master_path(project_dir, scene_name))
            if include_scene_reverse:
                scene_paths.append(
                    canonical_scene_reverse_master_path(project_dir, scene_name)
                )
            for p in scene_paths:
                if p.exists() and p.is_file():
                    try:
                        rel = p.relative_to(project_dir).as_posix()
                    except ValueError:
                        continue
                    url = make_static_url_for_context(ctx, rel, local_path=p)
                    if url:
                        refs.append(url)

    return refs


def _skill_beat_context_as_prompt_beat(input_item: ResolvedSkillInput | None) -> dict:
    beat_context = (input_item.beat_context if input_item else None) or {}
    scene_id = (
        beat_context.get("scene_id")
        or beat_context.get("sceneId")
        or beat_context.get("scene_name")
        or beat_context.get("sceneName")
        or ""
    )
    scene_ref = {"scene_id": scene_id, "name": scene_id} if scene_id else None
    visual_description = (
        beat_context.get("visual_description")
        or beat_context.get("visualDescription")
        or beat_context.get("content")
        or ""
    )
    detected_identities = (
        beat_context.get("detected_identities")
        or beat_context.get("detectedIdentities")
        or []
    )
    if str(beat_context.get("source") or "").strip().lower() == "standalone":
        visual_description = _standalone_beat_context_prompt_visual_description(
            str(visual_description or ""), beat_context
        )
        identity_map = _standalone_beat_context_prompt_identity_map(beat_context)
        detected_identities = [
            identity_map.get(str(item).strip(), str(item).strip())
            for item in detected_identities
            if str(item).strip()
        ]

    return {
        "episode_number": beat_context.get("episode")
        or beat_context.get("episode_number"),
        "beat_number": beat_context.get("beat") or beat_context.get("beat_number"),
        "scene_ref": scene_ref,
        "visual_description": visual_description,
        "narration_segment": (
            beat_context.get("narration_segment")
            or beat_context.get("narrationSegment")
            or ""
        ),
        "detected_identities": detected_identities,
        "detected_props": beat_context.get("detected_props")
        or beat_context.get("detectedProps")
        or [],
    }


def _is_standalone_beat_context_input(input_item: ResolvedSkillInput | None) -> bool:
    beat_context = (input_item.beat_context if input_item else None) or {}
    source = str(beat_context.get("source") or "").strip().lower()
    return source == "standalone"


def _list_text_values(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _standalone_beat_context_sketch_colors(beat_context: dict) -> dict[str, str]:
    value = beat_context.get("sketch_colors") or beat_context.get("sketchColors") or {}
    return dict(value) if isinstance(value, dict) else {}


def _standalone_beat_context_prop_marker_colors(beat_context: dict) -> dict[str, str]:
    value = (
        beat_context.get("prop_marker_colors")
        or beat_context.get("propMarkerColors")
        or {}
    )
    return dict(value) if isinstance(value, dict) else {}


def _standalone_identity_prompt_parts(identity_name: str) -> tuple[str, str, str]:
    identity_name = identity_name.strip()
    if "_" in identity_name:
        char_name, suffix = identity_name.split("_", 1)
        char_name = char_name.strip()
        suffix = suffix.strip()
        if char_name and suffix:
            return char_name, suffix, identity_name
    return identity_name, identity_name, f"{identity_name}_{identity_name}"


def _standalone_beat_context_identity_names(beat_context: dict) -> list[str]:
    # 「无角色出场」哨兵以下划线开头，不能按「角色_身份」拆分，也不是真实角色。
    return real_detected_identities(
        _list_text_values(
            beat_context.get("detected_identities") or beat_context.get("detectedIdentities")
        )
    )


def _standalone_beat_context_prompt_identity_map(beat_context: dict) -> dict[str, str]:
    identity_names = _standalone_beat_context_identity_names(beat_context)
    return {
        identity_name: _standalone_identity_prompt_parts(identity_name)[2]
        for identity_name in identity_names
    }


def _standalone_beat_context_prompt_visual_description(
    visual_description: str, beat_context: dict
) -> str:
    identity_map = _standalone_beat_context_prompt_identity_map(beat_context)
    if not identity_map:
        return visual_description

    def replace_marker(match: re.Match) -> str:
        marker = str(match.group(1) or "").strip()
        return "{{" + identity_map.get(marker, marker) + "}}"

    return re.sub(r"\{\{([^}]+)\}\}", replace_marker, visual_description)


def _standalone_beat_context_character_map(beat_context: dict) -> dict[str, dict]:
    sketch_colors = _standalone_beat_context_sketch_colors(beat_context)
    identity_names = _standalone_beat_context_identity_names(beat_context)
    character_map: dict[str, dict] = {}
    for identity_name in identity_names:
        char_name, suffix, _prompt_identity_id = _standalone_identity_prompt_parts(
            identity_name
        )
        entry = character_map.setdefault(
            char_name,
            {
                "base_prompt": char_name,
                "reference_mode": "prompt_only",
                "sketch_color": "",
                "identity_appearances": {},
                "identity_sketch_colors": {},
            },
        )
        color = sketch_colors.get(identity_name) or sketch_colors.get(char_name) or ""
        entry["identity_appearances"][suffix] = identity_name
        if color:
            entry["identity_sketch_colors"][suffix] = color
            entry["sketch_color"] = entry["sketch_color"] or color
    return character_map


def _standalone_beat_context_unified_sketch_prompt(
    *,
    input_item: ResolvedSkillInput | None,
    project_dir: Path,
    reference_path: str,
    reference_role: str,
    aspect_ratio: str,
    provider: str | None = None,
    model: str | None = None,
) -> str:
    from novelvideo.generators.prompt_builder import (
        PromptMode,
        UnifiedPromptBuilder,
        create_prompt_context,
    )
    from novelvideo.utils.asset_resolver import ResolvedAssetRef

    beat_context = (input_item.beat_context if input_item else None) or {}
    beat_payload = dict(_skill_beat_context_as_prompt_beat(input_item))

    is_director_combined = reference_role == "director_combined"
    scene_id = _first_text_value(
        beat_context,
        ("scene_id", "sceneId", "scene_name", "sceneName", "title", "name"),
    )
    ref = ResolvedAssetRef(
        asset_type="scene",
        base_id=scene_id or "Canvas Beat Context",
        variant_id=reference_role,
        image_paths=[reference_path] if reference_path else [],
        text_description="" if is_director_combined else scene_id,
        source_level=(
            "director_image" if is_director_combined else "selected_background_image"
        ),
    )
    ctx = create_prompt_context(
        mode=PromptMode.SKETCH,
        beats=[beat_payload],
        rows=1,
        cols=1,
        character_map=_standalone_beat_context_character_map(beat_context),
        aspect_ratio=aspect_ratio,
        scene_refs={1: [ref]},
        sketch_colors=_standalone_beat_context_sketch_colors(beat_context),
        prop_marker_colors=_standalone_beat_context_prop_marker_colors(beat_context),
        project_dir=str(project_dir),
        image_provider=provider or "",
        image_model=model or "",
    )
    return UnifiedPromptBuilder(ctx).build()


def _beat_by_number(beats: list[dict], beat_number: int) -> dict:
    for beat in beats:
        try:
            if int(beat.get("beat_number") or 0) == int(beat_number):
                return beat
        except (TypeError, ValueError):
            continue
    raise HTTPException(404, f"beat not found: {beat_number}")


def _normalize_mainline_skill_aspect_ratio(value: object) -> str:
    raw = str(value or "").strip()
    if raw in {"16:9", "16-9", "landscape"}:
        return "16:9"
    if raw in {"", "2:3", "2-3", "portrait"}:
        return "2:3"
    _raise_skill_error(
        422,
        code="skill_parameter_aspect_ratio_invalid",
        category="validation",
        message="aspect_ratio must be '2:3' or '16:9'",
        user_action_hint="Choose 2:3 or 16:9 before running the skill.",
    )


def _normalize_mainline_frame_quality(value: object) -> str:
    raw = str(value or "").strip().lower()
    if not raw:
        return "medium"
    if raw in {"low", "medium", "high"}:
        return raw
    _raise_skill_error(
        422,
        code="skill_parameter_quality_invalid",
        category="validation",
        message="quality must be low, medium, or high",
        user_action_hint="Choose low, medium, or high before running the skill.",
    )


def _mainline_mode_key_for_aspect(aspect_ratio: object, *, is_sketch: bool) -> str:
    normalized = _normalize_mainline_skill_aspect_ratio(aspect_ratio)
    if normalized == "16:9":
        return "1x1_16-9_sketch" if is_sketch else "1x1_16-9"
    return "1x1_2-3_sketch" if is_sketch else "1x1_2-3"


def _mainline_skill_aspect_ratio_from_image(path: str | Path) -> str:
    from PIL import Image

    try:
        with Image.open(path) as image:
            width, height = image.size
    except Exception:
        return "2:3"
    if width <= 0 or height <= 0:
        return "2:3"
    ratio = width / height
    portrait_delta = abs(ratio - (2 / 3))
    landscape_delta = abs(ratio - (16 / 9))
    return "16:9" if landscape_delta < portrait_delta else "2:3"


def _skill_run_parameters(body: SkillRunRequest) -> dict[str, object]:
    return dict(body.parameters if isinstance(body.parameters, dict) else {})


def _skill_background_reference_mode(parameters: dict[str, object]) -> str:
    value = str(parameters.get("background_reference_mode") or "").strip()
    if value in {"material_only", "scene_anchor"}:
        return value
    legacy_repair_value = parameters.get("repair_background_perspective")
    if legacy_repair_value is False:
        return "scene_anchor"
    return "material_only"


def _mainline_image_task_billing(config: dict, *, is_sketch: bool) -> dict:
    """Price the same selection, mode and quality that the task runner consumes."""
    from novelvideo.config import (
        DEFAULT_RENDER_IMAGE_SELECTION,
        DEFAULT_SKETCH_IMAGE_SELECTION,
        get_render_generation_config,
        get_sketch_generation_config,
        normalize_image_generation_selection,
    )

    selection = normalize_image_generation_selection(
        config.get("image_generation_selection"),
        fallback=(
            DEFAULT_SKETCH_IMAGE_SELECTION
            if is_sketch
            else DEFAULT_RENDER_IMAGE_SELECTION
        ),
    )
    generation_config = (
        get_sketch_generation_config(selection_override=selection)
        if is_sketch
        else get_render_generation_config(selection_override=selection)
    )
    image_quality = str(config.get("image_quality") or "").strip().lower()
    if image_quality in {"low", "medium", "high"}:
        generation_config["openai_image_quality"] = image_quality
        generation_config["huimeng_image_quality"] = image_quality
    return _mainline_generator_billing(
        "mainline.sketch_regen" if is_sketch else "mainline.render_regen",
        generation_config,
        config["mode_key"],
        is_sketch=is_sketch,
    )


def _mainline_generator_billing(
    feature_key: str, generation_config: dict, mode_key: str, *, is_sketch: bool
) -> dict:
    from novelvideo.api.routes.model_credits import _image_billing_params
    from novelvideo.generators.nanobanana_grid import (
        REGEN_MODE_CONFIGS,
        normalize_image_size,
    )

    provider = generation_config["provider"]
    # generate_grid takes size from mode_key, even for director conversion.
    size = normalize_image_size(REGEN_MODE_CONFIGS[mode_key]["image_size"], provider)
    quality_key = (
        "huimeng_image_quality"
        if provider == "huimeng"
        else "openai_sketch_image_quality" if is_sketch else "openai_image_quality"
    )
    return {
        "feature_key": feature_key,
        "pricing_kind": "image",
        "pricing_model": generation_config["model"],
        "pricing_params": _image_billing_params(
            model=generation_config["model"],
            image_size=size,
            quality=generation_config.get(
                quality_key, "low" if is_sketch else "medium"
            ),
        ),
    }


def _director_sketch_task_billing(
    *,
    username: str,
    project_name: str,
    mode_key: str,
    projection_payload: dict | None = None,
) -> dict:
    from novelvideo.director_world.control_frame_to_sketch import (
        get_director_sketch_generation_config,
    )
    from novelvideo.project_config import load_project_config_file
    from novelvideo.task_backend.projection import read_projection

    projection = read_projection(projection_payload or {})
    selection = (
        projection.require("sketch_image_selection")
        if projection is not None
        else load_project_config_file(username, project_name).get(
            "sketch_image_selection"
        )
    )
    return _mainline_generator_billing(
        "mainline.director_control_to_sketch",
        get_director_sketch_generation_config(selection),
        mode_key,
        is_sketch=True,
    )


async def _mainline_single_beat_config(
    *,
    ctx: ProjectContext,
    username: str,
    project_name: str,
    episode: int,
    beat: int,
    mode_key: str,
    aspect_ratio: str,
    is_sketch: bool,
) -> dict:
    from novelvideo.api.routes.generation import (
        _build_character_map,
        _episode_from_store_or_none,
        _resolve_render_bool_setting,
        _resolve_render_image_selection,
        _resolve_sketch_image_selection,
        _runtime_prop_menu_with_global_props,
    )
    from novelvideo.project_config import load_project_config

    store = await make_sqlite_store_for_context(ctx)
    beats = await store.get_beats_as_dicts(int(episode))
    if not beats:
        raise HTTPException(404, f"No beats found for episode {episode}")
    selected_beat = _beat_by_number(beats, int(beat))
    project_config = load_project_config(username, project_name)
    episode_obj = _episode_from_store_or_none(store, int(episode))
    prop_menu = await _runtime_prop_menu_with_global_props(store, episode_obj, beats)
    sketch_colors = (
        store.get_sketch_colors(int(episode)) or {}
        if hasattr(store, "get_sketch_colors")
        else {}
    )
    if is_sketch:
        character_map = (
            await _build_character_map(
                store,
                beats,
                username,
                project_name,
                episode_num=int(episode),
                use_detected_identities=False,
            )
            if hasattr(store, "get_all_characters")
            else {}
        )
        image_selection = _resolve_sketch_image_selection(project_config, None)
        return {
            "beats": beats,
            "character_map": character_map,
            "style": project_config.get("visual_style", "chinese_period_drama"),
            "ethnicity": project_config.get("ethnicity", "Chinese"),
            "model": None,
            "image_generation_selection": image_selection,
            "sketch_colors": sketch_colors,
            "prop_menu": prop_menu,
            "direct_sketch_beats": True,
            "beat_numbers": [int(beat)],
            "mode_key": mode_key,
            "aspect_ratio": aspect_ratio,
        }

    character_map = (
        await _build_character_map(
            store,
            [selected_beat],
            username,
            project_name,
            episode_num=int(episode),
            use_detected_identities=True,
        )
        if hasattr(store, "get_all_characters")
        else {}
    )
    image_selection = _resolve_render_image_selection(project_config, None)
    return {
        "beats": beats,
        "character_map": character_map,
        "style": project_config.get("visual_style", "chinese_period_drama"),
        "ethnicity": project_config.get("ethnicity", "Chinese"),
        "model": None,
        "image_generation_selection": image_selection,
        "selected_beat_numbers": [int(beat)],
        "sketch_colors": sketch_colors,
        "prop_menu": prop_menu,
        "sketch_aspect_padding": _resolve_render_bool_setting(
            project_config,
            "sketch_aspect_padding",
            None,
            True,
        ),
        "mode_key": mode_key,
        "aspect_ratio": aspect_ratio,
    }


def _installed_task_projector():
    """Return the installed projector, or ``None`` when nothing is installed.

    Answering this before any store is opened is what keeps the default inline
    deployment on exactly its old code path.
    """
    from novelvideo.ports import get_task_projection
    from novelvideo.ports.local.projection import NoOpTaskProjection

    projector = get_task_projection()
    if isinstance(projector, NoOpTaskProjection):
        return None
    return projector


async def _build_task_projection(
    projector,
    *,
    store,
    username: str,
    project_name: str,
    episode: int,
    task_type: str,
    extra_config: Mapping[str, Any] | None = None,
) -> dict | None:
    """Resolve one task's project-state inputs into a frozen fragment.

    ``extra_config`` carries the request-shaped inputs a task type needs in
    order to know *which* rows to read -- the caller's own request body, not
    project state.  Every mount point goes through this one function so the
    invocation shape stays in a single place.
    """
    config: dict[str, Any] = {
        "username": username,
        "project_name": project_name,
        "episode": int(episode),
    }
    if extra_config:
        config.update(extra_config)
    return await projector.build(store, config, task_type=task_type)


async def _task_projection_payload(
    *,
    ctx: ProjectContext,
    username: str,
    project_name: str,
    episode: int,
    task_type: str,
    extra_config: Mapping[str, Any] | None = None,
) -> dict:
    """Build the ``projection`` fragment to merge into an enqueue payload.

    Returns an empty dict when no projector is installed, so a default inline
    deployment enqueues exactly the payload it enqueued before this existed --
    same keys, same bytes, and no extra store opened either.  A backend that
    does not run the task in this process installs a projector and gets the
    inputs carried along with the task instead.
    """
    projector = _installed_task_projector()
    if projector is None:
        return {}
    # A projected task with an explicitly empty requirement set still needs a
    # projection envelope off the home node: it certifies that the enqueue
    # path audited the task as independent of project state.  Do not open the
    # beat SQLite store merely to produce that empty envelope; standalone
    # canvas tasks intentionally have no database dependency.
    from novelvideo.task_backend.projection import PROJECTION_REQUIREMENTS

    store = None
    if PROJECTION_REQUIREMENTS.get(task_type) != frozenset():
        store = await make_sqlite_store_for_context(ctx)
    projection = await _build_task_projection(
        projector,
        store=store,
        username=username,
        project_name=project_name,
        episode=episode,
        task_type=task_type,
        extra_config=extra_config,
    )
    if projection is None:
        return {}
    return {"projection": projection}


async def _start_or_enqueue_mainline_sketch_from_context_job(
    *,
    ctx: ProjectContext,
    username: str,
    project_name: str,
    project_dir: Path,
    episode: int,
    beat: int,
    beat_payload: dict | None,
    background_url: str,
    aspect_ratio: str = "2:3",
    canvas_id: str | None = None,
    node_id: str | None = None,
    task_display: dict[str, str] | None = None,
) -> dict:
    task_type = "mainline_sketch_from_context"
    mode_key = _mainline_mode_key_for_aspect(aspect_ratio, is_sketch=True)
    base_paths = await _resolve_media_paths(project_dir, [background_url])
    if not base_paths:
        raise HTTPException(400, "background_url is required")
    for path_text in base_paths:
        if not Path(path_text).exists():
            raise HTTPException(404, f"base file not found: {path_text}")
    config = await _mainline_single_beat_config(
        ctx=ctx,
        username=username,
        project_name=project_name,
        episode=int(episode),
        beat=int(beat),
        mode_key=mode_key,
        aspect_ratio=_normalize_mainline_skill_aspect_ratio(aspect_ratio),
        is_sketch=True,
    )
    effective_beat = dict(beat_payload or {})
    if effective_beat:
        effective_beat["episode_number"] = int(episode)
        effective_beat["beat_number"] = int(beat)
        config["beats"] = [effective_beat]
    config["promote_direct_sketch"] = False
    scene_ref = (effective_beat.get("scene_ref") or {}) if effective_beat else {}
    scene_id = str(scene_ref.get("scene_id") or scene_ref.get("name") or "").strip()
    config["canvas_scene_refs"] = [
        {
            "beat_number": int(beat),
            "image_path": base_paths[0],
            "base_id": scene_id or "canvas background",
            "label": str((task_display or {}).get("source_label") or "背景"),
            "source_level": "selected_background_image",
        }
    ]
    job_id = _new_job_id()
    display_payload = {
        "task_family": "mainline_skill",
        "task_label": "生成草图",
        "display_name": "生成草图",
        **(task_display or {}),
    }
    if ctx is not None:
        projection_payload = await _task_projection_payload(
            ctx=ctx,
            username=username,
            project_name=project_name,
            episode=int(episode),
            task_type=task_type,
        )
        queued = await _enqueue_project_task(
            ctx,
            product_surface="freezone",
            task_type=task_type,
            queue_kind="default",
            episode=int(episode),
            beat_num=int(beat),
            scope=job_id,
            payload={
                "job_id": job_id,
                "episode": int(episode),
                "beat_num": int(beat),
                "output_dir": str(project_dir),
                "config": config,
                "canvas_id": canvas_id or "",
                "node_id": node_id or "",
                "billing": _mainline_image_task_billing(config, is_sketch=True),
                **display_payload,
                **projection_payload,
            },
        )
        return _project_job_response(
            task_type=task_type,
            ctx=ctx,
            job_id=job_id,
            backend=queued.backend,
            queue=queued.queue,
            task_id=queued.task_state.task_id,
            episode=int(episode),
            beat_num=int(beat),
            scope=job_id,
        )

    _raise_project_context_required(task_type)


def _raise_if_frame_identity_detection_missing(
    beats: list[dict],
    *,
    standalone_beat_context: bool = False,
) -> None:
    """Reject before billing/enqueue what the render worker would reject anyway."""
    detection_error = render_ai_detection_error(
        beats,
        standalone_beat_context=standalone_beat_context,
    )
    if detection_error:
        _raise_skill_error(
            422,
            code="render_identity_detection_required",
            category="validation",
            message=detection_error,
        )


async def _start_or_enqueue_mainline_frame_from_context_job(
    *,
    ctx: ProjectContext,
    username: str,
    project_name: str,
    project_dir: Path,
    episode: int,
    beat: int,
    beat_payload: dict | None,
    sketch_url: str,
    reference_urls: list[str],
    extra_reference_urls: list[str] | None = None,
    identity_references: list[dict] | None = None,
    prop_references: list[dict] | None = None,
    aspect_ratio: str = "2:3",
    quality: str = "medium",
    background_reference_mode: str = "material_only",
    canvas_id: str | None = None,
    node_id: str | None = None,
    task_display: dict[str, str] | None = None,
) -> dict:
    task_type = "mainline_frame_from_context"
    sketch_paths = await _resolve_media_paths(project_dir, [sketch_url])
    if not sketch_paths:
        raise HTTPException(400, "sketch_url is required")
    for path_text in sketch_paths:
        if not Path(path_text).exists():
            raise HTTPException(404, f"sketch file not found: {path_text}")
    inferred_aspect_ratio = _mainline_skill_aspect_ratio_from_image(sketch_paths[0])
    mode_key = _mainline_mode_key_for_aspect(inferred_aspect_ratio, is_sketch=False)
    reference_paths = await _resolve_media_paths(project_dir, reference_urls)
    extra_reference_paths = await _resolve_media_paths(project_dir, extra_reference_urls or [])
    resolved_identity_refs: list[dict] = []
    for item in identity_references or []:
        image_paths = await _resolve_media_paths(project_dir, [str(item.get("image_url") or "")])
        if image_paths:
            resolved_identity_refs.append({**item, "image_path": image_paths[0]})
    resolved_prop_refs: list[dict] = []
    for item in prop_references or []:
        image_paths = await _resolve_media_paths(project_dir, [str(item.get("image_url") or "")])
        if image_paths:
            resolved_prop_refs.append({**item, "image_path": image_paths[0]})
    for path_text in [
        *reference_paths,
        *extra_reference_paths,
        *[str(item["image_path"]) for item in resolved_identity_refs],
        *[str(item["image_path"]) for item in resolved_prop_refs],
    ]:
        if not Path(path_text).exists():
            raise HTTPException(404, f"reference file not found: {path_text}")
    config = await _mainline_single_beat_config(
        ctx=ctx,
        username=username,
        project_name=project_name,
        episode=int(episode),
        beat=int(beat),
        mode_key=mode_key,
        aspect_ratio=inferred_aspect_ratio,
        is_sketch=False,
    )
    effective_beat = dict(beat_payload or {})
    if effective_beat:
        effective_beat["episode_number"] = int(episode)
        effective_beat["beat_number"] = int(beat)
        config["beats"] = [effective_beat]
    _raise_if_frame_identity_detection_missing(
        [_beat_by_number(config.get("beats") or [], int(beat))]
    )
    config["promote_selected_regen"] = False
    config["image_quality"] = _normalize_mainline_frame_quality(quality)
    config["canvas_sketch_paths"] = {str(int(beat)): sketch_paths[0]}
    canvas_refs: list[dict] = []
    scene_ref = (effective_beat.get("scene_ref") or {}) if effective_beat else {}
    scene_id = str(scene_ref.get("scene_id") or scene_ref.get("name") or "").strip()
    if reference_paths:
        background_ref = {
            "beat_number": int(beat),
            "image_path": reference_paths[0],
            "base_id": scene_id or "canvas background",
            "label": "背景",
            "source_level": "selected_background_image",
        }
        if background_reference_mode == "material_only":
            background_ref["reference_mode"] = "material_only"
        canvas_refs.append(background_ref)
    generic_ref_index = 1
    for item in resolved_identity_refs:
        identity_id = str(item.get("identity_id") or "").strip()
        if identity_id:
            config.setdefault("canvas_identity_refs", []).append(
                {
                    "beat_number": int(beat),
                    "identity_id": identity_id,
                    "image_path": item["image_path"],
                    "reference_mode": (
                        "portrait_only"
                        if str(item.get("slot_kind") or "") == "portrait"
                        else "composite"
                    ),
                }
            )
            continue
        canvas_refs.append(
            {
                "beat_number": int(beat),
                "image_path": item["image_path"],
                "base_id": f"canvas reference {generic_ref_index}",
                "label": f"画布参考 {generic_ref_index}",
                "source_level": "canvas_reference_image",
            }
        )
        generic_ref_index += 1
    for item in resolved_prop_refs:
        prop_id = str(item.get("prop_id") or "").strip()
        if prop_id:
            config.setdefault("canvas_prop_refs", []).append(
                {
                    "beat_number": int(beat),
                    "prop_id": prop_id,
                    "image_path": item["image_path"],
                    "source_level": "canvas_prop_reference_image",
                }
            )
            continue
        canvas_refs.append(
            {
                "beat_number": int(beat),
                "image_path": item["image_path"],
                "base_id": f"canvas reference {generic_ref_index}",
                "label": f"画布参考 {generic_ref_index}",
                "source_level": "canvas_reference_image",
            }
        )
        generic_ref_index += 1
    for path_text in extra_reference_paths:
        canvas_refs.append(
            {
                "beat_number": int(beat),
                "image_path": path_text,
                "base_id": f"canvas reference {generic_ref_index}",
                "label": f"画布参考 {generic_ref_index}",
                "source_level": "canvas_reference_image",
            }
        )
        generic_ref_index += 1
    if canvas_refs:
        config["canvas_scene_refs"] = canvas_refs
    job_id = _new_job_id()
    display_payload = {
        "task_family": "mainline_skill",
        "task_label": "渲染分镜",
        "display_name": "渲染分镜",
        **(task_display or {}),
    }
    if ctx is not None:
        projection_payload = await _task_projection_payload(
            ctx=ctx,
            username=username,
            project_name=project_name,
            episode=int(episode),
            task_type=task_type,
        )
        queued = await _enqueue_project_task(
            ctx,
            product_surface="freezone",
            task_type=task_type,
            queue_kind="default",
            episode=int(episode),
            beat_num=int(beat),
            scope=job_id,
            payload={
                "job_id": job_id,
                "episode": int(episode),
                "beat_num": int(beat),
                "output_dir": str(project_dir),
                "mode_key": mode_key,
                "config": config,
                "canvas_id": canvas_id or "",
                "node_id": node_id or "",
                "billing": _mainline_image_task_billing(config, is_sketch=False),
                **display_payload,
                **projection_payload,
            },
        )
        return _project_job_response(
            task_type=task_type,
            ctx=ctx,
            job_id=job_id,
            backend=queued.backend,
            queue=queued.queue,
            task_id=queued.task_state.task_id,
            episode=int(episode),
            beat_num=int(beat),
            scope=job_id,
        )

    _raise_project_context_required(task_type)


def _standalone_beat_context_frame_config(
    *,
    username: str,
    project_name: str,
    beat_payload: dict | None,
    mode_key: str,
    aspect_ratio: str,
    quality: str,
) -> dict:
    from novelvideo.api.routes.generation import (
        _resolve_render_bool_setting,
        _resolve_render_image_selection,
    )
    from novelvideo.project_config import load_project_config

    project_config = load_project_config(username, project_name)
    beat = dict(beat_payload or {})
    beat.pop("_source_beat_context", None)
    if beat:
        beat["episode_number"] = 0
        beat["beat_number"] = 0
        beat["panel_index"] = 0
    return {
        "standalone_beat_context": True,
        "beats": [beat] if beat else [],
        "character_map": _standalone_beat_context_character_map(
            (beat_payload or {}).get("_source_beat_context") or {}
        ),
        "style": project_config.get("visual_style", "chinese_period_drama"),
        "ethnicity": project_config.get("ethnicity", "Chinese"),
        "model": None,
        "image_generation_selection": _resolve_render_image_selection(
            project_config, None
        ),
        "selected_panel_indices": [0],
        "sketch_colors": _standalone_beat_context_sketch_colors(
            (beat_payload or {}).get("_source_beat_context") or {}
        ),
        "prop_marker_colors": _standalone_beat_context_prop_marker_colors(
            (beat_payload or {}).get("_source_beat_context") or {}
        ),
        "prop_menu": [
            {"prop_id": prop_id, "name": prop_id}
            for prop_id in _list_text_values(
                ((beat_payload or {}).get("_source_beat_context") or {}).get(
                    "detected_props"
                )
            )
        ],
        "sketch_aspect_padding": _resolve_render_bool_setting(
            project_config,
            "sketch_aspect_padding",
            None,
            True,
        ),
        "mode_key": mode_key,
        "aspect_ratio": aspect_ratio,
        "promote_selected_regen": False,
        "image_quality": _normalize_mainline_frame_quality(quality),
    }


async def _start_or_enqueue_standalone_frame_from_context_job(
    *,
    ctx: ProjectContext,
    username: str,
    project_name: str,
    project_dir: Path,
    beat_input: ResolvedSkillInput,
    sketch_url: str,
    reference_urls: list[str],
    extra_reference_urls: list[str] | None = None,
    identity_references: list[dict] | None = None,
    prop_references: list[dict] | None = None,
    quality: str = "medium",
    background_reference_mode: str = "material_only",
    canvas_id: str | None = None,
    node_id: str | None = None,
    task_display: dict[str, str] | None = None,
) -> dict:
    task_type = "mainline_frame_from_context"
    sketch_paths = await _resolve_media_paths(project_dir, [sketch_url])
    if not sketch_paths:
        raise HTTPException(400, "sketch_url is required")
    for path_text in sketch_paths:
        if not Path(path_text).exists():
            raise HTTPException(404, f"sketch file not found: {path_text}")
    inferred_aspect_ratio = _mainline_skill_aspect_ratio_from_image(sketch_paths[0])
    mode_key = _mainline_mode_key_for_aspect(inferred_aspect_ratio, is_sketch=False)
    reference_paths = await _resolve_media_paths(project_dir, reference_urls)
    extra_reference_paths = await _resolve_media_paths(project_dir, extra_reference_urls or [])
    resolved_identity_refs: list[dict] = []
    for item in identity_references or []:
        image_paths = await _resolve_media_paths(project_dir, [str(item.get("image_url") or "")])
        if image_paths:
            resolved_identity_refs.append({**item, "image_path": image_paths[0]})
    resolved_prop_refs: list[dict] = []
    for item in prop_references or []:
        image_paths = await _resolve_media_paths(project_dir, [str(item.get("image_url") or "")])
        if image_paths:
            resolved_prop_refs.append({**item, "image_path": image_paths[0]})
    for path_text in [
        *reference_paths,
        *extra_reference_paths,
        *[str(item["image_path"]) for item in resolved_identity_refs],
        *[str(item["image_path"]) for item in resolved_prop_refs],
    ]:
        if not Path(path_text).exists():
            raise HTTPException(404, f"reference file not found: {path_text}")
    source_beat_context = dict((beat_input.beat_context if beat_input else None) or {})
    beat_payload = {
        **_skill_beat_context_as_prompt_beat(beat_input),
        "_source_beat_context": source_beat_context,
    }
    config = _standalone_beat_context_frame_config(
        username=username,
        project_name=project_name,
        beat_payload=beat_payload,
        mode_key=mode_key,
        aspect_ratio=inferred_aspect_ratio,
        quality=quality,
    )
    _raise_if_frame_identity_detection_missing(
        config.get("beats") or [],
        standalone_beat_context=True,
    )
    config["canvas_sketch_paths"] = {"0": sketch_paths[0]}
    canvas_refs: list[dict] = []
    scene_ref = beat_payload.get("scene_ref") or {}
    scene_id = str(scene_ref.get("scene_id") or scene_ref.get("name") or "").strip()
    if reference_paths:
        background_ref = {
            "panel_index": 0,
            "image_path": reference_paths[0],
            "base_id": scene_id or "canvas background",
            "label": "背景",
            "source_level": "selected_background_image",
        }
        if background_reference_mode == "material_only":
            background_ref["reference_mode"] = "material_only"
        canvas_refs.append(background_ref)
    generic_ref_index = 1
    for item in resolved_identity_refs:
        identity_id = str(item.get("identity_id") or "").strip()
        if identity_id:
            config.setdefault("canvas_identity_refs", []).append(
                {
                    "panel_index": 0,
                    "identity_id": identity_id,
                    "image_path": item["image_path"],
                    "reference_mode": (
                        "portrait_only"
                        if str(item.get("slot_kind") or "") == "portrait"
                        else "composite"
                    ),
                }
            )
            continue
        canvas_refs.append(
            {
                "panel_index": 0,
                "image_path": item["image_path"],
                "base_id": f"canvas reference {generic_ref_index}",
                "label": f"画布参考 {generic_ref_index}",
                "source_level": "canvas_reference_image",
            }
        )
        generic_ref_index += 1
    for item in resolved_prop_refs:
        prop_id = str(item.get("prop_id") or "").strip()
        if prop_id:
            config.setdefault("canvas_prop_refs", []).append(
                {
                    "panel_index": 0,
                    "prop_id": prop_id,
                    "image_path": item["image_path"],
                    "source_level": "canvas_prop_reference_image",
                }
            )
            continue
        canvas_refs.append(
            {
                "panel_index": 0,
                "image_path": item["image_path"],
                "base_id": f"canvas reference {generic_ref_index}",
                "label": f"画布参考 {generic_ref_index}",
                "source_level": "canvas_reference_image",
            }
        )
        generic_ref_index += 1
    for path_text in extra_reference_paths:
        canvas_refs.append(
            {
                "panel_index": 0,
                "image_path": path_text,
                "base_id": f"canvas reference {generic_ref_index}",
                "label": f"画布参考 {generic_ref_index}",
                "source_level": "canvas_reference_image",
            }
        )
        generic_ref_index += 1
    if canvas_refs:
        config["canvas_scene_refs"] = canvas_refs
    job_id = _new_job_id()
    display_payload = {
        "task_family": "mainline_skill",
        "task_label": "渲染分镜",
        "display_name": "渲染分镜",
        **(task_display or {}),
    }
    if ctx is not None:
        projection_payload = await _task_projection_payload(
            ctx=ctx,
            username=username,
            project_name=project_name,
            episode=0,
            task_type=task_type,
        )
        queued = await _enqueue_project_task(
            ctx,
            product_surface="freezone",
            task_type=task_type,
            queue_kind="default",
            episode=0,
            scope=job_id,
            payload={
                "job_id": job_id,
                "episode": 0,
                "output_dir": str(project_dir),
                "mode_key": mode_key,
                "config": config,
                "billing": _mainline_image_task_billing(config, is_sketch=False),
                "canvas_id": canvas_id or "",
                "node_id": node_id or "",
                **display_payload,
                **projection_payload,
            },
        )
        return _project_job_response(
            task_type=task_type,
            ctx=ctx,
            job_id=job_id,
            backend=queued.backend,
            queue=queued.queue,
            task_id=queued.task_state.task_id,
            episode=0,
            scope=job_id,
        )

    _raise_project_context_required(task_type)


async def _start_or_enqueue_mainline_direct_sketch_task(
    *,
    ctx: ProjectContext,
    username: str,
    project_name: str,
    project_dir: Path,
    episode: int,
    beat: int,
    canvas_id: str | None = None,
    node_id: str | None = None,
    task_display: dict[str, str] | None = None,
) -> dict:
    from novelvideo.api.routes.generation import _director_control_scope

    task_type = "sketch_generation"
    scope = _director_control_scope(int(episode), int(beat))
    queued = await _enqueue_project_task(
        ctx,
        product_surface="freezone",
        task_type=task_type,
        queue_kind="default",
        episode=int(episode),
        beat_num=int(beat),
        scope=scope,
        payload={
            "task_kind": "director_control_to_sketch",
            "episode": int(episode),
            "beat_num": int(beat),
            "output_dir": str(project_dir),
            "state_dir": str(ctx.state_dir),
            "canvas_id": canvas_id or "",
            "node_id": node_id or "",
            "billing": {"feature_key": "mainline.director_control_to_sketch"},
            "task_family": "mainline_skill",
            "task_label": "导演合成图转草图",
            "display_name": f"导演合成图转草图 · EP{episode} / Beat {beat}",
            "source_label": "导演合成图",
            "target_label": "当前草图",
            **(task_display or {}),
        },
    )
    return _project_job_response(
        task_type=task_type,
        ctx=ctx,
        job_id=scope,
        backend=queued.backend,
        queue=queued.queue,
        task_id=queued.task_state.task_id,
        episode=int(episode),
        beat_num=int(beat),
        scope=scope,
    )


async def _start_or_enqueue_mainline_director_control_sketch_job(
    *,
    ctx: ProjectContext,
    project_dir: Path,
    episode: int,
    beat: int,
    director_combined_url: str,
    aspect_ratio: str = "2:3",
    canvas_id: str | None,
    node_id: str | None,
    task_display: dict[str, str] | None = None,
) -> dict:
    task_type = "mainline_director_control_sketch"
    source_paths = await _resolve_media_paths(project_dir, [director_combined_url])
    if not source_paths:
        raise HTTPException(400, "director_combined_url is required")
    source_path = Path(source_paths[0])
    if not source_path.exists() or not source_path.is_file():
        raise HTTPException(404, f"director combined file not found: {source_path}")
    job_id = _new_job_id()
    projection_payload = await _task_projection_payload(
        ctx=ctx,
        username=ctx.owner_username,
        project_name=ctx.project_name,
        episode=int(episode),
        task_type=task_type,
    )
    queued = await _enqueue_project_task(
        ctx,
        product_surface="freezone",
        task_type=task_type,
        queue_kind="default",
        episode=int(episode),
        beat_num=int(beat),
        scope=job_id,
        payload={
            "job_id": job_id,
            "episode": int(episode),
            "beat_num": int(beat),
            "project_dir": str(project_dir),
            "state_dir": str(ctx.state_dir),
            "control_frame_path": source_path.as_posix(),
            "mode_key": _mainline_mode_key_for_aspect(aspect_ratio, is_sketch=True),
            "aspect_ratio": _normalize_mainline_skill_aspect_ratio(aspect_ratio),
            "canvas_id": canvas_id or "",
            "node_id": node_id or "",
            "billing": _director_sketch_task_billing(
                username=ctx.owner_username, project_name=ctx.project_name,
                mode_key=_mainline_mode_key_for_aspect(aspect_ratio, is_sketch=True),
                projection_payload=projection_payload,
            ),
            "task_family": "mainline_skill",
            "task_label": "导演合成图转草图",
            "display_name": f"导演合成图转草图 · EP{episode} / Beat {beat}",
            "source_label": "导演合成图",
            "target_label": "当前草图候选",
            **(task_display or {}),
            **projection_payload,
        },
    )
    return _project_job_response(
        task_type=task_type,
        ctx=ctx,
        job_id=job_id,
        backend=queued.backend,
        queue=queued.queue,
        task_id=queued.task_state.task_id,
        episode=int(episode),
        beat_num=int(beat),
        scope=job_id,
    )


async def _start_or_enqueue_mainline_beat_sketch_task(
    *,
    ctx: ProjectContext,
    username: str,
    project_name: str,
    project_dir: Path,
    episode: int,
    beat: int,
    canvas_id: str | None,
    node_id: str | None,
    task_display: dict[str, str] | None = None,
) -> dict:
    task_type = "sketch_generation"
    mode_key = "1x1_2-3_sketch"
    scope = selection_scope(mode_key, [int(beat)])
    config = await _mainline_single_beat_config(
        ctx=ctx,
        username=username,
        project_name=project_name,
        episode=int(episode),
        beat=int(beat),
        mode_key=mode_key,
        aspect_ratio="2:3",
        is_sketch=True,
    )
    queued = await _enqueue_project_task(
        ctx,
        product_surface="freezone",
        task_type=task_type,
        queue_kind="default",
        episode=int(episode),
        scope=scope,
        payload={
            "episode": int(episode),
            "output_dir": str(project_dir),
            "config": config,
            "canvas_id": canvas_id or "",
            "node_id": node_id or "",
            "billing": _mainline_image_task_billing(config, is_sketch=True),
            "task_family": "mainline_skill",
            "task_label": "生成草图",
            "display_name": f"生成草图 · EP{episode} / Beat {beat}",
            "source_label": "Beat 上下文",
            "target_label": "当前草图",
            **(task_display or {}),
        },
    )
    return _project_job_response(
        task_type=task_type,
        ctx=ctx,
        job_id=scope,
        backend=queued.backend,
        queue=queued.queue,
        task_id=queued.task_state.task_id,
        episode=int(episode),
        scope=scope,
    )


async def _start_or_enqueue_mainline_scene_360_candidate_job(
    *,
    ctx: ProjectContext,
    project_dir: Path,
    scene_id: str,
    description: str | None,
    master_url: str,
    reverse_url: str | None,
    model: str | None,
    image_size: str | None,
    quality: str | None,
    canvas_id: str | None,
    node_id: str | None,
    catalog_id: str | None = None,
    execution_catalog_id: str | None = None,
    task_display: dict[str, str] | None = None,
) -> dict:
    return await _start_or_enqueue_mainline_scene_360_task(
        ctx=ctx,
        project_dir=project_dir,
        scene_id=scene_id,
        description=description,
        master_url=master_url,
        reverse_url=reverse_url,
        model=model,
        image_size=image_size,
        quality=quality,
        canvas_id=canvas_id,
        node_id=node_id,
        catalog_id=catalog_id,
        execution_catalog_id=execution_catalog_id,
        auto_commit=False,
        task_display=task_display,
    )


async def _start_or_enqueue_mainline_scene_360_task(
    *,
    ctx: ProjectContext,
    project_dir: Path,
    scene_id: str,
    description: str | None = None,
    master_url: str,
    reverse_url: str | None,
    model: str | None,
    image_size: str | None,
    quality: str | None,
    canvas_id: str | None,
    node_id: str | None,
    catalog_id: str | None = None,
    execution_catalog_id: str | None = None,
    auto_commit: bool = True,
    task_display: dict[str, str] | None = None,
) -> dict:
    task_type = "stage_asset"
    step = "pano_from_master"
    await _require_scoped_media_model(
        "image",
        catalog_id or model or FREEZONE_DEFAULT_IMAGE_MODEL,
        requester_user_id=ctx.requester_user_id,
    )
    master_paths = await _resolve_media_paths(project_dir, [master_url])
    if not master_paths:
        raise HTTPException(400, "master_url is required")
    for path_text in master_paths:
        if not Path(path_text).exists():
            raise HTTPException(404, f"master file not found: {path_text}")
    reverse_paths = await _resolve_media_paths(project_dir, [reverse_url] if reverse_url else [])
    for path_text in reverse_paths:
        if not Path(path_text).exists():
            raise HTTPException(404, f"reverse master file not found: {path_text}")
    job_id = (
        task_config_scope("stage_asset", {"scene": scene_id, "step": step})
        if auto_commit
        else _new_job_id()
    )
    artifact_dir = outputs_dir(project_dir, "mainline_scene_360") / job_id
    resolved_provider, resolved_model = _split_provider_and_model(
        "newapi",
        model or FREEZONE_DEFAULT_IMAGE_MODEL,
    )
    if not execution_catalog_id:
        from novelvideo.stage_asset_tasks import (
            Scene360ImageModelSelectionError,
            resolve_scene_360_image_model,
        )

        try:
            resolve_scene_360_image_model(
                resolved_provider or "newapi",
                resolved_model or model or FREEZONE_DEFAULT_IMAGE_MODEL,
            )
        except Scene360ImageModelSelectionError as exc:
            raise HTTPException(400, str(exc)) from exc
    from novelvideo.api.routes.model_credits import freezone_image_task_billing

    billing = freezone_image_task_billing(
        "freezone.image_panorama",
        {
            "image_selection": infer_image_generation_selection(
                resolved_provider,
                resolved_model,
                fallback=model or FREEZONE_DEFAULT_IMAGE_MODEL,
            ),
            "size": image_size or MAINLINE_SCENE_360_IMAGE_SIZE,
            "quality": quality or "medium",
            # 画布报价时带了目录身份就必须原样传下来，否则前端按目录规则报价、
            # 后端按旧的 image_selection 规则扣费，两边价格对不上。
            **({"catalog_id": catalog_id} if catalog_id else {}),
            **({"pricing_model": resolved_model} if catalog_id else {}),
        },
    )
    queued = await _enqueue_project_task(
        ctx,
        product_surface="freezone",
        task_type=task_type,
        queue_kind="default",
        episode=0,
        scope=job_id,
        payload={
            "scene_name": scene_id,
            "step": step,
            "params": {
                "description": (description or "").strip()
                or _build_scene_360_prompt(scene_id),
                "provider": resolved_provider or "newapi",
                "model": resolved_model or model or FREEZONE_DEFAULT_IMAGE_MODEL,
                "image_size": image_size or MAINLINE_SCENE_360_IMAGE_SIZE,
                "quality": quality or "medium",
                "master_path": master_paths[0],
                "reverse_master_path": reverse_paths[0] if reverse_paths else "",
                "artifact_dir": str(artifact_dir) if not auto_commit else "",
                "update_manifest": auto_commit,
            },
            "project_dir": str(project_dir),
            "canvas_id": canvas_id or "",
            "node_id": node_id or "",
            "billing": billing,
            **(
                {
                    "scene_360_model_authority": {
                        "kind": "catalog",
                        "catalog_id": execution_catalog_id,
                        "provider": resolved_provider or "newapi",
                        "model": resolved_model
                        or model
                        or FREEZONE_DEFAULT_IMAGE_MODEL,
                    }
                }
                if execution_catalog_id
                else {}
            ),
            "task_family": "mainline_skill",
            "task_label": "生成 360 全景",
            "display_name": f"生成 360 全景 · {scene_id}",
            "source_label": "场景 Master + Reverse",
            "target_label": "360 全景",
            **(task_display or {}),
        },
    )
    return _project_job_response(
        task_type=task_type,
        ctx=ctx,
        job_id=job_id,
        backend=queued.backend,
        queue=queued.queue,
        task_id=queued.task_state.task_id,
        scope=job_id,
    )


async def _start_or_enqueue_freezone_edit_job(
    *,
    ctx: ProjectContext | None,
    username: str,
    project: str,
    project_dir: Path,
    output_dir: str,
    prompt: str,
    base_url: str,
    extra_reference_urls: list[str],
    aspect_ratio: str,
    image_size: str,
    camera: FreezoneImageCameraConfig | None,
    style: FreezoneImageStyleConfig | None,
    provider: str | None,
    model: str | None,
    quality: str | None,
    canvas_id: str | None = None,
    node_id: str | None = None,
    model_id: str | None = None,
    catalog_id: str | None = None,
    gen_mode: str | None = None,
    model_params: dict[str, Any] | None = None,
    request_schema: dict[str, Any] | None = None,
    task_display: dict[str, str] | None = None,
    billing_feature_key: str = "",
    billing_operation: str = "",
) -> dict:
    if ctx is not None:
        await _require_scoped_media_model(
            "image",
            catalog_id or model_id or model or FREEZONE_DEFAULT_IMAGE_MODEL,
            requester_user_id=ctx.requester_user_id,
        )
    base_paths = await _resolve_media_paths(project_dir, [base_url])
    if not base_paths:
        raise HTTPException(400, "base_url is required")
    for path_text in base_paths:
        if not Path(path_text).exists():
            raise HTTPException(404, f"base file not found: {path_text}")
    extra_paths = await _resolve_media_paths(project_dir, extra_reference_urls)
    for path_text in extra_paths:
        if not Path(path_text).exists():
            raise HTTPException(404, f"reference file not found: {path_text}")
    resolved_aspect_ratio = (
        _resolve_outpaint_aspect_ratio(Path(base_paths[0]), "original")
        if str(aspect_ratio or "").strip().lower() == "original"
        else aspect_ratio
    )
    job_id = _new_job_id()
    resolved_provider, resolved_model = _split_provider_and_model(provider, model)
    normalized_provider = _resolve_freezone_image_provider(resolved_provider)
    billing: dict[str, Any] = {}
    if billing_feature_key:
        from novelvideo.api.routes.model_credits import freezone_image_task_billing

        billing = freezone_image_task_billing(
            billing_feature_key,
            {
                "image_selection": infer_image_generation_selection(
                    normalized_provider,
                    resolved_model,
                    fallback=model,
                ),
                "size": image_size,
                **({"quality": quality} if quality else {}),
                **({"operation": billing_operation} if billing_operation else {}),
                **({"catalog_id": catalog_id} if catalog_id else {}),
                **({"pricing_model": resolved_model} if catalog_id else {}),
            },
        )
    prompt_text = _merge_prompt_with_style_and_camera(prompt, style, camera)
    display_payload = {
        "task_family": "freezone_canvas",
        "task_label": "编辑图片",
        "display_name": "编辑图片",
        **(task_display or {}),
    }
    task_payload = {
        "job_id": job_id,
        "project_dir": str(project_dir),
        "prompt": prompt_text,
        "base_path": base_paths[0],
        "extra_reference_paths": extra_paths,
        "aspect_ratio": resolved_aspect_ratio,
        "image_size": image_size,
        "provider": normalized_provider,
        "model": resolved_model,
        "quality": quality,
        "canvas_id": canvas_id or "",
        "node_id": node_id or "",
        "model_id": model_id or "",
        "catalog_id": catalog_id or "",
        "gen_mode": gen_mode or "",
        # 目录动态参数与它的 schema 一起下发给 runner；schema 是 runner
        # 把参数写进网关请求体（requestPath）的唯一依据，只带值没有用。
        **({"model_params": model_params} if model_params else {}),
        **({"request_schema": request_schema} if request_schema else {}),
        **({"billing": billing} if billing else {}),
        **display_payload,
    }
    if ctx is not None and (link := get_server_workflow_media_link()) is not None:
        return await _enqueue_claimed_workflow_media(
            ctx=ctx, project_dir=project_dir, task_type="freezone_edit", queue_kind="default",
            payload=task_payload, job_id=job_id,
            claim_canvas_id=link["canvas_id"], claim_node_id=link["node_id"],
        )
    if ctx is not None:
        queued = await _enqueue_project_task(
            ctx,
            product_surface="freezone",
            task_type="freezone_edit",
            queue_kind="default",
            episode=0,
            scope=job_id,
            payload=task_payload,
        )
        return {
            "ok": True,
            "data": {
                "task_type": "freezone_edit",
                "job_id": job_id,
                "task_id": queued.task_state.task_id,
                "task_key": project_task_state_key(
                    "freezone_edit", ctx.project_id, 0, scope=job_id
                ),
                "backend": queued.backend,
                "queue": queued.queue,
            },
        }

    _raise_project_context_required("freezone_edit")


def _project_job_response(
    *,
    task_type: str,
    ctx: ProjectContext,
    job_id: str,
    backend: str,
    queue: str | None,
    task_id: str | None,
    episode: int = 0,
    beat_num: int | None = None,
    scope: str | None = None,
) -> dict:
    task_scope = scope or job_id
    data = {
        "task_type": task_type,
        "job_id": job_id,
        "task_key": project_task_state_key(
            task_type,
            ctx.project_id,
            int(episode),
            beat_num=beat_num,
            scope=task_scope,
        ),
        "task_episode": int(episode),
        "task_scope": task_scope,
        "backend": backend,
        "queue": queue,
    }
    if beat_num is not None:
        data["task_beat_num"] = int(beat_num)
    if task_id:
        data["task_id"] = task_id
    return {"ok": True, "data": data}


async def _start_or_enqueue_freezone_edit_path(
    *,
    ctx: ProjectContext | None,
    username: str,
    project: str,
    project_dir: Path,
    output_dir: str,
    job_id: str,
    prompt: str,
    base_path: Path,
    extra_reference_paths: list[str],
    aspect_ratio: str,
    image_size: str,
    provider: str | None,
    model: str | None,
    quality: str | None,
    billing_operation: str,
) -> dict:
    task_type = "freezone_edit"
    if ctx is not None:
        await _require_scoped_media_model(
            "image",
            model or FREEZONE_DEFAULT_IMAGE_MODEL,
            requester_user_id=ctx.requester_user_id,
        )
    from novelvideo.api.routes.model_credits import freezone_image_task_billing

    billing = freezone_image_task_billing(
        "freezone.image_edit",
        {
            "image_selection": infer_image_generation_selection(
                provider,
                model,
                fallback=model,
            ),
            "size": image_size,
            **({"quality": quality} if quality else {}),
            "operation": billing_operation,
        },
    )
    task_payload = {
        "job_id": job_id,
        "project_dir": str(project_dir),
        "prompt": prompt,
        "base_path": base_path.as_posix(),
        "extra_reference_paths": extra_reference_paths,
        "aspect_ratio": aspect_ratio,
        "image_size": image_size,
        "provider": provider,
        "model": model,
        "quality": quality,
        "billing": billing,
    }
    if ctx is not None and (link := get_server_workflow_media_link()) is not None:
        return await _enqueue_claimed_workflow_media(
            ctx=ctx, project_dir=project_dir, task_type=task_type, queue_kind="default",
            payload=task_payload, job_id=job_id,
            claim_canvas_id=link["canvas_id"], claim_node_id=link["node_id"],
        )
    if ctx is not None:
        queued = await _enqueue_project_task(
            ctx,
            product_surface="freezone",
            task_type=task_type,
            queue_kind="default",
            episode=0,
            scope=job_id,
            payload=task_payload,
        )
        return _project_job_response(
            task_type=task_type,
            ctx=ctx,
            job_id=job_id,
            backend=queued.backend,
            queue=queued.queue,
            task_id=queued.task_state.task_id,
        )

    _raise_project_context_required(task_type)


async def _start_or_enqueue_freezone_mask_edit_path(
    *,
    ctx: ProjectContext | None,
    username: str,
    project: str,
    project_dir: Path,
    output_dir: str,
    job_id: str,
    base_path: Path,
    mask_path: Path,
    prompt: str,
    aspect_ratio: str,
    image_size: str,
    quality: str,
    provider: str,
    model: str | None,
    billing_operation: str,
) -> dict:
    task_type = "freezone_mask_edit"
    if ctx is not None:
        await _require_scoped_media_model(
            "image",
            model or FREEZONE_DEFAULT_IMAGE_MODEL,
            requester_user_id=ctx.requester_user_id,
        )
    from novelvideo.api.routes.model_credits import freezone_image_task_billing

    billing = freezone_image_task_billing(
        "freezone.image_edit",
        {
            "image_selection": infer_image_generation_selection(
                provider,
                model,
                fallback=model,
            ),
            "size": image_size,
            "quality": quality,
            "operation": billing_operation,
        },
    )
    if ctx is not None:
        queued = await _enqueue_project_task(
            ctx,
            product_surface="freezone",
            task_type=task_type,
            queue_kind="default",
            episode=0,
            scope=job_id,
            payload={
                "job_id": job_id,
                "project_dir": str(project_dir),
                "base_path": base_path.as_posix(),
                "mask_path": mask_path.as_posix(),
                "prompt": prompt,
                "aspect_ratio": aspect_ratio,
                "image_size": image_size,
                "quality": quality,
                "provider": provider,
                "model": model,
                "billing": billing,
            },
        )
        return _project_job_response(
            task_type=task_type,
            ctx=ctx,
            job_id=job_id,
            backend=queued.backend,
            queue=queued.queue,
            task_id=queued.task_state.task_id,
        )

    _raise_project_context_required(task_type)


async def _enqueue_or_start_freezone_video_analysis(
    *,
    ctx: ProjectContext | None,
    username: str,
    project: str,
    project_dir: Path,
    output_dir: str,
    task_type: Literal[
        "freezone_extract",
        "freezone_analyze",
        "freezone_video_story",
        "freezone_video_breakdown",
    ],
    job_id: str,
    payload: dict,
) -> dict:
    if ctx is not None:
        # freezone_extract 只是本地 ffmpeg 抽帧，不过模型，不计费。
        billing_operation = {
            "freezone_analyze": "shots",
            "freezone_video_story": "video_story",
            "freezone_video_breakdown": "video_breakdown",
        }.get(task_type)
        billing = (
            {"feature_key": "freezone.video_analyze", "operation": billing_operation}
            if billing_operation
            else {}
        )
        queued = await _enqueue_project_task(
            ctx,
            product_surface="freezone",
            task_type=task_type,
            queue_kind="ffmpeg" if task_type != "freezone_analyze" else "default",
            episode=0,
            scope=job_id,
            payload={
                "job_id": job_id,
                "project_dir": str(project_dir),
                **payload,
                **({"billing": billing} if billing else {}),
            },
        )
        return _project_job_response(
            task_type=task_type,
            ctx=ctx,
            job_id=job_id,
            backend=queued.backend,
            queue=queued.queue,
            task_id=queued.task_state.task_id,
        )

    _raise_project_context_required(task_type)


async def _enqueue_or_start_freezone_media_job(
    *,
    ctx: ProjectContext | None,
    username: str,
    project: str,
    project_dir: Path,
    task_type: Literal[
        "freezone_video_erase",
        "freezone_audio_separate",
        "freezone_video_compose",
        "freezone_audio_eleven_music",
    ],
    job_id: str,
    payload: dict,
    queue_kind: str = "ffmpeg",
) -> dict:
    if ctx is not None:
        queued = await _enqueue_project_task(
            ctx,
            product_surface="freezone",
            task_type=task_type,
            queue_kind=queue_kind,
            episode=0,
            scope=job_id,
            payload={"job_id": job_id, "project_dir": str(project_dir), **payload},
        )
        return _project_job_response(
            task_type=task_type,
            ctx=ctx,
            job_id=job_id,
            backend=queued.backend,
            queue=queued.queue,
            task_id=queued.task_state.task_id,
        )

    return _accepted_job_response(
        task_type=task_type,
        username=username,
        project=project,
        job_id=job_id,
    )


async def _enqueue_freezone_background_job(
    *,
    ctx: ProjectContext,
    project_dir: Path,
    task_type: str,
    job_id: str,
    payload: dict,
    queue_kind: str = "default",
) -> dict:
    return await _enqueue_claimed_workflow_media(
        ctx=ctx,
        project_dir=project_dir,
        task_type=task_type,
        queue_kind=queue_kind,
        job_id=job_id,
        payload={"job_id": job_id, "project_dir": str(project_dir), **payload},
    )


logger = logging.getLogger("novelvideo.api.freezone")
router = APIRouter(route_class=WorkflowDiagnosticsRoute)

FrameReviewReviewer = Callable[[str], str | Awaitable[str]]
_agent_review_frame_reviewer: FrameReviewReviewer | None = None

TAG_FREEZONE_BOOTSTRAP = "freezone-bootstrap"
TAG_FREEZONE_MEDIA = "freezone-media"
TAG_FREEZONE_AUDIO = "freezone-audio"
TAG_FREEZONE_IMAGE = "freezone-image"
TAG_FREEZONE_VIDEO = "freezone-video"
TAG_FREEZONE_TEXT = "freezone-text"
TAG_FREEZONE_CANVAS = "freezone-canvas"
TAG_FREEZONE_ASSETS = "freezone-assets"

TAG_FREEZONE_COMMIT = "freezone-commit"
TAG_FREEZONE_JOBS = "freezone-jobs"
TAG_FREEZONE_SKILLS = "freezone-skills"
TAG_FREEZONE_AGENT_CONFIG = "freezone-agent-config"

MAINLINE_SKETCH_IMAGE_SIZE = "1K"
MAINLINE_SKETCH_IMAGE_QUALITY = "low"
MAINLINE_FRAME_IMAGE_SIZE = "1K"
MAINLINE_SCENE_360_IMAGE_SIZE = "2K"
_IMAGE_SIZE_TIERS = ("512", "1K", "2K", "3K", "4K")
_IMAGE_SIZE_TIER_BY_CASEFOLD = {tier.casefold(): tier for tier in _IMAGE_SIZE_TIERS}
_SKILL_RUN_ID_RE = re.compile(r"^[a-zA-Z0-9_.:\-]{1,128}$")


def _cap_mainline_scene_360_image_size(requested: str | None) -> str:
    """360 全景取 min(前端档位, 2K)。

    上限保留：主线 360 slot 一直按 2K 产出，4K 只是徒增成本。
    但低于上限的档位必须原样透传 —— 画布面板按媒体模型目录里那一档报价，
    目录只给 1K 的模型如果被抬到 2K，报价与执行、乃至与网关能力都对不上。
    """
    value = _IMAGE_SIZE_TIER_BY_CASEFOLD.get((requested or "").strip().casefold())
    if value is None:
        return MAINLINE_SCENE_360_IMAGE_SIZE
    if _IMAGE_SIZE_TIERS.index(value) > _IMAGE_SIZE_TIERS.index(
        MAINLINE_SCENE_360_IMAGE_SIZE
    ):
        return MAINLINE_SCENE_360_IMAGE_SIZE
    return value


# Kept as module names so tests can monkeypatch the route's event writer.
_append_canvas_event = append_canvas_event
_canvas_event_actor = canvas_event_actor


def _skill_runs_dir(project_dir: Path) -> Path:
    return freezone_root(project_dir) / "_skill_runs"


def _skill_run_metadata_path(project_dir: Path, run_id: str) -> Path:
    if not _SKILL_RUN_ID_RE.match(run_id):
        raise HTTPException(404, "skill run not found")
    return _skill_runs_dir(project_dir) / f"{run_id}.json"


def _write_skill_run_metadata(project_dir: Path, run_id: str, metadata: dict) -> None:
    path = _skill_run_metadata_path(project_dir, run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _read_skill_run_metadata(project_dir: Path, run_id: str) -> dict:
    path = _skill_run_metadata_path(project_dir, run_id)
    if not path.exists():
        raise HTTPException(404, "skill run not found")
    return json.loads(path.read_text(encoding="utf-8"))


def _skill_error_envelope(
    *,
    code: str,
    category: str,
    message: str,
    retryable: bool = False,
    user_action_hint: str | None = None,
) -> dict:
    return SkillErrorEnvelope(
        code=code,
        category=category,
        message=message,
        retryable=retryable,
        user_action_hint=user_action_hint,
    ).model_dump(mode="json")


def _raise_skill_error(
    status_code: int,
    *,
    code: str,
    category: str,
    message: str,
    retryable: bool = False,
    user_action_hint: str | None = None,
) -> None:
    raise HTTPException(
        status_code,
        _skill_error_envelope(
            code=code,
            category=category,
            message=message,
            retryable=retryable,
            user_action_hint=user_action_hint,
        ),
    )


def _skill_run_idempotency_dir(project_dir: Path) -> Path:
    return freezone_root(project_dir) / "_skill_run_idempotency"


def _skill_run_idempotency_record_path(
    project_dir: Path,
    skill_id: str,
    idempotency_key: str,
) -> Path:
    digest = hashlib.sha256(
        f"{skill_id}\0{idempotency_key}".encode("utf-8")
    ).hexdigest()
    return _skill_run_idempotency_dir(project_dir) / f"{digest}.json"


def _skill_run_request_hash(body: SkillRunRequest) -> str:
    payload = body.model_dump(
        mode="json",
        exclude={"idempotency_key"},
    )
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _read_skill_run_idempotency_record(
    project_dir: Path,
    skill_id: str,
    idempotency_key: str,
) -> dict | None:
    path = _skill_run_idempotency_record_path(project_dir, skill_id, idempotency_key)
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _write_skill_run_idempotency_record(
    project_dir: Path,
    skill_id: str,
    idempotency_key: str,
    request_hash: str,
    response: SkillRunResponse,
) -> None:
    path = _skill_run_idempotency_record_path(project_dir, skill_id, idempotency_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "skill_id": skill_id,
                "idempotency_key": idempotency_key,
                "request_hash": request_hash,
                "response": response.model_dump(mode="json"),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def _idempotent_skill_run_response(
    project_dir: Path,
    skill_id: str,
    body: SkillRunRequest,
) -> tuple[str | None, SkillRunResponse | None]:
    idempotency_key = (body.idempotency_key or "").strip()
    if not idempotency_key:
        return None, None
    request_hash = _skill_run_request_hash(body)
    record = _read_skill_run_idempotency_record(project_dir, skill_id, idempotency_key)
    if record is None:
        return request_hash, None
    if record.get("request_hash") != request_hash:
        _raise_skill_error(
            409,
            code="skill_run_idempotency_conflict",
            category="conflict",
            message="idempotency key reused with different skill run request",
            user_action_hint="Retry with a new idempotency key for a changed request.",
        )
    response = record.get("response")
    if not isinstance(response, dict):
        _raise_skill_error(
            500,
            code="skill_run_idempotency_record_invalid",
            category="runtime",
            message="invalid skill run idempotency record",
            retryable=True,
            user_action_hint="Retry the skill run or contact support if this repeats.",
        )
    return request_hash, SkillRunResponse(**response)


def _persist_skill_run_idempotency_response(
    project_dir: Path,
    skill_id: str,
    body: SkillRunRequest,
    request_hash: str | None,
    response: SkillRunResponse,
) -> None:
    idempotency_key = (body.idempotency_key or "").strip()
    if not idempotency_key or not request_hash:
        return
    _write_skill_run_idempotency_record(
        project_dir,
        skill_id,
        idempotency_key,
        request_hash,
        response,
    )


def _input_extra(input_item: ResolvedSkillInput, field: str):
    return getattr(input_item, field, None) or input_item.model_extra.get(field)


def _dict_extra(input_item: ResolvedSkillInput, field: str) -> dict:
    value = _input_extra(input_item, field)
    return value if isinstance(value, dict) else {}


def _input_mainline_contexts(input_item: ResolvedSkillInput) -> list[dict]:
    contexts = _input_extra(input_item, "mainline_context")
    if not isinstance(contexts, list):
        return []
    return [context for context in contexts if isinstance(context, dict)]


def _first_text_value(source: dict, keys: tuple[str, ...]) -> str:
    for key in keys:
        value = str(source.get(key) or "").strip()
        if value:
            return value
    return ""


def _inferred_slot_target_from_input(input_item: ResolvedSkillInput) -> dict | None:
    if input_item.slot_target:
        return input_item.slot_target
    for context in _input_mainline_contexts(input_item):
        kind = str(context.get("kind") or "").strip()
        role = str(context.get("role") or "").strip()
        scene_id = _first_text_value(context, ("sceneId", "scene_id", "scene"))
        if (
            kind == "scene"
            and scene_id
            and role in {"scene_master", "scene_reverse_master"}
        ):
            return {"kind": role, "scene_id": scene_id}
        identity_id = _first_text_value(
            context,
            ("identityId", "identity_id", "character"),
        )
        if kind == "identity" and identity_id:
            return {
                "kind": "portrait" if role == "portrait" else "identity",
                "identity_id": identity_id,
            }
        prop_id = _first_text_value(context, ("propId", "prop_id"))
        if kind == "prop" and prop_id:
            return {"kind": "prop", "prop_id": prop_id}
        if kind in {"sketch", "frame", "selected_background", "director_combined"}:
            try:
                episode = int(context.get("episode") or 0)
                beat = int(context.get("beat") or 0)
            except (TypeError, ValueError):
                episode = 0
                beat = 0
            if episode > 0 and beat > 0:
                return {"kind": kind, "episode": episode, "beat": beat}

    source = _dict_extra(input_item, "freezone_source") or _dict_extra(
        input_item,
        "__freezone_source",
    )
    role = str(source.get("role") or "").strip()
    meta = source.get("meta") if isinstance(source.get("meta"), dict) else {}
    scene_id = _first_text_value(meta, ("scene_id", "scene", "scene_name", "name"))
    if scene_id and role in {"scene_master", "scene_reverse_master"}:
        return {"kind": role, "scene_id": scene_id}
    identity_id = _first_text_value(meta, ("identity_id", "identityId", "character"))
    if identity_id and role in {"identity", "portrait"}:
        return {"kind": role, "identity_id": identity_id}
    prop_id = _first_text_value(meta, ("prop_id", "propId"))
    if prop_id and role == "prop":
        return {"kind": "prop", "prop_id": prop_id}
    return None


def _reference_target_for_input(input_item: ResolvedSkillInput | None) -> dict | None:
    if input_item is None:
        return None
    reference_target = _dict_extra(input_item, "reference_target")
    if reference_target:
        return reference_target
    return _slot_target_for_input(input_item)


def _slot_target_for_input(input_item: ResolvedSkillInput | None) -> dict | None:
    if input_item is None:
        return None
    inferred = _inferred_slot_target_from_input(input_item)
    if inferred and not input_item.slot_target:
        input_item.slot_target = inferred
    return inferred


def _canvas_reference_from_input(input_item: ResolvedSkillInput, role: str) -> dict:
    reference_target = _reference_target_for_input(input_item) or {}
    return {
        "role": role,
        "image_url": _required_image_url(input_item, role),
        "slot_kind": str(reference_target.get("kind") or ""),
        "identity_id": str(reference_target.get("identity_id") or "").strip(),
        "prop_id": str(reference_target.get("prop_id") or "").strip(),
    }


def _canvas_references_from_inputs(
    grouped: dict[str, list[ResolvedSkillInput]],
    role: str,
) -> list[dict]:
    return [
        _canvas_reference_from_input(input_item, role)
        for input_item in grouped.get(role) or []
    ]


def _string_id_set(value: object) -> set[str]:
    if isinstance(value, (list, tuple, set)):
        items = value
    elif value is None:
        return set()
    else:
        items = [value]
    out: set[str] = set()
    for item in items:
        if isinstance(item, dict):
            text = (
                item.get("identity_id")
                or item.get("identityId")
                or item.get("prop_id")
                or item.get("propId")
                or item.get("id")
            )
        else:
            text = item
        text = str(text or "").strip()
        if text:
            out.add(text)
    return out


def _detected_reference_ids_from_beat_context_data(
    data: dict, role: str
) -> set[str] | None:
    if role == "identity":
        snake_key = "detected_identities"
        camel_key = "detectedIdentities"
    elif role == "prop":
        snake_key = "detected_props"
        camel_key = "detectedProps"
    else:
        return None

    edit_fields = data.get("beat_edit_fields")
    if isinstance(edit_fields, dict) and snake_key in edit_fields:
        return _string_id_set(edit_fields.get(snake_key))

    snapshot = data.get("snapshot")
    if isinstance(snapshot, dict) and camel_key in snapshot:
        return _string_id_set(snapshot.get(camel_key))

    for key in (snake_key, camel_key):
        if key in data:
            return _string_id_set(data.get(key))

    contexts = data.get("mainline_context")
    if isinstance(contexts, list):
        for item in contexts:
            if (
                isinstance(item, dict)
                and item.get("kind") == "beat"
                and camel_key in item
            ):
                return _string_id_set(item.get(camel_key))
    return None


def _detected_reference_ids_from_skill_input(
    input_item: ResolvedSkillInput | None,
    role: str,
) -> set[str] | None:
    beat_context = (input_item.beat_context if input_item else None) or {}
    if not isinstance(beat_context, dict):
        return None
    return _detected_reference_ids_from_beat_context_data(beat_context, role)


def _reference_id_from_edge(edge: dict, role: str) -> str:
    data = edge.get("data") if isinstance(edge.get("data"), dict) else {}
    target = data.get("reference_target")
    if isinstance(target, dict):
        if role == "identity":
            value = target.get("identity_id") or target.get("identityId")
        else:
            value = target.get("prop_id") or target.get("propId")
        value = str(value or "").strip()
        if value:
            return value
    handle = str(edge.get("targetHandle") or "")
    prefix = f"{role}:"
    if handle.startswith(prefix):
        return handle[len(prefix) :].strip()
    return ""


def _reference_id_from_canvas_reference(item: dict, role: str) -> str:
    if role == "identity":
        return str(item.get("identity_id") or "").strip()
    if role == "prop":
        return str(item.get("prop_id") or "").strip()
    return ""


def _reference_id_from_node(node: dict, role: str) -> str:
    data = node.get("data") if isinstance(node.get("data"), dict) else {}
    source = data.get("__freezone_source")
    meta = (
        source.get("meta")
        if isinstance(source, dict) and isinstance(source.get("meta"), dict)
        else {}
    )
    if role == "identity":
        value = _first_text_value(meta, ("identity_id", "identityId", "character"))
    elif role == "prop":
        value = _first_text_value(meta, ("prop_id", "propId"))
    else:
        return ""
    if value:
        return value

    contexts = data.get("mainline_context")
    if isinstance(contexts, list):
        for context in contexts:
            if not isinstance(context, dict):
                continue
            kind = str(context.get("kind") or "").strip()
            if role == "identity" and kind == "identity":
                value = _first_text_value(
                    context, ("identityId", "identity_id", "character")
                )
            elif role == "prop" and kind == "prop":
                value = _first_text_value(context, ("propId", "prop_id"))
            else:
                value = ""
            if value:
                return value
    return ""


def _reference_target_for_role(role: str, ref_id: str) -> dict:
    if role == "identity":
        return {"kind": "identity", "identity_id": ref_id}
    return {"kind": "prop", "prop_id": ref_id}


def _synced_reference_edge_id(
    *,
    source_id: str,
    target_id: str,
    role: str,
    ref_id: str,
    existing_ids: set[str],
) -> str:
    digest = hashlib.sha256(
        f"{source_id}\0{target_id}\0{role}\0{ref_id}".encode("utf-8")
    )
    base_id = f"edge_{role}_{digest.hexdigest()[:16]}"
    edge_id = base_id
    suffix = 2
    while edge_id in existing_ids:
        edge_id = f"{base_id}_{suffix}"
        suffix += 1
    existing_ids.add(edge_id)
    return edge_id


def _synced_reference_edge(
    *,
    source_id: str,
    target_id: str,
    role: str,
    ref_id: str,
    existing_ids: set[str],
) -> dict:
    label = "Identity" if role == "identity" else "Prop"
    return {
        "id": _synced_reference_edge_id(
            source_id=source_id,
            target_id=target_id,
            role=role,
            ref_id=ref_id,
            existing_ids=existing_ids,
        ),
        "source": source_id,
        "target": target_id,
        "targetHandle": f"{role}:{ref_id}",
        "data": {
            "edgeKind": "role_binding",
            "role": role,
            "label": label,
            "reference_target": _reference_target_for_role(role, ref_id),
        },
    }


def _filter_canvas_references_by_beat_context(
    items: list[dict],
    beat_input: ResolvedSkillInput | None,
    role: str,
) -> list[dict]:
    allowed = _detected_reference_ids_from_skill_input(beat_input, role)
    if allowed is None:
        return items
    return [
        item
        for item in items
        if not (ref_id := _reference_id_from_canvas_reference(item, role))
        or ref_id in allowed
    ]


def _sync_frame_context_reference_edges(payload: dict) -> None:
    nodes = [node for node in payload.get("nodes") or [] if isinstance(node, dict)]
    edges = [edge for edge in payload.get("edges") or [] if isinstance(edge, dict)]
    node_by_id = {str(node.get("id")): node for node in nodes if node.get("id")}
    frame_skill_ids = {
        node_id
        for node_id, node in node_by_id.items()
        if ((node.get("data") if isinstance(node.get("data"), dict) else {}) or {}).get(
            "skill_id"
        )
        == "freezone.frame_from_context"
    }
    if not frame_skill_ids:
        return

    allowed_by_skill: dict[str, dict[str, set[str] | None]] = {}
    for edge in edges:
        data = edge.get("data") if isinstance(edge.get("data"), dict) else {}
        if data.get("role") != "beat_context":
            continue
        skill_id = str(edge.get("target") or "")
        if skill_id not in frame_skill_ids:
            continue
        context_node = node_by_id.get(str(edge.get("source") or ""))
        context_data = (
            context_node.get("data")
            if context_node and isinstance(context_node.get("data"), dict)
            else {}
        )
        allowed_by_skill[skill_id] = {
            "identity": _detected_reference_ids_from_beat_context_data(
                context_data, "identity"
            ),
            "prop": _detected_reference_ids_from_beat_context_data(
                context_data, "prop"
            ),
        }
    if not allowed_by_skill:
        return

    pruned_edges: list[dict] = []
    for edge in edges:
        target = str(edge.get("target") or "")
        data = edge.get("data") if isinstance(edge.get("data"), dict) else {}
        role = str(data.get("role") or "")
        allowed = allowed_by_skill.get(target, {}).get(role)
        if role in {"identity", "prop"} and allowed is not None:
            ref_id = _reference_id_from_edge(edge, role)
            if ref_id and ref_id not in allowed:
                continue
        pruned_edges.append(edge)

    source_by_role_ref: dict[str, dict[str, str]] = {"identity": {}, "prop": {}}
    for node in nodes:
        source_id = str(node.get("id") or "").strip()
        if not source_id:
            continue
        for role in ("identity", "prop"):
            ref_id = _reference_id_from_node(node, role)
            if ref_id:
                source_by_role_ref[role].setdefault(ref_id, source_id)

    existing_ids = {
        str(edge.get("id") or "") for edge in pruned_edges if edge.get("id")
    }
    existing_refs_by_skill_role: dict[tuple[str, str], set[str]] = {}
    for edge in pruned_edges:
        target = str(edge.get("target") or "")
        data = edge.get("data") if isinstance(edge.get("data"), dict) else {}
        role = str(data.get("role") or "")
        if role not in {"identity", "prop"}:
            continue
        ref_id = _reference_id_from_edge(edge, role)
        if ref_id:
            existing_refs_by_skill_role.setdefault((target, role), set()).add(ref_id)

    for skill_id, allowed_by_role in allowed_by_skill.items():
        for role in ("identity", "prop"):
            allowed = allowed_by_role.get(role)
            if allowed is None:
                continue
            existing_refs = existing_refs_by_skill_role.setdefault(
                (skill_id, role), set()
            )
            for ref_id in sorted(allowed):
                if ref_id in existing_refs:
                    continue
                source_id = source_by_role_ref[role].get(ref_id)
                if not source_id:
                    continue
                pruned_edges.append(
                    _synced_reference_edge(
                        source_id=source_id,
                        target_id=skill_id,
                        role=role,
                        ref_id=ref_id,
                        existing_ids=existing_ids,
                    )
                )
                existing_refs.add(ref_id)
    payload["edges"] = pruned_edges


def _input_media_kind(input_item: ResolvedSkillInput) -> str:
    media_kind = str(input_item.media_kind or "").strip()
    if media_kind:
        return media_kind
    if input_item.image_url:
        return "image"
    if input_item.text:
        return "text"
    return ""


def _validate_skill_input_accepts(
    *,
    input_item: ResolvedSkillInput,
    input_spec_role: str,
    accepts: SkillInputAcceptSpec,
) -> None:
    if accepts.node_types and input_item.node_type not in accepts.node_types:
        _raise_skill_error(
            422,
            code="skill_input_node_type_rejected",
            category="validation",
            message=(
                f"input role {input_spec_role!r} does not accept "
                f"node_type {input_item.node_type!r}"
            ),
            user_action_hint="Connect a node type accepted by this skill input.",
        )
    for field in accepts.has_field:
        if _input_extra(input_item, field) in (None, "", [], {}):
            _raise_skill_error(
                422,
                code="skill_input_missing_field",
                category="validation",
                message=f"input role {input_spec_role!r} missing field {field!r}",
                user_action_hint="Use a source node that includes the required field.",
            )
    if accepts.media_kinds:
        media_kind = _input_media_kind(input_item)
        if media_kind not in accepts.media_kinds:
            _raise_skill_error(
                422,
                code="skill_input_media_kind_rejected",
                category="validation",
                message=f"input role {input_spec_role!r} does not accept media kind {media_kind!r}",
                user_action_hint="Connect media whose type matches this skill input.",
            )
    provenance_required = bool(
        accepts.canonical_slot_kinds or accepts.candidate_origin_skill_ids
    )
    if provenance_required:
        slot_target = _slot_target_for_input(input_item) or {}
        candidate_origin = input_item.candidate_origin or {}
        slot_kind = str(slot_target.get("kind") or "")
        origin_skill_id = str(candidate_origin.get("skill_id") or "")
        has_slot_match = bool(
            accepts.canonical_slot_kinds and slot_kind in accepts.canonical_slot_kinds
        )
        has_candidate_match = bool(
            accepts.candidate_origin_skill_ids
            and origin_skill_id in accepts.candidate_origin_skill_ids
        )
        has_plain_media_match = bool(
            accepts.media_kinds and _input_media_kind(input_item)
        )
        if not (has_slot_match or has_candidate_match or has_plain_media_match):
            _raise_skill_error(
                422,
                code="skill_input_origin_rejected",
                category="validation",
                message=(
                    f"input role {input_spec_role!r} does not match "
                    "accepted slot/candidate origins"
                ),
                user_action_hint="Connect a canonical slot or candidate produced by an accepted skill.",
            )


def _normalize_skill_input_url_scope(
    input_item: ResolvedSkillInput,
    *,
    project: str,
    ctx: ProjectContext | None,
    username: str,
    project_name: str,
) -> None:
    image_url = (input_item.image_url or "").strip()
    if not image_url:
        return
    parsed = urlsplit(image_url)
    path = parsed.path or image_url
    if parsed.scheme in {"http", "https"}:
        allowed_hosts = {"static.local", "localhost", "127.0.0.1"}
        if parsed.hostname not in allowed_hosts:
            _raise_skill_error(
                422,
                code="skill_input_external_url_rejected",
                category="validation",
                message="external image URLs are not accepted for skill runs",
                user_action_hint="Use media stored in the current project before running the skill.",
            )
        if not (path.startswith("/static/") or path.startswith("/api/v1/projects/")):
            _raise_skill_error(
                422,
                code="skill_input_external_url_rejected",
                category="validation",
                message="external image URLs are not accepted for skill runs",
                user_action_hint="Use media stored in the current project before running the skill.",
            )
    elif parsed.scheme:
        _raise_skill_error(
            422,
            code="skill_input_external_url_rejected",
            category="validation",
            message="external image URLs are not accepted for skill runs",
            user_action_hint="Use media stored in the current project before running the skill.",
        )
    if path.startswith("/api/v1/projects/"):
        parts = path.split("/", 6)
        if len(parts) < 7 or parts[5] != "media":
            _raise_skill_error(
                422,
                code="skill_input_media_url_unsupported",
                category="validation",
                message="unsupported project API media URL",
                user_action_hint="Use a project media URL returned by the SuperTale API.",
            )
        url_project = unquote(parts[4])
        if url_project != project:
            _raise_skill_error(
                422,
                code="skill_input_wrong_project_url",
                category="validation",
                message="project media URL does not match current project",
                user_action_hint="Use media from the same project as the canvas.",
            )
        media_path = unquote(parts[6]).lstrip("/")
        if not media_path:
            _raise_skill_error(
                422,
                code="skill_input_media_path_missing",
                category="validation",
                message="project media URL missing media path",
                user_action_hint="Use a complete project media URL.",
            )
        input_item.image_url = f"/{media_path}"
        return
    if path.startswith("/static/"):
        parts = path.split("/", 4)
        if len(parts) < 5:
            _raise_skill_error(
                422,
                code="skill_input_static_url_unsupported",
                category="validation",
                message="unsupported static URL",
                user_action_hint="Use a static URL generated for this project.",
            )
        if parts[2] == "projects":
            static_project = unquote(parts[3])
            if static_project != project:
                _raise_skill_error(
                    422,
                    code="skill_input_wrong_project_url",
                    category="validation",
                    message="project static URL does not match current project",
                    user_action_hint="Use media from the same project as the canvas.",
                )
            return
        static_owner = unquote(parts[2])
        static_project = unquote(parts[3])
        expected_owner = ctx.owner_username if ctx is not None else username
        expected_project = ctx.project_name if ctx is not None else project_name
        if static_owner != expected_owner or static_project != expected_project:
            _raise_skill_error(
                422,
                code="skill_input_wrong_project_url",
                category="validation",
                message="static URL does not match current project",
                user_action_hint="Use media from the same project as the canvas.",
            )
        return
    if path.startswith("/api/"):
        _raise_skill_error(
            422,
            code="skill_input_media_url_unsupported",
            category="validation",
            message="unsupported project API media URL",
            user_action_hint="Use a project media URL returned by the SuperTale API.",
        )


def _group_and_validate_skill_inputs(
    skill: SkillDefinition,
    resolved_inputs: list[ResolvedSkillInput],
    *,
    project: str,
    ctx: ProjectContext | None,
    username: str,
    project_name: str,
) -> dict[str, list[ResolvedSkillInput]]:
    specs_by_role = {item.role: item for item in skill.inputs}
    grouped: dict[str, list[ResolvedSkillInput]] = {}
    for input_item in resolved_inputs:
        spec = specs_by_role.get(input_item.role)
        if spec is None:
            _raise_skill_error(
                422,
                code="skill_input_unknown_role",
                category="validation",
                message=f"unknown input role {input_item.role!r}",
                user_action_hint="Reconnect the input to one of the skill node's listed handles.",
            )
        _normalize_skill_input_url_scope(
            input_item,
            project=project,
            ctx=ctx,
            username=username,
            project_name=project_name,
        )
        _validate_skill_input_accepts(
            input_item=input_item,
            input_spec_role=spec.role,
            accepts=spec.accepts,
        )
        if input_item.role == "beat_context" and not _is_standalone_beat_context_input(
            input_item
        ):
            _episode_and_beat_from_input(input_item)
        grouped.setdefault(input_item.role, []).append(input_item)
    for spec in skill.inputs:
        items = grouped.get(spec.role, [])
        if spec.required and not items:
            _raise_skill_error(
                422,
                code="skill_input_missing_required",
                category="validation",
                message=f"missing required input role {spec.role!r}",
                user_action_hint="Connect the missing input role before running the skill.",
            )
        if spec.cardinality == "single" and len(items) > 1:
            _raise_skill_error(
                422,
                code="skill_input_cardinality_exceeded",
                category="validation",
                message=f"input role {spec.role!r} accepts only one value",
                user_action_hint="Remove extra edges from this single-value input role.",
            )
    return grouped


def _single_input(
    grouped: dict[str, list[ResolvedSkillInput]], role: str
) -> ResolvedSkillInput | None:
    items = grouped.get(role) or []
    return items[0] if items else None


def _required_input(
    grouped: dict[str, list[ResolvedSkillInput]], role: str
) -> ResolvedSkillInput:
    input_item = _single_input(grouped, role)
    if input_item is None:
        _raise_skill_error(
            422,
            code="skill_input_missing_required",
            category="validation",
            message=f"missing required input role {role!r}",
            user_action_hint="Connect the missing input role before running the skill.",
        )
    return input_item


def _required_image_url(input_item: ResolvedSkillInput, role: str) -> str:
    image_url = (input_item.image_url or "").strip()
    if not image_url:
        _raise_skill_error(
            422,
            code="skill_input_missing_field",
            category="validation",
            message=f"input role {role!r} missing field 'image_url'",
            user_action_hint="Connect an image node that has a concrete project media URL.",
        )
    return image_url


def _input_image_urls(
    grouped: dict[str, list[ResolvedSkillInput]], role: str
) -> list[str]:
    urls: list[str] = []
    for input_item in grouped.get(role) or []:
        urls.append(_required_image_url(input_item, role))
    return urls


def _episode_and_beat_from_input(
    input_item: ResolvedSkillInput | None,
) -> tuple[int, int]:
    beat_context = (input_item.beat_context if input_item else None) or {}
    try:
        episode = int(
            beat_context.get("episode") or beat_context.get("episode_number") or 0
        )
        beat = int(beat_context.get("beat") or beat_context.get("beat_number") or 0)
    except (TypeError, ValueError):
        _raise_skill_error(
            422,
            code="skill_input_beat_context_invalid",
            category="validation",
            message="beat_context must include numeric episode and beat",
            user_action_hint="Connect a Beat Context node with episode and beat values.",
        )
    if episode <= 0 or beat <= 0:
        _raise_skill_error(
            422,
            code="skill_input_beat_context_invalid",
            category="validation",
            message="beat_context must include positive episode and beat",
            user_action_hint="Connect a Beat Context node with positive episode and beat values.",
        )
    return episode, beat


def _slot_target_from_inputs(
    grouped: dict[str, list[ResolvedSkillInput]],
) -> dict | None:
    beat_item = _single_input(grouped, "beat_context")
    beat_target = _slot_target_for_input(beat_item)
    if beat_target:
        return beat_target
    if beat_item and not _is_standalone_beat_context_input(beat_item):
        episode, beat = _episode_and_beat_from_input(beat_item)
        return {"episode": episode, "beat": beat}
    for role in ("sketch", "frame", "scene_master", "background"):
        item = _single_input(grouped, role)
        slot_target = _slot_target_for_input(item)
        if slot_target:
            return slot_target
    return None


def _skill_output_slot_target(
    _skill_id: str,
    output_role: str,
    grouped: dict[str, list[ResolvedSkillInput]],
) -> dict | None:
    beat_item = _single_input(grouped, "beat_context")
    if _is_standalone_beat_context_input(beat_item):
        return None
    if output_role == "current_sketch_candidate":
        if beat_item:
            episode, beat = _episode_and_beat_from_input(beat_item)
            return {"kind": "sketch", "episode": episode, "beat": beat}
    if output_role == "current_frame_candidate":
        if beat_item:
            episode, beat = _episode_and_beat_from_input(beat_item)
            return {"kind": "frame", "episode": episode, "beat": beat}
    if output_role == "selected_background":
        if beat_item:
            episode, beat = _episode_and_beat_from_input(beat_item)
            return {"kind": "selected_background", "episode": episode, "beat": beat}
    if output_role == "director_combined":
        if beat_item:
            episode, beat = _episode_and_beat_from_input(beat_item)
            return {"kind": "director_render", "episode": episode, "beat": beat}
    if output_role == "scene_360_candidate":
        scene_master = _single_input(grouped, "scene_master")
        scene_master_slot = _slot_target_for_input(scene_master)
        scene_id = (
            scene_master_slot.get("scene_id")
            if isinstance(scene_master_slot, dict)
            else None
        )
        if scene_id:
            return {"kind": "scene_director_pano_360", "scene_id": scene_id}
    return _slot_target_from_inputs(grouped)


def _skill_node_is_preset_managed(
    *,
    project_dir: Path,
    ctx: ProjectContext | None,
    canvas_id: str | None,
    skill_node_id: str | None,
) -> bool:
    canvas = (canvas_id or "").strip()
    node_id = (skill_node_id or "").strip()
    if not canvas or not node_id or not CANVAS_ID_RE.match(canvas):
        return False
    canvas_project_dir = _canvas_state_project_dir(ctx, project_dir)
    try:
        payload = canvas_store.read_canvas(canvas_project_dir, canvas)
    except Exception:
        logger.exception("failed to inspect canvas node for skill auto-commit")
        return False
    if not isinstance(payload, dict):
        return False
    for node in payload.get("nodes") or []:
        if isinstance(node, dict) and str(node.get("id") or "") == node_id:
            return _is_preset_managed_canvas_node(node)
    return False


def _skill_output_metadata(
    skill: SkillDefinition,
    grouped: dict[str, list[ResolvedSkillInput]],
    *,
    auto_commit: bool = False,
) -> dict:
    output = skill.outputs[0]
    slot_target = _skill_output_slot_target(skill.id, output.role, grouped)
    return {
        "role": output.role,
        "media_type": output.media_type,
        "node_type": output.node_type,
        "pushable": output.pushable,
        "slot_target": slot_target,
        "auto_commit": bool(auto_commit),
    }


def _skill_run_status_from_task_status(status: str | None) -> str:
    if status == "completed":
        return "done"
    if status in {"failed", "cancelled"}:
        return status
    return status or "unknown"


def _project_path_from_rel(project_dir: Path, rel_path: str) -> Path | None:
    rel = str(rel_path or "").strip().lstrip("/")
    if not rel:
        return None
    candidate = (project_dir / rel).resolve()
    try:
        candidate.relative_to(project_dir.resolve())
    except ValueError:
        return None
    return candidate


def _director_control_bundle_from_input(input_item: ResolvedSkillInput | None) -> dict:
    if not input_item:
        return {}
    return _dict_extra(input_item, "director_control_bundle")


def _copy_director_control_bundle_to_mainline(
    *,
    ctx: ProjectContext,
    project_dir: Path,
    bundle: dict,
    fallback_combined_path: Path,
    target_dir: Path,
) -> dict | None:
    rel_paths = bundle.get("rel_paths")
    rel_paths = rel_paths if isinstance(rel_paths, dict) else {}
    source_paths = {
        "combined": _project_path_from_rel(
            project_dir, str(rel_paths.get("combined") or "")
        )
        or fallback_combined_path,
        "env_only": _project_path_from_rel(
            project_dir, str(rel_paths.get("env_only") or "")
        ),
        "frame_meta": _project_path_from_rel(
            project_dir, str(rel_paths.get("frame_meta") or "")
        ),
    }
    if not all(
        path and path.exists() and path.is_file() for path in source_paths.values()
    ):
        return None

    target_dir.mkdir(parents=True, exist_ok=True)
    filenames = {
        "combined": "combined.png",
        "env_only": "env_only.png",
        "frame_meta": "frame_meta.json",
    }
    paths: dict[str, str] = {}
    next_rel_paths: dict[str, str] = {}
    urls: dict[str, str] = {}
    for kind, filename in filenames.items():
        source_path = source_paths[kind]
        if not source_path:
            return None
        target_path = target_dir / filename
        if source_path.resolve() != target_path.resolve():
            shutil.copyfile(source_path, target_path)
        rel = target_path.relative_to(project_dir).as_posix()
        paths[kind] = target_path.as_posix()
        next_rel_paths[kind] = rel
        urls[kind] = make_static_url_for_context(ctx, rel, local_path=target_path)

    frame_meta_value = bundle.get("frame_meta")
    if not isinstance(frame_meta_value, dict):
        try:
            frame_meta_value = json.loads(
                (target_dir / "frame_meta.json").read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError):
            frame_meta_value = None

    next_bundle = {
        "schema_version": "director_control_bundle_v1",
        "dir": str(target_dir),
        "paths": paths,
        "rel_paths": next_rel_paths,
        "urls": urls,
    }
    if isinstance(bundle.get("source"), dict):
        next_bundle["source"] = bundle["source"]
    if isinstance(frame_meta_value, dict):
        next_bundle["frame_meta"] = frame_meta_value
    return next_bundle


def _extract_result_image_url(result: dict | None) -> str | None:
    if not isinstance(result, dict):
        return None
    for key in ("image_url", "output_url", "url"):
        value = result.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _static_url_for_skill_output_path(
    *,
    output_path: str,
    project_dir: Path,
    ctx: ProjectContext,
    username: str,
    project_name: str,
) -> str | None:
    raw_path = str(output_path or "").strip()
    if not raw_path:
        return None
    path = Path(raw_path)
    if not path.is_absolute():
        path = project_dir / raw_path.lstrip("/")
    try:
        resolved = path.resolve()
        rel = resolved.relative_to(project_dir.resolve()).as_posix()
    except ValueError:
        return None
    if not resolved.exists() or not resolved.is_file():
        return None
    return make_static_url_for_context(ctx, rel, local_path=resolved)


def _static_url_for_task_result_path(
    *,
    task_result: dict | None,
    project_dir: Path,
    ctx: ProjectContext,
    username: str,
    project_name: str,
) -> str | None:
    if not isinstance(task_result, dict):
        return None
    for key in ("output_path", "pano_path"):
        image_url = _static_url_for_skill_output_path(
            output_path=str(task_result.get(key) or ""),
            project_dir=project_dir,
            ctx=ctx,
            username=username,
            project_name=project_name,
        )
        if image_url:
            return image_url
    return None


def _static_url_for_skill_slot_target(
    *,
    output_metadata: dict,
    project_dir: Path,
    ctx: ProjectContext,
) -> str | None:
    target = _parse_skill_output_push_target(output_metadata)
    if target is None:
        return None
    target_path = slot_target_path(project_dir, target)
    if not target_path.exists() or not target_path.is_file():
        return None
    rel = target_path.relative_to(project_dir).as_posix()
    return make_static_url_for_context(ctx, rel, local_path=target_path)


def _normalize_task_result_outputs(
    *,
    task_result: dict | None,
    output_metadata: dict,
    project_dir: Path,
    ctx: ProjectContext | None,
    username: str,
    project_name: str,
) -> list[SkillRunOutput]:
    if not isinstance(task_result, dict):
        return []
    raw_outputs = task_result.get("outputs")
    if not isinstance(raw_outputs, list):
        return []
    outputs: list[SkillRunOutput] = []
    for raw_output in raw_outputs:
        if not isinstance(raw_output, dict):
            continue
        item = {**output_metadata, **raw_output}
        output_path = str(item.get("output_path") or "").strip()
        if output_path and not item.get("image_url"):
            image_url = _static_url_for_skill_output_path(
                output_path=output_path,
                project_dir=project_dir,
                ctx=ctx,
                username=username,
                project_name=project_name,
            )
            if image_url:
                item["image_url"] = image_url
        outputs.append(SkillRunOutput(**item))
    return outputs


def _skill_output_path_for_job(
    project_dir: Path, task_type: str, job_id: str
) -> Path | None:
    out = output_path_for_job(project_dir, task_type, job_id)
    if out.exists():
        return out
    for suffix in (".webp", ".mp4", ".mov", ".webm"):
        candidate = out.with_suffix(suffix)
        if candidate.exists():
            return candidate
    return None


def _scene_id_from_scene_master_input(scene_master: ResolvedSkillInput | None) -> str:
    scene_master_slot = _slot_target_for_input(scene_master)
    scene_id = (
        scene_master_slot.get("scene_id")
        if isinstance(scene_master_slot, dict)
        else None
    )
    if scene_id:
        return str(scene_id)
    _raise_skill_error(
        422,
        code="skill_scene_master_missing_scene_id",
        category="validation",
        message="scene_master input must include slot_target.scene_id",
        user_action_hint="Connect a scene master node that belongs to a mainline scene.",
    )


def _scene_prompt_from_input(scene_input: ResolvedSkillInput | None) -> str:
    if scene_input is None:
        return ""
    return str(scene_input.text or _input_extra(scene_input, "content") or "").strip()


async def _run_set_selected_background_skill(
    *,
    project: str,
    project_dir: Path,
    ctx: ProjectContext,
    username: str,
    project_name: str,
    skill: SkillDefinition,
    grouped: dict[str, list[ResolvedSkillInput]],
    body: SkillRunRequest,
    user: dict,
    idempotency_request_hash: str,
    auto_commit: bool,
) -> SkillRunResponse:
    beat_input = _single_input(grouped, "beat_context")
    source = _single_input(grouped, "source_image")
    is_standalone_beat_context = _is_standalone_beat_context_input(beat_input)
    if is_standalone_beat_context:
        auto_commit = False
        episode = beat = None
    else:
        episode, beat = _episode_and_beat_from_input(beat_input)
    source_url = (source.image_url if source else "") or ""
    if not source_url:
        _raise_skill_error(
            422,
            code="skill_input_missing_field",
            category="validation",
            message="source_image must include image_url",
            user_action_hint="Connect an image source before running the skill.",
        )
    try:
        source_path = await _resolve_media_path(source_url, project_dir)
    except ValueError as exc:
        _raise_skill_error(
            422,
            code="skill_input_media_url_unsupported",
            category="validation",
            message=str(exc),
            user_action_hint="Use media stored in the current project.",
        )
    if not source_path.exists() or not source_path.is_file():
        _raise_skill_error(
            404,
            code="skill_input_media_missing",
            category="not_found",
            message="source image file not found",
            user_action_hint="Refresh the canvas or choose an existing image.",
        )

    committed = False
    if auto_commit:
        selected_path = copy_to_beat_selected_background(
            project_dir,
            int(episode or 0),
            int(beat or 0),
            source_path,
        )
        store = await make_sqlite_store_for_context(ctx)
        try:
            beats = await store.get_beats_as_dicts(int(episode))
            target = next(
                (
                    item
                    for item in beats
                    if int(item.get("beat_number") or 0) == int(beat)
                ),
                None,
            )
            if not target:
                _raise_skill_error(
                    404,
                    code="skill_beat_not_found",
                    category="not_found",
                    message=f"beat not found: ep{episode} beat{beat}",
                    user_action_hint="Reconnect a valid Beat Context node.",
                )
            scene_ref = dict(target.get("scene_ref") or {})
            scene_id = beat_scene_id(target)
            if scene_id:
                scene_ref["scene_id"] = scene_id
            scene_ref["render_anchor_id"] = "selected_background"
            scene_ref["render_anchor_source_id"] = "skill_source_image"
            scene_ref.pop("render_anchor_path", None)
            await store.update_beat_asset(
                episode_number=int(episode or 0),
                beat_number=int(beat or 0),
                scene_ref=scene_ref,
            )
            committed = True
        finally:
            close = getattr(store, "close", None)
            if close:
                await close()
        rel = selected_path.relative_to(project_dir).as_posix()
        image_url = make_static_url_for_context(ctx, rel, local_path=selected_path)
    else:
        rel = source_path.relative_to(project_dir).as_posix()
        image_url = make_static_url_for_context(ctx, rel, local_path=source_path)
    output = _skill_output_metadata(skill, grouped, auto_commit=auto_commit)
    output["image_url"] = image_url
    if not auto_commit:
        output["pushable"] = True
    if committed:
        output["pushable"] = False
        output["committed"] = True
        output["committed_slot_url"] = image_url
    run_id = f"freezone.set_selected_background:{_new_job_id()}"
    _write_skill_run_metadata(
        project_dir,
        run_id,
        {
            "run_id": run_id,
            "skill_id": skill.id,
            "status": "completed",
            "outputs": [output],
            "canvas_id": body.canvas_id,
            "skill_node_id": body.skill_node_id,
        },
    )
    response = SkillRunResponse(run_id=run_id, status="completed")
    _append_canvas_event(
        project_dir=project_dir,
        project_id=project,
        canvas_id=body.canvas_id,
        event_type="skill.run_completed",
        actor=_canvas_event_actor(user),
        payload={
            "skill_id": skill.id,
            "skill_node_id": body.skill_node_id,
            "run_id": run_id,
            "status": response.status,
            "output_count": 1,
        },
    )
    _persist_skill_run_idempotency_response(
        project_dir,
        skill.id,
        body,
        idempotency_request_hash,
        response,
    )
    return response


async def _run_set_director_combined_skill(
    *,
    project: str,
    project_dir: Path,
    ctx: ProjectContext,
    skill: SkillDefinition,
    grouped: dict[str, list[ResolvedSkillInput]],
    body: SkillRunRequest,
    user: dict,
    idempotency_request_hash: str,
    auto_commit: bool,
) -> SkillRunResponse:
    beat_input = _single_input(grouped, "beat_context")
    source = _single_input(grouped, "source_image")
    is_standalone_beat_context = _is_standalone_beat_context_input(beat_input)
    if is_standalone_beat_context:
        auto_commit = False
        episode = beat = None
    else:
        episode, beat = _episode_and_beat_from_input(beat_input)
    source_url = (source.image_url if source else "") or ""
    if not source_url:
        _raise_skill_error(
            422,
            code="skill_input_missing_field",
            category="validation",
            message="source_image must include image_url",
            user_action_hint="Connect an image source before running the skill, or use 3GS capture.",
        )
    try:
        source_path = await _resolve_media_path(source_url, project_dir)
    except ValueError as exc:
        _raise_skill_error(
            422,
            code="skill_input_media_url_unsupported",
            category="validation",
            message=str(exc),
            user_action_hint="Use media stored in the current project.",
        )
    if not source_path.exists() or not source_path.is_file():
        _raise_skill_error(
            404,
            code="skill_input_media_missing",
            category="not_found",
            message="source image file not found",
            user_action_hint="Refresh the canvas or choose an existing image.",
        )

    committed = False
    director_bundle: dict | None = None
    if auto_commit:
        target_path = PathResolver(str(project_dir), int(episode or 0)).director_render(
            int(beat or 0)
        )
        source_bundle = _director_control_bundle_from_input(source)
        if source_bundle:
            director_bundle = _copy_director_control_bundle_to_mainline(
                ctx=ctx,
                project_dir=project_dir,
                bundle=source_bundle,
                fallback_combined_path=source_path,
                target_dir=target_path.parent,
            )
        if not director_bundle:
            target_path.parent.mkdir(parents=True, exist_ok=True)
            if source_path.resolve() != target_path.resolve():
                shutil.copyfile(source_path, target_path)
        committed = True
        rel = target_path.relative_to(project_dir).as_posix()
        image_url = make_static_url_for_context(ctx, rel, local_path=target_path)
    else:
        rel = source_path.relative_to(project_dir).as_posix()
        image_url = make_static_url_for_context(ctx, rel, local_path=source_path)
        source_bundle = _director_control_bundle_from_input(source)
        if source_bundle:
            director_bundle = source_bundle

    output = _skill_output_metadata(skill, grouped, auto_commit=auto_commit)
    output["image_url"] = image_url
    output["label"] = skill.outputs[0].label
    if director_bundle:
        output["director_control_bundle"] = director_bundle
    if not is_standalone_beat_context:
        output["mainline_context"] = [
            {
                "kind": "director_combined",
                "episode": int(episode or 0),
                "beat": int(beat or 0),
                "role": "director_combined",
                "sourceUrl": image_url,
            }
        ]
    if committed:
        output["pushable"] = False
        output["committed"] = True
        output["committed_slot_url"] = image_url
    run_id = f"freezone.set_director_combined:{_new_job_id()}"
    _write_skill_run_metadata(
        project_dir,
        run_id,
        {
            "run_id": run_id,
            "skill_id": skill.id,
            "status": "completed",
            "outputs": [output],
            "canvas_id": body.canvas_id,
            "skill_node_id": body.skill_node_id,
        },
    )
    response = SkillRunResponse(run_id=run_id, status="completed")
    _append_canvas_event(
        project_dir=project_dir,
        project_id=project,
        canvas_id=body.canvas_id,
        event_type="skill.run_completed",
        actor=_canvas_event_actor(user),
        payload={
            "skill_id": skill.id,
            "skill_node_id": body.skill_node_id,
            "run_id": run_id,
            "status": response.status,
            "output_count": 1,
        },
    )
    _persist_skill_run_idempotency_response(
        project_dir,
        skill.id,
        body,
        idempotency_request_hash,
        response,
    )
    return response


def _parse_skill_output_push_target(output: dict) -> PushTarget | None:
    if output.get("pushable") is not True:
        return None
    if output.get("auto_commit") is not True:
        return None
    slot_target = output.get("slot_target")
    if not isinstance(slot_target, dict) or not slot_target.get("kind"):
        return None
    try:
        return PushRequest(source_url="skill-output", target=slot_target).target
    except Exception as exc:
        logger.warning("invalid skill output slot_target ignored: %s", exc)
        return None


async def _touch_canonical_slot_revision(
    ctx: ProjectContext,
    target: PushTarget,
) -> None:
    """Advance the owning entity revision after a canonical asset write.

    Canonical paths remain a PathResolver convention. The database timestamp
    is only the cache-busting revision used by lightweight asset summaries.
    Keeping this beside the shared Freezone slot writer prevents push and skill
    auto-commit paths from publishing new bytes under an unchanged URL.
    """

    if target.kind not in {"portrait", "prop_ref", *SCENE_ASSET_KINDS}:
        return
    async with sqlite_store_for_context_scope(ctx, load_graph_state=False) as store:
        if target.kind == "portrait":
            await store.touch_character_asset(target.character)
        elif target.kind == "prop_ref":
            await store.touch_prop_asset(target.prop_id)
        else:
            await store.touch_scene_asset(target.scene_id)


async def _copy_skill_output_to_slot(
    *,
    project_dir: Path,
    ctx: ProjectContext,
    source_path: Path,
    target: PushTarget,
) -> tuple[Path, str, Path | None, dict]:
    validate_source_for_slot(source_path, target)
    target_path = slot_target_path(project_dir, target)
    if target.kind == "scene_3gs_custom_scene":
        target_path = target_path.with_suffix(source_path.suffix.lower())
    target_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        same_file = source_path.resolve() == target_path.resolve()
    except OSError:
        same_file = False

    should_match_existing_size = (
        target_path.exists()
        and not same_file
        and target.kind in {"frame", "sketch", "director_render"}
        and source_path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
        and target_path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
    )
    backup = None if same_file else backup_slot_if_exists(target_path)
    if same_file:
        image_adaptation = {"adapted": False, "same_file": True}
    elif should_match_existing_size:
        image_adaptation = _copy_image_matching_existing_target(
            source_path, target_path
        )
    else:
        image_adaptation = {"adapted": False}
        shutil.copy2(source_path, target_path)
    sync_slot_after_write(project_dir, target, target_path)
    await _touch_canonical_slot_revision(ctx, target)
    rel = target_path.relative_to(project_dir).as_posix()
    return (
        target_path,
        make_static_url_for_context(ctx, rel, local_path=target_path),
        backup,
        image_adaptation,
    )


async def _finalize_skill_run_outputs(
    *,
    project: str,
    project_dir: Path,
    ctx: ProjectContext,
    metadata: dict,
    outputs: list[dict],
    user: dict,
) -> list[dict]:
    finalized: list[dict] = []
    changed = False
    for output in outputs:
        item = dict(output)
        target = _parse_skill_output_push_target(item)
        image_url = str(item.get("image_url") or "").strip()
        if target is not None and image_url:
            try:
                source_path = await _resolve_media_path(image_url, project_dir)
                if not source_path.exists() or not source_path.is_file():
                    raise FileNotFoundError(source_path)
                target_path, target_url, backup, image_adaptation = (
                    await _copy_skill_output_to_slot(
                        project_dir=project_dir,
                        ctx=ctx,
                        source_path=source_path,
                        target=target,
                    )
                )
                item["image_url"] = target_url
                item["pushable"] = False
                item["committed"] = True
                item["committed_slot_url"] = target_url
                item["target_path"] = target_path.as_posix()
                item["backup"] = str(backup) if backup else None
                item["image_adaptation"] = image_adaptation
                changed = True
                _append_canvas_event(
                    project_dir=project_dir,
                    project_id=project,
                    canvas_id=metadata.get("canvas_id"),
                    event_type="skill.output_committed",
                    actor=_canvas_event_actor(user),
                    payload={
                        "skill_id": metadata.get("skill_id"),
                        "skill_node_id": metadata.get("skill_node_id"),
                        "run_id": metadata.get("run_id"),
                        "role": item.get("role"),
                        "target": target.model_dump(mode="json"),
                        "target_url": target_url,
                    },
                )
            except Exception as exc:
                logger.exception("skill output auto-commit failed")
                _raise_skill_error(
                    500,
                    code="skill_output_auto_commit_failed",
                    category="runtime",
                    message=f"skill output auto-commit failed: {exc}",
                    retryable=True,
                    user_action_hint="Retry the skill run. If this repeats, inspect the canonical slot target.",
                )
        finalized.append(item)

    if outputs and (changed or metadata.get("status") != "completed"):
        metadata["status"] = "completed"
        metadata["outputs"] = finalized
        _write_skill_run_metadata(
            project_dir, str(metadata.get("run_id") or ""), metadata
        )
        _append_canvas_event(
            project_dir=project_dir,
            project_id=project,
            canvas_id=metadata.get("canvas_id"),
            event_type="skill.run_completed",
            actor=_canvas_event_actor(user),
            payload={
                "skill_id": metadata.get("skill_id"),
                "skill_node_id": metadata.get("skill_node_id"),
                "run_id": metadata.get("run_id"),
                "status": "completed",
                "output_count": len(finalized),
            },
        )
    return finalized


def _deterministic_frame_review(
    body: SkillRunRequest, grouped: dict[str, list[ResolvedSkillInput]]
) -> str:
    beat_input = _single_input(grouped, "beat_context")
    if _is_standalone_beat_context_input(beat_input):
        episode = beat = None
    else:
        episode, beat = _episode_and_beat_from_input(beat_input)
    frame = _single_input(grouped, "frame")
    frame_label = frame.node_id if frame else "frame"
    target_label = (
        "Canvas Beat Context"
        if episode is None or beat is None
        else f"Episode {episode}, Beat {beat}"
    )
    return (
        f"{target_label} frame review for {frame_label}: "
        "deterministic backend check completed. Verify composition, continuity, "
        "identity consistency, and whether visible details match the beat context."
    )


def _build_frame_review_prompt(
    body: SkillRunRequest, grouped: dict[str, list[ResolvedSkillInput]]
) -> str:
    beat_input = _single_input(grouped, "beat_context")
    if _is_standalone_beat_context_input(beat_input):
        episode = beat = None
    else:
        episode, beat = _episode_and_beat_from_input(beat_input)
    beat_context = (beat_input.beat_context if beat_input else None) or {}
    frame = _single_input(grouped, "frame")
    frame_details = {
        "node_id": frame.node_id if frame else "",
        "node_type": frame.node_type if frame else "",
        "image_url": frame.image_url if frame else "",
        "slot_target": frame.slot_target if frame else None,
        "candidate_origin": frame.candidate_origin if frame else None,
    }
    return "\n".join(
        [
            "Review this generated frame against the beat context.",
            "Return a concise production note covering composition, continuity, "
            "identity consistency, and mismatches.",
            f"Episode: {json.dumps(episode)}",
            f"Beat: {json.dumps(beat)}",
            f"Skill node: {body.skill_node_id}",
            f"Canvas: {body.canvas_id}",
            f"Beat context: {json.dumps(beat_context, ensure_ascii=False, sort_keys=True)}",
            f"Frame: {json.dumps(frame_details, ensure_ascii=False, sort_keys=True)}",
        ]
    )


async def _review_frame_text(
    body: SkillRunRequest, grouped: dict[str, list[ResolvedSkillInput]]
) -> str:
    reviewer = _agent_review_frame_reviewer
    if reviewer is None:
        return _deterministic_frame_review(body, grouped)

    prompt = _build_frame_review_prompt(body, grouped)
    try:
        review = reviewer(prompt)
        if hasattr(review, "__await__"):
            review = await review
    except Exception:
        logger.exception(
            "agent.review_frame reviewer failed; using deterministic fallback"
        )
        return _deterministic_frame_review(body, grouped)

    if isinstance(review, str) and review.strip():
        return review.strip()
    return _deterministic_frame_review(body, grouped)


@router.get("/freezone/skills", tags=[TAG_FREEZONE_SKILLS])
async def freezone_skills(user: dict = Depends(get_api_user)):
    return {
        "ok": True,
        "data": [skill.model_dump(mode="json") for skill in list_skills()],
    }


@router.post(
    "/freezone/agent-config/bundles:validate", tags=[TAG_FREEZONE_AGENT_CONFIG]
)
async def validate_freezone_agent_bundle(
    payload: Annotated[dict, Body()],
    user: dict = Depends(get_api_user),
):
    username = str(user.get("username") or "")
    try:
        result = validate_agent_bundle(payload.get("bundle") or {}, username=username)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "ok": True,
        "data": {key: value for key, value in result.items() if key != "bundle"},
    }


@router.post("/freezone/agent-config/bundles:install", tags=[TAG_FREEZONE_AGENT_CONFIG])
async def install_freezone_agent_bundle(
    payload: Annotated[dict, Body()],
    user: dict = Depends(get_api_user),
):
    username = str(user.get("username") or "")
    try:
        result = install_agent_bundle(
            username=username, payload=payload.get("bundle") or {}
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "data": result}


@router.post("/freezone/agent-config/bundles:export", tags=[TAG_FREEZONE_AGENT_CONFIG])
async def export_freezone_agent_bundle(
    payload: Annotated[dict, Body()],
    user: dict = Depends(get_api_user),
):
    username = str(user.get("username") or "")
    try:
        bundle = export_agent_bundle(
            username=username,
            skill_id=str(payload.get("skill_id") or ""),
            bundle_meta=payload.get("bundle") or {},
            include_recipes=payload.get("include_recipes", True) is not False,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "data": bundle}


@router.get("/freezone/agent-config/{kind}", tags=[TAG_FREEZONE_AGENT_CONFIG])
async def list_freezone_agent_config(kind: str, user: dict = Depends(get_api_user)):
    username = str(user.get("username") or "")
    try:
        items = list_user_agent_config_items(username, kind)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "data": items}


@router.get("/freezone/hermes-workflow-skills", tags=[TAG_FREEZONE_AGENT_CONFIG])
async def list_freezone_hermes_skills(user: dict = Depends(get_api_user)):
    username = str(user.get("username") or "")
    return {
        "ok": True,
        "data": list_freezone_hermes_workflow_skills(username),
    }


@router.post("/freezone/agent-config/{kind}", tags=[TAG_FREEZONE_AGENT_CONFIG])
async def save_freezone_agent_config_item(
    kind: str,
    payload: Annotated[dict, Body()],
    user: dict = Depends(get_api_user),
):
    username = str(user.get("username") or "")
    try:
        item = save_user_agent_config_item(
            username=username, kind=kind, payload=payload
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if kind == "skills":
        sync_freezone_hermes_workflow_skills(username)
        try:
            from novelvideo.chat.hermes_pool import pool as hermes_pool

            hermes_pool.mark_user_freezone_profiles_dirty(username)
        except Exception:
            logger.exception(
                "failed to mark Freezone Hermes worker dirty after skill save"
            )
    return {"ok": True, "data": item}


@router.delete(
    "/freezone/agent-config/{kind}/{item_id}", tags=[TAG_FREEZONE_AGENT_CONFIG]
)
async def delete_freezone_agent_config_item(
    kind: str,
    item_id: str,
    user: dict = Depends(get_api_user),
):
    username = str(user.get("username") or "")
    try:
        deleted = delete_user_agent_config_item(
            username=username, kind=kind, item_id=item_id
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "data": {"deleted": deleted}}


def _workflow_draft_api_data(
    draft: dict[str, Any], *, summary: bool = False
) -> dict[str, Any]:
    """Expose compact control state without echoing the full graph by default to tools."""
    if not summary:
        return dict(draft)
    from novelvideo.freezone.agent_workflows.drafts import public_workflow_draft

    result = public_workflow_draft(draft, compact_preview=summary)
    state = draft.get("status")
    result.update(
        status="workflow_draft_" + str(state),
        task_id=draft.get("task_id"),
        next_action={
            "ready": "review_and_confirm",
            "confirming": "wait_for_canvas_receipt",
            "submitted": "wait_for_canvas_receipt",
            "confirmed": "inspect_workflow_run",
        }.get(state, "inspect_draft"),
        message="草稿与画布确认状态；不代表媒体生成已完成。",
    )
    return result


def _validate_agent_generation_outline_draft(
    *,
    state_dir: Path,
    generation_session_id: str,
    project_id: str,
    canvas_id: str,
    draft: dict[str, Any],
) -> None:
    """Validate a draft that only plans the work and admits nothing yet.

    Without a manifest a draft may hold the outline, and may carry forward the
    results this session already stored. It can neither introduce operations
    nor introduce or alter generated results.
    """

    def reject(message: str) -> None:
        raise ValueError(f"invalid generation outline: {message}")

    if str(draft.get("project_id") or project_id).strip() != project_id:
        reject("draft belongs to another project")
    if str(draft.get("canvas_id") or canvas_id).strip() != canvas_id:
        reject("draft belongs to another canvas")
    if not isinstance(draft.get("outline"), dict):
        reject("outline must be an object")
    try:
        int(draft.get("expected_recipe_count") or 0)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "invalid generation outline: expected_recipe_count is invalid"
        ) from exc
    if draft.get("operations") not in (None, {}, {"recipes": {}}):
        reject("a draft without a manifest cannot carry operations")
    stored = read_agent_generation_session(
        project_dir=state_dir, generation_session_id=generation_session_id
    )
    stored_draft = stored["draft"] if stored is not None else {}
    if draft.get("skill") and draft["skill"] != stored_draft.get("skill"):
        reject("a draft without a manifest cannot change the generated Skill")
    if draft.get("recipes") and draft["recipes"] != stored_draft.get("recipes"):
        reject("a draft without a manifest cannot change generated Recipes")


def _validate_agent_generation_session_payload(
    *,
    state_dir: Path,
    generation_session_id: str,
    project_id: str,
    canvas_id: str,
    manifest: dict[str, Any],
    draft: dict[str, Any],
    available_recipe_ids: set[str],
) -> None:
    """Validate Skill Studio output against durable server-side admission state."""

    def reject(message: str) -> None:
        raise ValueError(f"invalid generation manifest: {message}")

    if not manifest and not draft.get("manifest"):
        _validate_agent_generation_outline_draft(
            state_dir=state_dir,
            generation_session_id=generation_session_id,
            project_id=project_id,
            canvas_id=canvas_id,
            draft=draft,
        )
        return
    if str(manifest.get("generation_session_id") or "").strip() != generation_session_id:
        reject("generation session identity mismatch")
    generation_attempt_id = str(manifest.get("generation_attempt_id") or "").strip()
    if not generation_attempt_id:
        reject("generation_attempt_id is required")

    artifact_mode = str(manifest.get("artifact_mode") or "").strip()
    if artifact_mode not in {"skill_only", "recipe_only", "skill_and_recipes"}:
        reject("artifact_mode is unsupported")
    skill_manifest = manifest.get("skill")
    if not isinstance(skill_manifest, dict):
        reject("skill must be an object")
    skill_generate = skill_manifest.get("generate") is True
    skill_id = str(skill_manifest.get("id") or "").strip()
    if skill_generate and not skill_id:
        reject("generated Skill id is required")
    expected_skill_generate = artifact_mode in {"skill_only", "skill_and_recipes"}
    if skill_generate != expected_skill_generate:
        reject("artifact_mode does not match Skill generation")

    recipe_entries = manifest.get("recipes")
    if not isinstance(recipe_entries, list):
        reject("recipes must be an array")
    generated_recipes: dict[int, str] = {}
    reused_recipe_ids: set[str] = set()
    seen_recipe_ids: set[str] = set()
    for entry in recipe_entries:
        if not isinstance(entry, dict):
            reject("every Recipe entry must be an object")
        recipe_id = str(entry.get("id") or "").strip()
        if not recipe_id or recipe_id in seen_recipe_ids:
            reject("Recipe ids must be non-empty and unique")
        seen_recipe_ids.add(recipe_id)
        generates = entry.get("generate") is True
        reuses = entry.get("reuse") is True
        if generates == reuses:
            reject(f"Recipe {recipe_id} must declare exactly one of generate or reuse")
        if reuses:
            if recipe_id not in available_recipe_ids:
                reject(f"reused Recipe is unavailable: {recipe_id}")
            reused_recipe_ids.add(recipe_id)
            continue
        try:
            output_index = int(entry.get("output_index"))
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"invalid generation manifest: Recipe {recipe_id} output_index is invalid"
            ) from exc
        if output_index < 0 or output_index in generated_recipes:
            reject("generated Recipe output indexes must be unique non-negative integers")
        if str(entry.get("generation_attempt_id") or "").strip() != generation_attempt_id:
            reject(f"generated Recipe {recipe_id} uses another generation attempt")
        generated_recipes[output_index] = recipe_id

    if set(generated_recipes) != set(range(len(generated_recipes))):
        reject("generated Recipe output indexes must be contiguous from zero")
    if artifact_mode == "skill_only" and generated_recipes:
        reject("skill_only cannot generate Recipes")
    if artifact_mode == "recipe_only" and not generated_recipes:
        reject("recipe_only must generate at least one Recipe")
    if artifact_mode == "skill_and_recipes" and not generated_recipes:
        reject("skill_and_recipes must generate at least one Recipe")

    if draft.get("manifest") != manifest:
        reject("draft manifest does not match the submitted manifest")
    if str(draft.get("project_id") or project_id).strip() != project_id:
        reject("draft belongs to another project")
    if str(draft.get("canvas_id") or canvas_id).strip() != canvas_id:
        reject("draft belongs to another canvas")
    try:
        expected_recipe_count = int(draft.get("expected_recipe_count") or 0)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "invalid generation manifest: expected_recipe_count is invalid"
        ) from exc
    if expected_recipe_count != len(generated_recipes):
        reject("expected Recipe count does not match generated Recipe manifest")

    outline = draft.get("outline")
    if generated_recipes or reused_recipe_ids:
        if not isinstance(outline, dict):
            reject("Recipe generation and reuse require an outline")
        stages = outline.get("stages")
        if not isinstance(stages, list):
            reject("outline stages must be an array")
        outline_generated: set[str] = set()
        outline_reused: set[str] = set()
        for stage in stages:
            if not isinstance(stage, dict):
                reject("every outline stage must be an object")
            recipe_id = str(stage.get("recipe_id") or stage.get("id") or "").strip()
            if not recipe_id:
                reject("every outline stage must identify a Recipe")
            if str(stage.get("reuse") or "").strip().lower() == "existing":
                outline_reused.add(recipe_id)
            else:
                outline_generated.add(recipe_id)
        if outline_generated != set(generated_recipes.values()):
            reject("outline generated Recipes do not match the manifest")
        if outline_reused != reused_recipe_ids:
            reject("outline reused Recipes do not match the manifest")
        try:
            outline_expected = int(outline.get("expected_recipe_count") or 0)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "invalid generation manifest: outline expected_recipe_count is invalid"
            ) from exc
        if outline_expected != len(generated_recipes):
            reject("outline Recipe count does not match the manifest")

    operations = draft.get("operations")
    if not isinstance(operations, dict):
        reject("draft operations must be an object")
    recipe_operations = operations.get("recipes")
    if not isinstance(recipe_operations, dict):
        reject("draft Recipe operations must be an object")
    normalized_recipe_operations: dict[int, dict[str, Any]] = {}
    for raw_index, snapshot in recipe_operations.items():
        try:
            index = int(raw_index)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "invalid generation manifest: Recipe operation index is invalid"
            ) from exc
        if index in normalized_recipe_operations or not isinstance(snapshot, dict):
            reject("Recipe operation indexes must be unique objects")
        normalized_recipe_operations[index] = snapshot
    if set(normalized_recipe_operations) != set(generated_recipes):
        reject("Recipe operation count does not match generated Recipe manifest")

    admitted = {
        operation["operation_id"]: operation
        for operation in list_agent_product_operations_for_session(
            project_dir=state_dir,
            generation_session_id=generation_session_id,
        )
    }
    used_operation_ids: set[str] = set()

    def canonical_operation(
        snapshot: Any, *, product_kind: str, artifact_id: str, recipe_index: int | None
    ) -> None:
        if not isinstance(snapshot, dict):
            reject(f"{product_kind} operation is required")
        operation_id = str(snapshot.get("operation_id") or "").strip()
        operation = admitted.get(operation_id)
        if operation is None or operation_id in used_operation_ids:
            reject(f"{product_kind} operation is unavailable or reused")
        used_operation_ids.add(operation_id)
        if operation.get("project_id") != project_id:
            reject(f"{product_kind} operation belongs to another project")
        if operation.get("canvas_id") != canvas_id:
            reject(f"{product_kind} operation belongs to another canvas")
        if operation.get("product_kind") != product_kind:
            reject(f"operation kind does not match {product_kind}")
        if str(operation.get("artifact_id") or "").strip() != artifact_id:
            reject(f"{product_kind} operation artifact does not match the manifest")
        metadata = operation.get("metadata")
        if not isinstance(metadata, dict) or metadata.get("manifest") != manifest:
            reject(f"{product_kind} operation was admitted for another manifest")
        if recipe_index is not None and metadata.get("recipe_index") != recipe_index:
            reject("Recipe operation index does not match the manifest")

    skill_operation = operations.get("skill")
    if skill_generate:
        canonical_operation(
            skill_operation,
            product_kind="workflow_generate",
            artifact_id=skill_id,
            recipe_index=None,
        )
    elif skill_operation is not None and skill_operation != {}:
        reject("manifest does not admit a Skill operation")
    for index, recipe_id in generated_recipes.items():
        canonical_operation(
            normalized_recipe_operations[index],
            product_kind="recipe_generate",
            artifact_id=recipe_id,
            recipe_index=index,
        )

    submitted_skill = draft.get("skill")
    if isinstance(submitted_skill, dict) and submitted_skill:
        if not skill_generate or str(submitted_skill.get("id") or "").strip() != skill_id:
            reject("submitted Skill does not match the generated Skill manifest")
    submitted_recipes = draft.get("recipes")
    if not isinstance(submitted_recipes, dict):
        reject("submitted Recipes must be an object")
    for raw_index, recipe in submitted_recipes.items():
        try:
            index = int(raw_index)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "invalid generation manifest: submitted Recipe index is invalid"
            ) from exc
        expected_id = generated_recipes.get(index)
        if (
            expected_id is None
            or not isinstance(recipe, dict)
            or str(recipe.get("id") or "").strip() != expected_id
        ):
            reject("submitted Recipe does not match the generated Recipe manifest")


async def _record_recipe_compile_product_evidence(
    *,
    body: FreezoneRecipeCompileRequest,
    compiled: RecipeCompileResult,
    user: dict,
    deliver_text: bool = False,
) -> None:
    """Settle Recipe-product evidence from the compiler's trusted return value."""
    operation_id = str(body.product_operation_id or "").strip()
    project_id = str(body.project_id or "").strip()
    if not operation_id and not project_id:
        return
    if not operation_id or not project_id:
        raise HTTPException(
            400,
            "project_id and product_operation_id must be supplied together",
        )
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project_id, user)
    )
    state_dir = _canvas_state_project_dir(ctx, project_dir)
    operation = await asyncio.to_thread(
        read_agent_product_operation,
        project_dir=state_dir,
        operation_id=operation_id,
    )
    if operation is None:
        raise HTTPException(404, "Recipe result operation not found")
    if operation.get("product_kind") != "recipe_result":
        raise HTTPException(409, "operation is not a Recipe result")
    admitted_recipe_id = str((operation.get("metadata") or {}).get("recipe_id") or "")
    if admitted_recipe_id and admitted_recipe_id not in set(compiled.recipe_ids):
        raise HTTPException(409, "Recipe compilation does not match admitted operation")
    if operation.get("status") == "delivered":
        await _reconcile_recipe_delivery(ctx=ctx, operation=operation)
        return
    # A concurrent request (e.g. a timed-out earlier compile) may have failed
    # this attempt while we compiled. Returning the prompt would send the
    # runner on to a media submission that can only 409.
    _raise_if_recipe_attempt_ended(operation)
    try:
        if (
            compiled.mode == "model"
            and str(compiled.model_call_id or "").strip()
            and compiled.executed_at
        ):
            await asyncio.to_thread(
                bind_agent_product_model_execution,
                project_dir=state_dir,
                operation_id=operation_id,
                model_call_id=compiled.model_call_id,
                executed_at=compiled.executed_at,
                source="server_recipe_compiler",
                compile_mode="model",
                compiled_prompt="" if deliver_text else compiled.prompt,
            )
            if deliver_text:
                # Synchronous text generation has no separate media task. Persist
                # the actual server-produced text in the operation's immutable
                # result receipt, rather than waiting for a nonexistent task key.
                # finish_agent_product_operation atomically stores this receipt and
                # transitions to delivered; reconcile even if the worker timed out.
                if body.node_kind != "text" or not compiled.prompt.strip():
                    raise ValueError("text delivery requires a non-empty text result")
                operation = await asyncio.to_thread(
                    finish_agent_product_operation,
                    project_dir=state_dir,
                    operation_id=operation_id,
                    outcome="delivered",
                    expected_task_id=str(operation.get("task_id") or ""),
                    result_ref={
                        "kind": "recipe_text_result",
                        "id": operation_id,
                        "content": compiled.prompt,
                    },
                )
                await _reconcile_recipe_delivery(ctx=ctx, operation=operation)
            return
        if compiled.prompt.strip() and compiled.mode in {
            "timeout_fallback",
            "memory_cache",
            "persistent_cache",
            "deterministic",
        }:
            # Recipe use is billable regardless of compilation mode. Persist the
            # usable prompt as server-owned delivery evidence, not fake model evidence.
            operation = await asyncio.to_thread(
                finish_agent_product_operation,
                project_dir=state_dir,
                operation_id=operation_id,
                outcome="delivered",
                expected_task_id=str(operation.get("task_id") or ""),
                result_ref={
                    "kind": "recipe_compile_result",
                    "id": operation_id,
                    "reason": compiled.mode,
                    "content": compiled.prompt,
                },
                server_recipe_compile=True,
            )
            await _reconcile_recipe_delivery(ctx=ctx, operation=operation)
            return
        await asyncio.to_thread(
            finish_agent_product_operation,
            project_dir=state_dir,
            operation_id=operation_id,
            outcome="failed",
            expected_task_id=str(operation.get("task_id") or ""),
        )
    except ValueError:
        # The terminal check above and these writes are separate steps; an
        # attempt settled in between surfaces as ended, not a 500/503.
        await _raise_if_recipe_attempt_ended_now(state_dir, operation_id)
        raise


async def _require_recipe_compile_product_admission(
    *,
    body: FreezoneRecipeCompileRequest,
    user: dict,
    allow_compile_replay: bool = False,
) -> RecipeCompileResult | None:
    """Require metered Recipe admission for every compilation strategy.

    With ``allow_compile_replay`` an operation that already holds its server
    compilation (a cache/deterministic receipt, or a model compilation awaiting
    media delivery) returns that result instead of compiling again, so a media
    retry of the same attempt reuses the same prompt and charge (issue #681).
    """
    operation_id = str(body.product_operation_id or "").strip()
    project_id = str(body.project_id or "").strip()
    if bool(operation_id) != bool(project_id):
        raise HTTPException(
            400,
            "project_id and product_operation_id must be supplied together",
        )
    metered = not isinstance(get_usage_meter(), NoOpUsageMeter)
    if not metered and not (allow_compile_replay and operation_id):
        return None
    if not operation_id:
        raise HTTPException(
            400,
            "product_operation_id is required for metered Recipe compilation",
        )
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project_id, user)
    )
    state_dir = _canvas_state_project_dir(ctx, project_dir)
    try:
        operation = await asyncio.to_thread(
            read_agent_product_operation,
            project_dir=state_dir,
            operation_id=operation_id,
        )
    except ValueError as exc:
        if not metered:
            return None
        raise HTTPException(400, str(exc)) from exc
    if operation is None or operation.get("product_kind") != "recipe_result":
        if not metered:
            return None
        raise HTTPException(409, "Recipe result operation is unavailable")
    admitted_recipe_id = str((operation.get("metadata") or {}).get("recipe_id") or "")
    if admitted_recipe_id and admitted_recipe_id != body.recipe_id:
        raise HTTPException(409, "Recipe compilation does not match admitted operation")
    if allow_compile_replay:
        replayed = await _replayed_recipe_compilation(
            body=body, operation=operation, state_dir=state_dir
        )
        if replayed is not None:
            # The saved prompt is read after the status above; never replay an
            # attempt that was settled failed/cancelled in between.
            await _raise_if_recipe_attempt_ended_now(state_dir, operation_id)
            return replayed
        if not metered:
            return None
    _raise_if_recipe_attempt_ended(operation)
    if operation.get("status") not in {"reserved", "running", "accepted", "submitted"}:
        raise HTTPException(409, "Recipe result operation is not admitted")
    return None


async def _replayed_recipe_compilation(
    *,
    body: FreezoneRecipeCompileRequest,
    operation: dict[str, Any],
    state_dir: Path,
) -> RecipeCompileResult | None:
    operation_id = str(operation.get("operation_id") or "")
    receipt = operation.get("result_ref")
    receipt = receipt if isinstance(receipt, dict) else {}
    if operation.get("status") == "delivered" and is_recipe_compile_receipt(
        "recipe_result", operation_id, receipt
    ):
        prompt, mode = str(receipt["content"]), str(receipt["reason"])
    elif operation.get("status") in {"reserved", "running", "accepted", "submitted"}:
        prompt = await asyncio.to_thread(
            read_recipe_model_prompt, project_dir=state_dir, operation_id=operation_id
        )
        mode = "model"
        if not prompt.strip():
            return None
    else:
        return None
    recipe_ids = [body.recipe_id, *(item.id for item in body.recipe_pipeline)]
    return RecipeCompileResult(
        prompt=prompt,
        mode=mode,
        recipe_ids=tuple(dict.fromkeys(item for item in recipe_ids if item)),
    )


async def _fail_recipe_product_operation(
    *, body: FreezoneRecipeCompileRequest, user: dict
) -> None:
    operation_id = str(body.product_operation_id or "").strip()
    project_id = str(body.project_id or "").strip()
    if not operation_id or not project_id:
        return
    try:
        ctx, _username, _project_name, project_dir, _output_dir = (
            await _resolve_freezone_project(project_id, user)
        )
        state_dir = _canvas_state_project_dir(ctx, project_dir)
        operation = await asyncio.to_thread(
            read_agent_product_operation,
            project_dir=state_dir,
            operation_id=operation_id,
        )
        if operation is None or operation.get("status") in {
            "delivered",
            "failed",
            "cancelled",
        }:
            return
        await asyncio.to_thread(
            finish_agent_product_operation,
            project_dir=state_dir,
            operation_id=operation_id,
            outcome="failed",
            expected_task_id=str(operation.get("task_id") or ""),
        )
    except Exception:
        logger.warning(
            "could not fail Recipe product operation %s",
            operation_id,
            exc_info=True,
        )


@router.post(
    "/freezone/recipes/compile",
    response_model=FreezoneRecipeCompileResponse,
    tags=[TAG_FREEZONE_AGENT_CONFIG],
)
async def compile_freezone_recipe(
    body: FreezoneRecipeCompileRequest,
    user: dict = Depends(get_api_user),
):
    """Compile an effective user Recipe without returning its internal definition."""
    username = str(user.get("username") or "")
    replayed = await _require_recipe_compile_product_admission(
        body=body, user=user, allow_compile_replay=True
    )
    if replayed is not None:
        return _recipe_compile_response(replayed)
    try:
        compiled = await compile_recipe_prompt_result(
            **_recipe_compile_args(body, username)
        )
        await _record_recipe_compile_product_evidence(
            body=body,
            compiled=compiled,
            user=user,
        )
    except RecipeRuntimeError as exc:
        await _fail_recipe_product_operation(body=body, user=user)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        await _fail_recipe_product_operation(body=body, user=user)
        logger.exception("freezone Recipe compilation failed")
        raise HTTPException(
            status_code=503, detail="Recipe compilation failed"
        ) from exc
    return _recipe_compile_response(compiled)


def _recipe_compile_response(compiled: RecipeCompileResult) -> dict[str, Any]:
    return {
        "ok": True,
        "data": {
            "prompt": compiled.prompt,
            "compile_mode": compiled.mode,
            "recipe_ids": list(compiled.recipe_ids),
        },
    }


def _recipe_compile_args(
    body: FreezoneRecipeCompileRequest,
    username: str,
) -> dict[str, Any]:
    return {
        "username": username,
        "recipe_id": body.recipe_id,
        "recipe_version": body.recipe_version,
        "recipe_pipeline": [item.model_dump() for item in body.recipe_pipeline],
        "skill_id": body.skill_id,
        "skill_version": body.skill_version,
        "confirmed_inputs": body.confirmed_inputs,
        "node_kind": body.node_kind,
        "node_prompt": body.node_prompt,
        "user_goal": body.user_goal,
        "upstream_text": body.upstream_text,
        "reference_media": [item.model_dump() for item in body.reference_media],
        "prompt_strategy": body.prompt_strategy,
    }


@router.post(
    "/freezone/recipes/compile-batch",
    response_model=FreezoneRecipeCompileBatchResponse,
    tags=[TAG_FREEZONE_AGENT_CONFIG],
)
async def compile_freezone_recipe_batch(
    body: FreezoneRecipeCompileBatchRequest,
    user: dict = Depends(get_api_user),
):
    """Compile several independent node prompts without one failure cancelling the batch."""
    username = str(user.get("username") or "")
    replays: dict[int, RecipeCompileResult] = {}
    # An ended attempt only stops its own node; the other items still compile.
    ended: dict[int, str] = {}
    for index, item in enumerate(body.items):
        try:
            replayed = await _require_recipe_compile_product_admission(
                body=item, user=user, allow_compile_replay=True
            )
        except HTTPException as exc:
            if not _is_recipe_attempt_ended(exc):
                raise
            ended[index] = str(exc.detail)
            continue
        if replayed is not None:
            replays[index] = replayed
    pending_compiles = [
        _recipe_compile_args(item, username)
        for index, item in enumerate(body.items)
        if index not in replays and index not in ended
    ]
    compiled_outcomes = iter(
        await compile_recipe_prompt_batch(pending_compiles) if pending_compiles else []
    )
    items: list[dict[str, Any]] = []
    for index, request in enumerate(body.items):
        if index in ended:
            items.append(
                {"request_id": request.request_id, "ok": False, "error": ended[index]}
            )
            continue
        if index in replays:
            items.append(
                {"request_id": request.request_id, **_recipe_compile_response(replays[index])}
            )
            continue
        outcome = next(compiled_outcomes)
        if isinstance(outcome, RecipeRuntimeError):
            await _fail_recipe_product_operation(body=request, user=user)
            items.append(
                {
                    "request_id": request.request_id,
                    "ok": False,
                    "error": str(outcome),
                }
            )
            continue
        if isinstance(outcome, Exception):
            await _fail_recipe_product_operation(body=request, user=user)
            logger.error(
                "freezone Recipe batch item failed request_id=%s",
                request.request_id,
                exc_info=(type(outcome), outcome, outcome.__traceback__),
            )
            items.append(
                {
                    "request_id": request.request_id,
                    "ok": False,
                    "error": "Recipe compilation failed",
                    "retryable": True,
                }
            )
            continue
        try:
            await _record_recipe_compile_product_evidence(
                body=request,
                compiled=outcome,
                user=user,
            )
        except HTTPException as exc:
            if not _is_recipe_attempt_ended(exc):
                raise
            items.append(
                {"request_id": request.request_id, "ok": False, "error": str(exc.detail)}
            )
            continue
        items.append(
            {
                "request_id": request.request_id,
                "ok": True,
                "data": {
                    "prompt": outcome.prompt,
                    "compile_mode": outcome.mode,
                    "recipe_ids": list(outcome.recipe_ids),
                },
            }
        )
    return {"ok": True, "data": {"items": items}}


@router.post(
    "/freezone/recipes/generate-text",
    response_model=FreezoneRecipeTextGenerateResponse,
    tags=[TAG_FREEZONE_AGENT_CONFIG],
)
async def generate_freezone_recipe_text(
    body: FreezoneRecipeCompileRequest,
    user: dict = Depends(get_api_user),
):
    """Compile and execute one catalog-backed text node."""
    username = str(user.get("username") or "")
    await _require_recipe_compile_product_admission(body=body, user=user)
    started_at = time.monotonic()
    phase = "text_generation"
    try:
        content = await generate_recipe_text(
            username=username,
            recipe_id=body.recipe_id,
            recipe_version=body.recipe_version,
            recipe_pipeline=[item.model_dump() for item in body.recipe_pipeline],
            skill_id=body.skill_id,
            skill_version=body.skill_version,
            confirmed_inputs=body.confirmed_inputs,
            node_kind=body.node_kind,
            node_prompt=body.node_prompt,
            user_goal=body.user_goal,
            upstream_text=body.upstream_text,
            reference_media=[item.model_dump() for item in body.reference_media],
        )
        phase = "text_delivery"
        started_at = time.monotonic()
        await _record_recipe_compile_product_evidence(
            body=body,
            compiled=RecipeCompileResult(
                prompt=content,
                mode="model",
                recipe_ids=(body.recipe_id,),
                model_call_id=f"recipe-text-writer:{uuid.uuid4().hex}",
                executed_at=time.time(),
            ),
            user=user,
            deliver_text=True,
        )
    except RecipeRuntimeError as exc:
        await _fail_recipe_product_operation(body=body, user=user)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        elapsed_ms = max(0, int((time.monotonic() - started_at) * 1000))
        await _fail_recipe_product_operation(body=body, user=user)
        if _is_recipe_text_generation_timeout(exc):
            logger.warning(
                "freezone Recipe text request timed out phase=%s elapsed_ms=%s recipe_id=%s",
                phase,
                elapsed_ms,
                body.recipe_id,
                extra={"phase": phase, "elapsed_ms": elapsed_ms, "recipe_id": body.recipe_id},
            )
            elapsed_seconds = math.ceil(elapsed_ms / 1000)
            detail = (
                f"Recipe 文本生成超时：等待文本生成结果已耗时 {elapsed_seconds} 秒。"
                "本轮未继续执行下游节点。"
                if phase == "text_generation"
                else f"Recipe 文本交付确认超时：已耗时 {elapsed_seconds} 秒，请检查任务状态。"
            )
            raise HTTPException(
                status_code=504,
                detail=detail,
            ) from exc
        logger.exception("freezone Recipe text generation failed")
        raise HTTPException(
            status_code=503, detail="Recipe text generation failed"
        ) from exc
    return {"ok": True, "data": {"content": content}}


def _is_recipe_text_generation_timeout(exc: BaseException) -> bool:
    """Recognize timeout wrappers without exposing provider internals to clients."""

    current: BaseException | None = exc
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, TimeoutError):
            return True
        class_name = type(current).__name__.lower()
        message = str(current).strip().lower()
        if "timeout" in class_name or "timed out" in message or "timeout" in message:
            return True
        cause = current.__cause__
        current = cause if cause is not None else current.__context__
    return False


# ============================================================
# 图片处理：上传
# ============================================================

REFERENCE_FILE_MAX_BYTES = 100 * 1024 * 1024
_UPLOAD_READ_CHUNK_BYTES = 1024 * 1024


async def _read_upload_contents(
    file: UploadFile,
    *,
    max_bytes: int | None = None,
) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while chunk := await file.read(_UPLOAD_READ_CHUNK_BYTES):
        total += len(chunk)
        if max_bytes is not None and total > max_bytes:
            raise HTTPException(413, "reference file must be 100 MB or smaller")
        chunks.append(chunk)
    return b"".join(chunks)


def _persist_freezone_upload(target: Path, contents: bytes) -> None:
    """Write one upload to a staging file and atomically publish it."""

    target.parent.mkdir(parents=True, exist_ok=True)
    staged_path = create_staged_upload_file(
        target.parent,
        prefix=".upload-",
        suffix=".tmp",
        destination=target,
    )
    try:
        staged_path.write_bytes(contents)
        staged_path.replace(target)
    finally:
        staged_path.unlink(missing_ok=True)


@router.post("/projects/{project}/freezone/upload-address", tags=[TAG_FREEZONE_MEDIA])
async def freezone_upload_address(
    project: str, user: dict = Depends(require_project_scope("projects:write"))
):
    ctx, *_ = await _resolve_freezone_project(project, user)
    origin = public_origin()
    if origin is None:
        return {
            "ok": False,
            "error": "Upload address unavailable",
            "data": {"code": "upload_address_unavailable"},
        }
    try:
        keys = await run_in_threadpool(upload_tickets.server_keys)
    except TaskEnvelopeSigningConfigError:
        logger.warning("upload address unavailable: server signing keyring is missing or invalid")
        return {
            "ok": False,
            "error": (
                "Upload address unavailable: the server signing keyring is missing or "
                "invalid; ask the server operator to fix the signing configuration"
            ),
            "data": {"code": "upload_address_unavailable"},
        }
    # Bind the ticket to the id of the credential that asked for it, so the upload can
    # re-check that credential. Only ids go in: the ticket travels in a URL.
    if user.get("credential_kind") == "agent_session":
        credential_kind = upload_tickets.AGENT_SESSION
        credential_id = user.get("agent_session_id")
        if not isinstance(credential_id, str) or not credential_id:
            logger.error("upload address unavailable: agent session carries no session id")
            return {
                "ok": False,
                "error": (
                    "Upload address unavailable: the authentication adapter reported no id "
                    "for this agent session, which points to a server version mismatch; ask "
                    "the server operator to upgrade the server components together"
                ),
                "data": {"code": "upload_address_unavailable"},
            }
    else:
        credential_kind = upload_tickets.SESSION
        credential_id = user.get("session_id")
        if not isinstance(credential_id, str) or not credential_id:
            credential_id = None
    ticket = upload_tickets.issue(
        keys[0], project, ctx.requester_user_id, ctx.requester_username, int(time.time()),
        credential_kind=credential_kind, credential_id=credential_id,
    )
    path = f"/api/v1/projects/{quote(project, safe='')}/freezone/upload"
    return {
        "ok": True,
        "data": {
            "upload_url": f"{origin}{path}?upload_ticket={ticket}",
            "expires_in_seconds": upload_tickets.TTL,
            "method": "POST",
            "file_field": "file",
            "max_bytes": MAX_PROJECT_UPLOAD_BYTES,
            "allowed_suffixes": sorted(upload_tickets.ALLOWED_SUFFIXES),
        },
    }


async def _get_freezone_upload_user(project: str, request: Request) -> dict:
    ticket = request.query_params.get("upload_ticket")
    if ticket is None:
        return await get_api_user(request)
    invalid = HTTPException(
        status_code=401,
        detail={
            "code": "upload_ticket_invalid",
            "message": (
                "upload ticket is invalid or expired for this project; "
                "request a new upload address"
            ),
        },
    )
    record = await get_project_registry().get_project(project)
    if record is None or record.status != "active" or not is_record_home_node(record):
        raise invalid
    try:
        keys = await run_in_threadpool(upload_tickets.server_keys)
    except TaskEnvelopeSigningConfigError:
        raise invalid from None
    identity = upload_tickets.verify(keys, project, ticket, int(time.time()))
    if identity is None:
        raise invalid
    await _check_upload_ticket_minter(identity)
    return {
        "id": identity.user_id,
        "user_id": identity.user_id,
        "username": identity.username,
        "credential_kind": "upload_ticket",
    }


async def _check_upload_ticket_minter(identity: upload_tickets.TicketIdentity) -> None:
    """Refuse a ticket whose minting credential or user is no longer valid."""

    def refused(message: str) -> HTTPException:
        return HTTPException(
            status_code=401, detail={"code": "upload_ticket_invalid", "message": message}
        )

    by_agent_session = identity.credential_kind == upload_tickets.AGENT_SESSION
    if by_agent_session:
        method = "check_agent_session"
        arguments = {"agent_session_id": identity.credential_id}
    else:
        method = "check_session"
        arguments = {"session_id": identity.credential_id, "user_id": identity.user_id}
    try:
        adapter = get_auth_session_port() if by_agent_session else get_auth_port()
        check = getattr(adapter, method, None)
    except PortNotRegistered:
        check = None
    if not callable(check):
        # Fail closed: an adapter that cannot re-check the credential must not pass it.
        logger.error("upload ticket refused: authentication adapter has no %s()", method)
        raise refused(
            "upload ticket cannot be checked because the installed authentication adapter "
            f"does not provide {method}(), which points to a server version mismatch; ask "
            "the server operator to upgrade the server components together"
        )
    try:
        await check(**arguments)
    except AuthError as exc:
        if (
            exc.reason == AuthFailureReason.USER_SUSPENDED
            or exc.detail == _EFFECTIVE_ACCESS_DENIED
        ):
            why = (
                "the account that created it is disabled or no longer has access; "
                "ask an administrator"
            )
        elif exc.reason == AuthFailureReason.EXPIRED:
            why = "the session that created it has expired; request a new upload address"
        else:
            why = (
                "the session that created it was revoked or no longer exists; "
                "request a new upload address"
            )
        raise refused(f"upload ticket is no longer valid because {why}") from None
    except Exception:
        logger.exception("upload ticket check failed in %s()", method)
        raise HTTPException(
            status_code=503, detail="Authentication service unavailable"
        ) from None


async def _save_freezone_upload(
    project: str,
    file: UploadFile,
    user: dict,
    *,
    max_bytes: int | None = None,
) -> dict[str, Any]:
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    target_dir = uploads_dir(project_dir)
    filename = safe_upload_filename(file.filename)
    target = target_dir / filename
    contents = await _read_upload_contents(file, max_bytes=max_bytes)
    await run_asset_upload_operation(_persist_freezone_upload, target, contents)
    rel = target.relative_to(project_dir).as_posix()
    return {
        "ok": True,
        "data": {
            "url": (make_static_url_for_context(ctx, rel, local_path=target)),
            "filename": filename,
            "size": len(contents),
        },
    }


@router.post("/projects/{project}/freezone/upload", tags=[TAG_FREEZONE_MEDIA])
async def freezone_upload(
    project: str,
    file: Annotated[UploadFile, File()],
    user: dict = Depends(_get_freezone_upload_user),
):
    """把外部资源上传保存到 `freezone/_uploads/`。"""
    if (
        user.get("credential_kind") == "upload_ticket"
        and Path(file.filename or "").suffix.lower() not in upload_tickets.ALLOWED_SUFFIXES
    ):
        allowed_suffixes = sorted(upload_tickets.ALLOWED_SUFFIXES)
        raise HTTPException(
            status_code=415,
            detail={
                "code": "upload_type_not_allowed",
                "message": f"Accepted file suffixes are {', '.join(allowed_suffixes)}.",
                "allowed_suffixes": allowed_suffixes,
            },
        )
    return await _save_freezone_upload(project, file, user)


@router.post("/projects/{project}/freezone/reference-file-upload", tags=[TAG_FREEZONE_MEDIA])
async def freezone_reference_file_upload(
    project: str,
    file: Annotated[UploadFile, File()],
    user: dict = Depends(get_api_user),
):
    """保存视频模型参考文件，并限制为不超过 100 MB。"""
    return await _save_freezone_upload(
        project,
        file,
        user,
        max_bytes=REFERENCE_FILE_MAX_BYTES,
    )


_ASSET_COPY_CONCURRENCY = 4


@router.post("/projects/{project}/freezone/assets/copy", tags=[TAG_FREEZONE_MEDIA])
async def freezone_copy_assets_from_project(
    project: str,
    body: FreezoneAssetCopyRequest,
    user: dict = Depends(get_api_user),
):
    """跨项目粘贴：把源项目的素材拷进本项目的 `freezone/_uploads/`。

    前端只报「这些 URL 要拷到当前项目」，字节不再经过浏览器：OSS 可用时在服务端
    CopyObject，否则文件系统拷贝。目标项目要 editor，每个源项目要 viewer；单条失败
    只记进 `failed`（reason 为 invalid_source / not_found / forbidden / unavailable /
    copy_failed），不影响同批其它文件。默认跳过同项目 URL，快照模式只收本项目媒体。
    """
    ctx, _username, _project_name, project_dir, _output_dir = await _resolve_freezone_project(
        project, user
    )
    target_dir = uploads_dir(project_dir)
    if body.freeze_same_project:
        record = await get_project_registry().get_project(ctx.project_id)
        if record is None or record.status != "active":
            raise HTTPException(status_code=404, detail="Project not found")
        if target_dir.resolve() != project_dir.resolve() / "freezone" / "_uploads":
            raise HTTPException(status_code=403, detail="Invalid snapshot destination")
    target_dir.mkdir(parents=True, exist_ok=True)

    mapping: dict[str, str] = {}
    failed: list[dict[str, str]] = []
    source_projects: dict[str, ProjectContext | str] = {}

    def _copy_failure_reason(exc: HTTPException) -> str:
        # Only confirmed access or missing-file errors may clear a canvas reference.
        return {403: "forbidden", 404: "not_found"}.get(exc.status_code, "unavailable")

    async def _source_project(project_id: str) -> ProjectContext | str:
        cached = source_projects.get(project_id)
        if cached is not None:
            return cached
        try:
            src_ctx, *_ = await _resolve_freezone_project(project_id, user, required_role="viewer")
            result: ProjectContext | str = src_ctx
        except HTTPException as exc:
            result = _copy_failure_reason(exc)
        source_projects[project_id] = result
        return result

    # 第一遍：解析 + 授权 + 定位源文件，同一个源文件只排一次拷贝。
    jobs: dict[Path, tuple[Path, list[str]]] = {}
    snapshots: dict[Path, os.stat_result] = {}
    for raw_url in dict.fromkeys(body.sources):
        parsed = parse_project_asset_url(raw_url)
        if parsed is None:
            failed.append({"source": raw_url, "reason": "invalid_source"})
            continue
        source_project_id, rel = parsed
        if body.freeze_same_project:
            if (
                source_project_id != ctx.project_id
                or Path(rel).is_absolute()
                or Path(rel).suffix.lower()
                not in upload_tickets.ALLOWED_SUFFIXES | {".sog", ".ply"}
            ):
                failed.append({"source": raw_url, "reason": "invalid_source"})
                continue
        elif source_project_id == ctx.project_id:
            continue
        source = await _source_project(source_project_id)
        if isinstance(source, str):
            failed.append({"source": raw_url, "reason": source})
            continue
        # 准备阶段（定位源文件、给目标起名）的任何异常都只算这一条失败，别拖垮整批。
        try:
            from novelvideo.freezone.library_files import copy_library_reference

            reference = await copy_library_reference(source, ctx, rel)
            if reference:
                mapping[raw_url] = reference
                continue
            source_path = resolve_source_file(Path(source.output_dir), rel)
            if body.freeze_same_project:
                if source_path != Path(source.output_dir).resolve() / rel:
                    raise AssetCopyError("invalid_source")
                expected = snapshots.setdefault(source_path, source_path.stat())
                # 主线文件的 v 为纳秒 mtime。源已替换时不能把新版当成原图保存。
                version = parse_qs(urlsplit(raw_url).query).get("v", [""])[0]
                if (
                    version.isdigit()
                    and len(version) >= 18
                    and version != str(expected.st_mtime_ns)
                ):
                    raise AssetCopyError("unavailable")
            job = jobs.get(source_path)
            if job is None:
                job = jobs[source_path] = (allocate_target_path(target_dir, source_path.name), [])
        except HTTPException as exc:
            failed.append({"source": raw_url, "reason": _copy_failure_reason(exc)})
            continue
        except AssetCopyError as exc:
            failed.append({"source": raw_url, "reason": exc.reason})
            continue
        except (OSError, ValueError) as exc:
            logger.warning("cross-project asset prepare failed for %s: %s", raw_url, exc)
            failed.append({"source": raw_url, "reason": "copy_failed"})
            continue
        job[1].append(raw_url)

    # 第二遍：有限并发地拷，失败的把半成品清掉。
    semaphore = asyncio.Semaphore(_ASSET_COPY_CONCURRENCY)

    async def _copy_one(source_path: Path, target: Path) -> str | AssetCopyError:
        async with semaphore:
            try:
                if body.freeze_same_project:
                    method = await asyncio.to_thread(
                        copy_project_snapshot, source_path, target, snapshots[source_path]
                    )
                else:
                    method = await asyncio.to_thread(copy_project_file, source_path, target)
            except (AssetCopyError, OSError) as exc:
                logger.warning(
                    "cross-project asset copy failed %s -> %s: %s", source_path, target, exc
                )
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    pass
                return exc if isinstance(exc, AssetCopyError) else AssetCopyError("copy_failed")
        logger.info(
            "cross-project asset copied via %s: %s -> %s/%s",
            method,
            source_path.name,
            ctx.project_id,
            target.name,
        )
        new_rel = target.relative_to(project_dir).as_posix()
        return make_static_url_for_context(ctx, new_rel, local_path=target)

    results = await asyncio.gather(
        *(_copy_one(source_path, target) for source_path, (target, _urls) in jobs.items())
    )
    for (_target, urls), new_url in zip(jobs.values(), results):
        for raw_url in urls:
            if isinstance(new_url, AssetCopyError):
                failed.append({"source": raw_url, "reason": new_url.reason})
            else:
                mapping[raw_url] = new_url

    return {"ok": True, "data": {"mapping": mapping, "failed": failed}}


@router.post("/projects/{project}/freezone/three-d-viewer/screenshot", tags=[TAG_FREEZONE_MEDIA])
async def freezone_three_d_viewer_screenshot(
    project: str,
    body: FreezoneThreeDViewerScreenshotRequest,
    user: dict = Depends(get_api_user),
):
    """保存内置 3D viewer 普通截图到 Freezone 输出目录。"""

    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    prefix = "data:image/png;base64,"
    data_url = (body.data_url or "").strip()
    if not data_url.startswith(prefix):
        raise HTTPException(400, "expected PNG data URL")
    try:
        payload = base64.b64decode(data_url[len(prefix) :], validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(400, "invalid PNG data URL") from exc
    if not payload.startswith(b"\x89PNG\r\n\x1a\n"):
        raise HTTPException(400, "screenshot payload is not PNG")
    if len(payload) > 20 * 1024 * 1024:
        raise HTTPException(413, "screenshot is too large")

    job_id = _new_job_id()
    out = output_path_for_job(project_dir, "three_d_viewer", job_id)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(payload)
    rel_path = out.relative_to(project_dir).as_posix()
    label = (body.label or "3D viewer screenshot").strip() or "3D viewer screenshot"
    return {
        "ok": True,
        "data": {
            "id": job_id,
            "label": label,
            "node_id": body.node_id,
            "rel_path": rel_path,
            "url": (make_static_url_for_context(ctx, rel_path, local_path=out)),
            "media_type": "image",
            "size": len(payload),
        },
    }


@router.post(
    "/projects/{project}/freezone/gen",
    response_model=FreezoneJobAcceptedResponse,
    tags=[TAG_FREEZONE_IMAGE],
)
async def freezone_gen(
    project: str,
    body: FreezoneGenRequest,
    user: dict = Depends(get_api_user),
):
    """图片处理：启动文生图任务，返回可供 SSE 追踪的 `task_key`。"""
    ctx, username, project_name, project_dir, output_dir = (
        await _resolve_freezone_project(project, user)
    )
    gen_mode = body.gen_mode
    if body.template_mode:
        if not any(url.strip() for url in body.reference_urls):
            raise HTTPException(400, "image template requires a reference image")
        if gen_mode and gen_mode != "image_to_image":
            raise HTTPException(400, "image template requires image_to_image mode")
        gen_mode = "image_to_image"
    request_schema, model_params, catalog_entry = await _resolve_catalog_request(
        "image",
        body.model_id or body.model,
        body.model_params,
        mode=gen_mode,
        requester_user_id=ctx.requester_user_id,
    )
    execution_provider, execution_model = _catalog_image_execution_selection(
        catalog_entry,
        requested_provider=body.provider,
        requested_model=body.model,
    )
    reference_image_max = (
        catalog_entry.get("referenceImageMax") if catalog_entry else None
    )
    if (
        type(reference_image_max) is int
        and reference_image_max >= 0
        and len(body.reference_urls or []) > reference_image_max
    ):
        raise HTTPException(
            400,
            f"image model supports at most {reference_image_max} reference images",
        )
    from novelvideo.freezone.reference_validation import validate_reference_media

    reference_errors = await asyncio.to_thread(
        validate_reference_media,
        [
            {"type": "image", "path": path}
            for path in await _resolve_media_paths(project_dir, list(body.reference_urls or []))
        ],
        catalog_entry or {},
        project_dir,
    )
    if reference_errors:
        raise HTTPException(
            400, detail={"code": "REFERENCE_MEDIA_INVALID", "errors": reference_errors}
        )
    return await _start_or_enqueue_freezone_gen_job(
        ctx=ctx,
        username=username,
        project=project_name,
        project_dir=project_dir,
        output_dir=output_dir,
        prompt=body.prompt,
        aspect_ratio=body.aspect_ratio,
        image_size=body.image_size,
        reference_urls=list(body.reference_urls or []),
        camera=body.camera,
        style=body.style,
        provider=execution_provider,
        model=execution_model,
        quality=body.quality,
        canvas_id=body.canvas_id or None,
        node_id=body.node_id or None,
        product_operation_id=body.product_operation_id,
        generation_attempt_id=body.generation_attempt_id,
        variant_count=body.variant_count,
        template_mode=body.template_mode,
        model_id=_catalog_entry_id(catalog_entry) or body.model_id or None,
        catalog_id=_catalog_entry_id(catalog_entry) or None,
        gen_mode=gen_mode or None,
        model_params=model_params,
        request_schema=request_schema,
    )


@router.post(
    "/projects/{project}/freezone/sketch-from-context",
    response_model=FreezoneJobAcceptedResponse,
    tags=[TAG_FREEZONE_IMAGE],
)
async def freezone_sketch_from_context(
    project: str,
    body: FreezoneSketchFromContextRequest,
    user: dict = Depends(get_api_user),
):
    """主线上下文：从 Beat / 背景 / 导演合成图生成草图候选。"""
    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    beat = await _load_freezone_beat_context(
        ctx=ctx,
        username=username,
        project=project_name,
        episode=body.episode,
        beat=body.beat,
    )
    source_url = (body.source_url or "").strip()
    source_label = {
        "beat": "Beat 上下文",
        "selected_background": "当前背景",
        "director_combined": "导演合成图",
        "background_candidate": "背景候选",
    }.get(body.source_kind, "输入参考")
    task_display = {
        "task_family": "mainline_skill",
        "task_label": "生成草图",
        "display_name": f"生成草图 · EP{body.episode} / Beat {body.beat}",
        "source_label": source_label,
        "target_label": "当前草图",
        "skill_id": "freezone.sketch_from_context",
    }
    if body.source_kind == "director_combined":
        if not source_url:
            raise HTTPException(400, "source_url is required for director_combined")
        return await _start_or_enqueue_mainline_director_control_sketch_job(
            ctx=ctx,
            project_dir=project_dir,
            episode=body.episode,
            beat=body.beat,
            director_combined_url=source_url,
            aspect_ratio=body.aspect_ratio,
            canvas_id=body.canvas_id or None,
            node_id=body.node_id or None,
            task_display={
                **task_display,
                "skill_id": "freezone.sketch_from_director_combined",
                "source_label": "导演合成图",
            },
        )
    if source_url:
        return await _start_or_enqueue_mainline_sketch_from_context_job(
            ctx=ctx,
            username=username,
            project_name=project_name,
            project_dir=project_dir,
            episode=body.episode,
            beat=body.beat,
            beat_payload=beat,
            background_url=source_url,
            aspect_ratio=body.aspect_ratio,
            canvas_id=body.canvas_id or None,
            node_id=body.node_id or None,
            task_display=task_display,
        )
    return await _start_or_enqueue_mainline_beat_sketch_task(
        ctx=ctx,
        username=username,
        project_name=project_name,
        project_dir=project_dir,
        episode=body.episode,
        beat=body.beat,
        canvas_id=body.canvas_id or None,
        node_id=body.node_id or None,
        task_display=task_display,
    )


@router.post(
    "/projects/{project}/freezone/frame-from-context",
    response_model=FreezoneJobAcceptedResponse,
    tags=[TAG_FREEZONE_IMAGE],
)
async def freezone_frame_from_context(
    project: str,
    body: FreezoneFrameFromContextRequest,
    user: dict = Depends(get_api_user),
):
    """主线上下文：从草图和可选背景生成分镜候选。"""
    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    beat = await _load_freezone_beat_context(
        ctx=ctx,
        username=username,
        project=project_name,
        episode=body.episode,
        beat=body.beat,
    )
    return await _start_or_enqueue_mainline_frame_from_context_job(
        ctx=ctx,
        username=username,
        project_name=project_name,
        project_dir=project_dir,
        episode=body.episode,
        beat=body.beat,
        beat_payload=beat,
        sketch_url=body.sketch_url,
        reference_urls=[body.background_url] if body.background_url else [],
        extra_reference_urls=[*body.identity_urls, *body.prop_urls],
        identity_references=[],
        prop_references=[],
        aspect_ratio=body.aspect_ratio,
        quality=body.quality,
        canvas_id=body.canvas_id or None,
        node_id=body.node_id or None,
        task_display={
            "task_family": "mainline_skill",
            "task_label": "渲染分镜",
            "display_name": f"渲染分镜 · EP{body.episode} / Beat {body.beat}",
            "source_label": "草图 + 背景 + 身份/道具",
            "target_label": "当前分镜",
            "skill_id": "freezone.frame_from_context",
        },
    )


@router.post(
    "/projects/{project}/freezone/scene-360",
    response_model=FreezoneJobAcceptedResponse,
    tags=[TAG_FREEZONE_IMAGE],
)
async def freezone_scene_360(
    project: str,
    body: FreezoneScene360Request,
    user: dict = Depends(get_api_user),
):
    """图片处理：基于场景 master 源图生成 2:1 的 360 全景候选图。"""
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    base_paths = await _resolve_media_paths(project_dir, [body.reference_url])
    if not base_paths:
        raise HTTPException(400, "reference_url is required")
    base_path = Path(base_paths[0])
    scene_id = _infer_scene_id_from_master_path(base_path, project_dir)
    if not scene_id:
        raise HTTPException(400, "could not infer scene_id from reference_url")
    # 与 /freezone/gen 同一口径：EE 里目录是权威的，模型和目录身份都要在目录里
    # 对得上才放行。原来这条路由直接采信 body —— 客户端可以随便报一个便宜的
    # catalog_id 配一个贵的 model，报价按前者、执行按后者。
    _schema, _params, catalog_entry = await _resolve_catalog_request(
        "image",
        body.catalog_id or body.model,
        None,
        mode="image_to_image",
        requester_user_id=ctx.requester_user_id,
    )
    # 只取模型：这条老路由的 provider 是 scene_360_builder 那边按环境变量解析的
    # （`resolve_scene_360_image_provider`），不走网关那套 provider/model 组合，
    # 所以这里必须发裸 apiModel，不能带 provider 前缀。
    _catalog_provider, catalog_model = _catalog_image_execution_selection(
        catalog_entry,
        requested_provider=None,
        requested_model=body.model,
    )
    kwargs = {
        "ctx": ctx,
        "project_dir": project_dir,
        "scene_id": scene_id,
        "description": None,
        "master_url": body.reference_url,
        "reverse_url": body.reverse_reference_url,
        "model": catalog_model or body.model or FREEZONE_DEFAULT_IMAGE_MODEL,
        # 画布面板按所选模型实际支持的档位报价并把它发下来；这里在 2K 上限内
        # 原样使用，否则「报价 1K、执行 2K」，媒体模型目录配的分辨率在这条路由
        # 等于没生效。
        "image_size": _cap_mainline_scene_360_image_size(body.image_size),
        "quality": body.quality,
        # 计费身份以目录条目为准，不采信 body —— 它直接决定按哪条目录规则扣费。
        "catalog_id": _catalog_entry_id(catalog_entry) or body.catalog_id or None,
        # Only an entry resolved by the server catalog may authorize a dynamic
        # execution model. A client-supplied legacy catalog_id is billing data,
        # not model authority.
        "execution_catalog_id": _catalog_entry_id(catalog_entry) or None,
        "canvas_id": body.canvas_id or None,
        "node_id": body.node_id or None,
        "task_display": {
            "task_family": "mainline_skill",
            "task_label": "生成 360 全景",
            "display_name": f"生成 360 全景 · {scene_id or '场景'}",
            "source_label": "Master + Reverse",
            "target_label": "360 全景",
            "skill_id": "freezone.scene_360",
        },
    }
    if body.mode == "commit":
        return await _start_or_enqueue_mainline_scene_360_task(
            **kwargs,
            auto_commit=True,
        )
    return await _start_or_enqueue_mainline_scene_360_candidate_job(**kwargs)


async def _run_ai_staging_prop(request: dict[str, object]) -> dict[str, object]:
    return await asyncio.to_thread(generate_ai_staging_prop, request)


@router.post("/projects/{project}/freezone/ai-staging-prop", tags=[TAG_FREEZONE_SKILLS])
async def freezone_ai_staging_prop(
    project: str,
    request: dict[str, object] = Body(default_factory=dict),
    user: dict = Depends(get_api_user),
):
    ctx, _username, _project_name, _project_dir, _output_dir = (
        await _resolve_freezone_project(project, user, required_role="editor")
    )
    # Product requests always use the edition's effective NewAPI gateway.
    # Keep low-level overrides available to offline helpers, but never accept
    # credentials or an endpoint from an HTTP payload.
    request = dict(request)
    request.pop("api_key", None)
    request.pop("base_url", None)
    # 出网侧的闸门（`task_backend/subprocesses.py:122-128`，经
    # `staging_prop_ai.py:233`）读的是 ambient context，而 `_MODEL_GATEWAY_CONTEXT`
    # 的生产 set 点全在 worker 侧、请求路径上一个都没有。于是这道闸门此前永远读到
    # `None`、永远放行，组织用户的调用落在平台 `MODEL_API_KEY` 上（台账 EG-17）。
    # 绑定能穿过 `_run_ai_staging_prop` 的 `asyncio.to_thread`，因为它复制
    # contextvars（`model_gateway_runtime.py:52-54`）；`run_in_executor` 不会。
    from novelvideo.api.egress_binding import request_egress_scope
    from novelvideo.ports.authz import AuthzError
    from novelvideo.task_backend.subprocesses import EgressBoundaryError

    async with request_egress_scope(
        requester_user_id=ctx.requester_user_id,
        project_id=ctx.project_id,
        task_type="freezone_ai_staging_prop",
    ):
        try:
            result = await _run_ai_staging_prop(request)
        except EgressBoundaryError as exc:
            # `EgressBoundaryError` 也是 `RuntimeError` 子类，没有这一支时组织拒绝
            # 会被下面压成裸 502 + 自由文本，前端拿不到机器码。同形先例见 :353-358。
            # 这一支必须在 `except RuntimeError` **之前**，且 `AuthzError`（自身也是
            # `RuntimeError` 子类）由 app 级 handler 渲染成契约化 4xx。
            raise AuthzError(exc.code) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
    if not result.get("ok"):
        raise HTTPException(
            status_code=502, detail=str(result.get("error") or "AI staging prop failed")
        )
    return {"ok": True, "data": result}


@router.post(
    "/projects/{project}/freezone/skills/{skill_id}/run",
    response_model=SkillRunResponse,
    tags=[TAG_FREEZONE_SKILLS],
)
async def freezone_skill_run(
    project: str,
    skill_id: str,
    body: SkillRunRequest,
    user: dict = Depends(get_api_user),
):
    skill = find_skill(skill_id)
    if skill is None:
        _raise_skill_error(
            404,
            code="skill_not_found",
            category="not_found",
            message="skill not found",
            user_action_hint="Refresh the skill registry and try again.",
        )
    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    idempotency_request_hash, idempotent_response = _idempotent_skill_run_response(
        project_dir,
        skill_id,
        body,
    )
    if idempotent_response is not None:
        return idempotent_response
    grouped = _group_and_validate_skill_inputs(
        skill,
        body.resolved_inputs,
        project=project,
        ctx=ctx,
        username=username,
        project_name=project_name,
    )
    auto_commit = _skill_node_is_preset_managed(
        project_dir=project_dir,
        ctx=ctx,
        canvas_id=body.canvas_id,
        skill_node_id=body.skill_node_id,
    )
    if _is_standalone_beat_context_input(_single_input(grouped, "beat_context")):
        auto_commit = False

    if skill_id in {
        "freezone.sketch_from_context",
        "freezone.sketch_from_director_combined",
    }:
        parameters = _skill_run_parameters(body)
        aspect_ratio = _normalize_mainline_skill_aspect_ratio(
            parameters.get("aspect_ratio")
        )
        beat_input = _required_input(grouped, "beat_context")
        is_standalone_beat_context = _is_standalone_beat_context_input(beat_input)
        if is_standalone_beat_context:
            if skill_id == "freezone.sketch_from_director_combined":
                reference_role = "director_combined"
                reference_input = _required_input(grouped, reference_role)
                source_label = "导演合成图"
            else:
                reference_role = "background"
                reference_input = _required_input(grouped, reference_role)
                source_label = "背景"
            reference_url = _required_image_url(reference_input, reference_role)
            reference_paths = await _resolve_media_paths(project_dir, [reference_url])
            model = str(parameters.get("model") or FREEZONE_DEFAULT_IMAGE_MODEL)
            accepted = await _start_or_enqueue_freezone_gen_job(
                ctx=ctx,
                username=username,
                project=project_name,
                project_dir=project_dir,
                output_dir=str(_output_dir),
                prompt=_standalone_beat_context_unified_sketch_prompt(
                    input_item=beat_input,
                    project_dir=project_dir,
                    reference_path=reference_paths[0] if reference_paths else "",
                    reference_role=reference_role,
                    aspect_ratio=aspect_ratio,
                    provider=None,
                    model=model,
                ),
                aspect_ratio=aspect_ratio,
                image_size=str(parameters.get("image_size") or "2K"),
                reference_urls=[reference_url],
                camera=None,
                style=None,
                provider=None,
                model=model,
                quality=str(parameters.get("quality") or "medium"),
                canvas_id=body.canvas_id,
                node_id=body.skill_node_id,
                task_display={
                    "task_label": "生成草图",
                    "display_name": "生成草图",
                    "source_label": source_label,
                    "target_label": "草图候选",
                    "skill_id": skill_id,
                },
            )
        else:
            episode, beat = _episode_and_beat_from_input(beat_input)
            if skill_id == "freezone.sketch_from_director_combined":
                director_combined = _required_input(grouped, "director_combined")
                accepted = await _start_or_enqueue_mainline_director_control_sketch_job(
                    ctx=ctx,
                    project_dir=project_dir,
                    episode=episode,
                    beat=beat,
                    director_combined_url=_required_image_url(
                        director_combined,
                        "director_combined",
                    ),
                    aspect_ratio=aspect_ratio,
                    canvas_id=body.canvas_id,
                    node_id=body.skill_node_id,
                    task_display={
                        "task_family": "mainline_skill",
                        "task_label": "导演合成图转草图",
                        "display_name": f"导演合成图转草图 · EP{episode} / Beat {beat}",
                        "source_label": "导演合成图",
                        "target_label": "当前草图候选",
                        "skill_id": skill_id,
                    },
                )
            else:
                background = _required_input(grouped, "background")
                accepted = await _start_or_enqueue_mainline_sketch_from_context_job(
                    ctx=ctx,
                    username=username,
                    project_name=project_name,
                    project_dir=project_dir,
                    episode=episode,
                    beat=beat,
                    beat_payload=_skill_beat_context_as_prompt_beat(beat_input),
                    background_url=_required_image_url(background, "background"),
                    aspect_ratio=aspect_ratio,
                    canvas_id=body.canvas_id,
                    node_id=body.skill_node_id,
                    task_display={
                        "task_family": "mainline_skill",
                        "task_label": "生成草图",
                        "display_name": f"生成草图 · EP{episode} / Beat {beat}",
                        "source_label": "背景",
                        "target_label": "当前草图",
                        "skill_id": skill_id,
                    },
                )
    elif skill_id == "freezone.frame_from_context":
        parameters = _skill_run_parameters(body)
        quality = _normalize_mainline_frame_quality(parameters.get("quality"))
        background_reference_mode = _skill_background_reference_mode(parameters)
        beat_input = _required_input(grouped, "beat_context")
        sketch = _required_input(grouped, "sketch")
        background = _single_input(grouped, "background")
        identity_references = _filter_canvas_references_by_beat_context(
            _canvas_references_from_inputs(grouped, "identity"),
            beat_input,
            "identity",
        )
        prop_references = _filter_canvas_references_by_beat_context(
            _canvas_references_from_inputs(grouped, "prop"),
            beat_input,
            "prop",
        )
        if _is_standalone_beat_context_input(beat_input):
            accepted = await _start_or_enqueue_standalone_frame_from_context_job(
                ctx=ctx,
                username=username,
                project_name=project_name,
                project_dir=project_dir,
                beat_input=beat_input,
                sketch_url=_required_image_url(sketch, "sketch"),
                reference_urls=(
                    [_required_image_url(background, "background")]
                    if background
                    else []
                ),
                extra_reference_urls=[],
                identity_references=identity_references,
                prop_references=prop_references,
                quality=quality,
                background_reference_mode=background_reference_mode,
                canvas_id=body.canvas_id,
                node_id=body.skill_node_id,
                task_display={
                    "task_family": "mainline_skill",
                    "task_label": "渲染分镜",
                    "display_name": "渲染分镜",
                    "source_label": "草图 + 背景 + 身份/道具",
                    "target_label": "分镜候选",
                    "skill_id": "freezone.frame_from_context",
                },
            )
        else:
            episode, beat = _episode_and_beat_from_input(beat_input)
            accepted = await _start_or_enqueue_mainline_frame_from_context_job(
                ctx=ctx,
                username=username,
                project_name=project_name,
                project_dir=project_dir,
                episode=episode,
                beat=beat,
                beat_payload=_skill_beat_context_as_prompt_beat(beat_input),
                sketch_url=_required_image_url(sketch, "sketch"),
                reference_urls=(
                    [_required_image_url(background, "background")]
                    if background
                    else []
                ),
                extra_reference_urls=[],
                identity_references=identity_references,
                prop_references=prop_references,
                quality=quality,
                background_reference_mode=background_reference_mode,
                canvas_id=body.canvas_id,
                node_id=body.skill_node_id,
                task_display={
                    "task_family": "mainline_skill",
                    "task_label": "渲染分镜",
                    "display_name": f"渲染分镜 · EP{episode} / Beat {beat}",
                    "source_label": "草图 + 背景 + 身份/道具",
                    "target_label": "当前分镜",
                    "skill_id": "freezone.frame_from_context",
                },
            )
    elif skill_id == "freezone.scene_360":
        scene_prompt = _scene_prompt_from_input(_single_input(grouped, "scene"))
        scene_master = _required_input(grouped, "scene_master")
        scene_reverse = _single_input(grouped, "scene_reverse_master")
        scene_id = _scene_id_from_scene_master_input(scene_master)
        description = _build_scene_360_prompt(scene_id)
        if scene_prompt:
            description = f"{description}\n\n场景提示词：{scene_prompt}"
        if auto_commit:
            accepted = await _start_or_enqueue_mainline_scene_360_task(
                ctx=ctx,
                project_dir=project_dir,
                scene_id=scene_id,
                description=description,
                master_url=_required_image_url(scene_master, "scene_master"),
                reverse_url=(
                    _required_image_url(scene_reverse, "scene_reverse_master")
                    if scene_reverse
                    else None
                ),
                model=None,
                image_size=MAINLINE_SCENE_360_IMAGE_SIZE,
                quality=None,
                canvas_id=body.canvas_id,
                node_id=body.skill_node_id,
                auto_commit=True,
                task_display={"skill_id": "freezone.scene_360"},
            )
        else:
            accepted = await _start_or_enqueue_mainline_scene_360_candidate_job(
                ctx=ctx,
                project_dir=project_dir,
                scene_id=str(scene_id),
                description=description,
                master_url=_required_image_url(scene_master, "scene_master"),
                reverse_url=(
                    _required_image_url(scene_reverse, "scene_reverse_master")
                    if scene_reverse
                    else None
                ),
                model=None,
                image_size=MAINLINE_SCENE_360_IMAGE_SIZE,
                quality=None,
                canvas_id=body.canvas_id,
                node_id=body.skill_node_id,
                task_display={"skill_id": "freezone.scene_360"},
            )
    elif skill_id == "freezone.set_selected_background":
        return await _run_set_selected_background_skill(
            project=project,
            project_dir=project_dir,
            ctx=ctx,
            username=username,
            project_name=project_name,
            skill=skill,
            grouped=grouped,
            body=body,
            user=user,
            idempotency_request_hash=idempotency_request_hash,
            auto_commit=auto_commit,
        )
    elif skill_id == "freezone.set_director_combined":
        return await _run_set_director_combined_skill(
            project=project,
            project_dir=project_dir,
            ctx=ctx,
            skill=skill,
            grouped=grouped,
            body=body,
            user=user,
            idempotency_request_hash=idempotency_request_hash,
            auto_commit=auto_commit,
        )
    elif skill_id == "agent.review_frame":
        run_id = f"agent.review_frame:{_new_job_id()}"
        output = _skill_output_metadata(skill, grouped)
        output["text"] = await _review_frame_text(body, grouped)
        _write_skill_run_metadata(
            project_dir,
            run_id,
            {
                "run_id": run_id,
                "skill_id": skill_id,
                "status": "completed",
                "outputs": [output],
                "canvas_id": body.canvas_id,
                "skill_node_id": body.skill_node_id,
            },
        )
        response = SkillRunResponse(run_id=run_id, status="completed")
        _append_canvas_event(
            project_dir=project_dir,
            project_id=project,
            canvas_id=body.canvas_id,
            event_type="skill.run_completed",
            actor=_canvas_event_actor(user),
            payload={
                "skill_id": skill_id,
                "skill_node_id": body.skill_node_id,
                "run_id": run_id,
                "status": response.status,
                "output_count": 1,
            },
        )
        _persist_skill_run_idempotency_response(
            project_dir,
            skill_id,
            body,
            idempotency_request_hash,
            response,
        )
        return response
    else:
        _raise_skill_error(
            501,
            code="skill_provider_not_runnable",
            category="unsupported",
            message="skill provider is not runnable",
            user_action_hint="Use a runnable skill provider or wait for its runtime integration.",
        )

    data = accepted.get("data") if isinstance(accepted, dict) else None
    if not isinstance(data, dict):
        _raise_skill_error(
            500,
            code="skill_run_metadata_missing",
            category="runtime",
            message="skill run did not return task metadata",
            retryable=True,
            user_action_hint="Retry the skill run. If this repeats, inspect the skill dispatcher.",
        )
    task_type = str(data.get("task_type") or "")
    job_id = str(data.get("job_id") or "")
    if not task_type or not job_id:
        _raise_skill_error(
            500,
            code="skill_run_metadata_incomplete",
            category="runtime",
            message="skill run missing task_type/job_id",
            retryable=True,
            user_action_hint="Retry the skill run. If this repeats, inspect the skill dispatcher.",
        )
    run_id = f"{task_type}:{job_id}"
    _write_skill_run_metadata(
        project_dir,
        run_id,
        {
            "run_id": run_id,
            "skill_id": skill_id,
            "status": "queued",
            "task_type": task_type,
            "job_id": job_id,
            "task_key": data.get("task_key"),
            "task_episode": data.get("task_episode", 0),
            "task_beat_num": data.get("task_beat_num"),
            "task_scope": data.get("task_scope") or job_id,
            "canvas_id": body.canvas_id,
            "skill_node_id": body.skill_node_id,
            "output": _skill_output_metadata(skill, grouped, auto_commit=auto_commit),
        },
    )
    response = SkillRunResponse(
        run_id=run_id,
        status="queued",
        task_key=data.get("task_key"),
        task_type=task_type,
        job_id=job_id,
    )
    _append_canvas_event(
        project_dir=project_dir,
        project_id=project,
        canvas_id=body.canvas_id,
        event_type="skill.run_requested",
        actor=_canvas_event_actor(user),
        payload={
            "skill_id": skill_id,
            "skill_node_id": body.skill_node_id,
            "run_id": run_id,
            "status": response.status,
            "task_type": task_type,
            "job_id": job_id,
        },
    )
    _persist_skill_run_idempotency_response(
        project_dir,
        skill_id,
        body,
        idempotency_request_hash,
        response,
    )
    return response


@router.post(
    "/projects/{project}/freezone/multi-view",
    response_model=FreezoneJobAcceptedResponse,
    tags=[TAG_FREEZONE_IMAGE],
)
async def freezone_multi_view(
    project: str,
    body: FreezoneCharacterMultiViewRequest,
    user: dict = Depends(get_api_user),
):
    """图片处理：基于单张源图做多角度重构 / 机位重定位。"""
    ctx, username, project_name, project_dir, output_dir = (
        await _resolve_freezone_project(project, user)
    )
    return await _start_or_enqueue_freezone_edit_job(
        ctx=ctx,
        username=username,
        project=project_name,
        project_dir=project_dir,
        output_dir=output_dir,
        prompt=_build_multi_view_prompt(body),
        base_url=body.source_url,
        extra_reference_urls=[],
        aspect_ratio="16:9",
        image_size=body.image_size or "2K",
        camera=body.camera,
        style=body.style,
        provider=None,
        model=body.model or FREEZONE_DEFAULT_IMAGE_MODEL,
        quality=body.quality or "medium",
        billing_feature_key="freezone.image_multi_view",
        billing_operation="multi_view",
    )


@router.post(
    "/projects/{project}/freezone/relight",
    response_model=FreezoneJobAcceptedResponse,
    tags=[TAG_FREEZONE_IMAGE],
)
async def freezone_relight(
    project: str,
    body: FreezoneRelightRequest,
    user: dict = Depends(get_api_user),
):
    """图片处理：打光。基于源图和打光参考图的光照重塑接口。"""
    ctx, username, project_name, project_dir, output_dir = (
        await _resolve_freezone_project(project, user)
    )
    return await _start_or_enqueue_freezone_edit_job(
        ctx=ctx,
        username=username,
        project=project_name,
        project_dir=project_dir,
        output_dir=output_dir,
        prompt=_build_relight_prompt(body),
        base_url=body.source_url,
        extra_reference_urls=(
            [body.lighting_reference_url] if body.lighting_reference_url else []
        ),
        aspect_ratio="16:9",
        image_size=body.image_size or "2K",
        camera=None,
        style=None,
        provider=None,
        model=body.model or FREEZONE_DEFAULT_IMAGE_MODEL,
        quality=body.quality or "medium",
        billing_feature_key="freezone.image_relight",
        billing_operation="relight",
    )


@router.post(
    "/projects/{project}/freezone/template-edit",
    response_model=FreezoneJobAcceptedResponse,
    tags=[TAG_FREEZONE_IMAGE],
)
async def freezone_template_edit(
    project: str,
    body: FreezoneTemplateEditRequest,
    user: dict = Depends(get_api_user),
):
    """图片处理：九宫格下拉菜单统一编辑接口。"""
    ctx, username, project_name, project_dir, output_dir = (
        await _resolve_freezone_project(project, user)
    )
    # 与 /freezone/edit 同一口径：EE 里目录是权威的，模型和目录身份都要在目录里
    # 对得上才放行。原来这条路由直接采信 body —— 客户端可以随便报一个便宜的
    # catalog_id 配一个贵的 model，报价按前者、执行按后者。
    _schema, _params, catalog_entry = await _resolve_catalog_request(
        "image",
        body.catalog_id or body.model,
        None,
        mode="image_to_image",
        requester_user_id=ctx.requester_user_id,
    )
    # provider 也一并取目录条目的：这条路由和 /freezone/edit 共用
    # `_start_or_enqueue_freezone_edit_job`，它会按 provider/model 走网关，
    # 目录里配的 openrouter 模型再按默认 provider 路由就送错家了。
    execution_provider, execution_model = _catalog_image_execution_selection(
        catalog_entry,
        requested_provider=None,
        requested_model=body.model,
    )
    return await _start_or_enqueue_freezone_edit_job(
        ctx=ctx,
        username=username,
        project=project_name,
        project_dir=project_dir,
        output_dir=output_dir,
        prompt=_build_template_edit_prompt(body),
        base_url=body.source_url,
        extra_reference_urls=[],
        aspect_ratio=_template_edit_aspect_ratio(body.mode),
        image_size=body.image_size or "2K",
        camera=body.camera,
        style=body.style,
        provider=execution_provider,
        model=execution_model or body.model or FREEZONE_DEFAULT_IMAGE_MODEL,
        quality=body.quality or "medium",
        # 画布报价时带了目录身份就必须原样传下来，否则前端按目录规则报价、
        # 后端按旧的 image_selection 规则扣费，两边价格对不上。
        # 身份以目录条目为准，不采信 body —— 它直接决定按哪条目录规则扣费。
        catalog_id=_catalog_entry_id(catalog_entry) or body.catalog_id or None,
        billing_feature_key="freezone.image_grid",
        billing_operation=body.mode,
    )


@router.get(
    "/projects/{project}/freezone/image/camera-options", tags=[TAG_FREEZONE_IMAGE]
)
async def freezone_image_camera_options(
    project: str,
    user: dict = Depends(get_api_user),
):
    """图片处理：返回摄像机参数选项列表。"""
    await _resolve_freezone_project(project, user, required_role="viewer")
    return {"ok": True, "data": _get_freezone_image_camera_options()}


@router.get(
    "/projects/{project}/freezone/image/style-templates", tags=[TAG_FREEZONE_IMAGE]
)
async def freezone_image_style_templates(
    project: str,
    user: dict = Depends(get_api_user),
):
    """图片处理：返回风格模板列表(默认内置清单,可用 STYLE_GALLERY_MANIFEST 覆盖)。

    `data` 必须保持**裸列表**。这个端点同时服务多个仓库的前端,而它们的 `apiCall`
    只拆一层 `{ok, data}` 信封、不校验 `data` 的形状;一旦把 `data` 换成对象,所有
    没跟进的调用方一句 `templates.find(...)` 就抛 `is not a function`,冒泡到根错误
    边界变成整页「页面加载失败」。清单元信息因此挂在信封同级 —— 只取 `data` 的老
    客户端会自然忽略这些多余字段,新客户端另行读取。
    """
    await _resolve_freezone_project(project, user, required_role="viewer")
    return {
        "ok": True,
        "data": _get_freezone_image_style_templates(),
        "asset_base": _get_freezone_image_style_asset_base(),
        "version": _get_freezone_image_style_manifest_version(),
    }


def _freezone_not_implemented(endpoint: str) -> None:
    raise HTTPException(
        status_code=501,
        detail=(
            f"{endpoint} is reserved in the API surface but not implemented yet. "
            "Keep using the existing image routes or frontend-local tools for now."
        ),
    )


@router.post(
    "/projects/{project}/freezone/image-to-3gs",
    response_model=FreezoneStageAssetAcceptedResponse,
    tags=[TAG_FREEZONE_IMAGE],
)
async def freezone_image_to_3gs(
    project: str,
    body: FreezoneImageTo3GSRequest,
    user: dict = Depends(get_api_user),
):
    """图片处理：把 Freezone 图片节点作为 SHARP 输入，生成 Freezone 3GS PLY。"""
    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    await require_world_generation_access(ctx.requester_user_id)

    try:
        source_path = await _resolve_media_path(body.source_url, project_dir)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not source_path.exists():
        raise HTTPException(404, f"source not found: {source_path}")
    if source_path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
        raise HTTPException(400, f"source must be an image: {source_path}")

    scene_id = _infer_image_to_3gs_scene_id(source_path, project_dir)
    source_kind = body.source_kind
    step = "pano_sharp" if source_kind == "pano" else "single_face_sharp"
    job_id = _new_job_id()
    if source_kind == "pano":
        params = {
            "pano_path": source_path.as_posix(),
            "depth_source": "da2",
            "depth_device": "auto",
            "device": "auto",
            "face_size": 768,
            "internal_size": 1536,
            "max_gaussians_per_face": 1_000_000,
            "timeout_seconds": 1800,
            "source_url": body.source_url,
        }
    else:
        params = {
            "image_path": source_path.as_posix(),
            "source_kind": source_kind,
            "face_name": "front",
            "depth_meters": 8.0,
            "device": "auto",
            "face_size": 768,
            "internal_size": 1536,
            "max_gaussians_per_face": 1_000_000,
            "timeout_seconds": 1800,
            "source_url": body.source_url,
        }
    try:
        task_data = await _start_or_enqueue_freezone_image_to_3gs(
            ctx=ctx,
            username=username,
            project=project_name,
            project_dir=project_dir,
            job_id=job_id,
            scene_id=scene_id,
            source_path=source_path,
            source_kind=source_kind,
            params=params,
            canvas_id=body.canvas_id or None,
            node_id=body.node_id or None,
        )
    except RuntimeError as exc:
        _handle_task_start_runtime_error("failed to start image-to-3gs task", exc)
        raise HTTPException(503, f"failed to start image-to-3gs task: {exc}") from exc

    effective_job_id = task_data.pop("job_id", job_id)
    return {
        "ok": True,
        "data": {
            "task_type": "freezone_image_to_3gs",
            "job_id": effective_job_id,
            "scope": effective_job_id,
            "scene_id": scene_id,
            "step": step,
            **task_data,
        },
    }


@router.post("/projects/{project}/freezone/upscale", tags=[TAG_FREEZONE_IMAGE])
async def freezone_upscale(
    project: str,
    body: FreezoneUpscaleRequest,
    user: dict = Depends(get_api_user),
):
    """图片处理：高清放大接口。"""
    ctx, username, project_name, project_dir, output_dir = (
        await _resolve_freezone_project(project, user)
    )

    try:
        source_path = await _resolve_media_path(body.source_url, project_dir)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not source_path.exists():
        raise HTTPException(404, f"source not found: {source_path}")

    job_id = _new_job_id()
    resolved_aspect_ratio = _resolve_outpaint_aspect_ratio(source_path, "original")
    resolved_provider, resolved_model = _split_provider_and_model(
        None,
        body.model or FREEZONE_DEFAULT_IMAGE_MODEL,
    )
    provider = _resolve_freezone_image_provider(resolved_provider, strict=False)

    try:
        return await _start_or_enqueue_freezone_edit_path(
            ctx=ctx,
            username=username,
            project=project_name,
            project_dir=project_dir,
            output_dir=output_dir,
            job_id=job_id,
            prompt=_merge_prompt_with_style_and_camera(
                _build_upscale_prompt(), body.style, body.camera
            ),
            base_path=source_path,
            extra_reference_paths=[],
            aspect_ratio=resolved_aspect_ratio,
            image_size=body.image_size,
            provider=provider,
            model=resolved_model,
            quality=body.quality or "medium",
            billing_operation="upscale",
        )
    except RuntimeError as e:
        _handle_task_start_runtime_error("failed to start upscale task", e)
        raise HTTPException(503, f"failed to start upscale task: {e}") from e


@router.post(
    "/projects/{project}/freezone/outpaint",
    response_model=FreezoneJobAcceptedResponse,
    tags=[TAG_FREEZONE_IMAGE],
)
async def freezone_outpaint(
    project: str,
    body: FreezoneOutpaintRequest,
    user: dict = Depends(get_api_user),
):
    """图片处理：扩图接口。

    做法是先把原图补白到目标宽高比，再复用现有图片编辑任务，
    让模型去生成新暴露出来的外部区域，而不是简单拉伸原图。
    """
    ctx, username, project_name, project_dir, output_dir = (
        await _resolve_freezone_project(project, user)
    )

    try:
        source_path = await _resolve_media_path(body.source_url, project_dir)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not source_path.exists():
        raise HTTPException(404, f"source not found: {source_path}")
    if body.num_images != 1:
        raise HTTPException(400, "outpaint currently supports only num_images = 1")

    resolved_aspect_ratio = _resolve_outpaint_aspect_ratio(
        source_path,
        body.target_aspect_ratio,
    )
    padded_base_path = _prepare_padded_outpaint_base(
        source_path=source_path,
        project_dir=project_dir,
        target_aspect_ratio=resolved_aspect_ratio,
    )
    job_id = _new_job_id()
    resolved_provider, resolved_model = _split_provider_and_model(
        None,
        body.model or FREEZONE_DEFAULT_IMAGE_MODEL,
    )
    provider = _resolve_freezone_image_provider(resolved_provider, strict=False)

    try:
        return await _start_or_enqueue_freezone_edit_path(
            ctx=ctx,
            username=username,
            project=project_name,
            project_dir=project_dir,
            output_dir=output_dir,
            job_id=job_id,
            prompt=_merge_prompt_with_style_and_camera(
                _build_outpaint_prompt(), body.style, body.camera
            ),
            base_path=padded_base_path,
            extra_reference_paths=[],
            aspect_ratio=resolved_aspect_ratio,
            image_size=body.image_size,
            provider=provider,
            model=resolved_model,
            quality=body.quality or "medium",
            billing_operation="outpaint",
        )
    except RuntimeError as e:
        _handle_task_start_runtime_error("failed to start outpaint task", e)
        raise HTTPException(503, f"failed to start outpaint task: {e}") from e


@router.post(
    "/projects/{project}/freezone/redraw",
    response_model=FreezoneJobAcceptedResponse,
    tags=[TAG_FREEZONE_IMAGE],
)
async def freezone_redraw(
    project: str,
    body: FreezoneRedrawRequest,
    user: dict = Depends(get_api_user),
):
    """图片处理：重绘接口。"""
    ctx, username, project_name, project_dir, output_dir = (
        await _resolve_freezone_project(project, user)
    )

    try:
        source_path = await _resolve_media_path(body.source_url, project_dir)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not source_path.exists():
        raise HTTPException(404, f"source not found: {source_path}")

    if body.num_images != 1:
        raise HTTPException(400, "num_images is currently limited to 1")

    job_id = _new_job_id()
    resolved_aspect_ratio = _resolve_outpaint_aspect_ratio(
        source_path, body.aspect_ratio
    )
    resolved_provider, resolved_model = _split_provider_and_model(
        None,
        body.model or FREEZONE_DEFAULT_IMAGE_MODEL,
    )
    provider = _resolve_freezone_image_provider(resolved_provider, strict=False)

    if body.mask_url:
        try:
            mask_path = await _resolve_media_path(body.mask_url, project_dir)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not mask_path.exists():
            raise HTTPException(404, f"mask not found: {mask_path}")

        try:
            return await _start_or_enqueue_freezone_mask_edit_path(
                ctx=ctx,
                username=username,
                project=project_name,
                project_dir=project_dir,
                output_dir=output_dir,
                job_id=job_id,
                base_path=source_path,
                mask_path=mask_path,
                prompt=_merge_prompt_with_style_and_camera(
                    (
                        _build_redraw_prompt(body.prompt)
                        if body.prompt.strip()
                        else _build_erase_prompt()
                    ),
                    body.style,
                    body.camera,
                ),
                aspect_ratio=resolved_aspect_ratio,
                image_size=body.image_size,
                quality=body.quality or "medium",
                provider=provider,
                model=resolved_model,
                billing_operation=("erase" if not body.prompt.strip() else "redraw"),
            )
        except RuntimeError as e:
            _handle_task_start_runtime_error("failed to start masked redraw task", e)
            raise HTTPException(503, f"failed to start masked redraw task: {e}") from e

    try:
        return await _start_or_enqueue_freezone_edit_path(
            ctx=ctx,
            username=username,
            project=project_name,
            project_dir=project_dir,
            output_dir=output_dir,
            job_id=job_id,
            prompt=_merge_prompt_with_style_and_camera(
                _build_redraw_prompt(body.prompt), body.style, body.camera
            ),
            base_path=source_path,
            extra_reference_paths=[],
            aspect_ratio=resolved_aspect_ratio,
            image_size=body.image_size,
            provider=provider,
            model=resolved_model,
            quality=body.quality or "medium",
            billing_operation="redraw",
        )
    except RuntimeError as e:
        _handle_task_start_runtime_error("failed to start redraw task", e)
        raise HTTPException(503, f"failed to start redraw task: {e}") from e


# ============================================================
# 视频处理：抽帧 / 镜头分析
# ============================================================


@router.post("/projects/{project}/freezone/extract-frames", tags=[TAG_FREEZONE_VIDEO])
async def freezone_extract_frames(
    project: str,
    body: FreezoneExtractFramesRequest,
    user: dict = Depends(get_api_user),
):
    """视频处理：从视频中抽取关键帧，返回任务 `task_key`。"""
    ctx, username, project_name, project_dir, output_dir = (
        await _resolve_freezone_project(project, user)
    )

    try:
        video_path = await _resolve_media_path(body.video_url, project_dir)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not video_path.exists():
        raise HTTPException(404, f"video not found: {video_path}")

    job_id = _new_job_id()
    return await _enqueue_or_start_freezone_video_analysis(
        ctx=ctx,
        username=username,
        project=project_name,
        project_dir=project_dir,
        output_dir=output_dir,
        task_type="freezone_extract",
        job_id=job_id,
        payload={
            "video_path": video_path.as_posix(),
            "max_frames": body.max_frames,
            "scene_threshold": body.scene_threshold,
        },
    )


@router.post("/projects/{project}/freezone/analyze-shots", tags=[TAG_FREEZONE_VIDEO])
async def freezone_analyze_shots(
    project: str,
    body: FreezoneAnalyzeShotsRequest,
    user: dict = Depends(get_api_user),
):
    """视频处理：分析一组关键帧的镜头内容，返回任务 `task_key`。"""
    ctx, username, project_name, project_dir, output_dir = (
        await _resolve_freezone_project(project, user)
    )

    if not body.frame_urls:
        raise HTTPException(400, "frame_urls is required (non-empty)")

    frame_paths: list[str] = []
    for url in body.frame_urls:
        try:
            p = await _resolve_media_path(url, project_dir)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not p.exists():
            raise HTTPException(404, f"frame not found: {p}")
        frame_paths.append(str(p))

    job_id = _new_job_id()
    return await _enqueue_or_start_freezone_video_analysis(
        ctx=ctx,
        username=username,
        project=project_name,
        project_dir=project_dir,
        output_dir=output_dir,
        task_type="freezone_analyze",
        job_id=job_id,
        payload={
            "frame_paths": frame_paths,
            "analysis_mode": body.analysis_mode,
            "duration_sec": body.duration_sec,
        },
    )


@router.post(
    "/projects/{project}/freezone/analyze-video-story", tags=[TAG_FREEZONE_VIDEO]
)
async def freezone_analyze_video_story(
    project: str,
    body: FreezoneAnalyzeVideoStoryRequest,
    user: dict = Depends(get_api_user),
):
    """视频处理：抽帧并解析视频故事，返回任务 `task_key`。"""
    ctx, username, project_name, project_dir, output_dir = (
        await _resolve_freezone_project(project, user)
    )

    try:
        video_path = await _resolve_media_path(body.video_url, project_dir)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not video_path.exists():
        raise HTTPException(404, f"video not found: {video_path}")

    job_id = _new_job_id()
    return await _enqueue_or_start_freezone_video_analysis(
        ctx=ctx,
        username=username,
        project=project_name,
        project_dir=project_dir,
        output_dir=output_dir,
        task_type="freezone_video_story",
        job_id=job_id,
        payload={
            "video_path": video_path.as_posix(),
            "max_frames": body.max_frames,
            "scene_threshold": body.scene_threshold,
            "duration_sec": body.duration_sec,
        },
    )


@router.post("/projects/{project}/freezone/video-breakdown", tags=[TAG_FREEZONE_VIDEO])
async def freezone_video_breakdown(
    project: str,
    body: FreezoneVideoBreakdownRequest,
    user: dict = Depends(get_api_user),
):
    """视频处理：逐帧拉片，把一条视频拆成分镜 / 动态 / 音乐参考，返回任务 `task_key`。"""
    ctx, username, project_name, project_dir, output_dir = await _resolve_freezone_project(
        project, user
    )

    try:
        video_path = await _resolve_media_path(body.video_url, project_dir)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not video_path.exists():
        raise HTTPException(404, f"video not found: {video_path}")

    job_id = _new_job_id()
    return await _enqueue_or_start_freezone_video_analysis(
        ctx=ctx,
        username=username,
        project=project_name,
        project_dir=project_dir,
        output_dir=output_dir,
        task_type="freezone_video_breakdown",
        job_id=job_id,
        payload={
            "video_path": video_path.as_posix(),
            "video_url": body.video_url,
            "dimensions": list(body.dimensions),
            "max_frames": body.max_frames,
            "scene_threshold": body.scene_threshold,
            "duration_sec": body.duration_sec,
            "storyboard_group_size": body.storyboard_group_size,
            "max_motion_clips": body.max_motion_clips,
            "motion_clip_max_sec": body.motion_clip_max_sec,
            "music_clip_sec": body.music_clip_sec,
        },
    )


# ============================================================
# 文本工具：中英互译
# ============================================================


def _text_translate_output_path(project_dir: Path, job_id: str) -> Path:
    return outputs_dir(project_dir, "freezone_text_translate") / f"{job_id}.json"


def _text_generate_output_path(project_dir: Path, job_id: str) -> Path:
    return outputs_dir(project_dir, "freezone_text_generate") / f"{job_id}.json"


def _freezone_history_preview(text: str, limit: int = 240) -> str:
    compact = " ".join(str(text or "").split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 3] + "..."


def _record_freezone_node_history(
    *,
    ctx: ProjectContext | None = None,
    project_dir: Path,
    canvas_id: str | None,
    node_id: str | None,
    task_type: str,
    username: str,
    project: str,
    job_id: str,
    status: str,
    media_type: str,
    result: dict | None = None,
    error: str | None = None,
    prompt: str | None = None,
    **extra,
) -> dict | None:
    if not node_id:
        return None
    try:
        task_key = (
            project_task_state_key(task_type, ctx.project_id, 0, scope=job_id)
            if ctx is not None
            else task_state_key(task_type, username, project, episode=0, scope=job_id)
        )
        return append_generation_history(
            project_dir=project_dir,
            canvas_id=canvas_id or "default",
            node_id=node_id,
            record=build_node_history_record(
                task_type=task_type,
                job_id=job_id,
                task_key=task_key,
                status=status,
                media_type=media_type,
                result=result,
                error=error,
                prompt=prompt,
                extra=extra,
            ),
        )
    except Exception as exc:
        logger.warning("failed to record freezone node history: %s", exc)
        return None


def _start_freezone_text_translate_task(
    *,
    username: str,
    project: str,
    project_dir: Path,
    job_id: str,
    text: str,
    node_type: Literal["generic", "image", "video", "audio", "text"],
    canvas_id: str | None = None,
    node_id: str | None = None,
) -> None:
    task_type = "freezone_text_translate"
    task_manager = get_task_manager()
    metadata = {
        "job_id": job_id,
        "canvas_id": canvas_id or "",
        "node_id": node_id or "",
        "node_type": node_type,
    }
    task_manager.create_task(
        task_type,
        username,
        project,
        episode=0,
        scope=job_id,
        status="starting",
        metadata=metadata,
    )

    async def _runner() -> None:
        logs = ["开始翻译文本"]
        try:
            task_manager.update_progress(
                task_type,
                username,
                project,
                episode=0,
                scope=job_id,
                progress=0.1,
                current_task="translating_text",
                logs=logs,
            )
            translated_text, source_language, target_language = (
                await translate_freezone_text(
                    text=text,
                    node_type=node_type,
                )
            )
            payload = {
                "translated_text": translated_text,
                "source_language": source_language,
                "target_language": target_language,
                "node_type": node_type,
            }
            out = _text_translate_output_path(project_dir, job_id)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            history_record = _record_freezone_node_history(
                project_dir=project_dir,
                canvas_id=canvas_id,
                node_id=node_id,
                task_type=task_type,
                username=username,
                project=project,
                job_id=job_id,
                status="completed",
                media_type="text",
                node_type=node_type,
                input_preview=_freezone_history_preview(text),
                prompt=text,
                result={"output_format": "json", **payload},
            )
            result = {"output_format": "json"}
            if history_record:
                result["generation_history_record"] = history_record
            task_manager.complete_task(
                task_type,
                username,
                project,
                episode=0,
                scope=job_id,
                result=result,
                current_task="completed",
                logs=["文本翻译完成"],
                metadata=metadata,
            )
        except Exception as exc:
            _record_freezone_node_history(
                project_dir=project_dir,
                canvas_id=canvas_id,
                node_id=node_id,
                task_type=task_type,
                username=username,
                project=project,
                job_id=job_id,
                status="failed",
                media_type="text",
                node_type=node_type,
                input_preview=_freezone_history_preview(text),
                prompt=text,
                error=str(exc),
            )
            task_manager.fail_task(
                task_type,
                username,
                project,
                episode=0,
                scope=job_id,
                error=str(exc),
                current_task="failed",
                logs=[f"错误: {exc}"],
                metadata=metadata,
            )

    asyncio.create_task(_runner())


def _start_freezone_text_generate_task(
    *,
    username: str,
    project: str,
    project_dir: Path,
    job_id: str,
    prompt: str,
    canvas_id: str | None = None,
    node_id: str | None = None,
) -> None:
    task_type = "freezone_text_generate"
    task_manager = get_task_manager()
    metadata = {
        "job_id": job_id,
        "canvas_id": canvas_id or "",
        "node_id": node_id or "",
    }
    task_manager.create_task(
        task_type,
        username,
        project,
        episode=0,
        scope=job_id,
        status="starting",
        metadata=metadata,
    )

    async def _runner() -> None:
        try:
            task_manager.update_progress(
                task_type,
                username,
                project,
                episode=0,
                scope=job_id,
                progress=0.1,
                current_task="generating_text",
                logs=["开始生成文本"],
            )
            model, generated_text = await generate_freezone_text(prompt=prompt)
            payload = {"generated_text": generated_text, "model": model}
            out = _text_generate_output_path(project_dir, job_id)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            history_record = _record_freezone_node_history(
                project_dir=project_dir,
                canvas_id=canvas_id,
                node_id=node_id,
                task_type=task_type,
                username=username,
                project=project,
                job_id=job_id,
                status="completed",
                media_type="text",
                input_preview=_freezone_history_preview(prompt),
                prompt=prompt,
                model=model,
                result={"output_format": "json", **payload},
            )
            result = {"output_format": "json", **payload}
            if history_record:
                result["generation_history_record"] = history_record
            task_manager.complete_task(
                task_type,
                username,
                project,
                episode=0,
                scope=job_id,
                result=result,
                current_task="completed",
                logs=["文本生成完成"],
                metadata=metadata,
            )
        except Exception as exc:
            _record_freezone_node_history(
                project_dir=project_dir,
                canvas_id=canvas_id,
                node_id=node_id,
                task_type=task_type,
                username=username,
                project=project,
                job_id=job_id,
                status="failed",
                media_type="text",
                input_preview=_freezone_history_preview(prompt),
                prompt=prompt,
                error=str(exc),
            )
            task_manager.fail_task(
                task_type,
                username,
                project,
                episode=0,
                scope=job_id,
                error=str(exc),
                current_task="failed",
                logs=[f"错误: {exc}"],
                metadata=metadata,
            )

    asyncio.create_task(_runner())


@router.post(
    "/projects/{project}/freezone/text/generate",
    response_model=FreezoneJobAcceptedResponse,
    tags=[TAG_FREEZONE_TEXT],
)
async def freezone_text_generate(
    project: str,
    body: FreezoneTextGenerateRequest,
    user: dict = Depends(get_api_user),
):
    """文本节点：根据用户要求生成可继续编辑的自由文本。"""
    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    prompt = body.prompt.strip()
    if not prompt:
        raise HTTPException(400, "prompt is required")

    # Keep a legacy estimate during rolling upgrades. Old EE reserves it at
    # enqueue time; new EE acknowledges v2 and defers to the trusted result.
    from novelvideo.utils.document_parsers import count_billable_text_chars

    legacy_billable_chars = max(1, count_billable_text_chars(prompt))

    try:
        job_id = _new_job_id()
        if ctx is not None:
            return await _enqueue_freezone_background_job(
                ctx=ctx,
                project_dir=project_dir,
                task_type="freezone_text_generate",
                job_id=job_id,
                payload={
                    "prompt": prompt,
                    "canvas_id": body.canvas_id or "",
                    "node_id": body.node_id or "",
                    "billing": {
                        "operation": "text_generate",
                        "quantity_source": "trusted_runner_result",
                        "billable_chars": legacy_billable_chars,
                        "result_billing_version": 2,
                    },
                },
            )
        _start_freezone_text_generate_task(
            username=username,
            project=project_name,
            project_dir=project_dir,
            job_id=job_id,
            prompt=prompt,
            canvas_id=body.canvas_id or None,
            node_id=body.node_id or None,
        )
    except RuntimeError as exc:
        _handle_task_start_runtime_error("failed to start text generation task", exc)
        raise HTTPException(
            503, f"failed to start text generation task: {exc}"
        ) from exc

    return _accepted_job_response(
        task_type="freezone_text_generate",
        username=username,
        project=project_name,
        job_id=job_id,
    )


@router.post(
    "/projects/{project}/freezone/text/translate",
    response_model=FreezoneJobAcceptedResponse,
    tags=[TAG_FREEZONE_TEXT],
)
async def freezone_text_translate(
    project: str,
    body: FreezoneTextTranslateRequest,
    user: dict = Depends(get_api_user),
):
    """文本工具：中英文互译，供各类节点编写提示词时直接调用。"""
    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )

    if not body.text.strip():
        raise HTTPException(400, "text is required")

    try:
        job_id = _new_job_id()
        if ctx is not None:
            return await _enqueue_freezone_background_job(
                ctx=ctx,
                project_dir=project_dir,
                task_type="freezone_text_translate",
                job_id=job_id,
                payload={
                    "text": body.text,
                    "node_type": body.node_type,
                    "canvas_id": body.canvas_id or "",
                    "node_id": body.node_id or "",
                    "billing": {
                        "billable_chars": count_billable_text_chars(body.text),
                    },
                },
            )
        _start_freezone_text_translate_task(
            username=username,
            project=project_name,
            project_dir=project_dir,
            job_id=job_id,
            text=body.text,
            node_type=body.node_type,
            canvas_id=body.canvas_id or None,
            node_id=body.node_id or None,
        )
    except RuntimeError as exc:
        _handle_task_start_runtime_error("failed to start text translate task", exc)
        raise HTTPException(503, f"failed to start text translate task: {exc}") from exc

    return _accepted_job_response(
        task_type="freezone_text_translate",
        username=username,
        project=project_name,
        job_id=job_id,
    )


def _read_freezone_text_file(path: Path) -> str:
    """读取 Freezone 文本节点的源文本文件。"""
    for encoding in ("utf-8", "utf-8-sig", "gb18030"):
        try:
            return path.read_text(encoding=encoding)
        except UnicodeDecodeError:
            continue
    raise HTTPException(400, f"unsupported text encoding: {path.name}")


def _story_script_output_path(project_dir: Path, job_id: str) -> Path:
    return outputs_dir(project_dir, "freezone_story_script") / f"{job_id}.json"


def _image_reverse_prompt_output_path(project_dir: Path, job_id: str) -> Path:
    return outputs_dir(project_dir, "freezone_image_reverse_prompt") / f"{job_id}.json"


def _image_to_blockout_output_path(project_dir: Path, job_id: str) -> Path:
    return outputs_dir(project_dir, "freezone_image_to_blockout") / job_id / "result.json"


def _video_compose_output_path(project_dir: Path, job_id: str) -> Path:
    return outputs_dir(project_dir, "freezone_video_compose") / f"{job_id}.mp4"


def _video_erase_output_path(project_dir: Path, job_id: str) -> Path:
    return outputs_dir(project_dir, "freezone_video_erase") / f"{job_id}.mp4"


def _video_upscale_output_path(project_dir: Path, job_id: str) -> Path:
    return outputs_dir(project_dir, "freezone_video_upscale") / f"{job_id}.mp4"


def _audio_separate_audio_output_path(project_dir: Path, job_id: str) -> Path:
    output_dir = outputs_dir(project_dir, "freezone_audio_separate")
    audio_path = output_dir / f"{job_id}.mp3"
    legacy_path = output_dir / f"{job_id}.m4a"
    # 历史任务产出的是 .m4a，结果查询继续可用。
    return legacy_path if not audio_path.exists() and legacy_path.exists() else audio_path


def _audio_separate_mute_video_output_path(project_dir: Path, job_id: str) -> Path:
    return outputs_dir(project_dir, "freezone_audio_separate") / f"{job_id}_mute.mp4"


def _public_freezone_video_story_result(result: dict) -> dict:
    return {
        key: value
        for key, value in result.items()
        if key not in {"output_path", "frame_paths"}
    }


def _infer_image_to_3gs_scene_id(source_path: Path, project_dir: Path) -> str:
    """Best-effort label for Freezone image→3GS jobs; it no longer controls output path."""
    try:
        parts = source_path.resolve().relative_to(project_dir.resolve()).parts
    except ValueError:
        parts = source_path.parts
    for marker in ("scenes", "director_worlds"):
        if marker in parts:
            idx = parts.index(marker)
            if idx + 1 < len(parts):
                return str(parts[idx + 1]).strip()
    return source_path.stem or "freezone"


def _copy_image_matching_existing_target(source_path: Path, target: Path) -> dict:
    """Copy image to target, preserving the existing target canvas size when present.

    Freezone outputs may use a model-friendly ratio such as 2:3, while legacy
    NovelVideo beat sketches are often trimmed grid cells like 233x383.  On push
    back, keep the whole source image and letterbox it into the existing target
    dimensions instead of cropping.
    """
    if not target.exists():
        shutil.copy2(source_path, target)
        return {"adapted": False}

    from PIL import Image, ImageOps

    with Image.open(target) as target_img:
        target_size = target_img.size
        target_mode = target_img.mode
    with Image.open(source_path) as source_img:
        source = ImageOps.exif_transpose(source_img)
        source_size = source.size
        if source_size == target_size:
            shutil.copy2(source_path, target)
            return {
                "adapted": False,
                "source_size": list(source_size),
                "target_size": list(target_size),
            }

        if target_mode in {"RGBA", "LA"}:
            canvas_mode = "RGBA"
            background = (255, 255, 255, 0)
            source = source.convert("RGBA")
        else:
            canvas_mode = "RGB"
            background = (255, 255, 255)
            source = source.convert("RGB")

        fitted = ImageOps.contain(source, target_size, Image.Resampling.LANCZOS)
        canvas = Image.new(canvas_mode, target_size, background)
        offset = (
            (target_size[0] - fitted.size[0]) // 2,
            (target_size[1] - fitted.size[1]) // 2,
        )
        canvas.paste(fitted, offset, fitted if fitted.mode == "RGBA" else None)
        save_kwargs = {"format": "PNG"} if target.suffix.lower() == ".png" else {}
        canvas.save(target, **save_kwargs)
        return {
            "adapted": True,
            "source_size": list(source_size),
            "target_size": list(target_size),
            "fitted_size": list(fitted.size),
        }


def _start_freezone_video_erase_task(
    *,
    username: str,
    project: str,
    project_dir: Path,
    job_id: str,
    source_path: Path,
    body: FreezoneVideoEraseRequest,
) -> None:
    task_type = "freezone_video_erase"
    task_manager = get_task_manager()
    task_manager.create_task(
        task_type, username, project, episode=0, scope=job_id, status="starting"
    )

    async def _runner() -> None:
        try:
            task_manager.update_progress(
                task_type,
                username,
                project,
                episode=0,
                scope=job_id,
                progress=0.05,
                current_task="analyzing_video",
                logs=["开始视频擦除处理"],
            )
            from novelvideo.freezone.jobs import run_freezone_video_erase

            output_path, meta = await run_freezone_video_erase(
                project_dir=project_dir,
                job_id=job_id,
                source_path=str(source_path),
                mode=body.mode,
                box_x=body.box_x,
                box_y=body.box_y,
                box_width=body.box_width,
                box_height=body.box_height,
            )
            task_manager.complete_task(
                task_type,
                username,
                project,
                episode=0,
                scope=job_id,
                result={
                    "output_format": "mp4",
                    "output_path": str(output_path),
                    "meta": meta,
                },
                current_task="completed",
                logs=["视频擦除完成"],
            )
        except Exception as exc:
            task_manager.fail_task(
                task_type,
                username,
                project,
                episode=0,
                scope=job_id,
                error=str(exc),
                current_task="failed",
                logs=[f"错误: {exc}"],
            )

    asyncio.create_task(_runner())


def _start_freezone_video_upscale_task(
    *,
    username: str,
    project: str,
    project_id: str,
    project_dir: Path,
    job_id: str,
    source_path: Path,
    body: FreezoneVideoUpscaleRequest,
    processing_models: dict[str, Any],
) -> None:
    task_type = "freezone_video_upscale"
    task_manager = get_task_manager()
    task_manager.create_task(
        task_type,
        username,
        project,
        episode=0,
        scope=job_id,
        status="starting",
    )

    async def _runner() -> None:
        try:
            task_manager.update_progress(
                task_type,
                username,
                project,
                episode=0,
                scope=job_id,
                progress=0.05,
                current_task="upscaling_video",
                logs=["开始视频高清处理"],
            )
            from novelvideo.freezone.jobs import run_freezone_video_upscale

            output_path, meta = await run_freezone_video_upscale(
                project_dir=project_dir,
                job_id=job_id,
                source_path=str(source_path),
                resolution=body.resolution,
                target_fps=body.target_fps,
                smart_interpolation=body.smart_interpolation,
                slowdown=body.slowdown,
                scene=body.scene,
                face_enhance=body.face_enhance,
                **processing_models,
            )
            rel = output_path.relative_to(project_dir).as_posix()
            task_manager.complete_task(
                task_type,
                username,
                project,
                episode=0,
                scope=job_id,
                result={
                    "output_format": "mp4",
                    "output_url": project_static_url(
                        project_id, rel, local_path=output_path
                    ),
                    "meta": meta,
                },
                current_task="completed",
                logs=["视频高清处理完成"],
            )
        except Exception as exc:
            task_manager.fail_task(
                task_type,
                username,
                project,
                episode=0,
                scope=job_id,
                error=str(exc),
                current_task="failed",
                logs=[f"错误: {exc}"],
            )

    asyncio.create_task(_runner())


def _start_freezone_audio_separate_task(
    *,
    username: str,
    project: str,
    project_dir: Path,
    job_id: str,
    source_path: Path,
    target_episode: int | None = None,
    target_beat: int | None = None,
) -> None:
    task_type = "freezone_audio_separate"
    task_manager = get_task_manager()
    task_manager.create_task(
        task_type, username, project, episode=0, scope=job_id, status="starting"
    )

    async def _runner() -> None:
        try:
            task_manager.update_progress(
                task_type,
                username,
                project,
                episode=0,
                scope=job_id,
                progress=0.05,
                current_task="separating_audio_video",
                logs=["开始音视频分离"],
            )
            from novelvideo.freezone.jobs import run_freezone_audio_separate

            outputs = await run_freezone_audio_separate(
                project_dir=project_dir,
                job_id=job_id,
                source_path=str(source_path),
            )
            result = {"job_id": job_id}
            if target_episode and target_beat and outputs.get("audio_path"):
                result["pushable"] = True
                result["slot_target"] = {
                    "kind": "beat_audio",
                    "episode": int(target_episode),
                    "beat": int(target_beat),
                }
            task_manager.complete_task(
                task_type,
                username,
                project,
                episode=0,
                scope=job_id,
                result=result,
                current_task="completed",
                logs=["音视频分离完成"],
            )
        except Exception as exc:
            task_manager.fail_task(
                task_type,
                username,
                project,
                episode=0,
                scope=job_id,
                error=str(exc),
                current_task="failed",
                logs=[f"错误: {exc}"],
            )

    asyncio.create_task(_runner())


def _start_freezone_audio_speech_task(
    *,
    username: str,
    clone_model: str | None = None,
    project: str,
    account_voice_username: str | None,
    project_id: str,
    project_dir: Path,
    job_id: str,
    body: FreezoneAudioSpeechRequest,
) -> None:
    task_type = "freezone_audio_speech"
    task_manager = get_task_manager()
    task_manager.create_task(
        task_type, username, project, episode=0, scope=job_id, status="starting"
    )

    async def _runner() -> None:
        store = None
        try:
            task_manager.update_progress(
                task_type,
                username,
                project,
                episode=0,
                scope=job_id,
                progress=0.05,
                current_task="preparing_audio_speech",
                logs=["开始文本生成语音"],
            )
            task_manager.update_progress(
                task_type,
                username,
                project,
                episode=0,
                scope=job_id,
                progress=0.2,
                current_task="calling_tts_provider",
                logs=["正在调用 TTS 服务"],
            )
            voice_ref_payload = body.voice_ref.model_dump() if body.voice_ref else None
            store = await make_sqlite_store(username, project)
            # 同进程执行也走同一条投射路径，好让两个入口读到的项目态形状一致。
            projector = _installed_task_projector()
            projection = None
            if projector is not None:
                built = await _build_task_projection(
                    projector,
                    store=store,
                    username=username,
                    project_name=project,
                    episode=int(body.target_episode or 0),
                    task_type=task_type,
                    extra_config={"voice_ref": voice_ref_payload},
                )
                if built is not None:
                    from novelvideo.task_backend.projection import read_projection

                    projection = read_projection({"projection": built})
            result = await generate_freezone_audio_speech(
                store=store,
                username=username,
                project=project,
                account_voice_username=account_voice_username,
                project_dir=project_dir,
                job_id=job_id,
                text=body.text,
                emotion_prompt=body.emotion_prompt,
                clone_model=clone_model,
                voice_ref=voice_ref_payload,
                speech_mode=body.speech_mode,
                preset_model=body.preset_model,
                preset_voice=body.preset_voice,
                projection=projection,
            )
            rel = result.audio_path.relative_to(project_dir).as_posix()
            audio_url = project_static_url(
                project_id, rel, local_path=result.audio_path
            )
            result_payload = {
                "url": audio_url,
                "audio_url": audio_url,
                "audio_size": result.audio_path.stat().st_size,
                "duration_ms": result.duration_ms,
                "mime_type": result.mime_type,
                "model": result.model,
                "voice_source": result.voice_source,
                "voice_sha256": result.voice_sha256,
            }
            if body.target_episode and body.target_beat:
                result_payload["pushable"] = True
                result_payload["slot_target"] = {
                    "kind": "beat_audio",
                    "episode": int(body.target_episode),
                    "beat": int(body.target_beat),
                }
            task_manager.complete_task(
                task_type,
                username,
                project,
                episode=0,
                scope=job_id,
                result=result_payload,
                current_task="completed",
                logs=["文本生成语音完成"],
            )
        except Exception as exc:
            task_manager.fail_task(
                task_type,
                username,
                project,
                episode=0,
                scope=job_id,
                error=str(exc),
                current_task="failed",
                logs=[f"错误: {exc}"],
            )
        finally:
            close = getattr(store, "close", None) if store is not None else None
            if close:
                await close()

    asyncio.create_task(_runner())


FREEZONE_AUDIO_AGE_GROUP_LABELS = {
    "child": "幼年",
    "youth": "青年",
    "middle": "中年",
    "elder": "老年",
}


def _freezone_audio_ref_payload(
    *,
    username: str,
    project: str,
    project_id: str,
    project_dir: Path,
    scope: str,
    label: str,
    path: str,
    sha256: str = "",
    updated_at: str = "",
    character_name: str = "",
    identity_id: str = "",
    identity_name: str = "",
    slot: str = "",
    age_group: str = "",
) -> dict:
    rel_path = str(path or "").strip()
    abs_path = Path(rel_path)
    if rel_path and not abs_path.is_absolute():
        abs_path = project_dir / rel_path

    try:
        exists = bool(rel_path and is_readable_audio_file(abs_path))
    except OSError:
        exists = False
    url = ""
    if exists:
        try:
            rel = abs_path.relative_to(project_dir).as_posix()
            url = project_static_url(project_id, rel, local_path=abs_path)
        except ValueError:
            url = ""

    return {
        "scope": scope,
        "label": label,
        "path": rel_path,
        "url": url,
        "exists": exists and bool(url),
        "sha256": str(sha256 or ""),
        "updated_at": str(updated_at or ""),
        "character_name": character_name,
        "identity_id": identity_id,
        "identity_name": identity_name,
        "slot": slot,
        "age_group": age_group,
    }


def _user_voice_media_url(project: str, voice_id: str) -> str:
    safe_project = str(project or "").strip()
    safe_voice_id = str(voice_id or "").strip()
    return (
        f"/api/v1/projects/{safe_project}/freezone/audio/voices/{safe_voice_id}/media"
    )


def _attach_user_voice_media_urls(project: str, voices: list[dict]) -> list[dict]:
    out: list[dict] = []
    for item in voices:
        voice = dict(item)
        voice_id = str(voice.get("voice_id") or "").strip()
        if voice_id and voice.get("exists"):
            voice["url"] = _user_voice_media_url(project, voice_id)
        else:
            voice["url"] = ""
        out.append(voice)
    return out


def _freezone_character_audio_refs(
    *,
    username: str,
    project: str,
    project_id: str,
    project_dir: Path,
    character,
) -> dict:
    character_name = str(getattr(character, "name", "") or "")
    voices = [
        _freezone_audio_ref_payload(
            username=username,
            project=project,
            project_id=project_id,
            project_dir=project_dir,
            scope="character_default",
            label=f"{character_name} · 默认声线",
            path=str(getattr(character, "reference_audio_path", "") or ""),
            sha256=str(getattr(character, "reference_audio_sha256", "") or ""),
            updated_at=str(getattr(character, "reference_audio_updated_at", "") or ""),
            character_name=character_name,
            slot="default",
            age_group=str(getattr(character, "age_group", "") or ""),
        )
    ]

    samples = getattr(character, "voice_samples_by_age_group", None) or {}
    if isinstance(samples, dict):
        for slot, slot_label in FREEZONE_AUDIO_AGE_GROUP_LABELS.items():
            entry = samples.get(slot)
            if not isinstance(entry, dict):
                entry = {}
            voices.append(
                _freezone_audio_ref_payload(
                    username=username,
                    project=project,
                    project_id=project_id,
                    project_dir=project_dir,
                    scope="character_age_group",
                    label=f"{character_name} · {slot_label}声线",
                    path=str(entry.get("path", "") or ""),
                    sha256=str(entry.get("sha256", "") or ""),
                    updated_at=str(entry.get("updated_at", "") or ""),
                    character_name=character_name,
                    slot=slot,
                    age_group=slot,
                )
            )

    identities = []
    for identity in list(getattr(character, "identities", None) or []):
        identity_id = str(getattr(identity, "identity_id", "") or "")
        identity_name = str(getattr(identity, "identity_name", "") or "")
        age_group = str(getattr(identity, "age_group", "") or "")
        direct = _freezone_audio_ref_payload(
            username=username,
            project=project,
            project_id=project_id,
            project_dir=project_dir,
            scope="identity",
            label=f"{character_name} · {identity_name or identity_id}声线",
            path=str(getattr(identity, "reference_audio_path", "") or ""),
            sha256=str(getattr(identity, "reference_audio_sha256", "") or ""),
            updated_at=str(getattr(identity, "reference_audio_updated_at", "") or ""),
            character_name=character_name,
            identity_id=identity_id,
            identity_name=identity_name,
            age_group=age_group,
        )
        resolved = resolve_character_voice(
            project_dir=project_dir,
            character=character,
            identity=identity,
        )
        resolved_path = ""
        if resolved.audio_path is not None:
            try:
                resolved_path = resolved.audio_path.relative_to(project_dir).as_posix()
            except ValueError:
                resolved_path = str(resolved.audio_path)
        direct["resolved"] = (
            _freezone_audio_ref_payload(
                username=username,
                project=project,
                project_id=project_id,
                project_dir=project_dir,
                scope="identity_resolved",
                label=f"{character_name} · {identity_name or identity_id}实际声线",
                path=resolved_path,
                sha256=resolved.sha256,
                character_name=character_name,
                identity_id=identity_id,
                identity_name=identity_name,
                slot=resolved.tier or "",
                age_group=age_group,
            )
            if resolved.audio_path is not None
            else None
        )
        identities.append(direct)

    available_count = sum(1 for item in voices if item["exists"])
    for item in identities:
        if item["exists"]:
            available_count += 1
        resolved = item.get("resolved")
        if isinstance(resolved, dict) and resolved.get("exists"):
            available_count += 1

    return {
        "character_name": character_name,
        "is_main": bool(getattr(character, "is_main", False)),
        "age_group": str(getattr(character, "age_group", "") or ""),
        "voices": voices,
        "identities": identities,
        "available_count": available_count,
    }


@router.get(
    "/projects/{project}/freezone/audio/references",
    tags=[TAG_FREEZONE_AUDIO],
)
async def freezone_audio_references(
    project: str,
    user: dict = Depends(get_api_user),
):
    """获取 Freezone 音频节点可用的账号级音色、项目解说人与角色参考音频。"""
    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user, required_role="viewer")
    )
    narrator_descriptor = load_narrator_reference_audio_from_state_dir(ctx.state_dir)
    narration_style = load_effective_narration_style_for_voice_from_state_dir(
        ctx.state_dir
    )
    requester_username = ctx.requester_username or username
    user_voices = _attach_user_voice_media_urls(
        project,
        await asyncio.to_thread(list_user_audio_voices, requester_username),
    )

    store = (
        await make_sqlite_store_for_context(ctx)
        if ctx is not None
        else await make_sqlite_store(username, project_name)
    )
    try:
        characters = list(await store.list_characters())
    finally:
        close = getattr(store, "close", None)
        if close:
            await close()

    narrator = await asyncio.to_thread(
        _freezone_audio_ref_payload,
        username=username,
        project=project_name,
        project_id=ctx.project_id,
        project_dir=project_dir,
        scope="project_narrator",
        label="项目解说人声线",
        path=narrator_descriptor.get("path", ""),
        sha256=narrator_descriptor.get("sha256", ""),
        updated_at=narrator_descriptor.get("updated_at", ""),
    )
    character_payloads = list(
        await asyncio.gather(
            *(
                asyncio.to_thread(
                    _freezone_character_audio_refs,
                    username=username,
                    project=project_name,
                    project_id=ctx.project_id,
                    project_dir=project_dir,
                    character=character,
                )
                for character in characters
            )
        )
    )
    available = [narrator] if narrator["exists"] else []
    available.extend(item for item in user_voices if item["exists"])
    for character in character_payloads:
        available.extend(item for item in character["voices"] if item["exists"])
        for item in character["identities"]:
            if item["exists"]:
                available.append(item)
            resolved = item.get("resolved")
            if isinstance(resolved, dict) and resolved.get("exists"):
                available.append(resolved)

    return {
        "ok": True,
        "data": {
            "narration_style": narration_style,
            "narrator": narrator,
            "characters": character_payloads,
            "user_voices": user_voices,
            "available": available,
        },
    }


@router.post(
    "/projects/{project}/freezone/audio/voices",
    tags=[TAG_FREEZONE_AUDIO],
)
async def create_freezone_audio_voice(
    project: str,
    file: Annotated[
        UploadFile, File(description="参考音频文件，支持 mp3/wav/m4a/aac/ogg/webm")
    ],
    name: Annotated[str, Form(description="音色名称，用于音色选择弹窗展示")] = "",
    user: dict = Depends(get_api_user),
):
    """创建账号级“我的音色”。

    这个接口不会写入项目解说人、角色默认声线、年龄段声线或身份声线；
    它只把参考音频保存到账号级 Freezone 音色库。生成音频时传
    `voice_ref={"scope":"user_custom","voice_id":"..."}` 即可使用。
    """
    ctx, username, _project_name, _project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    username = (
        ctx.requester_username
        if ctx is not None and ctx.requester_username
        else username
    )
    content = await file.read()
    try:
        voice = await asyncio.to_thread(
            create_user_audio_voice,
            username=username,
            name=name or Path(file.filename or "").stem,
            filename=file.filename,
            content=content,
            mime_type=file.content_type or "",
            auto_rename=True,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    voice = _attach_user_voice_media_urls(project, [voice])[0]

    return {"ok": True, "data": voice}


@router.delete(
    "/projects/{project}/freezone/audio/voices/{voice_id}",
    tags=[TAG_FREEZONE_AUDIO],
)
async def delete_freezone_audio_voice(
    project: str,
    voice_id: str,
    user: dict = Depends(get_api_user),
):
    """删除账号级“我的音色”。已引用它的节点需要重新选择音色。"""
    ctx, username, _project_name, _project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    username = (
        ctx.requester_username
        if ctx is not None and ctx.requester_username
        else username
    )
    try:
        deleted = await asyncio.to_thread(delete_user_audio_voice, username, voice_id)
    except (OSError, ValueError) as exc:
        raise HTTPException(500, "删除音色失败，请重试") from exc
    if not deleted:
        raise HTTPException(404, "音色不存在或已删除")
    return {"ok": True, "data": {"voice_id": voice_id}}


async def save_generated_freezone_audio_voice(
    project: str,
    body: SaveUserVoiceRequest,
    user: dict = Depends(get_api_user),
):
    ctx, _, _, _, _ = await _resolve_freezone_project(project, user)
    username = ctx.requester_username
    if not username:
        raise CandidateStorageError("voice_design_forbidden")
    storage = VoiceDesignStorage(ctx)
    request_id, candidate_id = str(body.save_request_id), str(body.candidate_id)
    identity = {
        "key": f"{ctx.project_id}/{ctx.requester_user_id}/{request_id}",
        "candidate_id": candidate_id,
        "name": body.name,
    }

    def publish():
        receipt = storage.receipt(request_id, "account")
        if receipt and (receipt["candidate_id"], receipt["target"]) != (
            candidate_id,
            body.name,
        ):
            raise CandidateStorageError("idempotency_conflict")
        if receipt and receipt["result"] is not None:
            voice = receipt["result"]
        else:
            try:
                voice = recover_user_audio_voice_save(username, identity)
                if voice is None:
                    candidate = _required_candidate(storage, candidate_id)
                    if candidate["status"] != "ready":
                        raise CandidateStorageError("candidate_not_ready")
                    path = storage.output_path(candidate_id)
                    try:
                        content = path.read_bytes()
                    except FileNotFoundError:
                        raise CandidateStorageError("candidate_audio_missing") from None
                    if hashlib.sha256(content).hexdigest() != candidate["sha256"]:
                        raise CandidateStorageError("candidate_persist_failed")
                    if user_audio_voice_name_taken(username, body.name):
                        raise CandidateStorageError("voice_name_taken")
                    storage.save_receipt(
                        request_id, candidate_id, "account", body.name, None
                    )
                    # The worker completes publication even if its HTTP caller disconnects.
                    voice = create_user_audio_voice(
                        username=username,
                        name=body.name,
                        filename="candidate.mp3",
                        content=content,
                        mime_type="audio/mpeg",
                        save_identity=identity,
                    )
                storage.save_receipt(
                    request_id, candidate_id, "account", body.name, voice
                )
            except DuplicateVoiceNameError:
                raise CandidateStorageError("voice_name_taken") from None
            except (OSError, ValueError):
                raise CandidateStorageError("save_failed") from None
        return voice

    async with persistent_voice_lock(storage.db_path.with_suffix(".save.lock")):
        voice = await run_voice_media_operation(publish)

    return {"ok": True, "data": _attach_user_voice_media_urls(project, [voice])[0]}


router.add_api_route(
    "/projects/{project}/freezone/audio/voices/save-generated",
    save_generated_freezone_audio_voice,
    methods=["POST"],
    response_model=UserVoiceResponse,
    route_class_override=VoiceDesignRoute,
    tags=[TAG_FREEZONE_AUDIO],
)


@router.get(
    "/projects/{project}/freezone/audio/voices/{voice_id}/media",
    tags=[TAG_FREEZONE_AUDIO],
)
async def get_freezone_audio_voice_media(
    project: str,
    voice_id: str,
    user: dict = Depends(get_api_user),
):
    ctx, username, _project_name, _project_dir, _output_dir = (
        await _resolve_freezone_project(project, user, required_role="viewer")
    )
    username = (
        ctx.requester_username
        if ctx is not None and ctx.requester_username
        else username
    )
    try:
        resolved = await asyncio.to_thread(resolve_user_audio_voice, username, voice_id)
    except OSError as exc:
        raise HTTPException(404, VOICE_FILE_UNREADABLE_MESSAGE) from exc
    except RuntimeError as exc:
        raise HTTPException(404, str(exc)) from exc
    return FileResponse(path=str(resolved.audio_path))


def _resolve_story_script_character_refs(
    character_refs: list[FreezoneStoryScriptCharacterRef],
    project_dir: Path,
) -> tuple[list[dict], list[str]]:
    """把角色参考拆成「给模型的角色卡」和「本地图片路径」。

    外链或解析不出本地文件的图片仍然保留在角色卡里（回填 URL 时照样能用），
    只是不会作为附件送进视觉模型。
    """
    refs: list[dict] = []
    image_paths: list[str] = []
    for ref in character_refs:
        refs.append(ref.model_dump())
        image_url = (ref.image_url or "").strip()
        if not image_url:
            continue
        try:
            path = resolve_static_url_to_path(image_url, project_dir)
        except ValueError:
            continue
        if path.exists():
            image_paths.append(path.as_posix())
    return refs, image_paths


def _start_freezone_story_script_task(
    *,
    username: str,
    project: str,
    project_dir: Path,
    job_id: str,
    source_text: str,
    prompt: str,
    model: str,
    canvas_id: str | None = None,
    node_id: str | None = None,
    character_refs: list[dict] | None = None,
    character_image_paths: list[str] | None = None,
) -> None:
    task_type = "freezone_story_script"
    task_manager = get_task_manager()
    metadata = {
        "job_id": job_id,
        "canvas_id": canvas_id or "",
        "node_id": node_id or "",
        "model": model,
    }
    task_manager.create_task(
        task_type,
        username,
        project,
        episode=0,
        scope=job_id,
        status="starting",
        metadata=metadata,
    )

    async def _runner() -> None:
        logs = ["开始生成故事脚本"]
        try:
            task_manager.update_progress(
                task_type,
                username,
                project,
                episode=0,
                scope=job_id,
                progress=0.1,
                current_task="generating_story_script",
                logs=logs,
            )
            if character_image_paths:
                # 有角色参考图就走视觉模型，让角色描述照着图写；
                # 纯文本模式仍走原来的 story-script 文本别名。
                data = await generate_freezone_story_script_with_vision(
                    character_image_paths=character_image_paths,
                    source_text=source_text,
                    prompt=prompt,
                    character_refs=character_refs,
                )
            else:
                data = await generate_freezone_story_script(
                    source_text=source_text,
                    prompt=prompt,
                    model=model,
                    character_refs=character_refs,
                )
            bind_story_script_assets(data, character_refs=character_refs)
            out = _story_script_output_path(project_dir, job_id)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(
                json.dumps(data.model_dump(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            data_payload = data.model_dump()
            history_record = _record_freezone_node_history(
                project_dir=project_dir,
                canvas_id=canvas_id,
                node_id=node_id,
                task_type=task_type,
                username=username,
                project=project,
                job_id=job_id,
                status="completed",
                media_type="text",
                model=model,
                prompt=prompt,
                source_text_preview=_freezone_history_preview(source_text),
                row_count=len(data_payload.get("rows") or []),
                result={"output_format": "json", **data_payload},
            )
            result = {"output_format": "json"}
            if history_record:
                result["generation_history_record"] = history_record
            task_manager.complete_task(
                task_type,
                username,
                project,
                episode=0,
                scope=job_id,
                result=result,
                current_task="completed",
                logs=["故事脚本生成完成"],
                metadata=metadata,
            )
        except Exception as exc:
            _record_freezone_node_history(
                project_dir=project_dir,
                canvas_id=canvas_id,
                node_id=node_id,
                task_type=task_type,
                username=username,
                project=project,
                job_id=job_id,
                status="failed",
                media_type="text",
                model=model,
                prompt=prompt,
                source_text_preview=_freezone_history_preview(source_text),
                error=str(exc),
            )
            task_manager.fail_task(
                task_type,
                username,
                project,
                episode=0,
                scope=job_id,
                error=str(exc),
                current_task="failed",
                logs=[f"错误: {exc}"],
                metadata=metadata,
            )

    asyncio.create_task(_runner())


@router.post(
    "/projects/{project}/freezone/text/story-script",
    response_model=FreezoneJobAcceptedResponse,
    tags=[TAG_FREEZONE_TEXT],
)
async def freezone_story_script_generate(
    project: str,
    body: FreezoneStoryScriptGenerateRequest,
    user: dict = Depends(get_api_user),
):
    """文本工具：根据上传剧本内容生成结构化故事脚本表。"""
    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )

    source_text = body.source_text.strip()
    if not source_text and body.source_url:
        try:
            source_path = await _resolve_media_path(body.source_url, project_dir)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not source_path.exists():
            raise HTTPException(404, f"source not found: {source_path}")
        source_text = _read_freezone_text_file(source_path).strip()

    video_path: Path | None = None
    if body.video_url:
        try:
            video_path = await _resolve_media_path(body.video_url, project_dir)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not video_path.exists():
            raise HTTPException(404, f"video not found: {video_path}")

    character_refs, character_image_paths = await asyncio.to_thread(
        _resolve_story_script_character_refs,
        body.character_refs, project_dir
    )

    # 视频 / 角色图本身就是主输入，这时不再强制要求剧本文本
    # （issue #207：以前只认 source_text，前端只好把提示词当剧本塞进来）。
    if not source_text and video_path is None and not character_image_paths:
        raise HTTPException(
            400, "source_text, source_url, video_url or character_refs is required"
        )

    try:
        job_id = _new_job_id()
        if ctx is not None:
            return await _enqueue_freezone_background_job(
                ctx=ctx,
                project_dir=project_dir,
                task_type="freezone_story_script",
                job_id=job_id,
                payload={
                    "source_text": source_text,
                    "prompt": body.prompt,
                    "model": body.model,
                    "canvas_id": body.canvas_id or "",
                    "node_id": body.node_id or "",
                    "billing": {
                        "billable_chars": count_billable_text_chars(
                            f"{source_text}\n{body.prompt}"
                        ),
                    },
                    "video_path": video_path.as_posix() if video_path else "",
                    "duration_sec": body.duration_sec,
                    "max_frames": body.max_frames,
                    "scene_threshold": body.scene_threshold,
                    "character_refs": character_refs,
                    "character_image_paths": character_image_paths,
                },
            )
        if video_path is not None:
            # 抽帧要落盘并生成 /static 地址，没有 ProjectContext 就拼不出 URL。
            # 与 analyze-video-story 等视频任务保持一致的前置要求。
            _raise_project_context_required("freezone_story_script")
        _start_freezone_story_script_task(
            username=username,
            project=project_name,
            project_dir=project_dir,
            job_id=job_id,
            source_text=source_text,
            prompt=body.prompt,
            model=body.model,
            canvas_id=body.canvas_id or None,
            node_id=body.node_id or None,
            character_refs=character_refs,
            character_image_paths=character_image_paths,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except RuntimeError as exc:
        _handle_task_start_runtime_error("failed to start story script task", exc)
        raise HTTPException(503, f"failed to start story script task: {exc}") from exc

    return _accepted_job_response(
        task_type="freezone_story_script",
        username=username,
        project=project_name,
        job_id=job_id,
    )


def _start_freezone_image_reverse_prompt_task(
    *,
    username: str,
    project: str,
    project_dir: Path,
    job_id: str,
    source_path: Path,
    instruction: str = "",
    canvas_id: str | None = None,
    node_id: str | None = None,
) -> None:
    task_type = "freezone_image_reverse_prompt"
    task_manager = get_task_manager()
    metadata = {
        "job_id": job_id,
        "canvas_id": canvas_id or "",
        "node_id": node_id or "",
        "source_path": source_path.as_posix(),
    }
    task_manager.create_task(
        task_type,
        username,
        project,
        episode=0,
        scope=job_id,
        status="starting",
        metadata=metadata,
    )

    async def _runner() -> None:
        logs = ["开始反推图片提示词"]
        try:
            task_manager.update_progress(
                task_type,
                username,
                project,
                episode=0,
                scope=job_id,
                progress=0.1,
                current_task="reverse_prompting_image",
                logs=logs,
            )
            prompt = await reverse_prompt_from_image(
                image_path=source_path,
                instruction=instruction,
            )
            out = _image_reverse_prompt_output_path(project_dir, job_id)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(
                json.dumps({"prompt": prompt}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            history_record = _record_freezone_node_history(
                project_dir=project_dir,
                canvas_id=canvas_id,
                node_id=node_id,
                task_type=task_type,
                username=username,
                project=project,
                job_id=job_id,
                status="completed",
                media_type="text",
                source_path=str(source_path),
                result={"output_format": "json", "prompt": prompt},
            )
            result = {"output_format": "json"}
            if history_record:
                result["generation_history_record"] = history_record
            task_manager.complete_task(
                task_type,
                username,
                project,
                episode=0,
                scope=job_id,
                result=result,
                current_task="completed",
                logs=["图片提示词反推完成"],
                metadata=metadata,
            )
        except Exception as exc:
            _record_freezone_node_history(
                project_dir=project_dir,
                canvas_id=canvas_id,
                node_id=node_id,
                task_type=task_type,
                username=username,
                project=project,
                job_id=job_id,
                status="failed",
                media_type="text",
                source_path=str(source_path),
                error=str(exc),
            )
            task_manager.fail_task(
                task_type,
                username,
                project,
                episode=0,
                scope=job_id,
                error=str(exc),
                current_task="failed",
                logs=[f"错误: {exc}"],
                metadata=metadata,
            )

    asyncio.create_task(_runner())


# ============================================================
# 视频处理：文生视频 / 运镜模板 / 角色库
# ============================================================


async def _ee_media_model_catalog(media_type: str) -> list[dict[str, Any]] | None:
    """Use EE catalog or the CE-local catalog when custom NewAPI is active."""
    from novelvideo.ports.registry import PortNotRegistered, get_port

    try:
        catalog = get_port("media_model_catalog")
    except PortNotRegistered:
        from novelvideo.model_gateway_settings import (
            MODE_CUSTOM,
            MODE_HYBRID,
            get_ce_media_model_catalog,
            get_effective_newapi_config,
            get_official_media_model_catalog,
        )
        from novelvideo.shared.runtime_env import is_ce_effective

        if is_ce_effective():
            mode = get_effective_newapi_config().mode
            if media_type in {"image", "video"}:
                # Canvas choices and picker guides belong to a single catalog.
                # Hybrid may route an official video ID locally, not add new choices.
                if mode == MODE_CUSTOM:
                    return get_ce_media_model_catalog(media_type)
                return get_official_media_model_catalog(media_type)
            if mode == MODE_CUSTOM:
                return _merge_media_model_catalog_defaults(
                    _static_media_model_catalog(media_type),
                    get_ce_media_model_catalog(media_type, include_disabled=True),
                )
            if mode == MODE_HYBRID:
                local = get_ce_media_model_catalog(
                    media_type,
                    provider="comfyui",
                    include_disabled=True,
                )
                return _merge_media_model_catalog_defaults(
                    _static_media_model_catalog(media_type),
                    local,
                )
            return get_official_media_model_catalog(media_type)
        return None
    return await catalog.list_models(media_type)


async def _scoped_media_model_catalog(
    media_type: str,
    *,
    requester_user_id: str,
) -> list[dict[str, Any]] | None:
    """Read the catalog for the authenticated user without accepting an org id.

    CE supplies only the trusted user id resolved by ``ProjectContext``. EE owns
    the user-to-organization decision and the effective visibility expression.
    A registered control-plane catalog must support the scoped method; silently
    falling back to the platform-wide list would turn an integration mismatch
    into a tenant-isolation bypass.
    """
    from typing import cast

    from novelvideo.ports.media_model_catalog import MediaModelCatalogPort
    from novelvideo.ports.registry import PortNotRegistered, get_port

    try:
        catalog = cast(MediaModelCatalogPort, get_port("media_model_catalog"))
    except PortNotRegistered:
        entries = await _ee_media_model_catalog(media_type)
    else:
        clean_user_id = str(requester_user_id or "").strip()
        if not clean_user_id:
            raise HTTPException(401, "无法确认当前用户身份")
        try:
            entries = await catalog.list_models_for_user(media_type, user_id=clean_user_id)
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001 - cross-edition port boundary
            code = str(getattr(exc, "code", "") or "")
            if code == "MEDIA_MODEL_SCOPE_DENIED":
                raise HTTPException(403, "当前账号无权使用媒体模型") from None
            logger.exception("failed to resolve scoped media model catalog")
            raise HTTPException(503, "媒体模型目录暂不可用，请稍后重试") from None

    if media_type == "video" and entries is not None:
        # Stored CE/EE catalogs can predate retirement. Filter by the execution
        # identity (never the display label); listing and submission share this read.
        return [
            item for item in entries
            if not is_retired_video_node_model(
                item.get("apiModel") or item.get("api_model")
                or item.get("gatewayModel") or item.get("gateway_model") or item.get("id")
            )
        ]
    return entries


_MEDIA_TYPE_LABELS = {"image": "图片", "video": "视频", "blockout": "白模"}


def _media_model_catalog_is_authoritative() -> bool:
    """EE 注册了目录端口时，目录说了算；CE 自己管模型表，没有组织策略要执行。"""
    from novelvideo.ports.registry import PortNotRegistered, get_port

    try:
        get_port("media_model_catalog")
    except PortNotRegistered:
        return False
    return True


_SERVER_MANAGED_MEDIA_MODEL_PARAMETER_KEYS = frozenset({"thinking_level"})


def _public_media_model_catalog(
    catalog: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Hide provider tuning owned by the server from canvas model controls."""
    result: list[dict[str, Any]] = []
    for entry in catalog:
        public_entry = dict(entry)
        request = entry.get("request")
        if isinstance(request, dict):
            public_request = dict(request)
            parameters = request.get("parameters")
            if isinstance(parameters, list):
                public_request["parameters"] = [
                    dict(parameter)
                    for parameter in parameters
                    if isinstance(parameter, dict)
                    and str(parameter.get("key") or "")
                    not in _SERVER_MANAGED_MEDIA_MODEL_PARAMETER_KEYS
                ]
            public_entry["request"] = public_request
        result.append(public_entry)
    return result


def _media_model_unavailable(
    media_type: str, catalog: list[dict[str, Any]]
) -> HTTPException:
    media_label = _MEDIA_TYPE_LABELS.get(media_type, "媒体")
    detail = (
        f"当前没有可用的{media_label}模型，请联系管理员或刷新后重试"
        if not catalog
        else "该媒体模型未对当前组织开放、已停用或不存在，请刷新后选择其他模型"
    )
    return HTTPException(409, detail)


async def _require_scoped_media_model(
    media_type: str,
    requested: str | None,
    *,
    requester_user_id: str,
) -> dict[str, Any] | None:
    """Recheck model visibility immediately before billing and enqueueing."""
    if not _media_model_catalog_is_authoritative():
        # Community Edition owns its local model map and has no organization
        # policy to enforce. Keep its existing submission behavior unchanged.
        return None
    catalog = await _scoped_media_model_catalog(
        media_type,
        requester_user_id=requester_user_id,
    )
    if catalog is None:
        return None
    clean_requested = str(requested or "").strip()
    entry = next(
        (
            item
            for item in catalog
            if clean_requested in _catalog_entry_identifiers(item)
        ),
        None,
    )
    if entry is None:
        raise _media_model_unavailable(media_type, catalog)
    return entry


def _static_media_model_catalog(media_type: str) -> list[dict[str, Any]]:
    from novelvideo.model_gateway_settings import get_official_media_model_catalog

    return get_official_media_model_catalog(media_type)


def _merge_media_model_catalog_defaults(
    defaults: list[dict[str, Any]], configured: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Overlay CE mappings on the existing mainline capabilities."""
    merged: list[dict[str, Any]] = []
    consumed: set[int] = set()
    for base in defaults:
        base_id = _catalog_entry_id(base)
        match_index = next(
            (
                index
                for index, item in enumerate(configured)
                if index not in consumed
                and base_id
                and _catalog_entry_id(item) == base_id
            ),
            None,
        )
        if match_index is None:
            merged.append(base)
            continue
        consumed.add(match_index)
        override = configured[match_index]
        if override.get("enabled") is not False:
            merged.append({**base, **override})
    merged.extend(
        item
        for index, item in enumerate(configured)
        if index not in consumed and item.get("enabled") is not False
    )
    return merged


def _catalog_entry_identifiers(entry: dict[str, Any]) -> set[str]:
    """Return new and legacy identifiers accepted at the API boundary."""
    identifiers = {
        str(entry.get("catalogId") or ""),
        str(entry.get("catalog_id") or ""),
        str(entry.get("id") or ""),
        str(entry.get("apiModel") or ""),
        str(entry.get("api_model") or ""),
        str(entry.get("gatewayModel") or ""),
        str(entry.get("gateway_model") or ""),
    }
    aliases = entry.get("aliases")
    if isinstance(aliases, list):
        identifiers.update(str(alias) for alias in aliases)
    return {identifier for identifier in identifiers if identifier}


def _catalog_entry_id(entry: dict[str, Any] | None) -> str:
    if not entry:
        return ""
    return str(entry.get("catalogId") or entry.get("catalog_id") or "").strip()


def _catalog_image_execution_selection(
    entry: dict[str, Any] | None,
    *,
    requested_provider: str | None,
    requested_model: str | None,
) -> tuple[str | None, str | None]:
    """Derive both execution and billing identity from one catalog row."""
    if entry is None:
        return requested_provider, requested_model

    provider = str(entry.get("providerId") or entry.get("provider") or "").strip()
    model = str(
        entry.get("apiModel")
        or entry.get("api_model")
        or entry.get("gatewayModel")
        or entry.get("gateway_model")
        or ""
    ).strip()
    if not provider or not model:
        raise HTTPException(
            400, "configured media model is missing provider or gateway model"
        )

    clean_provider = str(requested_provider or "").strip()
    if clean_provider and clean_provider.casefold() != provider.casefold():
        raise HTTPException(400, "model provider does not match configured media model")

    clean_model = str(requested_model or "").strip()
    if clean_model and clean_model not in _catalog_entry_identifiers(entry):
        raise HTTPException(400, "model does not match configured media model")
    return provider, model


async def _resolve_catalog_request(
    media_type: str,
    model: str | None,
    model_params: dict[str, Any] | None,
    *,
    mode: str | None = None,
    requester_user_id: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None]:
    requested = str(model or "").strip()
    catalog = (
        await _scoped_media_model_catalog(
            media_type,
            requester_user_id=requester_user_id,
        )
        if requester_user_id is not None
        else await _ee_media_model_catalog(media_type)
    )
    entry = next(
        (
            item
            for item in catalog or []
            if requested in _catalog_entry_identifiers(item)
        ),
        None,
    )
    if entry is None:
        # In EE the catalog is authoritative. Never fall back to CE's static
        # model map when no enabled model matches the submitted identifier.
        if catalog is not None and requested:
            raise _media_model_unavailable(media_type, catalog)
        if model_params:
            raise HTTPException(
                400, "model parameters require a configured media model"
            )
        return {}, {}, None
    try:
        full_schema = validate_media_request_schema(entry.get("request"))
        expected_endpoint = media_model_request_endpoint(media_type)
        if full_schema and full_schema.get("endpoint") != expected_endpoint:
            raise MediaModelSchemaError(f"endpoint must be {expected_endpoint}")
        schema = media_request_schema_for_mode(full_schema, mode)
        active_keys = {
            str(parameter["key"]) for parameter in schema.get("parameters") or []
        }
        defined_keys = {
            str(parameter["key"]) for parameter in full_schema.get("parameters") or []
        }
        server_managed_keys = (
            defined_keys & _SERVER_MANAGED_MEDIA_MODEL_PARAMETER_KEYS
        )
        filtered_params = {
            key: value
            for key, value in (model_params or {}).items()
            if key not in server_managed_keys
            and (key in active_keys or key not in defined_keys)
        }
        if media_type == "image" and entry.get("qualityOptions"):
            schema = {**schema, "includeQuality": True}
        if media_type == "image" and entry.get("minPixels") is not None:
            schema = {**schema, "minPixels": entry["minPixels"]}
        if media_type == "image" and entry.get("ratioOptions"):
            schema = {**schema, "ratioOptions": entry["ratioOptions"]}
        values = validate_media_model_params(schema, filtered_params)
    except MediaModelSchemaError as exc:
        raise HTTPException(400, str(exc)) from exc
    return schema, values, entry


def _catalog_mode_enabled(
    capabilities: dict[str, Any] | None, mode: str
) -> bool | None:
    if capabilities is None:
        return None
    modes = capabilities.get("supportedModes") or []
    return mode in modes


def _require_catalog_video_mode(
    capabilities: dict[str, Any] | None,
    mode: str,
) -> None:
    normalized = normalize_media_model_mode(mode)
    if _catalog_mode_enabled(capabilities, normalized) is False:
        raise HTTPException(400, f"this model does not support {normalized} mode")


def _catalog_resolution_options(
    capabilities: dict[str, Any] | None,
) -> list[str] | None:
    if not capabilities:
        return None
    options = capabilities.get("resolutionOptions")
    if not isinstance(options, list):
        return None
    normalized = [str(option).strip() for option in options if str(option).strip()]
    return normalized or None


def _catalog_ratio_options(capabilities: dict[str, Any] | None) -> list[str] | None:
    if not capabilities:
        return None
    options = capabilities.get("ratioOptions")
    if not isinstance(options, list):
        return None
    normalized = [str(option).strip() for option in options if str(option).strip()]
    return normalized or None


def _image_animate_ratio_options(
    model: str, capabilities: dict[str, Any] | None
) -> list[str] | None:
    # Only fill a missing field on an already-authorized catalog entry. Explicit
    # restrictions (including empty/auto-only lists) remain authoritative.
    if capabilities is None or "ratioOptions" in capabilities:
        return _catalog_ratio_options(capabilities)
    from novelvideo.model_gateway_settings import get_bundled_media_model_catalog

    identifier = str(
        capabilities.get("gatewayModel") or capabilities.get("gateway_model") or model
    )
    entry = next(
        (
            item
            for item in get_bundled_media_model_catalog("video")
            if identifier in _catalog_entry_identifiers(item)
        ),
        None,
    )
    return _catalog_ratio_options(entry)


def _catalog_reference_limits(
    capabilities: dict[str, Any] | None,
    *,
    image_default: int,
    video_default: int,
    audio_default: int,
    file_default: int = 0,
    link_default: int = 0,
) -> dict[str, int]:
    def _limit(key: str, default: int) -> int:
        value = capabilities.get(key) if capabilities else None
        return value if type(value) is int and value >= 0 else default

    return {
        "image": _limit("referenceImageMax", image_default),
        "video": _limit("referenceVideoMax", video_default),
        "audio": _limit("referenceAudioMax", audio_default),
        "file": _limit("referenceFileMax", file_default),
        "link": _limit("referenceLinkMax", link_default),
    }


def _catalog_reference_duration_bounds(
    capabilities: dict[str, Any] | None,
    media: str,
) -> tuple[float | None, float | None, float | None, float | None]:
    prefix = "referenceAudio" if media == "audio" else "referenceVideo"

    def _duration(suffix: str) -> float | None:
        value = capabilities.get(f"{prefix}{suffix}") if capabilities else None
        if type(value) in (int, float) and math.isfinite(value) and value > 0:
            return float(value)
        return None

    return (
        _duration("MinSeconds"),
        _duration("MaxSeconds"),
        _duration("TotalMinSeconds"),
        _duration("TotalMaxSeconds"),
    )


def _catalog_audio_total_duration_max(
    capabilities: dict[str, Any] | None,
) -> float | None:
    """目录里配的全能参考音频**总时长**上限（秒），没配返回 None。

    与 `_catalog_reference_limits` 同一套「目录优先」的口径，只是这里允许小数
    （15.2 本身就不是整数）。非正数 / 非数字 / inf / nan 一律当没配——写入侧
    `media_model_request_schema` 已经挡了这些，但目录条目也可能是那道校验存在之前落的库，
    读出来再挡一次才不会让 inf 静默关掉整个上限。

    刻意**不在这里兜底**成 15.2：调用方要靠「有没有配」来决定这个模型该不该受管，
    在这里默默返回 15.2 就分不清「管理员配了 15.2」和「压根没配」。
    """
    return _catalog_reference_duration_bounds(capabilities, "audio")[3]


async def _probe_reference_audio_seconds(path: str) -> float | None:
    """ffprobe 读音频时长，读不出返回 None（校验器会跳过这条）。

    不能改用 `utils.media_io.get_audio_duration`：它探测失败时返回 **5.0**，一个正好
    合法的值，会把兜底变成静默放行。这里要的就是「不知道」和「知道」分得清。
    """
    from novelvideo.seedance2_i2v.character_voice_storage import (
        probe_voice_sample_duration_seconds,
    )
    from novelvideo.utils.async_ops import call_blocking

    try:
        return float(await call_blocking(probe_voice_sample_duration_seconds, path))
    except Exception as exc:  # ffprobe 缺失 / 文件损坏 / 权限，都只是「测不出」
        logger.warning(
            "[freezone] reference audio duration probe failed: %s (%s)", path, exc
        )
        return None


async def _validate_catalog_reference_audio_items(
    reference_items: list[dict[str, str]],
    *,
    capabilities: dict[str, Any] | None,
    backend: str,
) -> None:
    """按媒体目录校验参考音频时长；旧 Seedance 2.0 目录保留历史兜底。"""
    audio_items = [item for item in reference_items if item["type"] == "audio"]
    if not audio_items:
        return

    audio_bounds = list(_catalog_reference_duration_bounds(capabilities, "audio"))
    if is_freezone_seedance2_backend(backend):
        if audio_bounds[0] is None:
            audio_bounds[0] = MIN_OMNI_REFERENCE_AUDIO_SECONDS
        if audio_bounds[1] is None:
            audio_bounds[1] = MAX_OMNI_REFERENCE_AUDIO_SECONDS
        if audio_bounds[3] is None:
            audio_bounds[3] = MAX_OMNI_REFERENCE_AUDIO_TOTAL_SECONDS
    if not any(value is not None for value in audio_bounds):
        return

    probed_seconds = await asyncio.gather(
        *(_probe_reference_audio_seconds(item["path"]) for item in audio_items)
    )
    probed = [
        (Path(item["path"]).name or f"audio{index}", seconds)
        for index, (item, seconds) in enumerate(
            zip(audio_items, probed_seconds), start=1
        )
    ]
    validate_omni_reference_audio_durations(
        probed,
        min_seconds=audio_bounds[0],
        max_seconds=audio_bounds[1],
        total_min_seconds=audio_bounds[2],
        total_max_seconds=audio_bounds[3],
    )


def _catalog_duration_bounds(
    capabilities: dict[str, Any] | None,
) -> tuple[int | None, int | None]:
    def _bound(key: str) -> int | None:
        value = capabilities.get(key) if capabilities else None
        return value if type(value) is int and value > 0 else None

    return _bound("minDuration"), _bound("maxDuration")


VIDEO_PROCESSING_MODES = frozenset({"video_upscale", "video_frame_rate"})
VIDEO_UPSCALE_TARGET_LONG_EDGES = {"1080p": 1920, "2k": 2560, "4k": 3840}


def _is_processing_only_video_model(entry: dict[str, Any]) -> bool:
    modes = entry.get("supportedModes")
    return isinstance(modes, list) and bool(modes) and set(modes).issubset(VIDEO_PROCESSING_MODES)


def _video_processing_entry(
    catalog: list[dict[str, Any]] | None,
    mode: str,
    scheme: str | None = None,
) -> dict[str, Any] | None:
    from novelvideo.freezone.video_enhancement import (
        CLAYMORE_PROCESSING_MODELS,
        is_claymore_processing_model,
        processing_model_name,
    )
    from novelvideo.freezone.video_slowdown import is_topaz_backend

    if scheme == "claymore":
        matches = [
            item for item in catalog or []
            if mode in (item.get("supportedModes") or [])
            and processing_model_name(item.get("apiModel") or item.get("api_model"))
            == CLAYMORE_PROCESSING_MODELS.get(mode)
        ]
        # Ambiguous catalog identities cannot silently change pricing or execution.
        return matches[0] if len(matches) == 1 else None
    return next(
        (
            item
            for item in catalog or []
            if mode in (item.get("supportedModes") or [])
            and not is_claymore_processing_model(item.get("apiModel") or item.get("api_model"))
            and (
                scheme is None
                or is_topaz_backend(
                    str(item.get("apiModel") or item.get("api_model") or "")
                )
                == (scheme == "topaz")
            )
        ),
        None,
    )


def _video_processing_resolutions(
    entry: dict[str, Any] | None, mode: str = "video_upscale",
) -> list[str]:
    from novelvideo.freezone.video_enhancement import (
        CLAYMORE_PROCESSING_RESOLUTIONS,
        is_claymore_processing_model,
    )

    options = _catalog_resolution_options(entry)
    if entry and is_claymore_processing_model(entry.get("apiModel") or entry.get("api_model")):
        options = [value for value in options or [] if value in CLAYMORE_PROCESSING_RESOLUTIONS[mode]]
    return [
        value for value in VIDEO_UPSCALE_TARGET_LONG_EDGES if value in (options or [])
    ]


async def _resolve_video_processing_model(
    mode: str,
    *,
    requester_user_id: str,
    scheme: str | None = None,
) -> dict[str, Any]:
    catalog = await _scoped_media_model_catalog(
        "video",
        requester_user_id=requester_user_id,
    )
    entry = _video_processing_entry(catalog, mode, scheme)
    if entry is None:
        label = "视频超分" if mode == "video_upscale" else "视频帧率调整"
        raise HTTPException(409, f"当前没有可用的{label}模型，请联系管理员配置")
    identifier = _catalog_entry_id(entry)
    schema, params, resolved = await _resolve_catalog_request(
        "video",
        identifier,
        {},
        mode=mode,
        requester_user_id=requester_user_id,
    )
    selected = resolved or entry
    if scheme == "claymore":
        from novelvideo.freezone.video_enhancement import CLAYMORE_PROCESSING_MODELS, processing_model_name

        if processing_model_name(selected.get("apiModel") or selected.get("api_model")) != CLAYMORE_PROCESSING_MODELS[mode]:
            raise HTTPException(409, "视频增强模型配置已变化，请刷新后重试")
    return {
        "catalog_id": identifier,
        "backend": str(selected.get("apiModel") or selected.get("api_model") or ""),
        "request_schema": schema,
        "model_params": params,
        "resolution_options": _video_processing_resolutions(selected, mode),
    }


def _video_enhance_billing(
    body: FreezoneVideoUpscaleRequest,
    source_meta: dict[str, Any],
    upscale: dict[str, Any],
    frame_rate: dict[str, Any] | None,
) -> dict[str, Any]:
    """Build the same trusted feature price input for quote and task submission."""
    from novelvideo.freezone.video_slowdown import slowdown_factor

    factor = slowdown_factor(body.slowdown)
    source_seconds = max(1, math.ceil(float(source_meta["duration"])))
    stages = [{
        "mode": "video_upscale",
        "catalog_id": upscale["catalog_id"],
        "resolution": body.resolution,
        "duration_seconds": source_seconds,
    }]
    if frame_rate is not None:
        source_fps = float(source_meta["fps"])
        stages.append({
            "mode": "video_frame_rate",
            "catalog_id": frame_rate["catalog_id"],
            "resolution": body.resolution,
            "duration_seconds": max(1, math.ceil(float(source_meta["duration"]) * factor)),
            "source_fps": source_fps,
            "target_fps": body.target_fps or max(1, round(source_fps, 3)),
            "smart_interpolation": body.smart_interpolation,
            "slowdown": body.slowdown,
        })
    if body.enhancement_model == "topaz":
        for stage in stages:
            stage["enhancement_model"] = "topaz"
            stage["source_fps"] = float(source_meta["fps"])
            stage["target_fps"] = body.target_fps or float(source_meta["fps"])
        if frame_rate is None:
            stages[0]["output_fps"] = body.target_fps or float(source_meta["fps"])
        else:
            stages[0]["output_fps"] = float(source_meta["fps"])
    elif body.enhancement_model == "claymore":
        for stage in stages:
            stage["enhancement_model"] = "claymore"
    return {"feature_key": "freezone.video_enhance", "pricing_stages": stages}


async def _resolve_catalog_video_backend(
    model: str | None,
    *,
    requester_user_id: str | None = None,
) -> str:
    requested = str(model or "").strip()
    if requested:
        catalog = (
            await _scoped_media_model_catalog(
                "video",
                requester_user_id=requester_user_id,
            )
            if requester_user_id is not None
            else await _ee_media_model_catalog("video")
        )
        for entry in catalog or []:
            if requested in _catalog_entry_identifiers(entry):
                return str(entry.get("apiModel") or requested)
    return resolve_freezone_video_backend(model)


@router.get(
    "/projects/{project}/freezone/video/camera-templates", tags=[TAG_FREEZONE_VIDEO]
)
async def freezone_video_camera_templates(
    project: str,
    user: dict = Depends(get_api_user),
):
    """视频处理：返回文生视频运镜模板库。"""
    await _resolve_freezone_project(project, user, required_role="viewer")
    return {"ok": True, "data": get_video_camera_templates()}


@router.get("/projects/{project}/freezone/video/models", tags=[TAG_FREEZONE_VIDEO])
async def freezone_video_models(
    project: str,
    user: dict = Depends(get_api_user),
):
    """视频处理：返回和 NovelVideo 视频模型下拉一致的可见模型。"""
    ctx, _username, _project_name, _project_dir, _output_dir = (
        await _resolve_freezone_project(project, user, required_role="viewer")
    )
    return {"ok": True, "data": await _freezone_video_models_data(ctx.requester_user_id)}


async def _freezone_video_models_data(requester_user_id: str):
    catalog = await _scoped_media_model_catalog(
        "video", requester_user_id=requester_user_id,
    )
    return (
        get_freezone_video_model_options()
        if catalog is None
        else _public_media_model_catalog(
            [item for item in catalog if not _is_processing_only_video_model(item)]
        )
    )


@router.get("/projects/{project}/freezone/image/models", tags=[TAG_FREEZONE_IMAGE])
async def freezone_image_models(
    project: str,
    user: dict = Depends(get_api_user),
):
    """图片处理：返回和 NovelVideo 图片模型下拉一致的可见模型。"""
    ctx, _username, _project_name, _project_dir, _output_dir = (
        await _resolve_freezone_project(project, user, required_role="viewer")
    )
    return {"ok": True, "data": await _freezone_image_models_data(ctx.requester_user_id)}


async def _freezone_image_models_data(requester_user_id: str):
    catalog = await _scoped_media_model_catalog(
        "image",
        requester_user_id=requester_user_id,
    )
    if catalog is not None:
        return _public_media_model_catalog(catalog)
    options = image_generation_selection_options()
    data = []
    for key, label in options.items():
        entry = IMAGE_GENERATION_SELECTIONS.get(key, {})
        data.append(
            {
                "id": key,
                "providerId": entry.get("provider", "newapi"),
                "provider": entry.get("provider", "newapi"),
                "apiModel": key,
                "api_model": key,
                "label": label,
            }
        )
    return data


@router.get("/projects/{project}/freezone/blockout/models", tags=[TAG_FREEZONE_IMAGE])
async def freezone_blockout_models(
    project: str,
    user: dict = Depends(get_api_user),
):
    """预演台：参考图转白模可选的模型，来自媒体模型目录的白模类型，默认模型排第一。"""
    ctx, _username, _project_name, _project_dir, _output_dir = (
        await _resolve_freezone_project(project, user, required_role="viewer")
    )
    catalog = await _blockout_model_catalog(requester_user_id=ctx.requester_user_id)
    return {"ok": True, "data": catalog}


async def _blockout_model_catalog(*, requester_user_id: str) -> list[dict[str, Any]]:
    """白模目录：图片/视频同一套目录的 ``blockout`` 类型，默认路由对应的模型排第一。

    CE 没有组织策略，目录里缺默认模型时补一条，装好就能生成；EE 的目录是权威的，
    组织没开放默认模型就不替它补上。
    """
    from novelvideo.director_world.blockout.generation_agent import resolve_blockout_model

    catalog = list(
        await _scoped_media_model_catalog(
            "blockout",
            requester_user_id=requester_user_id,
        )
        or []
    )
    default_model = resolve_blockout_model()
    default_entry = next(
        (item for item in catalog if default_model in _catalog_entry_identifiers(item)),
        None,
    )
    if default_entry is None:
        if _media_model_catalog_is_authoritative():
            return catalog
        default_entry = {
            "catalogId": default_model,
            "catalog_id": default_model,
            "id": default_model,
            "providerId": "newapi",
            "provider": "newapi",
            "apiModel": default_model,
            "api_model": default_model,
            "gatewayModel": default_model,
            "gateway_model": default_model,
            "aliases": [],
            "label": default_model,
            "sortOrder": 0,
            "request": {"endpoint": "chat/completions", "parameters": []},
        }
    else:
        catalog.remove(default_entry)
    return [default_entry, *catalog]


@router.post(
    "/projects/{project}/freezone/marks/detect",
    response_model=FreezoneMarkDetectResponse,
    tags=[TAG_FREEZONE_IMAGE],
)
async def freezone_mark_detect(
    project: str,
    body: FreezoneMarkDetectRequest,
    user: dict = Depends(get_api_user),
):
    """图片处理：识别单张图片中点击点或框选区域的局部元素标记。"""
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    source_paths = await _resolve_media_paths(project_dir, [body.source_url])
    if not source_paths:
        raise HTTPException(400, "source_url is required")

    has_point = body.point_x is not None and body.point_y is not None
    has_box = all(
        value is not None
        for value in [body.box_x, body.box_y, body.box_width, body.box_height]
    )
    if not (has_point or has_box):
        raise HTTPException(400, "point or box selection is required")

    usage_meter = get_usage_meter()
    billing_context = {
        "source": "sync_api",
        "endpoint": "freezone_mark_detect",
        "selection": "box" if has_box else "point",
    }
    billing_user_id = str(
        getattr(ctx, "requester_user_id", "")
        or user.get("id")
        or user.get("user_id")
        or user.get("username")
        or ""
    )
    billing_project_id = str(getattr(ctx, "project_id", "") or project)
    # 出网身份必须绑在**积分预留之前**。`request_egress_scope` 的入口会因组织侧
    # 真实拒绝抛 AuthzError；开在预留之后，一次拒绝就留下一笔已扣未退的预留——
    # 那正是本条目要修的「两侧不同步」病。作用域一直覆盖到 detect 与结算返回。
    # 非组织身份（平台／个人／CE local／灰度未开）下它什么都不绑，路径不变。
    from novelvideo.api.egress_binding import request_egress_scope

    async with request_egress_scope(
        requester_user_id=ctx.requester_user_id,
        project_id=ctx.project_id,
        task_type="freezone_image_mark_detect",
    ):
        reservation = await usage_meter.reserve_feature_start_credits(
            user_id=billing_user_id,
            feature_key="freezone.image_mark_detect",
            product_surface="freezone",
            project_id=billing_project_id,
            resource_kind="image",
            task_type="freezone_image_mark_detect",
            metadata=billing_context,
            params={"operation": billing_context["selection"]},
            require_price_rule=True,
            require_positive_cost=True,
        )
        reservation_id = str(reservation.get("id") or "")
        model_billing_metadata = {
            "model_call_credit_policy": "feature_included",
            "feature_key": "freezone.image_mark_detect",
            "source": "sync_api",
        }
        if reservation_id:
            model_billing_metadata.update(
                {
                    "feature_credit_reservation_id": reservation_id,
                    "feature_credit_charge_id": reservation_id,
                    "feature_credit_cost": str(reservation.get("cost") or 0),
                }
            )

        try:
            usage_meter.set_llm_usage_context(
                billing_user_id,
                project_id=billing_project_id,
                resource_kind="image",
                billing_metadata=model_billing_metadata,
            )
            result = await detect_freezone_mark(
                image_path=Path(source_paths[0]),
                point_x=body.point_x,
                point_y=body.point_y,
                box_x=body.box_x,
                box_y=body.box_y,
                box_width=body.box_width,
                box_height=body.box_height,
            )
        except Exception as exc:
            if reservation_id:
                try:
                    await usage_meter.settle_cancelled_feature_credit_reservation(
                        reservation_id,
                        metadata={**billing_context, "error": str(exc)},
                    )
                except Exception:
                    logger.exception(
                        "Failed to settle interrupted Freezone mark detection feature credit reservation"
                    )
            # 组织拒绝不得压成裸 5xx。两者都是 RuntimeError 子类，原来一起被吞成
            # `HTTPException(500, ...)`，前端只拿到一句自由文本。照 `:353-358` 的
            # 既有裁定办：上抛后由 `app.py:210-232` 的 handler 渲染契约信封，机器码
            # 原样透传（表里没有的码按设计回落 403，`ports/authz.py:47`）。
            # 放在退还逻辑之后：拒绝时预留照样被退。
            from novelvideo.ports.authz import AuthzError
            from novelvideo.task_backend.subprocesses import EgressBoundaryError

            authz_denial = find_authz_error(exc)
            if authz_denial is not None:
                raise authz_denial from exc
            if isinstance(exc, EgressBoundaryError):
                raise AuthzError(exc.code) from exc
            raise HTTPException(500, f"mark detect failed: {exc}") from exc
        finally:
            usage_meter.clear_llm_usage_context()

        if reservation_id:
            try:
                await usage_meter.settle_feature_credit_reservation(
                    reservation_id,
                    action="confirm",
                    metadata=billing_context,
                )
            except Exception:
                logger.exception(
                    "Freezone mark detection succeeded but credit confirmation remains pending"
                )

        return {
            "ok": True,
            "data": {
                "mark": {
                    "label": result["label"],
                    "source_url": body.source_url,
                    "point_x": body.point_x,
                    "point_y": body.point_y,
                    "box_x": body.box_x,
                    "box_y": body.box_y,
                    "box_width": body.box_width,
                    "box_height": body.box_height,
                    "note": result.get("note", ""),
                },
                "provider": result["provider"],
                "model": result["model"],
            },
        }


@router.post(
    "/projects/{project}/freezone/image/reverse-prompt",
    response_model=FreezoneJobAcceptedResponse,
    tags=[TAG_FREEZONE_IMAGE],
)
async def freezone_image_reverse_prompt(
    project: str,
    body: FreezoneImageReversePromptRequest,
    user: dict = Depends(get_api_user),
):
    """图片处理：异步反推图片提示词。"""
    from novelvideo.api.routes.model_credits import (
        freezone_image_reverse_prompt_task_billing,
    )

    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    source_paths = await _resolve_media_paths(project_dir, [body.source_url])
    if not source_paths:
        raise HTTPException(400, "source_url is required")
    source_path = Path(source_paths[0])
    if not source_path.exists():
        raise HTTPException(404, f"source not found: {source_path}")
    instruction = body.instruction.strip() or DEFAULT_IMAGE_REVERSE_PROMPT_INSTRUCTION
    billable_chars = count_billable_text_chars(instruction)

    try:
        job_id = _new_job_id()
        if ctx is not None:
            return await _enqueue_freezone_background_job(
                ctx=ctx,
                project_dir=project_dir,
                task_type="freezone_image_reverse_prompt",
                job_id=job_id,
                payload={
                    "source_path": source_path.as_posix(),
                    "instruction": instruction,
                    "canvas_id": body.canvas_id or "",
                    "node_id": body.node_id or "",
                    "billing": freezone_image_reverse_prompt_task_billing(
                        {
                            "operation": "image_reverse_prompt",
                            "billable_chars": billable_chars,
                            "pricing_quantity": billable_chars,
                        }
                    ),
                },
            )
        _start_freezone_image_reverse_prompt_task(
            username=username,
            project=project_name,
            project_dir=project_dir,
            job_id=job_id,
            source_path=source_path,
            instruction=instruction,
            canvas_id=body.canvas_id or None,
            node_id=body.node_id or None,
        )
    except RuntimeError as exc:
        _handle_task_start_runtime_error("reverse prompt failed", exc)
        raise HTTPException(500, f"reverse prompt failed: {exc}") from exc

    return _accepted_job_response(
        task_type="freezone_image_reverse_prompt",
        username=username,
        project=project_name,
        job_id=job_id,
    )


@router.post(
    "/projects/{project}/freezone/image-to-blockout",
    response_model=FreezoneJobAcceptedResponse,
    tags=[TAG_FREEZONE_IMAGE],
)
async def freezone_image_to_blockout(
    project: str,
    body: FreezoneImageToBlockoutRequest,
    user: dict = Depends(get_api_user),
):
    """预演台：参考图转白模，异步生成一组可编辑的基础几何体。"""
    from novelvideo.api.routes.model_credits import (
        freezone_image_to_blockout_task_billing,
    )
    from novelvideo.director_world.blockout.generation_agent import resolve_blockout_model

    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    catalog = await _blockout_model_catalog(requester_user_id=ctx.requester_user_id)
    requested = resolve_blockout_model(body.model)
    entry = next(
        (item for item in catalog if requested in _catalog_entry_identifiers(item)),
        None,
    )
    if entry is None:
        raise _media_model_unavailable("blockout", catalog)
    model = str(entry.get("gatewayModel") or entry.get("gateway_model") or requested)
    try:
        source_path = await _resolve_media_path(body.source_url, project_dir)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not source_path.exists():
        raise HTTPException(404, f"source not found: {source_path}")
    if source_path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
        raise HTTPException(400, f"source must be an image: {source_path}")

    try:
        return await _enqueue_freezone_background_job(
            ctx=ctx,
            project_dir=project_dir,
            task_type="freezone_image_to_blockout",
            job_id=_new_job_id(),
            payload={
                "source_path": source_path.as_posix(),
                "description": body.description.strip(),
                "picture_check": body.picture_check,
                "render_check": body.render_check,
                "canvas_id": body.canvas_id or "",
                "node_id": body.node_id or "",
                "model": model,
                "billing": freezone_image_to_blockout_task_billing(
                    {"operation": "image_to_blockout", "model": model}
                ),
            },
        )
    except RuntimeError as exc:
        _handle_task_start_runtime_error("image to blockout failed", exc)
        raise HTTPException(500, f"image to blockout failed: {exc}") from exc


@router.get(
    "/projects/{project}/freezone/video/character-library", tags=[TAG_FREEZONE_VIDEO]
)
async def freezone_video_character_library(
    project: str,
    user: dict = Depends(get_api_user),
):
    """视频处理：获取文生视频角色素材库。"""
    _ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user, required_role="viewer")
    )
    from novelvideo.freezone.library_files import sync_library
    await sync_library(_ctx)
    return {"ok": True, "data": load_video_character_library(project_dir)}


@router.post(
    "/projects/{project}/freezone/video/character-library", tags=[TAG_FREEZONE_VIDEO]
)
async def freezone_add_video_character_library_item(
    project: str,
    body: FreezoneVideoCharacterLibraryItemRequest,
    user: dict = Depends(get_api_user),
):
    """视频处理：把上传好的素材登记到资产库（图片/视频/音频）。"""
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )

    if not body.name.strip():
        raise HTTPException(400, "name is required")

    def _require_local(url: str, label: str) -> None:
        with library_file_scope():
            try:
                path = resolve_static_url_to_path(url, project_dir)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            if not path.exists():
                raise HTTPException(404, f"{label} not found: {path}")

    if body.media == "video":
        if not body.video_url:
            raise HTTPException(400, "video_url is required when media=video")
        await asyncio.to_thread(_require_local, body.video_url, "video")
    elif body.media == "audio":
        if not body.audio_url:
            raise HTTPException(400, "audio_url is required when media=audio")
        await asyncio.to_thread(_require_local, body.audio_url, "audio")
    else:
        if not body.image_urls:
            raise HTTPException(400, "image_urls is required (non-empty)")
        for url in body.image_urls:
            await asyncio.to_thread(_require_local, url, "image")

    # 保存位置必须是已存在的文件夹；主线是同步产物，不接受上传。
    if body.folder:
        if body.folder == MAINLINE_FOLDER_KEY:
            raise HTTPException(400, "cannot upload into the mainline folder")
        if body.folder not in library_folder_keys(project_dir):
            raise HTTPException(404, f"folder not found: {body.folder}")

    item = add_video_character_library_item(
        project_dir,
        name=body.name,
        media=body.media,
        image_urls=body.image_urls,
        video_url=body.video_url,
        audio_url=body.audio_url,
        category=body.category,
        folder=body.folder,
    )
    return {"ok": True, "data": item}


@router.get(
    "/projects/{project}/freezone/video/asset-library/folders",
    tags=[TAG_FREEZONE_VIDEO],
)
async def freezone_asset_library_folders(
    project: str,
    user: dict = Depends(get_api_user),
):
    """视频处理：列出用户自建的资产库文件夹（系统文件夹由前端按保留 key 生成）。"""
    _ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user, required_role="viewer")
    )
    return {"ok": True, "data": load_video_character_folders(project_dir)}


@router.post(
    "/projects/{project}/freezone/video/asset-library/folders",
    tags=[TAG_FREEZONE_VIDEO],
)
async def freezone_add_asset_library_folder(
    project: str,
    body: FreezoneAssetLibraryFolderRequest,
    user: dict = Depends(get_api_user),
):
    """视频处理：新建一个资产库文件夹。"""
    _ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    try:
        folder = add_video_character_folder(project_dir, name=body.name)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "data": folder}


@router.patch(
    "/projects/{project}/freezone/video/asset-library/folders/{folder_id}",
    tags=[TAG_FREEZONE_VIDEO],
)
async def freezone_update_asset_library_folder(
    project: str,
    folder_id: str,
    body: FreezoneAssetLibraryFolderPatchRequest,
    user: dict = Depends(get_api_user),
):
    """视频处理：给资产库文件夹改名或换封面。系统文件夹没有实体记录，一律 404。"""
    _ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    if body.cover:
        # 封面只能是本项目 static 下的素材。这个字段会被所有打开资产库的协作者当
        # <img src> 渲染，放行外链等于让别人的浏览器替你去访问第三方地址（referrer
        # 和 IP 都带过去）。和录入素材那条路由的 _require_local 同一套要求。
        with library_file_scope():
            try:
                cover_path = await _resolve_media_path(body.cover, project_dir)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            if not cover_path.exists():
                # 只回传进来的 URL：cover_path 是绝对路径，带用户名和落盘目录。
                raise HTTPException(404, f"cover not found: {body.cover}")
    try:
        folder = update_video_character_folder(
            project_dir, folder_id, name=body.name, cover=body.cover
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if folder is None:
        raise HTTPException(404, f"folder not found: {folder_id}")
    return {"ok": True, "data": folder}


@router.delete(
    "/projects/{project}/freezone/video/asset-library/folders/{folder_id}",
    tags=[TAG_FREEZONE_VIDEO],
)
async def freezone_delete_asset_library_folder(
    project: str,
    folder_id: str,
    user: dict = Depends(get_api_user),
):
    """视频处理：删除自建文件夹，原有素材回到待分类。

    只删索引，磁盘上的素材文件保留——画布节点可能还引用着同一个 URL，真删文件会
    造成裂图。孤儿文件归项目级清理负责，不在这条路由的职责里。
    """
    _ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    removed = delete_video_character_folder(project_dir, folder_id)
    if removed is None:
        raise HTTPException(404, f"folder not found: {folder_id}")
    return {"ok": True, "data": {"deleted_items": 0, "moved_items": removed}}


@router.post(
    "/projects/{project}/freezone/video/asset-library/sync-from-mainline",
    tags=[TAG_FREEZONE_VIDEO],
)
async def freezone_sync_asset_library_from_mainline(
    project: str,
    user: dict = Depends(get_api_user),
):
    """视频处理：把主线的人物/场景/道具参考图与人物语音幂等同步进资产库。

    走稳定合成 id（``mainline:<kind>:<name>``），重复同步只更新 URL、不产生重复。
    """
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    store = await make_sqlite_store_for_context(ctx)

    def _static_url(abs_path: Path) -> str:
        if not abs_path.exists():
            return ""
        try:
            rel = abs_path.relative_to(project_dir).as_posix()
        except ValueError:
            return ""
        return make_static_url_for_context(ctx, rel, local_path=abs_path)

    assets: list[dict[str, Any]] = []

    # 人物：肖像 → 图片；参考语音 → 音频
    for character in store.get_all_characters():
        name = getattr(character, "name", "") or ""
        if not name:
            continue
        portrait_url = _static_url(canonical_portrait_path(project_dir, name))
        if portrait_url:
            assets.append(
                {
                    "id": f"mainline:character:{name}",
                    "name": name,
                    "media": "image",
                    "source": "character",
                    "url": portrait_url,
                }
            )
        # 走全站统一的三级声线级联（身份覆盖 → 年龄段预设 → 角色默认），并让
        # resolve_character_voice 负责把项目相对/绝对路径解析成真实存在的绝对路径，
        # 避免这里手拼 project_dir / rel 时对绝对路径拼错、静默丢音。
        voice = resolve_character_voice(project_dir=project_dir, character=character)
        if voice.audio_path is not None:
            voice_url = _static_url(voice.audio_path)
            if voice_url:
                assets.append(
                    {
                        "id": f"mainline:voice:{name}",
                        "name": name,
                        "media": "audio",
                        "source": "character",
                        "url": voice_url,
                    }
                )

    # 场景：master → 图片
    scenes = await store.list_scenes()
    for scene in scenes:
        name = getattr(scene, "name", "") or ""
        if not name:
            continue
        master_url = _static_url(canonical_scene_master_path(project_dir, name))
        if master_url:
            assets.append(
                {
                    "id": f"mainline:scene:{name}",
                    "name": name,
                    "media": "image",
                    "source": "scene",
                    "url": master_url,
                }
            )

    # 道具：reference → 图片
    props = await store.list_props()
    for prop in props:
        name = getattr(prop, "name", "") or ""
        if not name:
            continue
        ref_url = _static_url(canonical_prop_reference_path(project_dir, name))
        if ref_url:
            assets.append(
                {
                    "id": f"mainline:prop:{name}",
                    "name": name,
                    "media": "image",
                    "source": "prop",
                    "url": ref_url,
                }
            )

    library = sync_mainline_assets_into_library(project_dir, assets=assets)
    return {"ok": True, "data": library, "synced": len(assets)}


@router.patch(
    "/projects/{project}/freezone/video/character-library/{item_id}",
    tags=[TAG_FREEZONE_VIDEO],
)
async def freezone_rename_video_character_library_item(
    project: str,
    item_id: str,
    body: FreezoneAssetLibraryItemPatchRequest,
    user: dict = Depends(get_api_user),
):
    """视频处理：给资产库条目改名。

    只改展示名，素材地址不动——画布上已经引用该素材的节点照旧可用。主线同步来的
    条目也能改，但下次「从主线同步」会按主线名字覆盖回去，前端据此只对本地上传的
    条目开放这个入口。
    """
    _ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    from novelvideo.freezone.library_files import mutate_library_entry
    if not body.name.strip():
        raise HTTPException(400, "name is required")
    item = await mutate_library_entry(_ctx, item_id, body.name.strip())
    if item is not None:
        return {"ok": True, "data": item}
    try:
        item = rename_video_character_library_item(project_dir, item_id, name=body.name)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if item is None:
        raise HTTPException(404, f"video character library item not found: {item_id}")
    return {"ok": True, "data": item}


@router.delete(
    "/projects/{project}/freezone/video/character-library/{item_id}",
    tags=[TAG_FREEZONE_VIDEO],
)
async def freezone_delete_video_character_library_item(
    project: str,
    item_id: str,
    user: dict = Depends(get_api_user),
):
    """视频处理：删除角色素材库条目。"""
    _ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    from novelvideo.freezone.library_files import mutate_library_entry
    deleted = await mutate_library_entry(_ctx, item_id)
    if deleted is None:
        deleted = delete_video_character_library_item(project_dir, item_id)
    if not deleted:
        raise HTTPException(404, f"video character library item not found: {item_id}")
    return {"ok": True, "data": {"id": item_id, "deleted": True}}


@router.post("/projects/{project}/freezone/video/gen", tags=[TAG_FREEZONE_VIDEO])
async def freezone_video_gen(
    project: str,
    body: FreezoneVideoGenRequest,
    user: dict = Depends(get_api_user),
):
    """视频处理：文生视频。

    `model` 可选，前端应优先使用 `/api/v1/projects/{project}/freezone/video/models`
    返回的模型名称列表作为入参。

    运镜通过模板库和补充提示词控制，角色库通过已上传的人物参考图提供身份一致性。
    """
    ctx, username, project_name, project_dir, output_dir = (
        await _resolve_freezone_project(project, user)
    )

    if not body.prompt.strip():
        raise HTTPException(400, "prompt is required")
    if body.camera_template_id and not get_video_camera_template(
        body.camera_template_id
    ):
        raise HTTPException(
            400, f"unknown camera_template_id: {body.camera_template_id}"
        )
    try:
        backend = await _resolve_catalog_video_backend(
            body.model,
            requester_user_id=ctx.requester_user_id,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    request_schema, model_params, capabilities = await _resolve_catalog_request(
        "video",
        body.model,
        body.model_params,
        mode=body.gen_mode,
        requester_user_id=ctx.requester_user_id,
    )
    _require_catalog_video_mode(
        capabilities,
        body.gen_mode,
    )
    character_items = _load_video_character_items_by_ids(
        project_dir, body.character_ids
    )
    character_names = [str(item.get("name") or "") for item in character_items]
    character_reference_urls: list[str] = []
    for item in character_items:
        for url in item.get("image_urls") or []:
            if isinstance(url, str) and url:
                character_reference_urls.append(url)

    character_reference_paths = await _resolve_media_paths(project_dir, character_reference_urls)
    reference_items = [
        {"type": "image", "path": path, "role": "角色参考"}
        for path in character_reference_paths
    ]
    final_prompt = build_freezone_video_prompt(
        user_prompt=body.prompt,
        camera_template_id=body.camera_template_id,
        character_names=character_names,
        marks=[item.model_dump() for item in body.marks],
    )
    job_id = _new_job_id()

    try:
        return await _start_or_enqueue_freezone_video_gen(
            ctx=ctx,
            username=username,
            project=project_name,
            project_dir=project_dir,
            output_dir=output_dir,
            job_id=job_id,
            prompt=final_prompt,
            reference_items=reference_items,
            aspect_ratio=normalize_video_aspect_ratio(body.aspect_ratio),
            resolution=normalize_video_resolution_for_backend(
                backend,
                body.resolution,
                _catalog_resolution_options(capabilities),
            ),
            duration_seconds=normalize_video_duration_for_backend(
                backend,
                body.duration_seconds,
                *_catalog_duration_bounds(capabilities),
            ),
            generate_audio=body.generate_audio,
            human_review=body.human_review,
            scene_optimize=body.scene_optimize,
            backend=backend,
            canvas_id=body.canvas_id or None,
            node_id=body.node_id or None,
            product_operation_id=body.product_operation_id,
            generation_attempt_id=body.generation_attempt_id,
            model_id=body.model,
            catalog_id=_catalog_entry_id(capabilities) or None,
            gen_mode="text_to_video",
            requested_gen_mode=body.gen_mode,
            model_params=model_params,
            request_schema=request_schema,
            capabilities=capabilities,
        )
    except RuntimeError as exc:
        _handle_task_start_runtime_error("failed to start freezone video gen task", exc)
        raise HTTPException(
            503, f"failed to start freezone video gen task: {exc}"
        ) from exc


def _image_output_source(project_dir, ctx, username, project_name, url) -> str:
    from novelvideo.freezone.library_task_inputs import library_input_for

    path = unquote(urlsplit(url).path)
    prefixes = (
        f"/static/projects/{ctx.project_id}/",
        f"/api/v1/projects/{ctx.project_id}/media/",
        f"/static/{username}/{project_name}/",
    )
    if not path.startswith(prefixes) or ".." in Path(path).parts:
        raise HTTPException(400, "素材必须属于当前项目")
    try:
        paths = _resolve_url_list(project_dir, [url])
    except ValueError as exc:
        raise HTTPException(400, "素材必须是当前项目内的有效路径") from exc
    if len(paths) != 1:
        raise HTTPException(400, "素材不存在")
    source = Path(paths[0]).resolve()
    if not source.is_file() or (
        not source.is_relative_to(project_dir.resolve()) and library_input_for(project_dir, source) is None
    ):
        raise HTTPException(400, "素材不存在或不属于当前项目")
    return str(source)


@router.post("/projects/{project}/freezone/image/animate", tags=[TAG_FREEZONE_VIDEO])
async def freezone_image_animate(
    project: str,
    body: FreezoneImageAnimateRequest,
    user: dict = Depends(get_api_user),
):
    """将当前项目的画布图片作为锁定首帧，生成固定规格的动态图。"""
    ctx, username, project_name, project_dir, output_dir = await _resolve_freezone_project(
        project, user
    )
    source = await asyncio.to_thread(
        _image_output_source, project_dir, ctx, username, project_name, body.image_url
    )
    source_paths = [source]

    model = "newapi_seedance-2.0-fast"
    try:
        backend = await _resolve_catalog_video_backend(
            model,
            requester_user_id=ctx.requester_user_id,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    request_schema, model_params, capabilities = await _resolve_catalog_request(
        "video", model, {}, mode="firstLastFrame", requester_user_id=ctx.requester_user_id
    )
    _require_catalog_video_mode(capabilities, "firstLastFrame")

    try:
        return await _start_or_enqueue_freezone_video_gen(
            ctx=ctx,
            username=username,
            project=project_name,
            project_dir=project_dir,
            output_dir=output_dir,
            job_id=_new_job_id(),
            prompt="保持首帧的主体、构图、画风与背景稳定，仅添加自然轻微的循环动作。镜头固定，无切换，无新增元素。",
            reference_items=[{"type": "image", "path": source_paths[0], "role": "首帧"}],
            aspect_ratio=supported_image_aspect_ratio(
                source_paths[0],
                _image_animate_ratio_options(model, capabilities),
            ),
            resolution=normalize_video_resolution_for_backend(
                backend, "720p", _catalog_resolution_options(capabilities)
            ),
            duration_seconds=normalize_video_duration_for_backend(
                backend, 4, *_catalog_duration_bounds(capabilities)
            ),
            generate_audio=False,
            human_review=False,
            scene_optimize=None,
            backend=backend,
            canvas_id=body.canvas_id,
            node_id=body.node_id,
            product_operation_id=body.product_operation_id,
            generation_attempt_id=body.generation_attempt_id,
            model_id=model,
            catalog_id=_catalog_entry_id(capabilities) or None,
            # 当前模型目录的关键帧能力统一为 first_last_frame；仅提供首帧
            # 是该模式的合法子集，不走已废弃的单独 first_frame 模式。
            gen_mode="first_last_frame",
            requested_gen_mode="firstLastFrame",
            model_params=model_params,
            request_schema=request_schema,
            capabilities=capabilities,
            image_animate_gif=True,
        )
    except RuntimeError as exc:
        _handle_task_start_runtime_error("failed to start image animate task", exc)
        raise HTTPException(503, f"failed to start image animate task: {exc}") from exc


@router.post("/projects/{project}/freezone/image/vectorize", tags=[TAG_FREEZONE_IMAGE])
async def freezone_image_vectorize(
    project: str,
    body: FreezoneImageVectorizeRequest,
    user: dict = Depends(get_api_user),
):
    """将当前项目的图片节点异步转换为 SVG。"""
    ctx, username, project_name, project_dir, _output_dir = await _resolve_freezone_project(
        project, user, required_role="editor"
    )
    source = await asyncio.to_thread(
        _image_output_source, project_dir, ctx, username, project_name, body.image_url
    )
    source_paths = [source]

    return await _enqueue_freezone_background_job(
        ctx=ctx,
        project_dir=project_dir,
        task_type="freezone_image_vectorize",
        job_id=_new_job_id(),
        payload={
            "source_path": str(source_paths[0]),
            "canvas_id": body.canvas_id,
            "node_id": body.node_id,
        },
        queue_kind="ffmpeg",
    )


@router.post("/projects/{project}/freezone/image/animate-gif", tags=[TAG_FREEZONE_VIDEO])
async def freezone_image_animate_gif(project: str, body: FreezoneImageAnimateGifRequest, user: dict = Depends(get_api_user)):
    ctx, username, project_name, project_dir, _ = await _resolve_freezone_project(project, user)
    source = await asyncio.to_thread(_image_output_source, project_dir, ctx, username, project_name, body.video_url)
    return await _enqueue_freezone_background_job(
        ctx=ctx, project_dir=project_dir, task_type="freezone_image_animate_gif",
        job_id=_new_job_id(), queue_kind="ffmpeg",
        payload={"video_path": source, "canvas_id": body.canvas_id, "node_id": body.node_id},
    )


@router.post("/projects/{project}/freezone/video/i2v", tags=[TAG_FREEZONE_VIDEO])
async def freezone_video_i2v(
    project: str,
    body: FreezoneImageToVideoRequest,
    user: dict = Depends(get_api_user),
):
    """视频处理：图片驱动视频。

    统一承接：
    - 单图图生视频（单张图片参考，不锁定第一帧）
    - 多图图片参考视频
    """
    ctx, username, project_name, project_dir, output_dir = (
        await _resolve_freezone_project(project, user)
    )

    if body.camera_template_id and not get_video_camera_template(
        body.camera_template_id
    ):
        raise HTTPException(
            400, f"unknown camera_template_id: {body.camera_template_id}"
        )
    try:
        backend = await _resolve_catalog_video_backend(
            body.model,
            requester_user_id=ctx.requester_user_id,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    requested_mode = body.gen_mode
    execution_mode = "image_reference"
    request_schema, model_params, capabilities = await _resolve_catalog_request(
        "video",
        body.model,
        body.model_params,
        mode=requested_mode,
        requester_user_id=ctx.requester_user_id,
    )
    _require_catalog_video_mode(capabilities, requested_mode)

    reference_limits = _catalog_reference_limits(
        capabilities,
        image_default=9,
        video_default=0,
        audio_default=0,
    )
    if not body.image_urls:
        raise HTTPException(400, "image_urls is required")
    if requested_mode == "imageToVideo" and len(body.image_urls) != 1:
        raise HTTPException(400, "imageToVideo requires exactly one image reference")
    image_limit = 1 if requested_mode == "imageToVideo" else reference_limits["image"]
    if len(body.image_urls) > image_limit:
        raise HTTPException(
            400,
            f"this mode supports at most {image_limit} image references",
        )

    source_paths = await _resolve_media_paths(project_dir, list(body.image_urls))
    if not source_paths:
        raise HTTPException(400, "at least one valid image_url is required")
    if len(source_paths) != len(body.image_urls):
        raise HTTPException(400, "some image_urls could not be resolved")
    if capabilities is None and (
        len(source_paths) > 1
        and not is_freezone_seedance2_backend(backend)
        and not is_freezone_happyhorse_backend(backend)
    ):
        raise HTTPException(
            400,
            "multiple image references currently only support Seedance 2.0 or HappyHorse models",
        )

    reference_items = [
        {"type": "image", "path": path, "role": "图片参考"} for path in source_paths
    ]
    final_prompt = build_freezone_image_to_video_prompt(
        user_prompt=body.prompt,
        camera_template_id=body.camera_template_id,
        marks=[item.model_dump() for item in body.marks],
        reference_image_count=len(source_paths),
    )
    job_id = _new_job_id()

    try:
        return await _start_or_enqueue_freezone_video_gen(
            ctx=ctx,
            username=username,
            project=project_name,
            project_dir=project_dir,
            output_dir=output_dir,
            job_id=job_id,
            prompt=final_prompt,
            reference_items=reference_items,
            aspect_ratio=normalize_video_aspect_ratio(body.aspect_ratio),
            resolution=normalize_video_resolution_for_backend(
                backend,
                body.resolution,
                _catalog_resolution_options(capabilities),
            ),
            duration_seconds=normalize_video_duration_for_backend(
                backend,
                body.duration_seconds,
                *_catalog_duration_bounds(capabilities),
            ),
            generate_audio=body.generate_audio,
            human_review=body.human_review,
            scene_optimize=body.scene_optimize,
            backend=backend,
            canvas_id=body.canvas_id or None,
            node_id=body.node_id or None,
            product_operation_id=body.product_operation_id,
            generation_attempt_id=body.generation_attempt_id,
            model_id=body.model,
            catalog_id=_catalog_entry_id(capabilities) or None,
            gen_mode=execution_mode,
            requested_gen_mode=requested_mode,
            model_params=model_params,
            request_schema=request_schema,
            capabilities=capabilities,
        )
    except RuntimeError as exc:
        _handle_task_start_runtime_error(
            "failed to start freezone image-to-video task", exc
        )
        raise HTTPException(
            503, f"failed to start freezone image-to-video task: {exc}"
        ) from exc


@router.post("/projects/{project}/freezone/video/keyframes", tags=[TAG_FREEZONE_VIDEO])
async def freezone_video_keyframes(
    project: str,
    body: FreezoneKeyframeVideoRequest,
    user: dict = Depends(get_api_user),
):
    """视频处理：关键帧视频。

    接受仅首帧、首帧+尾帧或仅尾帧；至少需要提供一个。
    """
    ctx, username, project_name, project_dir, output_dir = (
        await _resolve_freezone_project(project, user)
    )

    if body.camera_template_id and not get_video_camera_template(
        body.camera_template_id
    ):
        raise HTTPException(
            400, f"unknown camera_template_id: {body.camera_template_id}"
        )
    if body.gen_mode == "firstFrame":
        if not body.first_frame_url:
            raise HTTPException(400, "firstFrame requires first_frame_url")
        if body.last_frame_url:
            raise HTTPException(400, "firstFrame does not accept last_frame_url")
    elif not (body.first_frame_url or body.last_frame_url):
        raise HTTPException(400, "firstLastFrame requires at least one keyframe")
    try:
        backend = await _resolve_catalog_video_backend(
            body.model,
            requester_user_id=ctx.requester_user_id,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    requested_mode = body.gen_mode
    execution_mode = (
        "first_frame" if requested_mode == "firstFrame" else "first_last_frame"
    )

    request_schema, model_params, capabilities = await _resolve_catalog_request(
        "video",
        body.model,
        body.model_params,
        mode=requested_mode,
        requester_user_id=ctx.requester_user_id,
    )
    _require_catalog_video_mode(capabilities, requested_mode)
    reference_limits = _catalog_reference_limits(
        capabilities,
        image_default=2,
        video_default=0,
        audio_default=0,
    )
    frame_count = int(bool(body.first_frame_url)) + int(bool(body.last_frame_url))
    if frame_count > reference_limits["image"]:
        raise HTTPException(
            400,
            f"this model supports at most {reference_limits['image']} image references",
        )

    first_paths = await _resolve_media_paths(
        project_dir, [body.first_frame_url] if body.first_frame_url else []
    )
    last_paths = await _resolve_media_paths(
        project_dir, [body.last_frame_url] if body.last_frame_url else []
    )
    first_path = first_paths[0] if first_paths else ""
    last_path = last_paths[0] if last_paths else ""
    if body.first_frame_url and not first_path:
        raise HTTPException(400, "first_frame_url could not be resolved")
    if body.last_frame_url and not last_path:
        raise HTTPException(400, "last_frame_url could not be resolved")

    reference_items = []
    if first_path:
        reference_items.append({"type": "image", "path": first_path, "role": "首帧"})
    if last_path:
        reference_items.append({"type": "image", "path": last_path, "role": "尾帧"})

    final_prompt = build_freezone_keyframe_video_prompt(
        user_prompt=body.prompt,
        camera_template_id=body.camera_template_id,
        marks=[item.model_dump() for item in body.marks],
        has_first_frame=bool(first_path),
        has_last_frame=bool(last_path),
    )
    job_id = _new_job_id()

    try:
        return await _start_or_enqueue_freezone_video_gen(
            ctx=ctx,
            username=username,
            project=project_name,
            project_dir=project_dir,
            output_dir=output_dir,
            job_id=job_id,
            prompt=final_prompt,
            reference_items=reference_items,
            # 关键帧画幅跟随首帧；仅尾帧时跟随尾帧，不接受固定比例。
            aspect_ratio="auto",
            resolution=normalize_video_resolution_for_backend(
                backend,
                body.resolution,
                _catalog_resolution_options(capabilities),
            ),
            duration_seconds=normalize_video_duration_for_backend(
                backend,
                body.duration_seconds,
                *_catalog_duration_bounds(capabilities),
            ),
            generate_audio=body.generate_audio,
            human_review=body.human_review,
            scene_optimize=body.scene_optimize,
            backend=backend,
            last_frame_path=last_path or None,
            canvas_id=body.canvas_id or None,
            node_id=body.node_id or None,
            product_operation_id=body.product_operation_id,
            generation_attempt_id=body.generation_attempt_id,
            model_id=body.model,
            catalog_id=_catalog_entry_id(capabilities) or None,
            gen_mode=execution_mode,
            requested_gen_mode=requested_mode,
            model_params=model_params,
            request_schema=request_schema,
            capabilities=capabilities,
        )
    except RuntimeError as exc:
        _handle_task_start_runtime_error(
            "failed to start freezone keyframe video task", exc
        )
        raise HTTPException(
            503, f"failed to start freezone keyframe video task: {exc}"
        ) from exc


@router.post("/projects/{project}/freezone/video/omni-gen", tags=[TAG_FREEZONE_VIDEO])
async def freezone_video_omni_gen(
    project: str,
    body: FreezoneVideoOmniGenRequest,
    user: dict = Depends(get_api_user),
):
    """视频处理：全能参考文生视频。

    支持文本、图像、视频、音频、文件和公开网页链接混合输入。
    """
    ctx, username, project_name, project_dir, output_dir = (
        await _resolve_freezone_project(project, user)
    )

    if not body.prompt.strip():
        raise HTTPException(400, "prompt is required")
    if body.camera_template_id and not get_video_camera_template(
        body.camera_template_id
    ):
        raise HTTPException(
            400, f"unknown camera_template_id: {body.camera_template_id}"
        )
    try:
        backend = await _resolve_catalog_video_backend(
            body.model,
            requester_user_id=ctx.requester_user_id,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    request_schema, model_params, capabilities = await _resolve_catalog_request(
        "video",
        body.model,
        body.model_params,
        mode=body.gen_mode,
        requester_user_id=ctx.requester_user_id,
    )
    mode_enabled = _catalog_mode_enabled(capabilities, "all_reference")
    if mode_enabled is False:
        raise HTTPException(400, "this model does not support omni reference mode")
    if mode_enabled is None and is_freezone_happyhorse_backend(backend):
        raise HTTPException(
            400, "HappyHorse video does not support omni reference mode"
        )
    if mode_enabled is None and not is_freezone_seedance2_backend(backend):
        raise HTTPException(
            400, "omni video currently only supports Seedance 2.0 models"
        )

    raw_reference_items = [item.model_dump() for item in body.references]
    reference_limits = _catalog_reference_limits(
        capabilities,
        image_default=9,
        video_default=3,
        audio_default=3,
        file_default=0,
        link_default=0,
    )
    try:
        validate_omni_reference_limits(
            raw_reference_items,
            image_max=reference_limits["image"],
            video_max=reference_limits["video"],
            audio_max=reference_limits["audio"],
            file_max=reference_limits["file"],
            link_max=reference_limits["link"],
            total_max=(
                sum(reference_limits.values())
                if capabilities
                and any(
                    type(capabilities.get(key)) is int
                    for key in (
                        "referenceImageMax",
                        "referenceVideoMax",
                        "referenceAudioMax",
                        "referenceFileMax",
                        "referenceLinkMax",
                    )
                )
                else 12
            ),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    reference_items: list[dict[str, str]] = []
    for item in raw_reference_items:
        reference_type = str(item.get("type") or "image")
        reference_url = str(item.get("url") or "").strip()
        if not reference_url:
            raise HTTPException(400, "reference url is required")
        if reference_type == "link":
            parsed = urlsplit(reference_url)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.username
                or parsed.password
            ):
                raise HTTPException(400, "reference link must be a public HTTP/HTTPS URL")
            resolved_reference = reference_url
        elif reference_type == "file" and reference_url.startswith(("http://", "https://")):
            resolved_reference = reference_url
        else:
            path_list = await _resolve_media_paths(project_dir, [reference_url])
            if not path_list:
                raise HTTPException(400, "reference url is required")
            resolved_reference = path_list[0]

        if reference_type == "file":
            allowed_types = capabilities.get("referenceFileTypes") if capabilities else None
            if isinstance(allowed_types, list) and allowed_types:
                extension = Path(unquote(urlsplit(reference_url).path)).suffix.lower().lstrip(".")
                normalized_types = {
                    str(value).strip().lower().lstrip(".") for value in allowed_types
                }
                if extension not in normalized_types:
                    raise HTTPException(
                        400,
                        "reference file type is not supported; expected one of: "
                        + ", ".join(str(value) for value in allowed_types),
                    )
        reference_items.append(
            {
                "type": reference_type,
                "path": resolved_reference,
                "role": str(item.get("role") or ""),
            }
        )

    # 音频时长必须在预扣积分和投递任务之前校验。
    try:
        await _validate_catalog_reference_audio_items(
            reference_items,
            capabilities=capabilities,
            backend=backend,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    if body.continuation and not any(
        item["type"] == "video" for item in reference_items
    ):
        raise HTTPException(400, "continuation requires a video reference")

    final_prompt = build_freezone_omni_video_prompt(
        user_prompt=body.prompt,
        theme=body.theme,
        camera_template_id=body.camera_template_id,
        marks=[item.model_dump() for item in body.marks],
        reference_items=reference_items,
        continuation=body.continuation,
    )
    job_id = _new_job_id()

    try:
        response = await _start_or_enqueue_freezone_video_gen(
            ctx=ctx,
            username=username,
            project=project_name,
            project_dir=project_dir,
            output_dir=output_dir,
            job_id=job_id,
            prompt=final_prompt,
            reference_items=reference_items,
            aspect_ratio=normalize_video_aspect_ratio(body.aspect_ratio),
            resolution=normalize_video_resolution_for_backend(
                backend,
                body.resolution,
                _catalog_resolution_options(capabilities),
            ),
            duration_seconds=normalize_video_duration_for_backend(
                backend,
                body.duration_seconds,
                *_catalog_duration_bounds(capabilities),
            ),
            generate_audio=body.generate_audio,
            human_review=body.human_review,
            scene_optimize=body.scene_optimize,
            backend=backend,
            canvas_id=body.canvas_id or None,
            node_id=body.node_id or None,
            product_operation_id=body.product_operation_id,
            generation_attempt_id=body.generation_attempt_id,
            model_id=body.model,
            catalog_id=_catalog_entry_id(capabilities) or None,
            # 智能续写按视频延长任务执行（任务类型发 extend）；计费、目录校验和节点
            # 历史仍认 requested_gen_mode，也就是全能参考。
            gen_mode="video_extend" if body.continuation else "all_reference",
            requested_gen_mode=body.gen_mode,
            model_params=model_params,
            request_schema=request_schema,
            capabilities=capabilities,
        )
    except RuntimeError as exc:
        _handle_task_start_runtime_error(
            "failed to start freezone omni video gen task", exc
        )
        raise HTTPException(
            503, f"failed to start freezone omni video gen task: {exc}"
        ) from exc

    counts = summarize_omni_reference_counts(raw_reference_items)
    return {
        **response,
        "meta": counts,
    }


@router.post("/projects/{project}/freezone/video/video-edit", tags=[TAG_FREEZONE_VIDEO])
async def freezone_video_edit(
    project: str,
    body: FreezoneVideoEditRequest,
    user: dict = Depends(get_api_user),
):
    """视频处理：视频编辑。

    输入 1 个源视频，并按目录能力发送参考图片和独立参考音频。
    """
    ctx, username, project_name, project_dir, output_dir = (
        await _resolve_freezone_project(project, user)
    )

    if body.camera_template_id and not get_video_camera_template(
        body.camera_template_id
    ):
        raise HTTPException(
            400, f"unknown camera_template_id: {body.camera_template_id}"
        )
    try:
        backend = await _resolve_catalog_video_backend(
            body.model,
            requester_user_id=ctx.requester_user_id,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    request_schema, model_params, capabilities = await _resolve_catalog_request(
        "video",
        body.model,
        body.model_params,
        mode=body.gen_mode,
        requester_user_id=ctx.requester_user_id,
    )
    mode_enabled = _catalog_mode_enabled(capabilities, "video_edit")
    if mode_enabled is False or (
        mode_enabled is None and not is_freezone_happyhorse_backend(backend)
    ):
        raise HTTPException(400, "this model does not support video_edit mode")

    if not body.video_url.strip():
        raise HTTPException(400, "video_url is required")
    video_paths = await _resolve_media_paths(project_dir, [body.video_url])
    if not video_paths:
        raise HTTPException(400, "video_url could not be resolved")

    image_paths = await _resolve_media_paths(project_dir, list(body.image_urls))
    if len(image_paths) != len(body.image_urls):
        raise HTTPException(400, "some image_urls could not be resolved")
    audio_paths = await _resolve_media_paths(project_dir, list(body.audio_urls))
    if len(audio_paths) != len(body.audio_urls):
        raise HTTPException(400, "some audio_urls could not be resolved")
    reference_limits = _catalog_reference_limits(
        capabilities,
        image_default=5,
        video_default=1,
        audio_default=0,
    )
    if reference_limits["video"] < 1:
        raise HTTPException(400, "this model does not support video references")
    if len(image_paths) > reference_limits["image"]:
        raise HTTPException(
            400,
            f"this model supports at most {reference_limits['image']} image references",
        )
    if len(audio_paths) > reference_limits["audio"]:
        raise HTTPException(
            400,
            f"this model supports at most {reference_limits['audio']} audio references",
        )

    reference_items: list[dict[str, str]] = [
        {"type": "video", "path": video_paths[0], "role": "视频编辑源"}
    ]
    for path in image_paths:
        reference_items.append({"type": "image", "path": path, "role": "图片参考"})
    for path in audio_paths:
        reference_items.append({"type": "audio", "path": path, "role": "配乐参考"})

    try:
        await _validate_catalog_reference_audio_items(
            reference_items,
            capabilities=capabilities,
            backend=backend,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    final_prompt = build_freezone_image_to_video_prompt(
        user_prompt=body.prompt,
        camera_template_id=body.camera_template_id,
        marks=[item.model_dump() for item in body.marks],
        reference_image_count=len(image_paths),
    )
    job_id = _new_job_id()

    try:
        return await _start_or_enqueue_freezone_video_gen(
            ctx=ctx,
            username=username,
            project=project_name,
            project_dir=project_dir,
            output_dir=output_dir,
            job_id=job_id,
            prompt=final_prompt,
            reference_items=reference_items,
            # 视频编辑的画幅与输出时长均跟随源视频；用户只选择分辨率。
            aspect_ratio="auto",
            resolution=normalize_video_resolution_for_backend(
                backend,
                body.resolution,
                _catalog_resolution_options(capabilities),
            ),
            duration_seconds=None,
            generate_audio=body.generate_audio,
            human_review=body.human_review,
            scene_optimize=None,
            backend=backend,
            audio_setting=body.audio_setting,
            canvas_id=body.canvas_id or None,
            node_id=body.node_id or None,
            product_operation_id=body.product_operation_id,
            generation_attempt_id=body.generation_attempt_id,
            model_id=body.model,
            catalog_id=_catalog_entry_id(capabilities) or None,
            gen_mode="video_edit",
            requested_gen_mode=body.gen_mode,
            model_params=model_params,
            request_schema=request_schema,
            capabilities=capabilities,
        )
    except RuntimeError as exc:
        _handle_task_start_runtime_error(
            "failed to start freezone video edit task", exc
        )
        raise HTTPException(
            503, f"failed to start freezone video edit task: {exc}"
        ) from exc


@router.post("/projects/{project}/freezone/video/video-extend", tags=[TAG_FREEZONE_VIDEO])
async def freezone_video_extend(
    project: str,
    body: FreezoneVideoExtendRequest,
    user: dict = Depends(get_api_user),
):
    """视频处理：从一个源视频的结尾继续生成指定时长。"""

    ctx, username, project_name, project_dir, output_dir = await _resolve_freezone_project(
        project, user
    )
    if not body.prompt.strip():
        raise HTTPException(400, "prompt is required")
    if body.camera_template_id and not get_video_camera_template(body.camera_template_id):
        raise HTTPException(400, f"unknown camera_template_id: {body.camera_template_id}")
    try:
        backend = await _resolve_catalog_video_backend(
            body.model,
            requester_user_id=ctx.requester_user_id,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    request_schema, model_params, capabilities = await _resolve_catalog_request(
        "video",
        body.model,
        body.model_params,
        mode=body.gen_mode,
        requester_user_id=ctx.requester_user_id,
    )
    if _catalog_mode_enabled(capabilities, "video_extend") is not True:
        raise HTTPException(400, "this model does not support video_extend mode")

    if not body.video_url.strip():
        raise HTTPException(400, "video_url is required")
    video_paths = await _resolve_media_paths(project_dir, [body.video_url])
    if not video_paths:
        raise HTTPException(400, "video_url could not be resolved")
    reference_limits = _catalog_reference_limits(
        capabilities,
        image_default=0,
        video_default=1,
        audio_default=0,
    )
    if reference_limits["video"] < 1:
        raise HTTPException(400, "this model does not support video references")

    reference_items = [
        {"type": "video", "path": video_paths[0], "role": "视频延长源"}
    ]
    final_prompt = build_freezone_video_extend_prompt(
        user_prompt=body.prompt,
        camera_template_id=body.camera_template_id,
    )
    job_id = _new_job_id()
    try:
        return await _start_or_enqueue_freezone_video_gen(
            ctx=ctx,
            username=username,
            project=project_name,
            project_dir=project_dir,
            output_dir=output_dir,
            job_id=job_id,
            prompt=final_prompt,
            reference_items=reference_items,
            # 延长任务沿用源视频画幅，但时长表示新生成片段的长度。
            aspect_ratio="auto",
            resolution=normalize_video_resolution_for_backend(
                backend,
                body.resolution,
                _catalog_resolution_options(capabilities),
            ),
            duration_seconds=normalize_video_duration_for_backend(
                backend,
                body.duration_seconds,
                *_catalog_duration_bounds(capabilities),
            ),
            generate_audio=body.generate_audio,
            human_review=body.human_review,
            scene_optimize=None,
            backend=backend,
            canvas_id=body.canvas_id or None,
            node_id=body.node_id or None,
            product_operation_id=body.product_operation_id,
            generation_attempt_id=body.generation_attempt_id,
            model_id=body.model,
            catalog_id=_catalog_entry_id(capabilities) or None,
            gen_mode="video_extend",
            requested_gen_mode=body.gen_mode,
            model_params=model_params,
            request_schema=request_schema,
            capabilities=capabilities,
        )
    except RuntimeError as exc:
        _handle_task_start_runtime_error(
            "failed to start freezone video extend task", exc
        )
        raise HTTPException(
            503, f"failed to start freezone video extend task: {exc}"
        ) from exc


@router.post(
    "/projects/{project}/freezone/video/erase",
    response_model=FreezoneJobAcceptedResponse,
    tags=[TAG_FREEZONE_VIDEO],
)
async def freezone_video_erase(
    project: str,
    body: FreezoneVideoEraseRequest,
    user: dict = Depends(get_api_user),
):
    """视频处理：智能去字幕 / 框选擦除。

    当前为稳定的一期实现：
    - `smart_subtitle`：自动估计底部字幕区域后执行视频擦除
    - `box`：按前端传入的固定框执行区域擦除
    """
    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )

    try:
        source_path = await _resolve_media_path(body.source_url, project_dir)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not source_path.exists():
        raise HTTPException(404, f"video source not found: {source_path}")
    if body.mode == "box" and None in {
        body.box_x,
        body.box_y,
        body.box_width,
        body.box_height,
    }:
        raise HTTPException(
            400, "box mode requires box_x, box_y, box_width and box_height"
        )

    try:
        job_id = _new_job_id()
        if ctx is not None:
            return await _enqueue_or_start_freezone_media_job(
                ctx=ctx,
                username=username,
                project=project_name,
                project_dir=project_dir,
                task_type="freezone_video_erase",
                job_id=job_id,
                payload={
                    "source_path": source_path.as_posix(),
                    "mode": body.mode,
                    "box_x": body.box_x,
                    "box_y": body.box_y,
                    "box_width": body.box_width,
                    "box_height": body.box_height,
                },
            )
        _start_freezone_video_erase_task(
            username=username,
            project=project_name,
            project_dir=project_dir,
            job_id=job_id,
            source_path=source_path,
            body=body,
        )
    except RuntimeError as exc:
        _handle_task_start_runtime_error(
            "failed to start freezone video erase task", exc
        )
        raise HTTPException(
            503, f"failed to start freezone video erase task: {exc}"
        ) from exc

    return _accepted_job_response(
        task_type="freezone_video_erase",
        username=username,
        project=project_name,
        job_id=job_id,
    )


async def _prepare_video_upscale(
    *,
    body: FreezoneVideoUpscaleRequest,
    project_dir: Path,
    requester_user_id: str,
) -> tuple[Path, dict[str, Any], dict[str, Any], dict[str, Any]]:
    try:
        source_path = await _resolve_media_path(body.source_url, project_dir)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not source_path.exists():
        raise HTTPException(404, f"video source not found: {source_path}")

    from novelvideo.freezone.jobs import probe_video_stream

    try:
        source_meta = await probe_video_stream(
            str(source_path),
            **({"verify_constant_frame_rate": True} if body.enhancement_model == "claymore" else {}),
        )
    except RuntimeError as exc:
        raise HTTPException(400, f"无法读取源视频信息: {exc}") from exc
    target_long_edge = VIDEO_UPSCALE_TARGET_LONG_EDGES[body.resolution]
    if max(int(source_meta["width"]), int(source_meta["height"])) >= target_long_edge:
        raise HTTPException(400, "目标分辨率必须高于源视频分辨率")

    if body.enhancement_model == "claymore":
        from novelvideo.freezone.video_enhancement import claymore_source_error

        if body.slowdown != "auto" or body.face_enhance or body.scene != "realistic":
            raise HTTPException(400, "虾驿视频增强不支持慢放、场景切换或人脸增强")
        if body.target_fps is not None and (body.target_fps != 60 or body.resolution != "1080p"):
            raise HTTPException(400, "虾驿补帧仅支持 1080P 和 60 FPS")
        source_error = claymore_source_error(source_meta, body.resolution, frame_rate=body.target_fps is not None)
        if source_error:
            raise HTTPException(400, source_error)

    if body.enhancement_model == "topaz":
        if not 0 < float(source_meta["fps"]) <= 120:
            raise HTTPException(400, "Topaz 仅支持 1–120 FPS 的源视频")
        if float(source_meta["duration"]) > 300:
            raise HTTPException(400, "Topaz 仅支持最长 300 秒的视频")
        if (
            target_long_edge
            / max(int(source_meta["width"]), int(source_meta["height"]))
            > 4
        ):
            raise HTTPException(400, "Topaz 最高支持 4 倍超分")
        fps = body.target_fps
        if fps is None and body.slowdown != "auto":
            fps = float(source_meta["fps"])
        if fps is not None and (not float(fps).is_integer() or not 16 <= fps <= 120):
            raise HTTPException(400, "Topaz 补帧和慢放需要选择 16–120 的整数目标帧率")
    upscale = await _resolve_video_processing_model(
        "video_upscale",
        requester_user_id=requester_user_id,
        scheme=body.enhancement_model,
    )
    frame_rate: dict[str, Any] | None = None
    from novelvideo.freezone.video_slowdown import topaz_requires_frame_rate

    needs_frame_rate = (
        topaz_requires_frame_rate(body.target_fps, body.slowdown)
        if body.enhancement_model == "topaz"
        else body.target_fps is not None or body.slowdown != "auto"
    )
    if needs_frame_rate:
        frame_rate = await _resolve_video_processing_model(
            "video_frame_rate",
            requester_user_id=requester_user_id,
            scheme=body.enhancement_model,
        )
    for label, model in (("视频超分", upscale), ("视频帧率调整", frame_rate)):
        if model is not None and body.resolution not in model["resolution_options"]:
            raise HTTPException(400, f"当前{label}模型不支持 {body.resolution} 分辨率")
    processing_models = {
        "upscale_backend": upscale["backend"],
        "upscale_model_params": upscale["model_params"],
        "upscale_request_schema": upscale["request_schema"],
        "frame_rate_backend": frame_rate["backend"] if frame_rate else None,
        "frame_rate_model_params": frame_rate["model_params"] if frame_rate else None,
        "frame_rate_request_schema": (
            frame_rate["request_schema"] if frame_rate else None
        ),
        **({"enhancement_model": "claymore"} if body.enhancement_model == "claymore" else {}),
    }
    billing = _video_enhance_billing(body, source_meta, upscale, frame_rate)
    return source_path, source_meta, processing_models, billing


async def _quote_video_enhancement(body: FreezoneVideoUpscaleRequest, billing: dict, user: dict):
    from novelvideo.ports import get_credit_quote

    quote = await get_credit_quote().generation_credit_quote(
        kind="feature", model="freezone.video_enhance", params=billing,
        quantity=1, product_surface="freezone",
        user_id=str(user.get("id") or user.get("user_id") or ""),
    )
    if body.enhancement_model == "claymore" and _media_model_catalog_is_authoritative():
        stages = (quote.params or {}).get("pricing_stages", [])
        if (
            quote.unit != "video_enhance"
            or not isinstance(stages, list)
            or len(stages) != len(billing["pricing_stages"])
            or any(
                not isinstance(stage, dict) or stage.get("enhancement_model") != "claymore"
                for stage in stages
            )
        ):
            raise HTTPException(409, "虾驿视频增强的独立费率尚未生效，请联系管理员")
    return quote


@router.post(
    "/projects/{project}/freezone/video/upscale/quote",
    tags=[TAG_FREEZONE_VIDEO],
)
async def freezone_video_upscale_quote(
    project: str,
    body: FreezoneVideoUpscaleRequest,
    user: dict = Depends(get_api_user),
):
    ctx, _username, _project_name, project_dir, _output_dir = await _resolve_freezone_project(
        project, user, required_role="viewer"
    )
    with library_file_scope():
        _source_path, _source_meta, _processing_models, billing = await _prepare_video_upscale(
            body=body, project_dir=project_dir, requester_user_id=ctx.requester_user_id,
        )
    quote = await _quote_video_enhancement(body, billing, user)
    original_cost = quote.original_total_cost
    display = quote.display
    if quote.discount_amount > 0 and original_cost is not None:
        display = f"{original_cost}→{quote.total_cost}"
    data = {"cost": quote.total_cost, "display": display}
    if quote.promotion:
        data["promotion"] = quote.promotion
    return {"ok": True, "data": data}


@router.post(
    "/projects/{project}/freezone/video/upscale",
    response_model=FreezoneJobAcceptedResponse,
    tags=[TAG_FREEZONE_VIDEO],
)
async def freezone_video_upscale(
    project: str,
    body: FreezoneVideoUpscaleRequest,
    user: dict = Depends(get_api_user),
):
    """视频处理：目录驱动的视频超分、慢放与补帧流水线。"""
    ctx, username, project_name, project_dir, _output_dir = await _resolve_freezone_project(
        project, user
    )
    history_context = {}
    if body.canvas_id and body.node_id:
        try:
            history_path = generation_history_path(project_dir, body.canvas_id, body.node_id)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if history_path.parent.name != body.canvas_id or history_path.stem != body.node_id:
            raise HTTPException(400, "invalid canvas or node history context")
        history_context = {"canvas_id": body.canvas_id, "node_id": body.node_id}
    source_path, source_meta, processing_models, billing = await _prepare_video_upscale(
        body=body, project_dir=project_dir, requester_user_id=ctx.requester_user_id,
    )
    if body.enhancement_model == "claymore" and _media_model_catalog_is_authoritative():
        await _quote_video_enhancement(body, billing, user)

    try:
        job_id = _new_job_id()
        if ctx is not None:
            workflow_link = _verified_workflow_media_link(
                ctx=ctx,
                project_dir=project_dir,
                canvas_id=body.canvas_id or None,
                node_id=body.node_id or None,
                operation_id=body.product_operation_id,
                attempt_id=body.generation_attempt_id,
            )
            return await _enqueue_freezone_background_job(
                ctx=ctx,
                project_dir=project_dir,
                task_type="freezone_video_upscale",
                job_id=job_id,
                queue_kind="ffmpeg",
                payload={
                    "source_path": source_path.as_posix(),
                    "resolution": body.resolution,
                    "target_fps": body.target_fps,
                    "smart_interpolation": body.smart_interpolation,
                    "slowdown": body.slowdown,
                    "scene": body.scene,
                    "face_enhance": body.face_enhance,
                    "source_meta": source_meta,
                    "billing": billing,
                    **processing_models,
                    **history_context,
                    **workflow_link,
                },
            )
        _start_freezone_video_upscale_task(
            username=username,
            project=project_name,
            project_id=ctx.project_id,
            project_dir=project_dir,
            job_id=job_id,
            source_path=source_path,
            body=body,
            processing_models=processing_models,
        )
    except RuntimeError as exc:
        _handle_task_start_runtime_error(
            "failed to start freezone video upscale task", exc
        )
        raise HTTPException(
            503,
            f"failed to start freezone video upscale task: {exc}",
        ) from exc

    return _accepted_job_response(
        task_type="freezone_video_upscale",
        username=username,
        project=project_name,
        job_id=job_id,
    )


@router.get(
    "/projects/{project}/freezone/video/upscale/probe",
    tags=[TAG_FREEZONE_VIDEO],
)
async def freezone_video_upscale_probe(
    project: str,
    source_url: str = Query(...),
    enhancement_model: Literal["standard", "topaz", "claymore"] = Query("standard"),
    user: dict = Depends(get_api_user),
):
    """读取源视频参数，供增强面板过滤无效的目标档位。"""
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user, required_role="viewer")
    )
    with library_file_scope():
        try:
            source_path = await _resolve_media_path(source_url, project_dir)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not source_path.exists():
            raise HTTPException(404, "video source not found")
        from novelvideo.freezone.jobs import probe_video_stream

        try:
            metadata = await probe_video_stream(
                str(source_path),
                **({"verify_constant_frame_rate": True} if enhancement_model == "claymore" else {}),
            )
        except RuntimeError as exc:
            raise HTTPException(400, f"无法读取源视频信息: {exc}") from exc
    catalog = await _scoped_media_model_catalog(
        "video",
        requester_user_id=ctx.requester_user_id,
    )
    metadata["upscale_resolutions"] = _video_processing_resolutions(
        _video_processing_entry(catalog, "video_upscale", enhancement_model)
    )
    metadata["frame_rate_resolutions"] = _video_processing_resolutions(
        _video_processing_entry(catalog, "video_frame_rate", enhancement_model), "video_frame_rate",
    )
    metadata["enhancement_models"] = [
        scheme
        for scheme in ("topaz", "standard", "claymore")
        if _video_processing_entry(catalog, "video_upscale", scheme) is not None
    ]
    if enhancement_model == "topaz":
        source_long_edge = max(int(metadata["width"]), int(metadata["height"]))
        metadata["upscale_resolutions"] = [
            value
            for value in metadata["upscale_resolutions"]
            if VIDEO_UPSCALE_TARGET_LONG_EDGES[value] / source_long_edge <= 4
        ]
    elif enhancement_model == "claymore":
        from novelvideo.freezone.video_enhancement import claymore_source_error

        configured = metadata["upscale_resolutions"]
        metadata["upscale_resolutions"] = [
            value for value in configured if claymore_source_error(metadata, value) is None
        ]
        metadata["frame_rate_resolutions"] = [
            value for value in metadata["frame_rate_resolutions"]
            if claymore_source_error(metadata, value, frame_rate=True) is None
        ]
        if configured and not metadata["upscale_resolutions"]:
            metadata["enhancement_error"] = claymore_source_error(metadata, configured[0])
    return {"ok": True, "data": metadata}


@router.post(
    "/projects/{project}/freezone/video/audio-separate",
    response_model=FreezoneJobAcceptedResponse,
    tags=[TAG_FREEZONE_VIDEO],
)
async def freezone_audio_separate(
    project: str,
    body: FreezoneAudioSeparateRequest,
    user: dict = Depends(get_api_user),
):
    """视频处理：音视频分离。

    当前轻量版会同时产出：
    - 提取出的纯音频
    - 去掉音轨后的无声视频
    """
    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )

    try:
        source_path = await _resolve_media_path(body.source_url, project_dir)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not source_path.exists():
        raise HTTPException(404, f"video source not found: {source_path}")

    try:
        job_id = _new_job_id()
        if ctx is not None:
            return await _enqueue_or_start_freezone_media_job(
                ctx=ctx,
                username=username,
                project=project_name,
                project_dir=project_dir,
                task_type="freezone_audio_separate",
                job_id=job_id,
                payload={
                    "source_path": source_path.as_posix(),
                    "target_episode": body.target_episode,
                    "target_beat": body.target_beat,
                },
            )
        _start_freezone_audio_separate_task(
            username=username,
            project=project_name,
            project_dir=project_dir,
            job_id=job_id,
            source_path=source_path,
            target_episode=body.target_episode,
            target_beat=body.target_beat,
        )
    except RuntimeError as exc:
        _handle_task_start_runtime_error(
            "failed to start freezone audio separate task", exc
        )
        raise HTTPException(
            503, f"failed to start freezone audio separate task: {exc}"
        ) from exc

    return _accepted_job_response(
        task_type="freezone_audio_separate",
        username=username,
        project=project_name,
        job_id=job_id,
    )


async def _audio_clone_choices(ctx: ProjectContext) -> list[dict]:
    from novelvideo.audio.voice_design_service import VoiceDesignError, project_audio_catalog

    try:
        entries, local = await project_audio_catalog(
            user_id=ctx.requester_user_id, project_id=ctx.project_id
        )
    except VoiceDesignError as exc:
        raise HTTPException(403 if exc.code == "voice_design_forbidden" else 503, exc.code) from exc
    # A voice-design target only speaks voices designed for it, so it cannot
    # clone from reference audio even though it shares the speech endpoint.
    design_targets = {
        str(entry["targetModel"]).lower() for entry in entries if entry.get("targetModel")
    }
    choices = []
    for entry in entries:
        key = str(entry.get("catalogId") or entry.get("id") or "")
        upstream = str(entry.get("gatewayModel") or entry.get("gateway_model") or key)
        ids = {key.lower(), upstream.lower(), str(entry.get("id") or "").lower()}
        if (
            not key
            or entry.get("enabled") is False
            or (entry.get("request") or {}).get("endpoint") != "audio/speech"
            or "lingshan-mu-11" in ids
        ):
            continue
        requires_voice_id = bool(ids & design_targets) or any(
            i.rsplit("/", 1)[-1].startswith("cosyvoice") for i in ids
        )
        choice = {
            "id": key,
            "label": entry.get("label") or key,
            "model": key if local else upstream,
            "requiresVoiceId": requires_voice_id,
        }
        # Prefer the canonical Seed mapping over aliases pointing to the same upstream.
        rank = (requires_voice_id, "seed-audio-1.0" not in ids, key.lower() != "seed-audio-1.0")
        choices.append((rank, choice))
    return [choice for _, choice in sorted(choices, key=lambda item: item[0])]


async def _audio_creation_models(ctx, operation):
    from novelvideo.freezone.audio_tasks import audio_task_models
    from novelvideo.audio.voice_design_service import (
        project_audio_catalog,
        VoiceDesignError,
    )
    from novelvideo.shared.runtime_env import uses_local_ce_runtime

    if ctx.owner_type == "organization" and uses_local_ce_runtime():
        raise HTTPException(403, "Audio model catalog access denied")
    try:
        entries, local = await project_audio_catalog(
            user_id=ctx.requester_user_id, project_id=ctx.project_id
        )
    except VoiceDesignError as exc:
        if exc.code == "voice_design_forbidden":
            raise HTTPException(403, "Audio model catalog access denied") from exc
        raise HTTPException(503, "Audio model catalog unavailable") from exc
    return audio_task_models(entries, local=local, operation=operation)


@router.get(
    "/projects/{project}/freezone/audio/tasks/models", tags=[TAG_FREEZONE_AUDIO]
)
async def freezone_audio_creation_models(
    project: str, operation: Operation, user: dict = Depends(get_api_user)
):
    ctx, *_ = await _resolve_freezone_project(project, user, required_role="viewer")
    return {"ok": True, "data": await _audio_creation_models(ctx, operation)}


async def _audio_creation_choice(ctx, body: AudioTaskQuoteInput):
    choices = await _audio_creation_models(ctx, body.operation)
    choice = next((entry for entry in choices if entry["id"] == body.model_id), None)
    if choice is None:
        raise HTTPException(409, "No accessible model supports this audio operation")
    return choice


async def _audio_creation_billing(project_dir, body: AudioTaskQuoteInput, choice: dict) -> dict:
    from subprocess import SubprocessError

    from novelvideo.freezone.audio_tasks import audio_task_billing

    try:
        return await asyncio.to_thread(audio_task_billing, project_dir, body, choice)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except (OSError, SubprocessError, KeyError) as exc:
        raise HTTPException(422, "Could not inspect input media for billing") from exc


@router.post("/projects/{project}/freezone/audio/tasks/quote", tags=[TAG_FREEZONE_AUDIO])
async def freezone_audio_creation_quote(
    project: str, body: AudioTaskQuoteInput, user: dict = Depends(get_api_user)
):
    from novelvideo.ports import get_credit_quote
    from novelvideo.shared.runtime_env import uses_local_ce_runtime

    if uses_local_ce_runtime():
        raise HTTPException(404, "Credit quotes are not available in CE")
    ctx, _, _, project_dir, _ = await _resolve_freezone_project(project, user, required_role="viewer")
    choice = await _audio_creation_choice(ctx, body)
    billing = await _audio_creation_billing(project_dir, body, choice)
    quote = await get_credit_quote().generation_credit_quote(
        kind="feature", model=billing["feature_key"], params=billing, quantity=1,
        product_surface="freezone", user_id=ctx.requester_user_id,
    )
    return {"ok": True, "data": {"cost": quote.total_cost}}


@router.post(
    "/projects/{project}/freezone/audio/tasks",
    response_model=FreezoneJobAcceptedResponse,
    tags=[TAG_FREEZONE_AUDIO],
)
async def freezone_audio_creation(
    project: str, body: AudioTaskInput, user: dict = Depends(get_api_user)
):
    from novelvideo.shared.runtime_env import uses_local_ce_runtime

    ctx, _, _, project_dir, _ = await _resolve_freezone_project(project, user)
    choice = await _audio_creation_choice(ctx, body)
    try:
        body.validate_inputs()
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    billing = {} if uses_local_ce_runtime() else {
        "billing": await _audio_creation_billing(project_dir, body, choice)
    }
    return await _enqueue_freezone_background_job(
        ctx=ctx,
        project_dir=project_dir,
        task_type=AUDIO_CREATION_TASK,
        job_id=_new_job_id(),
        payload={
            "request": body.model_dump(),
            "gateway_model": choice["model"],
            **billing,
        },
    )


@router.get("/projects/{project}/freezone/audio/models", tags=[TAG_FREEZONE_AUDIO])
async def freezone_audio_models(project: str, user: dict = Depends(get_api_user)):
    ctx, *_ = await _resolve_freezone_project(project, user, required_role="viewer")
    return {"ok": True, "data": await _audio_clone_choices(ctx)}


@router.post(
    "/projects/{project}/freezone/audio/speech",
    response_model=FreezoneJobAcceptedResponse,
    tags=[TAG_FREEZONE_AUDIO],
)
async def freezone_audio_speech(
    project: str,
    body: FreezoneAudioSpeechRequest,
    user: dict = Depends(get_api_user),
):
    """Freezone 音频节点：文本生成语音。"""
    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    workflow_link = _verified_workflow_media_link(
        ctx=ctx,
        project_dir=project_dir,
        canvas_id=body.canvas_id,
        node_id=body.node_id,
        operation_id=body.product_operation_id,
        attempt_id=body.generation_attempt_id,
    )
    account_voice_username = (
        ctx.requester_username
        if ctx is not None and ctx.requester_username
        else username
    )

    if not body.text.strip():
        raise HTTPException(400, "text is required")
    if len(body.text) > 10_000:
        raise HTTPException(400, "text must be <= 10000 characters")
    billable_chars = count_billable_text_chars(body.text)

    voice_ref_payload = body.voice_ref.model_dump() if body.voice_ref else None
    if body.speech_mode == "preset":
        # System voices are zero-config and must never be gated by project/custom
        # reference audio. The worker handles the preset model and voice directly.
        narration_style = ""
        speech_voice_source = f"preset:{body.preset_voice}"
    else:
        store = await make_sqlite_store_for_context(ctx)
        try:
            narration_style, speech_voice = await resolve_speech_voice(
                store=store,
                username=username,
                project=project_name,
                account_voice_username=account_voice_username,
                project_dir=project_dir,
                voice_ref=voice_ref_payload,
            )
            speech_voice_source = speech_voice.source
        except VoicePrerequisiteError as exc:
            logger.info(
                "freezone_audio_speech_voice_prereq_failed",
                extra={
                    "project_id": ctx.project_id,
                    "voice_ref_present": body.voice_ref is not None,
                    "voice_ref_scope": str(
                        (voice_ref_payload or {}).get("scope") or "default"
                    ),
                    "error_code": exc.error_code,
                },
            )
            return JSONResponse(
                status_code=409,
                content={"ok": False, "code": exc.error_code, "error": str(exc)},
            )
        finally:
            await store.close()

    clone_choice = None
    if body.speech_mode == "clone":
        choices = await _audio_clone_choices(ctx)
        clone_choice = next(
            (m for m in choices if not body.clone_model_id or m["id"] == body.clone_model_id),
            None,
        )
        if not clone_choice:
            raise HTTPException(409, "No available audio clone model matches the selection")
        if clone_choice["requiresVoiceId"]:
            raise HTTPException(409, "This speech model requires a provider voice ID, not reference audio")

    billing_params = {
        **(
            {
                "pricing_kind": "audio",
                "pricing_model": clone_choice["model"],
                "catalog_id": clone_choice["id"],
            }
            if clone_choice else {}
        ),
        "operation": "speech",
        "billable_chars": billable_chars,
        "pricing_quantity": billable_chars,
    }
    if _generation_billing_probe.get():
        raise _GenerationBillingProbe("freezone.audio_speech", billing_params, billable_chars)

    logger.info(
        "freezone_audio_speech_voice_resolved",
        extra={
            "project_id": ctx.project_id,
            "narration_style": narration_style,
            "voice_ref_present": body.voice_ref is not None,
            "voice_ref_scope": str((voice_ref_payload or {}).get("scope") or "default"),
            "speech_voice_source": speech_voice_source,
        },
    )

    try:
        job_id = _new_job_id()
        if ctx is not None:
            from novelvideo.api.routes.model_credits import (
                freezone_audio_task_billing,
            )

            # 音色解析要读的项目态在这里定型：投递方就是存放该项目的那台机器，
            # 执行方不必再回头读项目库。没装投射器时返回空片段，payload 逐字不变。
            projection_payload = await _task_projection_payload(
                ctx=ctx,
                username=username,
                project_name=project_name,
                episode=int(body.target_episode or 0),
                task_type="freezone_audio_speech",
                extra_config={"voice_ref": voice_ref_payload},
            )
            return await _enqueue_freezone_background_job(
                ctx=ctx,
                project_dir=project_dir,
                task_type="freezone_audio_speech",
                job_id=job_id,
                payload={
                    "text": body.text,
                    "emotion_prompt": body.emotion_prompt,
                    "voice_ref": voice_ref_payload,
                    **({"clone_model": clone_choice["model"]} if clone_choice else {}),
                    **(
                        {
                            "speech_mode": body.speech_mode,
                            "preset_model": body.preset_model,
                            "preset_voice": body.preset_voice,
                        }
                        if body.speech_mode == "preset"
                        else {}
                    ),
                    "account_voice_username": account_voice_username,
                    "target_episode": body.target_episode,
                    "target_beat": body.target_beat,
                    **({"canvas_id": body.canvas_id} if body.canvas_id else {}),
                    **({"node_id": body.node_id} if body.node_id else {}),
                    **workflow_link,
                    "billing": freezone_audio_task_billing("freezone.audio_speech", billing_params),
                    **projection_payload,
                },
            )
        _start_freezone_audio_speech_task(
            username=username,
            clone_model=clone_choice["model"] if clone_choice else None,
            project=project_name,
            account_voice_username=account_voice_username,
            project_id=ctx.project_id,
            project_dir=project_dir,
            job_id=job_id,
            body=body,
        )
    except RuntimeError as exc:
        _handle_task_start_runtime_error(
            "failed to start freezone audio speech task", exc
        )
        raise HTTPException(
            503, f"failed to start freezone audio speech task: {exc}"
        ) from exc

    return _accepted_job_response(
        task_type="freezone_audio_speech",
        username=username,
        project=project_name,
        job_id=job_id,
    )


@router.post(
    "/projects/{project}/freezone/audio/eleven-music",
    response_model=FreezoneJobAcceptedResponse,
    tags=[TAG_FREEZONE_AUDIO],
)
async def freezone_audio_eleven_music(
    project: str,
    body: FreezoneAudioMusicRequest,
    user: dict = Depends(get_api_user),
):
    """Freezone 音频节点：文本生成音乐。"""
    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    workflow_link = _verified_workflow_media_link(
        ctx=ctx,
        project_dir=project_dir,
        canvas_id=body.canvas_id,
        node_id=body.node_id,
        operation_id=body.product_operation_id,
        attempt_id=body.generation_attempt_id,
    )

    prompt = body.input.strip()
    if not prompt:
        raise HTTPException(400, "input is required")
    if len(prompt) > 4100:
        raise HTTPException(400, "input must be <= 4100 characters")

    billing_params = {
        "operation": "music",
        "model": body.model,
        "music_length_ms": body.music_length_ms,
    }
    if _generation_billing_probe.get():
        raise _GenerationBillingProbe("freezone.audio_music", billing_params, 1)

    try:
        job_id = _new_job_id()
        if ctx is not None:
            from novelvideo.api.routes.model_credits import (
                freezone_audio_task_billing,
            )

            return await _enqueue_freezone_background_job(
                ctx=ctx,
                project_dir=project_dir,
                task_type="freezone_audio_eleven_music",
                job_id=job_id,
                payload={
                    "input": prompt,
                    "model": body.model,
                    "response_format": body.response_format,
                    "music_length_ms": body.music_length_ms,
                    "force_instrumental": body.force_instrumental,
                    "respect_sections_durations": body.respect_sections_durations,
                    "output_format": body.output_format,
                    "canvas_id": body.canvas_id,
                    "node_id": body.node_id,
                    **workflow_link,
                    "billing": freezone_audio_task_billing("freezone.audio_music", billing_params),
                },
            )
        _raise_project_context_required("freezone_audio_eleven_music")
    except RuntimeError as exc:
        _handle_task_start_runtime_error(
            "failed to start freezone audio music task", exc
        )
        raise HTTPException(
            503, f"failed to start freezone audio music task: {exc}"
        ) from exc

    return _accepted_job_response(
        task_type="freezone_audio_eleven_music",
        username=username,
        project=project_name,
        job_id=job_id,
    )


@router.post(
    "/projects/{project}/freezone/video/compose",
    response_model=FreezoneJobAcceptedResponse,
    tags=[TAG_FREEZONE_VIDEO],
)
async def freezone_video_compose(
    project: str,
    body: FreezoneVideoComposeRequest,
    user: dict = Depends(get_api_user),
):
    """视频处理：按时间线描述异步导出成片。

    当前为 MVP 版本：
    - 支持顺序视频片段裁剪与拼接
    - 支持时间线空隙自动补黑场
    - 支持附加音频轨混音
    - 暂不支持重叠视频轨、转场和复杂特效
    """
    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )

    if not body.tracks:
        raise HTTPException(400, "tracks is required")

    resolved_tracks: list[dict] = []
    has_video_item = False
    for track in body.tracks:
        if not track.items:
            continue

        resolved_items: list[dict] = []
        for item in track.items:
            if item.source_end <= item.source_start:
                raise HTTPException(
                    400,
                    (
                        f"compose item {item.item_id} has invalid source range: "
                        "source_end must be > source_start"
                    ),
                )
            try:
                source_path = await _resolve_media_path(item.source_url, project_dir)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            if not source_path.exists():
                raise HTTPException(404, f"compose source not found: {source_path}")

            resolved_item = item.model_dump()
            resolved_item["source_path"] = str(source_path)
            resolved_items.append(resolved_item)

        if not resolved_items:
            continue

        if track.kind == "video":
            has_video_item = True
        resolved_track = track.model_dump()
        resolved_track["items"] = resolved_items
        resolved_tracks.append(resolved_track)

    if not resolved_tracks:
        raise HTTPException(400, "tracks must contain at least one media item")
    if not has_video_item:
        raise HTTPException(400, "video compose requires at least one video item")

    # 节点若在剪辑工作区里被手改过（人或 agent 经 Studio），film.html 才是真实的剪辑，
    # 成片按 film 渲染；没进过工作区或没改过的节点，时间线路径一字不动。
    studio_film = (
        studio_export_film_dir(project_dir, body.canvas_id, body.node_id)
        if openfilm_studio_enabled()
        else None
    )

    try:
        job_id = _new_job_id()
        return await _enqueue_or_start_freezone_media_job(
            ctx=ctx,
            username=username,
            project=project_name,
            project_dir=project_dir,
            task_type="freezone_video_compose",
            job_id=job_id,
            payload={
                "title": body.title,
                "canvas_id": body.canvas_id,
                "node_id": body.node_id,
                "resolution": body.resolution,
                "fps": body.fps,
                "background_color": body.background_color,
                "keep_original_audio": body.keep_original_audio,
                "cover_url": body.cover_url,
                "tracks": resolved_tracks,
                "studio_export": studio_film is not None,
            },
        )
    except RuntimeError as exc:
        _handle_task_start_runtime_error(
            "failed to start freezone video compose task", exc
        )
        raise HTTPException(
            503, f"failed to start freezone video compose task: {exc}"
        ) from exc


@router.post(
    "/projects/{project}/freezone/video/compose/studio",
    response_model=OkResponse,
    tags=[TAG_FREEZONE_VIDEO],
)
async def freezone_video_compose_studio(
    project: str,
    body: FreezoneVideoComposeStudioRequest,
    user: dict = Depends(get_api_user),
):
    """视频处理：把时间线落成 OpenFilm 工程，返回可内嵌的 Studio 编辑器地址。

    只负责编辑与预览；成片导出仍走 `/video/compose` 异步任务。
    """
    _require_openfilm_studio_enabled()
    ctx, _username, _project_name, project_dir, _output_dir = await _resolve_freezone_project(
        project, user
    )

    from novelvideo.freezone.studio_proxy import hosted_origins, public_session

    try:
        hosted_origins()
        await asyncio.to_thread(
            build_studio_film,
            project_dir=project_dir,
            canvas_id=body.canvas_id,
            node_id=body.node_id,
            title=body.title,
            resolution=body.resolution,
            background_color=body.background_color,
            keep_original_audio=body.keep_original_audio,
            tracks=body.tracks,
            rebuild=body.rebuild,
        )
        session = await ensure_studio_session(
            studio_film_for_node(
                project_dir=ctx.output_dir,
                state_dir=ctx.state_dir,
                runtime_dir=ctx.runtime_dir,
                canvas_id=body.canvas_id,
                node_id=body.node_id,
            ),
            host_back=body.host_back,
            host_back_label=body.host_back_label,
            lang=body.lang,
        )
        session = public_session(
            session,
            project=project,
            canvas=body.canvas_id,
            node=body.node_id,
        )
    except StudioError as exc:
        raise _studio_http_exception(exc) from exc

    return {"ok": True, "data": session}


_STUDIO_NODE_ID_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,128}$")
_STUDIO_MEDIA_URL_KEYS = ("resultVideoUrl", "videoUrl", "audioUrl", "imageUrl")


def _studio_http_exception(exc: StudioError) -> HTTPException:
    detail = {"code": exc.code, "message": str(exc)} if exc.code else str(exc)
    return HTTPException(exc.status_code, detail=detail)


def _require_openfilm_studio_enabled() -> None:
    """Hide every Studio API unless the local-only feature was explicitly enabled."""
    if not openfilm_studio_enabled():
        raise HTTPException(404, "not found")


def _studio_route_scope(canvas_id: str, node_id: str) -> None:
    if not CANVAS_ID_RE.match(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    if not _STUDIO_NODE_ID_RE.match(node_id or ""):
        raise HTTPException(400, "invalid node_id")


def _studio_canvas_node(canvas: dict | None, node_id: str) -> dict | None:
    if not isinstance(canvas, dict):
        return None
    for node in canvas.get("nodes") or []:
        if isinstance(node, dict) and node.get("id") == node_id:
            return node
    return None


def _studio_node_media(canvas: dict | None, node_id: str) -> tuple[str, str]:
    """A canvas node's finished media URL and a label for it."""
    node = _studio_canvas_node(canvas, node_id)
    data = node.get("data") if isinstance(node, dict) else None
    if not isinstance(data, dict):
        raise HTTPException(404, f"canvas node not found: {node_id}")
    for key in _STUDIO_MEDIA_URL_KEYS:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            label = next(
                (
                    str(data[name]).strip()
                    for name in ("label", "displayName", "title", "name")
                    if isinstance(data.get(name), str) and str(data[name]).strip()
                ),
                "",
            )
            return value.strip(), label
    raise HTTPException(409, f"canvas node {node_id} has no finished media to import")


async def _mark_video_compose_node_generating(
    state_dir: Path,
    canvas_id: str,
    node_id: str,
    *,
    task_key: str,
    job_id: str,
    actor: str,
) -> bool:
    """Claim the compose node for a server-started export so the result projects back.

    The task runner only writes ``resultVideoUrl`` when the node still carries this
    task's key, exactly as the browser does before it submits a compose. The save
    goes through ``save_canvas_async`` like every other route-side canvas write, so
    the lock wait and file I/O stay off the event loop.
    """

    def skip_if(existing: dict | None) -> dict | None:
        node = _studio_canvas_node(existing, node_id)
        if node is None or node.get("type") != "videoComposeNode":
            return {"claimed": False, "reason": "target_missing"}
        return None

    def build_payload(existing: dict | None) -> dict:
        if not isinstance(existing, dict):
            raise ValueError("canvas disappeared while claiming the compose node")
        updated = deepcopy(existing)
        node = _studio_canvas_node(updated, node_id)
        if node is None or not isinstance(node.get("data"), dict):
            raise ValueError("compose node disappeared while claiming it")
        node["data"].update(
            {
                "isGenerating": True,
                "generationStartedAt": int(time.time() * 1000),
                "generationTaskKey": task_key,
                "generationTaskType": "freezone_video_compose",
                "generationTaskJobId": job_id,
                "generationError": None,
            }
        )
        revision = existing.get("revision")
        updated["revision"] = revision + 1 if isinstance(revision, int) else 1
        updated["updated_at"] = canvas_store.utc_now_iso()
        updated["updated_by"] = actor
        updated["save_source"] = "studio_export"
        return updated

    saved = await canvas_store.save_canvas_async(
        state_dir,
        canvas_id,
        base_revision=None,
        build_payload=build_payload,
        skip_if=skip_if,
        enforce_revision=False,
        save_source="studio_export",
    )
    return not bool(
        saved.response_cache and saved.response_cache.get("claimed") is False
    )


def _studio_node_export(ctx: ProjectContext, canvas_id: str, node_id: str) -> dict[str, Any]:
    """Read the latest export from the node and its matching project task."""
    try:
        canvas = canvas_store.read_canvas(ctx.state_dir, canvas_id)
    except (OSError, canvas_store.CanvasStoreError):
        canvas = None
    node = _studio_canvas_node(canvas, node_id)
    data = node.get("data") if node else None
    if not isinstance(data, dict):
        data = {}
    job_id = str(data.get("generationTaskJobId") or "") or None
    task_key = str(data.get("generationTaskKey") or "") or None
    error = str(data.get("generationError") or "") or None
    video_url = str(data.get("resultVideoUrl") or "") or None
    status = "none"
    if task_key:
        status = "unknown"
        task = (
            get_task_manager().get_task_for_project(
                ctx, "freezone_video_compose", 0, scope=job_id
            )
            if job_id else None
        )
        if task is not None and project_task_state_key(
            task.task_type, task.project_id, task.episode, beat_num=task.beat_num, scope=task.scope
        ) == task_key:
            status = {
                "submitting": "running",
                "queued": "running",
                "running": "running",
                "failed": "failed",
                "cancelled": "failed",
                "completed": "completed",
            }.get(task.status, "unknown")
            if status == "failed":
                error = task.error or error
    elif error:
        status = "failed"
    elif video_url:
        status = "completed"
    return {
        "status": status,
        "job_id": job_id,
        "task_key": task_key,
        "error": error if status in {"failed", "unknown"} else None,
        "video_url": video_url if status == "completed" else None,
    }


@router.get(
    "/projects/{project}/freezone/canvases/{canvas_id}/compose/{node_id}/studio/film",
    tags=[TAG_FREEZONE_VIDEO],
)
async def freezone_studio_film(
    project: str,
    canvas_id: str,
    node_id: str,
    user: dict = Depends(get_api_user),
):
    """剪辑工作区：读取合成节点的 OpenFilm film（按 clip id 的轨道/片段摘要与 rev）。"""
    _require_openfilm_studio_enabled()
    _studio_route_scope(canvas_id, node_id)
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    try:
        result = await read_studio_film(
            project_dir=project_dir,
            state_dir=ctx.state_dir,
            runtime_dir=ctx.runtime_dir,
            canvas_id=canvas_id,
            node_id=node_id,
        )
    except StudioError as exc:
        raise _studio_http_exception(exc) from exc
    result["export"] = await run_in_threadpool(_studio_node_export, ctx, canvas_id, node_id)
    return result


@router.post(
    "/projects/{project}/freezone/canvases/{canvas_id}/compose/{node_id}/studio/edit",
    tags=[TAG_FREEZONE_VIDEO],
)
async def freezone_studio_film_edit(
    project: str,
    canvas_id: str,
    node_id: str,
    body: FreezoneStudioFilmEditRequest,
    user: dict = Depends(get_api_user),
):
    """剪辑工作区：按 clip id 编辑 film。冲突或非法编辑以 200 + ok=false 返回原因。"""
    _require_openfilm_studio_enabled()
    _studio_route_scope(canvas_id, node_id)
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    try:
        return await edit_studio_film(
            project_dir=project_dir,
            state_dir=ctx.state_dir,
            runtime_dir=ctx.runtime_dir,
            canvas_id=canvas_id,
            node_id=node_id,
            base_rev=body.base_rev,
            ops=body.ops,
        )
    except StudioError as exc:
        raise _studio_http_exception(exc) from exc


@router.post(
    "/projects/{project}/freezone/canvases/{canvas_id}/compose/{node_id}/studio/media",
    tags=[TAG_FREEZONE_VIDEO],
)
async def freezone_studio_import_media(
    project: str,
    canvas_id: str,
    node_id: str,
    body: FreezoneStudioMediaImportRequest,
    user: dict = Depends(get_api_user),
):
    """剪辑工作区：把画布节点的成品媒体（或项目内媒体地址）拷进 film 素材库。"""
    _require_openfilm_studio_enabled()
    _studio_route_scope(canvas_id, node_id)
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    source_url = str(body.source_url or "").strip()
    source_node_id = str(body.source_node_id or "").strip()
    label = body.label.strip()
    if source_node_id:
        canvas = await asyncio.to_thread(
            canvas_store.read_canvas, _canvas_state_project_dir(ctx, project_dir), canvas_id
        )
        node_url, node_label = _studio_node_media(canvas, source_node_id)
        source_url = source_url or node_url
        label = label or node_label
    try:
        return await import_media_to_film(
            project_dir=project_dir,
            state_dir=ctx.state_dir,
            runtime_dir=ctx.runtime_dir,
            canvas_id=canvas_id,
            node_id=node_id,
            source_url=source_url,
            source_node_id=source_node_id,
            label=label,
        )
    except StudioError as exc:
        raise _studio_http_exception(exc) from exc


@router.post(
    "/projects/{project}/freezone/canvases/{canvas_id}/compose/{node_id}/studio/export",
    tags=[TAG_FREEZONE_VIDEO],
)
async def freezone_studio_export(
    project: str,
    canvas_id: str,
    node_id: str,
    body: FreezoneStudioExportRequest,
    user: dict = Depends(get_api_user),
):
    """剪辑工作区：用 OpenFilm Studio 渲染 film 成片，结果回写到合成节点。"""
    _require_openfilm_studio_enabled()
    _studio_route_scope(canvas_id, node_id)
    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    try:
        film_dir = film_dir_for_node(project_dir, canvas_id, node_id)
    except StudioError as exc:
        raise _studio_http_exception(exc) from exc
    if not studio_film_exists(film_dir):
        raise HTTPException(
            404,
            detail={
                "code": STUDIO_FILM_MISSING,
                "message": "this compose node has no Studio film yet: "
                "open its compose workspace first",
            },
        )
    job_id = _new_job_id()
    task_key = project_task_state_key(
        "freezone_video_compose", ctx.project_id, 0, scope=job_id
    )
    claimed = await _mark_video_compose_node_generating(
        _canvas_state_project_dir(ctx, project_dir),
        canvas_id,
        node_id,
        task_key=task_key,
        job_id=job_id,
        actor=_canvas_actor_id(user),
    )
    if not claimed:
        raise HTTPException(404, f"compose node not found on canvas: {node_id}")
    try:
        response = await _enqueue_or_start_freezone_media_job(
            ctx=ctx,
            username=username,
            project=project_name,
            project_dir=project_dir,
            task_type="freezone_video_compose",
            job_id=job_id,
            payload={
                "title": body.title,
                "canvas_id": canvas_id,
                "node_id": node_id,
                "fps": body.fps,
                "resolution": "1080p",
                "tracks": [],
                "studio_export": True,
            },
        )
    except RuntimeError as exc:
        _handle_task_start_runtime_error("failed to start studio export task", exc)
        raise HTTPException(503, f"failed to start studio export task: {exc}") from exc
    data = response.get("data") if isinstance(response, dict) else None
    return {
        "ok": True,
        "status": "studio_export_started",
        "node_id": node_id,
        **(data if isinstance(data, dict) else {}),
    }


@router.post(
    "/projects/{project}/freezone/edit",
    response_model=FreezoneJobAcceptedResponse,
    tags=[TAG_FREEZONE_IMAGE],
)
async def freezone_edit(
    project: str,
    body: FreezoneEditRequest,
    user: dict = Depends(get_api_user),
):
    """图片处理：启动图生图 / 图编辑任务，返回 `task_key`。"""
    ctx, username, project_name, project_dir, output_dir = (
        await _resolve_freezone_project(project, user)
    )
    request_schema, model_params, catalog_entry = await _resolve_catalog_request(
        "image",
        body.model_id or body.model,
        body.model_params,
        mode=body.gen_mode,
        requester_user_id=ctx.requester_user_id,
    )
    execution_provider, execution_model = _catalog_image_execution_selection(
        catalog_entry,
        requested_provider=body.provider,
        requested_model=body.model,
    )
    return await _start_or_enqueue_freezone_edit_job(
        ctx=ctx,
        username=username,
        project=project_name,
        project_dir=project_dir,
        output_dir=output_dir,
        prompt=body.prompt,
        base_url=body.base_url,
        extra_reference_urls=list(body.extra_reference_urls or []),
        aspect_ratio=body.aspect_ratio,
        image_size=body.image_size,
        camera=body.camera,
        style=body.style,
        provider=execution_provider,
        model=execution_model,
        quality=body.quality,
        canvas_id=body.canvas_id or None,
        node_id=body.node_id or None,
        model_id=_catalog_entry_id(catalog_entry) or body.model_id or None,
        catalog_id=_catalog_entry_id(catalog_entry) or None,
        gen_mode=body.gen_mode or None,
        model_params=model_params,
        request_schema=request_schema,
        billing_feature_key="freezone.image_edit",
        billing_operation=body.gen_mode or "edit",
    )


@router.get(
    "/projects/{project}/freezone/jobs/{task_type}/{job_id}/result",
    tags=[TAG_FREEZONE_JOBS],
)
async def freezone_job_result(
    project: str,
    task_type: Literal[
        "freezone_gen",
        "freezone_edit",
        "freezone_upscale",
        "freezone_extract",
        "freezone_analyze",
        "freezone_video_story",
        "freezone_video_breakdown",
        "freezone_video_gen",
        "freezone_mask_edit",
        "freezone_video_erase",
        "freezone_video_upscale",
        "freezone_audio_separate",
        "freezone_audio_speech",
        "freezone_audio_eleven_music",
        "freezone_video_compose",
        "freezone_image_reverse_prompt",
        "freezone_image_to_3gs",
        "freezone_image_to_blockout",
        "freezone_image_vectorize",
        "freezone_image_animate_gif",
        "freezone_text_generate",
        "freezone_text_translate",
        "freezone_story_script",
    ],
    job_id: str,
    user: dict = Depends(get_api_user),
):
    """任务完成后，通过这个接口解析最终产物 URL。

    前端通过 `/projects/{project_id}/tasks/stream` 的 SSE 知道任务是否完成；
    这个接口只负责把 `(task_type, job_id)` 翻译成实际的 `/static/...` URL。
    """
    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user, required_role="viewer")
    )
    if ctx is not None:
        task = await run_in_threadpool(
            get_task_manager().get_task_for_project,
            ctx,
            task_type,
            0,
            scope=job_id,
        )
    else:
        task = await run_in_threadpool(
            get_task_manager().get_task,
            task_type,
            username,
            project_name,
            0,
            scope=job_id,
        )
    if task_type == "freezone_image_to_3gs":
        if task is not None:
            if task.status == "failed":
                return {
                    "ok": False,
                    "error": task.error or "job failed",
                    "status": task.status,
                    "logs": log_lines_text(task.logs[-10:]),
                }
            if task.status in {"pending", "starting", "running"}:
                return {
                    "ok": False,
                    "info": "job result not yet available",
                    "status": task.status,
                    "current_task": task.current_task,
                }
            if isinstance(task.result, dict):
                data = (
                    migrate_canvas_static_urls_in_memory(
                        task.result,
                        project_id=ctx.project_id,
                        owner_username=ctx.owner_username,
                        project_name=ctx.project_name,
                        project_dir=project_dir,
                    )
                    or task.result
                )
                splat_url = (
                    data.get("splat_url")
                    or data.get("ply_url")
                    or data.get("output_url")
                    or data.get("url")
                )
                for key in ("ply_path", "sog_path"):
                    value = data.get(key)
                    if isinstance(value, str) and value.startswith(str(project_dir)):
                        try:
                            rel = Path(value).relative_to(project_dir).as_posix()
                        except ValueError:
                            continue
                        splat_url = make_static_url_for_context(
                            ctx, rel, local_path=value
                        )
                        data[key] = splat_url
                if splat_url:
                    data.setdefault("output_url", splat_url)
                    data.setdefault("url", splat_url)
                    data.setdefault("ply_url", splat_url)
                    data.setdefault("splat_url", splat_url)
                    data.setdefault("media_type", "file")
                return {"ok": True, "data": data}

        artifact_dir = outputs_dir(project_dir, "freezone_image_to_3gs") / job_id
        candidates = sorted(artifact_dir.glob("*.sog")) or sorted(
            artifact_dir.glob("*.ply")
        )
        if candidates:
            out = candidates[0]
            rel = out.relative_to(project_dir).as_posix()
            url = make_static_url_for_context(ctx, rel, local_path=out)
            suffix = out.suffix.lower().lstrip(".")
            return {
                "ok": True,
                "data": {
                    "url": url,
                    "output_url": url,
                    "ply_url": url,
                    "splat_url": url,
                    "ply_path": url,
                    "splat_format": suffix if suffix in {"ply", "sog"} else "unknown",
                    "media_type": "file",
                    "size": out.stat().st_size,
                },
            }
        return {"ok": False, "info": "job result not yet on disk", "status": "unknown"}

    out = output_path_for_job(project_dir, task_type, job_id)
    if task_type in {"freezone_image_vectorize", "freezone_image_animate_gif"}:
        out = out.with_suffix(".svg" if task_type == "freezone_image_vectorize" else ".gif")
    if task_type == "freezone_image_reverse_prompt":
        out = _image_reverse_prompt_output_path(project_dir, job_id)
    if task_type == "freezone_image_to_blockout":
        out = _image_to_blockout_output_path(project_dir, job_id)
    if task_type == "freezone_video_erase":
        out = _video_erase_output_path(project_dir, job_id)
    if task_type == "freezone_video_upscale":
        out = _video_upscale_output_path(project_dir, job_id)
    if task_type == "freezone_audio_separate":
        audio_out = _audio_separate_audio_output_path(project_dir, job_id)
        mute_video_out = _audio_separate_mute_video_output_path(project_dir, job_id)
        if not mute_video_out.exists():
            if task is not None:
                if task.status == "failed":
                    return {
                        "ok": False,
                        "error": task.error or "job failed",
                        "status": task.status,
                        "logs": log_lines_text(task.logs[-10:]),
                    }
                if task.status in {"pending", "starting", "running"}:
                    return {
                        "ok": False,
                        "info": "job result not yet on disk",
                        "status": task.status,
                        "current_task": task.current_task,
                    }
            return {
                "ok": False,
                "info": "job result not yet on disk",
                "status": "unknown",
            }
        audio_rel = (
            audio_out.relative_to(project_dir).as_posix()
            if audio_out.exists()
            else None
        )
        mute_rel = mute_video_out.relative_to(project_dir).as_posix()
        task_result = getattr(task, "result", None) if task is not None else None
        push_metadata = {}
        if isinstance(task_result, dict):
            if task_result.get("pushable"):
                push_metadata["pushable"] = True
            if isinstance(task_result.get("slot_target"), dict):
                push_metadata["slot_target"] = task_result["slot_target"]
        return {
            "ok": True,
            "data": {
                "audio_url": (
                    make_static_url_for_context(ctx, audio_rel) if audio_rel else None
                ),
                "audio_size": audio_out.stat().st_size if audio_out.exists() else 0,
                "mute_video_url": make_static_url_for_context(ctx, mute_rel),
                "mute_video_size": mute_video_out.stat().st_size,
                **push_metadata,
            },
        }
    if task_type == "freezone_audio_speech":
        out = freezone_audio_speech_output_path(project_dir, job_id)
    if task_type == "freezone_audio_eleven_music":
        out = freezone_audio_eleven_music_output_path(project_dir, job_id)
    if task_type == "freezone_video_compose":
        out = _video_compose_output_path(project_dir, job_id)
    if task_type == "freezone_text_translate":
        out = _text_translate_output_path(project_dir, job_id)
    if task_type == "freezone_text_generate":
        out = _text_generate_output_path(project_dir, job_id)
    if task_type == "freezone_story_script":
        out = _story_script_output_path(project_dir, job_id)
    if task_type == "freezone_video_breakdown":
        # 拉片没有「磁盘兜底」：breakdown.json 里存的是绝对路径（runner 拿到后才
        # 换成 static URL），直接回给前端既没用又漏了服务器目录结构。所以只认
        # 任务结果，任务还没完成就如实说没完成。
        if task is not None:
            if task.status == "failed":
                return {
                    "ok": False,
                    "error": task.error or "job failed",
                    "status": task.status,
                    "logs": task.logs[-10:],
                }
            if task.status != "completed":
                return {
                    "ok": False,
                    "info": "job result not yet available",
                    "status": task.status,
                    "current_task": task.current_task,
                }
        task_result = getattr(task, "result", None) if task is not None else None
        if isinstance(task_result, dict):
            return {"ok": True, "data": task_result}
        return {"ok": False, "info": "job result not yet available", "status": "unknown"}
    if task_type in {"freezone_analyze", "freezone_video_story"}:
        if task is not None:
            if task.status == "failed":
                return {
                    "ok": False,
                    "error": task.error or "job failed",
                    "status": task.status,
                    "logs": log_lines_text(task.logs[-10:]),
                }
            if task.status != "completed":
                return {
                    "ok": False,
                    "info": "job result not yet available",
                    "status": task.status,
                    "current_task": task.current_task,
                }
        task_result = getattr(task, "result", None) if task is not None else None
        if isinstance(task_result, dict):
            if task_type == "freezone_video_story":
                task_result = _public_freezone_video_story_result(task_result)
            return {"ok": True, "data": task_result}
        analysis_out = (
            outputs_dir(project_dir, "freezone_analyze") / job_id / "analysis.json"
        )
        if analysis_out.exists():
            data = json.loads(analysis_out.read_text(encoding="utf-8"))
            if task_type == "freezone_video_story" and isinstance(data, dict):
                data = _public_freezone_video_story_result(data)
            return {"ok": True, "data": data}
    if not out.exists():
        for suffix in (".webp", ".mp4", ".mov", ".webm"):
            candidate = out.with_suffix(suffix)
            if candidate.exists():
                out = candidate
                break
    if not out.exists():
        if task is not None:
            if task.status == "failed":
                return {
                    "ok": False,
                    "error": task.error or "job failed",
                    "status": task.status,
                    "logs": log_lines_text(task.logs[-10:]),
                }
            if task.status in {"pending", "starting", "running"}:
                return {
                    "ok": False,
                    "info": "job result not yet on disk",
                    "status": task.status,
                    "current_task": task.current_task,
                }
        return {"ok": False, "info": "job result not yet on disk", "status": "unknown"}
    if task_type in {
        "freezone_image_reverse_prompt",
        "freezone_image_to_blockout",
        "freezone_text_generate",
        "freezone_text_translate",
        "freezone_story_script",
    }:
        return {"ok": True, "data": json.loads(out.read_text(encoding="utf-8"))}
    rel = out.relative_to(project_dir).as_posix()
    task_result = getattr(task, "result", None) if task is not None else None
    push_metadata = {}
    if isinstance(task_result, dict):
        for key in ("gif_task_type", "gif_job_id", "gif_task_key", "gif_queue", "gif_enqueue_error", "gif_url", "svg_url", "output_url"):
            if key in task_result:
                push_metadata[key] = task_result[key]
        if task_result.get("pushable"):
            push_metadata["pushable"] = True
        if isinstance(task_result.get("slot_target"), dict):
            push_metadata["slot_target"] = task_result["slot_target"]
        if task_type == "freezone_video_compose" and isinstance(
            task_result.get("cover_url"), str
        ):
            push_metadata["cover_url"] = task_result["cover_url"]
    return {
        "ok": True,
        "data": {
            "url": make_static_url_for_context(ctx, rel, local_path=out),
            "size": out.stat().st_size,
            **push_metadata,
        },
    }


@router.get(
    "/projects/{project}/freezone/skills/runs/{run_id}/result",
    response_model=SkillRunResult,
    tags=[TAG_FREEZONE_SKILLS],
)
async def freezone_skill_run_result(
    project: str,
    run_id: str,
    user: dict = Depends(get_api_user),
):
    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user, required_role="viewer")
    )
    metadata = _read_skill_run_metadata(project_dir, run_id)
    if isinstance(metadata.get("outputs"), list):
        return SkillRunResult(
            run_id=run_id,
            status=(
                "done"
                if metadata.get("status") == "completed"
                else str(metadata.get("status"))
            ),
            outputs=[SkillRunOutput(**item) for item in metadata["outputs"]],
            task_key=metadata.get("task_key"),
            task_type=metadata.get("task_type"),
            job_id=metadata.get("job_id"),
        )

    task_type = str(metadata.get("task_type") or "")
    job_id = str(metadata.get("job_id") or "")
    if not task_type or not job_id:
        _raise_skill_error(
            500,
            code="skill_run_metadata_incomplete",
            category="runtime",
            message="skill run metadata missing task_type/job_id",
            retryable=True,
            user_action_hint="Retry the skill run. If this repeats, inspect stored run metadata.",
        )
    try:
        task_episode = int(metadata.get("task_episode") or 0)
    except (TypeError, ValueError):
        task_episode = 0
    task_scope = str(metadata.get("task_scope") or job_id)
    task_beat_num_raw = metadata.get("task_beat_num")
    try:
        task_beat_num = (
            int(task_beat_num_raw) if task_beat_num_raw is not None else None
        )
    except (TypeError, ValueError):
        task_beat_num = None
    if ctx is not None:
        task = await run_in_threadpool(
            get_task_manager().get_task_for_project,
            ctx,
            task_type,
            task_episode,
            beat_num=task_beat_num,
            scope=task_scope,
        )
    else:
        task = await run_in_threadpool(
            get_task_manager().get_task,
            task_type,
            username,
            project_name,
            task_episode,
            beat_num=task_beat_num,
            scope=task_scope,
        )
    task_status = getattr(task, "status", None)
    if task is not None and task_status == "failed":
        return SkillRunResult(
            run_id=run_id,
            status="failed",
            outputs=[],
            task_key=metadata.get("task_key"),
            task_type=task_type,
            job_id=job_id,
            error=SkillErrorEnvelope(
                code="skill_run_failed",
                category="runtime",
                message=task.error or "job failed",
                retryable=False,
                user_action_hint="Review the failed job logs before retrying.",
            ),
        )
    if task_status != "completed":
        return SkillRunResult(
            run_id=run_id,
            status=_skill_run_status_from_task_status(task_status),
            outputs=[],
            task_key=metadata.get("task_key"),
            task_type=task_type,
            job_id=job_id,
        )
    task_result = getattr(task, "result", None) if task is not None else None
    output_metadata = dict(metadata.get("output") or {})
    nested_outputs = _normalize_task_result_outputs(
        task_result=task_result,
        output_metadata=output_metadata,
        project_dir=project_dir,
        ctx=ctx,
        username=username,
        project_name=project_name,
    )
    if nested_outputs:
        finalized_outputs = await _finalize_skill_run_outputs(
            project=project,
            project_dir=project_dir,
            ctx=ctx,
            metadata=metadata,
            outputs=[item.model_dump(mode="json") for item in nested_outputs],
            user=user,
        )
        return SkillRunResult(
            run_id=run_id,
            status="done",
            outputs=[SkillRunOutput(**item) for item in finalized_outputs],
            task_key=metadata.get("task_key"),
            task_type=task_type,
            job_id=job_id,
        )
    image_url = _extract_result_image_url(task_result)
    if not image_url:
        image_url = _static_url_for_task_result_path(
            task_result=task_result,
            project_dir=project_dir,
            ctx=ctx,
            username=username,
            project_name=project_name,
        )
    if not image_url and getattr(task, "status", None) == "completed":
        image_url = _static_url_for_skill_slot_target(
            output_metadata=output_metadata,
            project_dir=project_dir,
            ctx=ctx,
        )
    out = _skill_output_path_for_job(project_dir, task_type, job_id)
    if not image_url and out is not None:
        rel = out.relative_to(project_dir).as_posix()
        image_url = make_static_url_for_context(ctx, rel, local_path=out)
    if image_url:
        finalized_outputs = await _finalize_skill_run_outputs(
            project=project,
            project_dir=project_dir,
            ctx=ctx,
            metadata=metadata,
            outputs=[{**output_metadata, "image_url": image_url}],
            user=user,
        )
        return SkillRunResult(
            run_id=run_id,
            status="done",
            outputs=[SkillRunOutput(**item) for item in finalized_outputs],
            task_key=metadata.get("task_key"),
            task_type=task_type,
            job_id=job_id,
        )
    return SkillRunResult(
        run_id=run_id,
        status=_skill_run_status_from_task_status(task_status),
        outputs=[],
        task_key=metadata.get("task_key"),
        task_type=task_type,
        job_id=job_id,
    )


# ============================================================
# 画布（F5）
# ============================================================


def _default_push_target_for_preset(body: PresetCanvasRequest) -> dict:
    if body.scope == "episode":
        return {"kind": "manual", "episode": body.episode}
    if body.scope == "beat":
        slot = body.primary_slot or "render"
        kind = "director_render" if slot == "render" else slot
        return {
            "kind": kind,
            "episode": body.episode,
            "beat": body.beat,
        }
    if body.scope == "asset" and body.asset_kind in {
        "identity",
        "portrait",
        "character",
    }:
        if body.asset_kind in {"portrait", "character"}:
            return {"kind": "portrait", "character": body.character}
        return {
            "kind": "identity",
            "character": body.character,
            "identity_id": body.identity_id,
        }
    if body.scope == "asset" and body.asset_kind in {
        "scene",
        "scene_master",
        "scene_reverse_master",
        "scene_spatial_layout",
        "scene_360",
        "scene_director_pano_360",
        "scene_3gs_active_ply",
        "scene_3gs_master_ply",
        "scene_3gs_reverse_ply",
        "scene_3gs_pano_ply",
        "scene_3gs_custom_scene",
        "scene_3gs_collision_glb",
    }:
        scene_id = body.asset_id or body.identity_id or body.character
        scene_kind = "scene_master" if body.asset_kind == "scene" else body.asset_kind
        return {"kind": scene_kind, "scene_id": scene_id}
    if body.scope == "asset" and body.asset_kind in {"prop", "prop_ref"}:
        prop_id = body.asset_id or body.identity_id or body.character
        return {"kind": "prop_ref", "prop_id": prop_id}
    return {"kind": "manual"}


def _latest_preset_canvas(project_dir: Path, preset_key: str) -> str | None:
    return canvas_store.latest_preset_canvas(project_dir, preset_key)


def _canonical_preset_canvas(
    project_dir: Path,
    *,
    preset_key: str,
    canvas_id: str,
) -> str | None:
    payload = canvas_store.read_canvas(project_dir, canvas_id)
    if not isinstance(payload, dict):
        return None
    preset = (payload.get("metadata") or {}).get("preset")
    if isinstance(preset, dict) and preset.get("preset_key") == preset_key:
        return canvas_id
    return None


def _preset_key_from_canvas_metadata(metadata: dict | None) -> str | None:
    if not isinstance(metadata, dict):
        return None
    preset = metadata.get("preset")
    if not isinstance(preset, dict):
        return None
    existing = preset.get("preset_key")
    if isinstance(existing, str) and existing.strip():
        return existing.strip()
    scope = preset.get("scope")
    if not isinstance(scope, str) or not scope:
        return None
    try:
        return preset_key_for_request(
            scope=scope,
            episode=(
                preset.get("episode")
                if isinstance(preset.get("episode"), int)
                else None
            ),
            beat=preset.get("beat") if isinstance(preset.get("beat"), int) else None,
            primary_slot=(
                preset.get("primary_slot")
                if isinstance(preset.get("primary_slot"), str)
                else None
            ),
            asset_kind=(
                preset.get("asset_kind")
                if isinstance(preset.get("asset_kind"), str)
                else None
            ),
            character=(
                preset.get("character")
                if isinstance(preset.get("character"), str)
                else None
            ),
            identity_id=(
                preset.get("identity_id")
                if isinstance(preset.get("identity_id"), str)
                else None
            ),
            asset_id=(
                preset.get("asset_id")
                if isinstance(preset.get("asset_id"), str)
                else None
            ),
        )
    except ValueError:
        return None


def _canvas_state_project_dir(
    ctx: ProjectContext | None, output_project_dir: Path
) -> Path:
    if ctx is not None:
        return Path(ctx.state_dir)
    return output_project_dir


def _canvas_actor_id(user: dict) -> str:
    return str(user.get("id") or user.get("user_id") or user.get("username") or "")


def _canvas_scope_from_payload(canvas_id: str, payload: dict) -> str:
    raw_scope = payload.get("canvas_scope")
    if raw_scope in {"default", "episode", "beat", "asset"}:
        return raw_scope
    preset = (
        (payload.get("metadata") or {}).get("preset")
        if isinstance(payload, dict)
        else None
    )
    preset_scope = preset.get("scope") if isinstance(preset, dict) else None
    if preset_scope in {"episode", "beat", "asset"}:
        return preset_scope
    return "default"


def _merge_canvas_metadata(existing: dict | None, incoming: dict) -> None:
    existing_meta = existing.get("metadata") if isinstance(existing, dict) else None
    incoming_meta = incoming.get("metadata")
    if isinstance(existing_meta, dict) and isinstance(incoming_meta, dict):
        incoming["metadata"] = {**existing_meta, **incoming_meta}
    elif isinstance(existing_meta, dict) and incoming_meta is None:
        incoming["metadata"] = existing_meta


SERVER_ONLY_CANVAS_METADATA_KEYS = (
    "canvas_origin", "creator_username", "agent_origin", "create_request_id",
)
CREATE_ROUTE_ONLY_CANVAS_METADATA_KEYS = ("agent_origin", "create_request_id")


def _prepare_canvas_payload_for_write(
    *,
    project_id: str,
    canvas_id: str,
    body: CanvasPayload | None,
    raw_payload: dict | None = None,
    existing: dict | None = None,
    user: dict,
    server_metadata: dict | None = None,
) -> dict:
    now = canvas_store.utc_now_iso()
    actor_id = _canvas_actor_id(user)
    payload = (
        body.model_dump(
            exclude={"base_revision", "client_save_id", "allow_empty_overwrite"},
            exclude_none=True,
        )
        if body is not None
        else dict(raw_payload or {})
    )
    payload.setdefault("nodes", [])
    payload.setdefault("edges", [])
    payload.setdefault("viewport", None)
    if "metadata" not in payload:
        payload["metadata"] = None
    _merge_canvas_metadata(existing, payload)
    # Server keys are set by the create route and preserved on every other write.
    metadata = payload.get("metadata")
    if isinstance(metadata, dict):
        metadata = metadata.copy()
        if isinstance(existing, dict):
            stored_metadata = existing.get("metadata")
            if not isinstance(stored_metadata, dict):
                stored_metadata = {}
            for key in SERVER_ONLY_CANVAS_METADATA_KEYS:
                if key in stored_metadata:
                    metadata[key] = stored_metadata[key]
                else:
                    metadata.pop(key, None)
        elif existing is None:
            for key in CREATE_ROUTE_ONLY_CANVAS_METADATA_KEYS:
                metadata.pop(key, None)
        payload["metadata"] = metadata
    if server_metadata is not None:
        payload["metadata"] = {
            **(metadata if isinstance(metadata, dict) else {}), **server_metadata,
        }
    _sync_frame_context_reference_edges(payload)

    current_revision = existing.get("revision") if isinstance(existing, dict) else None
    if not isinstance(current_revision, int):
        current_revision = None
    payload["schema_version"] = 2
    payload["canvas_id"] = canvas_id
    payload["project_id"] = project_id
    payload["canvas_scope"] = _canvas_scope_from_payload(canvas_id, payload)
    payload["owner_principal_type"] = (
        payload.get("owner_principal_type")
        or (existing or {}).get("owner_principal_type")
        or "user"
    )
    payload["owner_principal_id"] = (
        payload.get("owner_principal_id")
        or (existing or {}).get("owner_principal_id")
        or actor_id
    )
    payload["access_model"] = (
        payload.get("access_model")
        or (existing or {}).get("access_model")
        or "project_role"
    )
    payload["min_project_role"] = (
        payload.get("min_project_role")
        or (existing or {}).get("min_project_role")
        or "editor"
    )
    payload["created_by"] = (
        (existing or {}).get("created_by") or payload.get("created_by") or actor_id
    )
    payload["created_at"] = (
        (existing or {}).get("created_at") or payload.get("created_at") or now
    )
    payload["updated_by"] = actor_id
    payload["updated_at"] = now
    payload["revision"] = (current_revision + 1) if current_revision is not None else 1
    payload.pop("base_revision", None)
    return payload


async def _refresh_preset_canvas_payload_on_read(
    *,
    ctx: ProjectContext,
    username: str,
    project_name: str,
    project_dir: Path,
    payload: dict,
) -> dict:
    metadata = (
        payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    )
    preset = metadata.get("preset") if isinstance(metadata.get("preset"), dict) else {}
    if preset.get("scope") != "beat":
        return payload

    try:
        episode = int(preset.get("episode") or 0)
        beat = int(preset.get("beat") or 0)
    except (TypeError, ValueError):
        return payload
    if episode <= 0 or beat <= 0:
        return payload

    primary_slot = str(preset.get("primary_slot") or "").strip() or "render"
    store = await make_sqlite_store_for_context(ctx)
    try:
        context = await build_beat_preset_context(
            project_id=ctx.project_id,
            username=username,
            project=project_name,
            project_dir=project_dir,
            store=store,
            episode=episode,
            beat=beat,
            primary_slot=primary_slot,
        )
    except Exception as exc:  # noqa: BLE001 - stale canvas is better than failed read
        logger.warning(
            "failed to refresh beat preset canvas from mainline: ep=%s beat=%s: %s",
            episode,
            beat,
            exc,
        )
        return payload
    finally:
        close = getattr(store, "close", None)
        if close:
            result = close()
            if asyncio.iscoroutine(result):
                await result

    fresh_payload = build_canvas_payload_from_context(
        context=context,
        preset_key=str(preset.get("preset_key") or ""),
        default_push_target={
            "kind": "sketch" if primary_slot == "sketch" else "frame",
            "episode": episode,
            "beat": beat,
        },
        created_at=str(preset.get("created_at") or canvas_store.utc_now_iso()),
    )
    merged = _merge_restored_preset_canvas(fresh_payload, payload)
    for key in (
        "schema_version",
        "canvas_id",
        "project_id",
        "canvas_scope",
        "owner_principal_type",
        "owner_principal_id",
        "access_model",
        "min_project_role",
        "created_by",
        "created_at",
        "updated_by",
        "updated_at",
        "revision",
    ):
        if key in payload:
            merged[key] = payload[key]
    _stamp_canvas_mainline_context_project_id(merged, ctx.project_id)
    _sync_frame_context_reference_edges(merged)
    return merged


def _stamp_canvas_mainline_context_project_id(payload: dict, project_id: str) -> None:
    def stamp_contexts(value) -> None:
        if isinstance(value, list):
            for item in value:
                if (
                    isinstance(item, dict)
                    and item.get("kind")
                    and not item.get("projectId")
                ):
                    item["projectId"] = project_id

    stamp_contexts(payload.get("mainline_context"))
    metadata = payload.get("metadata")
    if isinstance(metadata, dict):
        for ref in metadata.get("references") or []:
            if isinstance(ref, dict):
                stamp_contexts(ref.get("mainline_context"))
    for node in payload.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        data = node.get("data")
        if isinstance(data, dict):
            stamp_contexts(data.get("mainline_context"))


def _raise_canvas_store_http(exc: Exception) -> None:
    if isinstance(exc, canvas_store.CanvasStoryGroupLimit):
        raise HTTPException(409, {"code": "story_group_limit", "error": str(exc)}) from exc
    if isinstance(exc, canvas_store.CanvasCorruptError):
        raise HTTPException(500, str(exc)) from exc
    if isinstance(exc, canvas_store.CanvasBaseRevisionRequired):
        raise HTTPException(409, str(exc)) from exc
    if isinstance(exc, canvas_store.CanvasRevisionConflict):
        raise HTTPException(
            409,
            {
                "code": "canvas_revision_conflict",
                "error": "canvas revision conflict",
                "current_revision": exc.current_revision,
                "base_revision": exc.base_revision,
            },
        ) from exc
    if isinstance(exc, canvas_store.CanvasIdempotencyConflict):
        raise HTTPException(
            409,
            {
                "code": "canvas_idempotency_conflict",
                "client_save_id": exc.client_save_id,
            },
        ) from exc
    if isinstance(exc, canvas_store.CanvasInvalidHistoryId):
        raise HTTPException(400, str(exc)) from exc
    if isinstance(exc, canvas_store.CanvasHistoryNotFound):
        raise HTTPException(404, str(exc)) from exc
    if isinstance(exc, canvas_store.DangerousEmptyCanvasOverwrite):
        raise HTTPException(
            400,
            {
                "code": "dangerous_empty_canvas_overwrite",
                "old_nodes": exc.old_nodes,
                "new_nodes": exc.new_nodes,
                "save_source": exc.save_source,
            },
        ) from exc
    if isinstance(exc, CanvasLockBusy):
        raise HTTPException(
            503,
            {"code": "canvas_lock_busy", "canvas_id": exc.canvas_id},
            headers={"Retry-After": "1"},
        ) from exc
    raise exc


def _merge_restored_preset_canvas(
    new_payload: dict, existing_payload: dict | None
) -> dict:
    """Restore preset-managed graph while preserving user experiment nodes.

    Preset restore should refresh protected mainline context/workflow/artifact
    nodes from current DB facts, but it must not discard free side experiments
    or already-produced candidates on the same canvas.
    """
    if not isinstance(existing_payload, dict):
        return new_payload

    new_nodes = [n for n in new_payload.get("nodes") or [] if isinstance(n, dict)]
    new_edges = [e for e in new_payload.get("edges") or [] if isinstance(e, dict)]
    new_node_ids = {str(n.get("id")) for n in new_nodes if n.get("id")}
    new_edge_ids = {str(e.get("id")) for e in new_edges if e.get("id")}

    preserved_nodes: list[dict] = []
    for node in existing_payload.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        node_id = str(node.get("id") or "")
        if not node_id:
            preserved_nodes.append(node)
            continue
        if node_id in new_node_ids:
            continue
        if _is_preset_managed_canvas_node(node):
            continue
        preserved_nodes.append(node)

    final_node_ids = new_node_ids | {
        str(n.get("id")) for n in preserved_nodes if n.get("id")
    }
    # preset-managed 节点之间的 edge 归 preset 管 — 旧 preset emit 过、新 preset
    # 不 emit 了的(比如 edge 方向反转、删了 workflow trigger 等)就该消失。
    # 不然旧 edge 会跟新 edge 共存,画布出现重复/交叉连线 (X 形)。
    preset_managed_node_ids = {
        str(n.get("id"))
        for n in [*new_nodes, *preserved_nodes]
        if n.get("id") and _is_preset_managed_canvas_node(n)
    }
    preserved_edges: list[dict] = []
    for edge in existing_payload.get("edges") or []:
        if not isinstance(edge, dict):
            continue
        edge_id = str(edge.get("id") or "")
        if edge_id and edge_id in new_edge_ids:
            continue
        source = str(edge.get("source") or "")
        target = str(edge.get("target") or "")
        if not source or not target:
            continue
        if source not in final_node_ids or target not in final_node_ids:
            continue
        edge_data = edge.get("data") if isinstance(edge.get("data"), dict) else {}
        # Edges between two preset-managed nodes normally belong to the preset
        # layer, including legacy edges emitted before explicit edge flags
        # existed. User-created role-binding edges are the exception: they carry
        # edgeKind=role_binding and must survive refresh.
        if (
            source in preset_managed_node_ids
            and target in preset_managed_node_ids
            and isinstance(edge_data, dict)
            and edge_data.get("edgeKind") != "role_binding"
        ):
            continue
        preserved_edges.append(edge)

    new_payload["nodes"] = [*new_nodes, *preserved_nodes]
    new_payload["edges"] = [*new_edges, *preserved_edges]
    new_payload["viewport"] = existing_payload.get("viewport") or new_payload.get(
        "viewport"
    )
    return new_payload


def _node_projection_key(node: dict) -> str | None:
    data = node.get("data") if isinstance(node.get("data"), dict) else {}
    value = data.get("projection_key")
    return value if isinstance(value, str) and value else None


def _edge_projection_key(edge: dict) -> str | None:
    data = edge.get("data") if isinstance(edge.get("data"), dict) else {}
    value = data.get("projection_key")
    return value if isinstance(value, str) and value else None


def _is_replaceable_projection_node(node: dict, projection_key: str) -> bool:
    data = node.get("data") if isinstance(node.get("data"), dict) else {}
    if data.get("user_spawned") is True:
        return False
    return (
        data.get("preset_managed") is True
        and data.get("projection_key") == projection_key
    )


def _projection_is_intact_in_payload(
    existing_payload: dict | None, projection_key: str
) -> bool:
    """画布里这个投影是不是还「成组」的。

    facts_signature 只描述上游事实（角色/分镜的内容），完全看不到画布自己的结构。
    组节点一旦丢了——历史 id 撞车被别人的组顶掉、迁移后成员脱离 parent——上游事实又
    没变，refresh 就会一路 noop，散落的成员永远收不回组里。所以 noop 之前还得确认
    结构是完好的。

    判据：该 projection_key 的每个成员节点都挂在同一个属于自己的组节点下。没有成员
    时视为完好（没有可修的东西）。
    """
    if not isinstance(existing_payload, dict):
        return True
    nodes = [
        node for node in existing_payload.get("nodes") or [] if isinstance(node, dict)
    ]
    own_group_ids = {
        str(node.get("id"))
        for node in nodes
        if node.get("type") == "groupNode"
        and node.get("id")
        and _is_replaceable_projection_node(node, projection_key)
    }
    members = [
        node
        for node in nodes
        if node.get("type") != "groupNode"
        and _is_replaceable_projection_node(node, projection_key)
    ]
    if not members:
        return True
    return all(str(node.get("parentId") or "") in own_group_ids for node in members)


def _is_replaceable_projection_edge(edge: dict, projection_key: str) -> bool:
    data = edge.get("data") if isinstance(edge.get("data"), dict) else {}
    if data.get("user_spawned") is True:
        return False
    return (
        data.get("preset_managed") is True
        and data.get("projection_key") == projection_key
    )


def _archive_projection_node(node: dict) -> dict:
    archived = dict(node)
    data = dict(archived.get("data") if isinstance(archived.get("data"), dict) else {})
    projection_key = data.get("projection_key")
    data.pop("preset_managed", None)
    data.pop("projection_key", None)
    if isinstance(projection_key, str) and projection_key:
        data["source_projection_key"] = projection_key
    data["projection_archived"] = True
    data["user_spawned"] = True
    archived["data"] = data
    return archived


def _user_owned_projection_node(node: dict) -> dict:
    """Return a user-owned node with projection management fields removed."""
    data = node.get("data") if isinstance(node.get("data"), dict) else {}
    if not isinstance(data, dict) or data.get("user_spawned") is not True:
        return node
    projection_key = data.get("projection_key")
    if not projection_key and data.get("preset_managed") is not True:
        return node
    cleaned = dict(node)
    next_data = dict(data)
    next_data.pop("preset_managed", None)
    next_data.pop("projection_key", None)
    if isinstance(projection_key, str) and projection_key:
        next_data.setdefault("source_projection_key", projection_key)
    cleaned["data"] = next_data
    return cleaned


def _merge_projected_preset_canvas(
    *,
    incoming_payload: dict,
    existing_payload: dict | None,
    projection_key: str,
) -> dict:
    """Refresh one projected preset subgraph without deleting user work.

    Only backend-owned nodes/edges matching ``projection_key`` are replaceable.
    User-spawned nodes, ordinary nodes, other projections, and user edges are
    preserved. If a user edge still points at an old preset node that the new
    projection no longer emits, the old node is archived into user-owned data
    instead of leaving a dangling edge.
    """
    if not isinstance(existing_payload, dict):
        return incoming_payload

    incoming_nodes = [
        node for node in incoming_payload.get("nodes") or [] if isinstance(node, dict)
    ]
    incoming_edges = [
        edge for edge in incoming_payload.get("edges") or [] if isinstance(edge, dict)
    ]
    incoming_node_ids = {
        node.get("id") for node in incoming_nodes if isinstance(node.get("id"), str)
    }

    existing_nodes = [
        node for node in existing_payload.get("nodes") or [] if isinstance(node, dict)
    ]
    existing_edges = [
        edge for edge in existing_payload.get("edges") or [] if isinstance(edge, dict)
    ]

    user_edge_endpoints: set[str] = set()
    for edge in existing_edges:
        if _is_replaceable_projection_edge(edge, projection_key):
            continue
        source = edge.get("source")
        target = edge.get("target")
        if isinstance(source, str):
            user_edge_endpoints.add(source)
        if isinstance(target, str):
            user_edge_endpoints.add(target)

    merged_nodes: list[dict] = []
    existing_replaceable_nodes_by_id = {
        node.get("id"): node
        for node in existing_nodes
        if isinstance(node.get("id"), str)
        and _is_replaceable_projection_node(node, projection_key)
    }
    next_incoming_nodes: list[dict] = []
    for node in incoming_nodes:
        node_id = node.get("id")
        existing_node = existing_replaceable_nodes_by_id.get(node_id)
        if isinstance(existing_node, dict) and node.get("type") == existing_node.get(
            "type"
        ):
            updated_node = dict(node)
            for layout_key in (
                "position",
                "style",
                "width",
                "height",
                "parentId",
                "extent",
            ):
                if layout_key in existing_node:
                    value = existing_node[layout_key]
                    updated_node[layout_key] = (
                        dict(value) if isinstance(value, dict) else value
                    )
            next_incoming_nodes.append(updated_node)
            continue
        next_incoming_nodes.append(node)

    for node in existing_nodes:
        node_id = node.get("id")
        if not _is_replaceable_projection_node(node, projection_key):
            merged_nodes.append(_user_owned_projection_node(node))
            continue
        if node_id in incoming_node_ids:
            continue
        if isinstance(node_id, str) and node_id in user_edge_endpoints:
            merged_nodes.append(_archive_projection_node(node))
    merged_nodes.extend(next_incoming_nodes)

    final_node_ids = {
        node.get("id") for node in merged_nodes if isinstance(node.get("id"), str)
    }
    merged_edges: list[dict] = []
    for edge in existing_edges:
        if _is_replaceable_projection_edge(edge, projection_key):
            continue
        source = edge.get("source")
        target = edge.get("target")
        if isinstance(source, str) and source not in final_node_ids:
            continue
        if isinstance(target, str) and target not in final_node_ids:
            continue
        merged_edges.append(edge)
    merged_edges.extend(incoming_edges)

    merged = dict(existing_payload)
    merged["nodes"] = merged_nodes
    merged["edges"] = merged_edges
    metadata = dict(
        existing_payload.get("metadata")
        if isinstance(existing_payload.get("metadata"), dict)
        else {}
    )
    incoming_metadata = (
        incoming_payload.get("metadata")
        if isinstance(incoming_payload.get("metadata"), dict)
        else {}
    )
    projections = dict(
        metadata.get("projections")
        if isinstance(metadata.get("projections"), dict)
        else {}
    )
    incoming_projections = (
        incoming_metadata.get("projections")
        if isinstance(incoming_metadata.get("projections"), dict)
        else {}
    )
    if projection_key in incoming_projections:
        projections[projection_key] = incoming_projections[projection_key]
    metadata["projections"] = projections
    metadata["last_projection_key"] = projection_key
    merged["metadata"] = metadata
    return merged


def _remove_projected_preset_canvas(
    *,
    existing_payload: dict,
    projection_key: str,
) -> dict:
    """Remove one projected preset subgraph while preserving user work.

    Matching preset-managed projection nodes/edges are removed. User-spawned
    nodes are preserved even if they carry the same projection_key as
    provenance; edges dangling after projection removal are dropped.
    """
    if not isinstance(existing_payload, dict):
        return existing_payload

    existing_nodes = [
        node for node in existing_payload.get("nodes") or [] if isinstance(node, dict)
    ]
    existing_edges = [
        edge for edge in existing_payload.get("edges") or [] if isinstance(edge, dict)
    ]

    kept_nodes = [
        _user_owned_projection_node(node)
        for node in existing_nodes
        if not _is_replaceable_projection_node(node, projection_key)
    ]
    kept_node_ids = {
        node.get("id") for node in kept_nodes if isinstance(node.get("id"), str)
    }

    kept_edges: list[dict] = []
    for edge in existing_edges:
        if _is_replaceable_projection_edge(edge, projection_key):
            continue
        source = edge.get("source")
        target = edge.get("target")
        if isinstance(source, str) and source not in kept_node_ids:
            continue
        if isinstance(target, str) and target not in kept_node_ids:
            continue
        kept_edges.append(edge)

    merged = dict(existing_payload)
    merged["nodes"] = kept_nodes
    merged["edges"] = kept_edges
    metadata = dict(
        existing_payload.get("metadata")
        if isinstance(existing_payload.get("metadata"), dict)
        else {}
    )
    projections = dict(
        metadata.get("projections")
        if isinstance(metadata.get("projections"), dict)
        else {}
    )
    projections.pop(projection_key, None)
    metadata["projections"] = projections
    if metadata.get("last_projection_key") == projection_key:
        metadata.pop("last_projection_key", None)
    merged["metadata"] = metadata
    return merged


def _is_preset_managed_canvas_node(node: dict) -> bool:
    """Decide whether a restored canvas node is preset-managed.

    Current protocol is intentionally strict: only explicit
    `data.preset_managed === True` gives preset ownership. Pre-release
    heuristic fields such as workflow_kind, __freezone_source, mainline_role,
    artifact_role, or mainline_context are treated as user data unless the
    explicit ownership flag is present.
    """
    data = node.get("data") if isinstance(node.get("data"), dict) else {}
    if not isinstance(data, dict):
        return False
    return data.get("preset_managed") is True


_PRESET_FACTS_SIGNATURE_OMIT_KEYS = {
    "created_at",
    "createdAt",
    "dragging",
    "measured",
    "position",
    "revision",
    "resizing",
    "selected",
    "updated_at",
    "updatedAt",
}


def _canonical_preset_facts_value(value):
    if isinstance(value, dict):
        return {
            key: _canonical_preset_facts_value(raw_value)
            for key, raw_value in sorted(value.items())
            if key not in _PRESET_FACTS_SIGNATURE_OMIT_KEYS
            and not (isinstance(key, str) and key.startswith("__runtime"))
        }
    if isinstance(value, list):
        return [_canonical_preset_facts_value(item) for item in value]
    return value


def _preset_facts_signature(payload: dict) -> str:
    nodes = [
        node
        for node in payload.get("nodes") or []
        if isinstance(node, dict) and _is_preset_managed_canvas_node(node)
    ]
    preset_node_ids = {str(node.get("id")) for node in nodes if node.get("id")}
    edges: list[dict] = []
    for edge in payload.get("edges") or []:
        if not isinstance(edge, dict):
            continue
        data = edge.get("data") if isinstance(edge.get("data"), dict) else {}
        source = str(edge.get("source") or "")
        target = str(edge.get("target") or "")
        if (
            data.get("preset_managed") is True
            or source in preset_node_ids
            or target in preset_node_ids
        ):
            edges.append(edge)
    canonical = {
        "nodes": sorted(
            (_canonical_preset_facts_value(node) for node in nodes),
            key=lambda node: (
                str(node.get("id") or "") if isinstance(node, dict) else ""
            ),
        ),
        "edges": sorted(
            (_canonical_preset_facts_value(edge) for edge in edges),
            key=lambda edge: (
                str(edge.get("source") or "") if isinstance(edge, dict) else "",
                str(edge.get("target") or "") if isinstance(edge, dict) else "",
                str(edge.get("id") or "") if isinstance(edge, dict) else "",
            ),
        ),
    }
    return canvas_store.canvas_request_hash(canonical)


def _stamp_preset_facts_signature(payload: dict, signature: str) -> None:
    metadata = payload.setdefault("metadata", {})
    if not isinstance(metadata, dict):
        metadata = {}
        payload["metadata"] = metadata
    preset = metadata.setdefault("preset", {})
    if not isinstance(preset, dict):
        preset = {}
        metadata["preset"] = preset
    preset["facts_signature"] = signature


def _stamp_projection_key(payload: dict, projection_key: str) -> None:
    nodes = [
        node
        for node in payload.get("nodes") or []
        if isinstance(node, dict) and _is_preset_managed_canvas_node(node)
    ]
    preset_node_ids = {str(node.get("id")) for node in nodes if node.get("id")}
    for node in nodes:
        data = node.setdefault("data", {})
        if isinstance(data, dict):
            data["preset_managed"] = True
            data["projection_key"] = projection_key
    for edge in payload.get("edges") or []:
        if not isinstance(edge, dict):
            continue
        source = str(edge.get("source") or "")
        target = str(edge.get("target") or "")
        data = edge.setdefault("data", {})
        if not isinstance(data, dict):
            data = {}
            edge["data"] = data
        if (
            data.get("preset_managed") is True
            or source in preset_node_ids
            or target in preset_node_ids
        ):
            data["preset_managed"] = True
            data["projection_key"] = projection_key


def _projection_group_id(projection_key: str) -> str:
    """一个 projection_key 一个组 id。

    slug 只是给人看的可读部分，是**有损**的：中文角色名会被整段换成 ``_`` 再 strip
    掉，``asset:character:林小满`` 和 ``asset:character:顾南城`` 都会塌成
    ``asset_character``——两个角色于是共用一个组 id，第二个人进虾画时组名被顶掉、
    两个人的节点挤进同一个组。唯一性一律交给 key 的稳定摘要来保证。
    """
    slug = re.sub(r"[^A-Za-z0-9]+", "_", projection_key).strip("_").lower()[:35]
    digest = canvas_store.canvas_request_hash({"projection_key": projection_key})[:12]
    if not slug:
        return f"projection_group_{digest}"
    return f"projection_group_{slug}_{digest}"


def _projection_group_label(body: ProjectionPresetCanvasRequest) -> str:
    if body.scope == "beat" and body.episode is not None and body.beat is not None:
        return f"EP{body.episode}/B{body.beat}"
    if body.scope == "episode" and body.episode is not None:
        return f"EP{body.episode}"
    if body.scope == "asset":
        if body.character:
            return str(body.character)
        if body.asset_id:
            return str(body.asset_id)
        if body.identity_id:
            return str(body.identity_id)
        if body.asset_kind:
            return str(body.asset_kind)
    return body.projection_key


# 各节点类型的实际渲染尺寸（前端 CSS 里的设计宽高）。preset 产出的节点大多不带
# width/height/style，兜底值 320x180 比真实渲染小一大截，组框按它算出来就会把成员
# 夹成一堆（成员带 extent:"parent"，React Flow 会把它们钳回小框里）。
_NODE_DESIGN_SIZES: dict[str, tuple[float, float]] = {
    "textAnnotationNode": (440.0, 320.0),
    "uploadNode": (320.0, 350.0),
    "imageNode": (640.0, 520.0),
    "imageGenNode": (580.0, 360.0),
    "exportImageNode": (580.0, 360.0),
    "beatContextNode": (420.0, 560.0),
    "skillNode": (380.0, 520.0),
    "videoNode": (580.0, 380.0),
    "audioNode": (480.0, 210.0),
    "scriptNode": (480.0, 320.0),
    "videoStoryNode": (720.0, 360.0),
    "pano360ViewerNode": (900.0, 480.0),
    "threeDWorldNode": (480.0, 360.0),
    "previzNode": (340.0, 210.0),
}
_DEFAULT_NODE_DESIGN_SIZE = (320.0, 200.0)


def _node_display_size(node: dict) -> tuple[float, float]:
    """节点的渲染尺寸，优先取前端量出来的真值。

    measured 是前端把节点渲染出来后回写的实际盒子，最准；其次是显式 width/height，
    再次是 style，最后按节点类型取设计尺寸。
    """
    style = node.get("style") if isinstance(node.get("style"), dict) else {}
    measured = node.get("measured") if isinstance(node.get("measured"), dict) else {}
    design_width, design_height = _NODE_DESIGN_SIZES.get(
        str(node.get("type") or ""), _DEFAULT_NODE_DESIGN_SIZE
    )

    def _pick(*candidates, fallback: float) -> float:
        for candidate in candidates:
            try:
                value = float(candidate)
            except (TypeError, ValueError):
                continue
            if value > 0:
                return value
        return fallback

    width = _pick(
        measured.get("width"),
        node.get("width"),
        style.get("width"),
        fallback=design_width,
    )
    height = _pick(
        measured.get("height"),
        node.get("height"),
        style.get("height"),
        fallback=design_height,
    )
    return max(1.0, width), max(1.0, height)


def _wrap_projection_payload_in_group(
    payload: dict,
    *,
    projection_key: str,
    label: str,
) -> dict:
    nodes = [node for node in payload.get("nodes") or [] if isinstance(node, dict)]
    child_nodes = [
        node
        for node in nodes
        if node.get("type") != "groupNode"
        and _is_replaceable_projection_node(node, projection_key)
    ]
    if not child_nodes:
        return payload

    bounds = {
        "min_x": float("inf"),
        "min_y": float("inf"),
        "max_x": float("-inf"),
        "max_y": float("-inf"),
    }
    for node in child_nodes:
        position = (
            node.get("position") if isinstance(node.get("position"), dict) else {}
        )
        try:
            x = float(position.get("x") or 0)
        except (TypeError, ValueError):
            x = 0.0
        try:
            y = float(position.get("y") or 0)
        except (TypeError, ValueError):
            y = 0.0
        width, height = _node_display_size(node)
        bounds["min_x"] = min(bounds["min_x"], x)
        bounds["min_y"] = min(bounds["min_y"], y)
        bounds["max_x"] = max(bounds["max_x"], x + width)
        bounds["max_y"] = max(bounds["max_y"], y + height)

    if not all(
        map(
            lambda value: value != float("inf") and value != float("-inf"),
            bounds.values(),
        )
    ):
        return payload

    side_padding = 20
    top_padding = 34
    bottom_padding = 20
    group_x = round(bounds["min_x"] - side_padding)
    group_y = round(bounds["min_y"] - top_padding)
    group_width = round(max(220, bounds["max_x"] - bounds["min_x"] + side_padding * 2))
    group_height = round(
        max(140, bounds["max_y"] - bounds["min_y"] + top_padding + bottom_padding)
    )
    group_id = _projection_group_id(projection_key)
    group_node = {
        "id": group_id,
        "type": "groupNode",
        "position": {"x": group_x, "y": group_y},
        "style": {"width": group_width, "height": group_height},
        "data": {
            "label": label,
            "displayName": label,
            "preset_managed": True,
            "projection_key": projection_key,
        },
    }

    child_ids = {str(node.get("id")) for node in child_nodes if node.get("id")}
    next_nodes: list[dict] = []
    inserted_group = False
    for node in nodes:
        if not inserted_group and str(node.get("id") or "") in child_ids:
            next_nodes.append(group_node)
            inserted_group = True
        if str(node.get("id") or "") not in child_ids:
            if node.get("id") != group_id:
                next_nodes.append(node)
            continue
        updated = dict(node)
        position = (
            updated.get("position") if isinstance(updated.get("position"), dict) else {}
        )
        try:
            x = float(position.get("x") or 0)
        except (TypeError, ValueError):
            x = 0.0
        try:
            y = float(position.get("y") or 0)
        except (TypeError, ValueError):
            y = 0.0
        updated["parentId"] = group_id
        updated["extent"] = "parent"
        updated["position"] = {
            "x": round(x - group_x),
            "y": round(y - group_y),
        }
        next_nodes.append(updated)

    if not inserted_group:
        next_nodes.insert(0, group_node)
    payload["nodes"] = next_nodes
    return payload


def _stamp_projection_metadata(
    payload: dict,
    *,
    projection_key: str,
    preset_key: str,
    body: ProjectionPresetCanvasRequest,
    facts_signature: str,
) -> None:
    metadata = payload.setdefault("metadata", {})
    if not isinstance(metadata, dict):
        metadata = {}
        payload["metadata"] = metadata
    metadata.pop("preset", None)
    projections = metadata.setdefault("projections", {})
    if not isinstance(projections, dict):
        projections = {}
        metadata["projections"] = projections
    projections[projection_key] = {
        "projection_key": projection_key,
        "preset_key": preset_key,
        "scope": body.scope,
        "request": body.model_dump(
            exclude={"base_revision", "force_refresh"},
            exclude_none=True,
        ),
        "facts_signature": facts_signature,
        "last_synced_at": canvas_store.utc_now_iso(),
    }
    metadata["last_projection_key"] = projection_key


def _projection_facts_signature_from_payload(
    payload: dict | None,
    projection_key: str,
) -> str:
    if not isinstance(payload, dict):
        return ""
    metadata = payload.get("metadata")
    if not isinstance(metadata, dict):
        return ""
    projections = metadata.get("projections")
    if not isinstance(projections, dict):
        return ""
    projection = projections.get(projection_key)
    if not isinstance(projection, dict):
        return ""
    signature = projection.get("facts_signature")
    return signature if isinstance(signature, str) else ""


def _preset_facts_signature_from_payload(payload: dict | None) -> str:
    if not isinstance(payload, dict):
        return ""
    preset = (payload.get("metadata") or {}).get("preset")
    if not isinstance(preset, dict):
        return ""
    signature = preset.get("facts_signature")
    return signature if isinstance(signature, str) else ""


async def _build_canvas_payload_for_preset_request(
    *,
    ctx: ProjectContext | None,
    username: str,
    project_name: str,
    project_dir: Path,
    body: PresetCanvasRequest | ProjectionPresetCanvasRequest,
    preset_key: str,
) -> dict:
    if body.scope == "blank":
        return {
            "nodes": [],
            "edges": [],
            "viewport": None,
            "metadata": {
                "preset": {
                    "preset_key": preset_key,
                    "scope": "blank",
                    "created_at": canvas_store.utc_now_iso(),
                }
            },
        }
    if body.scope == "episode":
        if body.episode is None:
            raise HTTPException(400, "episode preset requires episode")
        store = (
            await make_sqlite_store_for_context(ctx)
            if ctx is not None
            else await make_sqlite_store(username, project_name)
        )
        try:
            context = await build_episode_preset_context(
                project_id=ctx.project_id,
                username=username,
                project=project_name,
                project_dir=project_dir,
                store=store,
                episode=body.episode,
            )
        finally:
            close = getattr(store, "close", None)
            if close:
                await close()
        return build_canvas_payload_from_context(
            context=context,
            preset_key=preset_key,
            default_push_target=_default_push_target_for_preset(body),
            created_at=canvas_store.utc_now_iso(),
        )
    if body.scope == "beat":
        if body.episode is None or body.beat is None:
            raise HTTPException(400, "beat preset requires episode and beat")
        store = (
            await make_sqlite_store_for_context(ctx)
            if ctx is not None
            else await make_sqlite_store(username, project_name)
        )
        try:
            context = await build_beat_preset_context(
                project_id=ctx.project_id,
                username=username,
                project=project_name,
                project_dir=project_dir,
                store=store,
                episode=body.episode,
                beat=body.beat,
                primary_slot=body.primary_slot,
            )
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc
        finally:
            close = getattr(store, "close", None)
            if close:
                await close()
        return build_canvas_payload_from_context(
            context=context,
            preset_key=preset_key,
            default_push_target=_default_push_target_for_preset(body),
            created_at=canvas_store.utc_now_iso(),
        )
    if body.scope == "asset":
        if not body.asset_kind:
            raise HTTPException(400, "asset preset requires asset_kind")
        store = (
            await make_sqlite_store_for_context(ctx)
            if ctx is not None
            else await make_sqlite_store(username, project_name)
        )
        try:
            context = await build_asset_preset_context(
                project_id=ctx.project_id,
                username=username,
                project=project_name,
                project_dir=project_dir,
                store=store,
                asset_kind=body.asset_kind,
                character=body.character,
                identity_id=body.identity_id,
                asset_id=body.asset_id,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        finally:
            close = getattr(store, "close", None)
            if close:
                await close()
        payload = build_canvas_payload_from_context(
            context=context,
            preset_key=preset_key,
            default_push_target=_default_push_target_for_preset(body),
            created_at=canvas_store.utc_now_iso(),
        )
        preset_meta = payload.setdefault("metadata", {}).setdefault("preset", {})
        preset_meta.update(
            {
                "asset_kind": body.asset_kind,
                "character": body.character,
                "identity_id": body.identity_id,
                "asset_id": body.asset_id,
            }
        )
        return payload
    raise HTTPException(400, f"unsupported preset scope: {body.scope}")


async def _build_projection_payload_for_request(
    *,
    ctx: ProjectContext | None,
    username: str,
    project_name: str,
    project_dir: Path,
    body: ProjectionPresetCanvasRequest,
) -> tuple[dict, str, str]:
    try:
        preset_key = preset_key_for_request(
            scope=body.scope,
            episode=body.episode,
            beat=body.beat,
            primary_slot=body.primary_slot,
            asset_kind=body.asset_kind,
            character=body.character,
            identity_id=body.identity_id,
            asset_id=body.asset_id,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    payload = await _build_canvas_payload_for_preset_request(
        ctx=ctx,
        username=username,
        project_name=project_name,
        project_dir=project_dir,
        body=body,
        preset_key=preset_key,
    )
    _stamp_projection_key(payload, body.projection_key)
    _wrap_projection_payload_in_group(
        payload,
        projection_key=body.projection_key,
        label=_projection_group_label(body),
    )
    incoming_facts_signature = _preset_facts_signature(payload)
    _stamp_projection_metadata(
        payload,
        projection_key=body.projection_key,
        preset_key=preset_key,
        body=body,
        facts_signature=incoming_facts_signature,
    )
    return payload, preset_key, incoming_facts_signature


@router.post(
    "/projects/{project}/freezone/canvases:from-preset", tags=[TAG_FREEZONE_CANVAS]
)
async def create_canvas_from_preset(
    project: str,
    body: PresetCanvasRequest,
    user: dict = Depends(get_api_user),
):
    """根据项目上下文创建一个预填充画布。

    这不是会话资源，而是一个无状态工厂接口。
    如果项目里已有相同 preset 的画布，会复用最近更新的那张，避免同一主线入口
    不断生成副本。
    """
    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(
            project,
            user,
            require_home_node=False,
        )
    )
    canvas_project_dir = _canvas_state_project_dir(ctx, project_dir)

    try:
        preset_key = preset_key_for_request(
            scope=body.scope,
            episode=body.episode,
            beat=body.beat,
            primary_slot=body.primary_slot,
            asset_kind=body.asset_kind,
            character=body.character,
            identity_id=body.identity_id,
            asset_id=body.asset_id,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    canonical_canvas_id = canvas_id_for_preset(preset_key)
    overwrite_canvas_id = (
        str(body.canvas_id or "").strip()
        if body.overwrite_existing and str(body.canvas_id or "").strip()
        else ""
    )
    existing = None
    if not overwrite_canvas_id:
        existing = _canonical_preset_canvas(
            canvas_project_dir,
            preset_key=preset_key,
            canvas_id=canonical_canvas_id,
        )
        if existing is None:
            existing = _latest_preset_canvas(canvas_project_dir, preset_key)
    if existing:
        return {
            "ok": True,
            "data": {
                "canvas_id": existing,
                "reused": True,
                "url": f"/?p={project}&canvas={existing}",
            },
        }
    if overwrite_canvas_id:
        existing_payload = canvas_store.read_canvas(
            canvas_project_dir, overwrite_canvas_id
        )
        if not isinstance(existing_payload, dict):
            raise HTTPException(404, "canvas not found")
        existing_preset_key = _preset_key_from_canvas_metadata(
            existing_payload.get("metadata")
            if isinstance(existing_payload.get("metadata"), dict)
            else None
        )
        if existing_preset_key != preset_key:
            raise HTTPException(
                400,
                "canvas preset_key does not match requested preset",
            )

    if body.scope == "blank":
        payload = {
            "nodes": [],
            "edges": [],
            "viewport": None,
            "metadata": {
                "preset": {
                    "preset_key": preset_key,
                    "scope": "blank",
                    "created_at": canvas_store.utc_now_iso(),
                }
            },
        }
    elif body.scope == "episode":
        if body.episode is None:
            raise HTTPException(400, "episode preset requires episode")
        store = (
            await make_sqlite_store_for_context(ctx)
            if ctx is not None
            else await make_sqlite_store(username, project_name)
        )
        try:
            context = await build_episode_preset_context(
                project_id=ctx.project_id,
                username=username,
                project=project_name,
                project_dir=project_dir,
                store=store,
                episode=body.episode,
            )
        finally:
            close = getattr(store, "close", None)
            if close:
                await close()
        payload = build_canvas_payload_from_context(
            context=context,
            preset_key=preset_key,
            default_push_target=_default_push_target_for_preset(body),
            created_at=canvas_store.utc_now_iso(),
        )
    elif body.scope == "beat":
        if body.episode is None or body.beat is None:
            raise HTTPException(400, "beat preset requires episode and beat")
        store = (
            await make_sqlite_store_for_context(ctx)
            if ctx is not None
            else await make_sqlite_store(username, project_name)
        )
        try:
            context = await build_beat_preset_context(
                project_id=ctx.project_id,
                username=username,
                project=project_name,
                project_dir=project_dir,
                store=store,
                episode=body.episode,
                beat=body.beat,
                primary_slot=body.primary_slot,
            )
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc
        finally:
            close = getattr(store, "close", None)
            if close:
                await close()
        payload = build_canvas_payload_from_context(
            context=context,
            preset_key=preset_key,
            default_push_target=_default_push_target_for_preset(body),
            created_at=canvas_store.utc_now_iso(),
        )
    elif body.scope == "asset":
        if not body.asset_kind:
            raise HTTPException(400, "asset preset requires asset_kind")
        store = (
            await make_sqlite_store_for_context(ctx)
            if ctx is not None
            else await make_sqlite_store(username, project_name)
        )
        try:
            context = await build_asset_preset_context(
                project_id=ctx.project_id,
                username=username,
                project=project_name,
                project_dir=project_dir,
                store=store,
                asset_kind=body.asset_kind,
                character=body.character,
                identity_id=body.identity_id,
                asset_id=body.asset_id,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        finally:
            close = getattr(store, "close", None)
            if close:
                await close()
        payload = build_canvas_payload_from_context(
            context=context,
            preset_key=preset_key,
            default_push_target=_default_push_target_for_preset(body),
            created_at=canvas_store.utc_now_iso(),
        )
        preset_meta = payload.setdefault("metadata", {}).setdefault("preset", {})
        preset_meta.update(
            {
                "asset_kind": body.asset_kind,
                "character": body.character,
                "identity_id": body.identity_id,
                "asset_id": body.asset_id,
            }
        )
    else:
        raise HTTPException(400, f"unsupported preset scope: {body.scope}")

    incoming_facts_signature = _preset_facts_signature(payload)
    _stamp_preset_facts_signature(payload, incoming_facts_signature)
    canvas_id = overwrite_canvas_id or canonical_canvas_id

    def build_payload(existing_payload: dict | None) -> dict:
        raw_payload = (
            _merge_restored_preset_canvas(payload, existing_payload)
            if overwrite_canvas_id
            else payload
        )
        _stamp_preset_facts_signature(raw_payload, incoming_facts_signature)
        prepared = _prepare_canvas_payload_for_write(
            project_id=project,
            canvas_id=canvas_id,
            body=None,
            raw_payload=raw_payload,
            existing=existing_payload,
            user=user,
        )
        _stamp_canvas_mainline_context_project_id(prepared, project)
        return prepared

    # Plan §10 — replays of the same preset request (network retry, double
    # click) must not bump revision twice or duplicate history entries. Mint
    # a stable client_save_id + request_hash from the preset inputs so the
    # second call hits save_canvas's idempotency cache instead of producing
    # a revision_conflict. We deliberately exclude volatile fields like
    # ``metadata.preset.created_at`` — they're stamped per-call inside
    # ``build_canvas_payload_from_context`` and would otherwise defeat the
    # whole point of the key.
    preset_stable_hash = canvas_store.canvas_request_hash(
        {
            "scope": body.scope,
            "episode": body.episode,
            "beat": body.beat,
            "primary_slot": body.primary_slot,
            "asset_kind": body.asset_kind,
            "character": body.character,
            "identity_id": body.identity_id,
            "asset_id": body.asset_id,
            "canvas_id": overwrite_canvas_id,
            "base_revision": body.base_revision,
        }
    )
    preset_client_save_id = f"from-preset:{canvas_id}:{preset_stable_hash}"

    def skip_if_same_preset_facts(existing_payload: dict | None) -> dict | None:
        if not overwrite_canvas_id:
            return None
        if (
            _preset_facts_signature_from_payload(existing_payload)
            != incoming_facts_signature
        ):
            return None
        revision = (
            existing_payload.get("revision")
            if isinstance(existing_payload, dict)
            else None
        )
        updated_at = (
            existing_payload.get("updated_at")
            if isinstance(existing_payload, dict)
            else None
        )
        return {
            "saved": False,
            "revision": revision if isinstance(revision, int) else None,
            "updated_at": updated_at if isinstance(updated_at, str) else None,
            "client_save_id": None,
            "noop_reason": "preset_facts_unchanged",
        }

    try:
        saved_canvas = await canvas_store.save_canvas_async(
            canvas_project_dir,
            canvas_id,
            base_revision=body.base_revision,
            client_save_id=preset_client_save_id,
            request_hash=preset_stable_hash,
            build_payload=build_payload,
            skip_if=skip_if_same_preset_facts,
            enforce_revision=True,
            save_source="from_preset",
            allow_empty_overwrite=True,
        )
    except (
        canvas_store.CanvasBaseRevisionRequired,
        canvas_store.CanvasRevisionConflict,
    ) as exc:
        _append_canvas_event(
            project_dir=canvas_project_dir,
            project_id=project,
            canvas_id=canvas_id,
            event_type="canvas.preset_refresh.conflict",
            actor=_canvas_event_actor(user),
            payload={
                "scope": body.scope,
                "preset_key": preset_key,
                "base_revision": body.base_revision,
                "error": str(exc),
            },
        )
        _raise_canvas_store_http(exc)
    except (canvas_store.CanvasStoreError, CanvasLockBusy) as exc:
        _raise_canvas_store_http(exc)
    payload = saved_canvas.payload
    _append_canvas_event(
        project_dir=canvas_project_dir,
        project_id=project,
        canvas_id=canvas_id,
        event_type="canvas.preset_emitted",
        actor=_canvas_event_actor(user),
        payload={
            "scope": body.scope,
            "preset_key": preset_key,
            "revision": payload.get("revision"),
            "node_count": len(payload.get("nodes") or []),
            "edge_count": len(payload.get("edges") or []),
            "overwrote_existing": bool(overwrite_canvas_id),
            "backup_path": (
                canvas_store.relative_project_path(
                    canvas_project_dir, saved_canvas.backup_path
                )
                if saved_canvas.backup_path
                else None
            ),
            "preset_facts_unchanged": (
                isinstance(saved_canvas.response_cache, dict)
                and saved_canvas.response_cache.get("noop_reason")
                == "preset_facts_unchanged"
            ),
        },
    )
    return {
        "ok": True,
        "data": {
            "canvas_id": canvas_id,
            "reused": False,
            "url": f"/?p={project}&canvas={canvas_id}",
        },
    }


@router.post(
    "/projects/{project}/freezone/projections:build-from-preset",
    tags=[TAG_FREEZONE_CANVAS],
)
async def build_projection_from_preset(
    project: str,
    body: ProjectionPresetCanvasRequest,
    user: dict = Depends(get_api_user),
):
    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(
            project,
            user,
            require_home_node=False,
        )
    )
    payload, _preset_key, facts_signature = await _build_projection_payload_for_request(
        ctx=ctx,
        username=username,
        project_name=project_name,
        project_dir=project_dir,
        body=body,
    )
    # 前端「同步更新」把这些节点直接写进内存画布，不经过读画布的补全；
    # beat 上下文缺 projectId 会被当成 standalone，这里和读画布保持一致。
    _stamp_canvas_mainline_context_project_id(payload, ctx.project_id)
    metadata = payload.get("metadata")
    return {
        "ok": True,
        "data": {
            "projection_key": body.projection_key,
            "facts_signature": facts_signature,
            "nodes": payload.get("nodes") or [],
            "edges": payload.get("edges") or [],
            "metadata": metadata if isinstance(metadata, dict) else None,
        },
    }


@router.post(
    "/projects/{project}/freezone/canvases/{canvas_id}/projections:from-preset",
    tags=[TAG_FREEZONE_CANVAS],
)
async def project_canvas_from_preset(
    project: str,
    canvas_id: str,
    body: ProjectionPresetCanvasRequest,
    user: dict = Depends(get_api_user),
):
    if not is_writable_canvas_id(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(
            project,
            user,
            require_home_node=False,
        )
    )
    canvas_project_dir = _canvas_state_project_dir(ctx, project_dir)

    payload, preset_key, incoming_facts_signature = (
        await _build_projection_payload_for_request(
            ctx=ctx,
            username=username,
            project_name=project_name,
            project_dir=project_dir,
            body=body,
        )
    )

    def skip_if_same_projection_facts(existing_payload: dict | None) -> dict | None:
        if body.force_refresh:
            return None
        if (
            _projection_facts_signature_from_payload(
                existing_payload, body.projection_key
            )
            != incoming_facts_signature
        ):
            return None
        # 事实没变但组散了：照样得重建，否则这张画布再也回不到成组状态。
        if not _projection_is_intact_in_payload(existing_payload, body.projection_key):
            return None
        revision = (
            existing_payload.get("revision")
            if isinstance(existing_payload, dict)
            else None
        )
        updated_at = (
            existing_payload.get("updated_at")
            if isinstance(existing_payload, dict)
            else None
        )
        return {
            "saved": False,
            "revision": revision if isinstance(revision, int) else None,
            "updated_at": updated_at if isinstance(updated_at, str) else None,
            "client_save_id": None,
            "noop_reason": "projection_facts_unchanged",
        }

    def build_payload(existing_payload: dict | None) -> dict:
        raw_payload = _merge_projected_preset_canvas(
            incoming_payload=payload,
            existing_payload=existing_payload,
            projection_key=body.projection_key,
        )
        _stamp_projection_metadata(
            raw_payload,
            projection_key=body.projection_key,
            preset_key=preset_key,
            body=body,
            facts_signature=incoming_facts_signature,
        )
        prepared = _prepare_canvas_payload_for_write(
            project_id=project,
            canvas_id=canvas_id,
            body=None,
            raw_payload=raw_payload,
            existing=existing_payload,
            user=user,
        )
        _stamp_canvas_mainline_context_project_id(prepared, project)
        return prepared

    projection_stable_hash = canvas_store.canvas_request_hash(
        {
            "projection_key": body.projection_key,
            "scope": body.scope,
            "episode": body.episode,
            "beat": body.beat,
            "primary_slot": body.primary_slot,
            "asset_kind": body.asset_kind,
            "character": body.character,
            "identity_id": body.identity_id,
            "asset_id": body.asset_id,
            "canvas_id": canvas_id,
            "base_revision": body.base_revision,
            "force_refresh": body.force_refresh,
        }
    )
    projection_client_save_id = f"projection:{canvas_id}:{projection_stable_hash}"

    try:
        saved_canvas = await canvas_store.save_canvas_async(
            canvas_project_dir,
            canvas_id,
            base_revision=body.base_revision,
            client_save_id=projection_client_save_id,
            request_hash=projection_stable_hash,
            build_payload=build_payload,
            skip_if=skip_if_same_projection_facts,
            enforce_revision=True,
            save_source="from_preset",
            allow_empty_overwrite=True,
        )
    except (
        canvas_store.CanvasBaseRevisionRequired,
        canvas_store.CanvasRevisionConflict,
    ) as exc:
        _append_canvas_event(
            project_dir=canvas_project_dir,
            project_id=project,
            canvas_id=canvas_id,
            event_type="canvas.projection_refresh.conflict",
            actor=_canvas_event_actor(user),
            payload={
                "scope": body.scope,
                "preset_key": preset_key,
                "projection_key": body.projection_key,
                "base_revision": body.base_revision,
                "error": str(exc),
            },
        )
        _raise_canvas_store_http(exc)
    except (canvas_store.CanvasStoreError, CanvasLockBusy) as exc:
        _raise_canvas_store_http(exc)

    response_cache = (
        saved_canvas.response_cache
        if isinstance(saved_canvas.response_cache, dict)
        else {}
    )
    payload = saved_canvas.payload
    revision = payload.get("revision")
    no_op = response_cache.get("noop_reason") == "projection_facts_unchanged"
    saved = response_cache.get("saved")
    _append_canvas_event(
        project_dir=canvas_project_dir,
        project_id=project,
        canvas_id=canvas_id,
        event_type="canvas.projection_emitted",
        actor=_canvas_event_actor(user),
        payload={
            "scope": body.scope,
            "preset_key": preset_key,
            "projection_key": body.projection_key,
            "revision": revision,
            "node_count": len(payload.get("nodes") or []),
            "edge_count": len(payload.get("edges") or []),
            "backup_path": (
                canvas_store.relative_project_path(
                    canvas_project_dir, saved_canvas.backup_path
                )
                if saved_canvas.backup_path
                else None
            ),
            "projection_facts_unchanged": no_op,
        },
    )
    return {
        "ok": True,
        "data": {
            "canvas_id": canvas_id,
            "projection_key": body.projection_key,
            "revision": revision if isinstance(revision, int) else None,
            "saved": bool(saved) if isinstance(saved, bool) else True,
            "no_op": no_op,
        },
    }


@router.post(
    "/projects/{project}/freezone/canvases/{canvas_id}/projections:remove",
    tags=[TAG_FREEZONE_CANVAS],
)
async def remove_canvas_projection(
    project: str,
    canvas_id: str,
    body: ProjectionRemoveRequest,
    user: dict = Depends(get_api_user),
):
    if not CANVAS_ID_RE.match(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(
            project,
            user,
            require_home_node=False,
        )
    )
    canvas_project_dir = _canvas_state_project_dir(ctx, project_dir)

    def skip_if_projection_missing(existing_payload: dict | None) -> dict | None:
        if not isinstance(existing_payload, dict):
            return None
        metadata = (
            existing_payload.get("metadata")
            if isinstance(existing_payload, dict)
            else None
        )
        projections = (
            metadata.get("projections") if isinstance(metadata, dict) else None
        )
        if isinstance(projections, dict) and body.projection_key in projections:
            return None
        revision = (
            existing_payload.get("revision")
            if isinstance(existing_payload, dict)
            else None
        )
        updated_at = (
            existing_payload.get("updated_at")
            if isinstance(existing_payload, dict)
            else None
        )
        return {
            "saved": False,
            "revision": revision if isinstance(revision, int) else None,
            "updated_at": updated_at if isinstance(updated_at, str) else None,
            "client_save_id": None,
            "noop_reason": "projection_missing",
        }

    def build_payload(existing_payload: dict | None) -> dict:
        if not isinstance(existing_payload, dict):
            raise HTTPException(404, "canvas not found")
        raw_payload = _remove_projected_preset_canvas(
            existing_payload=existing_payload,
            projection_key=body.projection_key,
        )
        prepared = _prepare_canvas_payload_for_write(
            project_id=project,
            canvas_id=canvas_id,
            body=None,
            raw_payload=raw_payload,
            existing=existing_payload,
            user=user,
        )
        _stamp_canvas_mainline_context_project_id(prepared, project)
        return prepared

    remove_stable_hash = canvas_store.canvas_request_hash(
        {
            "projection_key": body.projection_key,
            "canvas_id": canvas_id,
            "base_revision": body.base_revision,
        }
    )
    remove_client_save_id = f"projection-remove:{canvas_id}:{remove_stable_hash}"

    try:
        saved_canvas = await canvas_store.save_canvas_async(
            canvas_project_dir,
            canvas_id,
            base_revision=body.base_revision,
            client_save_id=remove_client_save_id,
            request_hash=remove_stable_hash,
            build_payload=build_payload,
            skip_if=skip_if_projection_missing,
            enforce_revision=True,
            save_source="projection_remove",
            allow_empty_overwrite=True,
        )
    except (
        canvas_store.CanvasBaseRevisionRequired,
        canvas_store.CanvasRevisionConflict,
    ) as exc:
        _append_canvas_event(
            project_dir=canvas_project_dir,
            project_id=project,
            canvas_id=canvas_id,
            event_type="canvas.projection_remove.conflict",
            actor=_canvas_event_actor(user),
            payload={
                "projection_key": body.projection_key,
                "base_revision": body.base_revision,
                "error": str(exc),
            },
        )
        _raise_canvas_store_http(exc)
    except (canvas_store.CanvasStoreError, CanvasLockBusy) as exc:
        _raise_canvas_store_http(exc)

    payload = saved_canvas.payload
    response_cache = (
        saved_canvas.response_cache
        if isinstance(saved_canvas.response_cache, dict)
        else {}
    )
    revision = payload.get("revision")
    no_op = response_cache.get("noop_reason") == "projection_missing"
    _append_canvas_event(
        project_dir=canvas_project_dir,
        project_id=project,
        canvas_id=canvas_id,
        event_type="canvas.projection_removed",
        actor=_canvas_event_actor(user),
        payload={
            "projection_key": body.projection_key,
            "revision": revision,
            "node_count": len(payload.get("nodes") or []),
            "edge_count": len(payload.get("edges") or []),
            "projection_missing": no_op,
        },
    )
    return {
        "ok": True,
        "data": {
            "canvas_id": canvas_id,
            "projection_key": body.projection_key,
            "revision": revision if isinstance(revision, int) else None,
            "saved": not no_op,
            "no_op": no_op,
        },
    }


@router.post(
    "/projects/{project}/freezone/canvases/{canvas_id}/projections:status",
    tags=[TAG_FREEZONE_CANVAS],
)
async def projection_status(
    project: str,
    canvas_id: str,
    body: ProjectionStatusRequest,
    user: dict = Depends(get_api_user),
):
    if not CANVAS_ID_RE.match(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(
            project,
            user,
            required_role="viewer",
            require_home_node=False,
        )
    )
    canvas_project_dir = _canvas_state_project_dir(ctx, project_dir)
    existing = canvas_store.read_canvas(canvas_project_dir, canvas_id)
    if not isinstance(existing, dict):
        raise HTTPException(404, "canvas not found")
    metadata = existing.get("metadata")
    projections = metadata.get("projections") if isinstance(metadata, dict) else None
    if not isinstance(projections, dict):
        return {
            "ok": True,
            "data": {
                "canvas_id": canvas_id,
                "revision": existing.get("revision"),
                "projections": [],
            },
        }

    requested_keys = set(body.projection_keys or [])
    keys = [
        key
        for key in sorted(projections.keys())
        if isinstance(key, str) and (not requested_keys or key in requested_keys)
    ]
    statuses: list[dict] = []
    for projection_key in keys:
        projection = projections.get(projection_key)
        if not isinstance(projection, dict):
            continue
        request = projection.get("request")
        if not isinstance(request, dict):
            continue
        try:
            request_body = ProjectionPresetCanvasRequest(
                **{**request, "projection_key": projection_key, "base_revision": 0}
            )
            preset_key = preset_key_for_request(
                scope=request_body.scope,
                episode=request_body.episode,
                beat=request_body.beat,
                primary_slot=request_body.primary_slot,
                asset_kind=request_body.asset_kind,
                character=request_body.character,
                identity_id=request_body.identity_id,
                asset_id=request_body.asset_id,
            )
            payload = await _build_canvas_payload_for_preset_request(
                ctx=ctx,
                username=username,
                project_name=project_name,
                project_dir=project_dir,
                body=request_body,
                preset_key=preset_key,
            )
            _stamp_projection_key(payload, projection_key)
            _wrap_projection_payload_in_group(
                payload,
                projection_key=projection_key,
                label=_projection_group_label(request_body),
            )
            current_signature = _preset_facts_signature(payload)
        except Exception as exc:
            statuses.append(
                {
                    "projection_key": projection_key,
                    "stale": False,
                    "error": str(exc),
                }
            )
            continue
        stored_signature = projection.get("facts_signature")
        stored_signature = stored_signature if isinstance(stored_signature, str) else ""
        # 组散了也算 stale：上游事实一致但画布结构坏了，同样需要一次 refresh 才能修。
        intact = _projection_is_intact_in_payload(existing, projection_key)
        statuses.append(
            {
                "projection_key": projection_key,
                "scope": request_body.scope,
                "episode": request_body.episode,
                "beat": request_body.beat,
                "asset_kind": request_body.asset_kind,
                "asset_id": request_body.asset_id,
                "stored_facts_signature": stored_signature,
                "current_facts_signature": current_signature,
                "stale": stored_signature != current_signature or not intact,
            }
        )

    return {
        "ok": True,
        "data": {
            "canvas_id": canvas_id,
            "revision": existing.get("revision"),
            "projections": statuses,
        },
    }


def _raise_canvas_creation_core_http(exc: CanvasCoreError) -> None:
    if exc.code == "invalid_request":
        raise HTTPException(422, {
            "code": "invalid_canvas_create_request", "message": str(exc),
        }) from exc
    if not isinstance(exc, CanvasCoreServiceError):
        message = (
            "Canvas creation requires Node.js and the server canvas bundle built "
            "with `pnpm run build:canvas-server` in frontend/."
        )
    elif exc.code in {"canvas_core_busy", "canvas_core_timeout"}:
        message = "The canvas-core service is busy. Try again shortly."
    else:
        message = (
            "The canvas-core service is unavailable. Your request is not the cause. "
            "The deployment operator needs to check the canvas-core service."
        )
    raise HTTPException(503, {"code": exc.code, "message": message}) from exc


def _canvas_url_field(project: str, canvas_id: str) -> dict[str, str]:
    url = canvas_page_url(project, canvas_id)
    return {"canvas_url": url} if url is not None else {}


# Formats a browser renders inline; TIFF is not one of them.
_CANVAS_IMAGE_URL_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".avif"})
_CANVAS_MEDIA_URL_FIELDS = {
    "image": (_CANVAS_IMAGE_URL_SUFFIXES, "image_url"),
    "video": (VIDEO_SUFFIXES, "media_url"),
    "audio": (AUDIO_SUFFIXES, "media_url"),
}


async def _add_canvas_image_urls(data: dict, project: str, user: dict) -> None:
    from novelvideo.api.routes import files
    from novelvideo.utils import oss_client

    resolved = None
    scope_attempted = False

    def sign_media(rel: str, suffixes: set[str] | frozenset[str]) -> str | None:
        requested = files._resolve_project_file(resolved, rel)
        if isinstance(requested, files.RedirectResponse):
            # Library URLs are already signed. Keep the media-type check on the project path.
            return requested.headers["location"] if Path(rel).suffix.lower() in suffixes else None
        if requested.suffix.lower() not in suffixes:
            return None
        return oss_client.maybe_presign_static(requested, requested.stat().st_mtime_ns)

    async def add_media_url(item: dict) -> None:
        nonlocal resolved, scope_attempted
        reference = item.get("source_url")
        media_type = item.get("media_type")
        if not isinstance(media_type, str) or not isinstance(reference, str):
            return
        fields = _CANVAS_MEDIA_URL_FIELDS.get(media_type)
        if fields is None:
            return
        suffixes, address_field = fields
        try:
            asset = parse_project_asset_url(reference)
            if asset is None or asset[0] != project:
                return
            if not scope_attempted:
                scope_attempted = True
                resolved = await files.resolve_project_scope(
                    project, user, required_role="viewer", media_read=True,
                )
            if resolved is not None:
                url = await asyncio.to_thread(sign_media, asset[1], suffixes)
                if url is not None:
                    item[address_field] = url
        except Exception:
            # Signing is optional and exceptions may contain sensitive addresses.
            return

    def dicts(value: object) -> list[dict]:
        return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []

    for response in dicts(data.get("responses")):
        detail = response.get("data")
        if response.get("type") != "node_detail" or not isinstance(detail, dict):
            continue
        for node in dicts(detail.get("nodes")):
            await add_media_url(node)
            for reference in dicts(node.get("reference_media")):
                await add_media_url(reference)


@router.post("/projects/{project}/freezone/canvases:create", tags=[TAG_FREEZONE_CANVAS])
async def create_canvas(
    project: str, body: CanvasCreateRequest,
    user: dict = Depends(require_project_scope("projects:write")),
):
    ctx, _username, _project_name, project_dir, _output_dir = await _resolve_freezone_project(
        project, user, require_home_node=False,
    )
    state_dir = _canvas_state_project_dir(ctx, project_dir)
    is_agent = user.get("credential_kind") in {"agent_session", "local_trusted_agent"}
    origin = body.origin.model_dump() if is_agent and body.origin is not None else None
    locale = body.locale or await asyncio.to_thread(recorded_ui_locale, state_dir) or "zh"

    def prepare_payload(plan_payload: dict, existing: dict | None) -> dict:
        metadata = plan_payload.get("metadata") or {}
        return _canvas_payload_builder(
            body=CanvasPayload.model_validate(plan_payload), project=project,
            canvas_id=plan_payload["canvas_id"], user=user, ctx=ctx,
            server_metadata={
                key: metadata[key] for key in SERVER_ONLY_CANVAS_METADATA_KEYS if key in metadata
            },
        )(existing)

    try:
        result = await create_user_canvas(
            state_dir, project_id=ctx.project_id, name=body.name, request_id=body.request_id,
            creator_username=ctx.requester_username or None, locale=locale,
            origin=origin, prepare_payload=prepare_payload,
        )
        if result.status == "created":
            await _after_canvas_save(
                CanvasPayload.model_validate(result.plan_payload), result.saved,
                project=project, canvas_id=result.canvas_id,
                canvas_project_dir=state_dir, user=user,
            )
    except CanvasCoreError as exc:
        _raise_canvas_creation_core_http(exc)
    except (canvas_store.CanvasStoreError, CanvasLockBusy) as exc:
        _raise_canvas_store_http(exc)
    data = {
        "status": result.status, "canvas_id": result.canvas_id,
        "display_name": result.display_name, "revision": result.revision,
    }
    if result.status == "rejected":
        keys = {"existingCanvasId": "existing_canvas_id", "canvasId": "canvas_id"}
        data["rejection"] = {
            keys.get(key, key): value for key, value in result.rejection.items()
        }
    if result.status in {"created", "exists"}:
        data.update(_canvas_url_field(project, result.canvas_id))
    return {"ok": True, "data": data}


@router.get("/projects/{project}/freezone/canvases:agent-view", tags=[TAG_FREEZONE_CANVAS])
async def get_canvas_agent_view(
    project: str, chat_canvas_id: str | None = None,
    locale: CanvasLocale | None = None,
    user: dict = Depends(require_project_scope("projects:read")),
):
    ctx, _username, _project_name, project_dir, _output_dir = await _resolve_freezone_project(
        project, user, required_role="viewer", require_home_node=False,
    )
    state_dir = _canvas_state_project_dir(ctx, project_dir)
    locale = locale or await asyncio.to_thread(recorded_ui_locale, state_dir) or "zh"
    try:
        await asyncio.to_thread(
            canvas_store.ensure_default_canvas, state_dir,
            project_id=ctx.project_id, actor_id=_canvas_actor_id(user),
        )
        description = await describe_project_canvases(
            state_dir, username=ctx.requester_username or None,
            chat_canvas_id=chat_canvas_id, locale=locale,
        )
    except CanvasCoreError as exc:
        _raise_canvas_creation_core_http(exc)
    except (canvas_store.CanvasStoreError, CanvasLockBusy) as exc:
        _raise_canvas_store_http(exc)
    keys = {
        "canvasId": "canvas_id", "displayName": "display_name", "kind": "kind",
        "creatorUsername": "creator_username", "createdByViewer": "created_by_viewer",
        "createdFromThisChat": "created_from_this_chat", "modifiedAt": "modified_at",
    }
    return {"ok": True, "data": {
        "canvases": [
            {
                **{target: row[source] for source, target in keys.items()},
                **_canvas_url_field(project, row["canvasId"]),
            }
            for row in description["canvases"]
        ],
        "quota": description["quota"],
    }}


@router.get("/projects/{project}/freezone/canvases", tags=[TAG_FREEZONE_CANVAS])
async def list_canvases(project: str, user: dict = Depends(get_api_user)):
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(
            project,
            user,
            required_role="viewer",
            require_home_node=False,
        )
    )
    canvas_project_dir = _canvas_state_project_dir(ctx, project_dir)
    try:
        canvas_store.ensure_default_canvas(
            canvas_project_dir,
            project_id=ctx.project_id,
            actor_id=_canvas_actor_id(user),
        )
        return {"ok": True, "data": canvas_store.list_canvases(canvas_project_dir)}
    except (canvas_store.CanvasStoreError, CanvasLockBusy) as exc:
        _raise_canvas_store_http(exc)


@router.get(
    "/projects/{project}/freezone/canvases/{canvas_id}/revision",
    tags=[TAG_FREEZONE_CANVAS],
)
async def get_canvas_revision(
    project: str, canvas_id: str, user: dict = Depends(get_api_user)
):
    """Read only the revision used to detect external direct-MCP writes."""
    if not CANVAS_ID_RE.match(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(
            project, user, required_role="viewer", require_home_node=False
        )
    )
    canvas_project_dir = _canvas_state_project_dir(ctx, project_dir)
    try:
        if canvas_id == "default":
            canvas_store.ensure_default_canvas(
                canvas_project_dir,
                project_id=ctx.project_id,
                actor_id=_canvas_actor_id(user),
            )
        payload = canvas_store.read_canvas(canvas_project_dir, canvas_id)
    except (canvas_store.CanvasStoreError, CanvasLockBusy) as exc:
        _raise_canvas_store_http(exc)
    return {
        "ok": True,
        "data": {
            "canvas_id": canvas_id,
            "revision": payload.get("revision") if isinstance(payload, dict) else None,
        },
    }


async def _read_canvas_payload(
    *,
    ctx: ProjectContext,
    username: str,
    project_name: str,
    project_dir: Path,
    canvas_id: str,
    user: dict,
) -> dict:
    canvas_project_dir = _canvas_state_project_dir(ctx, project_dir)
    try:
        if canvas_id == "default":
            canvas_store.ensure_default_canvas(
                canvas_project_dir,
                project_id=ctx.project_id,
                actor_id=_canvas_actor_id(user),
            )
        payload = canvas_store.read_canvas(canvas_project_dir, canvas_id)
    except (canvas_store.CanvasStoreError, CanvasLockBusy) as exc:
        _raise_canvas_store_http(exc)
    if payload is None:
        return {"nodes": [], "edges": [], "viewport": None}
    refreshed_payload = await _refresh_preset_canvas_payload_on_read(
        ctx=ctx,
        username=username,
        project_name=project_name,
        project_dir=project_dir,
        payload=payload,
    )
    migrated_payload = migrate_canvas_static_urls_in_memory(
        refreshed_payload or {"nodes": [], "edges": []},
        project_id=ctx.project_id,
        owner_username=ctx.owner_username,
        project_name=ctx.project_name,
        project_dir=project_dir,
    )
    return migrated_payload or {"nodes": [], "edges": []}


@router.get(
    "/projects/{project}/freezone/canvases/{canvas_id}", tags=[TAG_FREEZONE_CANVAS]
)
async def get_canvas(project: str, canvas_id: str, user: dict = Depends(get_api_user)):
    if not CANVAS_ID_RE.match(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(
            project,
            user,
            required_role="viewer",
            require_home_node=False,
        )
    )
    payload = await _read_canvas_payload(
        ctx=ctx, username=username, project_name=project_name, project_dir=project_dir,
        canvas_id=canvas_id, user=user,
    )
    response = {"ok": True, "data": payload}
    # B2 §3.9 O2:最近有别人写过就带一句提示,零额外往返——判断只用刚读出来的
    # 那份载荷。字段挂在 `data` 之外,画布契约(`CanvasPayload`)一个字节不变(B2-6)。
    editing_by = canvas_store.canvas_editing_hint(
        payload, viewer_id=_canvas_actor_id(user)
    )
    if editing_by:
        response["editing_by"] = editing_by
    # 历史遗留的外项目引用不拦保存,只在读取期报出来:前端据此把节点显示成
    # 「素材属于其他项目」并给修复入口,不再只给一片裂图。同样挂在 `data` 之外。
    foreign_media = scan_foreign_media_refs(response["data"], project_id=ctx.project_id)
    if foreign_media:
        response["foreign_media"] = [ref.as_dict() for ref in foreign_media]
    return response


@router.get(
    "/projects/{project}/freezone/canvases/{canvas_id}/history",
    tags=[TAG_FREEZONE_CANVAS],
)
async def list_canvas_history(
    project: str,
    canvas_id: str,
    user: dict = Depends(get_api_user),
):
    if not CANVAS_ID_RE.match(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(
            project,
            user,
            required_role="viewer",
            require_home_node=False,
        )
    )
    canvas_project_dir = _canvas_state_project_dir(ctx, project_dir)
    try:
        return {
            "ok": True,
            "data": canvas_store.list_canvas_history(canvas_project_dir, canvas_id),
        }
    except canvas_store.CanvasStoreError as exc:
        _raise_canvas_store_http(exc)


@router.get(
    "/projects/{project}/freezone/workflow-capabilities", tags=[TAG_FREEZONE_CANVAS]
)
async def get_workflow_capabilities(project: str, user: dict = Depends(get_api_user)):
    await _resolve_freezone_project(project, user, required_role="viewer")
    from novelvideo.freezone.workflow_transactions import CONTRACT_VERSION

    return {
        "ok": True,
        "data": {
            "ok": True,
            "status": "workflow_capabilities",
            "schema_version": CONTRACT_VERSION,
            "capabilities": {
                "server_runtime_preflight": True,
                "run_observation": True,
                "server_prepare": True,
                "server_revise": True,
                "compact_status": True,
                "input_bindings": True,
                "confirmation_adapter": "canvas_approval_bridge",
                "headless_execution": False,
            },
        },
    }


async def _check_workflow_runtime(compiled: dict, *, project: str, user: dict) -> dict:
    """Resolve catalogs with request identity; never trust caller preflight evidence."""
    from novelvideo.freezone.workflow_preflight import evaluate_workflow_preflight
    from novelvideo.api.routes.tasks import get_project_task_limits

    nodes = (compiled.get("plan") or {}).get("nodes") or []
    loaders = {
        "imageGenNode": freezone_image_models,
        "videoNode": freezone_video_models,
    }
    requested = [
        kind
        for kind in loaders
        if any(
            node.get("node_type") == kind and (node.get("data") or {}).get("model")
            for node in nodes
            if isinstance(node, dict)
        )
    ]

    async def safe_load(loader):
        try:
            return await loader(project=project, user=user)
        except Exception:
            return {"ok": False}

    results = await asyncio.gather(
        *(safe_load(loaders[kind]) for kind in requested),
        safe_load(get_project_task_limits),
    )
    preflight = evaluate_workflow_preflight(
        compiled,
        model_responses=dict(zip(requested, results[:-1])),
        limits=results[-1],
    )
    if preflight["blockers"]:
        from novelvideo.freezone.workflow_preflight import (
            generation_clarification_request,
            preflight_failure_blocker,
            video_model_reselection_clarification,
        )

        clarification = generation_clarification_request(preflight)
        if clarification is not None:
            # Missing generation choices are a user question, not a dead end:
            # return the standard clarification structure the agent recovers
            # from with one freezone_request_user_clarification call. Only
            # when every blocker is such a question, though: beside a
            # queue_disabled / model_unavailable blocker the answers could
            # not unblock the draft, so that case falls through below.
            raise HTTPException(
                400,
                {
                    **clarification,
                    "preflight": preflight,
                    "retryable": True,
                    "next_action": "request_user_clarification",
                },
            )
        video_response = (
            results[requested.index("videoNode")]
            if "videoNode" in requested
            else {}
        )
        video_catalog = (
            video_response.get("data")
            if isinstance(video_response, dict)
            and isinstance(video_response.get("data"), list)
            else []
        )
        model_clarification = video_model_reselection_clarification(
            preflight,
            compiled,
            [item for item in video_catalog if isinstance(item, dict)],
        )
        if model_clarification is not None:
            raise HTTPException(400, model_clarification)
        raise HTTPException(
            400,
            {
                "ok": False,
                "status": "workflow_preflight_failed",
                "error": preflight_failure_blocker(preflight)["message"],
                "preflight": preflight,
                "retryable": False,
                "next_action": "resolve_preflight_blockers",
            },
        )
    return preflight


async def _prepare_workflow_source(body: dict, user: dict) -> dict:
    from novelvideo.freezone.workflow_transactions import (
        WorkflowOperationError,
        prepare_workflow_source,
    )

    try:
        return await asyncio.to_thread(
            prepare_workflow_source, body, username=str(user.get("username") or "")
        )
    except WorkflowOperationError as exc:
        raise HTTPException(400, exc.result) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def _workflow_draft_source_kind(source: dict) -> str:
    intent = source.get("intent")
    if (
        "bindings" in source
        or isinstance(source.get("plan"), dict)
        or (isinstance(intent, dict) and isinstance(intent.get("plan"), dict))
    ):
        return "exact_plan"
    return "compact_intent"


async def _validate_workflow_draft_submission(body: dict, user: dict) -> dict:
    """Rebuild validation evidence at the HTTP boundary, not in the agent."""
    from novelvideo.freezone.agent_workflows.catalog import validate_agent_workflow_plan
    from novelvideo.freezone.agent_workflows.graph import build_workflow_graph_commands

    compiled = body.get("compiled")
    plan = compiled.get("plan") if isinstance(compiled, dict) else None
    intent = body.get("intent")
    if isinstance(intent, dict) and "plan" in intent and intent["plan"] != plan:
        raise HTTPException(400, "workflow intent and compiled plan differ")
    if "run_after_create" in body and not isinstance(body["run_after_create"], bool):
        raise HTTPException(400, "run_after_create must be a boolean")
    try:
        # ``body`` is a stored draft (its only caller is the claim route). Only
        # per-node video modes a server-side revision recorded in the server's
        # own ``compiled`` payload count; anything inside the plan is
        # caller-writable, including drafts stored before #711.
        stored_confirmations = compiled.get("mode_confirmations") if isinstance(
            compiled, dict
        ) else None
        validated = await asyncio.to_thread(
            validate_agent_workflow_plan,
            plan,
            username=str(user.get("username") or ""),
            mode_confirmations=(
                stored_confirmations if isinstance(stored_confirmations, dict) else None
            ),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not validated.get("ok"):
        raise HTTPException(400, validated)
    if compiled.get("skill_id") != validated.get("skill_id"):
        raise HTTPException(400, "compiled Skill does not match the validated plan")
    built = build_workflow_graph_commands({"plan": validated["plan"]})
    if not built.get("ok") or built.get("skipped_edges"):
        raise HTTPException(
            400,
            {
                "code": "invalid_workflow_commands",
                "errors": built.get("errors") or built.get("skipped_edges"),
            },
        )
    return validated


async def _resolve_workflow_draft_external_inputs(
    compiled: dict, *, state_dir: Path, canvas_id: str, project_id: str,
    expected: dict | None = None, require_verified: bool = False,
) -> dict:
    from novelvideo.freezone.workflow_external_inputs import resolve_external_inputs

    plan = compiled.get("plan") or {}
    if not plan.get("external_inputs"):
        return {}
    if require_verified and not expected:
        raise HTTPException(409, "workflow external input binding is missing")
    canvas = await asyncio.to_thread(canvas_store.read_canvas, state_dir, canvas_id)
    try:
        return resolve_external_inputs(
            plan, canvas, project_id=project_id, canvas_id=canvas_id, expected=expected,
        )
    except ValueError as exc:
        raise HTTPException(409, {
            "code": "workflow_external_input_unavailable",
            "error": str(exc),
            # Agents have dropped the user's named source and claimed it was used.
            "message": (
                "Do not drop this input silently. Fix external_inputs as the error says "
                "and prepare again; if it still cannot be used, tell the user which "
                "referenced media was not used and why."
            ),
        }) from exc


async def _validate_workflow_draft_story_targets(
    compiled: dict, *, state_dir: Path, canvas_id: str
) -> bool:
    from novelvideo.freezone.workflow_story_targets import (
        validate_story_asset_targets,
        validate_story_frame_targets,
    )

    plan = compiled.get("plan") or {}
    context = plan.get("source_context")
    if not isinstance(context, dict) or not ({"story_id", "targets", "asset_targets"} & context.keys()):
        return False
    canvas = await asyncio.to_thread(canvas_store.read_canvas, state_dir, canvas_id)
    try:
        validate_story_frame_targets(plan, canvas)
        validate_story_asset_targets(plan, canvas)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return bool(context.get("targets") or context.get("asset_targets"))


async def _prepare_workflow_draft_story_references(
    compiled: dict, *, state_dir: Path, canvas_id: str, user: dict,
    approved: bool = False, expected_warnings: list | None = None,
) -> None:
    """Freeze automatically selected story references into the reviewed plan."""
    from novelvideo.freezone.agent_workflows.catalog import validate_agent_workflow_plan
    from novelvideo.freezone.workflow_story_targets import prepare_story_frame_references

    plan = compiled.get("plan") or {}
    context = plan.get("source_context")
    if not isinstance(context, dict) or not context.get("targets"):
        return
    canvas = await asyncio.to_thread(canvas_store.read_canvas, state_dir, canvas_id)
    warnings: list[dict[str, Any]] = []
    try:
        updated = prepare_story_frame_references(plan, canvas, warnings=warnings)
    except ValueError as exc:
        raise HTTPException(409, {"code": "story_frame_reference_unavailable", "error": str(exc)}) from exc
    if approved and expected_warnings is not None and warnings != expected_warnings:
        raise HTTPException(409, {
            "code": "story_frame_references_changed",
            "error": "Story reference warnings changed; prepare and review a new draft.",
        })
    compiled["story_reference_warnings"] = warnings
    if updated == plan:
        return
    if approved:
        raise HTTPException(409, {
            "code": "story_frame_references_changed",
            "error": "Story references changed; prepare and review a new draft.",
        })
    validated = await asyncio.to_thread(
        validate_agent_workflow_plan, updated,
        username=str(user.get("username") or ""),
        allow_template_reroute=False,
        mode_confirmations=compiled.get("mode_confirmations"),
    )
    if not validated.get("ok"):
        raise HTTPException(400, validated)
    compiled.update(validated)


def _require_matching_workflow_draft_source(body: dict, existing: dict) -> None:
    if _workflow_draft_source_kind(body) != _workflow_draft_source_kind(existing):
        raise HTTPException(
            409,
            {
                "ok": False,
                "status": "workflow_result_source_conflict",
                "error": (
                    "workflow result operation already delivered a draft from a "
                    "different workflow source kind"
                ),
                "draft_id": existing.get("draft_id"),
                "revision": existing.get("revision"),
                "retryable": False,
                "next_action": "use_existing_draft",
            },
        )


def _workflow_delivery_attempt(body: dict, user: dict) -> dict[str, str] | None:
    if "workflow_attempt" not in body:
        return None
    username = user.get("username")
    if (
        user.get("credential_kind") != "agent_session"
        or user.get("agent_kind") != "codex"
        or not username
        or user.get("worker_id") != f"page-agent:codex:{username}"
        or is_external_agent_key_session(user)
    ):
        raise HTTPException(403, "workflow tool attempts require a hosted Codex session")
    attempt = body["workflow_attempt"]
    if (
        not isinstance(attempt, dict)
        or not isinstance(attempt.get("id"), str)
        or not re.fullmatch(r"[0-9a-f]{32}", attempt["id"])
        or not isinstance(attempt.get("turn_id"), str)
        or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", attempt["turn_id"])
    ):
        raise HTTPException(400, "invalid workflow tool attempt")
    return {"id": attempt["id"], "turn_id": attempt["turn_id"]}


@router.post(
    "/projects/{project}/freezone/canvases/{canvas_id}/workflow-drafts",
    tags=[TAG_FREEZONE_CANVAS],
)
async def create_canvas_workflow_draft(
    project: str,
    canvas_id: str,
    body: dict = Body(...),
    user: dict = Depends(get_api_user),
):
    if not CANVAS_ID_RE.match(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    state_dir = _canvas_state_project_dir(ctx, project_dir)
    operation_id = str(body.get("operation_id") or "").strip()
    metered_runtime = not isinstance(get_usage_meter(), NoOpUsageMeter)
    # Only sessions the server marked as exchanged from an external agent key
    # may deliver without a product operation; later generation is still admitted
    # and charged through the normal Recipe path.
    if not operation_id and metered_runtime and not is_external_agent_key_session(user):
        raise HTTPException(400, "workflow result operation_id is required")
    if not operation_id and metered_runtime:
        logger.info(
            "workflow_draft.create.external_agent_session project_id=%s canvas_id=%s",
            ctx.project_id,
            canvas_id,
        )
    operation = None
    if operation_id:
        try:
            operation = await asyncio.to_thread(
                read_agent_product_operation,
                project_dir=state_dir,
                operation_id=operation_id,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    logger.info(
        "workflow_draft.create.start project_id=%s canvas_id=%s operation_id=%s "
        "operation_status=%s operation_task_id=%s",
        ctx.project_id,
        canvas_id,
        operation_id or "unmetered",
        str((operation or {}).get("status") or "none"),
        str((operation or {}).get("task_id") or "none"),
    )
    if operation_id and operation is not None and operation.get("product_kind") != "workflow_result":
        actual_product_kind = str(operation.get("product_kind") or "")
        raise HTTPException(
            400,
            "workflow draft requires product_kind='workflow_result'; "
            f"received product_kind={actual_product_kind!r}. "
            "Start a new admission and use product_kind='workflow_result' with its operation_id; "
            "workflow_generate is reserved for creating a Workflow Skill definition.",
        )
    if operation_id and operation is None:
        raise HTTPException(400, "workflow result operation is unavailable")
    workflow_attempt = _workflow_delivery_attempt(body, user)
    if workflow_attempt is not None and operation is None:
        raise HTTPException(400, "workflow tool attempt requires an admitted operation")
    if operation is not None:
        operation_canvas_id = str(operation.get("canvas_id") or "").strip()
        if operation_canvas_id != canvas_id:
            raise HTTPException(
                400,
                "workflow result operation does not match target canvas: "
                f"operation.canvas_id={operation_canvas_id!r}, "
                f"expected canvas_id={canvas_id!r}",
            )
        compiled = body.get("compiled") if isinstance(body.get("compiled"), dict) else {}
        intent = body.get("intent") if isinstance(body.get("intent"), dict) else {}
        plan = body.get("plan", intent.get("plan", compiled.get("plan")))
        skill = plan.get("skill") if isinstance(plan, dict) else {}
        skill = skill if isinstance(skill, dict) else {}
        compiled_skill_id = str(
            compiled.get("skill_id") or intent.get("skill_id") or skill.get("id") or ""
        ).strip()
        operation_skill_id = str(
            (operation.get("metadata") or {}).get("skill_id") or ""
        ).strip()
        operation_skill_version = str(
            (operation.get("metadata") or {}).get("skill_version") or ""
        ).strip()
        artifact_id = str(operation.get("artifact_id") or "").strip()
        artifact_skill_id, separator, artifact_skill_version = artifact_id.partition("@")
        artifact_skill_id = artifact_skill_id.strip()
        artifact_skill_version = artifact_skill_version.strip() if separator else ""
        if (
            not compiled_skill_id
            or operation_skill_id != compiled_skill_id
            or artifact_skill_id != compiled_skill_id
            or not operation_skill_version
            or operation_skill_version != artifact_skill_version
        ):
            raise HTTPException(400, {
                "code": "workflow_result_skill_mismatch",
                "message": (
                    "workflow result operation does not match compiled Skill: "
                    f"operation.skill_id={operation_skill_id!r}, "
                    f"operation.skill_version={operation_skill_version!r}, "
                    f"operation.artifact_id={artifact_id!r}, "
                    f"expected skill_id={compiled_skill_id!r}"
                ),
                "retryable": False,
                "next_action": "inspect_operation_before_retry",
            })
    if (
        operation
        and operation.get("status") == "delivered"
        and operation.get("result_ref")
    ):
        existing_id = str(operation["result_ref"].get("id") or "")
        existing, error = await asyncio.to_thread(
            read_workflow_draft,
            project_dir=state_dir,
            canvas_id=canvas_id,
            draft_id=existing_id,
        )
        if existing is not None:
            _require_matching_workflow_draft_source(body, existing)
            await _settle_delivered_agent_product_task(ctx=ctx, operation=operation)
            return {
                "ok": True,
                "data": _workflow_draft_api_data(
                    existing, summary=body.get("response_view") == "summary"
                ),
            }
        raise HTTPException(409, error or "delivered workflow result is missing")
    if operation and operation["status"] in {"failed", "cancelled"}:
        raise HTTPException(409, workflow_result_attempt_required(operation_id))
    if operation and operation.get("status") not in {
        "reserved",
        "running",
        "accepted",
        "submitted",
    }:
        raise HTTPException(409, "workflow result operation is not admitted")
    if operation and workflow_attempt is None and not (
        operation.get("model_evidence") or {}
    ).get("model_call_id"):
        evidence_metrics.observe("agent_product_evidence_rejected")
        logger.warning(
            "workflow_draft.create.rejected project_id=%s canvas_id=%s "
            "operation_id=%s reason=model_evidence_missing operation_status=%s",
            ctx.project_id,
            canvas_id,
            operation_id,
            str(operation.get("status") or ""),
        )
        raise HTTPException(
            409,
            "workflow result has no server-observed model execution evidence",
        )
    prepared = await _prepare_workflow_source(body, user)
    validated = prepared["compiled"]
    has_story_targets = await _validate_workflow_draft_story_targets(
        validated, state_dir=state_dir, canvas_id=canvas_id,
    )
    await _prepare_workflow_draft_story_references(
        validated, state_dir=state_dir, canvas_id=canvas_id, user=user,
    )
    if has_story_targets and "run_after_create" not in body:
        raise HTTPException(400, {
            "ok": False,
            "code": "story_execution_policy_required",
            "error": "Story-bound workflows require an explicit run_after_create boolean.",
            "retryable": True,
            "next_action": "prepare_with_explicit_execution_policy",
        })
    validated["external_inputs_verified"] = await _resolve_workflow_draft_external_inputs(
        validated, state_dir=state_dir, canvas_id=canvas_id, project_id=ctx.project_id,
    )
    validated["preflight"] = await _check_workflow_runtime(
        validated, project=project, user=user
    )
    validated["preflight"].setdefault("warnings", []).extend(validated.get("story_reference_warnings") or [])
    plan = validated.get("plan") if isinstance(validated.get("plan"), dict) else {}
    logger.info(
        "workflow_draft.create.validated project_id=%s canvas_id=%s operation_id=%s "
        "skill_id=%s node_count=%d edge_count=%d",
        ctx.project_id,
        canvas_id,
        operation_id or "unmetered",
        str(validated.get("skill_id") or ""),
        len(plan.get("nodes") or []),
        len(plan.get("edges") or []),
    )
    if isinstance(prepared["intent"].get("plan"), dict):
        prepared["intent"]["plan"] = deepcopy(validated["plan"])
    if operation is not None:
        validated_skill = (
            validated.get("plan", {}).get("skill")
            if isinstance(validated.get("plan"), dict)
            and isinstance(validated.get("plan", {}).get("skill"), dict)
            else {}
        )
        validated_skill_version = str(validated_skill.get("version") or "").strip()
        if (
            validated.get("skill_id") != compiled_skill_id
            or (
                validated_skill_version
                and validated_skill_version != operation_skill_version
            )
        ):
            raise HTTPException(400, {
                "code": "workflow_result_skill_mismatch",
                "message": "workflow result operation does not match compiled Skill identity",
                "retryable": False,
                "next_action": "inspect_operation_before_retry",
            })
    try:
        await asyncio.to_thread(
            prune_expired_workflow_drafts,
            project_dir=state_dir,
            canvas_id=canvas_id,
        )
        draft = await asyncio.to_thread(
            create_workflow_draft,
            project_dir=state_dir,
            project_id=ctx.project_id,
            canvas_id=canvas_id,
            intent=prepared["intent"],
            compiled=validated,
            run_after_create=bool(body.get("run_after_create")),
            operation_id=operation_id,
            operation=operation,
            workflow_attempt=workflow_attempt,
        )
    except AgentProductOperationTerminal as exc:
        if exc.status in {"failed", "cancelled"}:
            raise HTTPException(409, workflow_result_attempt_required(operation_id)) from exc
        raise HTTPException(409, "workflow result is no longer available for delivery") from exc
    except ValueError as exc:
        logger.warning(
            "workflow_draft.create.failed project_id=%s canvas_id=%s "
            "operation_id=%s phase=persist error_type=%s error=%s",
            ctx.project_id,
            canvas_id,
            operation_id or "unmetered",
            type(exc).__name__,
            str(exc)[:240],
        )
        if operation is not None:
            operation = await asyncio.to_thread(
                finish_agent_product_operation,
                project_dir=state_dir,
                operation_id=operation_id,
                outcome="failed",
                expected_task_id=str(operation.get("task_id") or ""),
            )
            await _settle_failed_agent_product_task(
                ctx=ctx,
                operation=operation,
                error=str(exc),
            )
        raise HTTPException(400, str(exc)) from exc
    if operation is not None:
        _require_matching_workflow_draft_source(body, draft)
        operation = await asyncio.to_thread(
            read_agent_product_operation, project_dir=state_dir, operation_id=operation_id
        )
        assert operation is not None
        await _settle_delivered_agent_product_task(ctx=ctx, operation=operation)
    logger.info(
        "workflow_draft.create.delivered project_id=%s canvas_id=%s operation_id=%s "
        "draft_id=%s revision=%s operation_status=%s",
        ctx.project_id,
        canvas_id,
        operation_id or "unmetered",
        str(draft.get("draft_id") or ""),
        str(draft.get("revision") or ""),
        str((operation or {}).get("status") or "unmetered"),
    )
    return {
        "ok": True,
        "data": _workflow_draft_api_data(
            draft, summary=body.get("response_view") == "summary"
        ),
    }


@router.get(
    "/projects/{project}/freezone/canvases/{canvas_id}/workflow-drafts/{draft_id}",
    tags=[TAG_FREEZONE_CANVAS],
)
async def get_canvas_workflow_draft(
    project: str,
    canvas_id: str,
    draft_id: str,
    user: dict = Depends(get_api_user),
    view: str = Query("full"),
):
    if not CANVAS_ID_RE.match(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user, required_role="viewer")
    )
    state_dir = _canvas_state_project_dir(ctx, project_dir)
    try:
        draft, error = await asyncio.to_thread(
            read_workflow_draft,
            project_dir=state_dir,
            canvas_id=canvas_id,
            draft_id=draft_id,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if draft is None:
        return {
            "ok": False,
            "status": "workflow_draft_unavailable",
            "error": error or "workflow draft not found",
        }
    return {
        "ok": True,
        "data": _workflow_draft_api_data(draft, summary=view == "summary"),
    }


@router.get(
    "/projects/{project}/freezone/canvases/{canvas_id}/workflow-draft-revision-conflict",
    tags=[TAG_FREEZONE_CANVAS],
)
async def get_canvas_workflow_draft_revision_conflict(
    project: str,
    canvas_id: str,
    user: dict = Depends(get_api_user),
):
    """Tell whether a stale confirmation left this canvas waiting on the user.

    A confirmation that named an older draft revision is recorded with the draft.
    Until the user confirms the latest revision, cancels the draft or it expires,
    an agent must not write to the canvas on the strength of the old approval.
    """
    if not CANVAS_ID_RE.match(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user, required_role="viewer")
    )
    state_dir = _canvas_state_project_dir(ctx, project_dir)
    pending = await asyncio.to_thread(
        workflow_draft_revision_conflict_pending,
        project_dir=state_dir,
        canvas_id=canvas_id,
    )
    return {
        "ok": True,
        "data": {"confirmation_required": pending is not None, **(pending or {})},
    }


@router.post(
    "/projects/{project}/freezone/canvases/{canvas_id}/workflow-drafts/{draft_id}/cancel",
    tags=[TAG_FREEZONE_CANVAS],
)
async def cancel_canvas_workflow_draft(
    project: str,
    canvas_id: str,
    draft_id: str,
    body: dict = Body(...),
    user: dict = Depends(get_api_user),
):
    if not CANVAS_ID_RE.match(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    if type(body.get("expected_revision")) is not int:
        raise HTTPException(400, "expected_revision must be an integer")
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    try:
        draft, error = await asyncio.to_thread(
            cancel_workflow_draft,
            project_dir=_canvas_state_project_dir(ctx, project_dir),
            canvas_id=canvas_id,
            draft_id=draft_id,
            expected_revision=body["expected_revision"],
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if draft is None:
        return error
    return {"ok": True, "data": _workflow_draft_api_data(draft)}


@router.patch(
    "/projects/{project}/freezone/canvases/{canvas_id}/workflow-drafts/{draft_id}",
    tags=[TAG_FREEZONE_CANVAS],
)
async def patch_canvas_workflow_draft(
    project: str,
    canvas_id: str,
    draft_id: str,
    body: dict = Body(...),
    user: dict = Depends(get_api_user),
):
    if not CANVAS_ID_RE.match(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    if type(body.get("expected_revision")) is not int:
        raise HTTPException(400, "expected_revision must be an integer")
    try:
        expected_revision = int(body.get("expected_revision"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, "expected_revision must be an integer") from exc
    state_dir = _canvas_state_project_dir(ctx, project_dir)
    if "run_after_create" in body and not isinstance(body["run_after_create"], bool):
        raise HTTPException(400, "run_after_create must be boolean")
    if "changes" in body:
        from novelvideo.freezone.workflow_transactions import (
            WorkflowOperationError,
            revise_workflow_source,
        )

        if any(key in body for key in ("plan", "intent", "compiled", "last_changes")):
            raise HTTPException(400, "changes cannot be mixed with replacement source")
        current, error = await asyncio.to_thread(
            read_workflow_draft,
            project_dir=state_dir,
            canvas_id=canvas_id,
            draft_id=draft_id,
        )
        if current is None:
            raise HTTPException(404, error or "workflow draft not found")
        if current["revision"] != expected_revision:
            return {
                "ok": False,
                "status": "workflow_draft_revision_conflict",
                "current_revision": current["revision"],
                "retryable": False,
                "next_action": "read_current_draft",
            }
        try:
            prepared = await asyncio.to_thread(
                revise_workflow_source,
                current,
                body["changes"],
                username=str(user.get("username") or ""),
            )
        except WorkflowOperationError as exc:
            raise HTTPException(400, exc.result) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        body = {**body, **prepared}
    else:
        prepared = await _prepare_workflow_source(body, user)
    validated = prepared["compiled"]
    await _validate_workflow_draft_story_targets(
        validated, state_dir=state_dir, canvas_id=canvas_id,
    )
    await _prepare_workflow_draft_story_references(
        validated, state_dir=state_dir, canvas_id=canvas_id, user=user,
    )
    validated["external_inputs_verified"] = await _resolve_workflow_draft_external_inputs(
        validated, state_dir=state_dir, canvas_id=canvas_id, project_id=ctx.project_id,
    )
    validated["preflight"] = await _check_workflow_runtime(
        validated, project=project, user=user
    )
    validated["preflight"].setdefault("warnings", []).extend(validated.get("story_reference_warnings") or [])
    if isinstance(prepared["intent"].get("plan"), dict):
        prepared["intent"]["plan"] = deepcopy(validated["plan"])
    try:
        draft, error = await asyncio.to_thread(
            patch_workflow_draft,
            project_dir=state_dir,
            canvas_id=canvas_id,
            draft_id=draft_id,
            expected_revision=expected_revision,
            intent=prepared["intent"],
            compiled=validated,
            last_changes=(
                body.get("last_changes")
                if isinstance(body.get("last_changes"), dict)
                else None
            ),
            run_after_create=(
                bool(body.get("run_after_create"))
                if "run_after_create" in body
                else None
            ),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if draft is None:
        return error
    return {
        "ok": True,
        "data": _workflow_draft_api_data(
            draft, summary=body.get("response_view") == "summary"
        ),
    }


@router.post(
    "/projects/{project}/freezone/agent-product-operations",
    tags=[TAG_FREEZONE_CANVAS],
)
async def begin_agent_product_operation(
    project: str,
    body: dict = Body(...),
    user: dict = Depends(get_api_user),
):
    """Admit and reserve one model-produced product before generation starts."""
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    state_dir = _canvas_state_project_dir(ctx, project_dir)
    product_kind = str(body.get("product_kind") or "").strip()
    generation_session_id = str(body.get("generation_session_id") or "").strip()
    artifact_id = str(body.get("artifact_id") or "").strip()
    normalized_inputs_hash = str(body.get("normalized_inputs_hash") or "").strip()
    if not normalized_inputs_hash:
        raise HTTPException(400, "normalized_inputs_hash is required")
    idempotency_key = ":".join(
        (
            "freezone-agent-product",
            str(ctx.requester_user_id),
            str(ctx.project_id),
            product_kind,
            generation_session_id,
            artifact_id or "result",
            normalized_inputs_hash,
        )
    )
    try:
        operation = await asyncio.to_thread(
            create_agent_product_operation,
            project_dir=state_dir,
            project_id=ctx.project_id,
            product_kind=product_kind,
            idempotency_key=idempotency_key,
            generation_session_id=generation_session_id,
            canvas_id=str(body.get("canvas_id") or ""),
            artifact_id=artifact_id,
            metadata={
                **(
                    body.get("metadata")
                    if isinstance(body.get("metadata"), dict)
                    else {}
                ),
                "normalized_inputs_hash": normalized_inputs_hash,
            },
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if operation.get("task_id"):
        return {"ok": True, "data": operation}
    queued = await _enqueue_project_task(
        ctx,
        task_type=str(operation["task_type"]),
        product_surface="freezone_assistant",
        queue_kind="default",
        episode=0,
        scope=str(operation["operation_id"]),
        payload={
            "operation_id": operation["operation_id"],
            "product_kind": operation["product_kind"],
            "generation_session_id": operation["generation_session_id"],
            "artifact_id": operation["artifact_id"],
        },
    )
    task_id = str(queued.task_state.task_id)
    operation = await asyncio.to_thread(
        bind_agent_product_task,
        project_dir=state_dir,
        operation_id=operation["operation_id"],
        task_id=task_id,
        root_task_id=task_id,
    )
    return {"ok": True, "data": operation}


@router.get(
    "/projects/{project}/freezone/agent-product-operations/{operation_id}",
    tags=[TAG_FREEZONE_CANVAS],
)
async def get_agent_product_operation(
    project: str,
    operation_id: str,
    user: dict = Depends(get_api_user),
):
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    operation = await asyncio.to_thread(
        read_agent_product_operation,
        project_dir=_canvas_state_project_dir(ctx, project_dir),
        operation_id=operation_id,
    )
    if operation is None:
        raise HTTPException(404, "agent product operation not found")
    if operation.get("product_kind") == "recipe_result":
        await _reconcile_recipe_delivery(ctx=ctx, operation=operation)
    else:
        await _settle_delivered_agent_product_task(ctx=ctx, operation=operation)
    return {"ok": True, "data": operation}


async def _settle_delivered_agent_product_task(
    *, ctx: ProjectContext, operation: dict[str, Any]
) -> None:
    """Confirm a durable late result from trusted task metadata, idempotently."""
    if operation.get("status") != "delivered":
        return
    task_type = str(operation.get("task_type") or "")
    operation_id = str(operation.get("operation_id") or "")
    expected_task_id = str(operation.get("task_id") or "")
    if (
        operation.get("project_id") != ctx.project_id
        or PRODUCT_TASK_TYPES.get(operation.get("product_kind")) != task_type
        or not operation_id
        or not expected_task_id
    ):
        return
    manager = get_task_manager()
    io = workflow_read_executor()
    task = await io.run(
        "settlement_task_read", manager.get_task_for_project, ctx, task_type, 0, scope=operation_id
    )
    if not matched_product_task(ctx, operation, task) or product_settlement_complete(operation, task):
        return
    ref = operation.get("result_ref") or {}
    if not ref.get("id") or not ref.get("kind"):
        return
    metadata = task.metadata if isinstance(task.metadata, dict) else {}
    reservation_id = await product_reservation(ctx, operation, task, manager)
    if reservation_id is None:
        return
    if (
        reservation_id
        and (metadata.get("feature_credit_confirmed_reservation_id") != reservation_id
             or metadata.get("feature_credit_confirm_state") != "completed")
    ):
        settlement = await get_usage_meter().settle_feature_credit_reservation(
            reservation_id,
            action="confirm",
            metadata={
                "source": "agent_product_late_delivery",
                "business_outcome": "delivered",
                "operation_id": operation_id,
            },
        )
        if (
            not isinstance(settlement, dict)
            or settlement.get("status") not in {"pending", "completed"}
            or settlement.get("action") not in {None, "confirm"}
            or settlement.get("reservation_id", reservation_id) != reservation_id
        ):
            logger.error(
                "Agent product late delivery credit confirmation unavailable: "
                "operation_id=%s reservation_id=%s status=%s action=%s error_code=%s",
                operation_id,
                reservation_id,
                settlement.get("status") if isinstance(settlement, dict) else None,
                settlement.get("action") if isinstance(settlement, dict) else None,
                settlement.get("error_code") if isinstance(settlement, dict) else None,
            )
            evidence_metrics.observe("agent_product_awaiting_reconciliation")
            raise RuntimeError(
                "delivered agent product credit confirmation unavailable"
            )
        saved = await io.run(
            "settlement_task_metadata",
            manager.update_task_metadata_for_project,
            ctx,
            task_type,
            0,
            scope=operation_id,
            expected_task_id=expected_task_id,
            metadata={"feature_credit_confirmed_reservation_id": reservation_id,
                      "feature_credit_confirm_state": settlement["status"]},
        )
        if not saved:
            raise RuntimeError("delivered agent product credit confirmation marker not saved")
    if task.status == "completed" and not reservation_id:
        await io.run(
            "settlement_task_metadata", manager.update_task_metadata_for_project, ctx, task_type, 0,
            scope=operation_id, expected_task_id=expected_task_id, metadata={"settlement_status": "not_applicable", "feature_credit_applicability": "not_applicable"},
        )
        return
    if (
        task.status in {"failed", "running"}
        and metadata.get("error_code") == "AGENT_PRODUCT_SETTLEMENT_PENDING"
    ):
        completed = await io.run(
            "settlement_task_complete", manager.complete_task_for_project,
            ctx,
            task_type,
            0,
            scope=operation_id,
            result={
                "ok": True,
                "operation_id": operation_id,
                "product_kind": operation.get("product_kind"),
                "delivery_status": "delivered",
                "model_evidence": operation.get("model_evidence") or {},
                "result_ref": operation.get("result_ref") or {},
            },
            current_task="完成（晚到结果已对账）",
            metadata={"settlement_status": "reconciled", "error_code": None,
                      **({} if reservation_id else {"feature_credit_applicability": "not_applicable"})},
            expected_task_id=expected_task_id,
        )
        if not completed:
            current = await io.run(
                "settlement_task_verify", manager.get_task_for_project,
                ctx, task_type, 0, scope=operation_id,
            )
            if current is None or current.task_id != expected_task_id or current.status != "completed":
                raise RuntimeError("delivered agent product task did not reconcile")
        evidence_metrics.observe("agent_product_reconciled")


async def _settle_failed_agent_product_task(
    *, ctx: ProjectContext, operation: dict[str, Any], error: str
) -> None:
    """Terminalize a waiting workflow-result task after definitive delivery failure."""
    if operation.get("status") != "failed":
        return
    task_type = str(operation.get("task_type") or "")
    operation_id = str(operation.get("operation_id") or "")
    expected_task_id = str(operation.get("task_id") or "")
    if (
        operation.get("project_id") != ctx.project_id
        or PRODUCT_TASK_TYPES.get(operation.get("product_kind")) != task_type
        or not operation_id
        or not expected_task_id
    ):
        return
    manager = get_task_manager()
    task = manager.get_task_for_project(ctx, task_type, 0, scope=operation_id)
    if task is None or task.task_id != expected_task_id:
        return
    metadata = task.metadata if isinstance(task.metadata, dict) else {}
    if (
        task.status == "running"
        and metadata.get("error_code") == "AGENT_PRODUCT_SETTLEMENT_PENDING"
    ):
        manager.fail_task_for_project(
            ctx,
            task_type,
            0,
            scope=operation_id,
            error=error,
            current_task=lmsg(
                "tasks.progress.workflowDraftDeliveryFailed",
                "Agent 交付工作流草稿失败",
            ),
            metadata={
                "operation_status": "failed",
                "settlement_status": "failed",
            },
            expected_task_id=expected_task_id,
        )


_RECIPE_SETTLEMENT_RETRY_DELAYS = (1, 5, 15)
_recipe_settlement_retries: dict[tuple[str, str], asyncio.Task] = {}


async def _reconcile_recipe_delivery(
    *, ctx: ProjectContext, operation: dict[str, Any]
) -> None:
    """A saved result stays successful even when billing is temporarily unavailable."""
    try:
        await _settle_delivered_agent_product_task(ctx=ctx, operation=operation)
        return
    except Exception:
        logger.warning(
            "Recipe delivery saved; settlement pending: %s",
            operation["operation_id"],
            exc_info=True,
        )
    # The immutable delivered receipt survives process restarts. Preserve the
    # original reservation for review, never refund or create a second charge.
    try:
        task = get_task_manager().get_task_for_project(
            ctx,
            operation["task_type"],
            0,
            scope=operation["operation_id"],
        )
        if task and task.task_id == operation.get("task_id"):
            metadata = task.metadata if isinstance(task.metadata, dict) else {}
            reservation_id = metadata.get(
                "feature_credit_reservation_id"
            ) or metadata.get("feature_credit_charge_id")
            if reservation_id:
                await get_usage_meter().mark_feature_credit_settlement_for_review(
                    str(reservation_id),
                    metadata={
                        "source": "recipe_delivery_settlement_pending",
                        "operation_id": operation["operation_id"],
                        "operation_status": "delivered",
                        "settlement_status": "awaiting_reconciliation",
                    },
                )
    except Exception:
        logger.warning(
            "Recipe settlement review deferred: %s",
            operation["operation_id"],
            exc_info=True,
        )
    _schedule_recipe_settlement_retry(ctx=ctx, operation=operation)


def _schedule_recipe_settlement_retry(
    *, ctx: ProjectContext, operation: dict[str, Any]
) -> None:
    key = (str(ctx.project_id), str(operation["operation_id"]))
    if key in _recipe_settlement_retries:
        return

    async def retry() -> None:
        try:
            for delay in _RECIPE_SETTLEMENT_RETRY_DELAYS:
                await asyncio.sleep(delay)
                try:
                    await _settle_delivered_agent_product_task(
                        ctx=ctx, operation=operation
                    )
                    return
                except Exception:
                    logger.warning(
                        "Recipe settlement retry pending: %s", key[1], exc_info=True
                    )
        finally:
            _recipe_settlement_retries.pop(key, None)

    _recipe_settlement_retries[key] = asyncio.create_task(retry())


@router.get(
    "/projects/{project}/freezone/agent-generation-sessions/{generation_session_id}",
    tags=[TAG_FREEZONE_CANVAS],
)
async def get_agent_generation_session(
    project: str,
    generation_session_id: str,
    user: dict = Depends(get_api_user),
):
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    session = await asyncio.to_thread(
        read_agent_generation_session,
        project_dir=_canvas_state_project_dir(ctx, project_dir),
        generation_session_id=generation_session_id,
    )
    if session is None:
        raise HTTPException(404, "agent generation session not found")
    return {"ok": True, "data": session}


@router.put(
    "/projects/{project}/freezone/agent-generation-sessions/{generation_session_id}",
    tags=[TAG_FREEZONE_CANVAS],
)
async def put_agent_generation_session(
    project: str,
    generation_session_id: str,
    body: dict = Body(...),
    user: dict = Depends(get_api_user),
):
    ctx, _owner_username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    state_dir = _canvas_state_project_dir(ctx, project_dir)
    manifest = body.get("manifest") if isinstance(body.get("manifest"), dict) else {}
    draft = body.get("draft") if isinstance(body.get("draft"), dict) else {}
    canvas_id = str(body.get("canvas_id") or "").strip()
    # Private account Recipes belong to the requester, even in shared projects.
    catalog_username = str(user.get("username") or "")
    available_recipe_ids = {
        str(item.get("id") or "").strip()
        for item in list_user_agent_config_items(catalog_username, "recipes")
        if item.get("enabled") is not False and str(item.get("id") or "").strip()
    }
    try:
        await asyncio.to_thread(
            _validate_agent_generation_session_payload,
            state_dir=state_dir,
            generation_session_id=generation_session_id,
            project_id=ctx.project_id,
            canvas_id=canvas_id,
            manifest=manifest,
            draft=draft,
            available_recipe_ids=available_recipe_ids,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    session = await asyncio.to_thread(
        save_agent_generation_session,
        project_dir=state_dir,
        generation_session_id=generation_session_id,
        project_id=ctx.project_id,
        canvas_id=canvas_id,
        manifest=manifest,
        draft=draft,
    )
    return {"ok": True, "data": session}


@router.post(
    "/projects/{project}/freezone/agent-product-operations/{operation_id}/finish",
    tags=[TAG_FREEZONE_CANVAS],
)
async def complete_agent_product_operation(
    project: str,
    operation_id: str,
    body: dict = Body(...),
    user: dict = Depends(get_api_user),
):
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    result_ref = (
        body.get("result_ref") if isinstance(body.get("result_ref"), dict) else {}
    )
    outcome = str(body.get("outcome") or "")
    state_dir = _canvas_state_project_dir(ctx, project_dir)
    try:
        current = await asyncio.to_thread(
            read_agent_product_operation,
            project_dir=state_dir,
            operation_id=operation_id,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if current is None:
        raise HTTPException(404, "agent product operation not found")
    if str(current.get("task_id") or "") != str(body.get("task_id") or ""):
        raise HTTPException(400, "agent product operation task identity mismatch")
    if result_ref.get("kind") in {"recipe_compile_result", "recipe_nonbillable"}:
        raise HTTPException(
            400, "Recipe reuse receipts are recorded only by the server compiler"
        )
    if outcome == "delivered":
        product_kind = str(current.get("product_kind") or "")
        if product_kind not in {"workflow_generate", "recipe_generate"}:
            raise HTTPException(
                400,
                "result operations are settled only from their server-observed result path",
            )
        session = await asyncio.to_thread(
            read_agent_generation_session,
            project_dir=state_dir,
            generation_session_id=str(current.get("generation_session_id") or ""),
        )
        session_draft = session.get("draft") if isinstance(session, dict) else None
        artifact_id = str(result_ref.get("id") or "")
        admitted_artifact_id = str(current.get("artifact_id") or "")
        if product_kind == "workflow_generate":
            persisted = (
                session_draft.get("skill")
                if isinstance(session_draft, dict)
                and isinstance(session_draft.get("skill"), dict)
                else {}
            )
            result_matches = (
                result_ref.get("kind") == "workflow_skill_definition"
                and str(persisted.get("id") or "") == artifact_id
                and admitted_artifact_id == artifact_id
            )
        else:
            persisted_recipes = (
                session_draft.get("recipes")
                if isinstance(session_draft, dict)
                and isinstance(session_draft.get("recipes"), dict)
                else {}
            )
            result_matches = (
                result_ref.get("kind") == "recipe_definition"
                and any(
                    isinstance(recipe, dict)
                    and str(recipe.get("id") or "") == artifact_id
                    for recipe in persisted_recipes.values()
                )
                and admitted_artifact_id == artifact_id
            )
        if not result_matches:
            raise HTTPException(409, "durable generated product result is unavailable")
    try:
        operation = await asyncio.to_thread(
            finish_agent_product_operation,
            project_dir=state_dir,
            operation_id=operation_id,
            outcome=outcome,
            expected_task_id=str(body.get("task_id") or ""),
            result_ref=result_ref,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if operation.get("status") == "delivered":
        await _settle_delivered_agent_product_task(ctx=ctx, operation=operation)
    else:
        await terminalize_undelivered_agent_product_task(
            ctx=ctx, operation=operation
        )
    return {"ok": True, "data": operation}


@router.post(
    "/projects/{project}/freezone/canvases/{canvas_id}/workflow-drafts/{draft_id}/claim",
    tags=[TAG_FREEZONE_CANVAS],
)
async def claim_canvas_workflow_draft(
    project: str,
    canvas_id: str,
    draft_id: str,
    body: dict = Body(...),
    user: dict = Depends(get_api_user),
):
    if not CANVAS_ID_RE.match(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    state_dir = _canvas_state_project_dir(ctx, project_dir)
    try:
        revision = int(body.get("revision"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, "revision must be an integer") from exc
    current_draft, current_error = await asyncio.to_thread(
        read_workflow_draft,
        project_dir=state_dir,
        canvas_id=canvas_id,
        draft_id=draft_id,
    )
    if current_draft is None:
        return {
            "ok": False,
            "status": "workflow_draft_unavailable",
            "error": current_error or "workflow draft not found",
        }
    if current_draft["revision"] != revision:
        # Canvas writes wait on this record until the latest revision is confirmed.
        await asyncio.to_thread(
            record_workflow_draft_revision_conflict,
            project_dir=state_dir,
            canvas_id=canvas_id,
            draft_id=draft_id,
            revision=revision,
        )
        return {
            "ok": False,
            "status": "workflow_draft_revision_conflict",
            "current_revision": current_draft["revision"],
        }
    # Revalidate old drafts and catalog revocations before admitting a task.
    validated = await _validate_workflow_draft_submission(current_draft, user)
    await _validate_workflow_draft_story_targets(
        validated, state_dir=state_dir, canvas_id=canvas_id,
    )
    await _prepare_workflow_draft_story_references(
        validated, state_dir=state_dir, canvas_id=canvas_id, user=user, approved=True,
        expected_warnings=current_draft["compiled"].get("story_reference_warnings"),
    )
    await _resolve_workflow_draft_external_inputs(
        current_draft["compiled"], state_dir=state_dir, canvas_id=canvas_id,
        project_id=ctx.project_id,
        expected=current_draft["compiled"].get("external_inputs_verified"),
        require_verified=True,
    )
    await _check_workflow_runtime(validated, project=project, user=user)
    try:
        draft, error = await asyncio.to_thread(
            claim_workflow_draft_confirmation,
            project_dir=state_dir,
            canvas_id=canvas_id,
            draft_id=draft_id,
            revision=revision,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if draft is None:
        return error
    attempt_started_at = draft["confirmation_started_at"]
    try:
        queued = await _enqueue_project_task(
            ctx,
            task_type="freezone_workflow_confirm",
            product_surface="freezone_assistant",
            queue_kind="default",
            episode=0,
            scope=f"{canvas_id}:{draft_id}:{revision}:{attempt_started_at}",
            payload={
                "draft_id": draft_id,
                "canvas_id": canvas_id,
                "revision": revision,
                "plan_digest": draft.get("plan_digest"),
                "confirmation_started_at": attempt_started_at,
            },
        )
    except Exception:
        await asyncio.to_thread(
            finish_workflow_draft_confirmation,
            project_dir=state_dir,
            canvas_id=canvas_id,
            draft_id=draft_id,
            outcome="ready",
            expected_confirmation_started_at=attempt_started_at,
        )
        raise
    task_id = str(queued.task_state.task_id)
    try:
        persisted = await asyncio.to_thread(
            bind_workflow_draft_task,
            project_dir=state_dir,
            canvas_id=canvas_id,
            draft_id=draft_id,
            task_id=task_id,
            root_task_id=task_id,
            expected_confirmation_started_at=attempt_started_at,
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if persisted is None:
        raise RuntimeError("workflow draft disappeared after durable task enqueue")
    return {"ok": True, "data": _workflow_draft_api_data(persisted)}


@router.post(
    "/projects/{project}/freezone/canvases/{canvas_id}/workflow-drafts/{draft_id}/finish",
    tags=[TAG_FREEZONE_CANVAS],
)
async def finish_canvas_workflow_draft(
    project: str,
    canvas_id: str,
    draft_id: str,
    body: dict = Body(...),
    user: dict = Depends(get_api_user),
):
    if not CANVAS_ID_RE.match(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    state_dir = _canvas_state_project_dir(ctx, project_dir)
    outcome = str(body.get("outcome") or "")
    if outcome == "confirmed":
        raise HTTPException(
            403, "workflow completion requires an authoritative canvas receipt"
        )
    task_id = str(body.get("task_id") or "").strip()
    if not task_id:
        raise HTTPException(400, "workflow confirmation task_id is required")
    revision = body.get("revision")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision <= 0:
        raise HTTPException(400, "workflow confirmation revision is required")
    try:
        draft = await asyncio.to_thread(
            finish_workflow_draft_confirmation,
            project_dir=state_dir,
            canvas_id=canvas_id,
            draft_id=draft_id,
            outcome=outcome,
            expected_task_id=task_id,
            expected_revision=revision,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if draft is None:
        return {
            "ok": False,
            "status": "workflow_draft_unavailable",
            "error": "workflow draft not found",
        }
    return {"ok": True, "data": _workflow_draft_api_data(draft)}


WORKFLOW_RECIPE_ONLY_ACTIONS = frozenset({"generate_text"})
WORKFLOW_RECIPE_ADMISSIBLE_ACTIONS = WORKFLOW_RECIPE_ONLY_ACTIONS | frozenset({
    "generate_story_script",
    "generate_image",
    "generate_video",
    "generate_text_video",
    "generate_audio",
    "generate_3gs_world",
})


def workflow_action_recipe_admission(action: dict) -> bool:
    name = str(action.get("action") or "")
    return bool(
        action.get("recipe_id")
        and not action.get("product_operation_id")
        and (name in WORKFLOW_RECIPE_ADMISSIBLE_ACTIONS or name == "generate_html")
    )


async def admit_canvas_workflow_run_actions(
    *, ctx: ProjectContext, state_dir: Path, canvas_id: str,
    actions: list[dict] | None = None, run: dict | None = None,
) -> dict | None:
    """Validate before creation, then admit and bind a persisted run's Recipe actions."""
    actions = run.get("actions", []) if run is not None else (actions or [])
    for action in actions:
        if not isinstance(action, dict):
            continue
        if action.get("product_operation_id"):
            continue
        action_name = str(action.get("action") or "")
        requires_recipe = (
            action_name in WORKFLOW_RECIPE_ONLY_ACTIONS or workflow_action_recipe_admission(action)
        )
        if requires_recipe and (
            not action.get("recipe_id") or not action.get("generation_attempt_id")
        ):
            raise HTTPException(
                400,
                "model workflow actions require recipe_id and generation_attempt_id",
            )
    if run is None:
        return None
    admitted_operations: list[dict[str, Any]] = []
    try:
        for action in run.get("actions") or []:
            if not workflow_action_recipe_admission(action):
                continue
            action_name = str(action.get("action") or "")
            node_id = str(action.get("node_id") or "")
            recipe_id = str(action.get("recipe_id") or "")
            recipe_version = str(action.get("recipe_version") or "")
            attempt_id = str(action.get("generation_attempt_id") or "")
            operation = await asyncio.to_thread(
                create_agent_product_operation,
                project_dir=state_dir,
                project_id=ctx.project_id,
                product_kind="recipe_result",
                idempotency_key=(
                    f"freezone-agent-product:{ctx.requester_user_id}:{ctx.project_id}:"
                    f"{run['run_id']}:{node_id}:{recipe_id}:{recipe_version}:{attempt_id}"
                ),
                generation_session_id=str(run["run_id"]),
                canvas_id=canvas_id,
                artifact_id=node_id,
                metadata={
                    "workflow_run_id": run["run_id"],
                    "node_id": node_id,
                    "recipe_id": recipe_id,
                    "recipe_version": recipe_version,
                    "generation_attempt_id": attempt_id,
                },
            )
            # Track the durable operation before admission. Enqueue can fail
            # (for example when its billing rule is missing) before a task id
            # exists, and that unbound operation still needs a terminal state.
            admitted_operations.append(operation)
            if not operation.get("task_id"):
                queued = await _enqueue_project_task(
                    ctx,
                    task_type=str(operation["task_type"]),
                    product_surface="freezone_assistant",
                    queue_kind="default",
                    episode=0,
                    scope=str(operation["operation_id"]),
                    payload={
                        "operation_id": operation["operation_id"],
                        "product_kind": "recipe_result",
                        "generation_session_id": run["run_id"],
                        "artifact_id": node_id,
                    },
                )
                task_id = str(queued.task_state.task_id)
                operation = await asyncio.to_thread(
                    bind_agent_product_task,
                    project_dir=state_dir,
                    operation_id=operation["operation_id"],
                    task_id=task_id,
                    root_task_id=task_id,
                )
                admitted_operations[-1] = operation
            run = await asyncio.to_thread(
                bind_workflow_action_product_operation,
                project_dir=state_dir,
                canvas_id=canvas_id,
                run_id=run["run_id"],
                node_id=node_id,
                action=action_name,
                operation_id=operation["operation_id"],
            )
    except Exception:
        for operation in admitted_operations:
            try:
                await asyncio.to_thread(
                    finish_agent_product_operation,
                    project_dir=state_dir,
                    operation_id=operation["operation_id"],
                    outcome="failed",
                    expected_task_id=operation["task_id"],
                )
            except ValueError:
                pass
        await asyncio.to_thread(
            update_workflow_run,
            project_dir=state_dir,
            canvas_id=canvas_id,
            run_id=run["run_id"],
            status="failed",
            owner_kind=run["owner_kind"],
        )
        raise
    return run


@router.post(
    "/projects/{project}/freezone/canvases/{canvas_id}/workflow-runs",
    tags=[TAG_FREEZONE_CANVAS],
)
async def create_canvas_workflow_run(
    project: str,
    canvas_id: str,
    body: dict = Body(...),
    user: dict = Depends(get_api_user),
):
    if not CANVAS_ID_RE.match(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    state_dir = _canvas_state_project_dir(ctx, project_dir)
    actions = body.get("actions") if isinstance(body.get("actions"), list) else []
    metered_runtime = not isinstance(get_usage_meter(), NoOpUsageMeter)
    if metered_runtime:
        await admit_canvas_workflow_run_actions(
            ctx=ctx, state_dir=state_dir, canvas_id=canvas_id, actions=actions,
        )
    try:
        run = await asyncio.to_thread(
            create_workflow_run,
            project_dir=state_dir,
            project_id=ctx.project_id,
            canvas_id=canvas_id,
            actions=actions,
            actor_id=_canvas_actor_id(user),
            owner_kind="browser_legacy",
            metadata=(
                body.get("metadata") if isinstance(body.get("metadata"), dict) else None
            ),
            idempotency_key=(
                body.get("idempotency_key")
                if isinstance(body.get("idempotency_key"), str)
                else ""
            ),
            runner_id=(
                body.get("runner_id") if isinstance(body.get("runner_id"), str) else ""
            ),
        )
    except (WorkflowRunLeaseConflict, WorkflowRunIdempotencyConflict) as exc:
        raise HTTPException(409, str(exc)) from exc
    except (ValueError, CanvasLockBusy) as exc:
        raise HTTPException(
            400 if isinstance(exc, ValueError) else 503, str(exc)
        ) from exc
    if not metered_runtime:
        return {"ok": True, "data": run}
    run = await admit_canvas_workflow_run_actions(
        ctx=ctx, state_dir=state_dir, canvas_id=canvas_id, run=run,
    )
    return {"ok": True, "data": run}


@router.get(
    "/projects/{project}/freezone/canvases/{canvas_id}/workflow-runs",
    tags=[TAG_FREEZONE_CANVAS],
)
async def get_canvas_workflow_runs(
    project: str,
    canvas_id: str,
    limit: int = Query(20, ge=1, le=200),
    user: dict = Depends(get_api_user),
):
    if not CANVAS_ID_RE.match(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    with workflow_read_stage("authorization"):
        ctx, _username, _project_name, project_dir, _output_dir = (
            await _resolve_freezone_project(project, user, required_role="viewer")
        )
    canvas_project_dir = _canvas_state_project_dir(ctx, project_dir)
    runs = await workflow_read_executor().run(
        "response_list", list_workflow_runs,
        project_dir=canvas_project_dir, canvas_id=canvas_id, limit=limit,
    )
    return {"ok": True, "data": {"runs": runs}}


async def maintain_server_workflow_canvas(
    ctx: ProjectContext, canvas_id: str, *, run_id: str | None = None,
) -> None:
    project_dir = Path(ctx.output_dir)
    canvas_project_dir = _canvas_state_project_dir(ctx, project_dir)
    from novelvideo.freezone.workflow_recovery import maintenance_locks

    async def maintain():
        lock = maintenance_locks(canvas_project_dir, canvas_id)
        await asyncio.to_thread(lock.__enter__)
        try:
            await _maintain_canvas_workflow_runs(
                ctx=ctx, project_dir=project_dir,
                canvas_project_dir=canvas_project_dir, canvas_id=canvas_id, run_id=run_id,
            )
        finally:
            await asyncio.to_thread(lock.__exit__, None, None, None)

    key = (ctx.project_id, str(canvas_project_dir), canvas_id, run_id or "")
    await workflow_read_maintenance().run(key, maintain)


async def _maintain_canvas_workflow_runs(
    *, ctx: ProjectContext, project_dir: Path, canvas_project_dir: Path, canvas_id: str,
    run_id: str | None = None,
) -> None:
    io = workflow_read_executor()
    try:
        stale_after_seconds = max(
            int(os.getenv("ST_WORKFLOW_RUN_STALE_SECONDS", "300")), 60
        )
    except ValueError:
        stale_after_seconds = 300
    try:
        await io.run(
            "expire_leases",
            interrupt_stale_workflow_runs,
            project_dir=canvas_project_dir,
            canvas_id=canvas_id,
            run_id=run_id,
            stale_after_seconds=stale_after_seconds,
        )
    except CanvasLockBusy:
        pass
    try:
        canvas_payload = await io.run(
            "canvas_read", canvas_store.read_canvas, canvas_project_dir, canvas_id
        )
        canvas_nodes = [
            node
            for node in (canvas_payload or {}).get("nodes") or []
            if isinstance(node, dict)
        ]
        await io.run(
            "canvas_results",
            reconcile_workflow_runs_with_canvas_results,
            project_dir=canvas_project_dir,
            canvas_id=canvas_id,
            run_id=run_id,
            canvas_nodes=canvas_nodes,
        )
        await io.run(
            "canvas_nodes",
            reconcile_workflow_runs_with_canvas_nodes,
            project_dir=canvas_project_dir,
            canvas_id=canvas_id,
            run_id=run_id,
            existing_node_ids={
                str(node.get("id") or "")
                for node in canvas_nodes
                if str(node.get("id") or "")
            },
            run_statuses={"failed", "interrupted"},
        )
    except (canvas_store.CanvasStoreError, CanvasLockBusy):
        # Recovery records are optional. A transient canvas read/lock failure
        # must not make the canvas itself unavailable.
        pass
    tasks_by_key: dict[str, dict[str, Any]] = {}
    history_by_task_node: dict[tuple[str, str], dict] = {}
    late_by_attempt: dict[tuple[str, str, str], dict] = {}
    try:
        from novelvideo.freezone.workflow_recovery import observed_task_status, recovery_history

        task_keys, history_by_task_node, late_by_attempt = await io.run(
            "history_read", recovery_history, ctx, canvas_id=canvas_id, manager=get_task_manager(), run_id=run_id,
        )
        tasks = await io.run(
            "task_batch", get_task_manager().get_tasks_for_project,
            ctx, task_keys, include_logs=False,
        )
        for task_key, task in tasks.items():
            tasks_by_key[task_key] = {
                "status": observed_task_status(task),
                "result": task.result,
                "error": task.error,
            }
        await io.run(
            "task_reconciliation",
            reconcile_workflow_runs_with_tasks,
            project_dir=canvas_project_dir,
            canvas_id=canvas_id,
            run_id=run_id,
            tasks_by_key=tasks_by_key,
            generation_history=list(history_by_task_node.values()),
        )
    except WorkflowReadBusy:
        raise
    except Exception as exc:
        # Task reconciliation is best-effort and must not block canvas loading.
        from novelvideo.freezone.workflow_diagnostics import log_workflow_error
        log_workflow_error("task_reconciliation", exc)
        raise
    try:
        retention_days = max(int(os.getenv("ST_WORKFLOW_RUN_RETENTION_DAYS", "30")), 1)
        max_terminal_records = max(
            int(os.getenv("ST_WORKFLOW_RUN_MAX_TERMINAL_RECORDS", "200")),
            1,
        )
        await io.run(
            "prune",
            prune_workflow_runs,
            project_dir=canvas_project_dir,
            canvas_id=canvas_id,
            retention_days=retention_days,
            max_terminal_records=max_terminal_records,
            delete_limit=64,
        )
    except (CanvasLockBusy, OSError, ValueError):
        pass
    runs = await io.run(
        "delivery_candidates",
        list_workflow_runs,
        project_dir=canvas_project_dir,
        canvas_id=canvas_id,
        run_id=run_id,
        limit=1 if run_id else 0,
    )
    for run in runs:
        for action in run.get("actions") or []:
            operation_id = str(action.get("product_operation_id") or "")
            task_key = str(action.get("task_key") or "")
            recovered_history: dict[str, Any] | None = None
            if operation_id and not task_key:
                # The media endpoint validated this Recipe attempt before enqueue;
                # the worker persisted that link with its completed result.
                # Completion may follow cancellation, so no run-end bound applies.
                target = (operation_id, str(action.get("generation_attempt_id") or ""),
                          str(action.get("node_id") or ""))
                candidate = late_by_attempt.get(target)
                if candidate and tasks_by_key.get(candidate["task_key"], {}).get("status") == "completed":
                    recovered_history = candidate
                    task_key = candidate["task_key"]
            task = tasks_by_key.get(task_key)
            if not operation_id:
                continue
            operation = await io.run(
                "operation_read",
                read_agent_product_operation,
                project_dir=canvas_project_dir,
                operation_id=operation_id,
            )
            if not workflow_operation_matches(ctx, run, action, operation):
                continue
            if operation.get("status") in {"failed", "cancelled"}:
                with workflow_read_stage("settlement"):
                    await terminalize_undelivered_agent_product_task(
                        ctx=ctx, operation=operation,
                    )
                continue
            if operation.get("status") == "delivered":
                # Delivery is durable before settlement starts. Retry from that
                # receipt when an earlier read/complete was rejected by the pool,
                # including after a process restart. Confirmation is idempotent.
                with workflow_read_stage("settlement"):
                    await _settle_delivered_agent_product_task(ctx=ctx, operation=operation)
                continue
            if task is None:
                # An action that ended without submitting media can deliver
                # nothing later: one that failed closes its operation as failed,
                # one that never started as cancelled.
                if (
                    run.get("status") in {"failed", "cancelled"}
                    and action.get("status") in {"failed", "blocked"}
                    and not task_key
                    and not action.get("job_id")
                    and not action.get("media_claimed_at")
                ):
                    if operation["status"] == "reserved":
                        operation = await io.run(
                            "operation_finish", finish_agent_product_operation,
                            project_dir=canvas_project_dir, operation_id=operation_id,
                            outcome="failed" if action["status"] == "failed" else "cancelled",
                            expected_task_id=str(operation.get("task_id") or ""),
                        )
                        with workflow_read_stage("settlement"):
                            await terminalize_undelivered_agent_product_task(ctx=ctx, operation=operation)
                continue
            task_status = str(task.get("status") or "")
            artifact_status = str(action.get("artifact_status") or "")
            if task_status == "completed" and artifact_status != "valid":
                # A cancelled run is deliberately not rewritten by the workflow
                # reconciler. Its media task can nevertheless finish late, and
                # that durable result must settle the separate Recipe operation.
                artifact_status, _artifact_error = await io.run(
                    "artifact_check",
                    _validate_action_artifact,
                    action=str(action.get("action") or ""),
                    task_result=task.get("result") if isinstance(task.get("result"), dict) else None,
                    history_record=history_by_task_node.get(
                        (task_key, str(action.get("node_id") or ""))
                    ),
                    project_dir=canvas_project_dir,
                )
            evidence = operation.get("model_evidence") or {}
            operation_metadata = operation.get("metadata") or {}
            direct_voice = (
                is_direct_voice_recipe_action(
                    recipe_id=str(action.get("recipe_id") or ""),
                    action=str(action.get("action") or ""),
                    task_type=str(action.get("task_type") or ""),
                )
                and operation_metadata.get("recipe_id") == action.get("recipe_id")
                and operation_metadata.get("recipe_version") == action.get("recipe_version")
            )
            if (
                task_status == "completed"
                and artifact_status == "valid"
                and (
                    direct_voice
                    or (evidence.get("compile_mode") == "model" and evidence.get("model_call_id"))
                )
            ):
                outcome = "delivered"
                result_ref = {
                    "kind": "recipe_result",
                    "id": str(
                        action.get("job_id")
                        or (recovered_history or {}).get("job_id")
                        or task_key
                    ),
                    "workflow_run_id": run["run_id"],
                    "node_id": action.get("node_id"),
                    "recipe_id": action.get("recipe_id"),
                }
            elif task_status == "failed" and await io.run(
                "retry_check", workflow_media_failure_awaits_retry,
                project_dir=canvas_project_dir, run=run, action=action, error=task.get("error"),
            ):
                # The runner is about to resubmit this attempt (issue #681).
                continue
            elif task_status in {"failed", "cancelled"}:
                outcome = "failed" if task_status == "failed" else "cancelled"
                result_ref = {}
            elif task_status == "completed" and artifact_status == "valid":
                # Media delivery proves only the media provider task.  Without
                # a fresh model Recipe compilation this product operation is
                # non-billable (cache/deterministic/fallback or missing proof).
                outcome = "failed"
                result_ref = {}
            else:
                continue
            operation = await io.run(
                "operation_finish",
                finish_agent_product_operation,
                project_dir=canvas_project_dir,
                operation_id=operation_id,
                outcome=outcome,
                expected_task_id=str(operation.get("task_id") or ""),
                result_ref=result_ref,
                server_recipe_direct_audio=direct_voice and outcome == "delivered",
            )
            with workflow_read_stage("settlement"):
                if operation.get("status") == "delivered":
                    await _settle_delivered_agent_product_task(ctx=ctx, operation=operation)
                else:
                    await terminalize_undelivered_agent_product_task(
                        ctx=ctx, operation=operation,
                    )


@router.get(
    "/projects/{project}/freezone/canvases/{canvas_id}/workflow-runs/{run_id}",
    tags=[TAG_FREEZONE_CANVAS],
)
async def get_canvas_workflow_run(
    project: str,
    canvas_id: str,
    run_id: str,
    user: dict = Depends(get_api_user),
    view: str = Query("full"),
    wait_seconds: int = Query(0, ge=0, le=20),
    after: str = Query("", max_length=64),
    include_canvas_url: bool = Query(False),
):
    if not CANVAS_ID_RE.match(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user, required_role="viewer")
    )
    from novelvideo.freezone.workflow_observation import summarize_workflow_run
    from novelvideo.freezone.workflow_runs import RUN_ID_RE

    if not RUN_ID_RE.fullmatch(run_id):
        raise HTTPException(400, "invalid workflow run id")
    deadline = asyncio.get_running_loop().time() + wait_seconds
    token = after
    while True:
        run = await workflow_read_executor().run(
            "response_run", read_workflow_run,
            project_dir=_canvas_state_project_dir(ctx, project_dir),
            canvas_id=canvas_id,
            run_id=run_id,
        )
        if run is None:
            raise HTTPException(404, "workflow run not found")
        if not wait_seconds and view != "summary":
            return {"ok": True, "data": run}
        task_keys = sorted({
            action["task_key"]
            for action in run.get("actions") or []
            if action.get("status") in {"failed", "blocked"} and action.get("task_key")
        })
        tasks_by_key = {}
        if task_keys:
            try:
                tasks_by_key = await workflow_read_executor().run(
                    "failed_task_detail", read_task_failure_details, get_task_manager(), ctx, task_keys
                )
            except WorkflowReadBusy:
                raise
            except Exception:
                # The executor records the sanitized cause. Stored run errors remain available.
                pass
        summary = summarize_workflow_run(run, tasks_by_key=tasks_by_key)
        changed = bool(token and summary["observation_token"] != token)
        remaining = deadline - asyncio.get_running_loop().time()
        if not wait_seconds or summary["terminal"] or changed or remaining <= 0:
            if view == "summary":
                link = _canvas_url_field(project, canvas_id) if include_canvas_url is True else {}
                return {"ok": True, "data": {**summary, "changed": changed, **link}}
            return {"ok": True, "data": run}
        token = summary["observation_token"]
        await asyncio.sleep(min(2, remaining))
        ctx, _username, _project_name, project_dir, _output_dir = await _resolve_freezone_project(
            project, user, required_role="viewer",
        )



@router.patch(
    "/projects/{project}/freezone/canvases/{canvas_id}/workflow-runs/{run_id}",
    tags=[TAG_FREEZONE_CANVAS],
)
async def patch_canvas_workflow_run(
    project: str,
    canvas_id: str,
    run_id: str,
    body: dict = Body(...),
    user: dict = Depends(require_project_scope("projects:write")),
):
    if not CANVAS_ID_RE.match(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    try:
        run = await asyncio.to_thread(
            update_workflow_run,
            project_dir=_canvas_state_project_dir(ctx, project_dir),
            canvas_id=canvas_id,
            run_id=run_id,
            owner_kind="browser_legacy",
            status=body.get("status") if isinstance(body.get("status"), str) else None,
            action_updates=(
                body.get("action_updates")
                if isinstance(body.get("action_updates"), list)
                else None
            ),
            runner_id=(
                body.get("runner_id") if isinstance(body.get("runner_id"), str) else ""
            ),
        )
    except WorkflowRunOwnerConflict as exc:
        raise HTTPException(
            409,
            detail={"code": "workflow_run_owner_mismatch", "message": str(exc)},
        ) from exc
    except WorkflowRunLeaseConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except (ValueError, CanvasLockBusy) as exc:
        raise HTTPException(
            400 if isinstance(exc, ValueError) else 503, str(exc)
        ) from exc
    if run is None:
        raise HTTPException(404, "workflow run not found")
    if body.get("status") == "cancelled":
        task_keys = {
            str(item.get("task_key") or "").strip()
            for item in run.get("actions") or []
            if isinstance(item, dict) and str(item.get("task_key") or "").strip()
        }
        if task_keys:
            backend = get_task_backend()
            for task in get_task_manager().list_tasks_for_project(ctx):
                task_key = project_task_state_key(
                    task.task_type,
                    ctx.project_id,
                    task.episode,
                    beat_num=task.beat_num,
                    scope=task.scope,
                )
                if task_key not in task_keys or task.status not in {
                    "pending",
                    "starting",
                    "submitting",
                    "queued",
                    "running",
                }:
                    continue
                try:
                    await backend.cancel_project_task(ctx, task)
                except Exception as exc:
                    logger.warning(
                        "failed to cancel workflow task %s for run %s: %s",
                        task_key,
                        run_id,
                        exc,
                    )
    return {"ok": True, "data": run}


@router.post(
    "/projects/{project}/freezone/canvases/{canvas_id}/restore",
    tags=[TAG_FREEZONE_CANVAS],
)
async def restore_canvas_history(
    project: str,
    canvas_id: str,
    body: dict = Body(...),
    user: dict = Depends(get_api_user),
):
    if not CANVAS_ID_RE.match(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    history_id = str(body.get("history_id") or "").strip()
    base_revision = body.get("base_revision")
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(
            project,
            user,
            require_home_node=False,
        )
    )
    canvas_project_dir = _canvas_state_project_dir(ctx, project_dir)

    def build_payload(existing: dict | None, history_payload: dict) -> dict:
        prepared = _prepare_canvas_payload_for_write(
            project_id=project,
            canvas_id=canvas_id,
            body=None,
            raw_payload=history_payload,
            existing=existing,
            user=user,
        )
        _stamp_canvas_mainline_context_project_id(prepared, project)
        # 回滚也是一次写入：旧版本里的外项目引用不能借着「恢复历史」重新落库(SuperTale#192)。
        # 与 PUT 同一条判据——只拦相对当前版本新引入的，当前版本已有的照常放行。
        reject_new_foreign_media_refs(prepared, existing=existing, project_id=ctx.project_id)
        return prepared

    try:
        restored_canvas = canvas_store.restore_canvas_version(
            canvas_project_dir,
            canvas_id,
            history_id=history_id,
            base_revision=base_revision,
            build_payload=build_payload,
        )
    except CanvasMediaScopeError as exc:
        raise HTTPException(
            422,
            {
                "code": "canvas_media_scope_mismatch",
                "project_id": ctx.project_id,
                "refs": [ref.as_dict() for ref in exc.refs],
            },
        ) from exc
    except (canvas_store.CanvasStoreError, CanvasLockBusy) as exc:
        _raise_canvas_store_http(exc)
    payload = restored_canvas.payload
    restored_from_revision = restored_canvas.history_payload.get("revision")
    _append_canvas_event(
        project_dir=canvas_project_dir,
        project_id=project,
        canvas_id=canvas_id,
        event_type="canvas.restored",
        actor=_canvas_event_actor(user),
        payload={
            "revision": payload.get("revision"),
            "base_revision": base_revision,
            "restored_from_revision": restored_from_revision,
            "history_id": history_id,
            "node_count": len(payload.get("nodes") or []),
            "edge_count": len(payload.get("edges") or []),
            "backup_path": canvas_store.relative_project_path(
                canvas_project_dir,
                restored_canvas.backup_path,
            ),
        },
    )
    return {
        "ok": True,
        "data": {
            "restored": True,
            "revision": payload["revision"],
            "restored_from_revision": restored_from_revision,
        },
    }


@router.get(
    "/projects/{project}/freezone/canvases/{canvas_id}/nodes/{node_id}/generation-history",
    tags=[TAG_FREEZONE_CANVAS],
)
async def get_node_generation_history(
    project: str,
    canvas_id: str,
    node_id: str,
    limit: int = Query(100, ge=1, le=500),
    user: dict = Depends(get_api_user),
):
    """Return backend-side generation attempts recorded for one canvas node."""
    if not CANVAS_ID_RE.match(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(
            project,
            user,
            required_role="viewer",
            require_home_node=False,
        )
    )
    try:
        records = read_generation_history(
            project_dir=project_dir,
            canvas_id=canvas_id,
            node_id=node_id,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    records = [
        sanitize_project_local_paths_in_memory(
            migrate_canvas_static_urls_in_memory(
                record,
                project_id=ctx.project_id,
                owner_username=ctx.owner_username,
                project_name=ctx.project_name,
                project_dir=project_dir,
            )
            or record,
            project_id=ctx.project_id,
            project_dir=project_dir,
        )
        or record
        for record in records
    ]
    return {"ok": True, "data": {"records": records}}


@router.delete(
    "/projects/{project}/freezone/canvases/{canvas_id}/nodes/{node_id}/generation-history",
    tags=[TAG_FREEZONE_CANVAS],
)
async def delete_node_generation_history_record(
    project: str,
    canvas_id: str,
    node_id: str,
    record_id: str = Query(..., min_length=1, max_length=512),
    user: dict = Depends(get_api_user),
):
    """Remove one entry from the history browser without deleting its media."""
    if not CANVAS_ID_RE.match(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    _ctx, _username, _project_name, project_dir, _output_dir = await _resolve_freezone_project(
        project,
        user,
        required_role="editor",
        require_home_node=False,
    )
    try:
        deleted = delete_generation_history_record(
            project_dir=project_dir,
            canvas_id=canvas_id,
            node_id=node_id,
            record_id=record_id,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not deleted:
        raise HTTPException(404, "generation history record not found")
    return {"ok": True, "data": {"deleted": True}}


@router.get(
    "/projects/{project}/freezone/canvases/{canvas_id}/generation-history",
    tags=[TAG_FREEZONE_CANVAS],
)
async def get_canvas_generation_history(
    project: str,
    canvas_id: str,
    limit: int = Query(500, ge=1, le=2000),
    user: dict = Depends(get_api_user),
):
    """Return every node's recorded generation attempts for a whole canvas.

    Aggregates across all nodes (newest first), including nodes that were deleted
    from the canvas — their history files persist, so their past attempts stay
    recoverable in the history browser.
    """
    if not CANVAS_ID_RE.match(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(
            project,
            user,
            required_role="viewer",
            require_home_node=False,
        )
    )
    try:
        records = read_canvas_generation_history(
            project_dir=project_dir,
            canvas_id=canvas_id,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    records = [
        sanitize_project_local_paths_in_memory(
            migrate_canvas_static_urls_in_memory(
                record,
                project_id=ctx.project_id,
                owner_username=ctx.owner_username,
                project_name=ctx.project_name,
                project_dir=project_dir,
            )
            or record,
            project_id=ctx.project_id,
            project_dir=project_dir,
        )
        or record
        for record in records
    ]
    return {"ok": True, "data": {"records": records}}


def _canvas_payload_builder(
    body: CanvasPayload, *, project: str, canvas_id: str, user: dict, ctx: ProjectContext,
    server_metadata: dict | None = None,
) -> Callable[[dict | None], dict]:
    def build_payload(existing: dict | None) -> dict:
        prepared = _prepare_canvas_payload_for_write(
            project_id=project,
            canvas_id=canvas_id,
            body=body,
            existing=existing,
            user=user,
            server_metadata=server_metadata,
        )
        _stamp_canvas_mainline_context_project_id(prepared, project)
        # 静态资源按 URL 里的项目 id 独立鉴权:画布存下别的项目的媒体地址,源项目成员
        # 看着一切正常,换个同样合法的本项目成员打开就是整片 403(SuperTale#192)。
        # 只拦本次新引入的,库里已有的历史脏引用照常放行——否则一个脏节点就能把整张
        # 老画布永久锁死,而那些画布正是本守卫要解决的问题的受害者。
        reject_new_foreign_media_refs(prepared, existing=existing, project_id=ctx.project_id)
        return prepared

    return build_payload


async def _after_canvas_save(
    body: CanvasPayload,
    saved_canvas: canvas_store.CanvasSaveResult,
    *,
    project: str,
    canvas_id: str,
    canvas_project_dir: Path,
    user: dict,
) -> None:
    payload = saved_canvas.payload
    try:
        await asyncio.to_thread(
            reconcile_workflow_runs_with_canvas_nodes,
            project_dir=canvas_project_dir,
            canvas_id=canvas_id,
            existing_node_ids={
                str(node.get("id") or "")
                for node in payload.get("nodes") or []
                if isinstance(node, dict) and str(node.get("id") or "")
            },
        )
    except CanvasLockBusy as exc:
        _raise_canvas_store_http(exc)
    if not saved_canvas.idempotent:
        _append_canvas_event(
            project_dir=canvas_project_dir,
            project_id=project,
            canvas_id=canvas_id,
            event_type="canvas.saved",
            actor=_canvas_event_actor(user),
            payload={
                "revision": payload.get("revision"),
                "base_revision": body.base_revision,
                "node_count": len(payload.get("nodes") or []),
                "edge_count": len(payload.get("edges") or []),
                "client_save_id": body.client_save_id,
                "save_source": body.save_source,
                "backup_path": canvas_store.relative_project_path(
                    canvas_project_dir,
                    saved_canvas.backup_path,
                ),
            },
        )


def _raise_canvas_media_scope_http(exc: CanvasMediaScopeError, project_id: str) -> None:
    # 前端据此调 assets/copy 把素材拷进本项目,改写节点后重试保存(自愈)。
    raise HTTPException(
        422,
        {
            "code": "canvas_media_scope_mismatch",
            "project_id": project_id,
            "refs": [ref.as_dict() for ref in exc.refs],
        },
    ) from exc


@router.post(
    "/projects/{project}/freezone/canvases/{canvas_id}/agent-commands",
    tags=[TAG_FREEZONE_CANVAS],
)
async def agent_canvas_commands(
    project: str,
    canvas_id: str,
    body: AgentCanvasCommandsRequest,
    user: dict = Depends(require_project_scope("projects:write")),
):
    if not is_writable_canvas_id(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user, require_home_node=False)
    )
    if agent_canvas_executor() != "server":
        raise HTTPException(409, {"code": "agent_canvas_executor_browser"})
    try:
        kinds = canvas_confirmations.confirmation_kinds([
            command for envelope in body.envelopes for command in envelope.get("commands", [])
        ])
    except (ValueError, KeyError, TypeError):
        # Preserve the core validator's existing response for malformed commands.
        kinds = []
    if kinds:
        count_canvas_metric("agent_canvas_write.confirmation_required")
        logger.info(
            "agent_canvas_write project=%s canvas=%s result=confirmation_required kinds=%s",
            project, canvas_id, ",".join(kinds),
        )
        raise HTTPException(409, {"code": "canvas_confirmation_required", "kinds": kinds})
    canvas_project_dir = _canvas_state_project_dir(ctx, project_dir)
    data = await execute_agent_canvas_envelopes(
        project=project, canvas_id=canvas_id, user=user, ctx=ctx,
        canvas_project_dir=canvas_project_dir, envelopes=body.envelopes, locale=body.locale,
    )
    return {"ok": True, "data": {**data, **_canvas_url_field(project, canvas_id)}}


async def execute_agent_canvas_envelopes(
    *, project: str, canvas_id: str, user: dict, ctx: ProjectContext,
    canvas_project_dir: Path, envelopes: list[dict], locale: str | None,
    user_confirmed: bool = False,
) -> dict:
    image, video = await asyncio.gather(
        _freezone_image_models_data(ctx.requester_user_id),
        _freezone_video_models_data(ctx.requester_user_id),
    )
    locale = locale or await asyncio.to_thread(recorded_ui_locale, canvas_project_dir) or "zh"
    try:
        data = await dispatch_agent_canvas(
            project=project, canvas_id=canvas_id, project_dir=canvas_project_dir,
            envelopes=envelopes,
            user_confirmed=user_confirmed,
            env={"locale": locale, "catalogs": {"image": image, "video": video}},
            build_payload=partial(
                _canvas_payload_builder, project=project, canvas_id=canvas_id, user=user, ctx=ctx,
            ),
            after_save=partial(
                _after_canvas_save, project=project, canvas_id=canvas_id,
                canvas_project_dir=canvas_project_dir, user=user,
            ),
        )
    except CanvasCoreError as exc:
        if exc.code == "invalid_request":
            raise HTTPException(422, {
                "code": "invalid_agent_canvas_request", "message": str(exc),
            }) from exc
        raise HTTPException(503, {"code": exc.code}) from exc
    except CanvasNotFoundError as exc:
        raise HTTPException(404, {"code": exc.code, "canvas_id": exc.canvas_id}) from exc
    except CanvasInlineMediaError as exc:
        raise HTTPException(422, {"code": exc.code, "fields": exc.fields}) from exc
    except CanvasMediaScopeError as exc:
        _raise_canvas_media_scope_http(exc, ctx.project_id)
    except (canvas_store.CanvasStoreError, CanvasLockBusy) as exc:
        _raise_canvas_store_http(exc)
    if data.get("status") == "applied":
        commands = [
            command
            for envelope in envelopes
            if isinstance(envelope.get("commands"), list)
            for command in envelope["commands"]
        ]
        identity = workflow_draft_identity(commands)
        if identity is not None:
            await record_workflow_draft_delivery(
                project_ctx=ctx,
                canvas_id=canvas_id,
                identity=identity,
                delivered=canvas_receipt_delivered(data["receipt"]),
            )
    return data


_confirmation_now = time.time


def _log_canvas_confirmation_decision(record: dict, result: str, via: str, now: float) -> None:
    count_canvas_metric(f"canvas_confirmation.{result}")
    logger.info(
        "canvas_confirmation result=%s id=%s via=%s kinds=%s wait_ms=%d",
        result, record["id"], via, ",".join(record["kinds"]),
        int((now - record["created_at"]) * 1000),
    )


@router.post(
    "/projects/{project}/freezone/canvases/{canvas_id}/confirmations",
    tags=[TAG_FREEZONE_CANVAS],
)
async def create_canvas_confirmation(
    project: str,
    canvas_id: str,
    body: CanvasConfirmationRequest,
    user: dict = Depends(require_project_scope("projects:write")),
):
    from contextlib import AsyncExitStack

    from novelvideo.api.freezone_confirmation_price import (
        check_generation_inputs,
        confirmation_price,
        confirmation_quote_digest,
    )
    from novelvideo.api.freezone_server_workflow_start import (
        canvas_open_required_detail,
        check_node_actions_available,
        check_server_workflow,
        created_node_mapping,
        is_run_command,
        rewrite_run_commands,
    )

    if not is_writable_canvas_id(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    ctx, _username, project_name, project_dir, _output_dir = await _resolve_freezone_project(
        project, user, require_home_node=False,
    )
    state_dir = _canvas_state_project_dir(ctx, project_dir)
    now = _confirmation_now()
    external_turnless = is_external_agent_key_session(user) and body.turn_id is None
    executor = agent_canvas_executor()
    record = None
    planning, generation_requests = {}, {}
    reused_commands = None
    try:
        commands_in = body.commands
        fill_sources = {}
        if body.fill_standard_tiers and not external_turnless:
            raise HTTPException(422, {
                "code": "generation_parameters_required",
                "message": "Only external agent key sessions without a chat turn get the "
                "platform standard tier; ask the user for these settings.",
                "missing_parameters": canvas_confirmations.fill_standard_tiers(
                    body.commands, body.fill_standard_tiers, image_catalog=[], video_catalog=[],
                )[2],
            })
        if external_turnless and body.fill_standard_tiers:
            image_catalog, video_catalog = await asyncio.gather(
                _freezone_image_models_data(ctx.requester_user_id),
                _freezone_video_models_data(ctx.requester_user_id),
            )
            commands_in, fill_sources, unresolved = canvas_confirmations.fill_standard_tiers(
                body.commands, body.fill_standard_tiers,
                image_catalog=image_catalog if isinstance(image_catalog, list) else [],
                video_catalog=video_catalog if isinstance(video_catalog, list) else [],
            )
            if unresolved:
                raise HTTPException(422, {
                    "code": "generation_parameters_required",
                    "message": "The platform has no standard tier for these settings of the "
                    "selected model; ask the user for them.",
                    "missing_parameters": unresolved,
                })
        sources = (
            canvas_confirmations.generation_sources(body.commands) if external_turnless else None
        )
        if sources is not None:
            for node_id, values in fill_sources.items():
                sources.setdefault(node_id, {}).update(values)
        structural_types = {
            "create_node", "add_next_node", "create_edge", "delete_edges", "update_node_data",
            "move_nodes", "layout_nodes", "group_nodes", "select_nodes",
        }
        structural = [
            command for command in commands_in if command.get("type") in structural_types
        ]
        run_commands = [command for command in commands_in if is_run_command(command)]
        split = (
            executor == "server" and external_turnless
            and canvas_confirmations.confirmation_kinds(commands_in) == ["paid_generation"]
            and workflow_draft_identity(commands_in) is None
            and bool(structural) and bool(run_commands)
            and len(structural) + len(run_commands) == len(commands_in)
        )
        async with AsyncExitStack() as stack:
            if split:
                source_hash = canvas_confirmations.command_hash(project, canvas_id, body.commands)
                directory = await asyncio.to_thread(
                    canvas_confirmations.confirmations_dir, str(user["username"]),
                    body.agent_id, state_dir,
                )
                await stack.enter_async_context(
                    canvas_confirmations.split_lock(directory, source_hash)
                )
                record = await asyncio.to_thread(
                    canvas_confirmations.find_pre_applied, directory, project_id=project,
                    canvas_id=canvas_id, source_command_hash=source_hash, now=now,
                )
                if record is not None:
                    canvas = await asyncio.to_thread(canvas_store.read_canvas, state_dir, canvas_id)
                    node_ids = {node["id"] for node in (canvas or {}).get("nodes", [])}
                    if any(target["node_id"] not in node_ids for target in record["targets"]):
                        record = None
            if record is not None:
                reused_commands = record["commands"]
            pre_applied = None
            planned_workflow_node_ids = None
            commands = commands_in
            if split and record is None:
                canvas = await asyncio.to_thread(canvas_store.read_canvas, state_dir, canvas_id)
                marker = await asyncio.to_thread(
                    canvas_confirmations.find_reusable_split, directory, project_id=project,
                    canvas_id=canvas_id, source_command_hash=source_hash,
                    canvas=canvas or {}, now=now,
                )
                if marker is not None:
                    commands = marker["commands"]
                    pre_applied = {"source_command_hash": source_hash, "written": marker["written"]}
                    if sources is not None:
                        mapping = {
                            node["client_id"]: node["node_id"]
                            for node in marker["written"]["nodes"]
                            if node.get("client_id")
                        }
                        sources = {mapping.get(key, key): value for key, value in sources.items()}
            if record is None and executor == "server":
                check = await check_server_workflow(
                    ctx=ctx, state_dir=state_dir, canvas_id=canvas_id, commands=commands,
                    planning_result=planning,
                )
                planned_workflow_node_ids = check.get("workflow_node_ids")
                if check["status"] == "invalid":
                    raise HTTPException(409, {
                        "code": "workflow_plan_invalid", "message": check["message"],
                    })
                if check["status"] == "blocked" and not await asyncio.to_thread(
                    canvas_browser_open, state_dir, canvas_id, now=now,
                ):
                    raise HTTPException(409, canvas_open_required_detail(check))
                if check["status"] == "runnable":
                    generation_requests = await check_generation_inputs(
                        ctx, canvas_id, planning, check.get("refused", []),
                    )
                if split and pre_applied is None and check["status"] == "runnable":
                    envelope = {
                        "schema_version": "canvas_chat_commands.v1", "project_id": project,
                        "canvas_id": canvas_id, "commands": structural, "agent_id": body.agent_id,
                    }
                    data = await execute_agent_canvas_envelopes(
                        project=project, canvas_id=canvas_id, user=user, ctx=ctx,
                        canvas_project_dir=state_dir, envelopes=[envelope], locale=None,
                    )
                    if data["status"] != "applied":
                        raise HTTPException(422, {
                            "code": "invalid_agent_canvas_request",
                            "message": "; ".join(data["receipt"].get("errors", []))
                            or "Canvas structural commands were not applied.",
                        })
                    mapping = created_node_mapping(data["receipt"], structural)
                    planning["client_ids"] = {
                        preview_id: mapping.get(client_id, client_id)
                        for preview_id, client_id in planning.get("client_ids", {}).items()
                    }
                    if planned_workflow_node_ids is not None:
                        planned_workflow_node_ids = [
                            mapping.get(node_id, node_id) for node_id in planned_workflow_node_ids
                        ]
                    if sources is not None:
                        sources = {mapping.get(key, key): value for key, value in sources.items()}
                    commands = rewrite_run_commands(run_commands, mapping)
                    created = {
                        result["commandIndex"]: result["createdNodeId"]
                        for result in data["receipt"].get("command_results", [])
                        if result.get("type") in {"create_node", "add_next_node"}
                        and result.get("createdNodeId")
                    }
                    written = {
                        "revision": data["revision"],
                        "nodes": [{
                            "client_id": command.get("client_id"),
                            "node_id": created[index],
                            "node_type": command.get("node_type") or "",
                            "title": canvas_confirmations.node_title(command.get("data") or {}),
                        } for index, command in enumerate(structural) if index in created],
                        "created_node_ids": data["changes"]["created_node_ids"],
                        "created_edge_ids": data["changes"]["created_edge_ids"],
                    }
                    pre_applied = {"source_command_hash": source_hash, "written": written}
                    canvas = await asyncio.to_thread(canvas_store.read_canvas, state_dir, canvas_id)
                    await asyncio.to_thread(
                        canvas_confirmations.save_split, directory, project_id=project,
                        canvas_id=canvas_id, source_command_hash=source_hash,
                        written=written, commands=commands, canvas=canvas or {}, now=now,
                    )
            if record is None and executor != "server":
                planned_workflow_node_ids = await check_node_actions_available(
                    ctx=ctx, state_dir=state_dir, canvas_id=canvas_id, commands=commands,
                    planning_result=planning,
                )
            if record is None:
                record = await asyncio.to_thread(
                    canvas_confirmations.request_confirmation,
                    username=str(user["username"]), agent_id=body.agent_id, project_id=project,
                    canvas_id=canvas_id, project_state_dir=state_dir, turn_id=body.turn_id,
                    commands=commands, now=now,
                    planned_workflow_node_ids=planned_workflow_node_ids,
                    **({"generation_sources": sources} if sources is not None else {}),
                    **({"pre_applied": pre_applied} if pre_applied is not None else {}),
                )
                count_canvas_metric("canvas_confirmation.created")
                logger.info(
                    "canvas_confirmation result=created id=%s kinds=%s turn=%s",
                    record["id"], ",".join(record["kinds"]), record["turn_id"],
                )
    except TimeoutError as exc:
        if not split:
            raise
        raise HTTPException(503, {
            "code": "canvas_confirmation_timeout",
            "message": "Canvas confirmation timed out; retry the request",
        }) from exc
    except CanvasCoreError as exc:
        if exc.code == "invalid_request":
            raise HTTPException(422, {
                "code": "invalid_agent_canvas_request", "message": str(exc),
            }) from exc
        raise HTTPException(503, {"code": exc.code}) from exc
    except ValueError as exc:
        raise HTTPException(422, {
            "code": "invalid_agent_canvas_request", "message": str(exc),
        }) from exc
    except canvas_confirmations.CanvasConfirmationError as exc:
        if exc.code == "not_needed":
            raise HTTPException(422, {"code": "canvas_confirmation_not_needed"}) from exc
        raise HTTPException(409, {"code": exc.code, "message": str(exc)}) from exc
    browser_open = await asyncio.to_thread(canvas_browser_open, state_dir, canvas_id, now=now)
    data = {
        "project_name": project_name,
        "confirmation_id": record["id"], "kinds": record["kinds"], "targets": record["targets"],
        "expires_at": record["expires_at"], "browser_open": browser_open,
        **_canvas_url_field(project, canvas_id),
    }
    if "pre_applied" in record:
        data["written"] = record["pre_applied"]["written"]
    if external_turnless:
        canvas = await asyncio.to_thread(canvas_store.read_canvas, state_dir, canvas_id)
        data["generation_settings"] = canvas_confirmations.generation_settings(
            canvas or {}, record["commands"], record["targets"],
            sources=record.get("generation_sources", {}),
            created=record.get("pre_applied", {}).get("written", {}).get("created_node_ids", []),
        )
    if "paid_generation" in record["kinds"]:
        try:
            data["price"] = await confirmation_price(
                ctx=ctx, state_dir=state_dir, canvas_id=canvas_id, planning=planning,
                requests=generation_requests, reused_commands=reused_commands,
            )
        except Exception as exc:
            logger.warning("Confirmation price plan unavailable: %s", type(exc).__name__)
            data["price"] = {"status": "unknown", "reason": "plan_unavailable", "items": []}
        quote_digest = None
        try:
            # Confirming compares the canvas against this digest of what the card showed.
            quote_digest = await confirmation_quote_digest(
                ctx=ctx, state_dir=state_dir, canvas_id=canvas_id,
                commands=record["commands"], price=data["price"],
            )
        except Exception as exc:
            logger.warning("Confirmation quote digest unavailable: %s", type(exc).__name__)
        try:
            directory = await asyncio.to_thread(
                canvas_confirmations.confirmations_dir, str(user["username"]),
                body.agent_id, state_dir,
            )
            await asyncio.to_thread(
                canvas_confirmations.save_price, directory, record["id"], data["price"],
                quote_digest,
            )
        except Exception as exc:
            logger.warning("Confirmation price persistence failed: %s", type(exc).__name__)
    return {"ok": True, "data": data}


@router.get(
    "/projects/{project}/freezone/canvases/{canvas_id}/confirmations",
    tags=[TAG_FREEZONE_CANVAS],
)
async def list_canvas_confirmations(
    project: str,
    canvas_id: str,
    agent_ids: list[str] = Query(default=["main"]),
    user: dict = Depends(require_project_scope("projects:read")),
):
    from novelvideo.api.routes.chat import append_canvas_confirmation_notice

    if not CANVAS_ID_RE.match(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    agent_ids = list(dict.fromkeys(agent_ids))
    if len(agent_ids) > 50:
        raise HTTPException(422, "At most 50 distinct agent_ids are allowed")
    ctx, _username, _project_name, project_dir, _output_dir = await _resolve_freezone_project(
        project, user, required_role="viewer", require_home_node=False,
    )
    state_dir = _canvas_state_project_dir(ctx, project_dir)
    now = _confirmation_now()
    pending = []
    for agent_id in agent_ids:
        directory = await asyncio.to_thread(
            canvas_confirmations.confirmations_dir, str(user["username"]), agent_id, state_dir,
        )
        expired = await asyncio.to_thread(canvas_confirmations.expire_due, directory, now=now)
        for record in expired:
            if record["project_id"] == project:
                await release_unapplied_workflow_draft(
                    project_dir=state_dir,
                    canvas_id=record["canvas_id"],
                    identity=workflow_draft_identity(record["commands"]),
                )
            if (
                record["turn_id"] is not None and record["project_id"] == project
                and record["canvas_id"] == canvas_id
            ):
                await append_canvas_confirmation_notice(user, record, "expired")
                _log_canvas_confirmation_decision(record, "expired", "poll", now)
        pending.extend(await asyncio.to_thread(
            canvas_confirmations.list_pending, directory,
            project_id=project, canvas_id=canvas_id, now=now,
        ))
    fields = (
        "id", "agent_id", "turn_id", "kinds", "targets", "command_hash", "created_at", "expires_at",
    )
    return {"ok": True, "data": {"confirmations": [
        {
            **{field: record[field] for field in fields},
            **({"price": record["price"]} if "price" in record else {}),
        }
        for record in sorted(pending, key=lambda item: item["created_at"])
    ]}}


@router.post(
    "/projects/{project}/freezone/canvases/{canvas_id}/confirmations/{confirmation_id}/decision",
    tags=[TAG_FREEZONE_CANVAS],
)
async def decide_canvas_confirmation(
    project: str,
    canvas_id: str,
    confirmation_id: str,
    body: CanvasConfirmationDecisionRequest,
    user: dict = Depends(require_project_scope("projects:write")),
):
    from datetime import datetime, timezone

    from novelvideo.api.freezone_server_workflow_start import (
        canvas_open_required_detail,
        check_server_workflow,
        created_node_mapping,
        is_run_command,
        rewrite_run_commands,
        start_server_workflow_run,
    )
    from novelvideo.api.routes.chat import append_canvas_confirmation_notice
    from novelvideo.freezone.workflow_runs import active_workflow_run

    now = _confirmation_now()
    record = {"id": confirmation_id, "kinds": [], "created_at": now}

    def reject(status: int, code: str, **detail) -> HTTPException:
        _log_canvas_confirmation_decision(record, code, body.via, now)
        messages = {
            "invalid_canvas_id": "画布 ID 无效，未执行。",
            "card_requires_browser": "确认卡片只能由浏览器里的用户点击，未执行。",
            "conversation_requires_agent": "对话确认只能由 Agent 调用，未执行。",
            "not_found": "找不到这条确认记录，未执行。",
            "canvas_deleted": "画布已删除或重建，确认已作废，未执行。",
            "targets_changed": (
                f"目标节点已删除或已变化（{', '.join(detail.get('node_ids', []))}），"
                "确认已作废，未执行。"
            ),
            "quote_changed": (
                "这条确认没有保存展示时的内容和价格记录，无法核对是否已变化，确认已作废，未执行；"
                "请重新发起确认以查看最新内容和价格。"
                if detail.get("changed") == ["unverified"] else
                "确认卡片展示之后，节点内容或价格已发生变化，确认已作废，未执行；"
                "请重新发起确认以查看最新内容和价格。"
            ),
        }
        detail.setdefault("message", messages.get(code, "画布确认未通过，未执行。"))
        return HTTPException(status, {"code": code, **detail})

    if not is_writable_canvas_id(canvas_id):
        raise reject(400, "invalid_canvas_id")
    is_agent = user.get("credential_kind") in {"agent_session", "local_trusted_agent"}
    if body.via == "card" and is_agent:
        raise reject(403, "card_requires_browser")
    if body.via == "conversation" and not is_agent:
        raise reject(403, "conversation_requires_agent")
    ctx, _username, _project_name, project_dir, _output_dir = await _resolve_freezone_project(
        project, user, require_home_node=False,
    )
    state_dir = _canvas_state_project_dir(ctx, project_dir)
    directory = await asyncio.to_thread(
        canvas_confirmations.confirmations_dir, str(user["username"]), body.agent_id, state_dir,
    )
    stored = await asyncio.to_thread(
        canvas_confirmations.read_confirmation, directory, confirmation_id,
    )
    if stored is None or stored["project_id"] != project or stored["canvas_id"] != canvas_id:
        raise reject(404, "not_found")
    record = stored
    if body.decision == "confirmed" and (
        (record["status"] == "voided"
         and (record.get("outcome") or {}).get("reason") == "canvas_deleted")
        or (record["status"] == "pending" and "canvas_deletions" in record
            and record["canvas_deletions"] != await asyncio.to_thread(
                canvas_store.canvas_deletion_count, state_dir, canvas_id,
            ))
    ):
        # The card was recorded for a canvas that has since been deleted.
        if record["status"] == "pending":
            record = await asyncio.to_thread(
                canvas_confirmations.void_confirmation, directory, confirmation_id,
                reason="canvas_deleted", now=now,
            )
            await release_unapplied_workflow_draft(
                project_dir=state_dir, canvas_id=canvas_id,
                identity=workflow_draft_identity(record["commands"]),
            )
        raise reject(409, "canvas_deleted")
    executor = agent_canvas_executor()
    needs_browser = executor != "server" or any(
        command["type"] in {
            "html_artifact", "run_node_action", "run_workflow", "open_mainline_projection",
        }
        for command in record["commands"]
    )
    check = {"status": "none"}
    current = datetime.fromtimestamp(now, timezone.utc)
    if body.decision == "confirmed" and executor == "server" and record["status"] == "pending":
        try:
            check = await check_server_workflow(
                ctx=ctx, state_dir=state_dir, canvas_id=canvas_id, commands=record["commands"],
            )
        except CanvasCoreError as exc:
            if exc.code == "invalid_request":
                raise reject(422, "invalid_agent_canvas_request", message=str(exc)) from exc
            raise HTTPException(503, {"code": exc.code}) from exc
        if check["status"] == "invalid":
            raise reject(409, "workflow_plan_invalid", message=check["message"])
        if check["status"] == "blocked":
            if not await asyncio.to_thread(canvas_browser_open, state_dir, canvas_id, now=now):
                detail = canvas_open_required_detail(check)
                raise reject(409, **detail)
        if check["status"] == "runnable" and not (
            check["refused"] and await asyncio.to_thread(
                canvas_browser_open, state_dir, canvas_id, now=now,
            )
        ):
            active = await asyncio.to_thread(
                active_workflow_run, project_dir=state_dir, canvas_id=canvas_id, now=current,
            )
            if active is not None:
                raise reject(409, "workflow_already_running", run_id=active["run_id"],
                             message="画布上已有工作流在运行，未执行。")
            needs_browser = False
    if body.decision == "confirmed" and needs_browser and (
        executor != "server" or record["status"] == "pending"
    ):
        if not await asyncio.to_thread(canvas_browser_open, state_dir, canvas_id, now=now):
            raise reject(409, "canvas_browser_required", message="需要打开画布才能运行")
    try:
        record = await asyncio.to_thread(
            canvas_confirmations.claim, directory, confirmation_id,
            decision=body.decision, via=body.via, username=str(user["username"]),
            agent_id=body.agent_id, turn_id=body.turn_id, command_hash=body.command_hash, now=now,
        )
    except canvas_confirmations.CanvasConfirmationError as exc:
        if exc.code == "expired" and exc.record is not None:
            await release_unapplied_workflow_draft(
                project_dir=state_dir, canvas_id=canvas_id,
                identity=workflow_draft_identity(exc.record["commands"]),
            )
            await append_canvas_confirmation_notice(user, exc.record, "expired")
        raise reject(404 if exc.code == "not_found" else 409, exc.code, message=str(exc)) from exc
    _log_canvas_confirmation_decision(record, body.decision, body.via, now)
    if body.decision == "refused":
        await release_unapplied_workflow_draft(
            project_dir=state_dir, canvas_id=canvas_id,
            identity=workflow_draft_identity(record["commands"]),
        )
        if body.via == "card":
            await append_canvas_confirmation_notice(user, record, "refused")
        return {"ok": True, "data": {
            "confirmation_id": confirmation_id, "status": "refused", "applied": False,
        }}
    canvas = await asyncio.to_thread(canvas_store.read_canvas, state_dir, canvas_id)
    changed = canvas_confirmations.changed_targets(canvas or {}, record)
    if changed:
        record = await asyncio.to_thread(
            canvas_confirmations.void_confirmation, directory, confirmation_id,
            reason="targets_changed", now=now,
        )
        await release_unapplied_workflow_draft(
            project_dir=state_dir, canvas_id=canvas_id,
            identity=workflow_draft_identity(record["commands"]),
        )
        _log_canvas_confirmation_decision(record, "voided", body.via, now)
        if body.via == "card":
            await append_canvas_confirmation_notice(user, record, "voided", ",".join(changed))
        raise reject(409, "targets_changed", node_ids=changed)
    if "paid_generation" in record["kinds"]:
        from novelvideo.api.freezone_confirmation_price import confirmation_quote_changes

        # The card priced the canvas as it was; an edit since then is not what was confirmed.
        quote_changed = await confirmation_quote_changes(
            ctx=ctx, state_dir=state_dir, canvas_id=canvas_id, record=record,
        )
        if quote_changed:
            record = await asyncio.to_thread(
                canvas_confirmations.void_confirmation, directory, confirmation_id,
                reason="quote_changed", now=now,
            )
            await release_unapplied_workflow_draft(
                project_dir=state_dir, canvas_id=canvas_id,
                identity=workflow_draft_identity(record["commands"]),
            )
            _log_canvas_confirmation_decision(record, "voided", body.via, now)
            if body.via == "card":
                await append_canvas_confirmation_notice(
                    user, record, "quote_changed", ",".join(quote_changed),
                )
            raise reject(409, "quote_changed", changed=quote_changed)
    edit_commands = [command for command in record["commands"] if not is_run_command(command)]
    mixed = check["status"] == "runnable" and not needs_browser and bool(edit_commands)
    data = None

    async def finish_edits(run_detail: dict | None = None) -> dict:
        outcome = {"status": data["status"], "revision": data["revision"]}
        response = {"confirmation_id": confirmation_id, "status": "executed", "result": data}
        detail = data["status"]
        if run_detail is not None:
            outcome["run"] = run_detail
            response["run"] = run_detail
            detail = f"{data['status']}; workflow run not started ({run_detail['code']})"
        await asyncio.to_thread(
            canvas_confirmations.finish_confirmation, directory, confirmation_id,
            outcome=outcome, now=now,
        )
        _log_canvas_confirmation_decision(record, "executed", body.via, now)
        if body.via == "card":
            await append_canvas_confirmation_notice(user, record, "executed", detail)
        return {"ok": True, "data": {**response, **_canvas_url_field(project, canvas_id)}}

    envelope = {
        "schema_version": "canvas_chat_commands.v1", "project_id": project,
        "canvas_id": canvas_id, "commands": record["commands"], "agent_id": record["agent_id"],
    }
    if record["turn_id"] is not None:
        envelope["turn_id"] = record["turn_id"]
    if mixed:
        envelope["commands"] = edit_commands
    if not needs_browser and (mixed or check["status"] != "runnable"):
        try:
            data = await execute_agent_canvas_envelopes(
                project=project, canvas_id=canvas_id, user=user, ctx=ctx,
                canvas_project_dir=state_dir, envelopes=[envelope], locale=None,
                user_confirmed=True,
            )
        except Exception as exc:
            code = (
                exc.detail.get("code") or "execution_failed"
                if isinstance(exc, HTTPException) and isinstance(exc.detail, dict)
                else "execution_failed"
            )
            await asyncio.to_thread(
                canvas_confirmations.void_confirmation, directory, confirmation_id,
                reason="execution_failed", now=now,
            )
            await release_unapplied_workflow_draft(
                project_dir=state_dir, canvas_id=canvas_id,
                identity=workflow_draft_identity(record["commands"]),
            )
            _log_canvas_confirmation_decision(record, "voided", body.via, now)
            _log_canvas_confirmation_decision(record, code, body.via, now)
            if body.via == "card":
                await append_canvas_confirmation_notice(user, record, "failed", code)
            raise
        if not mixed or data["status"] != "applied":
            if data["status"] != "applied":
                await release_unapplied_workflow_draft(
                    project_dir=state_dir, canvas_id=canvas_id,
                    identity=workflow_draft_identity(record["commands"]),
                )
            return await finish_edits()
        commands = rewrite_run_commands(
            [command for command in record["commands"] if is_run_command(command)],
            created_node_mapping(data["receipt"], edit_commands),
        )
        try:
            check = await check_server_workflow(
                ctx=ctx, state_dir=state_dir, canvas_id=canvas_id, commands=commands,
            )
        except CanvasCoreError as exc:
            return await finish_edits({
                "status": "not_started",
                "code": "workflow_plan_invalid" if exc.code == "invalid_request" else exc.code,
                "message": str(exc),
            })
        if check["status"] == "invalid":
            return await finish_edits({
                "status": "not_started", "code": "workflow_plan_invalid",
                "message": check["message"],
            })
        if check["status"] == "blocked":
            return await finish_edits({"status": "not_started", **canvas_open_required_detail(check)})
    if check["status"] == "runnable" and not needs_browser:
        plan = check["plan"]
        if not plan["actions"]:
            if mixed:
                return await finish_edits({
                    "status": "not_started", "code": "already_completed",
                    "message": "Every target already has a current result.",
                })
            await asyncio.to_thread(
                canvas_confirmations.finish_confirmation, directory, confirmation_id,
                outcome={"status": "already_completed"}, now=now,
            )
            if body.via == "card":
                await append_canvas_confirmation_notice(user, record, "already_completed")
            return {"ok": True, "data": {
                "confirmation_id": confirmation_id, "status": "already_completed",
            }}
        try:
            run = await start_server_workflow_run(
                ctx=ctx, state_dir=state_dir, canvas_id=canvas_id, plan=plan,
                confirmation=record, actor_id=_canvas_actor_id(user), now=current,
                refused=check["refused"],
            )
        except WorkflowRunLeaseConflict as exc:
            if mixed:
                return await finish_edits({
                    "status": "not_started", "code": "workflow_already_running",
                    "message": "Another workflow is already running on this canvas.",
                })
            await asyncio.to_thread(
                canvas_confirmations.void_confirmation, directory, confirmation_id,
                reason="workflow_already_running", now=now,
            )
            active = await asyncio.to_thread(
                active_workflow_run, project_dir=state_dir, canvas_id=canvas_id, now=current,
            )
            raise reject(409, "workflow_already_running",
                         **({"run_id": active["run_id"]} if active else {}),
                         message="画布上已有工作流在运行，未执行。") from exc
        except Exception as exc:
            runs = await asyncio.to_thread(
                list_workflow_runs, project_dir=state_dir, canvas_id=canvas_id,
            )
            if not any(
                run["status"] == "failed"
                and run["metadata"].get("confirmation", {}).get("id") == confirmation_id
                for run in runs
            ):
                raise
            if mixed:
                return await finish_edits({
                    "status": "not_started", "code": "admission_failed", "message": str(exc),
                })
            await asyncio.to_thread(
                canvas_confirmations.void_confirmation, directory, confirmation_id,
                reason="admission_failed", now=now,
            )
            raise reject(409, "admission_failed", message=str(exc)) from exc
        run_id = run["run_id"]
        await asyncio.to_thread(
            canvas_confirmations.finish_confirmation, directory, confirmation_id,
            outcome={"status": "running", "run_id": run_id}, now=now,
        )
        if body.via == "card":
            await append_canvas_confirmation_notice(user, record, "running", run_id)
        _log_canvas_confirmation_decision(record, "server_run", body.via, now)
        return {"ok": True, "data": {
            "confirmation_id": confirmation_id, "status": "running", "run_id": run_id,
            **_canvas_url_field(project, canvas_id),
            **({"result": data} if mixed else {}),
            "actions": [{key: action[key] for key in ("node_id", "action", "label")}
                        for action in plan["actions"]],
            "refused": [{**item, "code": "canvas_open_required"} for item in check["refused"]],
        }}
    key = canvas_command_idempotency_key(
        project_id=project, canvas_id=canvas_id,
        commands=[{"canvas_confirmation": confirmation_id}],
    )
    await asyncio.to_thread(
        put_pending_canvas_command, key=key, project_id=project, canvas_id=canvas_id,
        commands=record["commands"],
        envelope={**envelope, "external_mcp_command": True, "confirmation_id": confirmation_id},
        bridge_dir=directory.parent,
    )
    _log_canvas_confirmation_decision(record, "submitted", body.via, now)
    return {"ok": True, "data": {
        "confirmation_id": confirmation_id, "status": "submitted", "bridge_key": key,
        **_canvas_url_field(project, canvas_id),
    }}


async def _agent_canvas_host_value(handler, *args, **kwargs):
    try:
        return (await handler(*args, **kwargs))["data"]
    except HTTPException as exc:
        return {"error": {"message": str(exc.detail)}}


@router.get(
    "/projects/{project}/freezone/canvases/{canvas_id}/presence",
    tags=[TAG_FREEZONE_CANVAS],
)
async def get_canvas_presence(
    project: str,
    canvas_id: str,
    user: dict = Depends(require_project_scope("projects:read")),
):
    if not CANVAS_ID_RE.match(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    ctx, _username, _project_name, project_dir, _output_dir = await _resolve_freezone_project(
        project, user, required_role="viewer", require_home_node=False,
    )
    state_dir = _canvas_state_project_dir(ctx, project_dir)
    browser_open = await asyncio.to_thread(canvas_browser_open, state_dir, canvas_id)
    return {"ok": True, "data": {"browser_open": browser_open}}


@router.post(
    "/projects/{project}/freezone/canvases/{canvas_id}/agent-context",
    tags=[TAG_FREEZONE_CANVAS],
)
async def agent_canvas_context(
    project: str,
    canvas_id: str,
    body: AgentCanvasContextRequest,
    user: dict = Depends(require_project_scope("projects:write")),
):
    from novelvideo.api.routes import characters, html_artifacts

    if not CANVAS_ID_RE.match(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    ctx, username, project_name, project_dir, _output_dir = await _resolve_freezone_project(
        project, user, required_role="viewer", require_home_node=False,
    )
    if agent_canvas_executor() != "server":
        raise HTTPException(409, {"code": "agent_canvas_executor_browser"})
    try:
        canvas = await _read_canvas_payload(
            ctx=ctx, username=username, project_name=project_name, project_dir=project_dir,
            canvas_id=canvas_id, user=user,
        )
        locale = body.locale or await asyncio.to_thread(
            recorded_ui_locale, _canvas_state_project_dir(ctx, project_dir),
        ) or "zh"
        image, video = await asyncio.gather(
            _freezone_image_models_data(ctx.requester_user_id),
            _freezone_video_models_data(ctx.requester_user_id),
        )
        data = await answer_agent_canvas_context(
            project=project, canvas_id=canvas_id, canvas=canvas,
            envelopes=[{
                "schema_version": "canvas_context_request.v1", "canvas_id": canvas_id,
                "requests": body.requests,
            }],
            env={
                "locale": locale, "project": project, "canvasId": canvas_id,
                "username": user["username"], "selectedNodeIds": [],
                "catalogs": {"image": image, "video": video},
            },
            fetchers={
                "audio_references": lambda _: _agent_canvas_host_value(
                    freezone_audio_references, project, user=user,
                ),
                "project_assets": lambda _: _agent_canvas_host_value(
                    list_freezone_assets, project, user=user,
                ),
                "characters": lambda _: _agent_canvas_host_value(
                    characters.list_characters, project, summary=False, names=None, user=user,
                ),
                "html_artifact": lambda need: _agent_canvas_host_value(
                    html_artifacts.get, project, need["artifact_id"],
                    version=need.get("version"), user=user,
                ),
                "html_versions": lambda need: _agent_canvas_host_value(
                    html_artifacts.versions, project, need["artifact_id"], user=user,
                ),
            },
        )
    except CanvasCoreError as exc:
        if exc.code == "invalid_request":
            raise HTTPException(422, {
                "code": "invalid_agent_canvas_request", "message": str(exc),
            }) from exc
        raise HTTPException(503, {"code": exc.code}) from exc
    except (canvas_store.CanvasStoreError, CanvasLockBusy) as exc:
        _raise_canvas_store_http(exc)
    if body.include_image_urls:
        await _add_canvas_image_urls(data, project, user)
    link = _canvas_url_field(project, canvas_id) if body.include_canvas_url else {}
    return {"ok": True, "data": {**data, **link}}


@router.put(
    "/projects/{project}/freezone/canvases/{canvas_id}", tags=[TAG_FREEZONE_CANVAS]
)
async def put_canvas(
    project: str,
    canvas_id: str,
    body: CanvasPayload,
    user: dict = Depends(get_api_user),
):
    if not is_writable_canvas_id(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    if body.save_source in {"agent_confirmed", "workflow_result"}:
        raise HTTPException(422, {
            "code": "canvas_save_source_reserved", "save_source": body.save_source,
        })
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(
            project,
            user,
            require_home_node=False,
        )
    )
    canvas_project_dir = _canvas_state_project_dir(ctx, project_dir)
    inline_media = inline_media_fields(body.nodes)
    if inline_media:
        raise HTTPException(422, {"code": "canvas_inline_media", "fields": inline_media})

    build_payload = _canvas_payload_builder(
        project=project, canvas_id=canvas_id, body=body, user=user, ctx=ctx,
    )

    try:
        saved_canvas = await canvas_store.save_canvas_async(
            canvas_project_dir,
            canvas_id,
            base_revision=body.base_revision,
            build_payload=build_payload,
            client_save_id=body.client_save_id,
            request_hash=canvas_store.canvas_request_hash(
                body.model_dump(
                    exclude={"client_save_id"},
                    exclude_none=True,
                )
            ),
            save_source=body.save_source,
            allow_empty_overwrite=body.allow_empty_overwrite,
        )
    except CanvasMediaScopeError as exc:
        _raise_canvas_media_scope_http(exc, ctx.project_id)
    except (canvas_store.CanvasStoreError, CanvasLockBusy) as exc:
        if isinstance(exc, CanvasLockBusy) and body.save_source == "autosave":
            logger.warning("canvas_autosave_lock_busy project=%s canvas=%s", project, canvas_id)
            count_canvas_metric("canvas_autosave_lock_busy")
        _raise_canvas_store_http(exc)
    await _after_canvas_save(
        project=project, canvas_id=canvas_id, canvas_project_dir=canvas_project_dir,
        body=body, user=user, saved_canvas=saved_canvas,
    )
    payload = saved_canvas.payload
    response_data = saved_canvas.response_cache or {
        "saved": True,
        "revision": payload.get("revision"),
        "updated_at": payload.get("updated_at"),
        "client_save_id": body.client_save_id,
    }
    return {"ok": True, "data": response_data}


@router.delete(
    "/projects/{project}/freezone/canvases/{canvas_id}", tags=[TAG_FREEZONE_CANVAS]
)
async def delete_canvas(
    project: str, canvas_id: str, user: dict = Depends(get_api_user)
):
    if not CANVAS_ID_RE.match(canvas_id):
        raise HTTPException(400, "invalid canvas_id")
    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(
            project,
            user,
            require_home_node=False,
        )
    )
    canvas_project_dir = _canvas_state_project_dir(ctx, project_dir)
    await chat_service.archive_codex_canvas_threads(
        username,
        project_name,
        canvas_id,
        project_state_dir=ctx.state_dir,
    )
    try:
        deleted_canvas = canvas_store.soft_delete_canvas(
            canvas_project_dir,
            canvas_id,
            deleted_by=_canvas_actor_id(user),
        )
    except (canvas_store.CanvasStoreError, CanvasLockBusy) as exc:
        _raise_canvas_store_http(exc)
    voided = await asyncio.to_thread(
        canvas_confirmations.void_canvas_confirmations, canvas_project_dir,
        project_id=project, canvas_id=canvas_id, now=_confirmation_now(),
    )
    for record in voided:
        await release_unapplied_workflow_draft(
            project_dir=canvas_project_dir, canvas_id=canvas_id,
            identity=workflow_draft_identity(record["commands"]),
        )
    try:
        await asyncio.to_thread(
            reconcile_workflow_runs_with_canvas_nodes,
            project_dir=canvas_project_dir,
            canvas_id=canvas_id,
            existing_node_ids=set(),
        )
    except CanvasLockBusy as exc:
        _raise_canvas_store_http(exc)
    existing = deleted_canvas.existing
    _append_canvas_event(
        project_dir=canvas_project_dir,
        project_id=project,
        canvas_id=canvas_id,
        event_type="canvas.deleted",
        actor=_canvas_event_actor(user),
        payload={
            "revision": (
                existing.get("revision") if isinstance(existing, dict) else None
            ),
            "deleted_path": canvas_store.relative_project_path(
                canvas_project_dir,
                deleted_canvas.deleted_path,
            ),
        },
    )
    return {"ok": True, "data": {"deleted": True}}


# ============================================================
# Commit 到 canonical slot（Freezone → Slot）
# ============================================================


def _asset_record_from_path(
    *,
    username: str,
    project: str,
    project_dir: Path,
    project_id: str,
    tab: str,
    kind: str,
    role: str,
    label: str,
    abs_path: Path,
    sublabel: str = "",
    aspect_ratio: str = "1:1",
    meta: dict | None = None,
) -> dict:
    rel_path = abs_path.relative_to(project_dir).as_posix()
    exists = abs_path.exists()
    suffix = abs_path.suffix.lower()
    if suffix in {".png", ".jpg", ".jpeg", ".webp"}:
        media_type = "image"
    elif suffix in {".mp4", ".mov", ".webm"}:
        media_type = "video"
    elif suffix in {".mp3", ".m4a", ".wav", ".aac", ".flac", ".ogg"}:
        media_type = "audio"
    elif suffix in {".json", ".txt", ".md"}:
        media_type = "text"
    else:
        media_type = "file"
    if exists and not project_id:
        raise ValueError("project_id is required for freezone asset static URLs")
    url = (
        project_static_url(project_id, rel_path, local_path=abs_path)
        if exists
        else None
    )
    slot_target = _slot_target_for_asset_record(kind=kind, role=role, meta=meta or {})
    record = {
        "id": f"{kind}:{role}:{rel_path}",
        "tab": tab,
        "kind": kind,
        "role": role,
        "label": label,
        "sublabel": sublabel,
        "rel_path": rel_path,
        "url": url,
        "exists": exists,
        "media_type": media_type,
        "aspect_ratio": aspect_ratio,
        "meta": meta or {},
    }
    if slot_target is not None:
        record["slot_target"] = slot_target
        record["pushable"] = bool(exists)
    director_control_bundle = _director_control_bundle_from_combined_ref(
        role=role,
        rel_path=rel_path,
        url=url,
    )
    if director_control_bundle is not None:
        record["director_control_bundle"] = director_control_bundle
    contexts = _mainline_context_for_asset_record(
        project_id=project_id,
        kind=kind,
        role=role,
        label=label,
        source_url=url,
        meta=meta or {},
    )
    if contexts:
        record["mainline_context"] = contexts
    history_links = _character_asset_history_links(project_id, role, meta or {})
    if history_links is not None:
        record.update(history_links)
    return record


def _asset_record_from_optional_project_path(
    *,
    username: str,
    project: str,
    project_dir: Path,
    project_id: str,
    tab: str,
    kind: str,
    role: str,
    label: str,
    stored_path: str,
    sublabel: str = "",
    aspect_ratio: str = "1:1",
    meta: dict | None = None,
) -> dict | None:
    raw = str(stored_path or "").strip()
    if not raw:
        return None
    abs_path = Path(raw)
    if not abs_path.is_absolute():
        abs_path = project_dir / raw
    try:
        abs_path.relative_to(project_dir)
    except ValueError:
        return None
    return _asset_record_from_path(
        username=username,
        project=project,
        project_dir=project_dir,
        project_id=project_id,
        tab=tab,
        kind=kind,
        role=role,
        label=label,
        sublabel=sublabel,
        abs_path=abs_path,
        aspect_ratio=aspect_ratio,
        meta=meta,
    )


def _character_asset_history_links(
    project_id: str, role: str, meta: dict
) -> dict | None:
    character = str(meta.get("character") or "").strip()
    if not character:
        return None

    asset_kind = ""
    if role == "character_identity":
        asset_kind = "identity"
    elif role == "identity_costume":
        asset_kind = "identity_costume"
    elif role == "identity_portrait":
        asset_kind = "identity_portrait"
    elif role in {"character_portrait", "character_reference"}:
        asset_kind = "portrait"
    if not asset_kind:
        return None

    query = {"kind": asset_kind}
    identity_id = str(meta.get("identity_id") or "").strip()
    if asset_kind != "portrait":
        if not identity_id:
            return None
        query["identity_id"] = identity_id

    base = f"/api/v1/projects/{quote(project_id, safe='')}/characters/{quote(character, safe='')}"
    return {
        "history_url": f"{base}/asset-history?{urlencode(query)}",
        "restore_url": f"{base}/asset-history/restore",
    }


def _compact_mainline_context(data: dict) -> dict:
    return {key: value for key, value in data.items() if value not in (None, "", [])}


def _slot_target_for_asset_record(*, kind: str, role: str, meta: dict) -> dict | None:
    episode = meta.get("episode")
    beat = meta.get("beat")
    if role == "current_sketch" and episode and beat:
        return {"kind": "sketch", "episode": episode, "beat": beat}
    if role == "current_frame" and episode and beat:
        return {"kind": "frame", "episode": episode, "beat": beat}
    if role == "director_combined" and episode and beat:
        return {"kind": "director_render", "episode": episode, "beat": beat}
    if role == "current_video" and episode and beat:
        return {"kind": "video", "episode": episode, "beat": beat}
    if role == "current_audio" and episode and beat:
        return {"kind": "beat_audio", "episode": episode, "beat": beat}

    character = meta.get("character")
    identity_id = meta.get("identity_id")
    if role == "character_identity" and character and identity_id:
        return {"kind": "identity", "character": character, "identity_id": identity_id}
    if role == "identity_costume" and character and identity_id:
        return {
            "kind": "identity_costume",
            "character": character,
            "identity_id": identity_id,
        }
    if role == "identity_portrait" and character and identity_id:
        return {
            "kind": "identity_portrait",
            "character": character,
            "identity_id": identity_id,
        }
    if role in {"character_portrait", "character_reference"} and character:
        return {"kind": "portrait", "character": character}

    prop_id = meta.get("prop_id")
    if (kind == "prop" or role.startswith("prop_")) and prop_id:
        return {"kind": "prop_ref", "prop_id": prop_id}

    scene_id = meta.get("scene_id") or meta.get("scene")
    if (
        role
        in {
            "scene_master",
            "scene_360",
            "scene_reverse_master",
            "scene_spatial_layout",
            "scene_director_pano_360",
            "scene_3gs_active_ply",
            "scene_3gs_master_ply",
            "scene_3gs_reverse_ply",
            "scene_3gs_pano_ply",
            "scene_3gs_custom_scene",
            "scene_3gs_collision_glb",
        }
        and scene_id
    ):
        return {"kind": role, "scene_id": scene_id}

    return None


def _mainline_context_for_asset_record(
    *,
    project_id: str,
    kind: str,
    role: str,
    label: str,
    source_url: str | None,
    meta: dict,
) -> list[dict]:
    def base(context_kind: str, **extra) -> dict:
        return _compact_mainline_context(
            {
                "kind": context_kind,
                "projectId": project_id,
                "episode": meta.get("episode"),
                "beat": meta.get("beat"),
                "character": meta.get("character"),
                "identityId": meta.get("identity_id"),
                "sceneId": meta.get("scene_id") or meta.get("scene"),
                "propId": meta.get("prop_id"),
                "voiceId": meta.get("voice_id") or meta.get("slot"),
                "markerColor": meta.get("marker_color"),
                "visualDescription": meta.get("visual_description"),
                "narrationSegment": meta.get("narration_segment"),
                "detectedIdentities": meta.get("detected_identities"),
                "detectedProps": meta.get("detected_props"),
                "sketchColors": meta.get("sketch_colors"),
                "propMarkerColors": meta.get("prop_marker_colors"),
                "role": role,
                "label": label,
                "sourceUrl": source_url,
                **extra,
            }
        )

    if role in {
        "character_identity",
        "character_portrait",
        "identity_portrait",
        "identity_costume",
    }:
        return [base("identity")]
    if role in {"character_voice", "character_age_group_voice", "identity_voice"}:
        return [base("voice", audioRole="character_voice")]
    if kind == "scene" or role.startswith("scene_"):
        return [base("scene", plyKind=meta.get("ply_kind"))]
    if kind == "prop" or role.startswith("prop_"):
        return [base("prop")]
    if role == "current_sketch":
        return [base("sketch")]
    if role == "current_frame":
        return [base("frame")]
    if role == "current_video":
        return [base("video")]
    if role == "current_audio":
        return [base("audio", audioRole="beat_audio")]
    if role == "director_combined":
        return [base("director_combined")]
    if role == "selected_background":
        return [base("selected_background")]
    return []


def _tab_for_beat_context_ref(kind: str, role: str) -> str:
    if kind == "director":
        return "director"
    if kind in {"identity", "portrait"} or role.startswith("character_"):
        return "characters"
    if kind == "scene" or role.startswith("scene_"):
        return "scenes"
    if kind == "prop" or role.startswith("prop_"):
        return "props"
    return "beat"


def _is_beat_director_control_path(rel_path: str) -> bool:
    normalized = str(rel_path or "")
    return normalized.startswith("director_control_frames/ep") or normalized.startswith(
        "freezone/director_control_frames/ep"
    )


def _is_mainline_beat_director_control_ref(role: str, rel_path: str) -> bool:
    if role != "director_combined":
        return False
    normalized = str(rel_path or "")
    return _is_beat_director_control_path(normalized) and normalized.endswith(
        "/combined.png"
    )


def _director_control_bundle_from_combined_ref(
    *,
    role: str,
    rel_path: str | None,
    url: str | None,
) -> dict | None:
    if role != "director_combined":
        return None
    rel = str(rel_path or "").strip()
    combined_url = str(url or "").strip()
    combined_url_path = combined_url.split("?", 1)[0]
    if not rel.endswith("/combined.png") or not combined_url_path.endswith(
        "/combined.png"
    ):
        return None
    rel_base = rel[: -len("/combined.png")]
    url_base = combined_url_path[: -len("/combined.png")]
    return {
        "schema_version": "director_control_bundle_v1",
        "rel_paths": {
            "combined": f"{rel_base}/combined.png",
            "env_only": f"{rel_base}/env_only.png",
            "frame_meta": f"{rel_base}/frame_meta.json",
        },
        "urls": {
            "combined": f"{url_base}/combined.png",
            "env_only": f"{url_base}/env_only.png",
            "frame_meta": f"{url_base}/frame_meta.json",
        },
    }


def _is_mainline_beat_selected_background_ref(role: str, rel_path: str) -> bool:
    if role != "selected_background":
        return False
    normalized = str(rel_path or "")
    return _is_beat_director_control_path(normalized) and normalized.endswith(
        "/selected_background.png"
    )


def _is_beat_context_metadata_ref(kind: str, role: str, rel_path: str) -> bool:
    if role == "director_blocking":
        return True
    if role == "director_color_ref":
        return True
    if rel_path.startswith("director_blockings/"):
        return True
    return kind == "director" and rel_path.endswith(".json")


def _beat_context_asset_from_ref(
    *,
    ref: dict,
    project_id: str,
    episode: int,
    beat: int,
    beat_facts: dict | None = None,
) -> dict | None:
    rel_path = str(ref.get("rel_path") or "")
    kind = str(ref.get("kind") or "reference")
    role = str(ref.get("role") or "reference")
    if rel_path.startswith("freezone/") and not (
        _is_mainline_beat_director_control_ref(role, rel_path)
        or _is_mainline_beat_selected_background_ref(role, rel_path)
    ):
        return None
    if _is_beat_director_control_path(rel_path) and not (
        _is_mainline_beat_director_control_ref(role, rel_path)
        or _is_mainline_beat_selected_background_ref(role, rel_path)
    ):
        return None
    url = ref.get("url")
    exists = bool(ref.get("exists"))
    if _is_beat_context_metadata_ref(kind, role, rel_path):
        return None
    if role not in {
        "current_sketch",
        "current_frame",
        "current_video",
        "current_audio",
        "director_combined",
        "selected_background",
    }:
        return None
    label = str(ref.get("label") or role or kind)
    meta = ref.get("meta") if isinstance(ref.get("meta"), dict) else {}
    merged_meta = {
        **meta,
        **(beat_facts or {}),
        "episode": int(episode),
        "beat": int(beat),
    }
    record = {
        "id": f"beat:{int(episode):03d}:{int(beat):03d}:{kind}:{role}:{rel_path or label}",
        "tab": _tab_for_beat_context_ref(kind, role),
        "kind": kind,
        "role": role,
        "label": label,
        "sublabel": f"EP{int(episode)} / Beat {int(beat)}",
        "rel_path": rel_path or None,
        "url": url if exists else None,
        "exists": exists,
        "media_type": str(ref.get("media_type") or "image"),
        "aspect_ratio": str(ref.get("aspect_ratio") or "1:1"),
        "meta": merged_meta,
    }
    slot_target = _slot_target_for_asset_record(kind=kind, role=role, meta=merged_meta)
    if slot_target is not None:
        record["slot_target"] = slot_target
        record["pushable"] = bool(exists)
    director_control_bundle = _director_control_bundle_from_combined_ref(
        role=role,
        rel_path=rel_path,
        url=url if exists else None,
    )
    if director_control_bundle is not None:
        record["director_control_bundle"] = director_control_bundle
    contexts = _mainline_context_for_asset_record(
        project_id=project_id,
        kind=kind,
        role=role,
        label=label,
        source_url=url if exists else None,
        meta=merged_meta,
    )
    if contexts:
        record["mainline_context"] = contexts
    return record


def _is_freezone_scene_library_role(role: str) -> bool:
    """Return whether a scene role should be exposed by /freezone/assets.

    This mirrors Assets > Scenes: concrete master/reverse/pano images and
    concrete 3D source packages are library assets. Deprecated sketch-pano
    slots, active aliases, and collision helpers stay internal.
    """

    return role in {
        "scene_master",
        "scene_reverse_master",
        "scene_director_pano_360",
        "scene_3gs_master_ply",
        "scene_3gs_reverse_ply",
        "scene_3gs_pano_ply",
        "scene_3gs_custom_scene",
    }


DIRECTOR_CAPTURE_FILES: tuple[tuple[str, str, str], ...] = (
    ("combined.png", "director_combined", "3GS 导演合成图"),
    ("selected_background.png", "selected_background", "selected background"),
    ("env_only.png", "director_env", "3GS environment plate"),
    ("env_actor_only.png", "director_env_actor", "3GS actor blocking plate"),
    ("actor_overlay_black.png", "actor_overlay", "actor overlay"),
    ("actor_mask.png", "actor_mask", "actor mask"),
    ("prop_staging_overlay.png", "prop_staging_overlay", "prop/staging overlay"),
    ("prop_staging_mask.png", "prop_staging_mask", "prop/staging mask"),
    ("frame_meta.json", "frame_meta", "3GS frame metadata"),
)


def _freezone_director_control_frames_dir(project_dir: Path) -> Path:
    return freezone_root(project_dir) / "director_control_frames"


def _freezone_director_capture_base(
    project_dir: Path, episode: int, beat: int
) -> tuple[Path, str]:
    ep_dir = f"ep{int(episode):03d}"
    beat_dir = f"beat_{int(beat):02d}"
    base_dir = _freezone_director_control_frames_dir(project_dir) / ep_dir / beat_dir
    return base_dir, base_dir.relative_to(project_dir).as_posix()


def _director_capture_file_payload(
    *,
    ctx: ProjectContext,
    project_dir: Path,
    episode: int,
    beat: int,
) -> list[dict]:
    base_dir, base_rel = _freezone_director_capture_base(project_dir, episode, beat)
    out: list[dict] = []
    for filename, role, label in DIRECTOR_CAPTURE_FILES:
        rel_path = f"{base_rel}/{filename}"
        path = base_dir / filename
        exists = path.exists()
        out.append(
            {
                "filename": filename,
                "role": role,
                "label": label,
                "rel_path": rel_path,
                "exists": exists,
                "url": (
                    make_static_url_for_context(ctx, rel_path, local_path=path)
                    if exists
                    else None
                ),
                "media_type": (
                    "image"
                    if Path(filename).suffix.lower()
                    in {".png", ".jpg", ".jpeg", ".webp"}
                    else "json"
                ),
                "size": path.stat().st_size if exists else 0,
                "modified_at": (
                    canvas_store.timestamp_utc_iso(path.stat().st_mtime)
                    if exists
                    else None
                ),
            }
        )
    return out


async def _beat_for_capture(
    username: str,
    project: str,
    episode: int,
    beat: int,
    ctx: ProjectContext | None = None,
) -> dict:
    store = (
        await make_sqlite_store_for_context(ctx)
        if ctx
        else await make_sqlite_store(username, project)
    )
    try:
        beats = await store.get_beats_as_dicts(episode)
    finally:
        close = getattr(store, "close", None)
        if close:
            await close()
    target = next(
        (b for b in beats if int(b.get("beat_number") or -1) == int(beat)), None
    )
    if not target:
        raise HTTPException(404, f"beat not found: ep{episode} beat{beat}")
    return target


async def _persist_freezone_selected_background_scene_ref(
    *,
    ctx: ProjectContext,
    episode: int,
    beat: int,
) -> None:
    """Mark a Freezone-committed image as the Beat's render background slot."""
    store = await make_sqlite_store_for_context(ctx)
    try:
        beats = await store.get_beats_as_dicts(int(episode))
        target = next(
            (item for item in beats if int(item.get("beat_number") or 0) == int(beat)),
            None,
        )
        if not target:
            raise HTTPException(404, f"beat not found: ep{episode} beat{beat}")

        scene_ref = dict(target.get("scene_ref") or {})
        scene_id = beat_scene_id(target)
        if scene_id:
            scene_ref["scene_id"] = scene_id
        scene_ref["render_anchor_id"] = "selected_background"
        scene_ref["render_anchor_source_id"] = "freezone_commit"
        scene_ref.pop("render_anchor_path", None)
        await store.update_beat_asset(
            episode_number=int(episode),
            beat_number=int(beat),
            scene_ref=scene_ref,
        )
    finally:
        close = getattr(store, "close", None)
        if close:
            await close()


@router.post("/projects/{project}/freezone/impact", tags=[TAG_FREEZONE_COMMIT])
async def freezone_impact(
    project: str,
    body: ImpactRequest,
    user: dict = Depends(get_api_user),
):
    ctx, username, project_name, _project_dir, _output_dir = (
        await _resolve_freezone_project(project, user, required_role="viewer")
    )
    impacted = await compute_slot_impact(username, project_name, body.target)
    return {
        "ok": True,
        "data": {
            "target": body.target.model_dump(),
            "affected_beats": impacted,
            "affected_count": len(impacted),
        },
    }


def _sync_env_only_to_selected_background(
    project_dir: Path, episode: int, beat: int
) -> bool:
    """Lazy mirror env_only.png → selected_background.png if env_only is newer.

    Why mirror at all:
      PlayCanvas editor writes env_only.png / actor_overlay_black.png /
      actor_mask.png / combined.png directly via /@fs proxy when the user
      exports. There is no SuperTale write route to hook into, so we cannot
      guarantee selected_background.png is updated at write time without
      touching PlayCanvas.

    Trigger:
      Called from the explicit POST sync route (NOT GET manifest — GET must
      stay side-effect-free per REST hygiene + "Push is canonical write
      boundary" architectural rule).

    Cost: 2 stat() calls + (when stale) one file copy. Idempotent — if mtimes
    already match, no copy. Returns True when a copy actually happened.
    Failure is silent (logged) — never block the calling route.
    """
    try:
        env_only_path = canonical_beat_director_env_only_path(
            project_dir, int(episode), int(beat)
        )
        if not env_only_path.is_file():
            return False
        selected_path = canonical_beat_selected_background_path(
            project_dir, int(episode), int(beat)
        )
        env_mtime = env_only_path.stat().st_mtime
        # If selected_background.png doesn't exist OR env_only is newer, mirror it.
        if not selected_path.exists() or env_mtime > selected_path.stat().st_mtime:
            selected_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(env_only_path, selected_path)
            # Preserve mtime so the next check sees them as in-sync.
            os.utime(selected_path, (env_mtime, env_mtime))
            logger.info(
                "[director-capture] mirrored env_only → selected_background ep=%s beat=%s",
                episode,
                beat,
            )
            return True
        return False
    except Exception as exc:  # noqa: BLE001 — never block calling route
        logger.warning("[director-capture] env_only mirror failed: %s", exc)
        return False


@router.get("/projects/{project}/freezone/director-capture", tags=[TAG_FREEZONE_ASSETS])
async def freezone_director_capture_manifest(
    project: str,
    episode: int,
    beat: int,
    canvas_id: Optional[str] = None,
    node_id: Optional[str] = None,
    user: dict = Depends(get_api_user),
):
    """返回某个 beat 当前的 3GS director capture 状态。

    这是 Freezone 和 PlayCanvas 3GS 导演台之间的桥接接口：
    调用方可以先打开 `editor_url`，在导演台里导出控制帧，
    然后再次调用这个接口，把导出的文件转成画布节点使用。

    Pure read — no side effects. Callers that need the env_only.png →
    selected_background.png mirror (e.g. frontend right after the user
    returns from director stage) should POST
    `/projects/{project}/freezone/director-capture/sync-background` first.
    """
    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user, required_role="viewer")
    )
    beat_data = await _beat_for_capture(
        username,
        project_name,
        int(episode),
        int(beat),
        ctx=ctx,
    )
    scene_name = beat_scene_id(beat_data)
    files = _director_capture_file_payload(
        ctx=ctx,
        project_dir=project_dir,
        episode=int(episode),
        beat=int(beat),
    )
    editor_url = None
    can_open_stage = False
    if scene_name:
        try:
            service = DirectorWorldService(project_dir)
            editor_url = service.make_3gs_editor_url(
                episode=int(episode),
                scene_id=scene_name,
                slate_beat=int(beat),
                user=username,
                project=project_name,
                control_frames_dir=_freezone_director_control_frames_dir(project_dir),
            )
            if editor_url:
                extra = {
                    "freezone_project": project,
                    "freezone_canvas": canvas_id or "",
                    "freezone_capture_node": node_id or "director_capture",
                    "return_to_freezone": "1",
                }
                separator = "&" if "?" in editor_url else "?"
                editor_url = f"{editor_url}{separator}{urlencode(extra)}"
                can_open_stage = True
        except Exception as exc:
            logger.warning("failed to build 3GS director stage url: %s", exc)

    return {
        "ok": True,
        "data": {
            "project": project,
            "episode": int(episode),
            "beat": int(beat),
            "scene_id": scene_name,
            "canvas_id": canvas_id,
            "node_id": node_id or "director_capture",
            "capture_dir": _freezone_director_capture_base(
                project_dir, int(episode), int(beat)
            )[0].as_posix(),
            "editor_url": editor_url,
            "can_open_stage": can_open_stage,
            "files": files,
            "existing_count": sum(1 for item in files if item.get("exists")),
        },
    }


@router.post(
    "/projects/{project}/freezone/director-capture/sync-background",
    tags=[TAG_FREEZONE_ASSETS],
)
async def freezone_director_capture_sync_background(
    project: str,
    episode: int,
    beat: int,
    user: dict = Depends(get_api_user),
):
    """Mirror env_only.png → selected_background.png (idempotent).

    Use this **after** the user returns from the 3GS director stage (where
    PlayCanvas writes env_only.png directly via /@fs proxy). Frontend should
    call this before re-rendering canvases that consume
    selected_background.png.

    Why POST + editor permission:
      The GET manifest route used to do this as a side effect; that
      violates the "Push / explicit action is canonical write boundary"
      architectural rule (GET should be safe + idempotent). Splitting the
      mirror into its own POST keeps reads pure and surfaces the write
      intent in the call.

    Idempotent — if env_only.png is missing OR already older-than /
    equal-to selected_background.png, no copy happens (returns synced=False).
    """
    _ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user, required_role="editor")
    )
    synced = _sync_env_only_to_selected_background(project_dir, int(episode), int(beat))
    return {
        "ok": True,
        "data": {"synced": synced, "episode": int(episode), "beat": int(beat)},
    }


@router.get(
    "/projects/{project}/freezone/scene-assets-for-beat",
    tags=[TAG_FREEZONE_ASSETS],
)
async def freezone_scene_assets_for_beat(
    project: str,
    episode: int,
    beat: int,
    user: dict = Depends(get_api_user),
):
    """Lazy thumbnail/source pool for a beat's "selected_background" slot.

    Drag-in / popover use case: when the user spawns a `selected_background`
    slot node (via drag from another canvas, or by clicking "选源" on the
    node's popover), the frontend needs to enumerate the scene's available
    source assets (`scene_master.png` / `scene_reverse_master.png` /
    pano 360 / 3GS PLY) so the user can pick which one to crop into the
    canonical `selected_background.png`.

    Why lazy: we deliberately do NOT store these URLs in the slot node's
    `data` (that would denormalize + go stale when scene assets re-render).
    The node only carries `{scene_id, episode, beat}`; this route resolves
    those to current canonical URLs on demand.

    Each `*_url` may be null if the underlying canonical file doesn't exist
    yet (e.g. user hasn't run scene-master generation). Caller renders only
    the available sources.
    """
    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user, required_role="viewer")
    )
    beat_data = await _beat_for_capture(
        username,
        project_name,
        int(episode),
        int(beat),
        ctx=ctx,
    )
    scene_name = beat_scene_id(beat_data)

    def _resolve(path: Path | None) -> str | None:
        if path is None or not path.is_file():
            return None
        try:
            rel = path.relative_to(project_dir).as_posix()
        except ValueError:
            return None
        return make_static_url_for_context(ctx, rel, local_path=path)

    master_url: str | None = None
    reverse_url: str | None = None
    director_env_only_url: str | None = None
    pano_360_url: str | None = None
    ply_url: str | None = None
    director_env_only_url = _resolve(
        canonical_beat_director_env_only_path(project_dir, int(episode), int(beat))
    )
    if scene_name:
        master_url = _resolve(canonical_scene_master_path(project_dir, scene_name))
        reverse_url = _resolve(
            canonical_scene_reverse_master_path(project_dir, scene_name)
        )
        # scene_director_pano_360 lives under director_worlds/<scene>/v1 —
        # `stage_manifest.resolve_pano_path` already encodes that.
        try:
            from novelvideo.director_world import stage_manifest

            pano_360_url = _resolve(
                stage_manifest.resolve_pano_path(project_dir, scene_name)
            )
            ply_url = _resolve(stage_manifest.resolve_ply_path(project_dir, scene_name))
        except (
            Exception
        ) as exc:  # noqa: BLE001 — manifest issues should not 500 the listing
            logger.warning(
                "scene-assets-for-beat: stage_manifest lookup failed: %s", exc
            )

    return {
        "ok": True,
        "data": {
            "project": project,
            "episode": int(episode),
            "beat": int(beat),
            "scene_id": scene_name,
            "master_url": master_url,
            "reverse_url": reverse_url,
            "director_env_only_url": director_env_only_url,
            "pano_360_url": pano_360_url,
            "ply_url": ply_url,
        },
    }


@router.post("/projects/{project}/freezone/push", tags=[TAG_FREEZONE_COMMIT])
async def freezone_push(
    project: str, body: PushRequest, user: dict = Depends(get_api_user)
):
    """把 Freezone candidate 媒体写回主流程 canonical slot。

    源文件通常来自 `freezone/_outputs/`，也允许来自同项目作用域内的其他静态资源。
    写入前会自动备份已有目标文件。
    """
    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )

    try:
        source_path = await _resolve_media_path(body.source_url, project_dir)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not source_path.exists():
        raise HTTPException(404, f"source file not found: {source_path}")
    target, target_url, backup, image_adaptation = await _copy_skill_output_to_slot(
        project_dir=project_dir,
        ctx=ctx,
        source_path=source_path,
        target=body.target,
    )
    if body.target.kind == "selected_background":
        await _persist_freezone_selected_background_scene_ref(
            ctx=ctx,
            episode=body.target.episode,
            beat=body.target.beat,
        )
    impacted: list[dict] = []
    stale_marked = 0
    if body.mark_stale and is_global_asset_slot(body.target):
        impacted = await compute_slot_impact(username, project_name, body.target)
        stale_marked = record_slot_stale_marks(
            project_dir,
            target=body.target,
            impacted=impacted,
            source_url=body.source_url,
        )

    if body.target.kind in {"identity", "identity_costume", "identity_portrait"}:
        # F5 收尾逻辑：尽量提示 cognee_store 刷新 identity 记录。
        # 磁盘文件才是真正的数据源，这里只是 best-effort 同步。
        try:
            store = await make_cognee_store_for_context(ctx)
            character = body.target.character
            identity_id = body.target.identity_id
            if body.target.kind == "identity_costume":
                try:
                    await store.update_character_identity(
                        character,
                        identity_id,
                        costume_image=str(target),
                    )
                except AttributeError:
                    logger.info(
                        "cognee_store.update_character_identity not available; "
                        "skipping costume metadata sync (file is updated)"
                    )
            if body.target.kind == "identity_portrait":
                try:
                    await store.update_character_identity(
                        character,
                        identity_id,
                        portrait_image=str(target),
                    )
                except AttributeError:
                    logger.info(
                        "cognee_store.update_character_identity not available; "
                        "skipping identity portrait metadata sync (file is updated)"
                    )
            try:
                await store.touch_identity(character, identity_id)  # type: ignore[attr-defined]
            except AttributeError:
                logger.info(
                    "cognee_store.touch_identity not available; "
                    "skipping metadata sync (file is updated)"
                )
        except Exception as exc:
            logger.warning("identity cognee sync best-effort failed: %s", exc)

    _append_canvas_event(
        project_dir=project_dir,
        project_id=project,
        canvas_id=None,
        event_type="canvas.push_committed",
        actor=_canvas_event_actor(user),
        payload={
            "source_url": body.source_url,
            "target": body.target.model_dump(mode="json"),
            "target_path": str(target),
            "target_url": target_url,
            "backup": str(backup) if backup else None,
            "stale_marked": stale_marked,
            "affected_count": len(impacted),
        },
    )
    return {
        "ok": True,
        "data": {
            "target_path": str(target),
            "target_url": target_url,
            "backup": str(backup) if backup else None,
            "image_adaptation": image_adaptation,
            "stale_marked": stale_marked,
            "affected_count": len(impacted),
        },
    }


@router.get("/projects/{project}/freezone/assets", tags=[TAG_FREEZONE_ASSETS])
async def list_freezone_assets(
    project: str,
    user: dict = Depends(get_api_user),
):
    """列出当前项目作用域下可供 Freezone 使用的 canonical assets。

    SQLiteStore 负责项目事实数据，PathResolver 负责磁盘路径解析。
    返回里同时保留 `exists` 和 `url`，这样调用方可以区分：
    “这是一个已知资产概念” 和 “这是一个当前可直接引用的文件”。
    """
    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user, required_role="viewer")
    )
    store = await make_sqlite_store_for_context(ctx)

    assets: list[dict] = []

    try:
        for character in store.get_all_characters():
            portrait_path = canonical_portrait_path(project_dir, character.name)
            assets.append(
                _asset_record_from_path(
                    username=username,
                    project=project_name,
                    project_dir=project_dir,
                    project_id=project,
                    tab="characters",
                    kind="portrait",
                    role="character_portrait",
                    label=f"{character.name} / portrait",
                    sublabel=character.name,
                    abs_path=portrait_path,
                    aspect_ratio="1:1",
                    meta={"character": character.name},
                )
            )
            default_voice = _asset_record_from_optional_project_path(
                username=username,
                project=project_name,
                project_dir=project_dir,
                project_id=project,
                tab="characters",
                kind="audio",
                role="character_voice",
                label=f"{character.name} / 默认声线",
                sublabel=character.name,
                stored_path=str(getattr(character, "reference_audio_path", "") or ""),
                meta={
                    "character": character.name,
                    "scope": "character_default",
                    "slot": "default",
                    "age_group": str(getattr(character, "age_group", "") or ""),
                    "sha256": str(
                        getattr(character, "reference_audio_sha256", "") or ""
                    ),
                    "updated_at": str(
                        getattr(character, "reference_audio_updated_at", "") or ""
                    ),
                },
            )
            if default_voice is not None:
                assets.append(default_voice)

            voice_samples = getattr(character, "voice_samples_by_age_group", None) or {}
            if isinstance(voice_samples, dict):
                for slot, slot_label in FREEZONE_AUDIO_AGE_GROUP_LABELS.items():
                    entry = voice_samples.get(slot)
                    if not isinstance(entry, dict):
                        continue
                    age_voice = _asset_record_from_optional_project_path(
                        username=username,
                        project=project_name,
                        project_dir=project_dir,
                        project_id=project,
                        tab="characters",
                        kind="audio",
                        role="character_age_group_voice",
                        label=f"{character.name} / {slot_label}声线",
                        sublabel=character.name,
                        stored_path=str(entry.get("path", "") or ""),
                        meta={
                            "character": character.name,
                            "scope": "character_age_group",
                            "slot": slot,
                            "age_group": slot,
                            "sha256": str(entry.get("sha256", "") or ""),
                            "updated_at": str(entry.get("updated_at", "") or ""),
                        },
                    )
                    if age_voice is not None:
                        assets.append(age_voice)

            for identity in character.identities or []:
                identity_name = (
                    getattr(identity, "identity_name", "")
                    or getattr(identity, "identity_id", "")
                    or "identity"
                )
                identity_id = (
                    getattr(identity, "identity_id", "")
                    or f"{character.name}_{identity_name}"
                )
                identity_path = canonical_identity_path(
                    project_dir, character.name, identity_name
                )
                assets.append(
                    _asset_record_from_path(
                        username=username,
                        project=project_name,
                        project_dir=project_dir,
                        project_id=project,
                        tab="characters",
                        kind="identity",
                        role="character_identity",
                        label=f"{character.name} / {identity_name}",
                        sublabel=character.name,
                        abs_path=identity_path,
                        aspect_ratio="1:1",
                        meta={"character": character.name, "identity_id": identity_id},
                    )
                )
                identity_costume_path = canonical_identity_costume_path(
                    project_dir,
                    character.name,
                    identity_name,
                )
                assets.append(
                    _asset_record_from_path(
                        username=username,
                        project=project_name,
                        project_dir=project_dir,
                        project_id=project,
                        tab="characters",
                        kind="identity_costume",
                        role="identity_costume",
                        label=f"{character.name} / {identity_name} costume",
                        sublabel=character.name,
                        abs_path=identity_costume_path,
                        aspect_ratio="3:4",
                        meta={
                            "character": character.name,
                            "identity_id": identity_id,
                            "identity_name": identity_name,
                        },
                    )
                )
                identity_portrait_path = canonical_identity_portrait_path(
                    project_dir,
                    character.name,
                    identity_name,
                )
                assets.append(
                    _asset_record_from_path(
                        username=username,
                        project=project_name,
                        project_dir=project_dir,
                        project_id=project,
                        tab="characters",
                        kind="identity_portrait",
                        role="identity_portrait",
                        label=f"{character.name} / {identity_name} portrait",
                        sublabel=character.name,
                        abs_path=identity_portrait_path,
                        aspect_ratio="3:4",
                        meta={
                            "character": character.name,
                            "identity_id": identity_id,
                            "identity_name": identity_name,
                        },
                    )
                )
                identity_voice = _asset_record_from_optional_project_path(
                    username=username,
                    project=project_name,
                    project_dir=project_dir,
                    project_id=project,
                    tab="characters",
                    kind="audio",
                    role="identity_voice",
                    label=f"{character.name} / {identity_name}声线",
                    sublabel=character.name,
                    stored_path=str(
                        getattr(identity, "reference_audio_path", "") or ""
                    ),
                    meta={
                        "character": character.name,
                        "identity_id": identity_id,
                        "identity_name": identity_name,
                        "scope": "identity",
                        "age_group": str(getattr(identity, "age_group", "") or ""),
                        "sha256": str(
                            getattr(identity, "reference_audio_sha256", "") or ""
                        ),
                        "updated_at": str(
                            getattr(identity, "reference_audio_updated_at", "") or ""
                        ),
                    },
                )
                if identity_voice is not None:
                    assets.append(identity_voice)

        for scene in await store.list_scenes():
            scene_name = scene.name
            director_pano_path = None
            stage_manifest_module = None
            try:
                from novelvideo.director_world import stage_manifest

                stage_manifest_module = stage_manifest
                director_pano_path = stage_manifest_module.resolve_pano_path(
                    project_dir, scene_name
                )
            except Exception:
                director_pano_path = None
            for kind, role, label, path, aspect in [
                (
                    "scene",
                    "scene_master",
                    f"{scene_name} / master",
                    canonical_scene_master_path(project_dir, scene_name),
                    "16:9",
                ),
                (
                    "scene",
                    "scene_reverse_master",
                    f"{scene_name} / reverse master",
                    canonical_scene_reverse_master_path(project_dir, scene_name),
                    "16:9",
                ),
                (
                    "scene",
                    "scene_director_pano_360",
                    f"{scene_name} / director pano 360",
                    director_pano_path,
                    "2:1",
                ),
            ]:
                if path is None or not _is_freezone_scene_library_role(role):
                    continue
                assets.append(
                    _asset_record_from_path(
                        username=username,
                        project=project_name,
                        project_dir=project_dir,
                        project_id=project,
                        tab="scenes",
                        kind=kind,
                        role=role,
                        label=label,
                        sublabel=scene_name,
                        abs_path=path,
                        aspect_ratio=aspect,
                        meta={
                            "scene": scene_name,
                            "scene_id": scene_name,
                            "scene_type": scene.scene_type,
                        },
                    )
                )
            if stage_manifest_module is not None:
                seen_stage_asset_paths: set[str] = set()
                for ply_kind, role, label in [
                    (
                        "master",
                        "scene_3gs_master_ply",
                        f"{scene_name} / 3D 世界（正面）",
                    ),
                    (
                        "reverse",
                        "scene_3gs_reverse_ply",
                        f"{scene_name} / 3D 世界（背面）",
                    ),
                    ("pano", "scene_3gs_pano_ply", f"{scene_name} / 3D 世界（360）"),
                    (
                        "custom",
                        "scene_3gs_custom_scene",
                        f"{scene_name} / 3D 世界（自定义）",
                    ),
                ]:
                    ply_path = stage_manifest_module.resolve_ply_path(
                        project_dir,
                        scene_name,
                        ply_kind=ply_kind,
                    )
                    if ply_path is None or not _is_freezone_scene_library_role(role):
                        continue
                    rel = ply_path.relative_to(project_dir).as_posix()
                    if rel in seen_stage_asset_paths:
                        continue
                    seen_stage_asset_paths.add(rel)
                    assets.append(
                        _asset_record_from_path(
                            username=username,
                            project=project_name,
                            project_dir=project_dir,
                            project_id=project,
                            tab="scenes",
                            kind="scene",
                            role=role,
                            label=label,
                            sublabel=scene_name,
                            abs_path=ply_path,
                            aspect_ratio="1:1",
                            meta={
                                "scene": scene_name,
                                "scene_id": scene_name,
                                "scene_type": scene.scene_type,
                                "ply_kind": ply_kind,
                            },
                        )
                    )
        for prop in await store.list_props():
            prop_name = prop.name
            assets.append(
                _asset_record_from_path(
                    username=username,
                    project=project_name,
                    project_dir=project_dir,
                    project_id=project,
                    tab="props",
                    kind="prop",
                    role="prop_reference",
                    label=f"{prop_name} / reference",
                    sublabel=prop.prop_type or "object",
                    abs_path=canonical_prop_reference_path(project_dir, prop_name),
                    aspect_ratio="1:1",
                    meta={"prop_id": prop_name, "prop_type": prop.prop_type},
                )
            )
    finally:
        close = getattr(store, "close", None)
        if close:
            await close()

    return {"ok": True, "data": assets}


@router.get(
    "/projects/{project}/freezone/assets/beat-context", tags=[TAG_FREEZONE_ASSETS]
)
async def list_freezone_beat_context_assets(
    project: str,
    episode: Optional[int] = None,
    beat: Optional[int] = None,
    user: dict = Depends(get_api_user),
):
    """列出 default/project 画布可用的 novelvideo Beat 上下文资产。

    这个接口只聚合 novelvideo canonical 产物，不扫描 `freezone/_uploads`
    或 `freezone/_outputs`。用于 default 画布展示全局 Beat 资源；具体 Beat
    预设画布仍可继续读取 canvas `metadata.references`。
    """
    ctx, username, project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user, required_role="viewer")
    )
    store = await make_sqlite_store_for_context(ctx)

    requested_episode = int(episode) if episode is not None else None
    requested_beat = int(beat) if beat is not None else None
    if requested_episode is None and requested_beat is not None:
        raise HTTPException(400, "episode is required when beat is provided")

    flat_assets: list[dict] = []
    episode_groups: list[dict] = []
    try:
        if requested_episode is not None:
            episode_numbers = [requested_episode]
        else:
            episode_numbers = sorted(
                {
                    int(getattr(ep, "number", 0) or 0)
                    for ep in getattr(store, "_episodes", {}).values()
                    if int(getattr(ep, "number", 0) or 0) > 0
                }
            )
            if not episode_numbers:
                try:
                    visual_beats = await store.list_visual_beats()
                except Exception:
                    visual_beats = []
                episode_numbers = sorted(
                    {
                        int(getattr(item, "episode_number", 0) or 0)
                        for item in visual_beats
                        if int(getattr(item, "episode_number", 0) or 0) > 0
                    }
                )

        for ep_num in episode_numbers:
            try:
                beats = await store.get_beats_as_dicts(ep_num)
            except Exception as exc:
                logger.warning(
                    "failed to load beats for asset context ep%s: %s", ep_num, exc
                )
                beats = []
            beat_numbers = sorted(
                {
                    int(item.get("beat_number") or 0)
                    for item in beats
                    if int(item.get("beat_number") or 0) > 0
                }
            )
            if requested_beat is not None:
                beat_numbers = [num for num in beat_numbers if num == requested_beat]

            beat_groups: list[dict] = []
            for beat_num in beat_numbers:
                try:
                    context = await build_beat_preset_context(
                        project_id=ctx.project_id,
                        username=username,
                        project=project_name,
                        project_dir=project_dir,
                        store=store,
                        episode=ep_num,
                        beat=beat_num,
                        primary_slot="render",
                    )
                    context = (
                        migrate_canvas_static_urls_in_memory(
                            context,
                            project_id=ctx.project_id,
                            owner_username=username,
                            project_name=project_name,
                            project_dir=project_dir,
                        )
                        or context
                    )
                except Exception as exc:
                    logger.warning(
                        "failed to build beat context assets for ep%s beat%s: %s",
                        ep_num,
                        beat_num,
                        exc,
                    )
                    continue

                beat_data = (
                    context.get("beat_data") if isinstance(context, dict) else {}
                )
                refs = context.get("refs") if isinstance(context, dict) else []
                beat_facts = {
                    "visual_description": str(
                        (beat_data or {}).get("visual_description") or ""
                    ),
                    "narration_segment": str(
                        (beat_data or {}).get("narration_segment") or ""
                    ),
                    "scene_id": beat_scene_id(beat_data or {}),
                    "detected_identities": (beat_data or {}).get("detected_identities")
                    or [],
                    "detected_props": (beat_data or {}).get("detected_props") or [],
                    "sketch_colors": (
                        (context.get("sketch_context") or {}).get("sketch_colors") or {}
                    ),
                    "prop_marker_colors": (
                        (context.get("sketch_context") or {}).get("prop_marker_colors")
                        or {}
                    ),
                }
                assets = [
                    asset
                    for ref in refs
                    if isinstance(ref, dict)
                    for asset in [
                        _beat_context_asset_from_ref(
                            ref=ref,
                            project_id=project,
                            episode=ep_num,
                            beat=beat_num,
                            beat_facts=beat_facts,
                        )
                    ]
                    if asset is not None
                ]
                existing_assets = [
                    asset
                    for asset in assets
                    if asset.get("exists") and asset.get("url")
                ]
                flat_assets.extend(existing_assets)
                beat_groups.append(
                    {
                        "episode": ep_num,
                        "beat": beat_num,
                        "label": f"EP{ep_num} / Beat {beat_num}",
                        "scene_id": beat_facts["scene_id"],
                        "detected_identities": beat_facts["detected_identities"],
                        "detected_props": beat_facts["detected_props"],
                        "sketch_colors": beat_facts["sketch_colors"],
                        "prop_marker_colors": beat_facts["prop_marker_colors"],
                        "visual_description": str(
                            (beat_data or {}).get("visual_description") or ""
                        ),
                        "narration_segment": str(
                            (beat_data or {}).get("narration_segment") or ""
                        ),
                        "assets": assets,
                        "asset_count": len(existing_assets),
                    }
                )

            if beat_groups:
                episode_groups.append({"episode": ep_num, "beats": beat_groups})
    finally:
        close = getattr(store, "close", None)
        if close:
            await close()

    return {
        "ok": True,
        "data": {
            "scope": {
                "episode": requested_episode,
                "beat": requested_beat,
            },
            "episodes": episode_groups,
            "assets": flat_assets,
        },
    }


@router.post(
    "/projects/{project}/freezone/assets/identities", tags=[TAG_FREEZONE_ASSETS]
)
async def freezone_create_identity_asset(
    project: str,
    body: CreateIdentityAssetRequest,
    user: dict = Depends(get_api_user),
):
    """从选中的 Freezone 图片创建一个新的角色 identity。

    这个接口故意和 `/freezone/push` 分开：
    `push` 是覆盖已有 canonical slot，
    这里则是新建一个全新的 identity slot，并注册进项目存储。
    """
    ctx, username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )

    character = body.character.strip()
    identity_name = body.identity_name.strip()
    if not character:
        raise HTTPException(400, "character is required")
    if not identity_name:
        raise HTTPException(400, "identity_name is required")

    try:
        source_path = await _resolve_media_path(body.source_url, project_dir)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not source_path.exists():
        raise HTTPException(404, f"source file not found: {source_path}")

    store = await make_sqlite_store_for_context(ctx)
    try:
        char = store.get_character(character)
        if not char:
            raise HTTPException(404, f"character not found: {character}")
        identity = CharacterIdentity(
            identity_id=f"{character}_{identity_name}",
            character_name=character,
            identity_name=identity_name,
            appearance_details=body.appearance_details.strip(),
            face_prompt=body.face_prompt.strip(),
            age_group=body.age_group.strip(),
            source="freezone",
        )
        if any(
            existing.identity_id == identity.identity_id for existing in char.identities
        ):
            raise HTTPException(409, f"identity already exists: {identity.identity_id}")
        target = slot_target_path(
            project_dir,
            IdentityTarget(
                character=character,
                identity_id=identity.identity_id,
            ),
        )
        if target.exists():
            raise HTTPException(
                409, f"identity image already exists: {identity.identity_id}"
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            from PIL import Image

            with Image.open(source_path) as img:
                img.convert("RGB").save(target, format="PNG")
        except Exception:
            shutil.copy2(source_path, target)
        try:
            await store.add_character_identity(character, identity)
        except Exception:
            try:
                target.unlink(missing_ok=True)
            except Exception:
                logger.warning("failed to rollback copied identity image: %s", target)
            raise
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    finally:
        close = getattr(store, "close", None)
        if close:
            await close()

    rel = target.relative_to(project_dir).as_posix()
    return {
        "ok": True,
        "data": {
            "character": character,
            "identity_id": identity.identity_id,
            "identity_name": identity.identity_name,
            "target_path": str(target),
            "target_url": make_static_url_for_context(ctx, rel, local_path=target),
        },
    }


@router.post("/projects/{project}/freezone/init", tags=[TAG_FREEZONE_BOOTSTRAP])
async def init_freezone(project: str, user: dict = Depends(get_api_user)):
    """懒创建 Freezone 目录树，可重复调用且幂等。"""
    ctx, _username, _project_name, project_dir, _output_dir = (
        await _resolve_freezone_project(project, user)
    )
    canvas_project_dir = _canvas_state_project_dir(ctx, project_dir)
    freezone_root(project_dir).mkdir(parents=True, exist_ok=True)
    uploads_dir(project_dir).mkdir(parents=True, exist_ok=True)
    canvases_dir(canvas_project_dir).mkdir(parents=True, exist_ok=True)
    try:
        default_canvas = canvas_store.ensure_default_canvas(
            canvas_project_dir,
            project_id=ctx.project_id,
            actor_id=_canvas_actor_id(user),
        )
    except (canvas_store.CanvasStoreError, CanvasLockBusy) as exc:
        _raise_canvas_store_http(exc)
    return {
        "ok": True,
        "data": {
            "freezone_dir": str(freezone_root(project_dir)),
            "default_canvas": {
                "canvas_id": "default",
                "created": default_canvas.created,
                "revision": default_canvas.payload.get("revision"),
            },
        },
    }
