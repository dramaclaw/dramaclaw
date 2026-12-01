"""Local CE task and cancellation port implementations."""

from __future__ import annotations

import asyncio
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import logging
import random
import sqlite3
import threading
import time
from typing import Any

from novelvideo.authz_retry import retry_authz_read
from novelvideo.ports import get_cancellation_store
from novelvideo.ports.authz import AuthzError, detach_authz_error
from novelvideo.ports.tasks import QueuedTask, cancel_key, display_metadata_for_task
from novelvideo.project_context import require_project_home_node
from novelvideo.task_backend.envelope import (
    InvalidTaskEnvelope,
    TaskAuthorityFault,
    TaskAuthorityUnavailable,
)
from novelvideo.task_backend.limits import (
    GlobalLaneQueueLimitExceeded,
    global_lane_concurrency,
    global_lane_queue_limit,
    project_lane_effective_active_limit,
)
from novelvideo.task_backend.queues import QUEUE_KINDS, normalize_queue_kind
from novelvideo.task_backend.run_core import (
    run_project_task_core_sync,
    signed_billing_feature_key,
)
from novelvideo.task_backend.subprocesses import kill_task_processes
from novelvideo.task_owner import current_owner
from novelvideo.task_state import (
    ACTIVE_PROJECT_TASK_STATUSES,
    LANE_EXEMPT_TASK_TYPES,
    TERMINAL_TASK_STATUSES,
    get_task_manager,
)

logger = logging.getLogger(__name__)
_LANE_THREAD = threading.local()
_ORCHESTRATION_POOL = "orchestration"

_AUTHZ_RETRY_MAX_RETRIES = 5
_AUTHZ_RETRY_BASE_DELAY = 2.0
_AUTHZ_RETRY_CAP_DELAY = 60.0
_AUTHZ_RETRY_SLEEP = asyncio.sleep
_AUTHZ_RETRY_RANDOM = random.random


@dataclass
class _InlineLaneJob:
    envelope: dict[str, Any]
    ctx: Any
    manager: Any
    run_task_id: str
    metadata: dict[str, Any]

    @property
    def project_id(self) -> str:
        return str(self.envelope.get("project_id") or "")


@dataclass
class _InlineLane:
    name: str
    concurrency: int
    queue_limit: int
    executor: ThreadPoolExecutor
    queued: deque[_InlineLaneJob] = field(default_factory=deque)
    active: int = 0
    last_started_project_id: str | None = None


class InlineTaskBackend:
    def __init__(self, *, producer=None, consumer=None) -> None:
        self._home_loop: asyncio.AbstractEventLoop | None = None
        from novelvideo.ports.local.video_history import VideoHistoryRecovery

        self._video_history = VideoHistoryRecovery(producer)
        self._producer = producer
        self._consumer = consumer
        self._background_tasks: set[asyncio.Task] = set()
        self._lanes: dict[str, _InlineLane] = {
            lane: _InlineLane(
                name=lane,
                concurrency=global_lane_concurrency(lane),
                queue_limit=global_lane_queue_limit(lane),
                executor=ThreadPoolExecutor(
                    max_workers=global_lane_concurrency(lane),
                    thread_name_prefix=f"inline-{lane}",
                ),
            )
            for lane in sorted(QUEUE_KINDS)
        }
        # Orchestrations wait for child tasks without occupying their execution lanes.
        # A separate bounded pool keeps those children able to run when parents fill it.
        self._lanes[_ORCHESTRATION_POOL] = _InlineLane(
            name=_ORCHESTRATION_POOL,
            concurrency=global_lane_concurrency("default"),
            queue_limit=global_lane_queue_limit("default"),
            executor=ThreadPoolExecutor(
                max_workers=global_lane_concurrency("default"),
                thread_name_prefix="inline-orchestration",
            ),
        )

    def _forward_loop(self) -> asyncio.AbstractEventLoop | None:
        loop = asyncio.get_running_loop()
        if (
            self._home_loop is None or self._home_loop.is_closed()
        ) and not getattr(_LANE_THREAD, "active", False):
            self._home_loop = loop
        if self._home_loop is not None and self._home_loop is not loop:
            return self._home_loop
        return None

    async def enqueue_project_task(
        self,
        ctx,
        *,
        task_type: str,
        product_surface: str,
        queue_kind: str = "default",
        episode: int = 0,
        beat_num: int | None = None,
        scope: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> QueuedTask:
        home_loop = self._forward_loop()
        if home_loop is not None:
            return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(
                self.enqueue_project_task(
                    ctx, task_type=task_type, product_surface=product_surface,
                    queue_kind=queue_kind, episode=episode, beat_num=beat_num,
                    scope=scope, payload=payload,
                ), home_loop,
            ))
        require_project_home_node(ctx, operation="enqueue project task")
        manager = get_task_manager()
        payload = payload or {}
        lane_name = normalize_queue_kind(queue_kind)
        metadata = {
            "backend": "inline",
            "owner": current_owner(),
            "queue_kind": lane_name,
            "project_id": ctx.project_id,
            "product_surface": product_surface,
            **display_metadata_for_task(task_type, payload),
        }
        feature_key = signed_billing_feature_key(payload)
        if feature_key:
            metadata["billing_feature_key"] = feature_key
        project_lane_limit = project_lane_effective_active_limit(
            lane_name,
            eligible_user_count=1,
        )
        state, reserved = manager.reserve_task_for_project(
            ctx,
            task_type,
            episode,
            beat_num=beat_num,
            scope=scope,
            metadata=metadata,
            queue_kind=lane_name,
            project_lane_limit=project_lane_limit,
        )
        if not reserved and state.status in ACTIVE_PROJECT_TASK_STATUSES:
            existing_metadata = state.metadata or {}
            return QueuedTask(
                task_state=state,
                backend=str(existing_metadata.get("backend") or "inline"),
                queue=None,
                celery_id=None,
            )

        envelope = {
            "project_id": ctx.project_id,
            "requester_user_id": ctx.requester_user_id,
            "task_type": task_type,
            "episode": episode,
            "beat_num": beat_num,
            "scope": scope,
            "queue_kind": lane_name,
            "payload": payload,
        }
        if self._producer is not None:
            authz_failure: AuthzError | None = None
            envelope_failed = False
            try:
                signed = await self._producer.sign_top_level(
                    user_id=ctx.requester_user_id,
                    root_task_id=state.task_id,
                    task_type=task_type,
                    project_id=ctx.project_id,
                    payload={
                        "episode": episode,
                        "beat_num": beat_num,
                        "scope": scope,
                        "queue_kind": lane_name,
                        "payload": payload,
                    },
                )
            except AuthzError as exc:
                authz_failure = exc
                signed = None
            except Exception:
                envelope_failed = True
                signed = None
            if authz_failure is not None or envelope_failed or signed is None:
                safe_code = (
                    authz_failure.code
                    if authz_failure is not None
                    else "TASK_ENVELOPE_INVALID"
                )
                manager.fail_task_for_project(
                    ctx,
                    task_type,
                    episode,
                    beat_num=beat_num,
                    scope=scope,
                    error=(
                        str(authz_failure)
                        if authz_failure is not None
                        else "invalid task envelope"
                    ),
                    metadata={"error_code": safe_code},
                    expected_task_id=state.task_id,
                )
                if authz_failure is not None:
                    raise detach_authz_error(authz_failure) from None
                raise InvalidTaskEnvelope from None
            envelope["task_envelope_v2"] = signed.to_dict()
        self._submit_lane_job(
            _InlineLaneJob(
                envelope=envelope,
                ctx=ctx,
                manager=manager,
                run_task_id=state.task_id,
                metadata=metadata,
            )
        )
        manager.update_progress_for_project(
            ctx,
            task_type,
            episode,
            beat_num=beat_num,
            scope=scope,
            progress=0.0,
            current_task="任务已进入队列",
            metadata=metadata,
            status="queued",
            expected_task_id=state.task_id,
        )
        return QueuedTask(task_state=state, backend="inline")

    @staticmethod
    def remember_video_history_ticket(ctx, run_task_id: str, job_id: str) -> None:
        from novelvideo.ports.local.video_history import remember_ticket

        remember_ticket(ctx, run_task_id, job_id)

    async def recover_video_history_tickets(self) -> None:
        await self._video_history.schedule()

    async def drain_video_history_tickets(self, *, stop=False) -> None:
        await self._video_history.drain(stop=stop)

    def lane_snapshot(self) -> dict[str, dict[str, int]]:
        return {
            name: {
                "active": lane.active,
                "queued": len(lane.queued),
                "concurrency": lane.concurrency,
            }
            for name, lane in sorted(self._lanes.items())
        }

    def _submit_lane_job(self, job: _InlineLaneJob) -> None:
        queue_kind = normalize_queue_kind(job.envelope.get("queue_kind"))
        pool_name = (
            _ORCHESTRATION_POOL
            if job.envelope["task_type"] in LANE_EXEMPT_TASK_TYPES
            else queue_kind
        )
        lane = self._lanes[pool_name]
        if lane.active < lane.concurrency:
            self._start_lane_job(lane, job)
            return
        if len(lane.queued) >= lane.queue_limit:
            job.manager.fail_task_for_project(
                job.ctx,
                str(job.envelope["task_type"]),
                int(job.envelope.get("episode") or 0),
                beat_num=job.envelope.get("beat_num"),
                scope=job.envelope.get("scope"),
                error=f"{queue_kind} lane queue is full",
                metadata=job.metadata,
                expected_task_id=job.run_task_id,
            )
            raise GlobalLaneQueueLimitExceeded(
                project_id=job.project_id,
                queue_kind=queue_kind,
                limit=lane.queue_limit,
                queued=len(lane.queued),
            )
        lane.queued.append(job)

    def _start_lane_job(self, lane: _InlineLane, job: _InlineLaneJob) -> None:
        lane.active += 1
        lane.last_started_project_id = job.project_id
        task = asyncio.create_task(self._run_inline(lane, job))
        self._background_tasks.add(task)
        task.add_done_callback(
            lambda done, lane_name=lane.name: self._on_background_task_done(
                done, lane_name
            )
        )

    def _pop_next_lane_job(self, lane: _InlineLane) -> _InlineLaneJob | None:
        if not lane.queued:
            return None
        if len(lane.queued) == 1:
            return lane.queued.popleft()
        for index, job in enumerate(lane.queued):
            if job.project_id != lane.last_started_project_id:
                del lane.queued[index]
                return job
        return lane.queued.popleft()

    def _drain_lane(self, lane_name: str) -> None:
        lane = self._lanes[lane_name]
        while lane.active < lane.concurrency:
            job = self._pop_next_lane_job(lane)
            if job is None:
                return
            self._start_lane_job(lane, job)

    def _remove_queued_task(self, task_id: str) -> bool:
        for lane in self._lanes.values():
            for index, job in enumerate(lane.queued):
                if job.run_task_id == task_id:
                    del lane.queued[index]
                    return True
        return False

    async def _run_inline(
        self,
        lane: _InlineLane,
        job: _InlineLaneJob,
    ) -> None:
        consumer_failure: (
            InvalidTaskEnvelope | TaskAuthorityUnavailable | TaskAuthorityFault | None
        ) = None
        verified = None
        if self._consumer is None:
            consumer_failure = InvalidTaskEnvelope()
        else:
            try:
                verified = await retry_authz_read(
                    lambda: self._consumer.consume(
                        job.envelope,
                        expected_root_task_id=job.run_task_id,
                    ),
                    max_retries=_AUTHZ_RETRY_MAX_RETRIES,
                    base_delay=_AUTHZ_RETRY_BASE_DELAY,
                    cap_delay=_AUTHZ_RETRY_CAP_DELAY,
                    sleep=_AUTHZ_RETRY_SLEEP,
                    random=_AUTHZ_RETRY_RANDOM,
                    call_site="inline_task_consumer",
                    retryable_error_types=(TaskAuthorityUnavailable,),
                )
            except (
                InvalidTaskEnvelope,
                TaskAuthorityUnavailable,
                TaskAuthorityFault,
            ) as exc:
                consumer_failure = exc
        if consumer_failure is not None:
            job.manager.fail_task_for_project(
                job.ctx,
                str(job.envelope.get("task_type") or ""),
                int(job.envelope.get("episode") or 0),
                beat_num=job.envelope.get("beat_num"),
                scope=job.envelope.get("scope"),
                error=str(consumer_failure),
                metadata={"error_code": consumer_failure.code},
                expected_task_id=job.run_task_id,
            )
            return

        def run_in_lane_thread():
            _LANE_THREAD.active = True
            try:
                return run_project_task_core_sync(
                    verified, job.ctx, job.manager,
                    run_task_id=job.run_task_id, metadata=job.metadata,
                )
            finally:
                _LANE_THREAD.active = False

        try:
            await asyncio.get_running_loop().run_in_executor(lane.executor, run_in_lane_thread)
        finally:
            if job.envelope["task_type"] in {"freezone_video_gen", "single_video"}:
                from novelvideo.ports.local.video_history import forget_ticket

                try:
                    state = await asyncio.to_thread(
                        job.manager.get_task_for_project, job.ctx, job.envelope["task_type"],
                        int(job.envelope.get("episode") or 0), beat_num=job.envelope.get("beat_num"),
                        scope=job.envelope.get("scope"),
                    )
                    if (
                        state and state.task_id == job.run_task_id
                        and state.status in TERMINAL_TASK_STATUSES
                    ):
                        await asyncio.to_thread(forget_ticket, job.run_task_id)
                except (OSError, sqlite3.Error):
                    logger.warning("Video history ticket cleanup deferred", exc_info=True)

    def _on_background_task_done(self, task: asyncio.Task, lane_name: str) -> None:
        self._background_tasks.discard(task)
        lane = self._lanes[lane_name]
        lane.active = max(lane.active - 1, 0)
        if task.cancelled():
            self._drain_lane(lane_name)
            return
        try:
            exc = task.exception()
        except Exception:
            logger.exception("Inline project task background runner failed")
            return
        if exc is not None:
            logger.error(
                "Inline project task background runner failed",
                exc_info=(type(exc), exc, exc.__traceback__),
            )
        self._drain_lane(lane_name)

    async def cancel_project_task(
        self,
        ctx,
        task_state,
        *,
        force: bool = False,
        acknowledge_no_refund: bool = False,
    ) -> dict:
        home_loop = self._forward_loop()
        if home_loop is not None:
            return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(
                self.cancel_project_task(
                    ctx, task_state, force=force, acknowledge_no_refund=acknowledge_no_refund,
                ), home_loop,
            ))
        del force, acknowledge_no_refund
        await get_cancellation_store().request_cancel(
            project_id=ctx.project_id,
            task_type=task_state.task_type,
            episode=task_state.episode,
            task_id=task_state.task_id,
            beat_num=task_state.beat_num,
            scope=task_state.scope,
        )
        self._remove_queued_task(task_state.task_id)
        get_task_manager().update_progress_for_project(
            ctx,
            task_state.task_type,
            task_state.episode,
            beat_num=task_state.beat_num,
            scope=task_state.scope,
            progress=task_state.progress,
            current_task="任务已取消",
            status="cancelled",
            expected_task_id=task_state.task_id,
        )
        # taskkill/killpg 是阻塞调用(Windows 上可达秒级),不得占事件循环
        await asyncio.get_running_loop().run_in_executor(
            None, kill_task_processes, task_state.task_id
        )
        return {
            "ok": True,
            "status": "cancelled",
            "refund_eligible": True,
            "refund_status": "not_applicable",
        }


class InMemoryCancellationStore:
    def __init__(self) -> None:
        self._keys: dict[str, float] = {}
        self._lock = threading.Lock()

    async def request_cancel(
        self,
        *,
        project_id: str,
        task_type: str,
        episode: int,
        task_id: str,
        beat_num: int | None = None,
        scope: str | None = None,
        ttl_seconds: int = 86_400,
    ) -> None:
        key = cancel_key(
            project_id=project_id,
            task_type=task_type,
            episode=episode,
            task_id=task_id,
            beat_num=beat_num,
            scope=scope,
        )
        with self._lock:
            self._keys[key] = time.time() + max(int(ttl_seconds), 0)

    async def is_cancel_requested(
        self,
        *,
        project_id: str,
        task_type: str,
        episode: int,
        task_id: str,
        beat_num: int | None = None,
        scope: str | None = None,
    ) -> bool:
        key = cancel_key(
            project_id=project_id,
            task_type=task_type,
            episode=episode,
            task_id=task_id,
            beat_num=beat_num,
            scope=scope,
        )
        with self._lock:
            expires_at = self._keys.get(key)
            if expires_at is None:
                return False
            if expires_at < time.time():
                self._keys.pop(key, None)
                return False
            return True
