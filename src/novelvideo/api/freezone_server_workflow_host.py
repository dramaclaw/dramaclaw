# SPDX-License-Identifier: Elastic-2.0
# Copyright (c) 2026 ClaymoreLab
"""Project-bound in-process API host for server workflow actions."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import contextvars
import json
from copy import deepcopy
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import quote
import uuid

from fastapi import HTTPException
from pydantic import ValidationError
from starlette.responses import Response

from novelvideo.api.schemas import (
    CanvasPayload,
    FreezoneAudioMusicRequest,
    FreezoneAudioSpeechRequest,
    FreezoneGenRequest,
    FreezoneImageTo3GSRequest,
    FreezoneStageAssetAcceptedResponse,
    FreezoneOutpaintRequest,
    FreezoneUpscaleRequest,
    FreezoneTemplateEditRequest,
    FreezoneJobAcceptedResponse,
    FreezoneRecipeCompileRequest,
    FreezoneRecipeCompileResponse,
    FreezoneRecipeTextGenerateResponse,
    FreezoneTextTranslateRequest,
    FreezoneImageToVideoRequest,
    FreezoneKeyframeVideoRequest,
    FreezoneVideoGenRequest,
    FreezoneVideoOmniGenRequest,
    FreezoneVideoEditRequest,
    FreezoneVideoExtendRequest,
    FreezoneVideoUpscaleRequest,
)
from novelvideo.freezone import canvas_store
from novelvideo.freezone.canvas_core_pool import get_canvas_core_pool
from novelvideo.freezone.canvas_ui_locale import recorded_ui_locale
from novelvideo.freezone.workflow_runs import server_workflow_media_link
from novelvideo.freezone.server_workflow_actions import (
    ActionLeaseLost,
    CLEAR_GENERATION,
    ServerActionHttpError,
    WorkflowActionRunner,
)
from novelvideo.ports import get_usage_meter
from novelvideo.project_context import ProjectContext
from novelvideo.shared.failure_signals import sanitize_failure_signal
from novelvideo.task_state import get_task_manager


class InProcessActionHost:
    def __init__(
        self, *, ctx: ProjectContext, canvas_id: str, assert_lease: Callable[[], None],
    ):
        from novelvideo.api.routes import freezone as routes

        self.ctx = ctx
        self.canvas_id = canvas_id
        self.assert_lease = assert_lease
        self._patch_lock = asyncio.Lock()
        self.user = {"id": ctx.requester_user_id, "user_id": ctx.requester_user_id,
                     "username": ctx.requester_username}
        self.canvas_project_dir = routes._canvas_state_project_dir(ctx, Path(ctx.output_dir))
        self.locale = recorded_ui_locale(self.canvas_project_dir) or "zh"

    def lease_held(self) -> bool:
        try:
            self.assert_lease()
        except Exception:
            return False
        return True

    def _assert_write_lease(self) -> None:
        try:
            self.assert_lease()
        except Exception as exc:
            raise ActionLeaseLost() from exc

    async def fail_product_operation(self, operation_id: str) -> None:
        from novelvideo.freezone.agent_product_operations import (
            PENDING_STATUSES,
            finish_agent_product_operation,
            read_agent_product_operation,
            terminalize_undelivered_agent_product_task,
        )

        operation = await asyncio.to_thread(
            read_agent_product_operation, project_dir=Path(self.ctx.state_dir),
            operation_id=operation_id,
        )
        if operation is None or operation.get("status") not in PENDING_STATUSES:
            return
        finished = await asyncio.to_thread(
            finish_agent_product_operation, project_dir=Path(self.ctx.state_dir),
            operation_id=operation_id, outcome="failed", expected_task_id=operation["task_id"],
        )
        await terminalize_undelivered_agent_product_task(ctx=self.ctx, operation=finished)

    async def catalogs(self, *, video: bool = False) -> dict:
        from novelvideo.api.routes import freezone as routes

        catalogs = {"image": await routes._freezone_image_models_data(self.ctx.requester_user_id)}
        if video:
            catalogs["video"] = await routes._freezone_video_models_data(self.ctx.requester_user_id)
            catalogs["camera_templates"] = [{
                "id": template["id"], "label": template.get("name") or template["id"],
                "promptFragment": template.get("prompt") or template.get("name") or template["id"],
                "videoUrl": None,
            } for template in routes.get_video_camera_templates()]
        return catalogs

    async def read_canvas(self) -> dict:
        canvas = await asyncio.to_thread(
            canvas_store.read_canvas, self.canvas_project_dir, self.canvas_id,
        )
        return canvas or {"nodes": [], "edges": []}

    async def patch_node(self, node_id: str, patch: dict) -> None:
        def update(canvas):
            node = next((node for node in canvas["nodes"] if node.get("id") == node_id), None)
            if node is None:
                return False
            data = node.get("data") or {}
            merged = {**data, **patch}
            if merged == data:
                return False
            node["data"] = merged
            return True

        await self._update_canvas(update)

    async def add_nodes(self, nodes: list[dict], edges: list[dict]) -> None:
        def update(canvas):
            def append_new(existing, additions):
                ids = {item["id"] for item in existing}
                appended = []
                for item in additions:
                    if item["id"] not in ids:
                        ids.add(item["id"])
                        appended.append(deepcopy(item))
                existing.extend(appended)
                return bool(appended)

            added_nodes = append_new(canvas["nodes"], nodes)
            added_edges = append_new(canvas["edges"], edges)
            return added_nodes or added_edges

        await self._update_canvas(update)

    async def _update_canvas(self, update: Callable[[dict], bool]) -> None:
        from novelvideo.api.routes import freezone as routes

        self._assert_write_lease()
        build_payload = partial(
            routes._canvas_payload_builder, project=self.ctx.project_id,
            canvas_id=self.canvas_id, user=self.user, ctx=self.ctx,
        )
        after_save = partial(
            routes._after_canvas_save, project=self.ctx.project_id, canvas_id=self.canvas_id,
            canvas_project_dir=self.canvas_project_dir, user=self.user,
        )
        async with self._patch_lock:
            for attempt in range(3):
                canvas = deepcopy(await self.read_canvas())
                if not update(canvas):
                    return
                fields = {key: value for key, value in canvas.items()
                          if key in CanvasPayload.model_fields}
                fields.update(
                    base_revision=canvas.get("revision"),
                    save_source="workflow_result", client_save_id=str(uuid.uuid4()),
                )
                body = CanvasPayload(**fields)
                self._assert_write_lease()
                try:
                    saved = await canvas_store.save_canvas_async(
                        self.canvas_project_dir, self.canvas_id,
                        base_revision=body.base_revision, save_source=body.save_source,
                        client_save_id=body.client_save_id,
                        request_hash=canvas_store.canvas_request_hash(
                            body.model_dump(exclude={"client_save_id"}, exclude_none=True),
                        ),
                        build_payload=build_payload(body),
                    )
                except canvas_store.CanvasRevisionConflict:
                    if attempt == 2:
                        raise
                    continue
                await after_save(body, saved)
                return

    async def request(
        self, method: str, path: str, body: dict, *, media_link: dict[str, str] | None = None,
    ) -> dict:
        from novelvideo.api.routes import freezone as routes

        prefix = f"projects/{quote(self.ctx.project_id, safe='')}/freezone/"
        dispatch = {
            "image-to-3gs": (FreezoneImageTo3GSRequest, FreezoneStageAssetAcceptedResponse,
                             partial(routes.freezone_image_to_3gs, self.ctx.project_id)),
            "outpaint": (FreezoneOutpaintRequest, FreezoneJobAcceptedResponse,
                         partial(routes.freezone_outpaint, self.ctx.project_id)),
            "upscale": (FreezoneUpscaleRequest, FreezoneJobAcceptedResponse,
                        partial(routes.freezone_upscale, self.ctx.project_id)),
            "template-edit": (FreezoneTemplateEditRequest, FreezoneJobAcceptedResponse,
                              partial(routes.freezone_template_edit, self.ctx.project_id)),
            "gen": (FreezoneGenRequest, FreezoneJobAcceptedResponse,
                    partial(routes.freezone_gen, self.ctx.project_id)),
            "video/gen": (FreezoneVideoGenRequest, FreezoneJobAcceptedResponse,
                          partial(routes.freezone_video_gen, self.ctx.project_id)),
            "video/i2v": (FreezoneImageToVideoRequest, FreezoneJobAcceptedResponse,
                          partial(routes.freezone_video_i2v, self.ctx.project_id)),
            "video/keyframes": (FreezoneKeyframeVideoRequest, FreezoneJobAcceptedResponse,
                                partial(routes.freezone_video_keyframes, self.ctx.project_id)),
            "video/omni-gen": (FreezoneVideoOmniGenRequest, FreezoneJobAcceptedResponse,
                               partial(routes.freezone_video_omni_gen, self.ctx.project_id)),
            "video/video-edit": (FreezoneVideoEditRequest, FreezoneJobAcceptedResponse,
                                 partial(routes.freezone_video_edit, self.ctx.project_id)),
            "video/video-extend": (FreezoneVideoExtendRequest, FreezoneJobAcceptedResponse,
                                   partial(routes.freezone_video_extend, self.ctx.project_id)),
            "video/upscale": (FreezoneVideoUpscaleRequest, FreezoneJobAcceptedResponse,
                              partial(routes.freezone_video_upscale, self.ctx.project_id)),
            "audio/speech": (FreezoneAudioSpeechRequest, FreezoneJobAcceptedResponse,
                             partial(routes.freezone_audio_speech, self.ctx.project_id)),
            "audio/eleven-music": (
                FreezoneAudioMusicRequest, FreezoneJobAcceptedResponse,
                partial(routes.freezone_audio_eleven_music, self.ctx.project_id),
            ),
            "text/translate": (FreezoneTextTranslateRequest, FreezoneJobAcceptedResponse,
                               partial(routes.freezone_text_translate, self.ctx.project_id)),
            "freezone/recipes/compile": (
                FreezoneRecipeCompileRequest, FreezoneRecipeCompileResponse,
                routes.compile_freezone_recipe,
            ),
            "freezone/recipes/generate-text": (
                FreezoneRecipeCompileRequest, FreezoneRecipeTextGenerateResponse,
                routes.generate_freezone_recipe_text,
            ),
        }
        key = path[len(prefix):] if path.startswith(prefix) else path
        if method != "POST" or key not in dispatch or not path.startswith((
            prefix, "freezone/recipes/",
        )):
            raise ServerActionHttpError(f"Unsupported action request: {method} {path}")
        request_model, response_model, handler = dispatch[key]
        try:
            parsed = request_model(**body)
        except ValidationError as exc:
            raise ServerActionHttpError(f"HTTP 422: {exc}", status_code=422) from exc

        async def request_in_usage_context():
            get_usage_meter().clear_llm_usage_context()
            with server_workflow_media_link(media_link):
                return await handler(parsed, self.user)

        try:
            response = await asyncio.create_task(
                request_in_usage_context(), context=contextvars.copy_context(),
            )
        except HTTPException as exc:
            detail = exc.detail
            if isinstance(detail, dict):
                detail = detail.get("message") or detail.get("code") or str(detail)
            raise ServerActionHttpError(
                f"HTTP {exc.status_code}: {detail}", status_code=exc.status_code,
                info=self._error_info(exc.status_code, exc.detail),
            ) from exc
        if isinstance(response, Response):
            status = response.status_code
            response = json.loads(response.body)
            if status >= 400:
                message = response.get("error") or response.get("message") or response.get("code")
                raise ServerActionHttpError(
                    f"HTTP {status}: {message}", status_code=status,
                    info=self._error_info(status, response),
                )
        return response_model.model_validate(response).model_dump()["data"]

    @staticmethod
    def _error_info(status: int, detail) -> dict:
        body = detail if isinstance(detail, dict) else {"message": str(detail)}
        message = body.get("error") or body.get("message") or body.get("code") or str(detail)
        return {
            "name": "HttpError", "message": message, "status": status,
            "display": message, "details": body.get("details"),
            "requestId": body.get("request_id"),
            "referenceIssues": body.get("reference_issues") or [],
        }

    async def task_status(self, task: dict) -> dict | None:
        state = await asyncio.to_thread(
            get_task_manager().get_task_for_project, self.ctx, task["task_type"], 0,
            beat_num=None, scope=task["job_id"],
        )
        receipt_task_id = task.get("receipt_task_id")
        if state is None or (receipt_task_id and state.task_id != receipt_task_id):
            if task["task_type"] == "freezone_video_gen" and task.get("node_id"):
                from novelvideo.freezone.workflow_video_receipts import archived_video_status

                archived = await asyncio.to_thread(
                    archived_video_status, self.ctx, self.canvas_id, task, get_task_manager(),
                    include_pending=not task.get("awaiting_reconciliation"),
                )
                if archived is None and state is not None:
                    # The key now resolves to a different task generation.
                    return {"status": "running", "awaiting_reconciliation": True,
                            "receipt_task_id": receipt_task_id}
                return archived
            return None
        metadata = getattr(state, "metadata", None) or {}
        signal = sanitize_failure_signal(metadata)
        awaiting_receipt = (
            state.status == "running" and metadata.get("error_code") == "VIDEO_SUBMISSION_UNKNOWN"
            and metadata.get("settlement_status") == "awaiting_reconciliation"
        )
        return {
            "status": state.status, "result": state.result, "error": state.error,
            **({"awaiting_reconciliation": True, "receipt_task_id": getattr(state, "task_id", None)}
               if awaiting_receipt else {}),
            **({"signal": signal} if signal else {}),
        }

    async def job_result(self, task: dict) -> dict | None:
        from novelvideo.api.routes import freezone as routes

        try:
            result = await routes.freezone_job_result(
                self.ctx.project_id, task["task_type"], task["job_id"], self.user,
            )
        except HTTPException:
            return None
        return result.get("data")

    async def job_result_url(self, task: dict) -> str | None:
        result = await self.job_result(task)
        return result.get("url") if result else None

    async def lane_capacity(self, lane: str) -> int | None:
        from novelvideo.api.routes.tasks import get_project_task_limits

        response = await get_project_task_limits(self.ctx.project_id, self.user)
        limits = response["data"].get(lane, {})
        remaining = [limits[key] for key in ("remaining", "user_remaining")
                     if limits.get(key) is not None]
        return min(remaining) if remaining else None


def build_server_action_runner(
    *, ctx: ProjectContext, run: dict, runner_id: str, assert_lease: Callable[[], None],
) -> WorkflowActionRunner:
    async def core_call(op: str, payload: dict) -> Any:
        return await asyncio.to_thread(get_canvas_core_pool().call_value, op, payload)

    return WorkflowActionRunner(
        host=InProcessActionHost(ctx=ctx, canvas_id=run["canvas_id"], assert_lease=assert_lease),
        project_id=ctx.project_id, canvas_id=run["canvas_id"], run_id=run["run_id"],
        core_call=core_call,
    )


async def clear_server_generation_markers(
    *, ctx: ProjectContext, canvas_id: str, run_id: str,
) -> None:
    host = InProcessActionHost(ctx=ctx, canvas_id=canvas_id, assert_lease=lambda: None)
    canvas = await host.read_canvas()
    for node in canvas["nodes"]:
        if (node.get("data") or {}).get("generationRunId") == run_id:
            await host.patch_node(node["id"], dict(CLEAR_GENERATION))
