"""Standalone ASGI app for the 2.0 REST API."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import threading
import time
from collections import Counter
from contextlib import suppress
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from novelvideo.api import OPENAPI_TAGS, api_router, register_verification_routes
from novelvideo.api.auth import get_api_user
from novelvideo.api.routes.files import preview_project_media_file
from novelvideo.ports.authz import AuthzError, authz_error_payload
from novelvideo.shared.billing_errors import (
    BILLING_RULE_NOT_CONFIGURED_MESSAGE,
    INSUFFICIENT_CREDITS_MESSAGE,
    BillingError,
    BillingRuleNotConfiguredError,
    InsufficientCreditsError,
    billing_error_payload,
    billing_rule_not_configured_payload,
    insufficient_credits_payload,
)
from novelvideo.shared.api_coverage import mount_api_coverage_middleware
from novelvideo.task_backend.limit_logging import log_task_limit_rejection
from novelvideo.task_backend.limits import (
    ChannelTaskLimitExceeded,
    GlobalLaneQueueLimitExceeded,
    ProjectTaskLimitExceeded,
    ProjectUserTaskLimitExceeded,
    UserTaskLimitExceeded,
)
from novelvideo.utils.upload_safety import MAX_PROJECT_UPLOAD_BYTES

logger = logging.getLogger("novelvideo.api.app")

# Per durability plan §N: reject oversized request bodies before they
# reach a handler. 5 MB covers the largest legitimate freezone canvas
# (50k nodes × ~80 bytes JSON each) with comfortable headroom; anything
# bigger is almost certainly a runaway client / DoS attempt.
MAX_REQUEST_BODY_BYTES = 5 * 1024 * 1024
MAX_UPLOAD_REQUEST_BODY_BYTES = MAX_PROJECT_UPLOAD_BYTES
_FREEZONE_UPLOAD_PATH = re.compile(r"/api/v1/projects/[^/]+/freezone/upload")
_RESOURCE_REQUEST_COUNTS: Counter[str] = Counter()
_RESOURCE_REQUEST_TOTAL = 0
_RESOURCE_REQUEST_LOCK = threading.Lock()


async def _resume_director_auto_best_effort(application: FastAPI) -> None:
    """Keep the additive Auto coordinator outside the core API startup boundary."""

    try:
        from novelvideo.chat.director_auto import (
            coordinator as director_auto_coordinator,
        )

        await director_auto_coordinator.resume()
    except Exception as exc:
        application.state.director_auto_available = False
        application.state.director_auto_startup_error = str(exc)
        logger.exception("Director Auto recovery failed (non-fatal)")
    else:
        application.state.director_auto_available = True
        application.state.director_auto_startup_error = ""


def _start_codex_turn_sweeper(application: FastAPI) -> None:
    from novelvideo.chat.service import _configured_chat_backend, run_codex_turn_sweeper

    if _configured_chat_backend() == "codex":
        application.state.codex_turn_sweeper = asyncio.create_task(
            run_codex_turn_sweeper(), name="codex-turn-sweeper"
        )


async def _stop_codex_turn_sweeper(application: FastAPI) -> None:
    sweeper = getattr(application.state, "codex_turn_sweeper", None)
    if sweeper is not None:
        sweeper.cancel()
        with suppress(asyncio.CancelledError):
            await sweeper


def _start_server_workflow_sweeper(application: FastAPI) -> None:
    from novelvideo.freezone.server_workflow_index import run_server_workflow_sweeper
    from novelvideo.ports import get_project_registry

    from novelvideo.ports.project import workflow_recovery_project_pager

    workflow_recovery_project_pager(get_project_registry())
    application.state.server_workflow_sweeper = asyncio.create_task(
        run_server_workflow_sweeper(), name="server-workflow-sweeper",
    )


async def _stop_server_workflow_sweeper(application: FastAPI) -> None:
    from novelvideo.ports import get_task_backend
    from novelvideo.ports.registry import PortNotRegistered

    sweeper = getattr(application.state, "server_workflow_sweeper", None)
    if sweeper is not None:
        sweeper.cancel()
        try:
            with suppress(asyncio.CancelledError):
                await sweeper
        finally:
            with suppress(PortNotRegistered):
                drain = getattr(get_task_backend(), "drain_video_history_tickets", None)
                if drain is not None:
                    await drain(stop=True)


def _request_body_limit(request: Request) -> int:
    content_type = request.headers.get("content-type", "").lower()
    if request.url.path == "/api/v1/chat/uploads" and "multipart/form-data" in content_type:
        return MAX_UPLOAD_REQUEST_BODY_BYTES
    if (
        request.url.path.startswith("/api/v1/projects/")
        and (
            request.url.path.endswith("/upload")
            or request.url.path.endswith("/reference-file-upload")
        )
        and "multipart/form-data" in content_type
    ):
        return MAX_UPLOAD_REQUEST_BODY_BYTES
    return MAX_REQUEST_BODY_BYTES


class _UploadBodyTooLarge(HTTPException, OSError):
    # OSError triggers multipart spool cleanup. HTTPException preserves the
    # status and detail through FastAPI's body parsing and exception handling.
    def __init__(self, limit: int, received: int) -> None:
        super().__init__(status_code=413, detail={
            "code": "canvas_payload_too_large",
            "field": "body",
            "limit": limit,
            "got": received,
        })


class _FreezoneUploadBodyLimit:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or not _FREEZONE_UPLOAD_PATH.fullmatch(scope["path"])
        ):
            await self.app(scope, receive, send)
            return

        limit = _request_body_limit(Request(scope))
        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise _UploadBodyTooLarge(limit, received)
            return message

        await self.app(scope, limited_receive, send)


def _is_freezone_audio_voice_upload(request: Request) -> bool:
    return (
        request.method.upper() == "POST"
        and request.url.path.startswith("/api/v1/projects/")
        and request.url.path.endswith("/freezone/audio/voices")
    )


def _resource_request_key(path: str) -> str | None:
    if path.startswith("/api/v1/public-stories/") and "/media/" in path:
        return path
    if path.startswith("/static/"):
        return path

    if not path.startswith("/api/v1/projects/"):
        return None

    parts = path.split("/")
    if len(parts) >= 6 and parts[4] in {"media", "files"}:
        return path
    return None


def _record_resource_request(resource_key: str) -> tuple[int, int]:
    global _RESOURCE_REQUEST_TOTAL
    with _RESOURCE_REQUEST_LOCK:
        _RESOURCE_REQUEST_TOTAL += 1
        _RESOURCE_REQUEST_COUNTS[resource_key] += 1
        return _RESOURCE_REQUEST_TOTAL, _RESOURCE_REQUEST_COUNTS[resource_key]


def _redact_canvas_core_url(url: str) -> str:
    return re.sub(r"^((?:[^/?#]*://|//)?)[^/?#]*@", r"\1***@", url)


async def _warm_canvas_core(pool, *, remote: bool = False) -> None:
    from novelvideo.freezone.canvas_core_pool import CanvasCoreError

    try:
        await asyncio.to_thread(pool.warm)
    except CanvasCoreError as exc:
        if remote:
            cause = f" cause={str(exc.__cause__)!r}" if exc.__cause__ is not None else ""
            logger.warning(
                "canvas_core warm failed code=%s address=%s: %s%s",
                exc.code, pool.base_url, exc, cause,
            )
        else:
            logger.warning("canvas_core warm failed code=%s", exc.code)


def create_app() -> FastAPI:
    from novelvideo.freezone.agent_canvas_config import validate_agent_canvas_config

    validate_agent_canvas_config()
    register_verification_routes()

    application = FastAPI(title="NovelVideo API", openapi_tags=OPENAPI_TAGS)
    mount_api_coverage_middleware(application)
    # Later HTTP middleware wraps this limiter, so the routing exception
    # handler converts the refusal before it reaches their task groups.
    from novelvideo.freezone.library_task_inputs import LibraryRequestMiddleware

    application.add_middleware(LibraryRequestMiddleware)
    application.add_middleware(_FreezoneUploadBodyLimit)

    @application.exception_handler(ProjectTaskLimitExceeded)
    async def _project_task_limit_exceeded(
        request: Request,
        exc: ProjectTaskLimitExceeded,
    ) -> JSONResponse:
        _ = request
        log_task_limit_rejection(exc, limit_scope="project")
        return JSONResponse(
            status_code=429,
            content={
                "ok": False,
                "error": f"当前项目 {exc.queue_kind} 队列任务已满，请等待已有任务完成后再提交",
                "data": {
                    "project_id": exc.project_id,
                    "queue_kind": exc.queue_kind,
                    "limit": exc.limit,
                    "active": exc.active,
                    "limit_scope": "project",
                },
            },
        )

    @application.exception_handler(ProjectUserTaskLimitExceeded)
    async def _project_user_task_limit_exceeded(
        request: Request,
        exc: ProjectUserTaskLimitExceeded,
    ) -> JSONResponse:
        _ = request
        log_task_limit_rejection(exc, limit_scope="user")
        return JSONResponse(
            status_code=429,
            content={
                "ok": False,
                "error": (
                    f"你在当前项目 {exc.queue_kind} 队列任务已满，"
                    "请等待自己的任务完成后再提交"
                ),
                "data": {
                    "project_id": exc.project_id,
                    "requester_user_id": exc.requester_user_id,
                    "queue_kind": exc.queue_kind,
                    "limit": exc.limit,
                    "active": exc.active,
                    "limit_scope": "user",
                },
            },
        )

    @application.exception_handler(GlobalLaneQueueLimitExceeded)
    async def _global_lane_queue_limit_exceeded(
        request: Request,
        exc: GlobalLaneQueueLimitExceeded,
    ) -> JSONResponse:
        _ = request
        log_task_limit_rejection(exc, limit_scope="global_lane_queue")
        return JSONResponse(
            status_code=429,
            content={
                "ok": False,
                "error": f"当前节点 {exc.queue_kind} 队列已满，请稍后再提交",
                "data": {
                    "project_id": exc.project_id,
                    "queue_kind": exc.queue_kind,
                    "limit": exc.limit,
                    "queued": exc.queued,
                    "limit_scope": "global_lane_queue",
                },
            },
        )

    @application.exception_handler(ChannelTaskLimitExceeded)
    async def _channel_task_limit_exceeded(
        request: Request,
        exc: ChannelTaskLimitExceeded,
    ) -> JSONResponse:
        _ = request
        limit_scope = "platform" if exc.scope_kind == "platform" else "channel"
        log_task_limit_rejection(exc, limit_scope=limit_scope)
        if exc.scope_kind == "platform":
            # 共享池(``org_id is None``)拦下的是不归属任何渠道的请求,对他们
            # 说"渠道"没有对应概念;而池子是全平台共享的,"等待已有任务完成"
            # 也无从等起 —— 撞闸的人自己可能一个任务都没在跑。
            message = f"当前平台 {exc.queue_kind} 队列任务已满，请稍后再试"
        else:
            message = (
                f"当前渠道 {exc.queue_kind} 队列任务已满，请等待已有任务完成后再提交"
            )
        return JSONResponse(
            status_code=429,
            content={
                "ok": False,
                "error": message,
                "data": {
                    "scope_kind": exc.scope_kind,
                    "org_id": exc.org_id,
                    "queue_kind": exc.queue_kind,
                    "limit": exc.limit,
                    "active": exc.active,
                    "limit_scope": limit_scope,
                },
            },
        )

    @application.exception_handler(UserTaskLimitExceeded)
    async def _user_task_limit_exceeded(
        request: Request,
        exc: UserTaskLimitExceeded,
    ) -> JSONResponse:
        _ = request
        log_task_limit_rejection(exc, limit_scope="user")
        return JSONResponse(
            status_code=429,
            content={
                "ok": False,
                "error": (
                    f"你在 {exc.queue_kind} 队列的在途任务已满，"
                    "请等待自己的任务完成后再提交"
                ),
                "data": {
                    "requester_user_id": exc.requester_user_id,
                    "queue_kind": exc.queue_kind,
                    "limit": exc.limit,
                    "active": exc.active,
                    "limit_scope": "user",
                },
            },
        )

    @application.exception_handler(InsufficientCreditsError)
    async def _insufficient_credits(
        request: Request,
        exc: InsufficientCreditsError,
    ) -> JSONResponse:
        _ = request
        payload = insufficient_credits_payload(exc)
        return JSONResponse(
            status_code=402,
            content={
                "ok": False,
                "error": INSUFFICIENT_CREDITS_MESSAGE,
                "data": payload,
            },
        )

    @application.exception_handler(BillingRuleNotConfiguredError)
    async def _billing_rule_not_configured(
        request: Request,
        exc: BillingRuleNotConfiguredError,
    ) -> JSONResponse:
        _ = request
        return JSONResponse(
            status_code=409,
            content={
                "ok": False,
                "error": BILLING_RULE_NOT_CONFIGURED_MESSAGE,
                "data": billing_rule_not_configured_payload(exc),
            },
        )

    @application.exception_handler(BillingError)
    async def _billing_error(
        request: Request,
        exc: BillingError,
    ) -> JSONResponse:
        _ = request
        return JSONResponse(
            status_code=exc.http_status,
            content={
                "ok": False,
                "error": exc.user_message,
                "data": billing_error_payload(exc),
            },
        )

    @application.exception_handler(AuthzError)
    async def _authz_error(
        request: Request,
        exc: AuthzError,
    ) -> JSONResponse:
        # Without this handler the denial escaped to Starlette's
        # ServerErrorMiddleware, which answers text/plain 500 — no machine code
        # for the frontend and, because nothing on this path logged, no trace
        # for whoever triages it.
        logger.warning(
            "organization authorization denied: code=%s status=%s method=%s path=%s",
            exc.code,
            exc.http_status,
            request.method,
            request.url.path,
        )
        return JSONResponse(
            status_code=exc.http_status,
            content={
                "ok": False,
                "error": exc.user_message,
                "data": authz_error_payload(exc),
            },
        )

    @application.middleware("http")
    async def _limit_body_size(request: Request, call_next):
        cl = request.headers.get("content-length")
        if cl:
            try:
                limit = _request_body_limit(request)
                if int(cl) > limit:
                    if _is_freezone_audio_voice_upload(request):
                        return JSONResponse(
                            status_code=200,
                            content={
                                "ok": False,
                                "error": "参考音频超过 5MB 上限，请压缩或裁剪后重新上传",
                                "data": {
                                    "code": "freezone_audio_voice_too_large",
                                    "field": "file",
                                    "limit": limit,
                                    "got": int(cl),
                                },
                            },
                        )
                    return JSONResponse(
                        status_code=413,
                        content={
                            "detail": {
                                "code": "canvas_payload_too_large",
                                "field": "body",
                                "limit": limit,
                                "got": int(cl),
                            }
                        },
                    )
            except ValueError:
                pass
        return await call_next(request)

    @application.middleware("http")
    async def _log_resource_requests(request: Request, call_next):
        resource_key = _resource_request_key(request.url.path)
        if resource_key is None:
            return await call_next(request)

        started_at = time.perf_counter()
        response = await call_next(request)
        duration_ms = (time.perf_counter() - started_at) * 1000
        total_count, same_resource_count = _record_resource_request(resource_key)

        query = "[redacted]" if "upload_ticket" in request.query_params else request.url.query
        range_header = request.headers.get("range", "")
        content_length = response.headers.get("content-length", "")
        content_type = response.headers.get("content-type", "")
        logger.info(
            "resource request total=%s same_resource=%s method=%s status=%s "
            "duration_ms=%.1f path=%s query=%s range=%s bytes=%s content_type=%s",
            total_count,
            same_resource_count,
            request.method,
            response.status_code,
            duration_ms,
            resource_key,
            query or "-",
            range_header or "-",
            content_length or "-",
            content_type or "-",
        )
        return response

    @application.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @application.on_event("startup")
    async def startup() -> None:
        from novelvideo.freezone.agent_canvas_config import agent_canvas_executor
        from novelvideo.freezone.canvas_core_pool import (
            canvas_core_unavailable_reason,
            get_canvas_core_pool,
        )
        from novelvideo.freezone.canvas_links import warn_if_public_origin_invalid

        warn_if_public_origin_invalid()
        service_url = os.environ.get("DRAMACLAW_CANVAS_CORE_URL", "").strip()
        remote = bool(service_url)
        reason = canvas_core_unavailable_reason()
        if reason:
            address = f" address={_redact_canvas_core_url(service_url)!r}" if remote else ""
            logger.warning(
                "canvas_core unavailable: %s Canvas creation and server canvas commands "
                "will fail until this is fixed.%s", reason, address,
            )
        if (remote and not reason) or (not remote and agent_canvas_executor() == "server"):
            pool = get_canvas_core_pool()
            application.state.canvas_core_pool = pool
            application.state.canvas_core_warm_task = asyncio.create_task(
                _warm_canvas_core(pool, remote=remote)
            )
        try:
            from novelvideo.ports.registry import ensure_bootstrap, get_port

            ensure_bootstrap()
            await get_port("lifecycle").on_startup(register_as_worker=True)

            from novelvideo.official_media_catalog_remote import (
                run_official_media_catalog_updater,
            )
            from novelvideo.shared.runtime_env import is_ce_effective

            if is_ce_effective():
                application.state.official_media_catalog_updater = (
                    asyncio.create_task(
                        run_official_media_catalog_updater(),
                        name="official-media-catalog-updater",
                    )
                )

        except Exception:
            logger.exception("API startup failed while connecting to control-plane")
            raise

        await _resume_director_auto_best_effort(application)

        from novelvideo.api.workflow_reads import observe_workflow_event_loop

        application.state.workflow_event_loop_observer = asyncio.create_task(
            observe_workflow_event_loop(), name="workflow-event-loop-observer"
        )
        _start_codex_turn_sweeper(application)
        _start_server_workflow_sweeper(application)

    @application.on_event("shutdown")
    async def shutdown() -> None:
        from novelvideo.ports.registry import PortNotRegistered, get_port

        await _stop_server_workflow_sweeper(application)
        await _stop_codex_turn_sweeper(application)

        pool = getattr(application.state, "canvas_core_pool", None)
        if pool is not None:
            await asyncio.to_thread(pool.close)
            await application.state.canvas_core_warm_task

        observer = getattr(application.state, "workflow_event_loop_observer", None)
        if observer is not None:
            observer.cancel()
            with suppress(asyncio.CancelledError):
                await observer

        from novelvideo.api.workflow_reads import shutdown_workflow_reads

        await shutdown_workflow_reads()

        updater = getattr(application.state, "official_media_catalog_updater", None)
        if updater is not None:
            updater.cancel()
            with suppress(asyncio.CancelledError):
                await updater

        from novelvideo.chat.director_auto import coordinator as director_auto_coordinator

        await director_auto_coordinator.shutdown()

        from novelvideo.piko.backend import world_hub as piko_world_hub

        close_piko_world = getattr(piko_world_hub, "close", None)
        if close_piko_world is not None:
            await close_piko_world()

        try:
            lifecycle = get_port("lifecycle")
        except PortNotRegistered:
            return
        await lifecycle.on_shutdown()

    application.include_router(api_router)

    from novelvideo.api import remote_mcp

    remote_mcp.mount(application)

    @application.get(
        "/static/projects/{project}/{file_path:path}", include_in_schema=False
    )
    async def static_project_media(
        project: str,
        file_path: str,
        request: Request,
        st_thumb: str | None = None,
        user: dict = Depends(get_api_user),
    ):
        return await preview_project_media_file(
            project, file_path, user, st_thumb=st_thumb, request=request
        )

    @application.get("/static/{legacy_path:path}", include_in_schema=False)
    async def legacy_static_media(legacy_path: str):
        _ = legacy_path
        return PlainTextResponse(
            "legacy static path; use /static/projects/<project_id>/...\n",
            status_code=410,
        )

    # 原生/便携部署(无 nginx)时由后端直接伺服 SPA:设 DRAMACLAW_FRONTEND_DIST
    # 指向前端构建产物目录才挂载;Docker/EE 路径不设该变量,行为不变。
    # 挂在所有路由之后,/api、/healthz、/static 仍然优先命中。
    frontend_dist = os.environ.get("DRAMACLAW_FRONTEND_DIST", "").strip()
    if frontend_dist and Path(frontend_dist).is_dir():
        from fastapi.staticfiles import StaticFiles
        from starlette.exceptions import HTTPException as _StarletteHTTPException

        class _SpaStaticFiles(StaticFiles):
            """SPA fallback: unknown extensionless paths serve index.html.

            StaticFiles 未命中时 raise HTTPException(404)(仅 dist 含 404.html
            时才返回 404 响应),回落必须捕获异常;带扩展名的缺失资产照常 404。

            同时显式声明缓存策略:外壳 HTML 必须每次回源校验,否则桌面端
            自动升级后浏览器会继续用缓存里的旧 index.html,而它引用的
            哈希资产已被新版本替换 —— 入口 JS 404,窗口只剩底色(黑屏)。
            构建产物 /assets/ 带内容哈希,可以长期 immutable。
            """

            SHELL_CACHE_CONTROL = "no-cache"
            ASSET_CACHE_CONTROL = "public, max-age=31536000, immutable"
            # 长期缓存只给真实内容;跳转/错误响应一旦被 immutable 固化,
            # URL 不变就再也刷不掉。
            ASSET_ERROR_CACHE_CONTROL = "no-store"
            _CACHEABLE_ASSET_STATUSES = frozenset({200, 206, 304})

            @classmethod
            def _with_cache_control(cls, response, request_path: str):
                # StaticFiles hands us an OS-normalized path ("assets\app.js" on
                # Windows), so compare on a POSIX separator.
                clean_path = str(request_path or "").replace("\\", "/").lstrip("/")
                if clean_path.startswith("assets/"):
                    if response.status_code in cls._CACHEABLE_ASSET_STATUSES:
                        cache_control = cls.ASSET_CACHE_CONTROL
                    else:
                        cache_control = cls.ASSET_ERROR_CACHE_CONTROL
                    response.headers.setdefault("Cache-Control", cache_control)
                else:
                    response.headers.setdefault("Cache-Control", cls.SHELL_CACHE_CONTROL)
                return response

            async def get_response(self, path: str, scope):  # type: ignore[override]
                try:
                    response = await super().get_response(path, scope)
                except _StarletteHTTPException as exc:
                    if exc.status_code == 404 and "." not in Path(path).name:
                        response = await super().get_response("index.html", scope)
                        return self._with_cache_control(response, "index.html")
                    raise
                return self._with_cache_control(response, path)

        application.mount(
            "/", _SpaStaticFiles(directory=frontend_dist, html=True), name="spa"
        )

    return application


app = create_app()
