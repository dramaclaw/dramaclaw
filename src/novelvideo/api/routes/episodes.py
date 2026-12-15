"""分集列表 & 规划 & 身份端点。"""

import asyncio
import logging
import os
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends
from starlette.concurrency import run_in_threadpool

from novelvideo.knowledge_pipeline import LegacyProjectReimportRequired, is_cognee_legacy
from novelvideo.api.auth import get_api_user
from novelvideo.api.chapter_preview import build_chapter_preview
from novelvideo.api.deps import (
    make_cognee_store,
    make_cognee_store_for_context,
    make_sqlite_store,
    make_sqlite_store_for_context,
    make_static_url_for_context,
    resolve_project_scope,
    sqlite_store_for_context_scope,
    sqlite_store_scope,
)
from novelvideo.api.schemas import EpisodePlanRequest, EpisodeUpdate, InsertManualShotRequest
from novelvideo.novel_source import (
    has_imported_novel,
    novel_import_required_response,
    resolve_uploaded_novel_filename,
)
from novelvideo.identity_prerequisites import (
    IdentityCharactersBuildingError,
    IdentityPlanningPrerequisiteError,
    identity_prerequisite_response,
    require_identity_characters,
)
from novelvideo.knowledge_pipeline import (
    KnowledgePipelineUnsupported,
)
from novelvideo.ports import get_task_backend, get_usage_meter
from novelvideo.project_config import load_project_config_file_from_state_dir
from novelvideo.scene_prerequisites import (
    SceneCatalogBuildingError,
    scene_prerequisite_response,
)
from novelvideo.task_identity import project_task_state_key
from novelvideo.task_state import ACTIVE_PROJECT_TASK_STATUSES, get_task_manager

logger = logging.getLogger("novelvideo.api.episodes")

router = APIRouter()
AssetCompiler = None


def _dir_entry_names(directory: "Path") -> set[str]:
    """目录里的文件名集合；目录不存在/不可读时当空。"""
    try:
        return set(os.listdir(directory))
    except OSError:
        return set()

_EPISODE_ASSET_PLANNER_TASKS = {
    "scene": ("episode_scene_planner", "场景"),
    "prop": ("episode_prop_planner", "道具"),
}


def _dump_episode_items(items):
    data = []
    for item in items or []:
        if hasattr(item, "model_dump"):
            data.append(item.model_dump())
        elif isinstance(item, dict):
            data.append(dict(item))
    return data


def _episode_detail_payload(ep, episode_num: int) -> dict:
    content_summary = getattr(ep, "content_summary", "") or getattr(ep, "summary", "") or ""
    return {
        "number": getattr(ep, "number", episode_num),
        "title": getattr(ep, "title", "") or "",
        "summary": content_summary,
        "raw_content": getattr(ep, "raw_content", "") or "",
        "beat_source_text": getattr(ep, "beat_source_text", "") or "",
        "content_summary": content_summary,
        "character_names": list(getattr(ep, "character_names", []) or []),
        "key_events": list(getattr(ep, "key_events", []) or []),
        "cliffhanger": getattr(ep, "cliffhanger", "") or "",
        "identity_ids": list(getattr(ep, "identity_ids", []) or []),
        "identity_default_map": dict(getattr(ep, "identity_default_map", {}) or {}),
        "scene_menu": _dump_episode_items(getattr(ep, "scene_menu", []) or []),
        "prop_menu": _dump_episode_items(getattr(ep, "prop_menu", []) or []),
    }


def _asset_compiler_cls():
    global AssetCompiler
    if AssetCompiler is None:
        from novelvideo.agents.asset_compiler import AssetCompiler as LoadedAssetCompiler

        AssetCompiler = LoadedAssetCompiler
    return AssetCompiler


def _episode_asset_task_scope(asset_kind: str, episode_num: int) -> str:
    return f"{asset_kind}_run_ep{int(episode_num):03d}"


def _find_episode(episodes, episode_num: int):
    for ep in episodes or []:
        if getattr(ep, "number", None) == episode_num:
            return ep
    return None


async def _plan_episode_assets(
    project: str,
    episode_num: int,
    asset_kind: str,
    user: dict,
):
    resolved = await resolve_project_scope(project, user, required_role="editor")
    await get_usage_meter().set_project_llm_usage_context(
        username=resolved.username,
        project_name=resolved.project_name,
        resource_kind="script",
    )

    store = (
        await make_cognee_store_for_context(resolved.ctx)
        if resolved.ctx
        else await make_cognee_store(resolved.username, resolved.project_name)
    )
    if store is None:
        return {"ok": False, "error": "CogneeStore initialization failed"}

    await store.load_graph_state()
    episode = _find_episode(store.get_all_episodes(), episode_num)
    if episode is None:
        return {"ok": False, "error": f"Episode {episode_num} not found"}

    logs: list[str] = []

    def log_fn(message: str) -> None:
        logs.append(message)

    compiler = _asset_compiler_cls()(store)
    state_dir = str(getattr(store, "state_dir", "") or "")
    project_config = (
        load_project_config_file_from_state_dir(state_dir)
        if state_dir
        else {}
    )
    compiler.spine_template = str(project_config.get("spine_template") or "drama")
    try:
        if asset_kind == "scene":
            scene_menu, new_count = await compiler.compile_episode_scenes(episode, on_log=log_fn)
            episode = _find_episode(store.get_all_episodes(), episode_num) or episode
            scene_menu_data = _dump_episode_items(scene_menu)
            return {
                "ok": True,
                "data": {
                    "kind": "scene",
                    "total_count": len(scene_menu_data),
                    "new_count": new_count,
                    "scene_menu": scene_menu_data,
                    "episode": _episode_detail_payload(episode, episode_num),
                    "logs": logs,
                },
            }

        if asset_kind == "prop":
            from novelvideo.services.prop_promotion_service import (
                promote_episode_props_to_global,
            )

            prop_menu = await compiler.compile_episode_props(episode, on_log=log_fn)
            promoted_props = await promote_episode_props_to_global(store, prop_menu)
            episode = _find_episode(store.get_all_episodes(), episode_num) or episode
            prop_menu_data = _dump_episode_items(prop_menu)
            return {
                "ok": True,
                "data": {
                    "kind": "prop",
                    "total_count": len(prop_menu_data),
                    "auto_promoted_props": promoted_props,
                    "prop_menu": prop_menu_data,
                    "episode": _episode_detail_payload(episode, episode_num),
                    "logs": logs,
                },
            }
    except ValueError as e:
        return {"ok": False, "error": str(e)}

    return {"ok": False, "error": f"Unknown asset planning kind: {asset_kind}"}


async def _enqueue_episode_asset_planner(
    project: str,
    episode_num: int,
    asset_kind: str,
    user: dict,
) -> dict:
    task_info = _EPISODE_ASSET_PLANNER_TASKS.get(asset_kind)
    if task_info is None:
        return {"ok": False, "error": f"Unknown asset planning kind: {asset_kind}"}
    task_type, label = task_info
    resolved = await resolve_project_scope(project, user, required_role="editor")
    if resolved.ctx is None:
        return await _plan_episode_assets(
            project=project,
            episode_num=episode_num,
            asset_kind=asset_kind,
            user=user,
        )
    if asset_kind == "scene":
        build_task = await run_in_threadpool(
            get_task_manager().get_task_for_project,
            resolved.ctx,
            "build_scenes",
            0,
        )
        if build_task is not None and build_task.status in ACTIVE_PROJECT_TASK_STATUSES:
            return scene_prerequisite_response(SceneCatalogBuildingError())
    task_scope = _episode_asset_task_scope(asset_kind, episode_num)
    queued = await get_task_backend().enqueue_project_task(
        resolved.ctx,
        product_surface="mainline",
        task_type=task_type,
        queue_kind="default",
        episode=episode_num,
        scope=task_scope,
        payload={"episode": episode_num, "asset_kind": asset_kind},
    )
    return {
        "ok": True,
        "task_type": task_type,
        "scope": task_scope,
        "task_id": queued.task_state.task_id,
        "task_key": project_task_state_key(
            task_type,
            resolved.ctx.project_id,
            episode_num,
            scope=task_scope,
        ),
        "backend": queued.backend,
        "queue": queued.queue,
        "data": {"target_episode": episode_num, "asset_kind": asset_kind},
        "message": f"第 {episode_num} 集{label}规划已进入队列",
    }


@router.get("/projects/{project}/episodes")
async def list_episodes(project: str, user: dict = Depends(get_api_user)):
    """获取项目分集列表。"""
    resolved = await resolve_project_scope(project, user, required_role="viewer")

    # 裸 factory 把关闭责任丢给调用点，而这里正常返回和抛错两条路都没有 close()——
    # 每个 SQLiteStore 背后是一条 aiosqlite 连接加一个后台线程，按请求数累积。
    # 本 PR 给这个路由加了 beat_count 之后它是分集列表的唯一数据源，进一次虾镜就走
    # 一次，泄漏更明显。
    store_scope = (
        sqlite_store_for_context_scope(resolved.ctx)
        if resolved.ctx
        else sqlite_store_scope(resolved.username, resolved.project_name)
    )
    async with store_scope as store:
        episodes = store.get_all_episodes()
        # 每张分集卡片都要显示镜头数。一次分组查询带上，前端就不必逐集去拉完整
        # beats 载荷再数长度——那是「有几集发几个请求」，且每个请求都远比这个整数贵。
        beat_counts = await store.count_beats_by_episode()

        data = []
        for ep in episodes:
            number = ep.number if hasattr(ep, "number") else 0
            data.append(
                {
                    "number": number,
                    "title": ep.title if hasattr(ep, "title") else "",
                    "summary": (
                        getattr(ep, "content_summary", "") or getattr(ep, "summary", "") or ""
                    ),
                    "identity_ids": list(getattr(ep, "identity_ids", []) or []),
                    "key_events": list(getattr(ep, "key_events", []) or []),
                    "scene_menu": _dump_episode_items(getattr(ep, "scene_menu", []) or []),
                    "prop_menu": _dump_episode_items(getattr(ep, "prop_menu", []) or []),
                    "beat_count": beat_counts.get(number, 0),
                }
            )

    return {"ok": True, "data": data}


@router.post("/projects/{project}/episodes/plan")
async def plan_episodes(project: str, body: EpisodePlanRequest, user: dict = Depends(get_api_user)):
    """规划分集。"""
    logger.info(
        "[%s] plan_episodes: target=%d, mode=%s",
        project,
        body.target_episodes,
        body.planning_mode,
    )
    resolved = await resolve_project_scope(project, user, required_role="editor")
    if is_cognee_legacy(resolved.state_dir):
        return LegacyProjectReimportRequired().response()
    ctx = resolved.ctx
    output_dir = resolved.output_dir
    state_dir = resolved.state_dir

    config = {
        "target_episodes": body.target_episodes,
        "planning_mode": body.planning_mode,
    }

    if ctx is not None:
        if not has_imported_novel(resolved.project_dir):
            return novel_import_required_response()
        # The AI planners read the Cognee graph, which structured_v1 projects do
        # not have. Reject before enqueue so the user gets an answer instead of
        # a task that is guaranteed to fail after reserving credit.
        if body.planning_mode != "chapters":
            return {
                "ok": False,
                "code": KnowledgePipelineUnsupported.error_code,
                "error": "该项目只支持按章节/集号的确定性分集",
            }
        queued = await get_task_backend().enqueue_project_task(
            ctx,
            product_surface="mainline",
            task_type="build_episodes",
            queue_kind="default",
            episode=0,
            payload={"config": config, "output_dir": output_dir, "state_dir": state_dir},
        )
        return {
            "ok": True,
            "task_type": "build_episodes",
            "task_id": queued.task_state.task_id,
            "task_key": project_task_state_key("build_episodes", ctx.project_id, 0),
            "backend": queued.backend,
            "queue": queued.queue,
            "message": f"分集规划任务已进入队列 (目标 {body.target_episodes} 集)",
        }

    return {"ok": False, "error": "分集规划需要 project context"}


@router.get("/projects/{project}/episodes/{episode_num}")
async def get_episode_detail(project: str, episode_num: int, user: dict = Depends(get_api_user)):
    """获取指定集的完整详情。"""
    resolved = await resolve_project_scope(project, user, required_role="viewer")

    store = (
        await make_sqlite_store_for_context(resolved.ctx)
        if resolved.ctx
        else await make_sqlite_store(resolved.username, resolved.project_name)
    )
    episode = store.get_episode(episode_num)
    if episode is None:
        return {"ok": False, "error": f"Episode {episode_num} not found"}

    return {"ok": True, "data": _episode_detail_payload(episode, episode_num)}


@router.get("/projects/{project}/episodes/{episode_num}/beats")
async def get_beats(project: str, episode_num: int, user: dict = Depends(get_api_user)):
    """获取指定集数的 beats。"""
    resolved = await resolve_project_scope(project, user, required_role="viewer")
    project_dir = resolved.project_dir

    # 从图谱读取 beats（统一数据源）。
    # get_beats_as_dicts 只读 beats 表，不碰 store 的角色/集/道具内存缓存，
    # 所以跳过 load_graph_state()——那是三次全表读，比这里的查询本身还贵。
    store_scope = (
        sqlite_store_for_context_scope(resolved.ctx, load_graph_state=False)
        if resolved.ctx
        else sqlite_store_scope(resolved.username, resolved.project_name)
    )
    async with store_scope as store:
        beats = await store.get_beats_as_dicts(episode_num)

    # 为每个 beat 附加 sketch_url / frame_url / video_url / audio_url.
    # Asset files are named by beat_number. Do not use enumerate index here:
    # manually inserted shots can have sparse/non-display-order beat numbers.
    sketches_dir = project_dir / "sketches" / f"ep{episode_num:03d}"
    frames_dir = project_dir / "frames" / f"ep{episode_num:03d}"
    videos_dir = project_dir / "videos" / "beats" / f"ep{episode_num:03d}"
    audio_dir = project_dir / "audio" / f"ep{episode_num:03d}"
    # 整段文件存在性探测 + URL 组装一次性搬进线程，事件循环上不留同步 syscall。
    # 原先是逐 beat 做的：4 次 Path.exists() 找文件，命中后 project_static_url 再各
    # 做一次 exists()+stat()——静态 URL 尾巴上的 ?v=mtime 要靠 stat 拿。一集 20 个
    # beat 就是约 160 次 exists 加 80 次 stat，全在 async handler 里同步执行。本地
    # SSD 上无感；OSSFS/网络盘上每次都是一个网络往返，一旦卡顿，单个 /beats 请求就
    # 能把 Uvicorn worker 的心跳按住，同进程的其他请求跟着一起等。
    #
    # 现在：每个目录列一次（4 次 listdir 取代 4N 次 exists），剩下的 stat 仍是每个
    # 命中文件一次，但整段都发生在线程里，事件循环随时可以调度别的请求。
    def _attach_asset_urls() -> list[tuple[dict, str]]:
        sketch_names = _dir_entry_names(sketches_dir)
        frame_names = _dir_entry_names(frames_dir)
        video_names = _dir_entry_names(videos_dir)
        audio_names = _dir_entry_names(audio_dir)

        # 收集已存在的音频交回给调用方并发探测时长，供前端时长控件做默认值/下限
        # （视频时长须 >= 音频）。探测不在这个线程里做：它要 fork ffprobe，得走
        # media_io 里那道有界并发闸门。
        jobs: list[tuple[dict, str]] = []
        for beat in beats:
            beat["audio_duration_seconds"] = None
            beat_num = int(beat.get("beat_number", 0) or 0)
            if beat_num <= 0:
                beat["sketch_url"] = ""
                beat["frame_url"] = ""
                beat["video_url"] = ""
                beat["audio_url"] = ""
                continue
            # sketch
            sketch_file = f"beat_{beat_num:02d}.png"
            if sketch_file in sketch_names:
                rel = f"sketches/ep{episode_num:03d}/{sketch_file}"
                beat["sketch_url"] = make_static_url_for_context(
                    resolved.ctx,
                    rel,
                    local_path=sketches_dir / sketch_file,
                )
            else:
                beat["sketch_url"] = ""
            # frame
            frame_file = f"beat_{beat_num:02d}.png"
            if frame_file in frame_names:
                rel = f"frames/ep{episode_num:03d}/{frame_file}"
                beat["frame_url"] = make_static_url_for_context(
                    resolved.ctx, rel, local_path=frames_dir / frame_file
                )
            else:
                beat["frame_url"] = ""
            # video
            video_file = f"beat_{beat_num:02d}.mp4"
            if video_file in video_names:
                rel = f"videos/beats/ep{episode_num:03d}/{video_file}"
                beat["video_url"] = make_static_url_for_context(
                    resolved.ctx, rel, local_path=videos_dir / video_file
                )
            else:
                beat["video_url"] = ""
            # audio
            audio_file = f"beat_{beat_num:02d}.mp3"
            if audio_file in audio_names:
                rel = f"audio/ep{episode_num:03d}/{audio_file}"
                beat["audio_url"] = make_static_url_for_context(
                    resolved.ctx, rel, local_path=audio_dir / audio_file
                )
                jobs.append((beat, str(audio_dir / audio_file)))
            else:
                beat["audio_url"] = ""
        return jobs

    audio_duration_jobs = await asyncio.to_thread(_attach_asset_urls)

    if audio_duration_jobs:
        from novelvideo.utils.media_io import get_audio_durations_async

        # 有界并发。这里此前是对整集的音频一次性 gather——一集多少个有声镜头就同时
        # fork 多少个 ffprobe，而且用的是默认线程池，抽干期间进程里其他阻塞调用一起
        # 排队。真正的修法是把时长在生成时写进库、读的时候直接出（TTS 本来就量过），
        # 这里先把扇出封顶。
        durations = await get_audio_durations_async(
            [path for _, path in audio_duration_jobs]
        )
        for (beat, _), value in zip(audio_duration_jobs, durations):
            if isinstance(value, (int, float)) and value > 0:
                beat["audio_duration_seconds"] = float(value)

    return {"ok": True, "data": beats}


@router.delete("/projects/{project}/episodes/{episode_num}/beats/{beat_number}/manual-shot")
async def delete_manual_shot_route(
    project: str,
    episode_num: int,
    beat_number: int,
    user: dict = Depends(get_api_user),
):
    """删除手工插入的 beat。普通主流程 beat 不允许从这里删。"""
    resolved = await resolve_project_scope(project, user, required_role="editor")

    from novelvideo.manual_shots import delete_manual_shot

    store = (
        await make_sqlite_store_for_context(resolved.ctx)
        if resolved.ctx
        else await make_sqlite_store(resolved.username, resolved.project_name)
    )
    logger.info("[%s] EP%d delete_manual_shot beat=%d", project, episode_num, beat_number)
    try:
        beats = await delete_manual_shot(
            store,
            episode_number=episode_num,
            beat_number=beat_number,
        )
    except ValueError as e:
        return {"ok": False, "error": str(e)}

    return {"ok": True, "data": {"beats": beats}}


@router.post("/projects/{project}/episodes/{episode_num}/beats/insert-manual")
async def insert_manual_shot_route(
    project: str,
    episode_num: int,
    body: InsertManualShotRequest,
    user: dict = Depends(get_api_user),
):
    """插入手工 beat；after_beat_number=None 表示插到第一张前。"""
    resolved = await resolve_project_scope(project, user, required_role="editor")

    visual_description = (body.visual_description or "").strip()
    if not visual_description:
        return {"ok": False, "error": "visual_description 不能为空"}

    from novelvideo.manual_shots import insert_manual_shot

    store = (
        await make_sqlite_store_for_context(resolved.ctx)
        if resolved.ctx
        else await make_sqlite_store(resolved.username, resolved.project_name)
    )
    scene_ref = body.scene_ref.model_dump(exclude_none=True) if body.scene_ref else None
    logger.info(
        "[%s] EP%d insert_manual_shot: after=%s, has_scene_ref=%s",
        project,
        episode_num,
        body.after_beat_number,
        bool(scene_ref),
    )
    try:
        new_beat = await insert_manual_shot(
            store,
            episode_number=episode_num,
            after_beat_number=body.after_beat_number,
            visual_description=visual_description,
            duration_seconds=body.duration_seconds,
            scene_ref=scene_ref,
            time_of_day=body.time_of_day,
            detected_identities=body.detected_identities,
            detected_props=body.detected_props,
            audio_type=body.audio_type,
            speaker=body.speaker,
            narration_segment=body.narration_segment,
        )
    except ValueError as e:
        return {"ok": False, "error": str(e)}

    return {"ok": True, "data": new_beat}


@router.post("/projects/{project}/episodes/{episode_num}/identities/plan")
async def plan_episode_identities(
    project: str, episode_num: int, user: dict = Depends(get_api_user)
):
    """规划单集角色身份。"""
    logger.info("[%s] EP%d plan_episode_identities", project, episode_num)
    resolved = await resolve_project_scope(project, user, required_role="editor")
    if is_cognee_legacy(resolved.state_dir):
        return LegacyProjectReimportRequired().response()
    if resolved.ctx is not None:
        try:
            build_task = await run_in_threadpool(
                get_task_manager().get_task_for_project,
                resolved.ctx,
                "build_characters",
                0,
            )
            if (
                build_task is not None
                and build_task.status in ACTIVE_PROJECT_TASK_STATUSES
            ):
                raise IdentityCharactersBuildingError()

            store = await make_sqlite_store_for_context(resolved.ctx)
            try:
                require_identity_characters(store.get_all_characters())
            finally:
                await store.close()
        except IdentityPlanningPrerequisiteError as exc:
            return identity_prerequisite_response(exc)

        queued = await get_task_backend().enqueue_project_task(
            resolved.ctx,
            product_surface="mainline",
            task_type="identity_planner",
            queue_kind="default",
            episode=episode_num,
            payload={"episode": episode_num},
        )
        return {
            "ok": True,
            "task_type": "identity_planner",
            "task_id": queued.task_state.task_id,
            "task_key": project_task_state_key(
                "identity_planner", resolved.ctx.project_id, episode_num
            ),
            "backend": queued.backend,
            "queue": queued.queue,
            "data": {"target_episode": episode_num},
            "message": f"第 {episode_num} 集身份规划已进入队列",
        }

    await get_usage_meter().set_project_llm_usage_context(
        username=resolved.username,
        project_name=resolved.project_name,
        resource_kind="portrait",
    )

    store = (
        await make_cognee_store_for_context(resolved.ctx)
        if resolved.ctx
        else await make_cognee_store(resolved.username, resolved.project_name)
    )
    await store.load_graph_state()
    try:
        require_identity_characters(store.get_all_characters())
    except IdentityPlanningPrerequisiteError as exc:
        return identity_prerequisite_response(exc)
    episodes = store.get_all_episodes()

    episode = None
    for ep in episodes:
        if ep.number == episode_num:
            episode = ep
            break

    if episode is None:
        return {"ok": False, "error": f"Episode {episode_num} not found"}

    from novelvideo.agents.identity_planner import IdentityPlanner

    planner = IdentityPlanner(store)
    logs = []
    new_count, resolved_count = await planner.plan_single_episode(
        episode, on_log=lambda msg: logs.append(msg)
    )
    episode = _find_episode(store.get_all_episodes(), episode_num) or episode

    # 收集身份信息
    characters = store.get_all_characters()
    identities = []
    for c in characters:
        if not hasattr(c, "identities"):
            continue
        for ident in c.identities:
            if hasattr(ident, "identity_id") and ident.identity_id in (episode.identity_ids or []):
                identity_name = (
                    ident.identity_id.split("_", 1)[-1]
                    if "_" in ident.identity_id
                    else ident.identity_id
                )
                appearance_details = (
                    ident.appearance_details if hasattr(ident, "appearance_details") else ""
                )
                identities.append(
                    {
                        "character_name": c.name,
                        "identity_id": ident.identity_id,
                        "identity_name": identity_name,
                        "appearance_details": appearance_details,
                    }
                )

    return {
        "ok": True,
        "task_type": "identity_planner",
        "data": {"target_episode": episode_num},
        "message": f"第 {episode_num} 集身份规划任务已启动",
    }


@router.post("/projects/{project}/episodes/{episode_num}/identities/plan-async")
async def plan_episode_identities_async(
    project: str, episode_num: int, user: dict = Depends(get_api_user)
):
    """兼容 1.0/旧前端的异步身份规划入口。"""
    return await plan_episode_identities(project=project, episode_num=episode_num, user=user)


@router.post("/projects/{project}/episodes/{episode_num}/scenes/plan")
async def plan_episode_scenes(project: str, episode_num: int, user: dict = Depends(get_api_user)):
    """规划单集场景菜单。"""
    logger.info("[%s] EP%d plan_episode_scenes", project, episode_num)
    return await _enqueue_episode_asset_planner(
        project=project,
        episode_num=episode_num,
        asset_kind="scene",
        user=user,
    )


@router.post("/projects/{project}/episodes/{episode_num}/props/plan")
async def plan_episode_props(project: str, episode_num: int, user: dict = Depends(get_api_user)):
    """规划单集道具菜单。"""
    logger.info("[%s] EP%d plan_episode_props", project, episode_num)
    return await _enqueue_episode_asset_planner(
        project=project,
        episode_num=episode_num,
        asset_kind="prop",
        user=user,
    )


@router.patch("/projects/{project}/episodes/{episode_num}")
async def update_episode(
    project: str,
    episode_num: int,
    body: EpisodeUpdate,
    user: dict = Depends(get_api_user),
):
    """编辑指定集的元数据。"""
    resolved = await resolve_project_scope(project, user, required_role="editor")

    store = (
        await make_sqlite_store_for_context(resolved.ctx)
        if resolved.ctx
        else await make_sqlite_store(resolved.username, resolved.project_name)
    )

    # 确认集数存在
    episode = store.get_episode(episode_num)
    if episode is None:
        return {"ok": False, "error": f"Episode {episode_num} not found"}

    updates = body.model_dump(exclude_none=True)
    if not updates:
        return {"ok": True, "data": {"message": "No fields to update"}}

    # Column-level: a user editing a title while planning runs must not roll
    # back the menus that planning just wrote.
    await store.patch_episode(episode_num, **updates)

    # 返回更新后的集信息
    ep = store.get_episode(episode_num)
    return {"ok": True, "data": _episode_detail_payload(ep, episode_num)}


@router.get("/projects/{project}/chapters")
async def detect_chapters(
    project: str,
    spine_template: Literal["drama", "narrated"] | None = None,
    user: dict = Depends(get_api_user),
):
    """检测已上传小说的章节结构。"""
    resolved = await resolve_project_scope(project, user, required_role="viewer")

    store = (
        await make_sqlite_store_for_context(resolved.ctx)
        if resolved.ctx
        else await make_sqlite_store(resolved.username, resolved.project_name)
    )
    novel_text = store.load_novel_content()
    if not novel_text:
        return {"ok": False, "error": "No novel file found. Upload a novel first."}

    config = load_project_config_file_from_state_dir(resolved.state_dir)
    requested_spine_template = spine_template or str(
        config.get("spine_template") or "drama"
    ).strip()
    preview = build_chapter_preview(
        novel_text,
        include_scene_blocks=requested_spine_template != "narrated",
    )
    source_filename = resolve_uploaded_novel_filename(
        resolved.project_dir,
        novel_text,
        preferred_filename=str(config.get("ingest_source_filename") or ""),
    )
    # Old projects may predate persistent source tracking and only retain the
    # canonical parsed novel.  ``ingest/start`` recognizes this fallback and
    # first copies it into uploads/, keeping subsequent retries durable.
    preview["source_filename"] = source_filename or "novel.txt"

    return {"ok": True, "data": preview}
