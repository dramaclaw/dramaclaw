"""角色列表 & 肖像/身份图生成端点。"""

import asyncio
import logging
import re
import shutil
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated, AsyncIterator
from urllib.parse import quote, unquote, urlencode, urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Query
from fastapi.responses import JSONResponse

from novelvideo.knowledge_pipeline import LegacyProjectReimportRequired, is_cognee_legacy
from novelvideo.api.routes.voice_design import (
    SaveCharacterVoiceRequest,
    ApplyLibraryVoiceRequest,
    VoiceSlot,
    VoiceDesignRoute,
    _required_candidate,
    _error as voice_error,
)
from novelvideo.audio.voice_design_storage import (
    CandidateStorageError,
    VoiceDesignStorage,
)

from novelvideo.api.asset_metadata import newest_updated_at, tree_updated_at
from novelvideo.api.auth import get_api_user
from novelvideo.api.upload_workers import (
    asset_resource_lock,
    run_asset_upload_operation,
)
from novelvideo.api.deps import (
    may_run_asset_repair,
    make_sqlite_store,
    make_sqlite_store_for_context,
    make_static_url_for_context,
    resolve_project_scope,
    sqlite_store_for_context_scope,
    sqlite_store_scope,
)
from novelvideo.project_context import ProjectContext
from novelvideo.novel_source import has_imported_novel, novel_import_required_response
from novelvideo.ports import get_task_backend
from novelvideo.task_identity import project_task_state_key
from novelvideo.task_state import ACTIVE_PROJECT_TASK_STATUSES, get_task_manager
from novelvideo.api.schemas import (
    AssetImageSourceSelectionRequest,
    PortraitGenRequest,
    CharacterCreate,
    CharacterUpdate,
    CharacterImageSelectionRequest,
    CharacterAssetRestoreRequest,
    IdentityCreate,
    IdentityUpdate,
    IdentityImageGenRequest,
    CharacterVoiceRecordRequest,
    CharacterVoiceTrimRequest,
)
from novelvideo.config import (
    image_generation_selection_options,
    character_image_selection_options,
    get_character_image_selection,
    normalize_image_generation_selection,
    normalize_character_image_selection,
)
from novelvideo.image_request_usage import get_image_usage_summary
from novelvideo.project_config import (
    load_project_config,
    load_project_config_file,
    update_project_config_file,
)
from novelvideo.utils.asset_names import move_asset_dir, path_safe_asset_name
from novelvideo.utils.path_resolver import (
    compute_portrait_path,
    compute_identity_path,
    compute_identity_costume_path,
    compute_identity_portrait_path,
    canonical_portrait_path,
    canonical_identity_path,
    canonical_identity_costume_path,
    canonical_identity_portrait_path,
)
from novelvideo.utils.static_urls import project_static_url
from novelvideo.utils.async_ops import metadata_io_limiter
from novelvideo.utils.upload_safety import create_staged_upload_file
from novelvideo.seedance2_i2v.character_voice_storage import (
    AGE_GROUP_SLOTS as VOICE_AGE_GROUP_SLOTS,
    ALL_SLOTS as VOICE_SAMPLE_SLOTS,
    DEFAULT_SLOT as VOICE_DEFAULT_SLOT,
    clear_character_voice_file,
    decode_recorded_audio_data_url,
    persist_character_voice_file,
    is_supported_voice_sample,
    run_voice_media_operation,
    trim_existing_character_voice_file,
    persistent_voice_lock,
    CharacterVoiceJournal,
    character_voice_slot_metadata as _voice_slot_metadata,
    voice_content_sha256,
)
from novelvideo.sqlite_store import SQLiteStore

logger = logging.getLogger("novelvideo.api.characters")

router = APIRouter()

CHARACTER_IMAGE_SELECTION_CONFIG_KEY = "character_image_selection"
ASSET_IMAGE_SELECTION_CONFIG_KEYS = {
    "character": CHARACTER_IMAGE_SELECTION_CONFIG_KEY,
    "scene": "scene_image_selection",
    "prop": "prop_image_selection",
}
CHARACTER_IMAGE_USAGE_TASK_TYPES = ("character_portrait", "identity_image")
CHARACTER_ASSET_KINDS = {
    "portrait",
    "identity",
    "identity_costume",
    "identity_portrait",
}

VOICE_SLOT_LABELS = {
    VOICE_DEFAULT_SLOT: "默认（兜底）",
    "child": "幼年",
    "youth": "青年",
    "middle": "中年",
    "elder": "老年",
}


async def _resolve_character_project(
    project: str,
    user: dict,
    *,
    required_role: str = "editor",
) -> tuple[ProjectContext | None, str, str, Path, str, SQLiteStore]:
    resolved = await resolve_project_scope(project, user, required_role=required_role)
    store = (
        await make_sqlite_store_for_context(resolved.ctx)
        if resolved.ctx
        else await make_sqlite_store(resolved.username, resolved.project_name)
    )
    return (
        resolved.ctx,
        resolved.username,
        resolved.project_name,
        resolved.project_dir,
        resolved.output_dir,
        store,
    )


@asynccontextmanager
async def _character_project_scope(
    project: str,
    user: dict,
    *,
    required_role: str = "editor",
    load_graph_state: bool = True,
) -> "AsyncIterator[tuple[ProjectContext | None, str, str, Path, str, SQLiteStore]]":
    """``_resolve_character_project`` 的作用域版：出了 ``async with`` 一定关连接。

    裸版本把 store 直接返回给路由，而路由从头到尾没有一处 ``close()``——正常返回、
    "角色不存在" 这类提前返回、以及中途抛错，三条路都不关。每个 SQLiteStore 背后是
    一条 aiosqlite 连接加一个后台线程，指望 GC 回收既不及时也不保证。角色页一进去
    就打列表、选中角色再打 identities，这两条正是资产页的常规加载路径，泄漏是按请
    求数累积的。

    元组形状与裸版本一致，改造路由只需要把赋值换成 ``async with``。
    """
    resolved = await resolve_project_scope(project, user, required_role=required_role)
    store_scope = (
        sqlite_store_for_context_scope(
            resolved.ctx,
            load_graph_state=load_graph_state,
        )
        if resolved.ctx
        else sqlite_store_scope(
            resolved.username,
            resolved.project_name,
            load_graph_state=load_graph_state,
        )
    )
    async with store_scope as store:
        yield (
            resolved.ctx,
            resolved.username,
            resolved.project_name,
            resolved.project_dir,
            resolved.output_dir,
            store,
        )


def _character_image_selection_payload(username: str, project: str) -> dict:
    options = character_image_selection_options()
    config = load_project_config_file(username, project)
    saved_selection = str(
        config.get(CHARACTER_IMAGE_SELECTION_CONFIG_KEY) or ""
    ).strip()
    if saved_selection in options:
        selection = saved_selection
    else:
        selection = normalize_character_image_selection(saved_selection)
        if selection not in options:
            selection = get_character_image_selection()
    return {"character_image_selection": selection, "options": options}


def _asset_image_source_selection_payload(username: str, project: str, asset_kind: str) -> dict:
    options = image_generation_selection_options()
    config_key = ASSET_IMAGE_SELECTION_CONFIG_KEYS[asset_kind]
    if asset_kind == "character":
        selection = _character_image_selection_payload(username, project)["character_image_selection"]
    else:
        saved_selection = str(load_project_config_file(username, project).get(config_key) or "")
        selection = normalize_image_generation_selection(saved_selection)
    return {
        "asset_kind": asset_kind,
        "image_source_selection": selection,
        "options": options,
    }


def _validate_asset_image_source_kind(asset_kind: str) -> str | None:
    normalized = str(asset_kind or "").strip().lower()
    if normalized in ASSET_IMAGE_SELECTION_CONFIG_KEYS:
        return normalized
    return None


def _resolve_character_image_model(
    username: str, project: str, requested_model: str | None
) -> str:
    model = str(requested_model or "").strip()
    if model:
        return model
    return _character_image_selection_payload(username, project)[
        "character_image_selection"
    ]


def _character_image_billing_metadata(
    model: str, *, image_role: str = "character"
) -> dict:
    from novelvideo.config import IMAGE_GENERATION_SELECTIONS

    selection = normalize_character_image_selection(model)
    model_cfg = IMAGE_GENERATION_SELECTIONS.get(selection) or {}
    pricing_model = str(model_cfg.get("model") or "").strip()
    if not pricing_model:
        return {}
    from novelvideo.api.routes.model_credits import _image_selection_billing_params

    pricing_params = _image_selection_billing_params(
        model=pricing_model,
        image_role=image_role,
    )
    return {
        "pricing_kind": "image",
        "pricing_model": pricing_model,
        "pricing_params": pricing_params,
        "pricing_model_selection": selection,
        "pricing_model_label": str(model_cfg.get("label") or selection),
    }


def _safe_asset_name(name: str) -> str:
    return re.sub(r'[/\\:*?"<>|]', "_", str(name or "").strip()) or "untitled"


def _identity_by_id(character, identity_id: str):
    for identity in character.identities or []:
        if identity.identity_id == identity_id:
            return identity
    return None


def _asset_url(ctx: ProjectContext, project_dir: Path, abs_path: str | Path) -> str:
    path = Path(abs_path)
    if not path.exists():
        return ""
    try:
        rel_path = path.relative_to(project_dir).as_posix()
    except ValueError:
        return ""
    return make_static_url_for_context(ctx, rel_path, local_path=path)


def _backup_character_asset(path: Path) -> Path | None:
    if not path.exists():
        return None
    ts = datetime.now().strftime("%Y%m%d%H%M%S%f")
    backup = path.with_name(f"{path.stem}_{ts}{path.suffix}")
    shutil.copy2(path, backup)
    return backup


def _persist_uploaded_character_image(file: UploadFile, target: Path) -> None:
    """Decode and atomically publish one uploaded character image."""

    from PIL import Image

    tmp_path: Path | None = None
    converted = None
    try:
        try:
            file.file.seek(0)
        except (AttributeError, OSError):
            pass
        with Image.open(file.file) as source:
            converted = source.convert("RGB")
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = create_staged_upload_file(
            target.parent,
            prefix=f".{target.stem}_",
            suffix=target.suffix,
            destination=target,
        )
        converted.save(tmp_path, format="PNG")
        _backup_character_asset(target)
        tmp_path.replace(target)
        tmp_path = None
    finally:
        if converted is not None:
            converted.close()
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _persist_uploaded_character_voice(
    file: UploadFile,
    *,
    project_dir: Path,
    character_name: str,
    slot: str,
    filename: str,
) -> tuple[str, str, str]:
    try:
        file.file.seek(0)
    except (AttributeError, OSError):
        pass
    content = file.file.read()
    return persist_character_voice_file(
        project_dir=project_dir,
        character_name=character_name,
        slot=slot,
        filename=filename,
        content=content,
    )


def _persist_recorded_character_voice(
    data_url: str,
    *,
    project_dir: Path,
    character_name: str,
    slot: str,
) -> tuple[str, str, str]:
    content, extension = decode_recorded_audio_data_url(data_url)
    return persist_character_voice_file(
        project_dir=project_dir,
        character_name=character_name,
        slot=slot,
        filename=f"recorded{extension}",
        content=content,
    )


def _resolve_character_asset_path(
    *,
    project_dir: Path,
    character,
    kind: str,
    identity_id: str = "",
) -> tuple[Path, object | None]:
    if kind not in CHARACTER_ASSET_KINDS:
        raise ValueError(f"Unsupported character asset kind: {kind}")
    if kind == "portrait":
        return canonical_portrait_path(project_dir, character.name), None

    identity = _identity_by_id(character, identity_id)
    if identity is None:
        raise ValueError(f"Identity '{identity_id}' not found")
    identity_name = getattr(identity, "identity_name", "") or identity_id
    if kind == "identity":
        return (
            canonical_identity_path(project_dir, character.name, identity_name),
            identity,
        )
    if kind == "identity_costume":
        return (
            canonical_identity_costume_path(project_dir, character.name, identity_name),
            identity,
        )
    return (
        canonical_identity_portrait_path(project_dir, character.name, identity_name),
        identity,
    )


def _history_id_for_path(target: Path, path: Path) -> str:
    history_dir = target.parent / "_history"
    try:
        rel = path.relative_to(history_dir)
    except ValueError:
        return path.name
    return f"_history/{rel.as_posix()}"


def _character_asset_history_entries(
    *,
    ctx: ProjectContext,
    project_dir: Path,
    target: Path,
) -> list[dict]:
    entries: list[dict] = []
    if target.parent.exists():
        timestamped = re.compile(
            rf"^{re.escape(target.stem)}_(?P<stamp>\d{{14,20}}){re.escape(target.suffix)}$"
        )
        for path in target.parent.glob(f"{target.stem}_*{target.suffix}"):
            if path.is_file() and timestamped.match(path.name):
                stat = path.stat()
                entries.append(
                    {
                        "history_id": _history_id_for_path(target, path),
                        "filename": path.name,
                        "url": _asset_url(ctx, project_dir, path),
                        "created_at": datetime.fromtimestamp(stat.st_mtime).isoformat(),
                        "bytes": stat.st_size,
                    }
                )

    history_dir = target.parent / "_history"
    if history_dir.exists():
        for path in history_dir.glob(f"{target.name}.*.bak"):
            if not path.is_file():
                continue
            stat = path.stat()
            entries.append(
                {
                    "history_id": _history_id_for_path(target, path),
                    "filename": path.name,
                    "url": _asset_url(ctx, project_dir, path),
                    "created_at": datetime.fromtimestamp(stat.st_mtime).isoformat(),
                    "bytes": stat.st_size,
                }
            )

    entries.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    return entries


def _character_asset_history_path(target: Path, history_id: str) -> Path:
    raw = str(history_id or "").strip()
    if not raw:
        raise ValueError("history_id is required")
    if raw.startswith("_history/"):
        name = raw.removeprefix("_history/")
        if "/" in name or "\\" in name:
            raise ValueError("invalid history_id")
        return target.parent / "_history" / name
    if "/" in raw or "\\" in raw:
        raise ValueError("invalid history_id")
    return target.parent / raw


async def _sync_restored_identity_asset(
    store, character_name: str, identity, kind: str, target: Path
):
    if identity is None:
        return
    identity_id = getattr(identity, "identity_id", "")
    if kind == "identity_costume":
        await store.update_character_identity(
            character_name, identity_id, costume_image=str(target)
        )
    elif kind == "identity_portrait":
        await store.update_character_identity(
            character_name, identity_id, portrait_image=str(target)
        )


def _character_asset_links(
    *,
    project: str,
    character_name: str,
    kind: str,
    identity_id: str = "",
) -> dict[str, str]:
    query = {"kind": kind}
    if identity_id:
        query["identity_id"] = identity_id
    base = f"/api/v1/projects/{quote(project, safe='')}/characters/{quote(character_name, safe='')}"
    return {
        "history_url": f"{base}/asset-history?{urlencode(query)}",
        "restore_url": f"{base}/asset-history/restore",
    }


def _voice_slot_update_fields(
    character,
    slot: str,
    *,
    path: str,
    sha256: str,
    updated_at: str,
) -> dict:
    if slot == VOICE_DEFAULT_SLOT:
        return {
            "reference_audio_path": path,
            "reference_audio_sha256": sha256,
            "reference_audio_updated_at": updated_at,
        }

    samples = dict(getattr(character, "voice_samples_by_age_group", None) or {})
    if path:
        samples[slot] = {"path": path, "sha256": sha256, "updated_at": updated_at}
    else:
        samples.pop(slot, None)
    return {"voice_samples_by_age_group": samples}


def _voice_sample_url(
    *,
    ctx: ProjectContext,
    project_dir: Path,
    rel_path: str,
) -> str:
    if not rel_path:
        return ""
    return _asset_url(ctx, project_dir, project_dir / rel_path)


def _convention_asset_url(
    ctx: ProjectContext | None,
    project_dir: Path,
    path: str | Path,
    *,
    version: str = "",
    project_id: str = "",
) -> str:
    """Build a canonical asset URL without probing OSSFS.

    Asset slots are convention-based. List views can let the browser lazily
    request the URL and fall back on image error; only selected-asset detail
    needs authoritative file-existence checks.
    """

    asset_path = Path(path)
    try:
        rel_path = asset_path.relative_to(project_dir).as_posix()
    except ValueError:
        return ""
    asset_project = str(getattr(ctx, "project_id", "") or project_id).strip()
    url = project_static_url(asset_project, rel_path)
    return f"{url}?v={quote(version, safe='')}" if version else url


def _voice_slot_payload(
    *,
    ctx: ProjectContext,
    project_dir: Path,
    character,
    slot: str,
) -> dict:
    meta = _voice_slot_metadata(character, slot)
    default_meta = _voice_slot_metadata(character, VOICE_DEFAULT_SLOT)
    path = meta["path"]
    return {
        "slot": slot,
        "label": VOICE_SLOT_LABELS.get(slot, slot),
        "path": path,
        "url": _voice_sample_url(
            ctx=ctx,
            project_dir=project_dir,
            rel_path=path,
        ),
        "sha256": meta["sha256"],
        "updated_at": meta["updated_at"],
        "inherited_from_default": slot != VOICE_DEFAULT_SLOT
        and not path
        and bool(default_meta["path"]),
        "required": slot == VOICE_DEFAULT_SLOT,
    }


def _voice_samples_payload(
    *,
    ctx: ProjectContext,
    project_dir: Path,
    character,
) -> dict:
    return {
        "character": character.name,
        "slots": [
            _voice_slot_payload(
                ctx=ctx,
                project_dir=project_dir,
                character=character,
                slot=slot,
            )
            for slot in (VOICE_DEFAULT_SLOT, *VOICE_AGE_GROUP_SLOTS)
        ],
    }


def _character_voice_fields(
    ctx: ProjectContext,
    project_dir: Path,
    character,
    *,
    probe_files: bool = True,
) -> dict:
    rel_path = getattr(character, "reference_audio_path", "") or ""
    return {
        "reference_audio_path": rel_path,
        "reference_audio_url": (
            _voice_sample_url(ctx=ctx, project_dir=project_dir, rel_path=rel_path)
            if probe_files
            else _convention_asset_url(ctx, project_dir, project_dir / rel_path)
            if rel_path
            else ""
        ),
        "reference_audio_sha256": getattr(character, "reference_audio_sha256", "")
        or "",
        "reference_audio_updated_at": getattr(
            character, "reference_audio_updated_at", ""
        )
        or "",
        "voice_samples_by_age_group": getattr(
            character, "voice_samples_by_age_group", {}
        )
        or {},
    }


def _identity_voice_fields(ctx: ProjectContext, project_dir: Path, identity) -> dict:
    rel_path = getattr(identity, "reference_audio_path", "") or ""
    return {
        "reference_audio_path": rel_path,
        "reference_audio_url": _voice_sample_url(
            ctx=ctx,
            project_dir=project_dir,
            rel_path=rel_path,
        ),
        "reference_audio_sha256": getattr(identity, "reference_audio_sha256", "") or "",
        "reference_audio_updated_at": getattr(
            identity, "reference_audio_updated_at", ""
        )
        or "",
    }


async def _apply_character_voice_update(
    *,
    ctx: ProjectContext,
    project_dir: Path,
    character,
    store: SQLiteStore,
    slot: str,
    path: str,
    sha256: str,
    updated_at: str,
) -> dict:
    fields = _voice_slot_update_fields(
        character,
        slot,
        path=path,
        sha256=sha256,
        updated_at=updated_at,
    )
    try:
        await store.update_character(character.name, **fields)
    except BaseException:
        db = await store._ensure_db()
        await db.rollback()
        raise
    for key, value in fields.items():
        setattr(character, key, value)
    return _voice_slot_payload(
        ctx=ctx,
        project_dir=project_dir,
        character=character,
        slot=slot,
    )


async def _unset_other_main_characters(store: SQLiteStore, name: str) -> None:
    """Keep the project on the same single narrator-main semantics as NiceGUI."""
    for character in store.get_all_characters():
        if character.name != name and getattr(character, "is_main", False):
            await store.update_character(character.name, is_main=False)


async def _repair_duplicate_main_characters(
    store: SQLiteStore, characters: list
) -> list:
    """Repair legacy data that still has multiple narrator-main characters."""
    seen_main = False
    repaired = []
    for character in characters:
        if not getattr(character, "is_main", False):
            repaired.append(character)
            continue
        if not seen_main:
            seen_main = True
            repaired.append(character)
            continue
        set_main = getattr(store, "set_character_main", None)
        if set_main is not None:
            if not await set_main(character.name, False):
                raise RuntimeError(
                    f"Failed to repair duplicate main character: {character.name}"
                )
        else:
            # Store test doubles and older compatible facades retain the
            # object-merge operation. Real SQLiteStore uses the cache-free,
            # column-level branch above.
            await store.update_character(character.name, is_main=False)
        character.is_main = False
        repaired.append(character)
    return repaired


async def _heal_path_unsafe_character_names(
    store: SQLiteStore, project_dir: Path
) -> dict[str, str]:
    """修好库里名字带斜杠的存量角色，原名转成别名。

    ``NovelCharacter.sanitize_name`` 一直在挡新数据，但它是**读的时候**才生效：主键里
    留着斜杠的老行读出来名字已经是干净的，``DELETE ... WHERE name = ?`` 却一行都删不掉。
    和场景 / 道具同一个毛病，见 :mod:`novelvideo.utils.asset_names`。

    调用方要先过 ``may_run_asset_repair``：这是一次写操作，不该由只读协作者触发。
    """

    def move_assets(old_name: str, new_name: str) -> None:
        # 见 ``move_asset_dir``：old_name 是库里没消毒过的旧值，直接拼路径会爬出资产根。
        move_asset_dir(project_dir / "assets" / "characters", old_name, new_name)

    return await store.repair_path_unsafe_asset_names("character", move_assets)


@router.get("/projects/{project}/characters")
async def list_characters(
    project: str,
    summary: bool = False,
    names: Annotated[list[str] | None, Query()] = None,
    user: dict = Depends(get_api_user),
):
    """获取角色列表；资产工作台可显式使用 summary 跳过文件探测。"""
    async with _character_project_scope(
        project,
        user,
        required_role="viewer",
        load_graph_state=False,
    ) as (ctx, _username, _project_name, project_dir, _output_dir, store):
        if may_run_asset_repair(ctx):
            await _heal_path_unsafe_character_names(store, project_dir)
        characters = await store.list_characters()
        characters = await _repair_duplicate_main_characters(
            store, characters
        )

    requested_names = {
        str(name or "").strip() for name in (names or []) if str(name or "").strip()
    }
    if requested_names:
        characters = [c for c in characters if c.name in requested_names]

    asset_project = getattr(ctx, "project_id", "") or project

    def build_item(c) -> dict:
        canonical_portrait = canonical_portrait_path(project_dir, c.name)
        abs_portrait = str(canonical_portrait) if summary else compute_portrait_path(
            project_dir, c.name
        )
        item: dict = {
            "name": c.name,
            "aliases": c.aliases if hasattr(c, "aliases") else [],
            "description": c.description if hasattr(c, "description") else "",
            "role": getattr(c, "role", ""),
            "gender": getattr(c, "gender", ""),
            "age_group": getattr(c, "age_group", ""),
            "body_type": getattr(c, "body_type", ""),
            "face_prompt": getattr(c, "face_prompt", ""),
            "is_main": c.is_main if hasattr(c, "is_main") else False,
            "portrait_path": abs_portrait,
            "portrait_url": (
                _convention_asset_url(
                    ctx,
                    project_dir,
                    canonical_portrait,
                    version=getattr(c, "updated_at", "") or "",
                    project_id=project,
                )
                if summary
                else _asset_url(ctx, project_dir, abs_portrait)
                if abs_portrait
                else ""
            ),
            "updated_at": (
                getattr(c, "updated_at", "")
                if summary
                else newest_updated_at(
                    getattr(c, "updated_at", ""),
                    tree_updated_at(
                        project_dir / "assets" / "characters" / c.name
                    ),
                )
            ),
            # 只出 id，不出身份详情。资产页要把 ``?type=identity&id=`` 深链解析到
            # 拥有它的角色，此前是遍历每个角色各调一次 ``/characters/{name}/identities``
            # ——角色有多少个就发多少个请求，只为建一张 id→角色名 的表。身份已经随
            # ``get_all_characters()`` 在内存里了，这里带出来不多一次查询；而带的是
            # 一串 id，载荷不会随身份的图片/描述增长。
            "identity_ids": [
                str(getattr(ident, "identity_id", "") or "")
                for ident in (getattr(c, "identities", None) or [])
                if str(getattr(ident, "identity_id", "") or "")
            ],
        }
        item.update(
            _character_asset_links(
                project=asset_project,
                character_name=c.name,
                kind="portrait",
            )
        )
        item.update(
            _character_voice_fields(
                ctx, project_dir, c, probe_files=not summary
            )
        )
        return item

    # Full details still perform authoritative filesystem checks. Keep those
    # blocking OSSFS operations away from the API worker's event loop.
    data = await asyncio.to_thread(lambda: [build_item(c) for c in characters])

    return {"ok": True, "data": data}


@router.post("/projects/{project}/characters")
async def add_character(
    project: str,
    body: CharacterCreate,
    user: dict = Depends(get_api_user),
):
    """手动添加单个角色（当自动提取失败时使用）。"""
    logger.info("[%s] add_character: %s (main=%s)", project, body.name, body.is_main)
    _ctx, _username, _project_name, _project_dir, _output_dir, store = (
        await _resolve_character_project(project, user)
    )

    from novelvideo.models import NovelCharacter

    # 在查重之前消毒，否则两个只差斜杠的名字会双双通过查重、后写的静默覆盖先写的。
    name = path_safe_asset_name(str(body.name or "").strip(), kind="character")
    if not name:
        return {"ok": False, "error": "Character name is required"}

    # 检查角色是否已存在
    existing = store.get_character(name)
    if existing is not None:
        return {"ok": False, "error": f"Character '{name}' already exists"}

    if body.is_main:
        await _unset_other_main_characters(store, name)

    char = NovelCharacter(
        name=name,
        role=body.role,
        is_main=body.is_main,
        gender=body.gender,
        age_group=body.age_group,
        description=body.description,
        face_prompt=body.face_prompt,
    )
    await store.add_character(char)

    return {
        "ok": True,
        "data": char.model_dump(
            include={
                "name",
                "role",
                "is_main",
                "gender",
                "age_group",
                "description",
                "face_prompt",
            }
        ),
    }


@router.post("/projects/{project}/characters/build")
async def build_characters(project: str, user: dict = Depends(get_api_user)):
    """从知识图谱补充缺失角色。"""
    logger.info("[%s] build_characters", project)
    resolved = await resolve_project_scope(project, user, required_role="editor")
    if is_cognee_legacy(resolved.state_dir):
        return LegacyProjectReimportRequired().response()
    ctx = resolved.ctx
    output_dir = resolved.output_dir
    if ctx is not None:
        if not has_imported_novel(resolved.project_dir):
            return novel_import_required_response()
        queued = await get_task_backend().enqueue_project_task(
            ctx,
            product_surface="mainline",
            task_type="build_characters",
            queue_kind="default",
            episode=0,
            payload={"output_dir": output_dir},
        )
        return {
            "ok": True,
            "task_type": "build_characters",
            "task_id": queued.task_state.task_id,
            "task_key": project_task_state_key("build_characters", ctx.project_id, 0),
            "backend": queued.backend,
            "queue": queued.queue,
            "message": "角色补充任务已进入队列",
        }

    return {"ok": False, "error": "角色补充需要 project context"}


@router.get("/projects/{project}/character-image-selection")
async def get_project_character_image_selection(
    project: str,
    user: dict = Depends(get_api_user),
):
    """获取项目级角色/身份图生成源选择。"""
    _ctx, username, project_name, _project_dir, _output_dir, _store = (
        await _resolve_character_project(project, user, required_role="viewer")
    )
    return {
        "ok": True,
        "data": _character_image_selection_payload(username, project_name),
    }


@router.patch("/projects/{project}/character-image-selection")
async def update_project_character_image_selection(
    project: str,
    body: CharacterImageSelectionRequest,
    user: dict = Depends(get_api_user),
):
    """保存项目级角色/身份图生成源选择。"""
    _ctx, username, project_name, _project_dir, _output_dir, _store = (
        await _resolve_character_project(project, user)
    )
    selection = str(body.character_image_selection or "").strip()
    options = character_image_selection_options()
    if selection not in options:
        return JSONResponse(
            status_code=400,
            content={
                "ok": False,
                "error": f"Invalid character_image_selection: {selection}",
            },
        )

    def _apply(config: dict) -> None:
        config[CHARACTER_IMAGE_SELECTION_CONFIG_KEY] = selection

    update_project_config_file(username, project_name, _apply)
    return {
        "ok": True,
        "data": _character_image_selection_payload(username, project_name),
    }


@router.get("/projects/{project}/image-source-selection/{asset_kind}")
async def get_project_asset_image_source_selection(
    project: str,
    asset_kind: str,
    user: dict = Depends(get_api_user),
):
    """获取项目级素材图源选择。"""
    normalized_kind = _validate_asset_image_source_kind(asset_kind)
    if normalized_kind is None:
        return JSONResponse(
            status_code=404,
            content={"ok": False, "error": f"Unsupported image source kind: {asset_kind}"},
        )
    _ctx, username, project_name, _project_dir, _output_dir, _store = (
        await _resolve_character_project(project, user, required_role="viewer")
    )
    return {
        "ok": True,
        "data": _asset_image_source_selection_payload(username, project_name, normalized_kind),
    }


@router.patch("/projects/{project}/image-source-selection/{asset_kind}")
async def update_project_asset_image_source_selection(
    project: str,
    asset_kind: str,
    body: AssetImageSourceSelectionRequest,
    user: dict = Depends(get_api_user),
):
    """保存项目级素材图源选择。"""
    normalized_kind = _validate_asset_image_source_kind(asset_kind)
    if normalized_kind is None:
        return JSONResponse(
            status_code=404,
            content={"ok": False, "error": f"Unsupported image source kind: {asset_kind}"},
        )
    _ctx, username, project_name, _project_dir, _output_dir, _store = (
        await _resolve_character_project(project, user)
    )
    selection = str(body.image_source_selection or "").strip()
    options = image_generation_selection_options()
    if selection not in options:
        return JSONResponse(
            status_code=400,
            content={"ok": False, "error": f"Invalid image_source_selection: {selection}"},
        )
    config_key = ASSET_IMAGE_SELECTION_CONFIG_KEYS[normalized_kind]

    def _apply(config: dict) -> None:
        config[config_key] = selection

    update_project_config_file(username, project_name, _apply)
    return {
        "ok": True,
        "data": _asset_image_source_selection_payload(username, project_name, normalized_kind),
    }


@router.get("/projects/{project}/character-image-usage")
async def get_project_character_image_usage(
    project: str,
    user: dict = Depends(get_api_user),
):
    """获取角色/身份图请求用量统计。"""
    _ctx, _username, _project_name, project_dir, _output_dir, _store = (
        await _resolve_character_project(project, user, required_role="viewer")
    )
    summary = get_image_usage_summary(
        project_output_dir=project_dir,
        task_types=CHARACTER_IMAGE_USAGE_TASK_TYPES,
    )
    return {"ok": True, "data": summary}


@router.get("/projects/{project}/characters/{name}/identities")
async def get_character_identities(
    project: str,
    name: str,
    user: dict = Depends(get_api_user),
):
    """获取角色全部身份及图片。"""
    # store 只用来取角色，取完就关：后面拼载荷读的是已经在内存里的模型对象和
    # 文件系统，不再需要连接。"角色不存在" 的提前返回因此也发生在关闭之后。
    async with _character_project_scope(
        project,
        user,
        required_role="viewer",
        load_graph_state=False,
    ) as (ctx, _username, _project_name, project_dir, _output_dir, store):
        characters = await store.list_characters()

    target = None
    for c in characters:
        if c.name == name:
            target = c
            break

    if target is None:
        return {"ok": False, "error": f"Character '{name}' not found"}

    identities = []
    asset_project = getattr(ctx, "project_id", "") or project
    if hasattr(target, "identities"):
        for ident in target.identities:
            identity_name = (
                ident.identity_name if hasattr(ident, "identity_name") else ""
            )
            abs_image = (
                compute_identity_path(project_dir, target.name, identity_name)
                if identity_name
                else ""
            )
            abs_costume = (
                compute_identity_costume_path(project_dir, target.name, identity_name)
                if identity_name
                else ""
            )
            abs_portrait = (
                compute_identity_portrait_path(project_dir, target.name, identity_name)
                if identity_name
                else ""
            )
            item = {
                "identity_id": (
                    ident.identity_id if hasattr(ident, "identity_id") else ""
                ),
                "identity_name": identity_name,
                "appearance_details": getattr(ident, "appearance_details", ""),
                "face_prompt": getattr(ident, "face_prompt", ""),
                "age_group": getattr(ident, "age_group", ""),
                "body_type": getattr(ident, "body_type", ""),
                "image_path": abs_image,
                "image_url": (
                    _asset_url(ctx, project_dir, abs_image) if abs_image else ""
                ),
                "costume_image_path": abs_costume,
                "costume_image_url": (
                    _asset_url(ctx, project_dir, abs_costume) if abs_costume else ""
                ),
                "portrait_image_path": abs_portrait,
                "portrait_image_url": (
                    _asset_url(ctx, project_dir, abs_portrait) if abs_portrait else ""
                ),
                "updated_at": newest_updated_at(
                    getattr(ident, "updated_at", ""),
                    getattr(target, "updated_at", ""),
                    tree_updated_at(abs_image),
                    tree_updated_at(abs_costume),
                    tree_updated_at(abs_portrait),
                ),
            }
            item.update(
                _character_asset_links(
                    project=asset_project,
                    character_name=target.name,
                    kind="identity",
                    identity_id=getattr(ident, "identity_id", ""),
                )
            )
            item["costume_history_url"] = _character_asset_links(
                project=asset_project,
                character_name=target.name,
                kind="identity_costume",
                identity_id=getattr(ident, "identity_id", ""),
            )["history_url"]
            item["portrait_history_url"] = _character_asset_links(
                project=asset_project,
                character_name=target.name,
                kind="identity_portrait",
                identity_id=getattr(ident, "identity_id", ""),
            )["history_url"]
            item.update(_identity_voice_fields(ctx, project_dir, ident))
            identities.append(item)

    return {"ok": True, "data": identities}


@router.get("/projects/{project}/characters/{name}/asset-history")
async def list_character_asset_history(
    project: str,
    name: str,
    kind: str,
    identity_id: str = "",
    user: dict = Depends(get_api_user),
):
    """列出角色资产的历史备份，用于 UI 回看和恢复。"""
    ctx, _username, _project_name, project_dir, _output_dir, store = (
        await _resolve_character_project(project, user, required_role="viewer")
    )
    character = store.get_character(name)
    if character is None:
        return {"ok": False, "error": f"Character '{name}' not found"}
    try:
        target, _identity = _resolve_character_asset_path(
            project_dir=project_dir,
            character=character,
            kind=kind,
            identity_id=identity_id,
        )
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    return {
        "ok": True,
        "data": {
            "kind": kind,
            "identity_id": identity_id,
            "current_url": _asset_url(ctx, project_dir, target),
            "entries": _character_asset_history_entries(
                ctx=ctx,
                project_dir=project_dir,
                target=target,
            ),
        },
    }


@router.post("/projects/{project}/characters/{name}/asset-history/restore")
async def restore_character_asset_history(
    project: str,
    name: str,
    body: CharacterAssetRestoreRequest,
    user: dict = Depends(get_api_user),
):
    """把某个历史备份恢复到角色资产 canonical 槽位。"""
    ctx, _username, _project_name, project_dir, _output_dir, store = (
        await _resolve_character_project(project, user)
    )
    character = store.get_character(name)
    if character is None:
        return {"ok": False, "error": f"Character '{name}' not found"}

    kind = str(getattr(body, "kind", "") or "").strip()
    identity_id = str(getattr(body, "identity_id", "") or "").strip()
    history_id = str(getattr(body, "history_id", "") or "").strip()
    try:
        target, identity = _resolve_character_asset_path(
            project_dir=project_dir,
            character=character,
            kind=kind,
            identity_id=identity_id,
        )
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    entries = _character_asset_history_entries(
        ctx=ctx, project_dir=project_dir, target=target
    )
    allowed_ids = {str(entry.get("history_id") or "") for entry in entries}
    if history_id not in allowed_ids:
        return {"ok": False, "error": "History asset not found"}

    try:
        source = _character_asset_history_path(target, history_id)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    if not source.exists() or not source.is_file():
        return {"ok": False, "error": "History asset not found"}

    target.parent.mkdir(parents=True, exist_ok=True)
    backup = _backup_character_asset(target)
    shutil.copy2(source, target)
    await _sync_restored_identity_asset(store, name, identity, kind, target)
    if kind == "portrait":
        await store.touch_character_asset(name)

    return {
        "ok": True,
        "data": {
            "kind": kind,
            "identity_id": identity_id,
            "restored": True,
            "url": _asset_url(ctx, project_dir, target),
            "backup_history_id": backup.name if backup else "",
        },
    }


@router.patch("/projects/{project}/characters/{name}")
async def update_character(
    project: str,
    name: str,
    body: CharacterUpdate,
    user: dict = Depends(get_api_user),
):
    """编辑角色基本信息。"""
    _ctx, _username, _project_name, _project_dir, _output_dir, store = (
        await _resolve_character_project(project, user)
    )

    character = store.get_character(name)
    if character is None:
        return {"ok": False, "error": f"Character '{name}' not found"}

    updates = body.model_dump(exclude_none=True)
    requested_name = None
    if "name" in updates:
        # 消毒后再查重、再改名：斜杠会让这个角色的 {name} 接口整排 404。
        requested_name = path_safe_asset_name(
            str(updates.pop("name") or "").strip(), kind="character"
        )
        if not requested_name:
            return {"ok": False, "error": "Character name cannot be empty"}

    updated_fields: list[str] = []
    renamed_from = None
    target_name = name

    if requested_name and requested_name != name:
        if store.get_character(requested_name) is not None:
            return {
                "ok": False,
                "error": f"Character '{requested_name}' already exists",
            }
        try:
            await store.rename_character(name, requested_name)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        target_name = requested_name
        renamed_from = name
        updated_fields.append("name")

    if not updates and not updated_fields:
        return {"ok": True, "data": {"message": "No fields to update"}}

    if updates.get("is_main") is True:
        await _unset_other_main_characters(store, target_name)

    if updates:
        await store.update_character(target_name, **updates)
        updated_fields.extend(updates.keys())

    data = {"name": target_name, "updated_fields": updated_fields}
    if renamed_from:
        data["renamed_from"] = renamed_from
    return {"ok": True, "data": data}


@router.post("/projects/{project}/characters/{name}/delete")
async def delete_character(
    project: str,
    name: str,
    user: dict = Depends(get_api_user),
):
    """删除角色。POST 保持与 React active UI 的兼容契约。"""
    _ctx, _username, _project_name, _project_dir, _output_dir, store = (
        await _resolve_character_project(project, user)
    )
    character = store.get_character(name)
    if character is None:
        return {"ok": False, "error": f"Character '{name}' not found"}

    await store.delete_character(name)
    return {"ok": True, "data": {"name": name, "deleted": True}}


@router.get("/projects/{project}/characters/{name}/voice-samples")
async def list_character_voice_samples(
    project: str,
    name: str,
    user: dict = Depends(get_api_user),
):
    """获取角色 IndexTTS2 声线样本插槽。"""
    (
        ctx,
        _username,
        _project_name,
        project_dir,
        _output_dir,
        store,
    ) = await _resolve_character_project(project, user, required_role="viewer")
    character = store.get_character(name)
    if character is None:
        return {"ok": False, "error": f"Character '{name}' not found"}
    async with _locked_character_voice(project_dir, character.name, store) as character:
        return {
            "ok": True,
            "data": _voice_samples_payload(
                ctx=ctx,
                project_dir=project_dir,
                character=character,
            ),
        }


@asynccontextmanager
async def _locked_character_voice(project_dir, name, store):
    journal = CharacterVoiceJournal(project_dir, name, state_dir=Path(store.state_dir))
    async with persistent_voice_lock(journal.path.with_suffix(".lock")):
        yield await _recover_character_voice(journal, name, store)


async def _recover_character_voice(journal, name, store):
    # SQLiteStore.get_character is a request-local cache, not a database read.
    fresh = next((c for c in await store.list_characters() if c.name == name), None)
    if fresh is None:
        raise CandidateStorageError("character_not_found")
    cached = store.get_character(name)
    for field in type(fresh).model_fields:
        setattr(cached, field, getattr(fresh, field))
    journal.recover(cached)
    return cached


async def _publish_character_voice(
    operation,
    *args,
    character,
    finalize,
    save=None,
    storage=None,
    store,
    worker_limiter=None,
    **kwargs,
):
    journal = CharacterVoiceJournal(
        kwargs["project_dir"], kwargs["character_name"], state_dir=Path(store.state_dir)
    )
    slot = kwargs["slot"]

    def publish():
        journal.begin(slot, _voice_slot_metadata(character, slot), save)
        try:
            result = operation(*args, **kwargs)
            journal.published(result if isinstance(result, tuple) else ("", "", ""))
            return result
        except BaseException:
            journal.rollback(journal.read())
            raise

    async def commit(result):
        try:
            data = await finalize(result)
        except BaseException:
            await _recover_character_voice(journal, character.name, store)
            raise
        if save:
            storage.save_receipt(
                save["request_id"],
                save["candidate_id"],
                "character",
                save["target"],
                {k: data[k] for k in ("path", "sha256", "updated_at")},
            )
        journal.finish()
        return data

    return await run_voice_media_operation(
        publish, finalize=commit, worker_limiter=worker_limiter
    )


async def save_generated_character_voice(
    project: str,
    name: str,
    slot: VoiceSlot,
    body: SaveCharacterVoiceRequest,
    user: dict = Depends(get_api_user),
):
    ctx, _, _, project_dir, _, store = await _resolve_character_project(project, user)
    candidate_id = str(body.candidate_id)

    def read_content(storage):
        candidate = _required_candidate(storage, candidate_id)
        if candidate["status"] != "ready":
            raise CandidateStorageError("candidate_not_ready")
        path = storage.output_path(candidate_id)
        if not path.exists():
            raise CandidateStorageError("candidate_audio_missing")
        content = path.read_bytes()
        if voice_content_sha256(content) != candidate["sha256"]:
            raise CandidateStorageError("candidate_persist_failed")
        return "candidate.mp3", content

    return await _save_character_voice_source(
        ctx=ctx, project_dir=project_dir, store=store, name=name, slot=slot,
        body=body, source_id=candidate_id, read_content=read_content,
    )


async def apply_library_character_voice(
    project: str,
    name: str,
    slot: VoiceSlot,
    body: ApplyLibraryVoiceRequest,
    user: dict = Depends(get_api_user),
):
    from novelvideo.audio.voice_design_assets import load_library_voice_asset

    ctx, _, _, project_dir, _, store = await _resolve_character_project(project, user)
    # Preserve the receipt key of legacy UUID requests, including uppercase UUIDs.
    try:
        asset_id = str(UUID(body.asset_id))
    except ValueError:
        asset_id = body.asset_id

    class UnsupportedVoiceSample(Exception):
        pass

    def read_content(_storage):
        filename = ""

        def validate_url(url: str) -> None:
            nonlocal filename
            filename = Path(unquote(urlsplit(url).path)).name
            if not is_supported_voice_sample(filename):
                raise UnsupportedVoiceSample

        try:
            _, content = load_library_voice_asset(project_dir, asset_id, validate_url=validate_url)
        except UnsupportedVoiceSample:
            return voice_error(
                "invalid_input", body.save_request_id, "仅支持 mp3 / wav / m4a / aac / ogg"
            )
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
            return voice_error(
                "candidate_audio_missing",
                body.save_request_id,
                "音频已撤回或删除，请重新选择",
                status_code=409,
            )
        if not content:
            return voice_error("invalid_input", body.save_request_id, "音频文件为空")
        return filename, content

    return await _save_character_voice_source(
        ctx=ctx, project_dir=project_dir, store=store, name=name, slot=slot,
        body=body, source_id=f"library:{asset_id}",
        read_content=read_content,
    )


async def _save_character_voice_source(
    *, ctx, project_dir, store, name, slot, body, source_id, read_content
):
    character = store.get_character(name)
    if character is None:
        raise CandidateStorageError("character_not_found")
    storage = VoiceDesignStorage(ctx)
    candidate_id, request_id = source_id, str(body.save_request_id)
    target = f"{character.name}/{slot}"
    # A request ID cannot concurrently publish to two different characters.
    async with persistent_voice_lock(storage.db_path.with_suffix(".save.lock")):
        async with _locked_character_voice(
            project_dir, character.name, store
        ) as character:
            current = _voice_slot_metadata(character, slot)
            receipt = storage.receipt(request_id)
            if receipt:
                if (receipt["candidate_id"], receipt["kind"], receipt["target"]) != (
                    candidate_id,
                    "character",
                    target,
                ):
                    raise CandidateStorageError("idempotency_conflict")
                if receipt["result"] is not None and receipt["result"] != current:
                    raise CandidateStorageError("slot_changed")
                if receipt["result"] is not None:
                    return {
                        "ok": True,
                        "data": _voice_slot_payload(
                            ctx=ctx,
                            project_dir=project_dir,
                            character=character,
                            slot=slot,
                        ),
                    }
            if current != body.expected_slot.model_dump():
                raise CandidateStorageError("slot_changed")
            if current["path"] and not body.replace_existing:
                raise CandidateStorageError("slot_occupied")
            source = await run_voice_media_operation(read_content, storage)
            if isinstance(source, JSONResponse):
                return source
            filename, content = source

            async def finalize(result):
                rel_path, sha256, updated_at = result
                return await _apply_character_voice_update(
                    ctx=ctx,
                    project_dir=project_dir,
                    character=character,
                    store=store,
                    slot=slot,
                    path=rel_path,
                    sha256=sha256,
                    updated_at=updated_at,
                )

            storage.save_receipt(request_id, candidate_id, "character", target, None)
            data = await _publish_character_voice(
                persist_character_voice_file,
                project_dir=project_dir,
                character_name=character.name,
                slot=slot,
                filename=filename,
                content=content,
                character=character,
                store=store,
                finalize=finalize,
                storage=storage,
                save={
                    "request_id": request_id,
                    "candidate_id": candidate_id,
                    "target": target,
                    "project_id": ctx.project_id,
                    "user_id": ctx.requester_user_id,
                    "state_dir": str(ctx.state_dir),
                    "runtime_dir": str(ctx.runtime_dir),
                },
            )
            return {"ok": True, "data": data}


router.add_api_route(
    "/projects/{project}/characters/{name}/voice-samples/{slot}/save-generated",
    save_generated_character_voice,
    methods=["POST"],
    route_class_override=VoiceDesignRoute,
)
router.add_api_route(
    "/projects/{project}/characters/{name}/voice-samples/{slot}/apply-library",
    apply_library_character_voice,
    methods=["POST"],
    route_class_override=VoiceDesignRoute,
)


@router.post("/projects/{project}/characters/{name}/voice-samples/{slot}/upload")
async def upload_character_voice_sample(
    project: str,
    name: str,
    slot: str,
    file: UploadFile = File(...),
    user: dict = Depends(get_api_user),
):
    """上传角色 IndexTTS2 声线样本。"""
    (
        ctx,
        _username,
        _project_name,
        project_dir,
        _output_dir,
        store,
    ) = await _resolve_character_project(project, user)
    character = store.get_character(name)
    if character is None:
        return {"ok": False, "error": f"Character '{name}' not found"}
    if slot not in VOICE_SAMPLE_SLOTS:
        return {"ok": False, "error": f"Unsupported voice slot: {slot}"}

    filename = file.filename or ""

    async def finalize_voice_update(result):
        rel_path, sha256, updated_at = result
        return await _apply_character_voice_update(
            ctx=ctx,
            project_dir=project_dir,
            character=character,
            store=store,
            slot=slot,
            path=rel_path,
            sha256=sha256,
            updated_at=updated_at,
        )

    try:
        async with _locked_character_voice(project_dir, character.name, store) as character:
            data = await _publish_character_voice(
                _persist_uploaded_character_voice,
                file,
                project_dir=project_dir,
                character_name=character.name,
                slot=slot,
                filename=filename,
                character=character, store=store,
                finalize=finalize_voice_update,
            )
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    return {"ok": True, "data": data}


@router.post("/projects/{project}/characters/{name}/voice-samples/{slot}/record")
async def record_character_voice_sample(
    project: str,
    name: str,
    slot: str,
    body: CharacterVoiceRecordRequest,
    user: dict = Depends(get_api_user),
):
    """保存浏览器录音为角色 IndexTTS2 声线样本。"""
    ctx, username, project_name, project_dir, _output_dir, store = (
        await _resolve_character_project(project, user)
    )
    character = store.get_character(name)
    if character is None:
        return {"ok": False, "error": f"Character '{name}' not found"}
    if slot not in VOICE_SAMPLE_SLOTS:
        return {"ok": False, "error": f"Unsupported voice slot: {slot}"}

    async def finalize_voice_update(result):
        rel_path, sha256, updated_at = result
        return await _apply_character_voice_update(
            ctx=ctx,
            project_dir=project_dir,
            character=character,
            store=store,
            slot=slot,
            path=rel_path,
            sha256=sha256,
            updated_at=updated_at,
        )

    try:
        async with _locked_character_voice(project_dir, character.name, store) as character:
            data = await _publish_character_voice(
                _persist_recorded_character_voice,
                body.data_url,
                project_dir=project_dir,
                character_name=character.name,
                slot=slot,
                character=character, store=store,
                finalize=finalize_voice_update,
            )
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    return {"ok": True, "data": data}


@router.post("/projects/{project}/characters/{name}/voice-samples/{slot}/trim")
async def trim_character_voice_sample(
    project: str,
    name: str,
    slot: str,
    body: CharacterVoiceTrimRequest,
    user: dict = Depends(get_api_user),
):
    """裁剪角色 IndexTTS2 声线样本并写回同一插槽。"""
    ctx, username, project_name, project_dir, _output_dir, store = (
        await _resolve_character_project(project, user)
    )
    character = store.get_character(name)
    if character is None:
        return {"ok": False, "error": f"Character '{name}' not found"}
    if slot not in VOICE_SAMPLE_SLOTS:
        return {"ok": False, "error": f"Unsupported voice slot: {slot}"}

    async def finalize_voice_update(result):
        rel_path, sha256, updated_at = result
        return await _apply_character_voice_update(
            ctx=ctx,
            project_dir=project_dir,
            character=character,
            store=store,
            slot=slot,
            path=rel_path,
            sha256=sha256,
            updated_at=updated_at,
        )

    try:
        async with _locked_character_voice(project_dir, character.name, store) as character:
            data = await _publish_character_voice(
                trim_existing_character_voice_file,
                project_dir=project_dir,
                character_name=character.name,
                slot=slot,
                source_path=body.source_path,
                start_seconds=body.start_seconds,
                duration_seconds=body.duration_seconds,
                character=character, store=store,
                finalize=finalize_voice_update,
            )
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    return {"ok": True, "data": data}


@router.post("/projects/{project}/characters/{name}/voice-samples/{slot}/delete")
async def delete_character_voice_sample(
    project: str,
    name: str,
    slot: str,
    user: dict = Depends(get_api_user),
):
    """清除角色 IndexTTS2 声线样本。"""
    ctx, username, project_name, project_dir, _output_dir, store = (
        await _resolve_character_project(project, user)
    )
    character = store.get_character(name)
    if character is None:
        return {"ok": False, "error": f"Character '{name}' not found"}
    if slot not in VOICE_SAMPLE_SLOTS:
        return {"ok": False, "error": f"Unsupported voice slot: {slot}"}

    async def finalize_voice_delete(_removed):
        return await _apply_character_voice_update(
            ctx=ctx,
            project_dir=project_dir,
            character=character,
            store=store,
            slot=slot,
            path="",
            sha256="",
            updated_at="",
        )

    async with _locked_character_voice(project_dir, character.name, store) as character:
        data = await _publish_character_voice(
            clear_character_voice_file,
            project_dir=project_dir,
            character_name=character.name,
            slot=slot,
            character=character, store=store,
            finalize=finalize_voice_delete,
            worker_limiter=metadata_io_limiter(),
        )
    return {"ok": True, "data": data}


@router.post("/projects/{project}/characters/{name}/identities")
async def add_identity(
    project: str,
    name: str,
    body: IdentityCreate,
    user: dict = Depends(get_api_user),
):
    """为角色新增一个身份。"""
    _ctx, _username, _project_name, _project_dir, _output_dir, store = (
        await _resolve_character_project(project, user)
    )

    character = store.get_character(name)
    if character is None:
        return {"ok": False, "error": f"Character '{name}' not found"}

    from novelvideo.models import CharacterIdentity

    identity_id = f"{name}_{body.identity_name}"
    identity = CharacterIdentity(
        identity_id=identity_id,
        character_name=name,
        identity_name=body.identity_name,
        age_group=body.age_group,
        appearance_details=body.appearance_details,
        source="api",
    )

    await store.add_character_identity(name, identity)

    return {
        "ok": True,
        "data": {
            "identity_id": identity_id,
            "identity_name": body.identity_name,
            "age_group": body.age_group,
            "appearance_details": body.appearance_details,
        },
    }


@router.patch("/projects/{project}/characters/{name}/identities/{identity_id}")
async def update_identity(
    project: str,
    name: str,
    identity_id: str,
    body: IdentityUpdate,
    user: dict = Depends(get_api_user),
):
    """编辑角色身份属性。"""
    _ctx, _username, _project_name, _project_dir, _output_dir, store = (
        await _resolve_character_project(project, user)
    )

    character = store.get_character(name)
    if character is None:
        return {"ok": False, "error": f"Character '{name}' not found"}

    updates = body.model_dump(exclude_none=True)
    if not updates:
        return {"ok": True, "data": {"message": "No fields to update"}}

    await store.update_character_identity(name, identity_id, **updates)

    return {
        "ok": True,
        "data": {"identity_id": identity_id, "updated_fields": list(updates.keys())},
    }


@router.delete("/projects/{project}/characters/{name}/identities/{identity_id}")
async def delete_identity(
    project: str,
    name: str,
    identity_id: str,
    user: dict = Depends(get_api_user),
):
    """删除角色身份。"""
    _ctx, _username, _project_name, _project_dir, _output_dir, store = (
        await _resolve_character_project(project, user)
    )

    character = store.get_character(name)
    if character is None:
        return {"ok": False, "error": f"Character '{name}' not found"}

    await store.delete_character_identity(name, identity_id)

    return {"ok": True, "data": {"identity_id": identity_id, "message": "身份已删除"}}


@router.post("/projects/{project}/characters/{name}/portrait-async")
async def generate_single_portrait_async(
    project: str,
    name: str,
    body: PortraitGenRequest = PortraitGenRequest(),
    user: dict = Depends(get_api_user),
):
    """启动单角色 Portrait 后台任务。"""
    ctx, username, project_name, project_dir, _output_dir, _store = (
        await _resolve_character_project(project, user)
    )

    config = load_project_config(username, project_name)
    scope = f"character:{name}:portrait"
    style = body.style or config.get("visual_style", "chinese_period_drama")
    model = _resolve_character_image_model(username, project_name, body.model)
    billing = _character_image_billing_metadata(model)
    if ctx is not None:
        queued = await get_task_backend().enqueue_project_task(
            ctx,
            product_surface="mainline",
            task_type="character_portrait",
            queue_kind="default",
            episode=0,
            scope=scope,
            payload={
                "mode": "portrait",
                "task_type": "character_portrait",
                "character_name": name,
                "style": style,
                "model": model,
                "scope": scope,
                "output_dir": str(project_dir),
                "billing": billing,
            },
        )
        return {
            "ok": True,
            "task_type": "character_portrait",
            "scope": scope,
            "task_id": queued.task_state.task_id,
            "task_key": project_task_state_key(
                "character_portrait", ctx.project_id, 0, scope=scope
            ),
            "backend": queued.backend,
            "queue": queued.queue,
            "message": f"肖像生成任务已进入队列: {name}",
        }

    return {"ok": False, "error": "肖像生成需要 project context"}


@router.post("/projects/{project}/characters/{name}/portrait")
async def generate_single_portrait(
    project: str,
    name: str,
    body: PortraitGenRequest,
    user: dict = Depends(get_api_user),
):
    """为单个角色生成肖像（face close-up）。"""
    logger.info(
        "[%s] generate_single_portrait: %s, model=%s", project, name, body.model
    )
    ctx, username, project_name, project_dir, output_dir, store = (
        await _resolve_character_project(project, user)
    )

    character = store.get_character(name)
    if character is None:
        return {"ok": False, "error": f"Character '{name}' not found"}

    proj_config = load_project_config(username, project_name)
    style = body.style or proj_config.get("visual_style", "chinese_period_drama")

    from novelvideo.generators.image_generator import (
        generate_character_reference_unified,
    )

    # 备份旧肖像
    portrait_path = compute_portrait_path(project_dir, name)
    if portrait_path and Path(portrait_path).exists():
        ts = datetime.now().strftime("%Y%m%d%H%M%S")
        backup = Path(portrait_path).with_name(f"portrait_{ts}.png")
        shutil.copy(portrait_path, backup)

    paths = await generate_character_reference_unified(
        character_name=name,
        appearance_prompt=(
            character.face_prompt if hasattr(character, "face_prompt") else ""
        ),
        style=style,
        ethnicity=body.ethnicity,
        model=_resolve_character_image_model(username, project_name, body.model),
        output_dir=output_dir,
        project_dir=str(project_dir),
    )

    if not paths:
        return {"ok": False, "error": "Portrait generation failed"}

    # 复制为标准肖像路径
    char_dir = project_dir / "assets" / "characters" / name
    char_dir.mkdir(parents=True, exist_ok=True)
    final_path = char_dir / "portrait.png"
    shutil.copy(paths[0], final_path)
    # Canonical URLs in the lightweight list are versioned by the SQLite row,
    # so publishing a new file must advance that revision as part of the write.
    await store.touch_character_asset(name)

    portrait_url = _asset_url(ctx, project_dir, final_path)

    return {"ok": True, "data": {"portrait_url": portrait_url}}


@router.post("/projects/{project}/characters/{name}/portrait/upload")
async def upload_portrait(
    project: str,
    name: str,
    file: UploadFile = File(...),
    user: dict = Depends(get_api_user),
):
    """上传角色肖像图片。"""
    logger.info("[%s] upload_portrait: %s", project, name)
    ctx, _username, _project_name, project_dir, _output_dir, store = (
        await _resolve_character_project(project, user)
    )

    character = store.get_character(name)
    if character is None:
        return {"ok": False, "error": f"Character '{name}' not found"}

    char_dir = project_dir / "assets" / "characters" / name
    portrait_path = char_dir / "portrait.png"

    async def touch_portrait(_result):
        await store.touch_character_asset(name)

    await run_asset_upload_operation(
        _persist_uploaded_character_image,
        file,
        portrait_path,
        finalize=touch_portrait,
    )

    portrait_url = _asset_url(ctx, project_dir, portrait_path)

    return {"ok": True, "data": {"portrait_url": portrait_url}}


@router.post("/projects/{project}/characters/{name}/identities/{identity_name}/upload")
async def upload_identity_image(
    project: str,
    name: str,
    identity_name: str,
    file: UploadFile = File(...),
    user: dict = Depends(get_api_user),
):
    """上传角色身份图片。"""
    logger.info("[%s] upload_identity_image: %s/%s", project, name, identity_name)
    ctx, _username, _project_name, project_dir, _output_dir, store = (
        await _resolve_character_project(project, user)
    )

    character = store.get_character(name)
    if character is None:
        return {"ok": False, "error": f"Character '{name}' not found"}

    identities_dir = project_dir / "assets" / "characters" / name / "identities"
    img_path = identities_dir / f"{identity_name}.png"
    await run_asset_upload_operation(_persist_uploaded_character_image, file, img_path)

    image_url = _asset_url(ctx, project_dir, img_path)

    return {"ok": True, "data": {"image_url": image_url}}


@router.post(
    "/projects/{project}/characters/{name}/identities/{identity_id}/image/delete"
)
async def delete_identity_image(
    project: str,
    name: str,
    identity_id: str,
    user: dict = Depends(get_api_user),
):
    _ctx, _username, _project_name, _project_dir, _output_dir, store = (
        await _resolve_character_project(project, user)
    )
    deleted = await store.delete_identity_image(name, identity_id)
    return {"ok": True, "data": {"deleted": deleted}}


@router.post(
    "/projects/{project}/characters/{name}/identities/{identity_id}/costume/upload"
)
async def upload_identity_costume(
    project: str,
    name: str,
    identity_id: str,
    file: UploadFile = File(...),
    user: dict = Depends(get_api_user),
):
    ctx, username, project_name, project_dir, _output_dir, store = (
        await _resolve_character_project(project, user)
    )
    lock_key = (
        "character-costume",
        str(project_dir.resolve()),
        name,
        identity_id,
    )
    async with asset_resource_lock(lock_key):
        character = store.get_character(name)
        if character is None:
            return {"ok": False, "error": f"Character '{name}' not found"}
        identity = _identity_by_id(character, identity_id)
        if identity is None:
            return {"ok": False, "error": f"Identity '{identity_id}' not found"}

        safe_name = _safe_asset_name(identity.identity_name)
        identities_dir = project_dir / "assets" / "characters" / name / "identities"
        target = identities_dir / f"{safe_name}_costume.png"

        async def update_costume_path(_result):
            await store.update_character_identity(
                name, identity_id, costume_image=str(target)
            )

        await run_asset_upload_operation(
            _persist_uploaded_character_image,
            file,
            target,
            finalize=update_costume_path,
        )
    return {
        "ok": True,
        "data": {"costume_image_url": _asset_url(ctx, project_dir, target)},
    }


@router.post(
    "/projects/{project}/characters/{name}/identities/{identity_id}/costume/delete"
)
async def delete_identity_costume(
    project: str,
    name: str,
    identity_id: str,
    user: dict = Depends(get_api_user),
):
    ctx, _username, _project_name, project_dir, _output_dir, store = (
        await _resolve_character_project(project, user)
    )
    lock_key = (
        "character-costume",
        str(project_dir.resolve()),
        name,
        identity_id,
    )
    async with asset_resource_lock(lock_key):
        character = store.get_character(name)
        if character is None:
            return {"ok": False, "error": f"Character '{name}' not found"}
        identity = _identity_by_id(character, identity_id)
        if identity is None:
            return {"ok": False, "error": f"Identity '{identity_id}' not found"}

        candidate_paths: list[Path] = []
        computed = compute_identity_costume_path(
            project_dir, name, identity.identity_name
        )
        if computed:
            candidate_paths.append(Path(computed))
        saved = str(getattr(identity, "costume_image", "") or "").strip()
        if saved:
            candidate_paths.append(Path(saved))

        deleted = False
        seen: set[Path] = set()
        for path in candidate_paths:
            if path in seen:
                continue
            seen.add(path)
            if path.exists():
                path.unlink()
                deleted = True

        await store.update_character_identity(name, identity_id, costume_image="")
        if hasattr(identity, "costume_image"):
            setattr(identity, "costume_image", "")
    return {"ok": True, "data": {"deleted": deleted}}


@router.post(
    "/projects/{project}/characters/{name}/identities/{identity_id}/portrait/upload"
)
async def upload_identity_portrait(
    project: str,
    name: str,
    identity_id: str,
    file: UploadFile = File(...),
    user: dict = Depends(get_api_user),
):
    ctx, username, project_name, project_dir, _output_dir, store = (
        await _resolve_character_project(project, user)
    )
    character = store.get_character(name)
    if character is None:
        return {"ok": False, "error": f"Character '{name}' not found"}
    identity = _identity_by_id(character, identity_id)
    if identity is None:
        return {"ok": False, "error": f"Identity '{identity_id}' not found"}

    safe_name = _safe_asset_name(identity.identity_name)
    identities_dir = project_dir / "assets" / "characters" / name / "identities"
    target = identities_dir / f"{name}_{safe_name}_portrait.png"

    async def update_portrait_path(_result):
        await store.update_character_identity(
            name, identity_id, portrait_image=str(target)
        )

    await run_asset_upload_operation(
        _persist_uploaded_character_image,
        file,
        target,
        finalize=update_portrait_path,
    )
    return {
        "ok": True,
        "data": {"portrait_image_url": _asset_url(ctx, project_dir, target)},
    }


@router.post(
    "/projects/{project}/characters/{name}/identities/{identity_id}/portrait/generate-async"
)
async def generate_identity_portrait_async(
    project: str,
    name: str,
    identity_id: str,
    body: IdentityImageGenRequest = IdentityImageGenRequest(),
    user: dict = Depends(get_api_user),
):
    ctx, username, project_name, project_dir, _output_dir, store = (
        await _resolve_character_project(project, user)
    )
    character = store.get_character(name)
    if character is None:
        return {"ok": False, "error": f"Character '{name}' not found"}
    identity = _identity_by_id(character, identity_id)
    if identity is None:
        return {"ok": False, "error": f"Identity '{identity_id}' not found"}

    config = load_project_config(username, project_name)
    scope = f"character:{name}:identity_portrait:{identity.identity_name}"
    style = body.style or config.get("visual_style", "chinese_period_drama")
    model = _resolve_character_image_model(username, project_name, body.model)
    billing = _character_image_billing_metadata(model)
    if ctx is not None:
        queued = await get_task_backend().enqueue_project_task(
            ctx,
            product_surface="mainline",
            task_type="character_portrait",
            queue_kind="default",
            episode=0,
            scope=scope,
            payload={
                "mode": "identity_portrait",
                "task_type": "character_portrait",
                "character_name": name,
                "identity_id": identity_id,
                "identity_name": identity.identity_name,
                "style": style,
                "model": model,
                "scope": scope,
                "output_dir": str(project_dir),
                "billing": billing,
            },
        )
        return {
            "ok": True,
            "task_type": "character_portrait",
            "scope": scope,
            "task_id": queued.task_state.task_id,
            "task_key": project_task_state_key(
                "character_portrait", ctx.project_id, 0, scope=scope
            ),
            "backend": queued.backend,
            "queue": queued.queue,
            "message": f"身份 Portrait 生成任务已进入队列: {identity.identity_name}",
        }

    return {"ok": False, "error": "身份 Portrait 生成需要 project context"}


@router.post(
    "/projects/{project}/characters/{name}/identities/{identity_id}/portrait/generate"
)
async def generate_identity_portrait(
    project: str,
    name: str,
    identity_id: str,
    body: IdentityImageGenRequest = IdentityImageGenRequest(),
    user: dict = Depends(get_api_user),
):
    """同步生成身份级 portrait，供旧调用保留。新 UI 应优先使用 async。"""
    ctx, username, project_name, project_dir, _output_dir, store = (
        await _resolve_character_project(project, user)
    )
    character = store.get_character(name)
    if character is None:
        return {"ok": False, "error": f"Character '{name}' not found"}
    identity = _identity_by_id(character, identity_id)
    if identity is None:
        return {"ok": False, "error": f"Identity '{identity_id}' not found"}
    if not getattr(identity, "face_prompt", ""):
        return {"ok": False, "error": "该身份无 face_prompt，无需独立 Portrait"}

    from novelvideo.generators import generate_character_reference_unified

    config = load_project_config(username, project_name)
    safe_name = _safe_asset_name(identity.identity_name)
    identities_dir = project_dir / "assets" / "characters" / name / "identities"
    identities_dir.mkdir(parents=True, exist_ok=True)
    target = identities_dir / f"{name}_{safe_name}_portrait.png"
    tmp_dir = identities_dir / f".tmp_identity_portrait_{datetime.now():%Y%m%d%H%M%S%f}"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    try:
        paths = await generate_character_reference_unified(
            character_name=name,
            appearance_prompt=str(identity.face_prompt).strip(),
            output_dir=str(tmp_dir),
            count=1,
            use_mock=False,
            style=body.style or config.get("visual_style", "chinese_period_drama"),
            ethnicity=config.get("ethnicity", "Chinese"),
            model=_resolve_character_image_model(username, project_name, body.model),
            project_dir=str(project_dir),
            usage_task_type="character_portrait",
            usage_scope=f"character:{name}:identity_portrait:{identity.identity_name}",
            identity_name=identity.identity_name,
        )
        if not paths:
            return {"ok": False, "error": "身份 Portrait 生成失败"}
        if target.exists():
            backup = (
                identities_dir
                / f"{name}_{safe_name}_portrait_{datetime.now():%Y%m%d%H%M%S}.png"
            )
            shutil.copy(target, backup)
        shutil.copy(paths[0], target)
        await store.update_character_identity(
            name, identity_id, portrait_image=str(target)
        )
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    return {
        "ok": True,
        "data": {"portrait_image_url": _asset_url(ctx, project_dir, target)},
    }


@router.post(
    "/projects/{project}/characters/{name}/identities/{identity_id}/generate-async"
)
async def generate_identity_image_async(
    project: str,
    name: str,
    identity_id: str,
    body: IdentityImageGenRequest = IdentityImageGenRequest(),
    user: dict = Depends(get_api_user),
):
    ctx, username, project_name, project_dir, _output_dir, store = (
        await _resolve_character_project(project, user)
    )
    character = store.get_character(name)
    if character is None:
        return {"ok": False, "error": f"Character '{name}' not found"}
    identity = _identity_by_id(character, identity_id)
    if identity is None:
        return {"ok": False, "error": f"Identity '{identity_id}' not found"}

    if (
        ctx is not None
        and not identity.is_age_variant(character.age_group)
        and not compute_portrait_path(project_dir, character.name)
    ):
        portrait_task = await asyncio.to_thread(
            get_task_manager().get_task_for_project,
            ctx,
            "character_portrait",
            0,
            scope=f"character:{character.name}:portrait",
        )
        # Episode auto recovers genuinely missing portraits from the worker's failure.
        if portrait_task is not None and portrait_task.status in ACTIVE_PROJECT_TASK_STATUSES:
            return {
                "ok": False,
                "error": f"角色「{character.name}」的 Portrait（面部特写）正在生成，完成后再生成身份图",
            }

    config = load_project_config(username, project_name)
    scope = f"character:{name}:identity:{identity.identity_name}"
    style = body.style or config.get("visual_style", "chinese_period_drama")
    model = _resolve_character_image_model(username, project_name, body.model)
    billing = _character_image_billing_metadata(model, image_role="identity")
    if ctx is not None:
        queued = await get_task_backend().enqueue_project_task(
            ctx,
            product_surface="mainline",
            task_type="identity_image",
            queue_kind="default",
            episode=0,
            scope=scope,
            payload={
                "mode": "identity_image",
                "task_type": "identity_image",
                "character_name": name,
                "identity_id": identity_id,
                "identity_name": identity.identity_name,
                "style": style,
                "model": model,
                "scope": scope,
                "output_dir": str(project_dir),
                "billing": billing,
            },
        )
        return {
            "ok": True,
            "task_type": "identity_image",
            "scope": scope,
            "task_id": queued.task_state.task_id,
            "task_key": project_task_state_key(
                "identity_image", ctx.project_id, 0, scope=scope
            ),
            "backend": queued.backend,
            "queue": queued.queue,
            "message": f"身份图生成任务已进入队列: {identity.identity_name}",
        }

    return {"ok": False, "error": "身份图生成需要 project context"}


@router.get("/projects/{project}/characters/{name}/identities/{identity_id}/attempts")
async def get_identity_attempts(
    project: str,
    name: str,
    identity_id: str,
    user: dict = Depends(get_api_user),
):
    _ctx, _username, _project_name, project_dir, _output_dir, store = (
        await _resolve_character_project(project, user, required_role="viewer")
    )
    character = store.get_character(name)
    if character is None:
        return {"ok": False, "error": f"Character '{name}' not found"}
    identity = _identity_by_id(character, identity_id)
    if identity is None:
        return {"ok": False, "error": f"Identity '{identity_id}' not found"}
    safe_name = _safe_asset_name(identity.identity_name)
    identities_dir = project_dir / "assets" / "characters" / name / "identities"
    image_attempts = len(
        [
            p
            for p in identities_dir.glob(f"{safe_name}*.png")
            if not p.name.endswith("_costume.png") and "_portrait" not in p.stem
        ]
    )
    portrait_attempts = sum(
        1
        for path in identities_dir.glob(f"*{safe_name}_portrait*.png")
        if path.is_file() and not path.name.startswith(".")
    )
    return {
        "ok": True,
        "data": {
            "image_attempts": image_attempts,
            "portrait_attempts": portrait_attempts,
        },
    }


@router.post("/projects/{project}/characters/{name}/identities/{identity_id}/generate")
async def generate_identity_image(
    project: str,
    name: str,
    identity_id: str,
    body: IdentityImageGenRequest = IdentityImageGenRequest(),
    user: dict = Depends(get_api_user),
):
    """基于角色肖像生成身份参考图（Identity Locking）。"""
    from novelvideo.generators.image_generator import generate_identity_image_unified

    logger.info(
        "[%s] generate_identity_image: %s/%s, model=%s",
        project,
        name,
        identity_id,
        body.model,
    )
    ctx, username, project_name, project_dir, _output_dir, store = (
        await _resolve_character_project(project, user)
    )

    character = store.get_character(name)
    if character is None:
        return {"ok": False, "error": f"Character '{name}' not found"}

    # 查找身份
    identity = None
    for id_ in character.identities or []:
        if id_.identity_id == identity_id:
            identity = id_
            break
    if identity is None:
        return {"ok": False, "error": f"Identity '{identity_id}' not found"}

    costume_image = compute_identity_costume_path(
        project_dir, name, identity.identity_name
    ) or (getattr(identity, "costume_image", "") or "")
    identity_portrait = compute_identity_portrait_path(
        project_dir, name, identity.identity_name
    ) or (getattr(identity, "portrait_image", "") or "")
    identity_age = getattr(identity, "age_group", "") or ""
    char_age = getattr(character, "age_group", "youth") or "youth"
    is_age_variant = bool(identity_age and identity_age != char_age)
    has_costume_image = bool(costume_image and Path(costume_image).exists())
    has_identity_portrait = bool(identity_portrait and Path(identity_portrait).exists())
    if (
        not identity.appearance_details
        and not getattr(identity, "face_prompt", "")
        and not has_costume_image
    ):
        return {
            "ok": False,
            "error": "Identity has no appearance_details, face_prompt, or costume_image",
        }

    # 输出路径
    identities_dir = project_dir / "assets" / "characters" / name / "identities"
    identities_dir.mkdir(parents=True, exist_ok=True)
    safe_identity_name = re.sub(r'[/\\:*?"<>|]', "_", identity.identity_name)
    output_path = identities_dir / f"{safe_identity_name}.png"

    # 备份旧文件
    if output_path.exists():
        ts = datetime.now().strftime("%Y%m%d%H%M%S")
        backup = identities_dir / f"{safe_identity_name}_{ts}.png"
        shutil.copy(output_path, backup)

    # 读取项目配置获取默认 style/ethnicity
    proj_config = load_project_config(username, project_name)

    face_override = getattr(identity, "face_prompt", "") or ""
    identity_scope = f"character:{name}:identity:{identity.identity_name}"
    if is_age_variant:
        combined_prompt = (
            ""
            if has_identity_portrait and has_costume_image
            else (
                identity.appearance_details
                if has_identity_portrait
                else (
                    face_override
                    if has_costume_image
                    else (
                        f"{face_override}\n{identity.appearance_details}"
                        if identity.appearance_details
                        else face_override
                    )
                )
            )
        )
        result = await generate_identity_image_unified(
            character_name=name,
            identity_prompt=combined_prompt,
            reference_image_path=identity_portrait if has_identity_portrait else "",
            output_path=str(output_path),
            character_tag=getattr(identity, "character_tag", ""),
            ethnicity=proj_config.get("ethnicity", "Chinese"),
            style=body.style or proj_config.get("visual_style"),
            model=_resolve_character_image_model(username, project_name, body.model),
            project_dir=str(project_dir),
            costume_image_path=costume_image if has_costume_image else "",
            usage_task_type="identity_image",
            usage_scope=identity_scope,
            identity_name=identity.identity_name,
        )
    else:
        portrait_path = compute_portrait_path(project_dir, name)
        if not portrait_path or not Path(portrait_path).exists():
            return {
                "ok": False,
                "error": f"Character '{name}' has no portrait. Generate portrait first",
            }

        result = await generate_identity_image_unified(
            character_name=name,
            identity_prompt="" if has_costume_image else identity.appearance_details,
            reference_image_path=str(portrait_path),
            output_path=str(output_path),
            character_tag=getattr(identity, "character_tag", ""),
            ethnicity=proj_config.get("ethnicity", "Chinese"),
            style=body.style or proj_config.get("visual_style"),
            model=_resolve_character_image_model(username, project_name, body.model),
            project_dir=str(project_dir),
            costume_image_path=costume_image if has_costume_image else "",
            usage_task_type="identity_image",
            usage_scope=identity_scope,
            identity_name=identity.identity_name,
        )

    if isinstance(result, bool):
        success = result
        error_msg = "Identity image generation failed"
    else:
        success = result.get("success", False)
        error_msg = result.get("error", "Identity image generation failed")
    if not success:
        return {"ok": False, "error": error_msg}

    image_url = _asset_url(
        ctx,
        project_dir,
        project_dir
        / "assets"
        / "characters"
        / name
        / "identities"
        / f"{safe_identity_name}.png",
    )

    return {"ok": True, "data": {"image_url": image_url}}
