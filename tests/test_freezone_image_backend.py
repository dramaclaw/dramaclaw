from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import get_args
from urllib.parse import unquote, urlsplit

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from PIL import Image

from novelvideo.api.routes import freezone as freezone_routes
from novelvideo.api.routes.freezone import (
    FREEZONE_DEFAULT_IMAGE_MODEL,
    _build_erase_prompt,
    _build_scene_360_prompt,
    _build_template_edit_prompt,
    _infer_scene_id_from_master_path,
    _merge_restored_preset_canvas,
    _resolve_freezone_image_provider,
    _resolve_outpaint_aspect_ratio,
    _split_provider_and_model,
    _template_edit_aspect_ratio,
)
from novelvideo.api.schemas import CanvasPayload, FreezoneImageTemplateMode, PresetCanvasRequest, PushRequest
from novelvideo.config import NEWAPI_IMAGE_MODEL, OPENAI_IMAGE_MODEL
from novelvideo.freezone import image_node
from novelvideo.freezone.presets import (
    build_canvas_payload_from_context,
    canvas_id_for_preset,
    preset_key_for_request,
)
from novelvideo.freezone.route_helpers import build_camera_prompt as _build_camera_prompt
from novelvideo.freezone.skill_registry import (
    SKILL_SCHEMA_VERSION,
    CanvasGraphPatch,
    SkillRunOutput,
    SkillRunRequest,
    get_skill,
    list_skills,
)
from novelvideo.models import NO_CHARACTER_MARKER
from novelvideo.project_context import ProjectContext
from novelvideo.shared.billing_errors import (
    BillingRuleNotConfiguredError,
    InsufficientCreditsError,
)
from novelvideo.stage_asset_tasks import resolve_scene_360_image_model
from novelvideo.task_backend.limits import ProjectUserTaskLimitExceeded
from novelvideo.task_state import get_task_manager


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "entry", ["frame", "standalone_frame", "sketch", "beat_sketch", "director"]
)
@pytest.mark.parametrize(
    "selection,model",
    [
        ("newapi_gpt_image2", "LingShan-G2"),
        ("newapi_nanobanana2", "LingShan-NB-2"),
    ],
)
@pytest.mark.parametrize("quality", ["low", "medium", "high"])
@pytest.mark.parametrize("aspect", ["2:3", "16:9"])
async def test_mainline_canvas_enqueue_carries_effective_feature_price(
    tmp_path,
    monkeypatch,
    entry,
    selection,
    model,
    quality,
    aspect,
):
    from novelvideo import config as image_config, project_config
    from novelvideo.ports.local.projection import NoOpTaskProjection
    from novelvideo.ports.registry import register_port

    register_port("task_projection", NoOpTaskProjection())
    monkeypatch.setattr(
        project_config,
        "load_project_config",
        lambda *_: {
            "render_image_selection": selection,
            "sketch_image_selection": selection,
        },
    )
    monkeypatch.setattr(
        project_config,
        "load_project_config_file",
        lambda *_: {
            "sketch_image_selection": selection,
        },
    )
    monkeypatch.setattr(image_config, "OPENAI_SKETCH_IMAGE_QUALITY", quality)
    monkeypatch.setenv("DIRECTOR_CONTROL_SKETCH_IMAGE_QUALITY", quality)
    monkeypatch.delenv("DIRECTOR_CONTROL_SKETCH_IMAGE_SELECTION", raising=False)
    # This legacy setting is not a generate_grid override: mode_key wins.
    monkeypatch.setenv("DIRECTOR_CONTROL_SKETCH_IMAGE_SIZE", "4K")
    for key, name in [
        ("newapi_gpt_image2", "LingShan-G2"),
        ("newapi_nanobanana2", "LingShan-NB-2"),
    ]:
        monkeypatch.setitem(
            image_config.IMAGE_GENERATION_SELECTIONS,
            key,
            {
                "provider": "newapi",
                "model": name,
                "label": name,
            },
        )
    ctx = _project_ctx(tmp_path)
    source = ctx.output_dir / "freezone" / "source.png"
    _write_image(source, size=(160, 90) if aspect == "16:9" else (80, 120))
    url = "/api/v1/projects/proj_freezone/media/freezone/source.png"
    captured = {}

    async def store(_ctx):
        return _FakeContextBeatStore()

    async def enqueue(_ctx, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="billing-test"),
            backend="celery",
            queue="test",
        )

    monkeypatch.setattr(freezone_routes, "make_sqlite_store_for_context", store)
    monkeypatch.setattr(
        freezone_routes,
        "get_task_backend",
        lambda: SimpleNamespace(enqueue_project_task=enqueue),
    )
    common = dict(
        ctx=ctx, username="admin", project_name="demo", project_dir=ctx.output_dir
    )
    if entry == "frame":
        await freezone_routes._start_or_enqueue_mainline_frame_from_context_job(
            **common,
            episode=1,
            beat=8,
            beat_payload=None,
            sketch_url=url,
            reference_urls=[],
            quality=quality,
        )
    elif entry == "standalone_frame":
        await freezone_routes._start_or_enqueue_standalone_frame_from_context_job(
            **common,
            beat_input=freezone_routes.ResolvedSkillInput(
                **_standalone_skill_beat_input()
            ),
            sketch_url=url,
            reference_urls=[],
            quality=quality,
        )
    elif entry == "sketch":
        await freezone_routes._start_or_enqueue_mainline_sketch_from_context_job(
            **common,
            episode=1,
            beat=8,
            beat_payload=None,
            background_url=url,
            aspect_ratio=aspect,
        )
    elif entry == "beat_sketch":
        await freezone_routes._start_or_enqueue_mainline_beat_sketch_task(
            **common,
            episode=1,
            beat=8,
            canvas_id=None,
            node_id=None,
        )
    else:
        await freezone_routes._start_or_enqueue_mainline_director_control_sketch_job(
            ctx=ctx,
            project_dir=ctx.output_dir,
            episode=1,
            beat=8,
            director_combined_url=url,
            aspect_ratio=aspect,
            canvas_id=None,
            node_id=None,
        )
    feature = (
        "render_regen"
        if "frame" in entry
        else "director_control_to_sketch" if entry == "director" else "sketch_regen"
    )
    params = {"size": "1K"}
    if selection == "newapi_gpt_image2":
        params["quality"] = quality
    assert captured["payload"]["billing"] == {
        "feature_key": f"mainline.{feature}",
        "pricing_kind": "image",
        "pricing_model": model,
        "pricing_params": params,
    }
    if entry != "director":
        assert captured["payload"]["config"]["image_generation_selection"] == selection


def test_director_canvas_billing_uses_projection_and_director_override(monkeypatch):
    from novelvideo import project_config

    def no_local_read(*_):
        raise AssertionError("projected director task must use its projected model")

    monkeypatch.setattr(project_config, "load_project_config_file", no_local_read)
    monkeypatch.delenv("DIRECTOR_CONTROL_SKETCH_IMAGE_SELECTION", raising=False)
    projection = {
        "projection": {
            "projection_version": 1,
            "task_type": "mainline_director_control_sketch",
            "fields": {
                "sketch_image_selection": "newapi_nanobanana2",
                "beats": [],
                "characters": [],
                "sketch_colors": {},
                "visual_style": "",
            },
        }
    }
    args = dict(
        username="admin",
        project_name="demo",
        mode_key="1x1_16-9_sketch",
        projection_payload=projection,
    )
    billing = freezone_routes._director_sketch_task_billing(**args)
    assert (
        billing["pricing_model"]
        == freezone_routes.IMAGE_GENERATION_SELECTIONS["newapi_nanobanana2"]["model"]
    )
    assert billing["pricing_params"] == {"size": "1K"}
    monkeypatch.setenv("DIRECTOR_CONTROL_SKETCH_IMAGE_SELECTION", "newapi_gpt_image2")
    monkeypatch.setenv("DIRECTOR_CONTROL_SKETCH_IMAGE_QUALITY", "high")
    billing = freezone_routes._director_sketch_task_billing(**args)
    assert (
        billing["pricing_model"]
        == freezone_routes.IMAGE_GENERATION_SELECTIONS["newapi_gpt_image2"]["model"]
    )
    assert billing["pricing_params"] == {"size": "1K", "quality": "high"}


def _project_ctx(tmp_path: Path) -> ProjectContext:
    return ProjectContext(
        project_id="proj_freezone",
        project_name="demo",
        owner_type="user",
        owner_id="owner_1",
        owner_username="admin",
        requester_user_id="owner_1",
        requester_username="admin",
        requester_principals=(("user", "owner_1"),),
        effective_role="editor",
        home_node_id="node_a",
        output_dir=tmp_path / "output" / "admin" / "demo",
        state_dir=tmp_path / "state" / "admin" / "demo",
        runtime_dir=tmp_path / "runtime" / "admin" / "demo",
        is_home_node=True,
    )


def _write_image(path: Path, size: tuple[int, int] = (120, 80), mode: str = "RGBA") -> None:
    image = Image.new(mode, size, (255, 0, 0, 255))
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, format="PNG")


class _FakeBeatStore:
    def __init__(self) -> None:
        self.updated_scene_refs: list[dict] = []

    async def get_beats_as_dicts(self, episode: int) -> list[dict]:
        assert episode == 1
        return [
            {
                "episode_number": 1,
                "beat_number": 2,
                "scene_ref": {"scene_id": "兰州拉面馆", "render_anchor_id": "master"},
            }
        ]

    async def update_beat_asset(
        self,
        *,
        episode_number: int,
        beat_number: int,
        scene_ref: dict | None = None,
        **_kwargs,
    ) -> None:
        self.updated_scene_refs.append(
            {
                "episode_number": episode_number,
                "beat_number": beat_number,
                "scene_ref": scene_ref,
            }
        )

    async def close(self) -> None:
        pass


class _FakeContextBeatStore:
    async def get_beats_as_dicts(self, episode: int) -> list[dict]:
        assert episode == 1
        return [
            {
                "episode_number": 1,
                "beat_number": 8,
                "scene_ref": {"name": "兰州拉面馆"},
                "narration_segment": "男青年盯着桌上的账单。",
                "visual_description": "男青年坐在拉面馆木桌前，右手停在碗边。",
                "detected_identities": ["面馆男青年"],
                "detected_props": ["账单"],
            }
        ]


class _FakeAssetRevisionStore:
    def __init__(self) -> None:
        self.characters: list[str] = []
        self.scenes: list[str] = []
        self.props: list[str] = []
        self.closed = False

    async def touch_character_asset(self, name: str) -> bool:
        self.characters.append(name)
        return True

    async def touch_scene_asset(self, name: str) -> bool:
        self.scenes.append(name)
        return True

    async def touch_prop_asset(self, name: str) -> bool:
        self.props.append(name)
        return True

    async def close(self) -> None:
        self.closed = True


def _patch_freezone_project(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    username: str = "admin",
    project: str = "58",
) -> tuple[Path, Path]:
    project_dir = tmp_path / "project"
    output_dir = tmp_path / "output"
    ctx = _project_ctx(tmp_path)

    async def fake_resolve_freezone_project(*_args, **_kwargs):
        return ctx, username, project, project_dir, str(output_dir)

    monkeypatch.setattr(freezone_routes, "_resolve_freezone_project", fake_resolve_freezone_project)
    return project_dir, output_dir


def _canvas_state_dir(tmp_path: Path) -> Path:
    return _project_ctx(tmp_path).state_dir


def _write_canvas_with_node(tmp_path: Path, canvas_id: str, node: dict) -> None:
    path = _canvas_state_dir(tmp_path) / "freezone" / "canvases" / f"{canvas_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"canvas_id": canvas_id, "nodes": [node], "edges": []}, ensure_ascii=False),
        encoding="utf-8",
    )


def _patch_celery_edit_enqueue(
    monkeypatch: pytest.MonkeyPatch,
    captured: dict[str, object],
    *,
    task_id: str = "task_edit",
) -> None:
    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs.get("payload") or {})
        captured["task_type"] = kwargs.get("task_type")
        captured["queue_kind"] = kwargs.get("queue_kind")
        captured["episode"] = kwargs.get("episode")
        captured["scope"] = kwargs.get("scope")
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id=task_id),
            backend="celery",
            queue="node.node_a.default",
        )
    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))


def _patch_limit_exceeded_enqueue(
    monkeypatch: pytest.MonkeyPatch,
    *,
    queue_kind: str,
) -> None:
    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        raise ProjectUserTaskLimitExceeded(
            project_id=_ctx.project_id,
            requester_user_id=_ctx.requester_user_id,
            queue_kind=str(kwargs.get("queue_kind") or queue_kind),
            limit=1,
            active=1,
        )

    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))


def _patch_runtime_error_enqueue(
    monkeypatch: pytest.MonkeyPatch,
    message: str = "broker unavailable",
) -> None:
    async def fake_enqueue_project_task(_ctx: ProjectContext, **_kwargs):
        raise RuntimeError(message)

    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))


@pytest.mark.asyncio
async def test_freezone_omni_video_limit_exception_bubbles_to_global_handler(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_freezone_project(monkeypatch, tmp_path)
    _patch_limit_exceeded_enqueue(monkeypatch, queue_kind="video")

    with pytest.raises(ProjectUserTaskLimitExceeded) as exc:
        await freezone_routes.freezone_video_omni_gen(
            project="58",
            body=freezone_routes.FreezoneVideoOmniGenRequest(prompt="雨夜街头，人物缓慢回头。"),
            user={"username": "admin"},
        )

    assert exc.value.queue_kind == "video"


def test_freezone_omni_video_limit_returns_429_envelope_through_asgi(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from novelvideo.api.app import create_app

    _patch_freezone_project(monkeypatch, tmp_path)
    _patch_limit_exceeded_enqueue(monkeypatch, queue_kind="video")
    production_app = create_app()
    # Keep this an ASGI-level contract test while isolating it from the shared
    # router/port state accumulated by the full sequential test suite.
    app = FastAPI()
    app.exception_handlers.update(production_app.exception_handlers)
    app.include_router(freezone_routes.router, prefix="/api/v1")

    async def fake_user():
        return {"id": "owner_1", "username": "admin"}

    app.dependency_overrides[freezone_routes.get_api_user] = fake_user

    response = TestClient(app).post(
        "/api/v1/projects/58/freezone/video/omni-gen",
        json={"prompt": "雨夜街头，人物缓慢回头。"},
    )

    assert response.status_code == 429
    payload = response.json()
    assert payload["ok"] is False
    assert payload["data"]["limit_scope"] == "user"
    assert payload["data"]["queue_kind"] == "video"


@pytest.mark.asyncio
async def test_freezone_image_edit_limit_exception_bubbles_to_global_handler(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    source = project_dir / "freezone" / "_uploads" / "source.png"
    _write_image(source)
    _patch_limit_exceeded_enqueue(monkeypatch, queue_kind="default")

    with pytest.raises(ProjectUserTaskLimitExceeded) as exc:
        await freezone_routes.freezone_outpaint(
            project="58",
            body=freezone_routes.FreezoneOutpaintRequest(
                source_url="/static/admin/58/freezone/_uploads/source.png",
            ),
            user={"username": "admin"},
        )

    assert exc.value.queue_kind == "default"


@pytest.mark.asyncio
async def test_freezone_reverse_prompt_limit_exception_bubbles_to_global_handler(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    source = project_dir / "freezone" / "_uploads" / "source.png"
    _write_image(source)
    _patch_limit_exceeded_enqueue(monkeypatch, queue_kind="default")

    with pytest.raises(ProjectUserTaskLimitExceeded) as exc:
        await freezone_routes.freezone_image_reverse_prompt(
            project="58",
            body=freezone_routes.FreezoneImageReversePromptRequest(
                source_url="/static/admin/58/freezone/_uploads/source.png",
            ),
            user={"username": "admin"},
        )

    assert exc.value.queue_kind == "default"


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["newapi_happyhorse-1.0", "newapi_kling-v4.5-preview"])
async def test_freezone_video_omni_gen_rejects_unsupported_model(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    model: str,
) -> None:
    _patch_freezone_project(monkeypatch, tmp_path)
    if model == "newapi_happyhorse-1.0":
        # HappyHorse is now only a legacy fallback, not an official catalog entry.
        async def no_catalog(_media_type: str, *, requester_user_id: str):
            return None

        monkeypatch.setattr(freezone_routes, "_scoped_media_model_catalog", no_catalog)

    with pytest.raises(HTTPException) as exc:
        await freezone_routes.freezone_video_omni_gen(
            project="58",
            body=freezone_routes.FreezoneVideoOmniGenRequest(
                prompt="雨夜街头，人物缓慢回头。",
                model=model,
            ),
            user={"username": "admin"},
        )

    assert exc.value.status_code == 400
    assert "does not support omni reference mode" in str(exc.value.detail)


def _audio_reference(project_dir: Path, name: str) -> dict[str, str]:
    """落一个占位音频文件并返回对应的 reference 条目（时长由测试直接打桩）。"""
    path = project_dir / "freezone" / "_uploads" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"RIFF----WAVEfmt ")
    return {"type": "audio", "url": f"/static/admin/58/freezone/_uploads/{name}"}


@pytest.mark.asyncio
async def test_freezone_video_omni_gen_rejects_audio_total_duration(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """3 条各 6s：逐条全合规、总计 18s —— 后端兜底必须在计费前 400 掉。

    这就是 2026-08-06 3060 环境两次任务失败的形状：前端那层若被绕过（老画布数据、
    <audio> 探测失败），厂商会在扣费之后才拒。
    """
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    references = [_audio_reference(project_dir, f"clip{i}.wav") for i in range(3)]
    async def fake_probe(_path: str) -> float:
        return 6.0

    monkeypatch.setattr(freezone_routes, "_probe_reference_audio_seconds", fake_probe)

    with pytest.raises(HTTPException) as exc:
        await freezone_routes.freezone_video_omni_gen(
            project="58",
            body=freezone_routes.FreezoneVideoOmniGenRequest(
                prompt="雨夜街头，人物缓慢回头。",
                references=references,
            ),
            user={"username": "admin"},
        )

    assert exc.value.status_code == 400
    assert "total duration must be <= 15.2s" in str(exc.value.detail)
    assert "got 18s" in str(exc.value.detail)


@pytest.mark.asyncio
async def test_freezone_video_omni_gen_allows_audio_within_total_duration(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """总计正好顶格 15.2s 必须放行——兜底拦过头比不拦更难查。"""
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    references = [_audio_reference(project_dir, f"ok{i}.wav") for i in range(2)]
    durations = iter([9.0, 6.2])

    async def fake_probe(_path: str) -> float:
        return next(durations)

    monkeypatch.setattr(freezone_routes, "_probe_reference_audio_seconds", fake_probe)
    # 走到 enqueue 就说明时长这关过了，不必真的排任务。
    _patch_runtime_error_enqueue(monkeypatch)

    with pytest.raises(HTTPException) as exc:
        await freezone_routes.freezone_video_omni_gen(
            project="58",
            body=freezone_routes.FreezoneVideoOmniGenRequest(
                prompt="雨夜街头，人物缓慢回头。",
                references=references,
            ),
            user={"username": "admin"},
        )

    assert exc.value.status_code == 503


@pytest.mark.asyncio
async def test_freezone_video_omni_gen_skips_unprobeable_audio(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """ffprobe 测不出时不能把正常提交拦死——这层只在「知道超了」时才拦。"""
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    references = [_audio_reference(project_dir, f"blind{i}.wav") for i in range(3)]
    async def fake_probe(_path: str) -> None:
        return None

    monkeypatch.setattr(freezone_routes, "_probe_reference_audio_seconds", fake_probe)
    _patch_runtime_error_enqueue(monkeypatch)

    with pytest.raises(HTTPException) as exc:
        await freezone_routes.freezone_video_omni_gen(
            project="58",
            body=freezone_routes.FreezoneVideoOmniGenRequest(
                prompt="雨夜街头，人物缓慢回头。",
                references=references,
            ),
            user={"username": "admin"},
        )

    assert exc.value.status_code == 503


def _patch_video_catalog(monkeypatch: pytest.MonkeyPatch, entry: dict[str, object]) -> None:
    """视频目录替身：只放一条，omni-gen 会按它解析 backend / capabilities。"""

    async def fake_catalog(media_type: str) -> list[dict[str, object]] | None:
        return [entry] if media_type == "video" else None

    monkeypatch.setattr(freezone_routes, "_ee_media_model_catalog", fake_catalog)


@pytest.mark.asyncio
@pytest.mark.parametrize("enterprise", [False, True], ids=["cached-ce", "scoped-ee"])
async def test_video_node_rejects_retired_model_from_an_existing_catalog(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, enterprise: bool
) -> None:
    from novelvideo.ports import registry

    _patch_freezone_project(monkeypatch, tmp_path)
    rows = [
        {"id": "old-10-pro", "apiModel": "newapi_seedance-1.0-pro"},
        {"id": "old-10", "apiModel": "newapi_seedance-1.0-pro-fast"},
        {"id": "old-15", "apiModel": "newapi_seedance-1.5-pro"},
        {"id": "keep", "apiModel": "newapi_happyhorse-1.0"},
    ]

    async def list_models(media_type, *, user_id=None):
        assert media_type == "video"
        assert user_id == ("owner_1" if enterprise else None)
        return rows

    def get_port(name):
        assert name == "media_model_catalog"
        if enterprise:
            return SimpleNamespace(list_models_for_user=list_models)
        raise registry.PortNotRegistered(name)

    monkeypatch.setattr(registry, "get_port", get_port)
    monkeypatch.setattr(freezone_routes, "_ee_media_model_catalog", list_models)
    args = {"project": "58", "user": {"username": "admin"}}
    listing = await freezone_routes.freezone_video_models(**args)
    assert [entry["id"] for entry in listing["data"]] == ["keep"]
    for retired in ["old-10", "old-10-pro", "old-15", "newapi_seedance-1.5-pro"]:
        with pytest.raises(HTTPException) as exc:
            await freezone_routes.freezone_video_gen(
                **args, body=freezone_routes.FreezoneVideoGenRequest(prompt="pan", model=retired)
            )
        assert exc.value.status_code == 400
        assert "unknown video model" in exc.value.detail


@pytest.mark.asyncio
async def test_freezone_video_omni_gen_uses_catalog_audio_total_limit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """后台 referenceAudioTotalMaxSeconds 可以把上限**收得更严**（这里 8s < 厂商 15.2s）。

    配宽的方向由 `..._clamps_catalog_total_to_vendor_cap` 盯着：那边取小之后厂商硬顶仍然
    生效。两条合起来才是「取小」这个语义。
    """
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    _patch_video_catalog(
        monkeypatch,
        {
            "catalogId": "cat-omni",
            "id": "cat-omni",
            "apiModel": "newapi_seedance-2.0-fast",
            "providerId": "newapi",
            "supportedModes": ["all_reference"],
            "referenceAudioTotalMaxSeconds": 8,
        },
    )
    references = [_audio_reference(project_dir, f"cfg{i}.wav") for i in range(2)]

    async def fake_probe(_path: str) -> float:
        return 5.0

    monkeypatch.setattr(freezone_routes, "_probe_reference_audio_seconds", fake_probe)

    with pytest.raises(HTTPException) as exc:
        await freezone_routes.freezone_video_omni_gen(
            project="58",
            body=freezone_routes.FreezoneVideoOmniGenRequest(
                prompt="雨夜街头，人物缓慢回头。",
                model="cat-omni",
                references=references,
            ),
            user={"username": "admin"},
        )

    # 10s 在厂商 15.2s 之内，是后台那条 8s 把它拦下的。
    assert exc.value.status_code == 400
    assert "total duration must be <= 8s" in str(exc.value.detail)


@pytest.mark.asyncio
async def test_freezone_video_omni_gen_skips_duration_guard_for_unknown_model(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """边界未知、由目录打开 all_reference 的模型不套 Seedance 2.0 的数字。

    1.8~15.2s 是从 2.0 的报文里实测出来的，别人家的模型凭空 400 比漏拦更糟；要卡就在
    目录里配 referenceAudioTotalMaxSeconds 显式声明。
    """
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    _patch_video_catalog(
        monkeypatch,
        {
            "catalogId": "cat-other",
            "id": "cat-other",
            "apiModel": "newapi_custom-reference-video",
            "providerId": "newapi",
            "supportedModes": ["all_reference"],
        },
    )
    references = [_audio_reference(project_dir, f"other{i}.wav") for i in range(3)]

    async def fake_probe(_path: str) -> float:
        return 6.0  # 总计 18s，若误套 Seedance 口径就会 400

    monkeypatch.setattr(freezone_routes, "_probe_reference_audio_seconds", fake_probe)
    _patch_runtime_error_enqueue(monkeypatch)

    with pytest.raises(HTTPException) as exc:
        await freezone_routes.freezone_video_omni_gen(
            project="58",
            body=freezone_routes.FreezoneVideoOmniGenRequest(
                prompt="雨夜街头，人物缓慢回头。",
                model="cat-other",
                references=references,
            ),
            user={"username": "admin"},
        )

    assert exc.value.status_code == 503


@pytest.mark.asyncio
async def test_freezone_video_omni_gen_catalog_total_does_not_apply_per_clip_bounds(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """后台配了总时长≠授权用 Seedance 的逐条边界卡它。

    referenceAudioTotalMaxSeconds=60 的非 2.0 模型：一条 25s 的音频在总时长之内，必须放行。
    早先这里的开关是一个 `audio_bounds_known`，配了总时长就连 1.8~15.2s 一起套上去，
    正好会把这条 25s 凭空 400 掉。
    """
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    _patch_video_catalog(
        monkeypatch,
        {
            "catalogId": "cat-long",
            "id": "cat-long",
            "apiModel": "newapi_custom-reference-video",
            "providerId": "newapi",
            "supportedModes": ["all_reference"],
            "referenceAudioTotalMaxSeconds": 60,
        },
    )
    references = [_audio_reference(project_dir, "long.wav")]

    async def fake_probe(_path: str) -> float:
        return 25.0  # > 15.2s，但对这个模型没有逐条上限

    monkeypatch.setattr(freezone_routes, "_probe_reference_audio_seconds", fake_probe)
    _patch_runtime_error_enqueue(monkeypatch)

    with pytest.raises(HTTPException) as exc:
        await freezone_routes.freezone_video_omni_gen(
            project="58",
            body=freezone_routes.FreezoneVideoOmniGenRequest(
                prompt="雨夜街头，人物缓慢回头。",
                model="cat-long",
                references=references,
            ),
            user={"username": "admin"},
        )

    # 503 = 走到了入队（被替身打回），说明时长守卫放行了。
    assert exc.value.status_code == 503


@pytest.mark.asyncio
async def test_freezone_video_omni_gen_uses_explicit_catalog_total_limit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """显式目录配置是权威值，不能再被代码里的隐藏厂商常量覆盖。"""
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    _patch_video_catalog(
        monkeypatch,
        {
            "catalogId": "cat-wide",
            "id": "cat-wide",
            "apiModel": "newapi_seedance-2.0-fast",
            "providerId": "newapi",
            "supportedModes": ["all_reference"],
            "referenceAudioTotalMaxSeconds": 60,
        },
    )
    references = [_audio_reference(project_dir, f"wide{i}.wav") for i in range(3)]

    async def fake_probe(_path: str) -> float:
        return 6.0

    monkeypatch.setattr(freezone_routes, "_probe_reference_audio_seconds", fake_probe)
    _patch_runtime_error_enqueue(monkeypatch)

    with pytest.raises(HTTPException) as exc:
        await freezone_routes.freezone_video_omni_gen(
            project="58",
            body=freezone_routes.FreezoneVideoOmniGenRequest(
                prompt="雨夜街头，人物缓慢回头。",
                model="cat-wide",
                references=references,
            ),
            user={"username": "admin"},
        )

    # 503 = 通过时长校验并走到入队（测试替身故意返回 broker unavailable）。
    assert exc.value.status_code == 503


def test_catalog_audio_total_duration_max_rejects_non_finite() -> None:
    """inf 不能当成上限：`inf > 0` 是 True，漏进来就等于静默关掉总时长判定。

    写入侧 schema 已经挡了，但目录条目可能是那道校验存在之前落的库，读出来再挡一次。
    """
    read = freezone_routes._catalog_audio_total_duration_max
    assert read({"referenceAudioTotalMaxSeconds": 15.2}) == 15.2
    for bad in (float("inf"), float("nan"), float("-inf"), 0, -1, "15.2", None):
        assert read({"referenceAudioTotalMaxSeconds": bad}) is None
    assert read(None) is None


@pytest.mark.asyncio
async def test_freezone_video_omni_gen_probes_audio_concurrently(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """3 条音频必须并发探测。

    ffprobe 单条有 20s 超时，串行 await 会把 3 条叠成最长 60s 的请求耗时。这里让每个
    探测在返回前先 `asyncio.sleep(0)` 让出一次，只有并发调度才可能出现「3 个都进来了、
    还没有一个返回」的时刻。
    """
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    _patch_video_catalog(
        monkeypatch,
        {
            "catalogId": "cat-conc",
            "id": "cat-conc",
            "apiModel": "newapi_seedance-2.0-fast",
            "providerId": "newapi",
            "supportedModes": ["all_reference"],
        },
    )
    references = [_audio_reference(project_dir, f"conc{i}.wav") for i in range(3)]

    in_flight = 0
    peak = 0

    async def fake_probe(_path: str) -> float:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0)
        in_flight -= 1
        return 3.0

    monkeypatch.setattr(freezone_routes, "_probe_reference_audio_seconds", fake_probe)
    _patch_runtime_error_enqueue(monkeypatch)

    with pytest.raises(HTTPException) as exc:
        await freezone_routes.freezone_video_omni_gen(
            project="58",
            body=freezone_routes.FreezoneVideoOmniGenRequest(
                prompt="雨夜街头，人物缓慢回头。",
                model="cat-conc",
                references=references,
            ),
            user={"username": "admin"},
        )

    assert exc.value.status_code == 503  # 9s 未超限，走到入队被替身打回
    assert peak == 3


@pytest.mark.asyncio
async def test_probe_reference_audio_seconds_returns_none_when_probe_fails(
    tmp_path: Path,
) -> None:
    """ffprobe 失败必须回 None，不能像 utils.media_io.get_audio_duration 那样返回 5.0。

    5.0 是个合法值，会让兜底变成静默放行——这个断言就是防它被顺手换掉。
    """
    broken = tmp_path / "not-audio.wav"
    broken.write_bytes(b"not audio at all")
    assert await freezone_routes._probe_reference_audio_seconds(str(broken)) is None


@pytest.mark.asyncio
async def test_freezone_video_start_runtime_error_is_logged(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _patch_freezone_project(monkeypatch, tmp_path)
    _patch_runtime_error_enqueue(monkeypatch)

    with pytest.raises(HTTPException) as exc:
        await freezone_routes.freezone_video_omni_gen(
            project="58",
            body=freezone_routes.FreezoneVideoOmniGenRequest(prompt="雨夜街头，人物缓慢回头。"),
            user={"username": "admin"},
        )

    assert exc.value.status_code == 503
    assert "failed to start freezone omni video gen task" in caplog.text
    assert "broker unavailable" in caplog.text


def test_freezone_task_start_preserves_insufficient_credit_error() -> None:
    billing_error = InsufficientCreditsError(
        user_id="usr_1",
        cost=40,
        balance=8,
    )
    wrapper = RuntimeError("failed to start freezone image-to-video task")
    wrapper.__cause__ = billing_error

    with pytest.raises(InsufficientCreditsError) as exc_info:
        freezone_routes._handle_task_start_runtime_error("start failed", wrapper)

    assert exc_info.value.cost == 40
    assert exc_info.value.balance == 8


def test_freezone_task_start_preserves_missing_billing_rule_error() -> None:
    billing_error = BillingRuleNotConfiguredError(
        kind="feature",
        key="freezone.video_generate",
    )
    wrapper = RuntimeError("failed to start freezone video task")
    wrapper.__cause__ = billing_error

    with pytest.raises(BillingRuleNotConfiguredError):
        freezone_routes._handle_task_start_runtime_error("start failed", wrapper)


@pytest.mark.asyncio
async def test_freezone_video_generation_enqueues_feature_billing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    captured: dict[str, object] = {}

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        captured["payload"] = kwargs.get("payload") or {}
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_video"),
            backend="celery",
            queue="node.node_a.video",
        )

    monkeypatch.setattr(
        freezone_routes,
        "get_task_backend",
        lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task),
    )

    result = await freezone_routes._start_or_enqueue_freezone_video_gen(
        ctx=_project_ctx(tmp_path),
        username="admin",
        project="demo",
        project_dir=tmp_path / "project",
        output_dir=str(tmp_path / "output"),
        job_id="job_video",
        prompt="雨夜街头",
        reference_items=[],
        aspect_ratio="16:9",
        resolution="1080p",
        duration_seconds=8,
        generate_audio=True,
        human_review=True,
        scene_optimize=None,
        backend="newapi_seedance-1.0-pro-fast",
        gen_mode="image_reference",
        requested_gen_mode="imageToVideo",
    )

    assert result["data"]["task_type"] == "freezone_video_gen"
    assert captured["task_type"] == "freezone_video_gen"
    assert captured["queue_kind"] == "video"
    assert captured["payload"]["billing"] == {
        "feature_key": "freezone.video_generate",
        "video_backend": "newapi_seedance-1.0-pro-fast",
        "resolution": "1080p",
        "pricing_quantity": 8,
        "operation": "imageToVideo",
        "generate_audio": True,
        "pricing_kind": "video",
        "pricing_model": "seedance-1.0-pro-fast",
        "pricing_params": {"resolution": "1080p", "video_input": "none"},
        "pricing_metrics": {
            "call_count": 1,
            "item_count": 1,
            "duration_seconds": 8,
            "output_duration_seconds": 8,
            "input_video_duration_ms": 0,
            "input_video_billed_seconds": 0,
        },
        "pricing_model_selection": "newapi_seedance-1.0-pro-fast",
        "video_input_present": False,
        "input_video_duration_seconds": 0.0,
    }
    assert captured["payload"]["gen_mode"] == "image_reference"
    # No visual references: a stale client flag must not reach the task runner.
    assert captured["payload"]["human_review"] is False
    assert captured["payload"]["requested_gen_mode"] == "imageToVideo"
    assert captured["payload"]["generate_audio"] is True


@pytest.mark.asyncio
async def test_freezone_video_generation_forces_audio_off_when_model_disallows_it(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    captured: dict[str, object] = {}

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_video_no_audio"),
            backend="celery",
            queue="node.node_a.video",
        )

    monkeypatch.setattr(
        freezone_routes,
        "get_task_backend",
        lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task),
    )

    await freezone_routes._start_or_enqueue_freezone_video_gen(
        ctx=_project_ctx(tmp_path),
        username="admin",
        project="demo",
        project_dir=tmp_path / "project",
        output_dir=str(tmp_path / "output"),
        job_id="job_video_no_audio",
        prompt="静音视频",
        reference_items=[],
        aspect_ratio="16:9",
        resolution="720p",
        duration_seconds=5,
        generate_audio=True,
        human_review=False,
        scene_optimize=None,
        backend="newapi_seedance-2.0",
        gen_mode="text_to_video",
        capabilities={"supportsGenerateAudio": False},
    )

    payload = captured["payload"]
    assert payload["generate_audio"] is False
    assert payload["billing"]["generate_audio"] is False


@pytest.mark.asyncio
async def test_freezone_video_generation_probes_reference_duration_before_billing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    captured: dict[str, object] = {}

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_video_ref"),
            backend="celery",
            queue="node.node_a.video",
        )

    async def fake_probe(paths):
        assert list(paths) == ["/project/a.mp4", "/project/b.mp4"]
        return 11.95

    monkeypatch.setattr(
        freezone_routes,
        "get_task_backend",
        lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task),
    )
    monkeypatch.setattr(
        freezone_routes,
        "probe_total_video_duration_seconds",
        fake_probe,
    )

    await freezone_routes._start_or_enqueue_freezone_video_gen(
        ctx=_project_ctx(tmp_path),
        username="admin",
        project="demo",
        project_dir=tmp_path / "project",
        output_dir=str(tmp_path / "output"),
        job_id="job_video_ref",
        prompt="参考视频生成",
        reference_items=[
            {"type": "video", "path": "/project/a.mp4"},
            {"type": "video", "path": "/project/b.mp4"},
        ],
        aspect_ratio="16:9",
        resolution="720p",
        duration_seconds=12,
        generate_audio=False,
        human_review=False,
        scene_optimize=None,
        backend="newapi_seedance-2.0",
        gen_mode="allReference",
    )

    billing = captured["payload"]["billing"]
    assert billing["pricing_params"] == {
        "resolution": "720p",
        "video_input": "present",
    }
    assert billing["pricing_quantity"] == 23
    assert billing["pricing_metrics"]["input_video_billed_seconds"] == 11


@pytest.mark.asyncio
async def test_video_edit_uses_source_duration_for_output_reservation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    captured: dict[str, object] = {}

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_video_edit"),
            backend="celery",
            queue="node.node_a.video",
        )

    async def fake_probe(paths):
        assert list(paths) == ["/project/source.mp4"]
        return 7.1

    monkeypatch.setattr(
        freezone_routes,
        "get_task_backend",
        lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task),
    )
    monkeypatch.setattr(
        freezone_routes,
        "probe_total_video_duration_seconds",
        fake_probe,
    )

    await freezone_routes._start_or_enqueue_freezone_video_gen(
        ctx=_project_ctx(tmp_path),
        username="admin",
        project="demo",
        project_dir=tmp_path / "project",
        output_dir=str(tmp_path / "output"),
        job_id="job_video_edit",
        prompt="编辑源视频",
        reference_items=[{"type": "video", "path": "/project/source.mp4"}],
        aspect_ratio="auto",
        resolution="720p",
        duration_seconds=None,
        generate_audio=False,
        human_review=False,
        scene_optimize=None,
        backend="newapi_happyhorse-1.0",
        gen_mode="video_edit",
        requested_gen_mode="videoEdit",
    )

    payload = captured["payload"]
    assert payload["aspect_ratio"] == "auto"
    assert payload["duration_seconds"] == 7
    assert payload["billing"]["pricing_metrics"] == {
        "call_count": 1,
        "item_count": 1,
        "duration_seconds": 14,
        "output_duration_seconds": 7,
        "input_video_duration_ms": 7100,
        "input_video_billed_seconds": 7,
    }


@pytest.mark.asyncio
async def test_freezone_video_generation_validates_catalog_video_duration_before_billing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    async def unexpected_enqueue(*_args, **_kwargs):
        raise AssertionError("duration validation must happen before enqueue")

    async def fake_probe(path: str) -> float:
        return 4.0 if path.endswith("a.mp4") else 7.0

    monkeypatch.setattr(
        freezone_routes,
        "get_task_backend",
        lambda: SimpleNamespace(enqueue_project_task=unexpected_enqueue),
    )
    monkeypatch.setattr(freezone_routes, "probe_video_duration_seconds", fake_probe)

    with pytest.raises(HTTPException) as exc:
        await freezone_routes._start_or_enqueue_freezone_video_gen(
            ctx=_project_ctx(tmp_path),
            username="admin",
            project="demo",
            project_dir=tmp_path / "project",
            output_dir=str(tmp_path / "output"),
            job_id="job_video_limit",
            prompt="参考视频生成",
            reference_items=[
                {"type": "video", "path": "/project/a.mp4"},
                {"type": "video", "path": "/project/b.mp4"},
            ],
            aspect_ratio="16:9",
            resolution="720p",
            duration_seconds=12,
            generate_audio=False,
            human_review=False,
            scene_optimize=None,
            backend="newapi_seedance-2.0",
            gen_mode="allReference",
            capabilities={"referenceVideoTotalMaxSeconds": 10},
        )

    assert exc.value.status_code == 400
    assert "video references total duration must be <= 10s" in str(exc.value.detail)


@pytest.mark.asyncio
@pytest.mark.parametrize("selection,expected_model", [(None, "seed-audio-1.0"), ("my-index", "index-tts-2")])
async def test_freezone_audio_generation_enqueues_two_feature_billings(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    selection: str | None,
    expected_model: str,
) -> None:
    from novelvideo.audio import voice_design_service
    from novelvideo.project_config import set_narrator_reference_audio_in_state_dir
    from novelvideo.seedance2_i2v.voice_clone import file_sha256

    _patch_freezone_project(monkeypatch, tmp_path)
    ctx = _project_ctx(tmp_path)
    narrator = ctx.output_dir / "assets" / "narrator" / "voice.wav"
    narrator.parent.mkdir(parents=True, exist_ok=True)
    narrator.write_bytes(b"narrator-voice")
    set_narrator_reference_audio_in_state_dir(
        ctx.state_dir,
        relative_path=narrator.relative_to(ctx.output_dir).as_posix(),
        sha256=file_sha256(narrator),
    )
    captured: list[dict] = []

    async def catalog(**kwargs):
        return [
            {"catalogId": key, "gatewayModel": model, "request": {"endpoint": "audio/speech"}}
            for key, model in [("my-index", "index-tts-2"), ("seed-audio-1.0", "seed-audio-1.0")]
        ], False

    monkeypatch.setattr(voice_design_service, "project_audio_catalog", catalog)

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.append(kwargs)
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id=f"task_audio_{len(captured)}"),
            backend="celery",
            queue="node.node_a.default",
        )

    monkeypatch.setattr(
        freezone_routes,
        "get_task_backend",
        lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task),
    )

    await freezone_routes.freezone_audio_speech(
        project="58",
        body=freezone_routes.FreezoneAudioSpeechRequest(text="她终于回来了。", clone_model_id=selection),
        user={"username": "admin"},
    )
    await freezone_routes.freezone_audio_eleven_music(
        project="58",
        body=freezone_routes.FreezoneAudioMusicRequest(
            input="雨夜悬疑配乐",
            music_length_ms=30_500,
        ),
        user={"username": "admin"},
    )

    speech_billing = captured[0]["payload"]["billing"]
    assert captured[0]["task_type"] == "freezone_audio_speech"
    assert speech_billing == {
        "feature_key": "freezone.audio_speech",
        "operation": "speech",
        "billable_chars": 7,
        "pricing_quantity": 7,
        "pricing_kind": "audio",
        "pricing_model": expected_model,
        "catalog_id": selection or "seed-audio-1.0",
        "pricing_metrics": {
            "call_count": 1,
            "item_count": 1,
            "billable_chars": 7,
        },
    }

    music_billing = captured[1]["payload"]["billing"]
    assert captured[1]["task_type"] == "freezone_audio_eleven_music"
    assert music_billing == {
        "feature_key": "freezone.audio_music",
        "operation": "music",
        "model": "LingShan-MU-11",
        "music_length_ms": 30_500,
        "pricing_kind": "audio",
        "pricing_model": "LingShan-MU-11",
        "pricing_params": {},
        "pricing_quantity": 31,
        "pricing_metrics": {
            "call_count": 1,
            "item_count": 1,
            "duration_seconds": 31,
        },
    }


@pytest.mark.asyncio
async def test_freezone_image_reverse_prompt_enqueues_feature_billing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("ST_EDITION", "ee")
    monkeypatch.setenv("FREEZONE_VISION_MODEL", "freezone-vision-model")
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    source = project_dir / "freezone" / "_uploads" / "source.png"
    _write_image(source)
    captured: dict[str, object] = {}

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_reverse_prompt"),
            backend="celery",
            queue="node.node_a.default",
        )

    monkeypatch.setattr(
        freezone_routes,
        "get_task_backend",
        lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task),
    )

    result = await freezone_routes.freezone_image_reverse_prompt(
        project="58",
        body=freezone_routes.FreezoneImageReversePromptRequest(
            source_url="/static/admin/58/freezone/_uploads/source.png",
            instruction="电影感光影",
        ),
        user={"username": "admin"},
    )

    assert result["data"]["task_type"] == "freezone_image_reverse_prompt"
    assert captured["task_type"] == "freezone_image_reverse_prompt"
    assert captured["payload"]["billing"] == {
        "feature_key": "freezone.image_reverse_prompt",
        "operation": "image_reverse_prompt",
        "billable_chars": 5,
        "pricing_quantity": 5,
        "pricing_kind": "text",
        "pricing_model": "freezone-vision-model",
        "pricing_params": {},
        "pricing_metrics": {
            "call_count": 1,
            "item_count": 1,
            "billable_chars": 5,
        },
    }
    assert captured["payload"]["instruction"] == "电影感光影"


def test_infer_scene_id_from_master_path_uses_scene_folder(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    source = project_dir / "assets" / "scenes" / "小区" / "master.png"
    _write_image(source)

    assert _infer_scene_id_from_master_path(source, project_dir) == "小区"


def test_build_scene_360_prompt_contains_scene_and_projection_rules() -> None:
    prompt = _build_scene_360_prompt("小区")

    assert "scene `小区`" in prompt
    assert "2:1 panorama" in prompt
    assert "Left and right edges must connect seamlessly" in prompt


def test_freezone_ai_staging_prop_endpoint_returns_ai_prop(monkeypatch, tmp_path: Path) -> None:
    _project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    captured: dict[str, object] = {}

    async def fake_run_ai_staging_prop(request: dict) -> dict:
        captured.update(request)
        return {
            "ok": True,
            "prop": {
                "prop_id": "horse_mount",
                "name": "可骑的马",
                "marker_color": "#7c3aed",
                "shape_hint": "quadruped_mount",
                "scale": [1.4, 1.25, 2.2],
                "position": [1, 0, 2],
            },
        }

    monkeypatch.setattr(freezone_routes, "_run_ai_staging_prop", fake_run_ai_staging_prop)
    # 该路由自 OI-54 S2 起在请求路径上解析出网身份，而这个裸 app 不经
    # `ensure_bootstrap()`，端口注册表是空的（`get_authz_port()` 刻意没有
    # `PortNotRegistered` 回落——回落就等于「端口没注册就跳过身份绑定」）。
    # 用真的 CE 单机降级实现顶上：`LocalAuthz` 产 `kind="local"` → 非组织 →
    # 什么都不绑，本测试既有断言一字不改。seam 照 `test_p0g4c_video_egress.py:803`。
    import novelvideo.ports as ports
    from novelvideo.ports.local import LocalAuthz

    monkeypatch.setattr(ports, "get_authz_port", lambda: LocalAuthz())
    app = FastAPI()
    app.include_router(freezone_routes.router, prefix="/api/v1")
    app.dependency_overrides[freezone_routes.get_api_user] = lambda: {
        "id": "owner_1",
        "username": "admin",
    }
    client = TestClient(app)

    response = client.post(
        "/api/v1/projects/58/freezone/ai-staging-prop",
        json={
            "scene_id": "面馆",
            "user_hint": "让男青年骑一匹马",
            "crosshair_target": {"position": [1, 0, 2]},
            "api_key": "must-not-reach-runtime",
            "base_url": "https://bypass.example/v1",
        },
    )

    assert response.status_code == 200
    assert response.json()["data"]["prop"]["shape_hint"] == "quadruped_mount"
    assert captured["user_hint"] == "让男青年骑一匹马"
    assert "api_key" not in captured
    assert "base_url" not in captured


def test_episode_preset_key_uses_episode_scope() -> None:
    assert preset_key_for_request(scope="episode", episode=1) == "episode:ep001"


def test_canvas_id_for_preset_is_stable_without_timestamp() -> None:
    first = canvas_id_for_preset("asset:character:林昭::")
    second = canvas_id_for_preset("asset:character:林昭::")

    assert first == second
    assert "20" not in first[-16:]


def test_restore_preset_canvas_preserves_side_candidates() -> None:
    restored = {
        "nodes": [
            {
                "id": "context_beat",
                "data": {
                    "preset_managed": True,
                    "mainline_role": "context",
                    "mainline_context": [{"kind": "beat", "projectId": "p"}],
                },
            },
            {
                "id": "workflow_beat_to_sketch",
                "data": {"preset_managed": True, "workflow_kind": "mainline"},
            },
        ],
        "edges": [
            {
                "id": "preset_edge",
                "source": "context_beat",
                "target": "workflow_beat_to_sketch",
            }
        ],
        "viewport": None,
    }
    existing = {
        "nodes": [
            {
                "id": "context_beat",
                "data": {
                    "preset_managed": True,
                    "mainline_role": "context",
                    "mainline_context": [{"kind": "beat", "projectId": "p", "stale": True}],
                },
            },
            {
                "id": "old_workflow",
                "data": {"preset_managed": True, "workflow_kind": "mainline"},
            },
            {
                "id": "candidate_1",
                "data": {
                    "displayName": "草图候选",
                    "mainline_context": [
                        {
                            "kind": "sketch",
                            "projectId": "p",
                            "role": "sketch_candidate",
                        }
                    ],
                },
            },
            {
                "id": "free_upload",
                "data": {"displayName": "自由上传"},
            },
        ],
        "edges": [
            {"id": "old_preset_edge", "source": "context_beat", "target": "old_workflow"},
            {
                "id": "candidate_binding",
                "source": "candidate_1",
                "target": "context_beat",
                "data": {"edgeKind": "candidate_binding", "role": "sketch_candidate"},
            },
            {"id": "free_edge", "source": "free_upload", "target": "candidate_1"},
        ],
        "viewport": {"x": 12, "y": 34, "zoom": 0.8},
    }

    merged = _merge_restored_preset_canvas(restored, existing)

    assert {node["id"] for node in merged["nodes"]} == {
        "context_beat",
        "workflow_beat_to_sketch",
        "candidate_1",
        "free_upload",
    }
    assert {edge["id"] for edge in merged["edges"]} == {
        "preset_edge",
        "candidate_binding",
        "free_edge",
    }
    assert merged["viewport"] == {"x": 12, "y": 34, "zoom": 0.8}


def test_restore_preset_canvas_drops_stale_edge_between_two_preset_managed_nodes() -> None:
    """preset-managed 节点之间的 edge 归 preset 管。如果 preset 改了方向 / 删了边
    (例如 Phase 1c 把 scene_360 workflow → viewer 反向),旧 edge 不能被
    merge 残留下来,否则画布上新旧 edge 共存,出现 X 形交叉。
    """
    restored = {
        "nodes": [
            {
                "id": "workflow_a",
                "data": {"preset_managed": True, "workflow_kind": "mainline_slot"},
            },
            {
                "id": "viewer_b",
                "data": {"preset_managed": True, "workflow_kind": "mainline_slot"},
            },
        ],
        "edges": [
            # 新方向: workflow_a → viewer_b
            {"id": "edge_workflow_a_to_viewer_b", "source": "workflow_a", "target": "viewer_b"},
        ],
        "viewport": None,
    }
    existing = {
        "nodes": [
            {
                "id": "workflow_a",
                "data": {"preset_managed": True, "workflow_kind": "mainline_slot"},
            },
            {
                "id": "viewer_b",
                "data": {"preset_managed": True, "workflow_kind": "mainline_slot"},
            },
        ],
        "edges": [
            # 旧方向: viewer_b → workflow_a (Phase 1c 之前的方向)
            {"id": "edge_viewer_b_to_workflow_a", "source": "viewer_b", "target": "workflow_a"},
        ],
        "viewport": None,
    }
    merged = _merge_restored_preset_canvas(restored, existing)
    edges_by_pair = {(e["source"], e["target"]) for e in merged["edges"]}
    assert ("workflow_a", "viewer_b") in edges_by_pair, "新方向 edge 必须保留"
    assert ("viewer_b", "workflow_a") not in edges_by_pair, (
        "旧方向 edge (两端都 preset-managed) 必须被 preset 重建过程丢掉,"
        "否则画布上出现 X 形重复连线 (用户实际遇到的 bug)"
    )


def test_restore_preset_canvas_drops_stale_prompt_to_viewer_edge() -> None:
    """preset-emitted prompt 节点 (有 __freezone_source.kind=scene_prompt 等)
    也算 preset-managed。Phase 1d 把 scene 360 prompt 从连 pano viewer 改成连
    workflow trigger,旧的 prompt → viewer 边必须被 merge 清掉。

    覆盖用户报的实际 bug: \"提示词还连着 360 viewer\"。
    """
    restored = {
        "nodes": [
            {
                "id": "prompt_scene_foo",
                "type": "textAnnotationNode",
                "data": {
                    "preset_managed": True,
                    "__freezone_source": {
                        "kind": "scene_prompt",
                        "role": "scene_generation_prompt",
                    },
                },
            },
            {
                "id": "workflow_scene_foo_360",
                "data": {"preset_managed": True, "workflow_kind": "mainline_slot"},
            },
            {
                "id": "ref_scene_director_pano_360_1",
                "data": {
                    "preset_managed": True,
                    "workflow_kind": "mainline_slot",  # viewer 节点也算 mainline_slot
                },
            },
        ],
        "edges": [
            # 新方向: prompt → workflow trigger
            {
                "id": "edge_prompt_to_workflow",
                "source": "prompt_scene_foo",
                "target": "workflow_scene_foo_360",
            },
        ],
        "viewport": None,
    }
    existing = {
        "nodes": [
            {
                "id": "prompt_scene_foo",
                "type": "textAnnotationNode",
                "data": {
                    "preset_managed": True,
                    "__freezone_source": {
                        "kind": "scene_prompt",
                        "role": "scene_generation_prompt",
                    },
                },
            },
            {
                "id": "ref_scene_director_pano_360_1",
                "data": {"preset_managed": True, "workflow_kind": "mainline_slot"},
            },
        ],
        "edges": [
            # 旧方向 (Phase 1d 之前): prompt → pano viewer
            {
                "id": "edge_prompt_to_viewer",
                "source": "prompt_scene_foo",
                "target": "ref_scene_director_pano_360_1",
            },
        ],
        "viewport": None,
    }
    merged = _merge_restored_preset_canvas(restored, existing)
    edges_by_pair = {(e["source"], e["target"]) for e in merged["edges"]}
    assert ("prompt_scene_foo", "workflow_scene_foo_360") in edges_by_pair, "新方向必须保留"
    assert ("prompt_scene_foo", "ref_scene_director_pano_360_1") not in edges_by_pair, (
        "旧 prompt → viewer 边必须被丢 (两端都 preset-managed:prompt 通过 __freezone_source.kind, "
        "viewer 通过 workflow_kind:mainline_slot)"
    )


def test_restore_preset_canvas_drops_stale_workflow_triggers_with_output_role() -> None:
    """Stale mainline workflow trigger nodes must be filtered, even though they
    carry output_candidate_role (which declares what kind of candidate they
    spawn). Regression: pre-2026-05-26 the candidate-context check ran before
    the workflow_kind check in `_is_preset_managed_canvas_node`, so a stale
    `workflow_beat_to_sketch` (output_candidate_role=sketch_candidate) was
    mis-classified as a generated candidate result and survived the restore,
    polluting the beat canvas with workflows no longer in the preset.
    """
    restored = {
        "nodes": [
            {
                "id": "context_beat",
                "data": {
                    "preset_managed": True,
                    "mainline_role": "context",
                    "mainline_context": [{"kind": "beat", "projectId": "p"}],
                },
            },
            {
                "id": "workflow_selected_background_to_sketch",
                "data": {
                    "preset_managed": True,
                    "workflow_kind": "mainline",
                    "output_candidate_role": "sketch_candidate",
                },
            },
        ],
        "edges": [],
        "viewport": None,
    }
    existing = {
        "nodes": [
            {
                "id": "workflow_beat_to_sketch",  # old preset, removed in 2026-05 swap
                "data": {
                    "preset_managed": True,
                    "workflow_kind": "mainline",
                    "output_candidate_role": "sketch_candidate",
                },
            },
            {
                "id": "workflow_sketch_to_frame",  # old preset, removed in 2026-05 swap
                "data": {
                    "preset_managed": True,
                    "workflow_kind": "mainline",
                    "output_candidate_role": "frame_candidate",
                },
            },
        ],
        "edges": [],
        "viewport": None,
    }

    merged = _merge_restored_preset_canvas(restored, existing)
    assert {node["id"] for node in merged["nodes"]} == {
        "context_beat",
        "workflow_selected_background_to_sketch",
    }


@pytest.mark.asyncio
async def test_create_episode_preset_canvas_writes_v2_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)

    result = await freezone_routes.create_canvas_from_preset(
        project="proj_freezone",
        body=PresetCanvasRequest(scope="episode", episode=1),
        user={"username": "admin", "id": "owner_1"},
    )

    canvas_id = result["data"]["canvas_id"]
    state_dir = _canvas_state_dir(tmp_path)
    saved = json.loads(
        (state_dir / "freezone" / "canvases" / f"{canvas_id}.json").read_text(encoding="utf-8")
    )
    assert result["data"]["reused"] is False
    assert saved["schema_version"] == 2
    assert saved["project_id"] == "proj_freezone"
    assert saved["canvas_scope"] == "episode"
    assert saved["episode"] == 1
    assert saved["beat"] is None
    assert saved["metadata"]["preset"]["preset_key"] == "episode:ep001"
    assert saved["metadata"]["preset"]["scope"] == "episode"
    assert isinstance(saved["metadata"]["preset"]["facts_signature"], str)
    assert saved["metadata"]["default_push_target"] == {"kind": "manual", "episode": 1}


@pytest.mark.asyncio
async def test_create_preset_canvas_noops_same_facts_before_revision_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)

    first = await freezone_routes.create_canvas_from_preset(
        project="proj_freezone",
        body=PresetCanvasRequest(scope="episode", episode=1),
        user={"username": "admin", "id": "owner_1"},
    )
    canvas_id = first["data"]["canvas_id"]
    state_dir = _canvas_state_dir(tmp_path)
    canvas_file = state_dir / "freezone" / "canvases" / f"{canvas_id}.json"
    before = json.loads(canvas_file.read_text(encoding="utf-8"))

    second = await freezone_routes.create_canvas_from_preset(
        project="proj_freezone",
        body=PresetCanvasRequest(
            scope="episode",
            episode=1,
            canvas_id=canvas_id,
            overwrite_existing=True,
            base_revision=0,
        ),
        user={"username": "admin", "id": "owner_1"},
    )

    after = json.loads(canvas_file.read_text(encoding="utf-8"))
    assert second["data"]["canvas_id"] == canvas_id
    assert after["revision"] == before["revision"]
    assert after == before
    assert not list((canvas_file.parent / "_history").glob(f"{canvas_id}.rev*.json"))


@pytest.mark.asyncio
async def test_create_preset_canvas_refreshes_when_facts_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)

    first = await freezone_routes.create_canvas_from_preset(
        project="proj_freezone",
        body=PresetCanvasRequest(scope="episode", episode=1),
        user={"username": "admin", "id": "owner_1"},
    )
    canvas_id = first["data"]["canvas_id"]
    state_dir = _canvas_state_dir(tmp_path)
    canvas_file = state_dir / "freezone" / "canvases" / f"{canvas_id}.json"
    before = json.loads(canvas_file.read_text(encoding="utf-8"))
    original_builder = freezone_routes.build_canvas_payload_from_context

    def changed_builder(*args, **kwargs):
        payload = original_builder(*args, **kwargs)
        payload.setdefault("nodes", []).append(
            {
                "id": "preset_fact_changed",
                "type": "textNode",
                "data": {
                    "displayName": "changed preset fact",
                    "preset_managed": True,
                },
            }
        )
        return payload

    monkeypatch.setattr(freezone_routes, "build_canvas_payload_from_context", changed_builder)

    second = await freezone_routes.create_canvas_from_preset(
        project="proj_freezone",
        body=PresetCanvasRequest(
            scope="episode",
            episode=1,
            canvas_id=canvas_id,
            overwrite_existing=True,
            base_revision=before["revision"],
        ),
        user={"username": "admin", "id": "owner_1"},
    )

    after = json.loads(canvas_file.read_text(encoding="utf-8"))
    assert second["data"]["canvas_id"] == canvas_id
    assert after["revision"] == before["revision"] + 1
    assert (
        after["metadata"]["preset"]["facts_signature"]
        != before["metadata"]["preset"]["facts_signature"]
    )
    assert any(node.get("id") == "preset_fact_changed" for node in after["nodes"])
    assert list(
        (canvas_file.parent / "_history").glob(f"{canvas_id}.rev{before['revision']}.*.json")
    )


@pytest.mark.asyncio
async def test_create_preset_canvas_overwrite_backs_up_existing_canvas(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    state_dir = _canvas_state_dir(tmp_path)
    canvas_file = state_dir / "freezone" / "canvases" / "episode_canvas.json"
    canvas_file.parent.mkdir(parents=True)
    original = {
        "schema_version": 2,
        "canvas_id": "episode_canvas",
        "project_id": "proj_freezone",
        "canvas_scope": "episode",
        "revision": 7,
        "nodes": [{"id": "side_experiment", "type": "imageGenNode"}],
        "edges": [],
        "metadata": {"preset": {"scope": "episode", "episode": 1}},
    }
    canvas_file.write_text(json.dumps(original), encoding="utf-8")

    result = await freezone_routes.create_canvas_from_preset(
        project="proj_freezone",
        body=PresetCanvasRequest(
            scope="episode",
            episode=1,
            canvas_id="episode_canvas",
            overwrite_existing=True,
            base_revision=7,
        ),
        user={"username": "admin", "id": "owner_1"},
    )

    assert result["data"]["canvas_id"] == "episode_canvas"
    history_files = list((canvas_file.parent / "_history").glob("episode_canvas.rev7.*.json"))
    assert len(history_files) == 1
    assert json.loads(history_files[0].read_text(encoding="utf-8")) == original
    saved = json.loads(canvas_file.read_text(encoding="utf-8"))
    assert saved["revision"] == 8
    events = _read_canvas_events(state_dir, "episode_canvas")
    assert events[-1]["event_type"] == "canvas.preset_emitted"
    assert events[-1]["payload"]["backup_path"].endswith(history_files[0].name)


@pytest.mark.asyncio
async def test_create_preset_canvas_overwrite_rejects_stale_base_revision(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    state_dir = _canvas_state_dir(tmp_path)
    canvas_file = state_dir / "freezone" / "canvases" / "episode_canvas.json"
    canvas_file.parent.mkdir(parents=True)
    original = {
        "schema_version": 2,
        "canvas_id": "episode_canvas",
        "project_id": "proj_freezone",
        "canvas_scope": "episode",
        "revision": 7,
        "nodes": [{"id": "side_experiment", "type": "imageGenNode"}],
        "edges": [],
        "metadata": {"preset": {"scope": "episode", "episode": 1}},
    }
    canvas_file.write_text(json.dumps(original), encoding="utf-8")

    with pytest.raises(freezone_routes.HTTPException) as exc:
        await freezone_routes.create_canvas_from_preset(
            project="proj_freezone",
            body=PresetCanvasRequest(
                scope="episode",
                episode=1,
                canvas_id="episode_canvas",
                overwrite_existing=True,
                base_revision=6,
            ),
            user={"username": "admin", "id": "owner_1"},
        )

    assert exc.value.status_code == 409
    assert json.loads(canvas_file.read_text(encoding="utf-8")) == original
    events = _read_canvas_events(state_dir, "episode_canvas")
    assert events[-1]["event_type"] == "canvas.preset_refresh.conflict"
    assert events[-1]["payload"]["base_revision"] == 6


@pytest.mark.asyncio
async def test_create_preset_canvas_overwrite_rejects_mismatched_preset_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    state_dir = _canvas_state_dir(tmp_path)
    canvas_file = state_dir / "freezone" / "canvases" / "episode_canvas.json"
    canvas_file.parent.mkdir(parents=True)
    original = {
        "schema_version": 2,
        "canvas_id": "episode_canvas",
        "project_id": "proj_freezone",
        "canvas_scope": "episode",
        "revision": 7,
        "nodes": [{"id": "other_preset_node", "type": "imageGenNode"}],
        "edges": [],
        "metadata": {
            "preset": {
                "scope": "episode",
                "episode": 2,
                "preset_key": "episode:ep002",
            }
        },
    }
    canvas_file.write_text(json.dumps(original), encoding="utf-8")

    with pytest.raises(freezone_routes.HTTPException) as exc:
        await freezone_routes.create_canvas_from_preset(
            project="proj_freezone",
            body=PresetCanvasRequest(
                scope="episode",
                episode=1,
                canvas_id="episode_canvas",
                overwrite_existing=True,
                base_revision=7,
            ),
            user={"username": "admin", "id": "owner_1"},
        )

    assert exc.value.status_code == 400
    assert json.loads(canvas_file.read_text(encoding="utf-8")) == original


@pytest.mark.asyncio
async def test_freezone_push_can_commit_selected_background_to_beat(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    source = project_dir / "freezone" / "_outputs" / "edit" / "bg.png"
    _write_image(source, size=(320, 180))
    store = _FakeBeatStore()

    async def fake_make_store(_ctx):
        return store

    monkeypatch.setattr(
        freezone_routes,
        "make_sqlite_store_for_context",
        fake_make_store,
    )

    result = await freezone_routes.freezone_push(
        project="proj_freezone",
        body=PushRequest(
            source_url="freezone/_outputs/edit/bg.png",
            target={"kind": "selected_background", "episode": 1, "beat": 2},
        ),
        user={"username": "admin", "id": "owner_1"},
    )

    target = (
        project_dir / "director_control_frames" / "ep001" / "beat_02" / "selected_background.png"
    )
    assert target.exists()
    assert result["data"]["target_path"] == str(target)
    assert store.updated_scene_refs == [
        {
            "episode_number": 1,
            "beat_number": 2,
            "scene_ref": {
                "scene_id": "兰州拉面馆",
                "render_anchor_id": "selected_background",
                "render_anchor_source_id": "freezone_commit",
            },
        }
    ]


@pytest.mark.asyncio
async def test_freezone_push_can_commit_beat_audio(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    source = project_dir / "freezone" / "_outputs" / "audio_speech" / "candidate.mp3"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"candidate-audio")

    result = await freezone_routes.freezone_push(
        project="proj_freezone",
        body=PushRequest(
            source_url="freezone/_outputs/audio_speech/candidate.mp3",
            target={"kind": "beat_audio", "episode": 1, "beat": 2},
        ),
        user={"username": "admin", "id": "owner_1"},
    )

    target = project_dir / "audio" / "ep001" / "beat_02.mp3"
    assert target.read_bytes() == b"candidate-audio"
    assert result["data"]["target_path"] == str(target)


@pytest.mark.parametrize(
    ("target", "revision_bucket", "entity_name"),
    [
        ({"kind": "portrait", "character": "秦"}, "characters", "秦"),
        ({"kind": "scene_master", "scene_id": "兰州拉面馆"}, "scenes", "兰州拉面馆"),
        ({"kind": "prop_ref", "prop_id": "账单"}, "props", "账单"),
    ],
)
@pytest.mark.asyncio
async def test_freezone_push_advances_canonical_summary_revision(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    target: dict,
    revision_bucket: str,
    entity_name: str,
) -> None:
    """Freezone push and skill auto-commit share this publication boundary."""

    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    source = project_dir / "freezone" / "_outputs" / "candidate.png"
    _write_image(source)
    store = _FakeAssetRevisionStore()

    from novelvideo.api import deps

    scope_calls: list[bool] = []

    async def fake_make_store(_ctx, *, load_graph_state=True):
        scope_calls.append(load_graph_state)
        return store

    monkeypatch.setattr(
        deps,
        "make_sqlite_store_for_context",
        fake_make_store,
    )
    result = await freezone_routes.freezone_push(
        project="proj_freezone",
        body=PushRequest(
            source_url="freezone/_outputs/candidate.png",
            target=target,
        ),
        user={"username": "admin", "id": "owner_1"},
    )

    assert Path(result["data"]["target_path"]).is_file()
    assert result["data"]["target_url"]
    assert getattr(store, revision_bucket) == [entity_name]
    assert scope_calls == [False]
    assert store.closed is True


@pytest.mark.asyncio
async def test_skill_auto_commit_advances_canonical_summary_revision(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    source = project_dir / "freezone" / "_outputs" / "candidate.png"
    _write_image(source)
    store = _FakeAssetRevisionStore()

    from novelvideo.api import deps

    scope_calls: list[bool] = []

    async def fake_make_store(_ctx, *, load_graph_state=True):
        scope_calls.append(load_graph_state)
        return store

    monkeypatch.setattr(
        deps,
        "make_sqlite_store_for_context",
        fake_make_store,
    )

    finalized = await freezone_routes._finalize_skill_run_outputs(
        project="proj_freezone",
        project_dir=project_dir,
        ctx=_project_ctx(tmp_path),
        metadata={
            "run_id": "run_auto_commit",
            "skill_id": "skill_demo",
            "skill_node_id": "skill_node",
            "canvas_id": "canvas_demo",
            "status": "running",
        },
        outputs=[
            {
                "role": "scene_master",
                "image_url": "freezone/_outputs/candidate.png",
                "pushable": True,
                "auto_commit": True,
                "slot_target": {"kind": "scene_master", "scene_id": "兰州拉面馆"},
            }
        ],
        user={"username": "admin", "id": "owner_1"},
    )

    assert finalized[0]["committed"] is True
    assert store.scenes == ["兰州拉面馆"]
    assert scope_calls == [False]
    assert store.closed is True


def test_resolve_outpaint_aspect_ratio_supports_original(tmp_path: Path) -> None:
    source = tmp_path / "source.png"
    _write_image(source, size=(320, 180))

    assert _resolve_outpaint_aspect_ratio(source, "original") == "16:9"
    assert _resolve_outpaint_aspect_ratio(source, "16:9") == "16:9"


def test_resolve_outpaint_aspect_ratio_reduces_to_supported_ratio(tmp_path: Path) -> None:
    source = tmp_path / "portrait.png"
    _write_image(source, size=(1080, 1920))

    assert _resolve_outpaint_aspect_ratio(source, "original") == "9:16"


def test_template_edit_aspect_ratio_maps_modes() -> None:
    assert _template_edit_aspect_ratio("multi_camera_nine_grid") == "original"
    assert _template_edit_aspect_ratio("story_pitch_four_grid") == "original"
    assert _template_edit_aspect_ratio("character_face_three_view") == "3:2"
    assert _template_edit_aspect_ratio("storyboard_25_grid") == "original"
    assert _template_edit_aspect_ratio("cinematic_light_correction") == "original"
    assert _template_edit_aspect_ratio("scene_setting_sheet") == "16:9"


@pytest.mark.asyncio
async def test_put_canvas_soft_upgrades_legacy_canvas_with_revision(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    state_dir = _canvas_state_dir(tmp_path)
    canvas_file = state_dir / "freezone" / "canvases" / "default.json"
    canvas_file.parent.mkdir(parents=True)
    canvas_file.write_text(
        json.dumps(
            {
                "nodes": [{"id": "old"}],
                "edges": [],
                "viewport": None,
                "metadata": {"preset": {"scope": "beat", "episode": 1, "beat": 2}},
            }
        ),
        encoding="utf-8",
    )

    result = await freezone_routes.put_canvas(
        project="proj_freezone",
        canvas_id="default",
        body=CanvasPayload(nodes=[{"id": "new"}], edges=[], metadata={"shotMetadata": {}}),
        user={"username": "admin", "id": "owner_1"},
    )

    saved = json.loads(canvas_file.read_text(encoding="utf-8"))
    assert result["data"]["revision"] == 1
    assert saved["schema_version"] == 2
    assert saved["canvas_id"] == "default"
    assert saved["project_id"] == "proj_freezone"
    assert saved["canvas_scope"] == "beat"
    assert saved["revision"] == 1
    assert saved["metadata"]["preset"]["scope"] == "beat"
    assert saved["metadata"]["shotMetadata"] == {}
    assert saved["nodes"] == [{"id": "new"}]
    events = _read_canvas_events(state_dir, "default")
    assert events[-1]["schema_version"] == "canvas_event.v1"
    assert events[-1]["event_type"] == "canvas.saved"
    assert events[-1]["actor"] == {"kind": "user", "id": "owner_1", "username": "admin"}
    assert events[-1]["payload"]["revision"] == 1
    assert events[-1]["payload"]["node_count"] == 1
    assert events[-1]["payload"]["edge_count"] == 0
    assert events[-1]["payload"]["backup_path"].startswith("freezone/canvases/_history/")


@pytest.mark.asyncio
async def test_put_canvas_backs_up_previous_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    state_dir = _canvas_state_dir(tmp_path)
    canvas_file = state_dir / "freezone" / "canvases" / "default.json"
    canvas_file.parent.mkdir(parents=True)
    original = {
        "schema_version": 2,
        "canvas_id": "default",
        "project_id": "proj_freezone",
        "canvas_scope": "default",
        "revision": 3,
        "nodes": [{"id": "old"}],
        "edges": [{"id": "old_edge"}],
        "metadata": {"kept": True},
    }
    canvas_file.write_text(json.dumps(original), encoding="utf-8")

    result = await freezone_routes.put_canvas(
        project="proj_freezone",
        canvas_id="default",
        body=CanvasPayload(
            nodes=[{"id": "new"}],
            edges=[],
            metadata={},
            base_revision=3,
        ),
        user={"username": "admin", "id": "owner_1"},
    )

    assert result["data"]["revision"] == 4
    history_files = list((canvas_file.parent / "_history").glob("default.rev3.*.json"))
    assert len(history_files) == 1
    assert json.loads(history_files[0].read_text(encoding="utf-8")) == original
    saved = json.loads(canvas_file.read_text(encoding="utf-8"))
    assert saved["revision"] == 4
    assert saved["nodes"] == [{"id": "new"}]
    events = _read_canvas_events(state_dir, "default")
    assert events[-1]["payload"]["backup_path"].endswith(history_files[0].name)


@pytest.mark.asyncio
async def test_put_canvas_prunes_stale_frame_identity_edges_from_beat_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    state_dir = _canvas_state_dir(tmp_path)
    canvas_file = state_dir / "freezone" / "canvases" / "beat_canvas.json"
    canvas_file.parent.mkdir(parents=True)
    canvas_file.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "canvas_id": "beat_canvas",
                "project_id": "proj_freezone",
                "canvas_scope": "beat",
                "revision": 3,
                "nodes": [],
                "edges": [],
                "metadata": {},
            }
        ),
        encoding="utf-8",
    )
    nodes = [
        {
            "id": "context_beat",
            "type": "beatContextNode",
            "data": {
                "beat_edit_fields": {
                    "detected_identities": ["女鬼_白衣时期", "秋菊_中年时期"],
                    "detected_props": ["小衣服"],
                },
            },
        },
        {
            "id": "skill_frame_from_context",
            "type": "skillNode",
            "data": {"skill_id": "freezone.frame_from_context"},
        },
        {
            "id": "ref_kept_identity_1",
            "type": "imageGenNode",
            "data": {
                "__freezone_source": {
                    "kind": "identity",
                    "role": "character_identity",
                    "meta": {"identity_id": "女鬼_白衣时期"},
                }
            },
        },
        {
            "id": "ref_kept_identity_2",
            "type": "imageGenNode",
            "data": {
                "__freezone_source": {
                    "kind": "identity",
                    "role": "character_identity",
                    "meta": {"identity_id": "秋菊_中年时期"},
                }
            },
        },
        {"id": "ref_removed_identity_1", "type": "imageGenNode", "data": {}},
        {"id": "ref_removed_identity_2", "type": "imageGenNode", "data": {}},
        {"id": "ref_kept_prop", "type": "imageGenNode", "data": {}},
        {"id": "ref_removed_prop", "type": "imageGenNode", "data": {}},
    ]
    edges = [
        {
            "id": "edge_context",
            "source": "context_beat",
            "target": "skill_frame_from_context",
            "data": {"edgeKind": "role_binding", "role": "beat_context"},
        },
        {
            "id": "edge_identity_keep_1",
            "source": "ref_kept_identity_1",
            "target": "skill_frame_from_context",
            "targetHandle": "identity:女鬼_白衣时期",
            "data": {
                "edgeKind": "role_binding",
                "role": "identity",
                "reference_target": {"kind": "identity", "identity_id": "女鬼_白衣时期"},
            },
        },
        {
            "id": "edge_identity_remove_1",
            "source": "ref_removed_identity_1",
            "target": "skill_frame_from_context",
            "targetHandle": "identity:明珠_青年时期",
            "data": {
                "edgeKind": "role_binding",
                "role": "identity",
                "reference_target": {"kind": "identity", "identity_id": "明珠_青年时期"},
            },
        },
        {
            "id": "edge_identity_remove_2",
            "source": "ref_removed_identity_2",
            "target": "skill_frame_from_context",
            "targetHandle": "identity:春柳_青年时期",
            "data": {
                "edgeKind": "role_binding",
                "role": "identity",
                "reference_target": {"kind": "identity", "identity_id": "春柳_青年时期"},
            },
        },
        {
            "id": "edge_prop_keep",
            "source": "ref_kept_prop",
            "target": "skill_frame_from_context",
            "targetHandle": "prop:小衣服",
            "data": {
                "edgeKind": "role_binding",
                "role": "prop",
                "reference_target": {"kind": "prop", "prop_id": "小衣服"},
            },
        },
        {
            "id": "edge_prop_remove",
            "source": "ref_removed_prop",
            "target": "skill_frame_from_context",
            "targetHandle": "prop:账本",
            "data": {
                "edgeKind": "role_binding",
                "role": "prop",
                "reference_target": {"kind": "prop", "prop_id": "账本"},
            },
        },
    ]

    await freezone_routes.put_canvas(
        project="proj_freezone",
        canvas_id="beat_canvas",
        body=CanvasPayload(nodes=nodes, edges=edges, metadata={}, base_revision=3),
        user={"username": "admin", "id": "owner_1"},
    )

    saved = json.loads(canvas_file.read_text(encoding="utf-8"))
    edge_ids = {edge["id"] for edge in saved["edges"]}
    assert "edge_identity_keep_1" in edge_ids
    assert "edge_prop_keep" in edge_ids
    assert "edge_identity_remove_1" not in edge_ids
    assert "edge_identity_remove_2" not in edge_ids
    assert "edge_prop_remove" not in edge_ids
    identity_handles = {
        edge.get("targetHandle")
        for edge in saved["edges"]
        if (edge.get("data") or {}).get("role") == "identity"
    }
    assert identity_handles == {"identity:女鬼_白衣时期", "identity:秋菊_中年时期"}


@pytest.mark.asyncio
async def test_get_canvas_refreshes_beat_preset_from_mainline_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    state_dir = _canvas_state_dir(tmp_path)
    canvas_file = state_dir / "freezone" / "canvases" / "beat_canvas.json"
    canvas_file.parent.mkdir(parents=True)
    canvas_file.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "canvas_id": "beat_canvas",
                "project_id": "proj_freezone",
                "canvas_scope": "beat",
                "revision": 7,
                "nodes": [
                    {"id": "context_beat", "data": {"preset_managed": True}},
                    {
                        "id": "skill_frame_from_context",
                        "data": {
                            "preset_managed": True,
                            "skill_id": "freezone.frame_from_context",
                        },
                    },
                    {"id": "user_note", "data": {"user_spawned": True}},
                ],
                "edges": [
                    {
                        "id": "edge_identity_old_only",
                        "source": "ref_character_identity_1",
                        "target": "skill_frame_from_context",
                        "targetHandle": "identity:沈月白_青年时期",
                        "data": {
                            "edgeKind": "role_binding",
                            "role": "identity",
                            "reference_target": {
                                "kind": "identity",
                                "identity_id": "沈月白_青年时期",
                            },
                        },
                    }
                ],
                "metadata": {
                    "preset": {
                        "scope": "beat",
                        "episode": 1,
                        "beat": 27,
                        "primary_slot": "frame",
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    async def fake_make_sqlite_store_for_context(_ctx):
        return SimpleNamespace(close=lambda: None)

    async def fake_build_beat_preset_context(**kwargs):
        assert kwargs["episode"] == 1
        assert kwargs["beat"] == 27
        assert kwargs["primary_slot"] == "frame"
        return {"scope": "beat", "episode": 1, "beat": 27}

    def fake_build_canvas_payload_from_context(**_kwargs):
        return {
            "nodes": [
                {"id": "context_beat", "data": {"preset_managed": True}},
                {
                    "id": "skill_frame_from_context",
                    "data": {
                        "preset_managed": True,
                        "skill_id": "freezone.frame_from_context",
                    },
                },
                {
                    "id": "ref_character_identity_1",
                    "data": {"preset_managed": True},
                },
                {
                    "id": "ref_character_identity_2",
                    "data": {"preset_managed": True},
                },
            ],
            "edges": [
                {
                    "id": "edge_identity_1",
                    "source": "ref_character_identity_1",
                    "target": "skill_frame_from_context",
                    "targetHandle": "identity:沈月白_青年时期",
                    "data": {
                        "edgeKind": "role_binding",
                        "role": "identity",
                        "reference_target": {
                            "kind": "identity",
                            "identity_id": "沈月白_青年时期",
                        },
                    },
                },
                {
                    "id": "edge_identity_2",
                    "source": "ref_character_identity_2",
                    "target": "skill_frame_from_context",
                    "targetHandle": "identity:陆辰_青年时期",
                    "data": {
                        "edgeKind": "role_binding",
                        "role": "identity",
                        "reference_target": {
                            "kind": "identity",
                            "identity_id": "陆辰_青年时期",
                        },
                    },
                },
            ],
            "viewport": None,
            "metadata": {"preset": {"scope": "beat"}},
        }

    monkeypatch.setattr(
        freezone_routes, "make_sqlite_store_for_context", fake_make_sqlite_store_for_context
    )
    monkeypatch.setattr(
        freezone_routes, "build_beat_preset_context", fake_build_beat_preset_context
    )
    monkeypatch.setattr(
        freezone_routes, "build_canvas_payload_from_context", fake_build_canvas_payload_from_context
    )

    result = await freezone_routes.get_canvas(
        project="proj_freezone",
        canvas_id="beat_canvas",
        user={"username": "admin", "id": "owner_1"},
    )

    data = result["data"]
    assert data["revision"] == 7
    assert {node["id"] for node in data["nodes"]} == {
        "context_beat",
        "skill_frame_from_context",
        "ref_character_identity_1",
        "ref_character_identity_2",
        "user_note",
    }
    identity_handles = {
        edge.get("targetHandle")
        for edge in data["edges"]
        if (edge.get("data") or {}).get("role") == "identity"
    }
    assert identity_handles == {"identity:沈月白_青年时期", "identity:陆辰_青年时期"}


@pytest.mark.asyncio
async def test_put_canvas_idempotent_retry_does_not_write_again(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    state_dir = _canvas_state_dir(tmp_path)
    canvas_file = state_dir / "freezone" / "canvases" / "default.json"
    canvas_file.parent.mkdir(parents=True)
    canvas_file.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "canvas_id": "default",
                "project_id": "proj_freezone",
                "canvas_scope": "default",
                "revision": 3,
                "nodes": [{"id": "old_1"}, {"id": "old_2"}],
                "edges": [],
                "metadata": {},
            }
        ),
        encoding="utf-8",
    )

    first = await freezone_routes.put_canvas(
        project="proj_freezone",
        canvas_id="default",
        body=CanvasPayload(
            nodes=[{"id": "new"}],
            edges=[],
            metadata={},
            base_revision=3,
            client_save_id="save-1",
        ),
        user={"username": "admin", "id": "owner_1"},
    )
    second = await freezone_routes.put_canvas(
        project="proj_freezone",
        canvas_id="default",
        body=CanvasPayload(
            nodes=[{"id": "new"}],
            edges=[],
            metadata={},
            base_revision=3,
            client_save_id="save-1",
        ),
        user={"username": "admin", "id": "owner_1"},
    )

    assert first["data"] == second["data"]
    assert first["data"]["revision"] == 4
    assert first["data"]["client_save_id"] == "save-1"
    saved = json.loads(canvas_file.read_text(encoding="utf-8"))
    assert saved["nodes"] == [{"id": "new"}]
    assert len(list((canvas_file.parent / "_history").glob("default.rev3.*.json"))) == 1
    events = _read_canvas_events(state_dir, "default")
    assert [event["event_type"] for event in events].count("canvas.saved") == 1


@pytest.mark.asyncio
async def test_put_canvas_rejects_reused_idempotency_key_with_different_payload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    state_dir = _canvas_state_dir(tmp_path)
    canvas_file = state_dir / "freezone" / "canvases" / "default.json"
    canvas_file.parent.mkdir(parents=True)
    canvas_file.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "canvas_id": "default",
                "project_id": "proj_freezone",
                "canvas_scope": "default",
                "revision": 3,
                "nodes": [{"id": "old"}],
                "edges": [],
                "metadata": {},
            }
        ),
        encoding="utf-8",
    )

    await freezone_routes.put_canvas(
        project="proj_freezone",
        canvas_id="default",
        body=CanvasPayload(
            nodes=[{"id": "new"}],
            edges=[],
            metadata={},
            base_revision=3,
            client_save_id="save-1",
        ),
        user={"username": "admin", "id": "owner_1"},
    )

    with pytest.raises(freezone_routes.HTTPException) as exc:
        await freezone_routes.put_canvas(
            project="proj_freezone",
            canvas_id="default",
            body=CanvasPayload(
                nodes=[{"id": "different"}],
                edges=[],
                metadata={},
                base_revision=3,
                client_save_id="save-1",
            ),
            user={"username": "admin", "id": "owner_1"},
        )

    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "canvas_idempotency_conflict"
    saved = json.loads(canvas_file.read_text(encoding="utf-8"))
    assert saved["nodes"] == [{"id": "new"}]


@pytest.mark.asyncio
async def test_put_canvas_rejects_dangerous_empty_autosave(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    state_dir = _canvas_state_dir(tmp_path)
    canvas_file = state_dir / "freezone" / "canvases" / "default.json"
    canvas_file.parent.mkdir(parents=True)
    canvas_file.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "canvas_id": "default",
                "project_id": "proj_freezone",
                "canvas_scope": "default",
                "revision": 3,
                "nodes": [{"id": "old_1"}, {"id": "old_2"}],
                "edges": [],
                "metadata": {},
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(freezone_routes.HTTPException) as exc:
        await freezone_routes.put_canvas(
            project="proj_freezone",
            canvas_id="default",
            body=CanvasPayload(nodes=[], edges=[], metadata={}, base_revision=3),
            user={"username": "admin", "id": "owner_1"},
        )

    assert exc.value.status_code == 400
    assert exc.value.detail["code"] == "dangerous_empty_canvas_overwrite"
    saved = json.loads(canvas_file.read_text(encoding="utf-8"))
    assert saved["nodes"] == [{"id": "old_1"}, {"id": "old_2"}]
    assert not list((canvas_file.parent / "_history").glob("default.rev3.*.json"))


@pytest.mark.asyncio
async def test_put_canvas_saves_oversized_payload_with_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    monkeypatch.setattr(freezone_routes.canvas_store, "CANVAS_PAYLOAD_SIZE_LIMIT_BYTES", 512)
    state_dir = _canvas_state_dir(tmp_path)
    canvas_file = state_dir / "freezone" / "canvases" / "default.json"
    canvas_file.parent.mkdir(parents=True)
    canvas_file.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "canvas_id": "default",
                "project_id": "proj_freezone",
                "revision": 3,
                "nodes": [{"id": "old"}],
                "edges": [],
            }
        ),
        encoding="utf-8",
    )

    result = await freezone_routes.put_canvas(
        project="proj_freezone",
        canvas_id="default",
        body=CanvasPayload(
            nodes=[
                {
                    "id": "big",
                    "type": "textNode",
                    "data": {
                        "content": "a" * 1024,
                        "note": "b" * 256,
                    },
                }
            ],
            edges=[],
            base_revision=3,
        ),
        user={"username": "admin", "id": "owner_1"},
    )

    assert result["data"]["saved"] is True
    assert result["data"]["revision"] == 4
    warning = result["data"]["warning"]
    assert warning["code"] == "canvas_payload_large"
    assert warning["limit_kb"] == 1
    assert warning["actual_kb"] >= 1
    assert any(row["path"] == "nodes[0].data.content" for row in warning["top_fields"])
    saved = json.loads(canvas_file.read_text(encoding="utf-8"))
    assert saved["revision"] == 4
    assert saved["nodes"][0]["id"] == "big"
    assert len(list((canvas_file.parent / "_history").glob("default.rev3.*.json"))) == 1


@pytest.mark.asyncio
async def test_put_canvas_rejects_autosave_deleting_last_node(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    state_dir = _canvas_state_dir(tmp_path)
    canvas_file = state_dir / "freezone" / "canvases" / "default.json"
    canvas_file.parent.mkdir(parents=True)
    canvas_file.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "canvas_id": "default",
                "project_id": "proj_freezone",
                "revision": 3,
                "nodes": [{"id": "last"}],
                "edges": [],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(freezone_routes.HTTPException) as exc:
        await freezone_routes.put_canvas(
            project="proj_freezone",
            canvas_id="default",
            body=CanvasPayload(nodes=[], edges=[], base_revision=3),
            user={"username": "admin", "id": "owner_1"},
        )

    saved = json.loads(canvas_file.read_text(encoding="utf-8"))
    assert exc.value.status_code == 400
    assert exc.value.detail["code"] == "dangerous_empty_canvas_overwrite"
    assert saved["revision"] == 3
    assert saved["nodes"] == [{"id": "last"}]
    assert not list((canvas_file.parent / "_history").glob("default.rev*.json"))


@pytest.mark.asyncio
async def test_put_canvas_allows_manual_clear_with_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    state_dir = _canvas_state_dir(tmp_path)
    canvas_file = state_dir / "freezone" / "canvases" / "default.json"
    canvas_file.parent.mkdir(parents=True)
    canvas_file.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "canvas_id": "default",
                "project_id": "proj_freezone",
                "revision": 3,
                "nodes": [{"id": "old"}],
                "edges": [],
            }
        ),
        encoding="utf-8",
    )

    result = await freezone_routes.put_canvas(
        project="proj_freezone",
        canvas_id="default",
        body=CanvasPayload(
            nodes=[],
            edges=[],
            base_revision=3,
            save_source="manual_clear",
            allow_empty_overwrite=True,
        ),
        user={"username": "admin", "id": "owner_1"},
    )

    saved = json.loads(canvas_file.read_text(encoding="utf-8"))
    assert result["data"]["revision"] == 4
    assert saved["nodes"] == []
    assert saved["save_source"] == "manual_clear"


@pytest.mark.asyncio
@pytest.mark.parametrize("save_source", ["agent_confirmed", "workflow_result"])
@pytest.mark.parametrize("nodes", [[], [{"id": "new"}]])
async def test_put_canvas_rejects_reserved_save_sources(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    save_source: str,
    nodes: list[dict],
) -> None:
    _patch_freezone_project(monkeypatch, tmp_path)
    canvas_file = _canvas_state_dir(tmp_path) / "freezone" / "canvases" / "default.json"
    canvas_file.parent.mkdir(parents=True)
    canvas_file.write_text(
        json.dumps({"revision": 3, "nodes": [{"id": "old"}], "edges": []}),
        encoding="utf-8",
    )
    app = FastAPI()
    app.include_router(freezone_routes.router)
    app.dependency_overrides[freezone_routes.get_api_user] = lambda: {
        "id": "owner_1", "username": "admin",
    }

    response = TestClient(app).put(
        "/projects/proj_freezone/freezone/canvases/default",
        json={
            "nodes": nodes,
            "edges": [],
            "base_revision": 3,
            "save_source": save_source,
            "allow_empty_overwrite": True,
        },
    )

    assert response.status_code == 422, response.text
    assert response.json()["detail"] == {
        "code": "canvas_save_source_reserved", "save_source": save_source,
    }
    saved = json.loads(canvas_file.read_text(encoding="utf-8"))
    assert saved["revision"] == 3
    assert saved["nodes"] == [{"id": "old"}]
    assert not list((canvas_file.parent / "_history").glob("default.rev*.json"))


@pytest.mark.asyncio
async def test_canvas_history_list_and_restore(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    state_dir = _canvas_state_dir(tmp_path)
    canvas_file = state_dir / "freezone" / "canvases" / "default.json"
    canvas_file.parent.mkdir(parents=True)
    canvas_file.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "canvas_id": "default",
                "project_id": "proj_freezone",
                "canvas_scope": "default",
                "revision": 1,
                "nodes": [{"id": "old"}],
                "edges": [],
                "metadata": {"preset": {"scope": "default"}},
            }
        ),
        encoding="utf-8",
    )
    await freezone_routes.put_canvas(
        project="proj_freezone",
        canvas_id="default",
        body=CanvasPayload(
            nodes=[{"id": "new"}],
            edges=[],
            metadata={},
            base_revision=1,
        ),
        user={"username": "admin", "id": "owner_1"},
    )

    history = await freezone_routes.list_canvas_history(
        project="proj_freezone",
        canvas_id="default",
        user={"username": "admin", "id": "owner_1"},
    )
    assert len(history["data"]) == 1
    assert history["data"][0]["revision"] == 1
    assert history["data"][0]["node_count"] == 1

    restored = await freezone_routes.restore_canvas_history(
        project="proj_freezone",
        canvas_id="default",
        body={"history_id": history["data"][0]["history_id"], "base_revision": 2},
        user={"username": "admin", "id": "owner_1"},
    )

    assert restored["data"]["revision"] == 3
    assert restored["data"]["restored_from_revision"] == 1
    saved = json.loads(canvas_file.read_text(encoding="utf-8"))
    assert saved["revision"] == 3
    assert saved["nodes"] == [{"id": "old"}]
    assert len(list((canvas_file.parent / "_history").glob("default.rev2.*.json"))) == 1
    events = _read_canvas_events(state_dir, "default")
    assert events[-1]["event_type"] == "canvas.restored"


@pytest.mark.asyncio
async def test_delete_canvas_soft_deletes_and_hides_tombstone_from_list(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    archived = []

    async def archive_threads(username, project, canvas_id, **kwargs):
        archived.append((username, project, canvas_id, kwargs["project_state_dir"]))
        return 1

    monkeypatch.setattr(
        freezone_routes.chat_service,
        "archive_codex_canvas_threads",
        archive_threads,
    )
    state_dir = _canvas_state_dir(tmp_path)
    canvas_file = state_dir / "freezone" / "canvases" / "experiment.json"
    canvas_file.parent.mkdir(parents=True)
    original = {
        "schema_version": 2,
        "canvas_id": "experiment",
        "project_id": "proj_freezone",
        "canvas_scope": "asset",
        "revision": 4,
        "nodes": [{"id": "to_delete"}],
        "edges": [],
        "metadata": {},
    }
    canvas_file.write_text(json.dumps(original), encoding="utf-8")

    deleted = await freezone_routes.delete_canvas(
        project="proj_freezone",
        canvas_id="experiment",
        user={"username": "admin", "id": "owner_1"},
    )

    assert deleted["data"]["deleted"] is True
    assert archived == [("admin", "58", "experiment", state_dir)]
    assert not canvas_file.exists()
    tombstone = canvas_file.with_name("experiment.deleted.json")
    assert tombstone.exists()
    tombstone_payload = json.loads(tombstone.read_text(encoding="utf-8"))
    assert tombstone_payload["schema_version"] == "canvas_tombstone.v1"
    assert tombstone_payload["canvas_id"] == "experiment"
    assert tombstone_payload["revision"] == 4
    deleted_files = list((canvas_file.parent / "_deleted" / "experiment").glob("*_rev4.json"))
    assert len(deleted_files) == 1
    assert json.loads(deleted_files[0].read_text(encoding="utf-8")) == original

    listed = await freezone_routes.list_canvases(
        project="proj_freezone",
        user={"username": "admin", "id": "owner_1"},
    )
    assert [item["id"] for item in listed["data"]] == ["default"]
    events = _read_canvas_events(state_dir, "experiment")
    assert events[-1]["event_type"] == "canvas.deleted"
    assert events[-1]["payload"]["deleted_path"].endswith(deleted_files[0].name)


@pytest.mark.asyncio
async def test_delete_default_canvas_soft_deletes_without_recreating(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_freezone_project(monkeypatch, tmp_path)
    state_dir = _canvas_state_dir(tmp_path)
    canvas_file = state_dir / "freezone" / "canvases" / "default.json"
    canvas_file.parent.mkdir(parents=True)
    canvas_file.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "canvas_id": "default",
                "project_id": "proj_freezone",
                "canvas_scope": "default",
                "revision": 2,
                "nodes": [{"id": "legacy"}],
                "edges": [],
                "metadata": {},
            }
        ),
        encoding="utf-8",
    )

    deleted = await freezone_routes.delete_canvas(
        project="proj_freezone",
        canvas_id="default",
        user={"username": "admin", "id": "owner_1"},
    )

    assert deleted["data"]["deleted"] is True
    assert not canvas_file.exists()
    assert canvas_file.with_name("default.deleted.json").exists()

    listed = await freezone_routes.list_canvases(
        project="proj_freezone",
        user={"username": "admin", "id": "owner_1"},
    )
    assert [item["id"] for item in listed["data"]] == []


@pytest.mark.asyncio
async def test_put_canvas_lock_busy_returns_503(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_freezone_project(monkeypatch, tmp_path)

    def fake_save_canvas(*_args, **_kwargs):
        raise freezone_routes.CanvasLockBusy("default")

    monkeypatch.setattr(freezone_routes.canvas_store, "save_canvas", fake_save_canvas)

    with pytest.raises(freezone_routes.HTTPException) as exc:
        await freezone_routes.put_canvas(
            project="proj_freezone",
            canvas_id="default",
            body=CanvasPayload(nodes=[], edges=[]),
            user={"username": "admin", "id": "owner_1"},
        )

    assert exc.value.status_code == 503
    assert exc.value.headers == {"Retry-After": "1"}
    assert exc.value.detail == {"code": "canvas_lock_busy", "canvas_id": "default"}


@pytest.mark.asyncio
async def test_put_canvas_lease_lost_returns_503(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TCP-EU-C4 · 丢租约走的是同一个错误面（B2 §3.3.3）。

    `CanvasLeaseLost` 继承 `CanvasLockBusy`，所以上面那条用例本来就会自动接住它。
    照它的形状再写一条 lease 版本，是为了证明「路由零改动」不是巧合：
    错误面契约（503 ＋ `canvas_lock_busy` ＋ `Retry-After: 1`）对两种失败逐字相同。
    丢租约判 503 而不是 409：那是并发条件，不是 revision 条件 —— 客户端重试时
    `_check_revision` 才**权威地**决定这次是 200 还是 409（B2 §3.3.3）。
    """
    from novelvideo.ports.canvas_mutex import CanvasLeaseLost

    _patch_freezone_project(monkeypatch, tmp_path)

    def fake_save_canvas(*_args, **_kwargs):
        raise CanvasLeaseLost("default")

    monkeypatch.setattr(freezone_routes.canvas_store, "save_canvas", fake_save_canvas)

    with pytest.raises(freezone_routes.HTTPException) as exc:
        await freezone_routes.put_canvas(
            project="proj_freezone",
            canvas_id="default",
            body=CanvasPayload(nodes=[], edges=[]),
            user={"username": "admin", "id": "owner_1"},
        )

    assert exc.value.status_code == 503
    assert exc.value.headers == {"Retry-After": "1"}
    assert exc.value.detail == {"code": "canvas_lock_busy", "canvas_id": "default"}


def _write_canvas_edited_by(
    tmp_path: Path,
    canvas_id: str,
    *,
    updated_by: str,
    age_seconds: float,
) -> Path:
    from datetime import datetime, timedelta, timezone

    updated_at = (
        datetime.now(timezone.utc) - timedelta(seconds=age_seconds)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    path = _canvas_state_dir(tmp_path) / "freezone" / "canvases" / f"{canvas_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "canvas_id": canvas_id,
                "revision": 3,
                "nodes": [],
                "edges": [],
                "updated_by": updated_by,
                "updated_at": updated_at,
            }
        ),
        encoding="utf-8",
    )
    return path


@pytest.mark.asyncio
async def test_get_canvas_reports_another_actor_editing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TCP-EU-C4 步 6 · O2「另一个会话正在编辑」（B2 §3.9 O2 / §6.4 步 6）。"""
    _patch_freezone_project(monkeypatch, tmp_path)
    _write_canvas_edited_by(tmp_path, "beat_1", updated_by="bob", age_seconds=2)

    result = await freezone_routes.get_canvas(
        project="proj_freezone",
        canvas_id="beat_1",
        user={"username": "admin", "id": "owner_1"},
    )

    assert result["editing_by"] == "bob"
    # 契约不变（B2-6）：提示字段挂在 `data` 之外，画布载荷形状一个字节都没动。
    assert "editing_by" not in result["data"]


@pytest.mark.asyncio
async def test_get_canvas_omits_editing_by_for_the_viewers_own_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_freezone_project(monkeypatch, tmp_path)
    _write_canvas_edited_by(tmp_path, "beat_1", updated_by="owner_1", age_seconds=2)

    result = await freezone_routes.get_canvas(
        project="proj_freezone",
        canvas_id="beat_1",
        user={"username": "admin", "id": "owner_1"},
    )

    assert "editing_by" not in result


@pytest.mark.asyncio
async def test_get_canvas_editing_by_disappears_after_the_window(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novelvideo.freezone import canvas_store as canvas_store_module

    _patch_freezone_project(monkeypatch, tmp_path)
    _write_canvas_edited_by(
        tmp_path,
        "beat_1",
        updated_by="bob",
        age_seconds=canvas_store_module.CANVAS_EDITING_HINT_WINDOW_SECONDS + 5,
    )

    result = await freezone_routes.get_canvas(
        project="proj_freezone",
        canvas_id="beat_1",
        user={"username": "admin", "id": "owner_1"},
    )

    assert "editing_by" not in result


@pytest.mark.asyncio
async def test_get_canvas_editing_by_adds_no_round_trip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """步 6 的硬要求：读路径**不许新增数据库往返**（B2 §6.4 步 6）。

    判据落成「读路径一次都不碰画布互斥端口」—— 端口是这条路径上唯一可能通往
    Postgres 的东西（EE 的实现走租约表，`TCP-P40`）。
    """
    from novelvideo.ports import registry as ports_registry

    _patch_freezone_project(monkeypatch, tmp_path)
    _write_canvas_edited_by(tmp_path, "beat_1", updated_by="bob", age_seconds=2)

    class _ExplodingMutex:
        def __getattr__(self, name):
            raise AssertionError(f"read path must not touch the canvas mutex port: {name}")

    previous = ports_registry._PORTS.get("canvas_write_mutex")
    ports_registry.register_port("canvas_write_mutex", _ExplodingMutex())
    try:
        result = await freezone_routes.get_canvas(
            project="proj_freezone",
            canvas_id="beat_1",
            user={"username": "admin", "id": "owner_1"},
        )
    finally:
        if previous is None:
            ports_registry._PORTS.pop("canvas_write_mutex", None)
        else:
            ports_registry.register_port("canvas_write_mutex", previous)

    assert result["editing_by"] == "bob"


@pytest.mark.asyncio
async def test_get_canvas_does_not_fallback_to_output_canvas(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output_project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    legacy_canvas = output_project_dir / "freezone" / "canvases" / "default.json"
    legacy_canvas.parent.mkdir(parents=True)
    legacy_canvas.write_text(
        json.dumps({"nodes": [{"id": "legacy_output"}], "edges": []}),
        encoding="utf-8",
    )

    result = await freezone_routes.get_canvas(
        project="proj_freezone",
        canvas_id="default",
        user={"username": "admin", "id": "owner_1"},
    )

    data = result["data"]
    assert data["schema_version"] == 2
    assert data["canvas_id"] == "default"
    assert data["project_id"] == "proj_freezone"
    assert data["canvas_scope"] == "default"
    assert data["revision"] == 1
    assert data["nodes"] == []
    assert data["edges"] == []
    assert data["viewport"] is None
    assert data["metadata"] is None
    assert (_canvas_state_dir(tmp_path) / "freezone" / "canvases" / "default.json").exists()


@pytest.mark.asyncio
async def test_init_freezone_creates_default_canvas(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    state_dir = _canvas_state_dir(tmp_path)

    first = await freezone_routes.init_freezone(
        project="proj_freezone",
        user={"username": "admin", "id": "owner_1"},
    )
    second = await freezone_routes.init_freezone(
        project="proj_freezone",
        user={"username": "admin", "id": "owner_1"},
    )

    canvas_file = state_dir / "freezone" / "canvases" / "default.json"
    saved = json.loads(canvas_file.read_text(encoding="utf-8"))
    assert first["data"]["default_canvas"]["created"] is True
    assert second["data"]["default_canvas"]["created"] is False
    assert saved["canvas_id"] == "default"
    assert saved["canvas_scope"] == "default"
    assert saved["revision"] == 1
    assert saved["nodes"] == []
    assert saved["edges"] == []
    assert not list((canvas_file.parent / "_history").glob("default.rev*.json"))


@pytest.mark.asyncio
async def test_put_canvas_rejects_stale_base_revision(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    state_dir = _canvas_state_dir(tmp_path)
    canvas_file = state_dir / "freezone" / "canvases" / "default.json"
    canvas_file.parent.mkdir(parents=True)
    canvas_file.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "canvas_id": "default",
                "project_id": "proj_freezone",
                "canvas_scope": "default",
                "revision": 3,
                "nodes": [],
                "edges": [],
                "metadata": {},
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(freezone_routes.HTTPException) as exc:
        await freezone_routes.put_canvas(
            project="proj_freezone",
            canvas_id="default",
            body=CanvasPayload(
                nodes=[{"id": "stale"}],
                edges=[],
                metadata={},
                base_revision=2,
            ),
            user={"username": "admin", "id": "owner_1"},
        )

    assert exc.value.status_code == 409
    saved = json.loads(canvas_file.read_text(encoding="utf-8"))
    assert saved["revision"] == 3
    assert saved["nodes"] == []
    assert _template_edit_aspect_ratio("image_projection_after_3s") == "original"


def test_multi_camera_prompt_uses_libtv_director_coverage_labels() -> None:
    prompt = _build_template_edit_prompt(
        freezone_routes.FreezoneTemplateEditRequest(
            source_url="/static/admin/59/freezone/_uploads/source.png",
            mode="multi_camera_nine_grid",
        )
    )

    assert "libtv-style 3x3 director multi-camera contact sheet" in prompt
    assert "Do not add new characters" in prompt
    assert "Each cell must preserve the source image aspect ratio" in prompt
    assert "[KF1 | 3s | ELS]" in prompt
    assert "[KF7 | 1s | ECU]" in prompt
    assert "[KF8 | 2s | High-Angle]" in prompt
    assert "[KF9 | 2s | Low-Angle]" in prompt


def test_story_pitch_four_grid_prompt_preserves_cell_aspect_ratio() -> None:
    prompt = _build_template_edit_prompt(
        freezone_routes.FreezoneTemplateEditRequest(
            source_url="/static/admin/59/freezone/_uploads/source.png",
            mode="story_pitch_four_grid",
        )
    )

    assert "Each cell must preserve the source image aspect ratio" in prompt
    assert "Do not crop each story frame into a different ratio" in prompt
    assert "2x2 grid with thin dividers" in prompt


def test_storyboard_25_grid_prompt_preserves_cell_aspect_ratio() -> None:
    prompt = _build_template_edit_prompt(
        freezone_routes.FreezoneTemplateEditRequest(
            source_url="/static/admin/59/freezone/_uploads/source.png",
            mode="storyboard_25_grid",
        )
    )

    assert "Each cell must preserve the source image aspect ratio" in prompt
    assert "libtv-style 5x5 cinematic storyboard shot sequence" in prompt
    assert "Do not create random variants" in prompt
    assert "Adapt the sequence to the actual source content" in prompt
    assert "Do not invent dialogue, extra characters" in prompt
    assert "visible key action" in prompt
    assert "inserts and extreme close-ups of visible key details" in prompt
    assert "Use OTS only when the source contains" in prompt
    assert "Do not crop each storyboard frame into a different ratio" in prompt
    assert "5x5 grid with thin dividers" in prompt


def test_scene_setting_sheet_prompt_lists_all_eight_blocks() -> None:
    prompt = _build_template_edit_prompt(
        freezone_routes.FreezoneTemplateEditRequest(
            source_url="/static/admin/59/freezone/_uploads/source.png",
            mode="scene_setting_sheet",
            prompt="遗忘的悬浮神庙",
        )
    )

    assert "libtv-style scene setting sheet" in prompt
    assert "one single landscape design sheet" in prompt
    assert "dark neutral background" in prompt
    # 八个板块缺一不可——少一块产出就退化成普通概念图，跟角色三视图撞脸。
    for block in (
        "1 scene key visual",
        "2 mood concept sketches",
        "3 color and material reference",
        "4 scene viewpoint reference",
        "5 architecture and structure design",
        "6 set prop design",
        "7 vegetation and nature design",
        "8 atmosphere variants",
    ):
        assert block in prompt
    assert "short title block" in prompt
    assert "same language as the user prompt" in prompt
    # 用户补充提示词照旧拼在模板后面。
    assert prompt.endswith("User prompt:\n遗忘的悬浮神庙")


def test_template_edit_projection_prompt_requires_visible_time_change() -> None:
    prompt = _build_template_edit_prompt(
        freezone_routes.FreezoneTemplateEditRequest(
            source_url="/static/admin/59/freezone/_uploads/source.png",
            mode="image_projection_after_3s",
        )
    )

    assert "libtv-style frame projection 3 seconds later" in prompt
    assert "Preserve the source image aspect ratio" in prompt
    assert "near-duplicate" in prompt
    assert "Within the same frame size" in prompt


def test_split_provider_and_model_accepts_sketch_selection_key() -> None:
    provider, model = _split_provider_and_model(None, "openai_gpt_image2")

    assert provider == "openai"
    assert model == OPENAI_IMAGE_MODEL


def test_split_provider_and_model_accepts_newapi_selection_key() -> None:
    provider, model = _split_provider_and_model(None, "newapi_gpt_image2")

    assert provider == "newapi"
    assert model == NEWAPI_IMAGE_MODEL


def test_freezone_defaults_to_newapi_gpt_image2() -> None:
    assert FREEZONE_DEFAULT_IMAGE_MODEL == "newapi_gpt_image2"
    assert _resolve_freezone_image_provider(None) == "newapi"
    assert _resolve_freezone_image_provider("newapi") == "newapi"


def test_erase_prompt_mentions_masked_region_and_cleanup() -> None:
    prompt = _build_erase_prompt()

    assert "masked region" in prompt
    assert "Remove the content" in prompt
    assert "artifacts" in prompt


@pytest.mark.asyncio
async def test_masked_redraw_uses_default_newapi_model(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    username = "admin"
    project = "525"
    project_dir, _output_dir = _patch_freezone_project(
        monkeypatch, tmp_path, username=username, project=project
    )
    source = project_dir / "assets" / "characters" / "陈默" / "portrait.png"
    mask = project_dir / "freezone" / "_uploads" / "mask.png"
    _write_image(source, size=(1024, 1024))
    _write_image(mask, size=(1024, 1024))

    captured: dict[str, object] = {}
    _patch_celery_edit_enqueue(monkeypatch, captured)

    body = freezone_routes.FreezoneRedrawRequest(
        source_url="/static/admin/525/assets/characters/陈默/portrait.png",
        mask_url="/static/admin/525/freezone/_uploads/mask.png",
        prompt="",
        aspect_ratio="16:9",
        num_images=1,
        image_size="2K",
        quality="low",
    )

    result = await freezone_routes.freezone_redraw(
        project="01KSEKPTTX43HEF7720SEVMW8Z",
        body=body,
        user={"username": username},
    )

    assert result["ok"] is True
    assert captured["task_type"] == "freezone_mask_edit"
    assert captured["provider"] == "newapi"
    assert captured["model"] == NEWAPI_IMAGE_MODEL
    assert captured["quality"] == "low"
    assert captured["billing"]["feature_key"] == "freezone.image_edit"
    assert captured["billing"]["operation"] == "erase"
    assert captured["billing"]["pricing_kind"] == "image"


@pytest.mark.asyncio
async def test_mask_edit_job_uses_reference_edit_provider_routing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novelvideo.freezone.jobs import run_freezone_mask_edit

    project_dir = tmp_path / "project"
    base = project_dir / "base.png"
    mask = project_dir / "mask.png"
    _write_image(base, size=(1024, 1024))
    _write_image(mask, size=(1024, 1024))
    captured: dict[str, object] = {}

    async def fake_generate_reference_edit_image(**kwargs):
        captured.update(kwargs)
        Path(str(kwargs["output_path"])).parent.mkdir(parents=True, exist_ok=True)
        Path(str(kwargs["output_path"])).write_bytes(b"png")

    monkeypatch.setattr(
        "novelvideo.generators.nanobanana_grid.generate_reference_edit_image",
        fake_generate_reference_edit_image,
    )

    out = await run_freezone_mask_edit(
        project_dir=project_dir,
        job_id="job_mask",
        base_path=str(base),
        mask_path=str(mask),
        prompt="erase",
        aspect_ratio="16:9",
        image_size="2K",
        quality="medium",
        provider="newapi",
        model=NEWAPI_IMAGE_MODEL,
    )

    assert out.exists()
    assert captured["reference_images"] == [str(base), str(mask)]
    assert captured["config"]["provider"] == "newapi"
    assert captured["config"]["model"] == NEWAPI_IMAGE_MODEL
    # Image 2 = 源图 + 红色高亮标注；模型只改红色区域，且红色不进入结果。
    assert "red-highlighted region" in captured["prompt"]
    assert "must NOT appear in the output" in captured["prompt"]


def test_camera_prompt_contains_camera_body_lens_focal_and_aperture() -> None:
    camera = freezone_routes.FreezoneImageCameraConfig(
        camera_body="Panavision DXL2",
        lens="Arri Signature Prime",
        focal_length_mm=35,
        aperture="f/4",
    )

    prompt = _build_camera_prompt(camera)

    assert "Panavision DXL2" in prompt
    assert "Arri Signature Prime" in prompt
    assert "35mm" in prompt
    assert "f/4" in prompt


def test_image_style_templates_are_short_drama_styles() -> None:
    """端点吐出来的必须就是随包那份清单,一条不多一条不少、顺序也一致。

    原来在这里抄了一份 24 个 id 的列表,每加一批风格就要照抄一遍,而它想验的其实是
    「路由拿的是内置清单」。改成直接比对清单文件:既不随风格数漂移,又比数量更严。
    数量另设下限,防止清单被截断成空壳还悄悄通过。
    """
    shipped = json.loads(
        (
            Path(__file__).resolve().parents[1]
            / "src"
            / "novelvideo"
            / "freezone"
            / "style_templates.json"
        ).read_text(encoding="utf-8")
    )
    expected_ids = [item["id"] for item in shipped["templates"]]

    data = freezone_routes._get_freezone_image_style_templates()

    assert [item["id"] for item in data] == expected_ids
    assert len(expected_ids) >= 24


def test_image_style_templates_have_assets_and_prompts() -> None:
    # 图片已迁 OSS(STYLE_GALLERY_ASSET_BASE),不随仓库发布,所以 CI 里这个目录
    # 不存在,只能校验路径形状。本地跑过 scripts/build_style_gallery.py 的人目录
    # 才在,那时顺带校验清单与图片对得上 —— 加风格时漏转图片就在这里拦下。
    gallery_root = Path(__file__).resolve().parents[1] / "frontend" / "public" / "style-gallery"
    check_files_exist = gallery_root.is_dir()

    for item in freezone_routes._get_freezone_image_style_templates():
        assert item["label"], item["id"]
        # 类目是受控词表,不是自由文本 —— 图墙的筛选 tab 直接按它铺,多一个错别字
        # 就多一个只有一张卡的 tab。加风格时如果确实要新类目,在这里显式登记。
        assert item["category"] in {
            "古装",
            "都市",
            "年代",
            "生活",
            "科幻",
            "类型",
            "写意",
            # 第二批素材:以画法/媒介立类。
            "动画",
            "绘画",
            "神话",
        }, item["id"]
        # 下限只为拦住「提示词被截成空壳/占位符」——不是质量分。第二批里 大友克洋(97)
        # 与 埃及壁画(102) 素材本身就短,原来的 120 会把两条合法风格判死。
        assert len(item["style_prompt"]) >= 90, item["id"]
        assert "author" not in item, item["id"]
        assert len(item["samples"]) == 4, item["id"]
        for rel in [item["cover"], *item["samples"]]:
            assert not rel.startswith("/"), rel
            if check_files_exist:
                assert (gallery_root / rel).is_file(), rel


@pytest.mark.asyncio
async def test_image_style_templates_route_keeps_data_a_bare_list(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """`data` 必须是裸列表 —— 这是跨仓库的前端契约，不是实现细节。

    这个端点同时服务多个仓库的前端，它们的 `apiCall` 只拆一层 `{ok, data}`、不校验
    `data` 的形状。把 `data` 换成 `{asset_base, version, templates}` 对象曾经让所有
    没跟进的前端一句 `templates.find(...)` 抛 `is not a function`，冒泡到根错误边界
    变成整页「页面加载失败」。清单元信息只能挂在信封同级。
    """
    _patch_freezone_project(monkeypatch, tmp_path)
    monkeypatch.setenv("STYLE_GALLERY_ASSET_BASE", "https://cdn.example.com/style")

    app = FastAPI()
    app.include_router(freezone_routes.router, prefix="/api/v1")

    async def fake_user():
        return {"id": "owner_1", "username": "admin"}

    app.dependency_overrides[freezone_routes.get_api_user] = fake_user

    response = TestClient(app).get(
        "/api/v1/projects/58/freezone/image/style-templates"
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert isinstance(payload["data"], list), "data 必须是裸列表，元信息挂信封同级"
    assert payload["data"] == freezone_routes._get_freezone_image_style_templates()
    assert payload["asset_base"] == "https://cdn.example.com/style"
    assert payload["version"]


def test_nineties_style_prompt_keeps_second_line() -> None:
    data = freezone_routes._get_freezone_image_style_templates()
    nineties = next(item for item in data if item["id"] == "nineties")

    assert "\n" in nineties["style_prompt"]
    assert "构图平实自然" in nineties["style_prompt"]


def test_build_style_prompt_uses_chinese_block_without_author() -> None:
    from novelvideo.api.schemas import FreezoneImageStyleConfig
    from novelvideo.freezone.route_helpers import build_style_prompt

    block = build_style_prompt(
        FreezoneImageStyleConfig(template_id="golden_age")
    )

    assert block.startswith("风格模板:\n- 黄金时代\n- ")
    assert "美式复古好莱坞黄金时代风格" in block
    assert "builtin" not in block


def test_unknown_style_template_is_ignored_instead_of_rejected() -> None:
    from novelvideo.api.schemas import FreezoneImageStyleConfig
    from novelvideo.freezone.route_helpers import (
        build_style_prompt,
        resolve_freezone_image_style_template,
    )

    config = FreezoneImageStyleConfig(template_id="three_oclock_2300")

    assert resolve_freezone_image_style_template(config) is None
    assert build_style_prompt(config) == ""


def test_unknown_style_template_does_not_break_prompt_merge() -> None:
    from novelvideo.api.schemas import FreezoneImageStyleConfig

    merged = freezone_routes._merge_prompt_with_style_and_camera(
        "一个女人站在窗前",
        FreezoneImageStyleConfig(template_id="obsolete_style"),
        None,
    )

    assert merged == "一个女人站在窗前"


def test_style_asset_base_defaults_to_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("STYLE_GALLERY_ASSET_BASE", raising=False)

    assert freezone_routes._get_freezone_image_style_asset_base() == ""


def test_style_manifest_version_is_exposed_for_troubleshooting() -> None:
    """图片和提示词各自可换代,接口带上清单版本才好定位是哪份在生效。

    版本号跟着清单文件走,别在这里写死 —— 否则每改一版清单都要顺手改测试。
    """
    manifest = json.loads(
        (
            Path(__file__).resolve().parents[1]
            / "src"
            / "novelvideo"
            / "freezone"
            / "style_templates.json"
        ).read_text(encoding="utf-8")
    )

    assert (
        freezone_routes._get_freezone_image_style_manifest_version()
        == manifest["version"]
    )
    assert manifest["version"]


def test_style_asset_base_reads_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STYLE_GALLERY_ASSET_BASE", "  https://cdn.example.com/styles/  ")

    assert (
        freezone_routes._get_freezone_image_style_asset_base()
        == "https://cdn.example.com/styles/"
    )


@pytest.mark.asyncio
async def test_freezone_gen_route_passes_output_dir_and_quality(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    username = "admin"
    project = "58"
    project_dir, _output_dir = _patch_freezone_project(
        monkeypatch, tmp_path, username=username, project=project
    )
    captured: dict[str, object] = {}

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        captured["payload"] = kwargs.get("payload") or {}
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_gen"),
            backend="celery",
            queue="node.node_a.default",
        )

    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))
    monkeypatch.setattr(freezone_routes, "_new_job_id", lambda: "job_gen")

    result = await freezone_routes.freezone_gen(
        project="proj_freezone",
        body=freezone_routes.FreezoneGenRequest(
            prompt="衣服好看点",
            aspect_ratio="16:9",
            image_size="1K",
            model="newapi_gpt_image2",
            quality="low",
            canvas_id="default",
            node_id="node_gen",
        ),
        user={"username": username},
    )

    assert result["ok"] is True
    assert result["data"]["task_type"] == "freezone_gen"
    assert captured["payload"]["project_dir"] == str(project_dir)
    assert captured["payload"]["quality"] == "low"
    billing = captured["payload"]["billing"]
    assert billing["image_selection"] == "newapi_gpt_image2"
    assert billing["size"] == "1K"
    assert billing["quality"] == "low"
    assert billing["pricing_kind"] == "image"
    assert billing["pricing_model"] == freezone_routes.IMAGE_GENERATION_SELECTIONS[
        "newapi_gpt_image2"
    ]["model"]
    assert billing["pricing_params"] == {"size": "1K", "quality": "low"}
    assert billing["pricing_quantity"] == 1


@pytest.mark.parametrize("mode", get_args(FreezoneImageTemplateMode))
def test_generation_templates_accept_an_empty_prompt_and_respect_output_layout(mode: str) -> None:
    from novelvideo.freezone.route_helpers import build_image_template_prompt

    prompt = build_image_template_prompt(mode, "", aspect_ratio="9:16")
    assert prompt
    assert "User prompt:" not in prompt
    assert "preserve the source image aspect ratio" not in prompt.lower()
    assert "landscape design sheet" not in prompt
    assert build_image_template_prompt(mode, "  smile  ", aspect_ratio="9:16") == (
        prompt + "\n\nUser prompt:\nsmile"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("quality,user_prompt", [(None, ""), ("high", "保持微笑")])
async def test_template_generation_uses_ordinary_catalog_quote_job_and_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, quality: str | None, user_prompt: str,
) -> None:
    from novelvideo.task_backend.runners.freezone import _append_node_history

    project_dir, _ = _patch_freezone_project(monkeypatch, tmp_path)
    source = project_dir / "freezone" / "_uploads" / "source.png"
    _write_image(source)
    model = "chosen-image"
    catalog = [{"catalogId": "cat-id", "providerId": "newapi", "apiModel": model}]
    monkeypatch.setattr(freezone_routes, "_ee_media_model_catalog", _fake_media_model_catalog(catalog))
    captured = {}
    _patch_celery_edit_enqueue(monkeypatch, captured, task_id="task_gen")
    body = freezone_routes.FreezoneGenRequest(
        prompt=user_prompt, template_mode="multi_camera_nine_grid",
        reference_urls=["/static/admin/58/freezone/_uploads/source.png"],
        aspect_ratio="9:16", image_size="4K", quality=quality, variant_count=2,
        model_id="cat-id", model=model, canvas_id="default", node_id="grid",
    )

    async def submit(request):
        return await freezone_routes.freezone_gen(
            project="proj_freezone", body=request, user={"username": "admin"}
        )

    token = freezone_routes._generation_billing_probe.set(True)
    try:
        with pytest.raises(freezone_routes._GenerationBillingProbe) as quote:
            await submit(body)
    finally:
        freezone_routes._generation_billing_probe.reset(token)
    assert not captured
    assert quote.value.feature_key == "freezone.image_generate"
    assert quote.value.quantity == 2
    assert quote.value.params["catalog_id"] == "cat-id"
    assert quote.value.params["size"] == "4K"
    assert quote.value.params.get("quality") == quality

    await submit(body.model_copy(update={"template_mode": None, "prompt": "plain"}))
    plain_billing = captured["billing"]
    assert "template_mode" not in captured
    assert captured["prompt"] == "plain"
    captured.clear()
    await submit(body)
    assert captured["task_type"] == "freezone_gen"
    assert captured["billing"] == plain_billing
    assert captured["billing"]["pricing_quantity"] == captured["variant_count"] == 2
    assert captured["billing"]["pricing_model"] == captured["model"] == model
    assert captured["billing"]["pricing_params"] == {"size": "4K", **({"quality": quality} if quality else {})}
    assert captured["reference_paths"] == [str(source)]
    assert captured["gen_mode"] == "image_to_image"
    assert captured["aspect_ratio"] == "9:16"
    assert captured["prompt"].count("3x3 director multi-camera contact sheet") == 1
    assert "9:16" in captured["prompt"]
    assert captured["prompt"].count("User prompt:") == int(bool(user_prompt))
    record = _append_node_history(
        ctx=_project_ctx(tmp_path), project_dir=project_dir, payload=captured, task_type="freezone_gen",
        job_id=captured["job_id"], media_type="image", result={"output_url": "/static/out.png"},
    )
    assert record["template_mode"] == body.template_mode
    assert record.get("prompt", "") == user_prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("references,mode", [([], None), ([" "], None), (["/static/source.png"], "text_to_image")])
async def test_template_generation_cannot_fall_back_to_text_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, references: list[str], mode: str | None,
) -> None:
    _patch_freezone_project(monkeypatch, tmp_path)
    captured = {}
    _patch_celery_edit_enqueue(monkeypatch, captured)
    with pytest.raises(HTTPException) as exc:
        await freezone_routes.freezone_gen(
            project="proj_freezone", user={"username": "admin"},
            body=freezone_routes.FreezoneGenRequest(
                prompt="test", template_mode="product_three_view", reference_urls=references, gen_mode=mode,
            ),
        )
    assert exc.value.status_code == 400
    assert not captured


@pytest.mark.asyncio
async def test_freezone_gen_rejects_references_above_catalog_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_freezone_project(
        monkeypatch,
        tmp_path,
        username="admin",
        project="58",
    )

    async def fake_resolve_catalog_request(*_args, **_kwargs):
        return (
            {"endpoint": "images/generations", "parameters": []},
            {},
            {
                "catalogId": "custom-catalog",
                "id": "custom-image",
                "providerId": "newapi",
                "apiModel": "custom-image",
                "referenceImageMax": 1,
            },
        )

    monkeypatch.setattr(
        freezone_routes,
        "_resolve_catalog_request",
        fake_resolve_catalog_request,
    )

    with pytest.raises(HTTPException) as exc_info:
        await freezone_routes.freezone_gen(
            project="proj_freezone",
            body=freezone_routes.FreezoneGenRequest(
                prompt="generate",
                model="custom-image",
                model_id="custom-image",
                reference_urls=["/static/ref-1.png", "/static/ref-2.png"],
            ),
            user={"username": "admin"},
        )

    assert exc_info.value.status_code == 400
    assert "at most 1 reference images" in str(exc_info.value.detail)


@pytest.mark.asyncio
async def test_freezone_gen_rejects_catalog_and_execution_model_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_freezone_project(monkeypatch, tmp_path, username="admin", project="58")

    async def fake_resolve_catalog_request(*_args, **_kwargs):
        return (
            {"endpoint": "images/generations", "parameters": []},
            {},
            {
                "catalogId": "cheap-catalog",
                "id": "cheap-image",
                "providerId": "newapi",
                "apiModel": "cheap-image",
                "gatewayModel": "cheap-image",
            },
        )

    monkeypatch.setattr(
        freezone_routes,
        "_resolve_catalog_request",
        fake_resolve_catalog_request,
    )

    with pytest.raises(HTTPException) as exc_info:
        await freezone_routes.freezone_gen(
            project="proj_freezone",
            body=freezone_routes.FreezoneGenRequest(
                prompt="generate",
                model_id="cheap-catalog",
                model="expensive-image",
            ),
            user={"username": "admin"},
        )

    assert exc_info.value.status_code == 400
    assert "does not match" in str(exc_info.value.detail)


@pytest.mark.asyncio
@pytest.mark.parametrize("variant_count", [1, 4])
async def test_freezone_gen_derives_execution_and_billing_model_from_catalog(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    variant_count: int,
) -> None:
    _patch_freezone_project(monkeypatch, tmp_path, username="admin", project="58")
    captured: dict[str, object] = {}

    async def fake_resolve_catalog_request(*_args, **_kwargs):
        return (
            {"endpoint": "images/generations", "parameters": []},
            {},
            {
                "catalogId": "catalog-image",
                "id": "catalog-image-legacy",
                "providerId": "newapi",
                "apiModel": "LingShan-G2",
                "gatewayModel": "LingShan-G2",
            },
        )

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured["payload"] = kwargs.get("payload") or {}
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_gen"),
            backend="celery",
            queue="node.node_a.default",
        )

    monkeypatch.setattr(
        freezone_routes,
        "_resolve_catalog_request",
        fake_resolve_catalog_request,
    )
    monkeypatch.setattr(
        freezone_routes,
        "get_task_backend",
        lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task),
    )

    result = await freezone_routes.freezone_gen(
        project="proj_freezone",
        body=freezone_routes.FreezoneGenRequest(
            prompt="generate",
            model_id="catalog-image",
            image_size="2K",
            quality="high",
            variant_count=variant_count,
        ),
        user={"username": "admin"},
    )

    assert result["ok"] is True
    payload = captured["payload"]
    assert payload["provider"] == "newapi"
    assert payload["model"] == "LingShan-G2"
    assert payload["model_id"] == "catalog-image"
    assert payload["catalog_id"] == "catalog-image"
    assert payload["billing"]["catalog_id"] == "catalog-image"
    assert payload["billing"]["pricing_model"] == "LingShan-G2"
    assert payload["billing"]["pricing_params"] == {
        "quality": "high",
        "size": "2K",
    }
    assert payload.get("variant_count", 1) == variant_count
    assert payload["billing"]["pricing_quantity"] == variant_count
    assert payload["billing"]["pricing_metrics"]["item_count"] == variant_count


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_reason", ["failure", "cancel"])
async def test_image_candidate_batch_stops_sibling_generations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stop_reason: str
) -> None:
    from novelvideo.task_backend.cancel import TaskCancelled
    from novelvideo.task_backend.runners import freezone as runner

    ctx = _project_ctx(tmp_path)
    all_started = asyncio.Event()
    started = set()
    stopped = set()

    async def leaf(**kwargs):
        candidate = kwargs["job_id"]
        started.add(candidate)
        if len(started) == 4:
            all_started.set()
        try:
            await all_started.wait()
            if stop_reason == "failure" and candidate == "batch":
                raise RuntimeError("candidate failed")
            await asyncio.Event().wait()
        finally:
            stopped.add(candidate)

    async def cancelled(**_kwargs):
        return stop_reason == "cancel" and all_started.is_set()

    monkeypatch.setattr("novelvideo.freezone.jobs.run_freezone_gen", leaf)
    monkeypatch.setattr("novelvideo.task_backend.cancel.is_cancel_requested", cancelled)
    monkeypatch.setattr(runner, "_update", lambda *_a, **_kw: None)
    error = RuntimeError if stop_reason == "failure" else TaskCancelled
    with pytest.raises(error):
        await asyncio.wait_for(
            runner._run_freezone_gen_async(
                {"__run_task_id": "batch-task", "payload": {
                    "job_id": "batch", "prompt": "a scene", "variant_count": 4,
                }},
                ctx,
            ),
            timeout=5,
        )
    assert len(started) == 4
    assert stopped == started


@pytest.mark.asyncio
async def test_freezone_edit_rejects_catalog_and_execution_model_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_freezone_project(monkeypatch, tmp_path, username="admin", project="58")

    async def fake_resolve_catalog_request(*_args, **_kwargs):
        return (
            {"endpoint": "images/generations", "parameters": []},
            {},
            {
                "catalogId": "cheap-catalog",
                "id": "cheap-image",
                "providerId": "newapi",
                "apiModel": "cheap-image",
                "gatewayModel": "cheap-image",
            },
        )

    monkeypatch.setattr(
        freezone_routes,
        "_resolve_catalog_request",
        fake_resolve_catalog_request,
    )

    with pytest.raises(HTTPException) as exc_info:
        await freezone_routes.freezone_edit(
            project="proj_freezone",
            body=freezone_routes.FreezoneEditRequest(
                prompt="edit",
                base_url="/static/base.png",
                model_id="cheap-catalog",
                model="expensive-image",
            ),
            user={"username": "admin"},
        )

    assert exc_info.value.status_code == 400
    assert "does not match" in str(exc_info.value.detail)


@pytest.mark.asyncio
@pytest.mark.parametrize("variant_count", [1, 4])
async def test_freezone_celery_runner_records_node_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    variant_count: int,
) -> None:
    from novelvideo.freezone.history import read_generation_history
    from novelvideo.task_backend.runners import freezone as freezone_runner

    ctx = _project_ctx(tmp_path)
    project_dir = ctx.output_dir
    output = project_dir / "freezone" / "_outputs" / "freezone_gen" / "job_123.png"
    _write_image(output)

    calls = []

    async def fake_run_freezone_gen(**kwargs):
        calls.append(kwargs)
        path = output.with_name(f"{kwargs['job_id']}.png")
        _write_image(path)
        return path

    class FakeTaskManager:
        def update_progress_for_project(self, *_args, **_kwargs):
            return None

    monkeypatch.setattr("novelvideo.freezone.jobs.run_freezone_gen", fake_run_freezone_gen)
    monkeypatch.setattr(freezone_runner, "get_task_manager", lambda: FakeTaskManager())

    result = await freezone_runner._run_freezone_gen_async(
        {
            "payload": {
                "job_id": "job_123",
                "project_dir": str(project_dir),
                "prompt": "generate",
                "variant_count": variant_count,
                "canvas_id": "canvas_a",
                "node_id": "node_gen",
            }
        },
        ctx,
    )

    history = read_generation_history(
        project_dir=project_dir,
        canvas_id="canvas_a",
        node_id="node_gen",
    )
    assert result["generation_history_record"]["node_id"] == "node_gen"
    assert history[-1]["task_type"] == "freezone_gen"
    assert history[-1]["task_key"] == "task:freezone_gen:project:proj_freezone:0:job_123"
    output_url = history[-1]["result"]["output_url"]
    assert output_url.startswith("/static/projects/proj_freezone/")
    assert output_url.split("?", 1)[0].endswith("/freezone/_outputs/freezone_gen/job_123.png")
    json.dumps(result)
    assert result["generation_history_record"]["result"] is not result
    assert len(calls) == variant_count
    assert len({call["job_id"] for call in calls}) == variant_count
    if variant_count > 1:
        assert len(set(result["output_urls"])) == variant_count
        assert result["output_urls"][0] == result["output_url"]
        assert history[-1]["result"]["output_urls"] == result["output_urls"]


@pytest.mark.asyncio
async def test_freezone_celery_text_runner_records_project_node_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novelvideo.freezone.history import read_generation_history
    from novelvideo.task_backend.runners import freezone as freezone_runner

    ctx = _project_ctx(tmp_path)
    project_dir = ctx.output_dir

    # 普通任务不传组织身份；组织任务才由分发层注入 egress_context。
    async def fake_translate_freezone_text(
        *,
        text: str,
        node_type: str,
    ):
        assert text == "你好"
        assert node_type == "text"
        return "hello", "zh", "en"

    class FakeTaskManager:
        def update_progress_for_project(self, *_args, **_kwargs):
            return None

    monkeypatch.setattr(
        "novelvideo.freezone.text_node.translate_freezone_text",
        fake_translate_freezone_text,
    )
    monkeypatch.setattr(freezone_runner, "get_task_manager", lambda: FakeTaskManager())

    result = await freezone_runner._run_freezone_text_translate_async(
        {
            "payload": {
                "job_id": "job_text",
                "project_dir": str(project_dir),
                "text": "你好",
                "node_type": "text",
                "canvas_id": "canvas_a",
                "node_id": "node_text",
            }
        },
        ctx,
    )

    history = read_generation_history(
        project_dir=project_dir,
        canvas_id="canvas_a",
        node_id="node_text",
    )
    assert result["generation_history_record"]["node_id"] == "node_text"
    assert history[-1]["task_type"] == "freezone_text_translate"
    assert history[-1]["task_key"] == (
        "task:freezone_text_translate:project:proj_freezone:0:job_text"
    )
    assert history[-1]["result"]["translated_text"] == "hello"


@pytest.mark.asyncio
async def test_freezone_celery_text_generate_runner_records_project_node_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novelvideo.freezone.history import read_generation_history
    from novelvideo.task_backend.runners import freezone as freezone_runner

    ctx = _project_ctx(tmp_path)
    project_dir = ctx.output_dir

    # 普通任务不传组织身份；组织任务才由分发层注入 egress_context。
    async def fake_generate_freezone_text(*, prompt: str):
        assert prompt == "写一段雨夜重逢"
        return "DC-freezone-text-writer-LLM", "雨夜里，他们在旧站台重逢。"

    class FakeTaskManager:
        def update_progress_for_project(self, *_args, **_kwargs):
            return None

    reservations: list[dict] = []

    class FakeUsageMeter:
        async def reserve_feature_start_credits(self, **kwargs):
            reservations.append(kwargs)
            return {"id": "reservation_actual_text"}

    monkeypatch.setattr(
        "novelvideo.freezone.text_node.generate_freezone_text",
        fake_generate_freezone_text,
    )
    monkeypatch.setattr(freezone_runner, "get_task_manager", lambda: FakeTaskManager())
    monkeypatch.setattr(freezone_runner, "get_usage_meter", lambda: FakeUsageMeter())

    result = await freezone_runner._run_freezone_text_generate_async(
        {
            "payload": {
                "job_id": "job_text_generate",
                "project_dir": str(project_dir),
                "prompt": "写一段雨夜重逢",
                "canvas_id": "canvas_a",
                "node_id": "node_text",
            },
            "billing_metadata": {
                "feature_key": "freezone.text_generate",
                "result_billing_version_ack": 2,
            },
            "__run_task_id": "task_text_generate",
        },
        ctx,
    )

    history = read_generation_history(
        project_dir=project_dir,
        canvas_id="canvas_a",
        node_id="node_text",
    )
    assert result["generated_text"] == "雨夜里，他们在旧站台重逢。"
    assert result["billing"] == {
        "operation": "text_generate",
        "billable_chars": 13,
        "pricing_quantity": 13,
        "quantity_source": "generated_text",
    }
    assert result["__feature_credit_reservation_id"] == "reservation_actual_text"
    assert reservations[0]["quantity"] == 13
    assert reservations[0]["params"]["pricing_metrics"]["billable_chars"] == 13
    assert history[-1]["task_type"] == "freezone_text_generate"
    assert history[-1]["model"] == "DC-freezone-text-writer-LLM"

    reservations.clear()
    legacy_result = await freezone_runner._run_freezone_text_generate_async(
        {
            "payload": {
                "job_id": "job_text_generate_legacy",
                "project_dir": str(project_dir),
                "prompt": "写一段雨夜重逢",
            },
            "billing_metadata": {
                "feature_key": "freezone.text_generate",
                "feature_credit_reservation_id": "legacy_reservation",
            },
            "__run_task_id": "task_text_generate_legacy",
        },
        ctx,
    )
    assert reservations == []
    assert "__feature_credit_reservation_id" not in legacy_result


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["insufficient", "missing_id", "publication", None])
async def test_text_result_billing_gates_publication(tmp_path, monkeypatch, failure):
    from novelvideo.freezone.history import read_generation_history
    from novelvideo.freezone.paths import outputs_dir
    from novelvideo.task_backend.runners import freezone as runner

    ctx = _project_ctx(tmp_path)
    out = outputs_dir(ctx.output_dir, "freezone_text_generate") / "paid_text.json"

    def history():
        return read_generation_history(
            project_dir=ctx.output_dir, canvas_id="canvas_a", node_id="node_text"
        )

    async def generate(*, prompt):
        return "text-model", "Generated paid text"

    reviews = []

    class Meter:
        async def reserve_feature_start_credits(self, **kwargs):
            assert not out.exists()
            assert history() == []
            assert kwargs["quantity"] > 0
            if failure == "insufficient":
                raise ValueError("insufficient credits")
            return {} if failure == "missing_id" else {"id": "text_reservation"}

        async def mark_feature_credit_settlement_for_review(
            self, reservation_id, **kwargs
        ):
            reviews.append(reservation_id)

    monkeypatch.setattr(
        "novelvideo.freezone.text_node.generate_freezone_text", generate
    )
    monkeypatch.setattr(runner, "_update", lambda *args, **kwargs: None)
    monkeypatch.setattr(runner, "get_usage_meter", lambda: Meter())
    if failure == "publication":

        def fail_history(**kwargs):
            raise OSError("history storage unavailable")

        monkeypatch.setattr(runner, "_append_node_history", fail_history)

    envelope = {
        "payload": {
            "job_id": "paid_text",
            "prompt": "Write text",
            "canvas_id": "canvas_a",
            "node_id": "node_text",
        },
        "billing_metadata": {
            "feature_key": "freezone.text_generate",
            "result_billing_version_ack": 2,
        },
        "__run_task_id": "paid_text_task",
    }
    if failure:
        expected = {
            "insufficient": (ValueError, "insufficient credits"),
            "missing_id": (RuntimeError, "reservation ID"),
            "publication": (OSError, "history storage unavailable"),
        }[failure]
        with pytest.raises(expected[0], match=expected[1]):
            await runner._run_freezone_text_generate_async(envelope, ctx)
        assert history() == []
        if failure == "publication":
            assert reviews == ["text_reservation"]
        else:
            assert not out.exists()
            assert reviews == []
    else:
        result = await runner._run_freezone_text_generate_async(envelope, ctx)
        assert json.loads(out.read_text())["generated_text"] == "Generated paid text"
        assert history()[-1]["result"]["generated_text"] == "Generated paid text"
        assert result["__feature_credit_reservation_id"] == "text_reservation"
        assert "__feature_credit_reservation_id" not in history()[-1]["result"]
        assert reviews == []


@pytest.mark.asyncio
async def test_freezone_image_to_3gs_task_includes_fixed_feature_billing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _project_ctx(tmp_path)
    source_path = ctx.output_dir / "source.png"
    _write_image(source_path)
    captured: dict[str, object] = {}

    async def fake_enqueue_project_task(*_args, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_3gs"),
            backend="celery",
            queue="node.world",
        )

    monkeypatch.setattr(
        freezone_routes,
        "get_task_backend",
        lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task),
    )

    await freezone_routes._start_or_enqueue_freezone_image_to_3gs(
        ctx=ctx,
        username="admin",
        project=ctx.project_id,
        project_dir=ctx.output_dir,
        job_id="job_3gs",
        scene_id="scene_1",
        source_path=source_path,
        source_kind="pano",
        params={},
    )

    assert captured["payload"]["billing"] == {
        "feature_key": "freezone.image_to_3gs",
        "operation": "pano",
    }


def test_freezone_image_to_3gs_runner_records_project_node_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novelvideo.freezone.history import read_generation_history
    from novelvideo.task_backend.runners import stage_asset as stage_asset_runner

    ctx = _project_ctx(tmp_path)
    project_dir = ctx.output_dir
    source = project_dir / "freezone" / "_uploads" / "plate.png"
    sog = project_dir / "freezone" / "_outputs" / "freezone_image_to_3gs" / "job_3gs" / "scene.sog"
    _write_image(source)
    sog.parent.mkdir(parents=True, exist_ok=True)
    sog.write_bytes(b"PK\x03\x04sog")

    def fake_run_single_face_sharp(*_args, **_kwargs):
        return {"ply_path": str(sog), "sog_path": str(sog)}

    progress_updates: list[dict] = []

    class FakeTaskManager:
        def update_progress_for_project(self, *_args, **kwargs):
            progress_updates.append(kwargs)
            return None

    monkeypatch.setattr(
        "novelvideo.stage_asset_tasks.run_single_face_sharp",
        fake_run_single_face_sharp,
    )
    monkeypatch.setattr(stage_asset_runner, "get_task_manager", lambda: FakeTaskManager())

    result = stage_asset_runner.run_freezone_image_to_3gs(
        {
            "scope": "job_3gs",
            "payload": {
                "job_id": "job_3gs",
                "project_dir": str(project_dir),
                "scene_id": "scene_a",
                "source_path": str(source),
                "source_kind": "master",
                "canvas_id": "canvas_a",
                "node_id": "node_3gs",
            },
        },
        ctx,
    )

    history = read_generation_history(
        project_dir=project_dir,
        canvas_id="canvas_a",
        node_id="node_3gs",
    )
    assert result["generation_history_record"]["node_id"] == "node_3gs"
    assert "result" not in result["generation_history_record"]
    json.dumps(result)
    assert "/scene.sog" in result["output_url"]
    assert "/scene.sog" in result["ply_url"]
    assert "/scene.sog" in result["splat_url"]
    assert "/scene.sog" in result["ply_path"]
    assert result["splat_format"] == "sog"
    assert not result["ply_url"].startswith(str(project_dir))
    assert not result["ply_path"].startswith(str(project_dir))
    assert "local_ply_path" not in result
    assert "artifact_dir" not in result
    assert history[-1]["task_type"] == "freezone_image_to_3gs"
    assert history[-1]["task_key"] == ("task:freezone_image_to_3gs:project:proj_freezone:0:job_3gs")
    assert "/scene.sog" in history[-1]["result"]["output_url"]
    assert "/scene.sog" in history[-1]["result"]["splat_url"]
    assert "/scene.sog" in history[-1]["result"]["ply_path"]
    assert history[-1]["result"]["splat_format"] == "sog"
    assert not history[-1]["result"]["splat_url"].startswith(str(project_dir))
    assert not history[-1]["result"]["ply_path"].startswith(str(project_dir))
    assert all(update.get("progress") < 1.0 for update in progress_updates)


@pytest.mark.asyncio
async def test_freezone_celery_image_jobs_preserve_canvas_node_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _project_ctx(tmp_path)
    project_dir = ctx.output_dir
    base = project_dir / "freezone" / "_uploads" / "base.png"
    _write_image(base)
    calls: list[dict] = []

    async def fake_enqueue_project_task(ctx_arg, **kwargs):
        calls.append({"ctx": ctx_arg, **kwargs})
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_123"),
            backend="celery",
            queue="node.node_a.default",
        )
    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))
    monkeypatch.setattr(freezone_routes, "_new_job_id", lambda: "job_123")

    gen = await freezone_routes._start_or_enqueue_freezone_gen_job(
        ctx=ctx,
        username="admin",
        project="demo",
        project_dir=project_dir,
        output_dir=str(project_dir),
        prompt="generate",
        aspect_ratio="1:1",
        image_size="2K",
        reference_urls=[],
        camera=None,
        style=None,
        provider="newapi",
        model="newapi_gpt_image2",
        quality=None,
        canvas_id="canvas_a",
        node_id="node_gen",
        catalog_id="01IMAGECATALOG",
    )
    edit = await freezone_routes._start_or_enqueue_freezone_edit_job(
        ctx=ctx,
        username="admin",
        project="demo",
        project_dir=project_dir,
        output_dir=str(project_dir),
        prompt="edit",
        base_url=f"/static/admin/demo/{base.relative_to(project_dir).as_posix()}",
        extra_reference_urls=[],
        aspect_ratio="original",
        image_size="2K",
        camera=None,
        style=None,
        provider="newapi",
        model="newapi_gpt_image2",
        quality=None,
        canvas_id="canvas_a",
        node_id="node_edit",
        catalog_id="01IMAGECATALOG",
        billing_feature_key="freezone.image_edit",
        billing_operation="edit",
    )

    assert gen["data"]["backend"] == "celery"
    assert edit["data"]["backend"] == "celery"
    assert calls[0]["payload"]["canvas_id"] == "canvas_a"
    assert calls[0]["payload"]["node_id"] == "node_gen"
    assert calls[0]["payload"]["billing"]["catalog_id"] == "01IMAGECATALOG"
    assert calls[1]["payload"]["canvas_id"] == "canvas_a"
    assert calls[1]["payload"]["node_id"] == "node_edit"
    assert calls[1]["payload"]["billing"]["catalog_id"] == "01IMAGECATALOG"


@pytest.mark.asyncio
async def test_freezone_text_job_preserves_canvas_node_context_in_celery_payload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _project_ctx(tmp_path)
    captured: dict = {}

    async def fake_resolve_freezone_project(*_args, **_kwargs):
        return ctx, "admin", "demo", ctx.output_dir, str(ctx.output_dir)

    async def fake_enqueue_freezone_background_job(**kwargs):
        captured.update(kwargs)
        return {"ok": True, "data": {"task_key": "task_key"}}
    monkeypatch.setattr(freezone_routes, "_resolve_freezone_project", fake_resolve_freezone_project)
    monkeypatch.setattr(
        freezone_routes,
        "_enqueue_freezone_background_job",
        fake_enqueue_freezone_background_job,
    )
    monkeypatch.setattr(freezone_routes, "_new_job_id", lambda: "job_text")

    await freezone_routes.freezone_text_translate(
        project="proj_freezone",
        body=freezone_routes.FreezoneTextTranslateRequest(
            text="你好",
            node_type="text",
            canvas_id="canvas_a",
            node_id="node_text",
        ),
        user={"username": "admin"},
    )

    assert captured["task_type"] == "freezone_text_translate"
    assert captured["payload"]["canvas_id"] == "canvas_a"
    assert captured["payload"]["node_id"] == "node_text"
    assert captured["payload"]["billing"] == {"billable_chars": 2}


@pytest.mark.asyncio
async def test_freezone_text_generate_job_defers_quantity_to_trusted_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _project_ctx(tmp_path)
    captured: dict = {}

    async def fake_resolve_freezone_project(*_args, **_kwargs):
        return ctx, "admin", "demo", ctx.output_dir, str(ctx.output_dir)

    async def fake_enqueue_freezone_background_job(**kwargs):
        captured.update(kwargs)
        return {"ok": True, "data": {"task_key": "task_key"}}

    monkeypatch.setattr(freezone_routes, "_resolve_freezone_project", fake_resolve_freezone_project)
    monkeypatch.setattr(
        freezone_routes,
        "_enqueue_freezone_background_job",
        fake_enqueue_freezone_background_job,
    )
    monkeypatch.setattr(freezone_routes, "_new_job_id", lambda: "job_text_generate")

    await freezone_routes.freezone_text_generate(
        project="proj_freezone",
        body=freezone_routes.FreezoneTextGenerateRequest(
            prompt=" 写一段\n雨夜故事 ",
            canvas_id="canvas_a",
            node_id="node_text",
        ),
        user={"username": "admin"},
    )

    assert captured["task_type"] == "freezone_text_generate"
    assert captured["payload"]["canvas_id"] == "canvas_a"
    assert captured["payload"]["node_id"] == "node_text"
    assert captured["payload"]["billing"] == {
        "operation": "text_generate",
        "quantity_source": "trusted_runner_result",
        "billable_chars": 7,
        "result_billing_version": 2,
    }


@pytest.mark.asyncio
async def test_freezone_story_script_job_uses_model_visible_chars_for_billing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _project_ctx(tmp_path)
    captured: dict = {}

    async def fake_resolve_freezone_project(*_args, **_kwargs):
        return ctx, "admin", "demo", ctx.output_dir, str(ctx.output_dir)

    async def fake_enqueue_freezone_background_job(**kwargs):
        captured.update(kwargs)
        return {"ok": True, "data": {"task_key": "task_key"}}

    monkeypatch.setattr(freezone_routes, "_resolve_freezone_project", fake_resolve_freezone_project)
    monkeypatch.setattr(
        freezone_routes,
        "_enqueue_freezone_background_job",
        fake_enqueue_freezone_background_job,
    )
    monkeypatch.setattr(freezone_routes, "_new_job_id", lambda: "job_story")

    await freezone_routes.freezone_story_script_generate(
        project="proj_freezone",
        body=freezone_routes.FreezoneStoryScriptGenerateRequest(
            source_text="第一幕 雨夜",
            prompt="节奏 要快",
            canvas_id="canvas_a",
            node_id="node_script",
        ),
        user={"username": "admin"},
    )

    assert captured["task_type"] == "freezone_story_script"
    assert captured["payload"]["billing"] == {"billable_chars": 9}


@pytest.mark.asyncio
async def test_sketch_from_context_uses_beat_db_and_routes_to_gen_without_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _project_ctx(tmp_path)
    captured: dict = {}

    async def fake_resolve_freezone_project(*_args, **_kwargs):
        return ctx, "admin", "demo", ctx.output_dir, str(ctx.output_dir)

    async def fake_make_sqlite_store_for_context(_ctx):
        return _FakeContextBeatStore()

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        captured["payload"] = kwargs.get("payload") or {}
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_sketch"),
            backend="celery",
            queue="node.node_a.default",
        )

    monkeypatch.setattr(freezone_routes, "_resolve_freezone_project", fake_resolve_freezone_project)
    monkeypatch.setattr(
        freezone_routes, "make_sqlite_store_for_context", fake_make_sqlite_store_for_context
    )
    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))

    result = await freezone_routes.freezone_sketch_from_context(
        project="proj_freezone",
        body=freezone_routes.FreezoneSketchFromContextRequest(
            episode=1,
            beat=8,
            source_kind="beat",
            canvas_id="canvas_a",
            node_id="node_ctx",
        ),
        user={"username": "admin"},
    )

    assert result["data"]["task_type"] == "sketch_generation"
    assert captured["episode"] == 1
    assert captured["payload"]["config"]["direct_sketch_beats"] is True
    assert captured["payload"]["config"]["beat_numbers"] == [8]
    assert captured["payload"]["canvas_id"] == "canvas_a"
    assert captured["payload"]["node_id"] == "node_ctx"


@pytest.mark.asyncio
async def test_frame_from_context_uses_sketch_as_base_and_optional_background_ref(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _project_ctx(tmp_path)
    captured: dict = {}

    async def fake_resolve_freezone_project(*_args, **_kwargs):
        return ctx, "admin", "demo", ctx.output_dir, str(ctx.output_dir)

    async def fake_make_sqlite_store_for_context(_ctx):
        return _FakeContextBeatStore()

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        captured["payload"] = kwargs.get("payload") or {}
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_frame"),
            backend="celery",
            queue="node.node_a.default",
        )

    monkeypatch.setattr(freezone_routes, "_resolve_freezone_project", fake_resolve_freezone_project)
    monkeypatch.setattr(
        freezone_routes, "make_sqlite_store_for_context", fake_make_sqlite_store_for_context
    )
    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))
    _write_image(ctx.output_dir / "freezone" / "sketch.png")
    _write_image(ctx.output_dir / "freezone" / "bg.png")

    result = await freezone_routes.freezone_frame_from_context(
        project="proj_freezone",
        body=freezone_routes.FreezoneFrameFromContextRequest(
            episode=1,
            beat=8,
            sketch_url="/api/v1/projects/proj_freezone/media/freezone/sketch.png",
            background_url="/api/v1/projects/proj_freezone/media/freezone/bg.png",
            canvas_id="canvas_a",
            node_id="node_frame",
        ),
        user={"username": "admin"},
    )

    assert result["data"]["task_type"] == "mainline_frame_from_context"
    assert captured["episode"] == 1
    assert captured["beat_num"] == 8
    assert captured["payload"]["config"]["canvas_sketch_paths"]["8"].endswith(
        "/freezone/sketch.png"
    )
    assert captured["payload"]["config"]["canvas_scene_refs"][0]["image_path"].endswith(
        "/freezone/bg.png"
    )
    assert captured["payload"]["canvas_id"] == "canvas_a"
    assert captured["payload"]["node_id"] == "node_frame"


@pytest.mark.asyncio
async def test_frame_from_context_infers_landscape_from_sketch_and_medium_quality_default(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _project_ctx(tmp_path)
    captured: dict = {}

    async def fake_resolve_freezone_project(*_args, **_kwargs):
        return ctx, "admin", "demo", ctx.output_dir, str(ctx.output_dir)

    async def fake_make_sqlite_store_for_context(_ctx):
        return _FakeContextBeatStore()

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        captured["payload"] = kwargs.get("payload") or {}
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_frame_16_9"),
            backend="celery",
            queue="node.node_a.default",
        )

    monkeypatch.setattr(freezone_routes, "_resolve_freezone_project", fake_resolve_freezone_project)
    monkeypatch.setattr(
        freezone_routes, "make_sqlite_store_for_context", fake_make_sqlite_store_for_context
    )
    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))
    _write_image(ctx.output_dir / "freezone" / "sketch.png", size=(1600, 900))

    await freezone_routes.freezone_frame_from_context(
        project="proj_freezone",
        body=freezone_routes.FreezoneFrameFromContextRequest(
            episode=1,
            beat=8,
            aspect_ratio="2:3",
            sketch_url="/api/v1/projects/proj_freezone/media/freezone/sketch.png",
        ),
        user={"username": "admin"},
    )

    assert captured["payload"]["mode_key"] == "1x1_16-9"
    assert captured["payload"]["config"]["mode_key"] == "1x1_16-9"
    assert captured["payload"]["config"]["aspect_ratio"] == "16:9"
    assert captured["payload"]["config"]["image_quality"] == "medium"


@pytest.mark.asyncio
async def test_scene_360_endpoint_caps_mainline_image_size_to_2k(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _project_ctx(tmp_path)
    captured: dict = {}

    async def fake_resolve_freezone_project(*_args, **_kwargs):
        return ctx, "admin", "demo", ctx.output_dir, str(ctx.output_dir)

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        captured["payload"] = kwargs.get("payload") or {}
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_scene_360"),
            backend="celery",
            queue=f"node.node_a.{kwargs['queue_kind']}",
        )

    monkeypatch.setattr(freezone_routes, "_resolve_freezone_project", fake_resolve_freezone_project)
    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))
    _write_image(ctx.output_dir / "assets" / "scenes" / "小区" / "master.png")

    result = await freezone_routes.freezone_scene_360(
        project="proj_freezone",
        body=freezone_routes.FreezoneScene360Request(
            reference_url="/api/v1/projects/proj_freezone/media/assets/scenes/小区/master.png",
            image_size="4K",
            canvas_id="canvas_a",
            node_id="node_scene_360",
            quality="low",
        ),
        user={"username": "admin"},
    )

    assert result["data"]["task_type"] == "stage_asset"
    assert captured["payload"]["scene_name"] == "小区"
    assert captured["payload"]["params"]["image_size"] == "2K"
    assert captured["payload"]["params"]["quality"] == "low"
    assert captured["payload"]["params"]["update_manifest"] is False
    assert captured["payload"]["params"]["artifact_dir"]
    assert captured["payload"]["billing"]["feature_key"] == "freezone.image_panorama"
    assert captured["payload"]["billing"]["size"] == "2K"
    assert captured["payload"]["billing"]["quality"] == "low"
    assert captured["payload"]["billing"]["pricing_kind"] == "image"


@pytest.mark.asyncio
async def test_scene_360_endpoint_keeps_image_size_below_the_cap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """低于 2K 的档位必须原样透传，并带上目录身份一起计费。

    画布面板按媒体模型目录里那一档报价 —— 目录只给 1K 的模型如果在这里被抬到
    2K，报价与执行、计费口径就全对不上。
    """
    ctx = _project_ctx(tmp_path)
    captured: dict = {}

    async def fake_resolve_freezone_project(*_args, **_kwargs):
        return ctx, "admin", "demo", ctx.output_dir, str(ctx.output_dir)

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        captured["payload"] = kwargs.get("payload") or {}
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_scene_360"),
            backend="celery",
            queue=f"node.node_a.{kwargs['queue_kind']}",
        )

    async def fake_resolve_catalog_request(*_args, **_kwargs):
        return (
            {},
            {},
            {
                "catalogId": "cat-77",
                "providerId": "newapi",
                "apiModel": "google/gemini-2.5-flash-image-preview",
            },
        )

    monkeypatch.setattr(freezone_routes, "_resolve_freezone_project", fake_resolve_freezone_project)
    monkeypatch.setattr(
        freezone_routes,
        "_resolve_catalog_request",
        fake_resolve_catalog_request,
    )
    monkeypatch.setattr(
        freezone_routes,
        "get_task_backend",
        lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task),
    )
    _write_image(ctx.output_dir / "assets" / "scenes" / "小区" / "master.png")

    await freezone_routes.freezone_scene_360(
        project="proj_freezone",
        body=freezone_routes.FreezoneScene360Request(
            reference_url="/api/v1/projects/proj_freezone/media/assets/scenes/小区/master.png",
            image_size="1k",
            canvas_id="canvas_a",
            node_id="node_scene_360",
            quality="low",
            model="google/gemini-2.5-flash-image-preview",
            catalog_id="cat-77",
        ),
        user={"username": "admin"},
    )

    assert captured["payload"]["params"]["image_size"] == "1K"
    assert captured["payload"]["billing"]["size"] == "1K"
    assert captured["payload"]["billing"]["catalog_id"] == "cat-77"
    assert captured["payload"]["billing"]["pricing_model"] == "google/gemini-2.5-flash-image-preview"


@pytest.mark.parametrize(
    ("requested", "expected"),
    [
        ("512", "512"),
        ("1K", "1K"),
        ("1k", "1K"),
        ("2k", "2K"),
        ("4k", "2K"),
        ("invalid", "2K"),
    ],
)
def test_scene_360_image_size_is_case_insensitive_and_capped(
    requested: str,
    expected: str,
) -> None:
    assert freezone_routes._cap_mainline_scene_360_image_size(requested) == expected


def _fake_media_model_catalog(entries: list[dict[str, object]]):
    """权威（EE）图片目录的替身：非空列表 = 目录里只认这几条。"""

    async def fake_catalog(media_type: str) -> list[dict[str, object]]:
        assert media_type == "image"
        return entries

    return fake_catalog


def _patch_scene_360_enqueue(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    captured: dict,
) -> ProjectContext:
    ctx = _project_ctx(tmp_path)

    async def fake_resolve_freezone_project(*_args, **_kwargs):
        return ctx, "admin", "demo", ctx.output_dir, str(ctx.output_dir)

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        captured["payload"] = kwargs.get("payload") or {}
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_scene_360"),
            backend="celery",
            queue=f"node.node_a.{kwargs['queue_kind']}",
        )

    monkeypatch.setattr(freezone_routes, "_resolve_freezone_project", fake_resolve_freezone_project)
    monkeypatch.setattr(
        freezone_routes,
        "get_task_backend",
        lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task),
    )
    _write_image(ctx.output_dir / "assets" / "scenes" / "小区" / "master.png")
    return ctx


@pytest.mark.asyncio
async def test_scene_360_takes_model_and_billing_identity_from_the_catalog(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """身份以目录条目为准，不采信 body。

    body 里的 catalog_id 直接决定按哪条目录规则扣费 —— 采信它就等于允许客户端
    报一个便宜的 catalog_id、配一个贵的 model。
    """
    captured: dict = {}
    _patch_scene_360_enqueue(monkeypatch, tmp_path, captured)

    async def fake_resolve_catalog_request(*_args, **_kwargs):
        return (
            {},
            {},
            {
                "catalogId": "cat-real",
                "id": "cat-real",
                "providerId": "newapi",
                "apiModel": "real-pano-model",
                "gatewayModel": "real-pano-model",
            },
        )

    monkeypatch.setattr(
        freezone_routes, "_resolve_catalog_request", fake_resolve_catalog_request
    )

    await freezone_routes.freezone_scene_360(
        project="proj_freezone",
        body=freezone_routes.FreezoneScene360Request(
            reference_url="/api/v1/projects/proj_freezone/media/assets/scenes/小区/master.png",
            model="real-pano-model",
            catalog_id="cat-cheap",
        ),
        user={"username": "admin"},
    )

    assert captured["payload"]["params"]["model"] == "real-pano-model"
    assert captured["payload"]["scene_360_model_authority"] == {
        "kind": "catalog",
        "catalog_id": "cat-real",
        "provider": "newapi",
        "model": "real-pano-model",
    }
    assert captured["payload"]["billing"]["catalog_id"] == "cat-real"
    assert captured["payload"]["billing"]["pricing_model"] == "real-pano-model"


@pytest.mark.asyncio
async def test_scene_360_rejects_client_model_without_catalog_authority_before_enqueue(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict = {}
    _patch_scene_360_enqueue(monkeypatch, tmp_path, captured)

    async def fake_resolve_catalog_request(*_args, **_kwargs):
        return {}, {}, None

    monkeypatch.setattr(
        freezone_routes, "_resolve_catalog_request", fake_resolve_catalog_request
    )

    with pytest.raises(HTTPException) as exc_info:
        await freezone_routes.freezone_scene_360(
            project="proj_freezone",
            body=freezone_routes.FreezoneScene360Request(
                reference_url=(
                    "/api/v1/projects/proj_freezone/media/assets/scenes/小区/master.png"
                ),
                model="attacker-controlled-model",
                catalog_id="forged-catalog",
            ),
            user={"username": "admin"},
        )

    assert exc_info.value.status_code == 400
    assert "scene 360 image model" in str(exc_info.value.detail)
    assert not captured


@pytest.mark.asyncio
async def test_scene_360_rejects_a_model_the_catalog_does_not_have(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """目录权威时非目录模型必须被拦掉，而不是拿默认模型偷偷跑掉。"""
    captured: dict = {}
    _patch_scene_360_enqueue(monkeypatch, tmp_path, captured)
    monkeypatch.setattr(
        freezone_routes,
        "_ee_media_model_catalog",
        _fake_media_model_catalog([{"catalogId": "cat-real", "apiModel": "real-pano-model"}]),
    )

    with pytest.raises(HTTPException) as exc_info:
        await freezone_routes.freezone_scene_360(
            project="proj_freezone",
            body=freezone_routes.FreezoneScene360Request(
                reference_url=(
                    "/api/v1/projects/proj_freezone/media/assets/scenes/小区/master.png"
                ),
                model="not-in-catalog",
            ),
            user={"username": "admin"},
        )

    assert exc_info.value.status_code == 409
    assert not captured


@pytest.mark.asyncio
async def test_template_edit_takes_provider_model_and_identity_from_the_catalog(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """宫格动作与 /freezone/edit 共用同一条执行链，provider 也要跟着目录走。

    只发裸 model 的话网关按默认 provider 路由，目录里配的 openrouter 模型会被
    送错家。
    """
    username = "admin"
    project = "59"
    project_dir, _output_dir = _patch_freezone_project(
        monkeypatch, tmp_path, username=username, project=project
    )
    source = project_dir / "freezone" / "_uploads" / "portrait.png"
    _write_image(source, size=(1080, 1920))

    async def fake_resolve_catalog_request(*_args, **_kwargs):
        return (
            {},
            {},
            {
                "catalogId": "cat-grid",
                "id": "cat-grid",
                "providerId": "openrouter",
                "apiModel": "google/gemini-2.5-flash-image-preview",
                "gatewayModel": "google/gemini-2.5-flash-image-preview",
            },
        )

    monkeypatch.setattr(
        freezone_routes, "_resolve_catalog_request", fake_resolve_catalog_request
    )
    captured: dict[str, object] = {}
    _patch_celery_edit_enqueue(monkeypatch, captured)

    result = await freezone_routes.freezone_template_edit(
        project=project,
        body=freezone_routes.FreezoneTemplateEditRequest(
            source_url="/static/admin/59/freezone/_uploads/portrait.png",
            mode="multi_camera_nine_grid",
            model="google/gemini-2.5-flash-image-preview",
            catalog_id="cat-cheap",
        ),
        user={"username": username},
    )

    assert result["ok"] is True
    assert captured["provider"] == "openrouter"
    assert captured["model"] == "google/gemini-2.5-flash-image-preview"
    assert captured["catalog_id"] == "cat-grid"
    assert captured["billing"]["catalog_id"] == "cat-grid"


@pytest.mark.asyncio
async def test_template_edit_rejects_a_model_the_catalog_does_not_have(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    username = "admin"
    project = "59"
    project_dir, _output_dir = _patch_freezone_project(
        monkeypatch, tmp_path, username=username, project=project
    )
    _write_image(project_dir / "freezone" / "_uploads" / "portrait.png", size=(1080, 1920))
    monkeypatch.setattr(
        freezone_routes,
        "_ee_media_model_catalog",
        _fake_media_model_catalog([{"catalogId": "cat-grid", "apiModel": "grid-model"}]),
    )
    captured: dict[str, object] = {}
    _patch_celery_edit_enqueue(monkeypatch, captured)

    with pytest.raises(HTTPException) as exc_info:
        await freezone_routes.freezone_template_edit(
            project=project,
            body=freezone_routes.FreezoneTemplateEditRequest(
                source_url="/static/admin/59/freezone/_uploads/portrait.png",
                mode="multi_camera_nine_grid",
                model="not-in-catalog",
            ),
            user={"username": username},
        )

    assert exc_info.value.status_code == 409
    assert not captured


@pytest.mark.asyncio
async def test_freezone_edit_forwards_catalog_model_params_into_task_payload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """带参考图的图编辑走 /freezone/edit，目录动态参数必须一路到任务负载。

    schema 要和取值一起下发 —— runner 只有拿到 requestPath 才知道把参数写进网关
    请求体的哪个位置，只带值等于没生效。
    """
    username = "admin"
    project = "58"
    project_dir, _output_dir = _patch_freezone_project(
        monkeypatch, tmp_path, username=username, project=project
    )
    source = project_dir / "freezone" / "_uploads" / "base.png"
    _write_image(source, size=(1024, 1024))

    schema = {
        "endpoint": "images/edits",
        "parameters": [
            {"key": "quality", "requestPath": "quality", "modes": ["image_to_image"]},
        ],
    }

    async def fake_resolve_catalog_request(*_args, **_kwargs):
        return (
            schema,
            {"quality": "high"},
            {
                "catalogId": "cat-edit",
                "id": "cat-edit",
                "providerId": "newapi",
                "apiModel": "custom-edit",
                "gatewayModel": "custom-edit",
            },
        )

    monkeypatch.setattr(
        freezone_routes,
        "_resolve_catalog_request",
        fake_resolve_catalog_request,
    )
    captured: dict[str, object] = {}
    _patch_celery_edit_enqueue(monkeypatch, captured)

    result = await freezone_routes.freezone_edit(
        project=project,
        body=freezone_routes.FreezoneEditRequest(
            prompt="换成夜景",
            base_url="/static/admin/58/freezone/_uploads/base.png",
            model="custom-edit",
            model_id="cat-edit",
            gen_mode="image_to_image",
            model_params={"quality": "high"},
        ),
        user={"username": username},
    )

    assert result["ok"] is True
    assert captured["model_params"] == {"quality": "high"}
    assert captured["request_schema"] == schema
    assert captured["catalog_id"] == "cat-edit"


@pytest.mark.asyncio
async def test_run_freezone_edit_writes_model_params_into_gateway_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """runner 侧同 run_freezone_gen 一个口径：参数与 schema 都要落到网关 config。"""
    from novelvideo import config as novelvideo_config
    from novelvideo.freezone import jobs as freezone_jobs
    from novelvideo.generators import nanobanana_grid

    base = tmp_path / "base.png"
    _write_image(base, size=(64, 64))
    captured: dict[str, object] = {}

    monkeypatch.setattr(
        novelvideo_config,
        "get_grid_generation_config",
        lambda **_kwargs: {"provider": "newapi", "model": "custom-edit"},
    )

    async def fake_generate_reference_edit_image(**kwargs):
        captured.update(kwargs)
        Path(kwargs["output_path"]).parent.mkdir(parents=True, exist_ok=True)
        Path(kwargs["output_path"]).write_bytes(b"")
        return kwargs["output_path"]

    monkeypatch.setattr(
        nanobanana_grid,
        "generate_reference_edit_image",
        fake_generate_reference_edit_image,
    )

    schema = {"endpoint": "images/edits", "parameters": [{"key": "quality"}]}
    await freezone_jobs.run_freezone_edit(
        project_dir=tmp_path,
        job_id="job_edit",
        prompt="换成夜景",
        base_path=str(base),
        model_params={"quality": "high"},
        request_schema=schema,
    )

    assert captured["config"]["newapi_model_params"] == {"quality": "high"}
    assert captured["config"]["newapi_request_schema"] == schema


def _skill_beat_input() -> dict:
    return {
        "role": "beat_context",
        "node_id": "beat_1_8",
        "node_type": "beatContextNode",
        "beat_context": {
            "episode": 1,
            "beat": 8,
            "scene_id": "兰州拉面馆",
            "detected_identities": ["面馆男青年"],
        },
    }


def _standalone_skill_beat_input() -> dict:
    return {
        "role": "beat_context",
        "node_id": "standalone_beat_context",
        "node_type": "beatContextNode",
        "beat_context": {
            "schema": "beat_context.v1",
            "source": "standalone",
            "title": "自定义 Beat 上下文",
            "visual_description": "雨夜里，{{Kris}}站在便利店门口回头，手里握着[[雨伞]]。",
            "narration_segment": "她终于意识到自己被跟踪了。",
            "scene_id": "便利店门口",
            "detected_identities": ["Kris"],
            "detected_props": ["雨伞"],
            "sketch_colors": {"Kris": "#FF00FF"},
            "prop_marker_colors": {"雨伞": "#B71C1C"},
        },
    }


def test_standalone_beat_context_normalizes_plain_identity_to_mainline_prompt_shape() -> None:
    beat_context = {
        "source": "standalone",
        "visual_description": "{{Kris}}拿着[[雨伞]]。",
        "detected_identities": ["Kris"],
        "sketch_colors": {"Kris": "#FF00FF"},
    }

    prompt_beat = freezone_routes._skill_beat_context_as_prompt_beat(
        SkillRunRequest(
            resolved_inputs=[
                {
                    "role": "beat_context",
                    "node_id": "standalone",
                    "node_type": "beatContextNode",
                    "beat_context": beat_context,
                }
            ]
        ).resolved_inputs[0]
    )
    character_map = freezone_routes._standalone_beat_context_character_map(
        beat_context
    )

    assert prompt_beat["visual_description"] == "{{Kris_Kris}}拿着[[雨伞]]。"
    assert prompt_beat["detected_identities"] == ["Kris_Kris"]
    assert character_map == {
        "Kris": {
            "base_prompt": "Kris",
            "reference_mode": "prompt_only",
            "sketch_color": "#FF00FF",
            "identity_appearances": {"Kris": "Kris"},
            "identity_sketch_colors": {"Kris": "#FF00FF"},
        }
    }


def test_standalone_beat_context_character_map_uses_mainline_identity_suffix_shape() -> None:
    character_map = freezone_routes._standalone_beat_context_character_map(
        {
            "detected_identities": ["陆辰_青年时期"],
            "sketch_colors": {"陆辰_青年时期": "#00FFFF"},
        }
    )

    assert character_map == {
        "陆辰": {
            "base_prompt": "陆辰",
            "reference_mode": "prompt_only",
            "sketch_color": "#00FFFF",
            "identity_appearances": {"青年时期": "陆辰_青年时期"},
            "identity_sketch_colors": {"青年时期": "#00FFFF"},
        }
    }


def _skill_image_input(
    role: str,
    *,
    node_id: str | None = None,
    node_type: str = "imageGenNode",
    image_url: str = "/api/v1/projects/proj_freezone/media/freezone/sketch.png",
    slot_kind: str | None = None,
    origin_skill_id: str | None = None,
) -> dict:
    data = {
        "role": role,
        "node_id": node_id or f"{role}_node",
        "node_type": node_type,
        "image_url": image_url,
    }
    if slot_kind:
        data["slot_target"] = {"kind": slot_kind, "episode": 1, "beat": 8}
    if origin_skill_id:
        data["candidate_origin"] = {
            "skill_id": origin_skill_id,
            "skill_node_id": f"{role}_skill_node",
        }
    return data


def _required_contract_input_for_spec(role: str) -> dict:
    if role == "beat_context":
        return _standalone_skill_beat_input()
    if role == "background":
        return _skill_image_input(
            "background",
            image_url="/api/v1/projects/proj_freezone/media/freezone/background.png",
            slot_kind="selected_background",
        )
    if role == "director_combined":
        return _skill_image_input(
            "director_combined",
            node_type="exportImageNode",
            image_url="/api/v1/projects/proj_freezone/media/freezone/director.png",
            slot_kind="director_combined",
        )
    if role == "sketch":
        return _skill_image_input(
            "sketch",
            image_url="/api/v1/projects/proj_freezone/media/freezone/sketch.png",
            slot_kind="sketch",
        )
    if role == "source_image":
        return _skill_image_input(
            "source_image",
            image_url="/api/v1/projects/proj_freezone/media/freezone/source.png",
            slot_kind="selected_background",
        )
    if role == "frame":
        return _skill_image_input(
            "frame",
            image_url="/api/v1/projects/proj_freezone/media/freezone/frame.png",
            slot_kind="frame",
        )
    raise AssertionError(f"unhandled required skill input role: {role}")


def test_skill_contract_accepts_standalone_beat_context_for_every_beat_context_skill(
    tmp_path: Path,
) -> None:
    ctx = _project_ctx(tmp_path)
    beat_context_skills = [
        skill
        for skill in list_skills()
        if skill.provider in {"freezone_mainline", "agent"}
        and any(spec.role == "beat_context" for spec in skill.inputs)
    ]

    assert {skill.id for skill in beat_context_skills} == {
        "freezone.sketch_from_context",
        "freezone.sketch_from_director_combined",
        "freezone.frame_from_context",
        "freezone.set_selected_background",
        "freezone.set_director_combined",
        "agent.review_frame",
    }

    for skill in beat_context_skills:
        resolved_inputs = [
            _required_contract_input_for_spec(spec.role)
            for spec in skill.inputs
            if spec.required
        ]

        grouped = freezone_routes._group_and_validate_skill_inputs(
            skill,
            SkillRunRequest(resolved_inputs=resolved_inputs).resolved_inputs,
            project="proj_freezone",
            ctx=ctx,
            username="admin",
            project_name="demo",
        )
        output = freezone_routes._skill_output_metadata(
            skill,
            grouped,
            auto_commit=False,
        )

        assert grouped["beat_context"][0].beat_context["source"] == "standalone"
        assert output["slot_target"] is None
        assert output["auto_commit"] is False


def _read_canvas_events(project_dir: Path, canvas_id: str) -> list[dict]:
    path = project_dir / "freezone" / "_canvas_events" / f"{canvas_id}.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def test_standalone_unified_sketch_prompt_keeps_missing_beat_number_null(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict = {}

    class FakePromptBuilder:
        def __init__(self, ctx):
            self.ctx = ctx

        def build(self) -> str:
            return "unified prompt"

    def fake_create_prompt_context(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace()

    import novelvideo.generators.prompt_builder as prompt_builder

    monkeypatch.setattr(prompt_builder, "UnifiedPromptBuilder", FakePromptBuilder)
    monkeypatch.setattr(prompt_builder, "create_prompt_context", fake_create_prompt_context)

    result = freezone_routes._standalone_beat_context_unified_sketch_prompt(
        input_item=SkillRunRequest(resolved_inputs=[_standalone_skill_beat_input()]).resolved_inputs[
            0
        ],
        project_dir=tmp_path,
        reference_path=str(tmp_path / "combined.png"),
        reference_role="director_combined",
        aspect_ratio="16:9",
    )

    assert result == "unified prompt"
    assert captured["beats"][0]["episode_number"] is None
    assert captured["beats"][0]["beat_number"] is None


def test_skill_run_output_accepts_graph_patch_contract_stub() -> None:
    output = SkillRunOutput(
        role="planned_canvas_patch",
        media_type="graph_patch",
        node_type="graphPatchNode",
        pushable=False,
        graph_patch={
            "schema_version": "graph_patch.v1",
            "operations": [
                {
                    "op": "add_node",
                    "node": {"id": "skill_generated", "type": "skillNode"},
                },
                {
                    "op": "add_edge",
                    "edge": {"id": "edge_1", "source": "a", "target": "b"},
                },
            ],
            "requires_apply": True,
        },
    )

    assert isinstance(output.graph_patch, CanvasGraphPatch)
    assert output.graph_patch.schema_version == "graph_patch.v1"
    assert output.graph_patch.requires_apply is True
    assert [op.op for op in output.graph_patch.operations] == ["add_node", "add_edge"]


def test_skill_registry_returns_skills_with_providers_and_typed_contracts() -> None:
    skills = list_skills()
    by_id = {skill.id: skill for skill in skills}

    assert set(by_id) == {
        "freezone.sketch_from_context",
        "freezone.sketch_from_director_combined",
        "freezone.frame_from_context",
        "freezone.set_selected_background",
        "freezone.set_director_combined",
        "freezone.scene_360",
        "agent.review_frame",
        "workflow.plan_beat_graph",
    }
    assert by_id["freezone.sketch_from_context"].provider == "freezone_mainline"
    assert by_id["freezone.sketch_from_director_combined"].provider == "freezone_mainline"
    assert by_id["freezone.frame_from_context"].provider == "freezone_mainline"
    assert by_id["freezone.set_selected_background"].provider == "freezone_mainline"
    assert by_id["freezone.set_director_combined"].provider == "freezone_mainline"
    assert by_id["freezone.scene_360"].provider == "freezone_mainline"
    assert by_id["agent.review_frame"].provider == "agent"
    assert by_id["workflow.plan_beat_graph"].provider == "workflow"
    assert all(skill.schema_version == SKILL_SCHEMA_VERSION for skill in skills)
    assert all(
        input_spec.schema_version == SKILL_SCHEMA_VERSION
        for skill in skills
        for input_spec in skill.inputs
    )
    assert all(
        output.schema_version == SKILL_SCHEMA_VERSION
        for skill in skills
        for output in skill.outputs
    )
    assert all(
        "uploadNode" in input_spec.accepts.node_types
        for skill in skills
        for input_spec in skill.inputs
        if "image_url" in input_spec.accepts.has_field
    )
    assert by_id["freezone.sketch_from_context"].capabilities.can_read_project_state is True
    assert by_id["freezone.sketch_from_context"].capabilities.can_propose_canvas_patch is False
    assert by_id["agent.review_frame"].capabilities.can_propose_canvas_patch is False
    assert by_id["agent.review_frame"].capabilities.can_apply_canvas_patch is False
    assert by_id["workflow.plan_beat_graph"].capabilities.can_propose_canvas_patch is True
    assert by_id["workflow.plan_beat_graph"].capabilities.can_apply_canvas_patch is False

    sketch = get_skill("freezone.sketch_from_context")
    assert sketch.parameters["aspect_ratio"]["default"] == "2:3"
    assert sketch.parameters["aspect_ratio"]["options"] == ["2:3", "16:9"]
    sketch_inputs = {item.role: item for item in sketch.inputs}
    assert list(sketch_inputs) == ["beat_context", "background"]
    assert sketch_inputs["beat_context"].required is True
    assert sketch_inputs["beat_context"].cardinality == "single"
    assert sketch_inputs["beat_context"].accepts.node_types == ["beatContextNode"]
    assert sketch_inputs["background"].required is True
    assert sketch_inputs["background"].cardinality == "single"
    assert set(sketch_inputs["background"].accepts.canonical_slot_kinds) >= {
        "selected_background",
        "background_candidate",
    }

    director_sketch = get_skill("freezone.sketch_from_director_combined")
    assert director_sketch.parameters["aspect_ratio"]["default"] == "2:3"
    assert director_sketch.parameters["aspect_ratio"]["options"] == ["2:3", "16:9"]
    director_inputs = {item.role: item for item in director_sketch.inputs}
    assert list(director_inputs) == ["beat_context", "director_combined"]
    assert director_inputs["beat_context"].required is True
    assert director_inputs["director_combined"].required is True
    assert director_inputs["director_combined"].cardinality == "single"
    assert "exportImageNode" in director_inputs["director_combined"].accepts.node_types
    assert director_inputs["director_combined"].accepts.canonical_slot_kinds == [
        "director_combined"
    ]
    assert "freezone.director_combined" in (
        director_inputs["director_combined"].accepts.candidate_origin_skill_ids
    )
    assert sketch.outputs[0].role == "current_sketch_candidate"
    assert sketch.outputs[0].media_type == "image"
    assert sketch.outputs[0].node_type == "imageGenNode"
    assert sketch.outputs[0].pushable is True

    frame = get_skill("freezone.frame_from_context")
    assert "aspect_ratio" not in frame.parameters
    assert frame.parameters["quality"]["default"] == "medium"
    assert frame.parameters["background_reference_mode"]["type"] == "enum"
    assert frame.parameters["background_reference_mode"]["default"] == "material_only"
    assert frame.parameters["background_reference_mode"]["options"] == [
        "material_only",
        "scene_anchor",
    ]
    frame_inputs = {item.role: item for item in frame.inputs}
    assert list(frame_inputs) == ["beat_context", "sketch", "background", "identity", "prop"]
    assert frame_inputs["beat_context"].required is True
    assert frame_inputs["beat_context"].cardinality == "single"
    assert frame_inputs["sketch"].required is True
    assert frame_inputs["sketch"].cardinality == "single"
    assert frame_inputs["background"].required is False
    assert frame_inputs["background"].cardinality == "single"
    assert frame_inputs["identity"].required is False
    assert frame_inputs["identity"].cardinality == "multi"
    assert frame_inputs["prop"].required is False
    assert frame_inputs["prop"].cardinality == "multi"
    assert frame.outputs[0].role == "current_frame_candidate"
    assert frame.outputs[0].media_type == "image"
    assert frame.outputs[0].node_type == "imageGenNode"
    assert frame.outputs[0].pushable is True

    set_background = get_skill("freezone.set_selected_background")
    set_background_inputs = {item.role: item for item in set_background.inputs}
    assert list(set_background_inputs) == ["beat_context", "source_image"]
    assert set_background.display_name == "设为当前背景"
    assert set_background_inputs["beat_context"].required is True
    assert set_background_inputs["source_image"].required is True
    assert set_background_inputs["source_image"].cardinality == "single"
    assert set(set_background_inputs["source_image"].accepts.canonical_slot_kinds) >= {
        "scene_master",
        "scene_reverse_master",
        "director_env_only",
        "selected_background",
    }
    assert set_background.outputs[0].role == "selected_background"
    assert set_background.outputs[0].media_type == "image"
    assert set_background.outputs[0].node_type == "imageGenNode"
    assert set_background.outputs[0].pushable is False

    set_director = get_skill("freezone.set_director_combined")
    set_director_inputs = {item.role: item for item in set_director.inputs}
    assert list(set_director_inputs) == ["beat_context", "source_image"]
    assert set_director.display_name == "设为导演合成图"
    assert set_director_inputs["beat_context"].required is True
    assert set_director_inputs["source_image"].required is True
    assert set_director_inputs["source_image"].cardinality == "single"
    assert set(set_director_inputs["source_image"].accepts.canonical_slot_kinds) >= {
        "director_render",
        "director_combined",
    }
    assert set_director.outputs[0].role == "director_combined"
    assert set_director.outputs[0].media_type == "image"
    assert set_director.outputs[0].node_type == "imageGenNode"
    assert set_director.outputs[0].pushable is True

    scene = get_skill("freezone.scene_360")
    scene_inputs = {item.role: item for item in scene.inputs}
    assert list(scene_inputs) == ["scene", "scene_master", "scene_reverse_master"]
    assert scene_inputs["scene"].required is False
    assert scene_inputs["scene"].cardinality == "single"
    assert scene_inputs["scene"].accepts.media_kinds == ["text"]
    assert scene_inputs["scene_master"].required is True
    assert scene_inputs["scene_master"].cardinality == "single"
    assert scene_inputs["scene_master"].accepts.canonical_slot_kinds == ["scene_master"]
    assert scene_inputs["scene_master"].accepts.media_kinds == ["image"]
    assert scene_inputs["scene_reverse_master"].required is False
    assert scene_inputs["scene_reverse_master"].cardinality == "single"
    assert scene_inputs["scene_reverse_master"].accepts.canonical_slot_kinds == [
        "scene_reverse_master"
    ]
    assert scene_inputs["scene_reverse_master"].accepts.media_kinds == ["image"]
    assert scene.outputs[0].role == "scene_360_candidate"
    assert scene.outputs[0].media_type == "image"
    assert scene.outputs[0].node_type == "imageGenNode"
    assert scene.outputs[0].pushable is True

    review = get_skill("agent.review_frame")
    review_inputs = {item.role: item for item in review.inputs}
    assert list(review_inputs) == ["beat_context", "frame"]
    assert review_inputs["beat_context"].required is True
    assert review_inputs["beat_context"].cardinality == "single"
    assert review_inputs["frame"].required is True
    assert review_inputs["frame"].cardinality == "single"
    assert review.outputs[0].role == "review_report"
    assert review.outputs[0].media_type == "text"
    assert review.outputs[0].node_type == "textAnnotationNode"
    assert review.outputs[0].pushable is False

    workflow = get_skill("workflow.plan_beat_graph")
    workflow_inputs = {item.role: item for item in workflow.inputs}
    assert list(workflow_inputs) == ["beat_context"]
    assert workflow_inputs["beat_context"].required is True
    assert workflow.outputs[0].role == "planned_canvas_patch"
    assert workflow.outputs[0].media_type == "graph_patch"
    assert workflow.outputs[0].node_type == "graphPatchNode"
    assert workflow.outputs[0].pushable is False
    assert workflow.outputs[0].requires_apply is True


@pytest.mark.asyncio
async def test_skill_run_missing_required_role_returns_422(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_freezone_project(monkeypatch, tmp_path)

    with pytest.raises(freezone_routes.HTTPException) as exc:
        await freezone_routes.freezone_skill_run(
            project="proj_freezone",
            skill_id="freezone.frame_from_context",
            body=SkillRunRequest(
                skill_node_id="skill_frame",
                canvas_id="canvas_a",
                resolved_inputs=[_skill_beat_input()],
            ),
            user={"username": "admin"},
        )

    assert exc.value.status_code == 422
    assert "sketch" in str(exc.value.detail)
    assert exc.value.detail["code"] == "skill_input_missing_required"
    assert exc.value.detail["category"] == "validation"
    assert exc.value.detail["retryable"] is False
    assert "Connect the missing input" in exc.value.detail["user_action_hint"]


@pytest.mark.asyncio
async def test_skill_run_frame_accepts_plain_canvas_image_as_sketch_input(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    captured: dict = {}

    async def fake_make_sqlite_store_for_context(_ctx):
        return _FakeContextBeatStore()

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        captured["payload"] = kwargs.get("payload") or {}
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_frame_plain_sketch"),
            backend="celery",
            queue="node.node_a.default",
        )

    monkeypatch.setattr(
        freezone_routes, "make_sqlite_store_for_context", fake_make_sqlite_store_for_context
    )
    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))
    _write_image(project_dir / "freezone" / "plain_sketch.png", size=(800, 1200))

    await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="freezone.frame_from_context",
        body=SkillRunRequest(
            skill_node_id="skill_frame",
            canvas_id="canvas_a",
            resolved_inputs=[
                _skill_beat_input(),
                _skill_image_input(
                    "sketch",
                    node_id="plain_sketch_node",
                    node_type="imageNode",
                    image_url="/api/v1/projects/proj_freezone/media/freezone/plain_sketch.png",
                ),
            ],
        ),
        user={"username": "admin"},
    )

    assert captured["task_type"] == "mainline_frame_from_context"
    assert captured["product_surface"] == "freezone"
    assert captured["payload"]["billing"] == {
        "feature_key": "mainline.render_regen",
        "pricing_kind": "image",
        "pricing_model": freezone_routes.IMAGE_GENERATION_SELECTIONS["newapi_gpt_image2"]["model"],
        "pricing_params": {"size": "1K", "quality": "medium"},
    }
    assert captured["payload"]["config"]["canvas_sketch_paths"]["8"].endswith(
        "/freezone/plain_sketch.png"
    )


@pytest.mark.asyncio
async def test_skill_run_accept_mismatch_returns_422(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_freezone_project(monkeypatch, tmp_path)

    with pytest.raises(freezone_routes.HTTPException) as exc:
        await freezone_routes.freezone_skill_run(
            project="proj_freezone",
            skill_id="freezone.frame_from_context",
            body=SkillRunRequest(
                skill_node_id="skill_frame",
                canvas_id="canvas_a",
                resolved_inputs=[
                    _skill_beat_input(),
                    {
                        "role": "sketch",
                        "node_id": "not_a_sketch",
                        "node_type": "textAnnotationNode",
                        "text": "not an image",
                    },
                ],
            ),
            user={"username": "admin"},
        )

    assert exc.value.status_code == 422
    assert "sketch" in str(exc.value.detail)


@pytest.mark.asyncio
async def test_skill_run_rejects_external_image_url(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_freezone_project(monkeypatch, tmp_path)

    with pytest.raises(freezone_routes.HTTPException) as exc:
        await freezone_routes.freezone_skill_run(
            project="proj_freezone",
            skill_id="freezone.sketch_from_context",
            body=SkillRunRequest(
                skill_node_id="skill_sketch",
                canvas_id="canvas_a",
                resolved_inputs=[
                    _skill_beat_input(),
                    _skill_image_input(
                        "background",
                        image_url="https://evil.example/not-project.png",
                        slot_kind="selected_background",
                    ),
                ],
            ),
            user={"username": "admin"},
        )

    assert exc.value.status_code == 422
    assert "external" in str(exc.value.detail).lower()


@pytest.mark.asyncio
async def test_skill_run_rejects_wrong_project_api_media_url(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_freezone_project(monkeypatch, tmp_path)

    with pytest.raises(freezone_routes.HTTPException) as exc:
        await freezone_routes.freezone_skill_run(
            project="proj_freezone",
            skill_id="freezone.sketch_from_context",
            body=SkillRunRequest(
                skill_node_id="skill_sketch",
                canvas_id="canvas_a",
                resolved_inputs=[
                    _skill_beat_input(),
                    _skill_image_input(
                        "background",
                        image_url="/api/v1/projects/other/media/freezone/bg.png",
                        slot_kind="selected_background",
                    ),
                ],
            ),
            user={"username": "admin"},
        )

    assert exc.value.status_code == 422
    assert "project" in str(exc.value.detail).lower()


@pytest.mark.asyncio
async def test_skill_run_normalizes_project_media_url_before_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    captured: dict = {}

    async def fake_make_sqlite_store_for_context(_ctx):
        return _FakeContextBeatStore()

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        captured["payload"] = kwargs.get("payload") or {}
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_media_url"),
            backend="celery",
            queue="node.node_a.default",
        )

    monkeypatch.setattr(
        freezone_routes, "make_sqlite_store_for_context", fake_make_sqlite_store_for_context
    )
    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))
    monkeypatch.setattr(freezone_routes, "_new_job_id", lambda: "job_media_url")
    _write_image(project_dir / "freezone" / "bg.png")

    await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="freezone.sketch_from_context",
        body=SkillRunRequest(
            skill_node_id="skill_sketch",
            canvas_id="canvas_a",
            resolved_inputs=[
                _skill_beat_input(),
                _skill_image_input(
                    "background",
                    image_url="/api/v1/projects/proj_freezone/media/freezone/bg.png?v=1",
                    slot_kind="selected_background",
                ),
            ],
        ),
        user={"username": "admin"},
    )

    assert captured["task_type"] == "mainline_sketch_from_context"
    assert captured["product_surface"] == "freezone"
    assert captured["payload"]["billing"] == {
        "feature_key": "mainline.sketch_regen",
        "pricing_kind": "image",
        "pricing_model": freezone_routes.IMAGE_GENERATION_SELECTIONS["newapi_gpt_image2"]["model"],
        "pricing_params": {"size": "1K", "quality": "low"},
    }
    assert captured["episode"] == 1
    assert captured["beat_num"] == 8
    assert captured["payload"]["config"]["canvas_scene_refs"][0]["image_path"].endswith(
        "/freezone/bg.png"
    )


@pytest.mark.asyncio
async def test_skill_run_background_sketch_accepts_landscape_aspect(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    captured: dict = {}

    async def fake_make_sqlite_store_for_context(_ctx):
        return _FakeContextBeatStore()

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        captured["payload"] = kwargs.get("payload") or {}
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_sketch_landscape"),
            backend="celery",
            queue="node.node_a.default",
        )

    monkeypatch.setattr(
        freezone_routes, "make_sqlite_store_for_context", fake_make_sqlite_store_for_context
    )
    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))
    _write_image(project_dir / "freezone" / "bg.png")

    await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="freezone.sketch_from_context",
        body=SkillRunRequest(
            skill_node_id="skill_sketch",
            canvas_id="canvas_a",
            parameters={"aspect_ratio": "16:9"},
            resolved_inputs=[
                _skill_beat_input(),
                _skill_image_input(
                    "background",
                    image_url="/api/v1/projects/proj_freezone/media/freezone/bg.png",
                ),
            ],
        ),
        user={"username": "admin"},
    )

    assert captured["task_type"] == "mainline_sketch_from_context"
    assert captured["payload"]["config"]["mode_key"] == "1x1_16-9_sketch"


@pytest.mark.asyncio
async def test_skill_run_accepts_project_static_url_for_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    captured: dict = {}

    async def fake_make_sqlite_store_for_context(_ctx):
        return _FakeContextBeatStore()

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        captured["payload"] = kwargs.get("payload") or {}
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_static_url"),
            backend="celery",
            queue="node.node_a.default",
        )

    monkeypatch.setattr(
        freezone_routes, "make_sqlite_store_for_context", fake_make_sqlite_store_for_context
    )
    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))
    _write_image(project_dir / "freezone" / "bg.png")

    await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="freezone.sketch_from_context",
        body=SkillRunRequest(
            skill_node_id="skill_sketch",
            canvas_id="canvas_a",
            resolved_inputs=[
                _skill_beat_input(),
                _skill_image_input(
                    "background",
                    image_url="/static/admin/demo/freezone/bg.png?v=1",
                    slot_kind="selected_background",
                ),
            ],
        ),
        user={"username": "admin"},
    )

    assert captured["task_type"] == "mainline_sketch_from_context"
    assert captured["payload"]["config"]["canvas_scene_refs"][0]["image_path"].endswith(
        "/freezone/bg.png"
    )


@pytest.mark.asyncio
async def test_skill_run_accepts_canonical_project_static_url_for_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    captured: dict = {}

    async def fake_make_sqlite_store_for_context(_ctx):
        return _FakeContextBeatStore()

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        captured["payload"] = kwargs.get("payload") or {}
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_project_static_url"),
            backend="celery",
            queue="node.node_a.default",
        )

    monkeypatch.setattr(
        freezone_routes, "make_sqlite_store_for_context", fake_make_sqlite_store_for_context
    )
    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))
    _write_image(project_dir / "freezone" / "bg.png")

    await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="freezone.sketch_from_context",
        body=SkillRunRequest(
            skill_node_id="skill_sketch",
            canvas_id="canvas_a",
            resolved_inputs=[
                _skill_beat_input(),
                _skill_image_input(
                    "background",
                    image_url="/static/projects/proj_freezone/freezone/bg.png?v=1",
                    slot_kind="selected_background",
                ),
            ],
        ),
        user={"username": "admin"},
    )

    assert captured["task_type"] == "mainline_sketch_from_context"
    assert captured["payload"]["config"]["canvas_scene_refs"][0]["image_path"].endswith(
        "/freezone/bg.png"
    )


@pytest.mark.asyncio
async def test_skill_run_invalid_beat_context_returns_422(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_freezone_project(monkeypatch, tmp_path)

    with pytest.raises(freezone_routes.HTTPException) as exc:
        await freezone_routes.freezone_skill_run(
            project="proj_freezone",
            skill_id="freezone.sketch_from_context",
            body=SkillRunRequest(
                skill_node_id="skill_sketch",
                canvas_id="canvas_a",
                resolved_inputs=[
                    {
                        "role": "beat_context",
                        "node_id": "bad_beat",
                        "node_type": "beatContextNode",
                        "beat_context": {"episode": "one", "beat": "eight"},
                    }
                ],
            ),
            user={"username": "admin"},
        )

    assert exc.value.status_code == 422
    assert "beat_context" in str(exc.value.detail)


@pytest.mark.asyncio
async def test_skill_run_standalone_sketch_from_context_queues_candidate_without_db_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    captured: dict = {}

    async def fail_make_sqlite_store_for_context(_ctx):
        raise AssertionError("standalone beat context must not read or write beat DB")

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        captured["payload"] = kwargs.get("payload") or {}
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_standalone_sketch"),
            backend="celery",
            queue="node.node_a.default",
        )

    monkeypatch.setattr(
        freezone_routes, "make_sqlite_store_for_context", fail_make_sqlite_store_for_context
    )
    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))
    monkeypatch.setattr(freezone_routes, "_new_job_id", lambda: "job_standalone_sketch")
    _write_image(project_dir / "freezone" / "bg.png")

    response = await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="freezone.sketch_from_context",
        body=SkillRunRequest(
            skill_node_id="skill_sketch",
            canvas_id="canvas_a",
            resolved_inputs=[
                _standalone_skill_beat_input(),
                _skill_image_input(
                    "background",
                    image_url="/api/v1/projects/proj_freezone/media/freezone/bg.png",
                    slot_kind="selected_background",
                ),
            ],
        ),
        user={"username": "admin"},
    )

    assert response.run_id == "freezone_gen:job_standalone_sketch"
    assert response.task_type == "freezone_gen"
    assert captured["task_type"] == "freezone_gen"
    assert captured["episode"] == 0
    assert captured["payload"]["canvas_id"] == "canvas_a"
    assert captured["payload"]["node_id"] == "skill_sketch"
    assert captured["payload"]["reference_paths"][0].endswith("/freezone/bg.png")
    assert "雨夜里" in captured["payload"]["prompt"]
    assert "便利店门口回头" in captured["payload"]["prompt"]
    assert "#FF00FF" in captured["payload"]["prompt"]
    assert "便利店门口" in captured["payload"]["prompt"]
    metadata = json.loads(
        (project_dir / "freezone" / "_skill_runs" / f"{response.run_id}.json").read_text(
            encoding="utf-8"
        )
    )
    assert metadata["output"]["slot_target"] is None
    assert metadata["output"]["auto_commit"] is False


@pytest.mark.asyncio
async def test_skill_run_standalone_returns_run_id_and_result_outputs_without_db_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    ctx = _project_ctx(tmp_path)
    captured: dict = {}

    async def fail_make_sqlite_store_for_context(_ctx):
        raise AssertionError("standalone beat context must not read or write beat DB")

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        captured["payload"] = kwargs.get("payload") or {}
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_standalone_skill"),
            backend="celery",
            queue="node.node_a.default",
        )

    monkeypatch.setattr(
        freezone_routes, "make_sqlite_store_for_context", fail_make_sqlite_store_for_context
    )
    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))
    monkeypatch.setattr(freezone_routes, "_new_job_id", lambda: "job_standalone_skill")
    _write_image(project_dir / "freezone" / "bg.png")

    response = await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="freezone.sketch_from_context",
        body=SkillRunRequest(
            skill_node_id="skill_sketch",
            canvas_id="canvas_a",
            resolved_inputs=[
                _standalone_skill_beat_input(),
                _skill_image_input(
                    "background",
                    image_url="/api/v1/projects/proj_freezone/media/freezone/bg.png",
                    slot_kind="selected_background",
                ),
            ],
        ),
        user={"username": "admin"},
    )

    assert response.run_id == "freezone_gen:job_standalone_skill"
    assert response.status == "queued"
    assert response.task_type == "freezone_gen"
    assert response.task_key == "task:freezone_gen:project:proj_freezone:0:job_standalone_skill"
    assert captured["episode"] == 0
    assert "beat_num" not in captured
    assert captured["payload"]["canvas_id"] == "canvas_a"
    assert captured["payload"]["node_id"] == "skill_sketch"
    assert captured["payload"]["reference_paths"][0].endswith("/freezone/bg.png")
    assert captured["payload"]["aspect_ratio"] == "2:3"
    assert "雨夜里" in captured["payload"]["prompt"]
    assert "便利店门口回头" in captured["payload"]["prompt"]
    assert "#FF00FF" in captured["payload"]["prompt"]
    assert "#B71C1C" in captured["payload"]["prompt"]

    output_path = (
        project_dir / "freezone" / "_outputs" / "freezone_gen" / "job_standalone_skill.png"
    )
    _write_image(output_path)
    get_task_manager().create_task_for_project(
        ctx,
        "freezone_gen",
        0,
        scope="job_standalone_skill",
        status="running",
    )
    pending = await freezone_routes.freezone_skill_run_result(
        project="proj_freezone",
        run_id=response.run_id,
        user={"username": "admin"},
    )
    assert pending.status == "running"
    assert pending.outputs == []

    get_task_manager().complete_task_for_project(
        ctx,
        "freezone_gen",
        0,
        scope="job_standalone_skill",
        result={"output_path": str(output_path)},
    )
    result = await freezone_routes.freezone_skill_run_result(
        project="proj_freezone",
        run_id=response.run_id,
        user={"username": "admin"},
    )

    assert result.run_id == response.run_id
    assert result.status == "done"
    assert result.outputs[0].role == "current_sketch_candidate"
    assert result.outputs[0].media_type == "image"
    assert result.outputs[0].node_type == "imageGenNode"
    assert result.outputs[0].pushable is True
    assert result.outputs[0].slot_target is None
    assert getattr(result.outputs[0], "auto_commit", None) is False
    assert getattr(result.outputs[0], "committed", None) is None
    assert urlsplit(result.outputs[0].image_url or "").path.endswith(
        "/freezone/_outputs/freezone_gen/job_standalone_skill.png"
    )
    assert not (project_dir / "sketches" / "ep001" / "beat_08.png").exists()


@pytest.mark.asyncio
async def test_skill_run_standalone_director_sketch_queues_candidate_without_db_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    captured: dict = {}

    async def fail_make_sqlite_store_for_context(_ctx):
        raise AssertionError("standalone beat context must not read or write beat DB")

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        captured["payload"] = kwargs.get("payload") or {}
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_standalone_director_sketch"),
            backend="celery",
            queue="node.node_a.default",
        )

    monkeypatch.setattr(
        freezone_routes, "make_sqlite_store_for_context", fail_make_sqlite_store_for_context
    )
    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))
    monkeypatch.setattr(freezone_routes, "_new_job_id", lambda: "job_standalone_director_sketch")
    _write_image(project_dir / "freezone" / "_uploads" / "combined.png")

    response = await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="freezone.sketch_from_director_combined",
        body=SkillRunRequest(
            skill_node_id="skill_sketch_director",
            canvas_id="canvas_a",
            parameters={"aspect_ratio": "16:9", "quality": "high"},
            resolved_inputs=[
                _standalone_skill_beat_input(),
                _skill_image_input(
                    "director_combined",
                    node_type="exportImageNode",
                    image_url="/api/v1/projects/proj_freezone/media/freezone/_uploads/combined.png",
                    slot_kind="director_combined",
                ),
            ],
        ),
        user={"username": "admin"},
    )

    assert response.run_id == "freezone_gen:job_standalone_director_sketch"
    assert response.task_type == "freezone_gen"
    assert captured["task_type"] == "freezone_gen"
    assert captured["episode"] == 0
    assert captured["payload"]["canvas_id"] == "canvas_a"
    assert captured["payload"]["node_id"] == "skill_sketch_director"
    assert captured["payload"]["reference_paths"][0].endswith("/freezone/_uploads/combined.png")
    assert captured["payload"]["aspect_ratio"] == "16:9"
    assert captured["payload"]["quality"] == "high"
    assert "雨夜里" in captured["payload"]["prompt"]
    assert "便利店门口回头" in captured["payload"]["prompt"]
    assert "#FF00FF" in captured["payload"]["prompt"]
    assert "#B71C1C" in captured["payload"]["prompt"]
    assert "Convert the attached 3GS director control frame" in captured["payload"]["prompt"]
    assert "CONTROL LOCK" in captured["payload"]["prompt"]
    assert "SCENE DESCRIPTIONS" in captured["payload"]["prompt"]
    assert "根据用户自定义 Beat Context 生成一张草图候选图" not in captured["payload"]["prompt"]
    assert "导演合成图" in captured["payload"]["source_label"]
    metadata = json.loads(
        (project_dir / "freezone" / "_skill_runs" / f"{response.run_id}.json").read_text(
            encoding="utf-8"
        )
    )
    assert metadata["output"]["slot_target"] is None
    assert metadata["output"]["auto_commit"] is False


@pytest.mark.asyncio
async def test_skill_run_standalone_frame_from_context_queues_candidate_without_db_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novelvideo.ports.registry import register_port
    from novelvideo.task_backend.projection import build_projection

    class InstalledProjector:
        async def build(self, store, config, *, task_type):
            assert store is None
            return await build_projection(store, config, task_type=task_type)

    register_port("task_projection", InstalledProjector())
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    _write_canvas_with_node(
        tmp_path,
        "canvas_a",
        {"id": "skill_frame", "type": "skillNode", "data": {"preset_managed": True}},
    )
    captured: dict = {}

    async def fail_make_sqlite_store_for_context(_ctx):
        raise AssertionError("standalone frame skill must not read or write beat DB")

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        captured["payload"] = kwargs.get("payload") or {}
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_standalone_frame"),
            backend="celery",
            queue="node.node_a.default",
        )

    monkeypatch.setattr(
        freezone_routes, "make_sqlite_store_for_context", fail_make_sqlite_store_for_context
    )
    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))
    monkeypatch.setattr(freezone_routes, "_new_job_id", lambda: "job_standalone_frame")
    _write_image(project_dir / "freezone" / "sketch.png", size=(800, 1200))
    _write_image(project_dir / "freezone" / "background.png", size=(800, 1200))
    _write_image(project_dir / "assets" / "identity_kris.png")
    _write_image(project_dir / "assets" / "prop_umbrella.png")

    response = await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="freezone.frame_from_context",
        body=SkillRunRequest(
            skill_node_id="skill_frame",
            canvas_id="canvas_a",
            parameters={"quality": "high"},
            resolved_inputs=[
                _standalone_skill_beat_input(),
                _skill_image_input(
                    "sketch",
                    image_url="/api/v1/projects/proj_freezone/media/freezone/sketch.png",
                    slot_kind="sketch",
                ),
                _skill_image_input(
                    "background",
                    image_url="/api/v1/projects/proj_freezone/media/freezone/background.png",
                    slot_kind="selected_background",
                ),
                _skill_image_input(
                    "identity",
                    node_id="identity_kris",
                    image_url="/api/v1/projects/proj_freezone/media/assets/identity_kris.png",
                    slot_kind="identity",
                )
                | {"reference_target": {"kind": "identity", "identity_id": "Kris"}},
                _skill_image_input(
                    "prop",
                    node_id="prop_umbrella",
                    image_url="/api/v1/projects/proj_freezone/media/assets/prop_umbrella.png",
                    slot_kind="prop",
                )
                | {"reference_target": {"kind": "prop", "prop_id": "雨伞"}},
            ],
        ),
        user={"username": "admin"},
    )

    assert response.run_id == "mainline_frame_from_context:job_standalone_frame"
    assert response.task_type == "mainline_frame_from_context"
    assert captured["task_type"] == "mainline_frame_from_context"
    assert captured["episode"] == 0
    assert "beat_num" not in captured
    assert captured["payload"]["projection"] == {
        "projection_version": 1,
        "task_type": "mainline_frame_from_context",
        "fields": {},
    }
    config = captured["payload"]["config"]
    assert config["standalone_beat_context"] is True
    assert config["selected_panel_indices"] == [0]
    assert "selected_beat_numbers" not in config
    assert config["beats"][0]["episode_number"] == 0
    assert config["beats"][0]["beat_number"] == 0
    assert config["beats"][0]["panel_index"] == 0
    assert config["beats"][0]["visual_description"].startswith("雨夜里")
    assert config["beats"][0]["detected_identities"] == ["Kris_Kris"]
    assert config["canvas_sketch_paths"]["0"].endswith("/freezone/sketch.png")
    assert config["canvas_scene_refs"][0]["panel_index"] == 0
    assert config["canvas_scene_refs"][0]["image_path"].endswith("/freezone/background.png")
    assert config["canvas_scene_refs"][0]["reference_mode"] == "material_only"
    assert config["canvas_identity_refs"][0]["panel_index"] == 0
    assert config["canvas_identity_refs"][0]["identity_id"] == "Kris"
    assert config["canvas_prop_refs"][0]["panel_index"] == 0
    assert config["canvas_prop_refs"][0]["prop_id"] == "雨伞"
    assert config["image_quality"] == "high"
    metadata = json.loads(
        (project_dir / "freezone" / "_skill_runs" / f"{response.run_id}.json").read_text(
            encoding="utf-8"
        )
    )
    assert metadata["output"]["slot_target"] is None
    assert metadata["output"]["auto_commit"] is False

    output_path = (
        project_dir
        / "freezone"
        / "_outputs"
        / "mainline_frame_from_context"
        / "job_standalone_frame.png"
    )
    _write_image(output_path)
    get_task_manager().create_task_for_project(
        _project_ctx(tmp_path),
        "mainline_frame_from_context",
        0,
        scope="job_standalone_frame",
        status="running",
    )
    pending = await freezone_routes.freezone_skill_run_result(
        project="proj_freezone",
        run_id=response.run_id,
        user={"username": "admin"},
    )
    assert pending.status == "running"
    assert pending.outputs == []

    get_task_manager().complete_task_for_project(
        _project_ctx(tmp_path),
        "mainline_frame_from_context",
        0,
        scope="job_standalone_frame",
        result={"output_path": str(output_path)},
    )
    result = await freezone_routes.freezone_skill_run_result(
        project="proj_freezone",
        run_id=response.run_id,
        user={"username": "admin"},
    )

    assert result.status == "done"
    assert result.outputs[0].role == "current_frame_candidate"
    assert result.outputs[0].media_type == "image"
    assert result.outputs[0].node_type == "imageGenNode"
    assert result.outputs[0].pushable is True
    assert result.outputs[0].slot_target is None
    assert getattr(result.outputs[0], "auto_commit", None) is False
    assert urlsplit(result.outputs[0].image_url or "").path.endswith(
        "/freezone/_outputs/mainline_frame_from_context/job_standalone_frame.png"
    )


@pytest.mark.asyncio
async def test_skill_run_standalone_set_selected_background_returns_candidate_without_db_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    source = project_dir / "freezone" / "_uploads" / "background.png"
    _write_image(source, size=(320, 180))

    async def fail_make_sqlite_store_for_context(_ctx):
        raise AssertionError("standalone set background must not read or write beat DB")

    monkeypatch.setattr(
        freezone_routes, "make_sqlite_store_for_context", fail_make_sqlite_store_for_context
    )

    response = await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="freezone.set_selected_background",
        body=SkillRunRequest(
            skill_node_id="skill_set_background",
            canvas_id="canvas_a",
            resolved_inputs=[
                _standalone_skill_beat_input(),
                _skill_image_input(
                    "source_image",
                    image_url="/api/v1/projects/proj_freezone/media/freezone/_uploads/background.png",
                ),
            ],
        ),
        user={"username": "admin"},
    )

    assert response.status == "completed"
    assert not (project_dir / "director_control_frames" / "ep001" / "beat_08").exists()
    result = await freezone_routes.freezone_skill_run_result(
        project="proj_freezone",
        run_id=response.run_id,
        user={"username": "admin"},
    )

    assert result.status == "done"
    assert result.outputs[0].role == "selected_background"
    assert result.outputs[0].pushable is True
    assert result.outputs[0].slot_target is None
    assert getattr(result.outputs[0], "auto_commit", None) is False
    assert urlsplit(result.outputs[0].image_url or "").path.endswith(
        "/freezone/_uploads/background.png"
    )


@pytest.mark.asyncio
async def test_skill_run_standalone_set_director_combined_returns_candidate_without_db_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    bundle_dir = project_dir / "freezone" / "_uploads" / "director_bundle"
    _write_image(bundle_dir / "combined.png", size=(320, 180))
    _write_image(bundle_dir / "env_only.png", size=(320, 180))
    (bundle_dir / "frame_meta.json").write_text(
        json.dumps(
            {
                "schema_version": "director_frame_meta_v1",
                "camera": {"mode": "pano", "frame_aspect": "16:9"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    async def fail_make_sqlite_store_for_context(_ctx):
        raise AssertionError("standalone set director combined must not read or write beat DB")

    monkeypatch.setattr(
        freezone_routes, "make_sqlite_store_for_context", fail_make_sqlite_store_for_context
    )
    source_input = _skill_image_input(
        "source_image",
        image_url="/api/v1/projects/proj_freezone/media/freezone/_uploads/director_bundle/combined.png",
    )
    source_input["director_control_bundle"] = {
        "schema_version": "director_control_bundle_v1",
        "rel_paths": {
            "combined": "freezone/_uploads/director_bundle/combined.png",
            "env_only": "freezone/_uploads/director_bundle/env_only.png",
            "frame_meta": "freezone/_uploads/director_bundle/frame_meta.json",
        },
    }

    response = await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="freezone.set_director_combined",
        body=SkillRunRequest(
            skill_node_id="skill_set_director_combined",
            canvas_id="canvas_a",
            resolved_inputs=[
                _standalone_skill_beat_input(),
                source_input,
            ],
        ),
        user={"username": "admin"},
    )

    assert response.status == "completed"
    assert not (project_dir / "director_control_frames" / "ep001" / "beat_08").exists()
    result = await freezone_routes.freezone_skill_run_result(
        project="proj_freezone",
        run_id=response.run_id,
        user={"username": "admin"},
    )

    assert result.status == "done"
    assert result.outputs[0].role == "director_combined"
    assert result.outputs[0].pushable is True
    assert result.outputs[0].slot_target is None
    assert getattr(result.outputs[0], "auto_commit", None) is False
    assert getattr(result.outputs[0], "committed", None) is None
    assert urlsplit(result.outputs[0].image_url or "").path.endswith(
        "/freezone/_uploads/director_bundle/combined.png"
    )
    bundle = getattr(result.outputs[0], "director_control_bundle")
    assert bundle["rel_paths"]["combined"] == "freezone/_uploads/director_bundle/combined.png"


@pytest.mark.asyncio
async def test_skill_run_standalone_review_frame_uses_canvas_context_without_db_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_freezone_project(monkeypatch, tmp_path)
    prompts: list[str] = []

    async def fail_make_sqlite_store_for_context(_ctx):
        raise AssertionError("standalone review frame must not read or write beat DB")

    def fake_reviewer(prompt: str) -> str:
        prompts.append(prompt)
        return "standalone review"

    monkeypatch.setattr(
        freezone_routes, "make_sqlite_store_for_context", fail_make_sqlite_store_for_context
    )
    monkeypatch.setattr(freezone_routes, "_agent_review_frame_reviewer", fake_reviewer)

    response = await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="agent.review_frame",
        body=SkillRunRequest(
            skill_node_id="skill_review",
            canvas_id="canvas_a",
            resolved_inputs=[
                _standalone_skill_beat_input(),
                _skill_image_input(
                    "frame",
                    image_url="/api/v1/projects/proj_freezone/media/freezone/frame.png",
                    slot_kind="frame",
                ),
            ],
        ),
        user={"username": "admin"},
    )
    result = await freezone_routes.freezone_skill_run_result(
        project="proj_freezone",
        run_id=response.run_id,
        user={"username": "admin"},
    )

    assert response.status == "completed"
    assert result.status == "done"
    assert result.outputs[0].role == "review_report"
    assert result.outputs[0].slot_target is None
    assert result.outputs[0].text == "standalone review"
    assert "Episode: null" in prompts[0]
    assert "Beat: null" in prompts[0]
    assert "雨夜里" in prompts[0]


@pytest.mark.asyncio
async def test_skill_run_scene_360_rejects_beat_context_role(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    master = project_dir / "assets" / "scenes" / "小区" / "master.png"
    _write_image(master)

    async def fake_start_edit_job(**_kwargs):
        raise AssertionError("beat_context must fail before dispatch")

    monkeypatch.setattr(freezone_routes, "_start_or_enqueue_freezone_edit_job", fake_start_edit_job)

    with pytest.raises(freezone_routes.HTTPException) as exc:
        await freezone_routes.freezone_skill_run(
            project="proj_freezone",
            skill_id="freezone.scene_360",
            body=SkillRunRequest(
                skill_node_id="skill_scene",
                canvas_id="canvas_a",
                resolved_inputs=[
                    {
                        "role": "beat_context",
                        "node_id": "bad_beat",
                        "node_type": "beatContextNode",
                        "beat_context": {"episode": "one", "beat": "eight"},
                    },
                    _skill_image_input(
                        "scene_master",
                        image_url="/assets/scenes/小区/master.png",
                        slot_kind="scene_master",
                    ),
                ],
            ),
            user={"username": "admin"},
        )

    assert exc.value.status_code == 422
    assert "beat_context" in str(exc.value.detail)


@pytest.mark.asyncio
async def test_skill_run_mainline_returns_run_id_and_result_outputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    ctx = _project_ctx(tmp_path)
    captured: dict = {}

    async def fake_make_sqlite_store_for_context(_ctx):
        return _FakeContextBeatStore()

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        captured["payload"] = kwargs.get("payload") or {}
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_skill"),
            backend="celery",
            queue="node.node_a.default",
        )

    monkeypatch.setattr(
        freezone_routes, "make_sqlite_store_for_context", fake_make_sqlite_store_for_context
    )
    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))
    monkeypatch.setattr(freezone_routes, "_new_job_id", lambda: "job_skill")
    _write_image(project_dir / "freezone" / "bg.png")

    response = await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="freezone.sketch_from_context",
        body=SkillRunRequest(
            skill_node_id="skill_sketch",
            canvas_id="canvas_a",
            resolved_inputs=[
                _skill_beat_input(),
                _skill_image_input(
                    "background",
                    image_url="/api/v1/projects/proj_freezone/media/freezone/bg.png",
                    slot_kind="selected_background",
                ),
            ],
        ),
        user={"username": "admin"},
    )

    assert response.run_id == "mainline_sketch_from_context:job_skill"
    assert response.status == "queued"
    assert response.task_type == "mainline_sketch_from_context"
    assert (
        response.task_key == "task:mainline_sketch_from_context:project:proj_freezone:1:8:job_skill"
    )
    assert captured["episode"] == 1
    assert captured["beat_num"] == 8
    assert captured["payload"]["canvas_id"] == "canvas_a"
    assert captured["payload"]["node_id"] == "skill_sketch"
    config = captured["payload"]["config"]
    assert config["promote_direct_sketch"] is False
    assert config["direct_sketch_beats"] is True
    assert config["mode_key"] == "1x1_2-3_sketch"
    assert config["beats"][0]["beat_number"] == 8
    assert config["beats"][0]["scene_ref"]["scene_id"] == "兰州拉面馆"
    assert config["canvas_scene_refs"][0]["image_path"].endswith("/bg.png")
    assert config["canvas_scene_refs"][0]["source_level"] == "selected_background_image"

    output_path = (
        project_dir / "freezone" / "_outputs" / "mainline_sketch_from_context" / "job_skill.png"
    )
    _write_image(output_path)
    get_task_manager().create_task_for_project(
        ctx,
        "mainline_sketch_from_context",
        1,
        beat_num=8,
        scope="job_skill",
        status="running",
    )
    pending = await freezone_routes.freezone_skill_run_result(
        project="proj_freezone",
        run_id=response.run_id,
        user={"username": "admin"},
    )
    assert pending.status == "running"
    assert pending.outputs == []

    get_task_manager().complete_task_for_project(
        ctx,
        "mainline_sketch_from_context",
        1,
        beat_num=8,
        scope="job_skill",
        result={"output_path": str(output_path)},
    )
    result = await freezone_routes.freezone_skill_run_result(
        project="proj_freezone",
        run_id=response.run_id,
        user={"username": "admin"},
    )

    assert result.run_id == response.run_id
    assert result.status == "done"
    assert result.outputs[0].role == "current_sketch_candidate"
    assert result.outputs[0].media_type == "image"
    assert result.outputs[0].node_type == "imageGenNode"
    assert result.outputs[0].pushable is True
    assert result.outputs[0].slot_target == {"kind": "sketch", "episode": 1, "beat": 8}
    assert urlsplit(result.outputs[0].image_url or "").path.endswith(
        "/freezone/_outputs/mainline_sketch_from_context/job_skill.png"
    )
    assert not (project_dir / "sketches" / "ep001" / "beat_08.png").exists()


@pytest.mark.asyncio
async def test_skill_run_set_selected_background_writes_beat_slot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    _write_canvas_with_node(
        tmp_path,
        "canvas_a",
        {"id": "skill_set_background", "type": "skillNode", "data": {"preset_managed": True}},
    )
    source = project_dir / "freezone" / "_uploads" / "background.png"
    _write_image(source, size=(320, 180))
    updates: list[dict] = []

    class Store:
        async def get_beats_as_dicts(self, episode: int) -> list[dict]:
            assert episode == 1
            return [
                {
                    "episode_number": 1,
                    "beat_number": 8,
                    "scene_ref": {"scene_id": "兰州拉面馆", "render_anchor_id": "master"},
                }
            ]

        async def update_beat_asset(
            self,
            *,
            episode_number: int,
            beat_number: int,
            scene_ref: dict | None = None,
            **_kwargs,
        ) -> None:
            updates.append(
                {
                    "episode_number": episode_number,
                    "beat_number": beat_number,
                    "scene_ref": scene_ref,
                }
            )

        async def close(self) -> None:
            pass

    async def fake_make_sqlite_store_for_context(_ctx):
        return Store()

    monkeypatch.setattr(
        freezone_routes, "make_sqlite_store_for_context", fake_make_sqlite_store_for_context
    )

    response = await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="freezone.set_selected_background",
        body=SkillRunRequest(
            skill_node_id="skill_set_background",
            canvas_id="canvas_a",
            resolved_inputs=[
                _skill_beat_input(),
                _skill_image_input(
                    "source_image",
                    image_url="/api/v1/projects/proj_freezone/media/freezone/_uploads/background.png",
                ),
            ],
        ),
        user={"username": "admin"},
    )

    assert response.status == "completed"
    assert response.run_id.startswith("freezone.set_selected_background:")
    selected = (
        project_dir / "director_control_frames" / "ep001" / "beat_08" / "selected_background.png"
    )
    assert selected.exists()
    assert updates == [
        {
            "episode_number": 1,
            "beat_number": 8,
            "scene_ref": {
                "scene_id": "兰州拉面馆",
                "render_anchor_id": "selected_background",
                "render_anchor_source_id": "skill_source_image",
            },
        }
    ]

    result = await freezone_routes.freezone_skill_run_result(
        project="proj_freezone",
        run_id=response.run_id,
        user={"username": "admin"},
    )

    assert result.status == "done"
    assert result.outputs[0].role == "selected_background"
    assert result.outputs[0].pushable is False
    assert result.outputs[0].slot_target == {
        "kind": "selected_background",
        "episode": 1,
        "beat": 8,
    }
    assert urlsplit(result.outputs[0].image_url or "").path.endswith(
        "/director_control_frames/ep001/beat_08/selected_background.png"
    )


@pytest.mark.asyncio
async def test_user_created_set_selected_background_returns_pushable_candidate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    _write_canvas_with_node(
        tmp_path,
        "canvas_a",
        {"id": "skill_set_background", "type": "skillNode", "data": {}},
    )
    source = project_dir / "freezone" / "_uploads" / "background.png"
    _write_image(source, size=(320, 180))

    async def fail_make_sqlite_store_for_context(_ctx):
        raise AssertionError("user-created set background must not write beat DB")

    monkeypatch.setattr(
        freezone_routes, "make_sqlite_store_for_context", fail_make_sqlite_store_for_context
    )

    response = await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="freezone.set_selected_background",
        body=SkillRunRequest(
            skill_node_id="skill_set_background",
            canvas_id="canvas_a",
            resolved_inputs=[
                _skill_beat_input(),
                _skill_image_input(
                    "source_image",
                    image_url="/api/v1/projects/proj_freezone/media/freezone/_uploads/background.png",
                ),
            ],
        ),
        user={"username": "admin"},
    )

    selected = (
        project_dir / "director_control_frames" / "ep001" / "beat_08" / "selected_background.png"
    )
    assert not selected.exists()

    result = await freezone_routes.freezone_skill_run_result(
        project="proj_freezone",
        run_id=response.run_id,
        user={"username": "admin"},
    )

    assert result.status == "done"
    assert result.outputs[0].role == "selected_background"
    assert result.outputs[0].pushable is True
    assert getattr(result.outputs[0], "auto_commit", None) is False
    assert result.outputs[0].slot_target == {
        "kind": "selected_background",
        "episode": 1,
        "beat": 8,
    }
    assert urlsplit(result.outputs[0].image_url or "").path.endswith(
        "/freezone/_uploads/background.png"
    )


@pytest.mark.asyncio
async def test_skill_run_set_director_combined_preserves_control_bundle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    _write_canvas_with_node(
        tmp_path,
        "canvas_a",
        {
            "id": "skill_set_director_combined",
            "type": "skillNode",
            "data": {"preset_managed": True},
        },
    )
    bundle_dir = project_dir / "freezone" / "_uploads" / "director_bundle"
    _write_image(bundle_dir / "combined.png", size=(320, 180))
    _write_image(bundle_dir / "env_only.png", size=(320, 180))
    (bundle_dir / "frame_meta.json").write_text(
        json.dumps(
            {
                "schema_version": "director_frame_meta_v1",
                "source": {"source_type": "pano360", "source_kind": "pano"},
                "camera": {"mode": "pano", "frame_aspect": "16:9", "state": {"yaw": 12}},
                "layer": {"source_id": "pano", "actors": [], "props": [], "stagings": []},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    source_input = _skill_image_input(
        "source_image",
        image_url="/api/v1/projects/proj_freezone/media/freezone/_uploads/director_bundle/combined.png",
    )
    source_input["director_control_bundle"] = {
        "schema_version": "director_control_bundle_v1",
        "rel_paths": {
            "combined": "freezone/_uploads/director_bundle/combined.png",
            "env_only": "freezone/_uploads/director_bundle/env_only.png",
            "frame_meta": "freezone/_uploads/director_bundle/frame_meta.json",
        },
        "urls": {
            "combined": (
                "/api/v1/projects/proj_freezone/media/freezone/"
                "_uploads/director_bundle/combined.png"
            ),
            "env_only": (
                "/api/v1/projects/proj_freezone/media/freezone/"
                "_uploads/director_bundle/env_only.png"
            ),
            "frame_meta": (
                "/api/v1/projects/proj_freezone/media/freezone/"
                "_uploads/director_bundle/frame_meta.json"
            ),
        },
    }

    response = await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="freezone.set_director_combined",
        body=SkillRunRequest(
            skill_node_id="skill_set_director_combined",
            canvas_id="canvas_a",
            resolved_inputs=[
                _skill_beat_input(),
                source_input,
            ],
        ),
        user={"username": "admin"},
    )

    assert response.status == "completed"
    target_dir = project_dir / "director_control_frames" / "ep001" / "beat_08"
    assert (target_dir / "combined.png").exists()
    assert (target_dir / "env_only.png").exists()
    assert (target_dir / "frame_meta.json").exists()
    assert json.loads((target_dir / "frame_meta.json").read_text())["camera"]["mode"] == "pano"

    result = await freezone_routes.freezone_skill_run_result(
        project="proj_freezone",
        run_id=response.run_id,
        user={"username": "admin"},
    )

    bundle = getattr(result.outputs[0], "director_control_bundle")
    assert bundle["rel_paths"] == {
        "combined": "director_control_frames/ep001/beat_08/combined.png",
        "env_only": "director_control_frames/ep001/beat_08/env_only.png",
        "frame_meta": "director_control_frames/ep001/beat_08/frame_meta.json",
    }
    assert result.outputs[0].committed is True
    assert result.outputs[0].committed_slot_url == result.outputs[0].image_url


@pytest.mark.asyncio
async def test_skill_run_sketch_accepts_director_combined_background(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    captured: dict = {}

    async def fake_make_sqlite_store_for_context(_ctx):
        return _FakeContextBeatStore()

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        captured["payload"] = kwargs.get("payload") or {}
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_director"),
            backend="celery",
            queue="node.node_a.default",
        )

    monkeypatch.setattr(
        freezone_routes, "make_sqlite_store_for_context", fake_make_sqlite_store_for_context
    )
    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))
    monkeypatch.setattr(freezone_routes, "_new_job_id", lambda: "job_director")
    _write_image(project_dir / "freezone" / "_uploads" / "combined.png")

    response = await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="freezone.sketch_from_director_combined",
        body=SkillRunRequest(
            skill_node_id="skill_sketch",
            canvas_id="canvas_a",
            parameters={"aspect_ratio": "16:9"},
            resolved_inputs=[
                _skill_beat_input(),
                _skill_image_input(
                    "director_combined",
                    image_url=(
                        "/api/v1/projects/proj_freezone/media/freezone/_uploads/combined.png"
                    ),
                ),
            ],
        ),
        user={"username": "admin"},
    )

    assert response.run_id == "mainline_director_control_sketch:job_director"
    assert captured["task_type"] == "mainline_director_control_sketch"
    assert captured["payload"]["billing"] == {
        "feature_key": "mainline.director_control_to_sketch",
        "pricing_kind": "image",
        "pricing_model": freezone_routes.IMAGE_GENERATION_SELECTIONS["newapi_gpt_image2"]["model"],
        "pricing_params": {"size": "1K", "quality": "low"},
    }
    assert captured["episode"] == 1
    assert captured["beat_num"] == 8
    assert captured["payload"]["control_frame_path"].endswith("/freezone/_uploads/combined.png")
    assert captured["payload"]["mode_key"] == "1x1_16-9_sketch"
    assert captured["payload"]["aspect_ratio"] == "16:9"
    assert captured["payload"]["source_label"] == "导演合成图"


@pytest.mark.asyncio
async def test_skill_run_sketch_prefers_director_combined_over_background(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    captured: dict = {}

    async def fake_make_sqlite_store_for_context(_ctx):
        return _FakeContextBeatStore()

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        captured["payload"] = kwargs.get("payload") or {}
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_director_preferred"),
            backend="celery",
            queue="node.node_a.default",
        )

    monkeypatch.setattr(
        freezone_routes, "make_sqlite_store_for_context", fake_make_sqlite_store_for_context
    )
    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))
    monkeypatch.setattr(freezone_routes, "_new_job_id", lambda: "job_director_preferred")
    _write_image(project_dir / "freezone" / "_uploads" / "combined.png")

    with pytest.raises(freezone_routes.HTTPException) as exc:
        await freezone_routes.freezone_skill_run(
            project="proj_freezone",
            skill_id="freezone.sketch_from_context",
            body=SkillRunRequest(
                skill_node_id="skill_sketch",
                canvas_id="canvas_a",
                resolved_inputs=[
                    _skill_beat_input(),
                    _skill_image_input(
                        "background",
                        image_url="/api/v1/projects/proj_freezone/media/freezone/selected.png",
                        slot_kind="selected_background",
                    ),
                    _skill_image_input(
                        "director_combined",
                        image_url=(
                            "/api/v1/projects/proj_freezone/media/freezone/_uploads/combined.png"
                        ),
                        slot_kind="director_combined",
                    ),
                ],
            ),
            user={"username": "admin"},
        )

    assert exc.value.status_code == 422
    assert "director_combined" in str(exc.value.detail)

    await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="freezone.sketch_from_director_combined",
        body=SkillRunRequest(
            skill_node_id="skill_sketch",
            canvas_id="canvas_a",
            resolved_inputs=[
                _skill_beat_input(),
                _skill_image_input(
                    "director_combined",
                    image_url=(
                        "/api/v1/projects/proj_freezone/media/freezone/_uploads/combined.png"
                    ),
                ),
            ],
        ),
        user={"username": "admin"},
    )

    assert captured["task_type"] == "mainline_director_control_sketch"
    assert captured["payload"]["billing"] == {
        "feature_key": "mainline.director_control_to_sketch",
        "pricing_kind": "image",
        "pricing_model": freezone_routes.IMAGE_GENERATION_SELECTIONS["newapi_gpt_image2"]["model"],
        "pricing_params": {"size": "1K", "quality": "low"},
    }
    assert captured["episode"] == 1
    assert captured["beat_num"] == 8
    assert captured["payload"]["control_frame_path"].endswith("/freezone/_uploads/combined.png")
    assert captured["payload"]["source_label"] == "导演合成图"


@pytest.mark.asyncio
async def test_skill_run_frame_uses_resolved_identity_and_prop_references(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    captured: dict = {}

    async def fake_make_sqlite_store_for_context(_ctx):
        return _FakeContextBeatStore()

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        captured["payload"] = kwargs.get("payload") or {}
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_frame_refs"),
            backend="celery",
            queue="node.node_a.default",
        )

    monkeypatch.setattr(
        freezone_routes, "make_sqlite_store_for_context", fake_make_sqlite_store_for_context
    )
    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))
    import novelvideo.project_config as project_config

    monkeypatch.setattr(
        project_config,
        "load_project_config",
        lambda _username, _project: {"visual_style": "realistic", "ethnicity": "Mixed"},
    )
    _write_image(project_dir / "freezone" / "sketch.png", size=(800, 1200))
    _write_image(project_dir / "assets" / "identity_a.png")
    _write_image(project_dir / "assets" / "prop_b.png")

    await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="freezone.frame_from_context",
        body=SkillRunRequest(
            skill_node_id="skill_frame",
            canvas_id="canvas_a",
            resolved_inputs=[
                {
                    **_skill_beat_input(),
                    "beat_context": {
                        "episode": 1,
                        "beat": 8,
                        "scene_id": "画布场景",
                        "visual_description": "画布里的分镜描述",
                        "detected_identities": ["画布身份"],
                        "detected_props": ["画布道具"],
                    },
                },
                _skill_image_input(
                    "sketch",
                    image_url="/api/v1/projects/proj_freezone/media/freezone/sketch.png",
                    slot_kind="sketch",
                ),
                _skill_image_input(
                    "identity",
                    node_id="identity_a",
                    image_url="/api/v1/projects/proj_freezone/media/assets/identity_a.png",
                    slot_kind="identity",
                )
                | {"reference_target": {"kind": "identity", "identity_id": "画布身份"}},
                _skill_image_input(
                    "prop",
                    node_id="prop_b",
                    image_url="/api/v1/projects/proj_freezone/media/assets/prop_b.png",
                    slot_kind="prop",
                )
                | {"reference_target": {"kind": "prop", "prop_id": "画布道具"}},
            ],
        ),
        user={"username": "admin"},
    )

    assert captured["task_type"] == "mainline_frame_from_context"
    assert captured["episode"] == 1
    assert captured["beat_num"] == 8
    config = captured["payload"]["config"]
    assert config["mode_key"] == "1x1_2-3"
    assert config["aspect_ratio"] == "2:3"
    assert config["canvas_sketch_paths"]["8"].endswith("/freezone/sketch.png")
    assert config["canvas_identity_refs"][0]["image_path"].endswith("/assets/identity_a.png")
    assert config["canvas_prop_refs"][0]["image_path"].endswith("/assets/prop_b.png")
    assert config["style"] == "realistic"
    assert config["ethnicity"] == "Mixed"
    assert config["beats"][0]["visual_description"] == "画布里的分镜描述"
    assert config["beats"][0]["detected_identities"] == ["画布身份"]
    assert config["beats"][0]["detected_props"] == ["画布道具"]
    assert captured["payload"]["task_label"] == "渲染分镜"


@pytest.mark.asyncio
async def test_skill_run_frame_filters_stale_canvas_identity_refs_by_beat_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    captured: dict = {}

    async def fake_make_sqlite_store_for_context(_ctx):
        return _FakeContextBeatStore()

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        captured["payload"] = kwargs.get("payload") or {}
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_frame"),
            backend="celery",
            queue="node.node_a.default",
        )

    monkeypatch.setattr(
        freezone_routes, "make_sqlite_store_for_context", fake_make_sqlite_store_for_context
    )
    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))
    _write_image(project_dir / "freezone" / "sketch.png", size=(800, 1200))
    _write_image(project_dir / "assets" / "identity_keep.png")
    _write_image(project_dir / "assets" / "identity_stale.png")

    await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="freezone.frame_from_context",
        body=SkillRunRequest(
            skill_node_id="skill_frame",
            canvas_id="canvas_a",
            resolved_inputs=[
                {
                    **_skill_beat_input(),
                    "beat_context": {
                        "episode": 1,
                        "beat": 8,
                        "scene_id": "画布场景",
                        "visual_description": "画布里的分镜描述",
                        "detected_identities": ["保留身份"],
                    },
                },
                _skill_image_input(
                    "sketch",
                    image_url="/api/v1/projects/proj_freezone/media/freezone/sketch.png",
                    slot_kind="sketch",
                ),
                _skill_image_input(
                    "identity",
                    node_id="identity_keep",
                    image_url="/api/v1/projects/proj_freezone/media/assets/identity_keep.png",
                    slot_kind="identity",
                )
                | {"reference_target": {"kind": "identity", "identity_id": "保留身份"}},
                _skill_image_input(
                    "identity",
                    node_id="identity_stale",
                    image_url="/api/v1/projects/proj_freezone/media/assets/identity_stale.png",
                    slot_kind="identity",
                )
                | {"reference_target": {"kind": "identity", "identity_id": "过期身份"}},
            ],
        ),
        user={"username": "admin"},
    )

    config = captured["payload"]["config"]
    assert [item["identity_id"] for item in config["canvas_identity_refs"]] == ["保留身份"]
    assert config["canvas_identity_refs"][0]["image_path"].endswith("/assets/identity_keep.png")


@pytest.mark.asyncio
async def test_skill_run_frame_uses_sketch_aspect_ratio_and_quality(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    captured: dict = {}

    async def fake_make_sqlite_store_for_context(_ctx):
        return _FakeContextBeatStore()

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        captured["payload"] = kwargs.get("payload") or {}
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_frame_landscape"),
            backend="celery",
            queue="node.node_a.default",
        )

    monkeypatch.setattr(
        freezone_routes, "make_sqlite_store_for_context", fake_make_sqlite_store_for_context
    )
    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))
    _write_image(project_dir / "freezone" / "sketch.png", size=(1600, 900))

    await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="freezone.frame_from_context",
        body=SkillRunRequest(
            skill_node_id="skill_frame",
            canvas_id="canvas_a",
            parameters={"aspect_ratio": "2:3", "quality": "high"},
            resolved_inputs=[
                _skill_beat_input(),
                _skill_image_input(
                    "sketch",
                    image_url="/api/v1/projects/proj_freezone/media/freezone/sketch.png",
                    slot_kind="sketch",
                ),
            ],
        ),
        user={"username": "admin"},
    )

    assert captured["task_type"] == "mainline_frame_from_context"
    assert captured["payload"]["mode_key"] == "1x1_16-9"
    assert captured["payload"]["config"]["mode_key"] == "1x1_16-9"
    assert captured["payload"]["config"]["aspect_ratio"] == "16:9"
    assert captured["payload"]["config"]["image_quality"] == "high"


def _patch_frame_enqueue_recorder(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    enqueued: list[dict] = []

    async def fake_make_sqlite_store_for_context(_ctx):
        return _FakeContextBeatStore()

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        enqueued.append(kwargs)
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_frame_preflight"),
            backend="celery",
            queue="node.node_a.default",
        )

    monkeypatch.setattr(
        freezone_routes, "make_sqlite_store_for_context", fake_make_sqlite_store_for_context
    )
    monkeypatch.setattr(
        freezone_routes,
        "get_task_backend",
        lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task),
    )
    return enqueued


@pytest.mark.asyncio
async def test_skill_run_frame_rejects_beat_without_identity_detection_before_enqueue(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    enqueued = _patch_frame_enqueue_recorder(monkeypatch)
    _write_image(project_dir / "freezone" / "sketch.png", size=(800, 1200))
    beat_input = _skill_beat_input()
    beat_input["beat_context"].pop("detected_identities")

    with pytest.raises(freezone_routes.HTTPException) as exc:
        await freezone_routes.freezone_skill_run(
            project="proj_freezone",
            skill_id="freezone.frame_from_context",
            body=SkillRunRequest(
                skill_node_id="skill_frame",
                canvas_id="canvas_a",
                resolved_inputs=[
                    beat_input,
                    _skill_image_input("sketch", slot_kind="sketch"),
                ],
            ),
            user={"username": "admin"},
        )

    assert exc.value.status_code == 422
    assert exc.value.detail["code"] == "render_identity_detection_required"
    assert "AI 检测" in exc.value.detail["message"]
    assert "#8" in exc.value.detail["message"]
    assert enqueued == []


@pytest.mark.asyncio
async def test_skill_run_standalone_frame_rejects_missing_identities_with_node_hint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    _write_canvas_with_node(
        tmp_path,
        "canvas_a",
        {"id": "skill_frame", "type": "skillNode", "data": {"preset_managed": True}},
    )
    enqueued = _patch_frame_enqueue_recorder(monkeypatch)
    _write_image(project_dir / "freezone" / "sketch.png", size=(800, 1200))
    beat_input = _standalone_skill_beat_input()
    beat_input["beat_context"]["detected_identities"] = []

    with pytest.raises(freezone_routes.HTTPException) as exc:
        await freezone_routes.freezone_skill_run(
            project="proj_freezone",
            skill_id="freezone.frame_from_context",
            body=SkillRunRequest(
                skill_node_id="skill_frame",
                canvas_id="canvas_a",
                resolved_inputs=[
                    beat_input,
                    _skill_image_input("sketch", slot_kind="sketch"),
                ],
            ),
            user={"username": "admin"},
        )

    assert exc.value.status_code == 422
    assert exc.value.detail["code"] == "render_identity_detection_required"
    message = exc.value.detail["message"]
    assert "镜头上下文" in message
    assert "无角色出场" in message
    assert "AI 检测" not in message
    assert "#0" not in message
    assert enqueued == []


@pytest.mark.asyncio
async def test_skill_run_standalone_frame_accepts_no_character_marker_at_beat_zero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    _write_canvas_with_node(
        tmp_path,
        "canvas_a",
        {"id": "skill_frame", "type": "skillNode", "data": {"preset_managed": True}},
    )
    enqueued = _patch_frame_enqueue_recorder(monkeypatch)
    _write_image(project_dir / "freezone" / "sketch.png", size=(800, 1200))
    beat_input = _standalone_skill_beat_input()
    beat_input["beat_context"]["visual_description"] = "雨夜便利店门口，空无一人。"
    beat_input["beat_context"]["detected_identities"] = [NO_CHARACTER_MARKER]

    await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="freezone.frame_from_context",
        body=SkillRunRequest(
            skill_node_id="skill_frame",
            canvas_id="canvas_a",
            resolved_inputs=[
                beat_input,
                _skill_image_input("sketch", slot_kind="sketch"),
            ],
        ),
        user={"username": "admin"},
    )

    assert len(enqueued) == 1
    beat = enqueued[0]["payload"]["config"]["beats"][0]
    assert beat["beat_number"] == 0
    assert beat["detected_identities"] == [NO_CHARACTER_MARKER]


@pytest.mark.asyncio
async def test_skill_run_scene_360_uses_reverse_master_and_scene_slot_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    ctx = _project_ctx(tmp_path)
    captured: dict = {}

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        captured["payload"] = kwargs.get("payload") or {}
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_scene_360"),
            backend="celery",
            queue=f"node.node_a.{kwargs['queue_kind']}",
        )

    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))
    monkeypatch.setattr(freezone_routes, "_new_job_id", lambda: "job_scene_360")
    master = project_dir / "assets" / "scenes" / "小区" / "master.png"
    reverse = project_dir / "assets" / "scenes" / "小区" / "reverse.png"
    _write_image(master)
    _write_image(reverse)

    response = await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="freezone.scene_360",
        body=SkillRunRequest(
            skill_node_id="skill_scene",
            canvas_id="canvas_a",
            resolved_inputs=[
                {
                    "role": "scene",
                    "node_id": "scene_prompt",
                    "node_type": "textAnnotationNode",
                    "text": "画布输入的 360 场景提示词",
                    "media_kind": "text",
                },
                {
                    "role": "scene_master",
                    "node_id": "scene_master_node",
                    "node_type": "imageGenNode",
                    "image_url": "/assets/scenes/小区/master.png",
                    "slot_target": {"kind": "scene_master", "scene_id": "小区"},
                },
                _skill_image_input(
                    "scene_reverse_master",
                    image_url=(
                        "/api/v1/projects/proj_freezone/media/assets/scenes/小区/reverse.png"
                    ),
                    slot_kind="scene_reverse_master",
                ),
            ],
        ),
        user={"username": "admin"},
    )

    assert response.run_id.startswith("stage_asset:")
    assert captured["task_type"] == "stage_asset"
    assert captured["payload"]["scene_name"] == "小区"
    assert captured["payload"]["step"] == "pano_from_master"
    assert captured["payload"]["params"]["provider"] == "newapi"
    assert captured["payload"]["params"]["model"] == NEWAPI_IMAGE_MODEL
    assert resolve_scene_360_image_model(
        provider=captured["payload"]["params"]["provider"],
        model=captured["payload"]["params"]["model"],
    ) == NEWAPI_IMAGE_MODEL
    assert captured["payload"]["params"]["image_size"] == "2K"
    assert captured["payload"]["params"]["update_manifest"] is False
    assert captured["payload"]["params"]["master_path"].endswith("/assets/scenes/小区/master.png")
    assert captured["payload"]["params"]["reverse_master_path"].endswith(
        "/assets/scenes/小区/reverse.png"
    )
    assert "画布输入的 360 场景提示词" in captured["payload"]["params"]["description"]

    pano = (
        project_dir
        / "freezone"
        / "_outputs"
        / "mainline_scene_360"
        / "job_scene_360"
        / "pano_360.png"
    )
    _write_image(pano)
    get_task_manager().complete_task_for_project(
        ctx,
        "stage_asset",
        0,
        scope=response.job_id,
        result={"output_path": str(pano)},
    )
    result = await freezone_routes.freezone_skill_run_result(
        project="proj_freezone",
        run_id=response.run_id,
        user={"username": "admin"},
    )

    assert result.outputs[0].role == "scene_360_candidate"
    assert result.outputs[0].slot_target == {
        "kind": "scene_director_pano_360",
        "scene_id": "小区",
    }
    assert result.outputs[0].pushable is True
    assert urlsplit(result.outputs[0].image_url or "").path.endswith(
        "/freezone/_outputs/mainline_scene_360/job_scene_360/pano_360.png"
    )
    assert pano.exists()


@pytest.mark.asyncio
async def test_skill_run_scene_360_requires_scene_master_scene_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    master = project_dir / "assets" / "scenes" / "小区" / "master.png"
    _write_image(master)

    async def fake_enqueue_project_task(_ctx: ProjectContext, **_kwargs):
        raise AssertionError("scene_360 must fail before dispatch without explicit scene_id")

    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))

    with pytest.raises(freezone_routes.HTTPException) as exc:
        await freezone_routes.freezone_skill_run(
            project="proj_freezone",
            skill_id="freezone.scene_360",
            body=SkillRunRequest(
                skill_node_id="skill_scene",
                canvas_id="canvas_a",
                resolved_inputs=[
                    _skill_image_input(
                        "scene_master",
                        image_url="/assets/scenes/小区/master.png",
                        slot_kind="scene_master",
                    ),
                ],
            ),
            user={"username": "admin"},
        )

    assert exc.value.status_code == 422
    assert exc.value.detail["code"] == "skill_scene_master_missing_scene_id"


@pytest.mark.asyncio
async def test_skill_run_scene_360_infers_scene_id_from_mainline_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    captured: dict = {}

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        captured["payload"] = kwargs.get("payload") or {}
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_scene_360"),
            backend="celery",
            queue=f"node.node_a.{kwargs['queue_kind']}",
        )

    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))
    monkeypatch.setattr(freezone_routes, "_new_job_id", lambda: "job_scene_360")
    master = project_dir / "assets" / "scenes" / "小区" / "master.png"
    _write_image(master)

    await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="freezone.scene_360",
        body=SkillRunRequest(
            skill_node_id="skill_scene",
            canvas_id="canvas_a",
            resolved_inputs=[
                {
                    "role": "scene_master",
                    "node_id": "scene_master_node",
                    "node_type": "imageGenNode",
                    "image_url": "/assets/scenes/小区/master.png",
                    "mainline_context": [
                        {
                            "kind": "scene",
                            "sceneId": "小区",
                            "role": "scene_master",
                            "projectId": "proj_freezone",
                        }
                    ],
                },
            ],
        ),
        user={"username": "admin"},
    )

    assert captured["task_type"] == "stage_asset"
    assert captured["payload"]["scene_name"] == "小区"
    assert captured["payload"]["params"]["master_path"].endswith("/assets/scenes/小区/master.png")


@pytest.mark.asyncio
async def test_preset_managed_scene_360_auto_commits_to_canonical_slot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    ctx = _project_ctx(tmp_path)
    captured: dict = {}

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        captured["payload"] = kwargs.get("payload") or {}
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_scene_360"),
            backend="celery",
            queue=f"node.node_a.{kwargs['queue_kind']}",
        )

    monkeypatch.setattr(freezone_routes, "get_task_backend", lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task))
    _write_canvas_with_node(
        tmp_path,
        "canvas_a",
        {"id": "skill_scene", "type": "skillNode", "data": {"preset_managed": True}},
    )
    master = project_dir / "assets" / "scenes" / "小区" / "master.png"
    reverse = project_dir / "assets" / "scenes" / "小区" / "reverse.png"
    _write_image(master)
    _write_image(reverse)

    response = await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="freezone.scene_360",
        body=SkillRunRequest(
            skill_node_id="skill_scene",
            canvas_id="canvas_a",
            resolved_inputs=[
                {
                    "role": "scene_master",
                    "node_id": "scene_master_node",
                    "node_type": "imageGenNode",
                    "image_url": "/assets/scenes/小区/master.png",
                    "slot_target": {"kind": "scene_master", "scene_id": "小区"},
                },
                {
                    "role": "scene_reverse_master",
                    "node_id": "scene_reverse_node",
                    "node_type": "imageGenNode",
                    "image_url": "/assets/scenes/小区/reverse.png",
                    "slot_target": {"kind": "scene_reverse_master", "scene_id": "小区"},
                },
            ],
        ),
        user={"username": "admin"},
    )

    assert captured["task_type"] == "stage_asset"
    assert captured["payload"]["params"]["update_manifest"] is True
    assert captured["payload"]["params"]["artifact_dir"] == ""

    pano = project_dir / "director_worlds" / "小区" / "v1" / "pano_360.png"
    _write_image(pano)
    get_task_manager().complete_task_for_project(
        ctx,
        "stage_asset",
        0,
        scope=response.job_id,
        result={"pano_path": str(pano)},
    )
    result = await freezone_routes.freezone_skill_run_result(
        project="proj_freezone",
        run_id=response.run_id,
        user={"username": "admin"},
    )

    assert result.outputs[0].pushable is False
    assert result.outputs[0].committed is True
    assert unquote(urlsplit(result.outputs[0].image_url or "").path).endswith(
        "/director_worlds/小区/v1/pano_360.png"
    )


@pytest.mark.asyncio
async def test_skill_result_uses_task_result_dict_output_url(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novelvideo.task_state import TaskState

    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    run_id = "freezone_gen:job_result_dict"
    freezone_routes._write_skill_run_metadata(
        project_dir,
        run_id,
        {
            "run_id": run_id,
            "skill_id": "freezone.sketch_from_context",
            "status": "queued",
            "task_type": "freezone_gen",
            "job_id": "job_result_dict",
            "task_key": "task:freezone_gen:project:proj_freezone:0:job_result_dict",
            "output": {
                "role": "current_sketch_candidate",
                "media_type": "image",
                "node_type": "imageGenNode",
                "pushable": True,
            },
        },
    )

    class FakeTaskManager:
        def get_task_for_project(self, *_args, **_kwargs):
            return TaskState(
                task_id="task_1",
                task_type="freezone_gen",
                status="completed",
                result={"output_url": "/static/admin/demo/freezone/_outputs/custom.webp"},
            )

    monkeypatch.setattr(freezone_routes, "get_task_manager", lambda: FakeTaskManager())

    result = await freezone_routes.freezone_skill_run_result(
        project="proj_freezone",
        run_id=run_id,
        user={"username": "admin"},
    )

    assert result.status == "done"
    assert result.outputs[0].image_url == "/static/admin/demo/freezone/_outputs/custom.webp"


@pytest.mark.asyncio
async def test_skill_result_falls_back_to_known_output_suffixes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    ctx = _project_ctx(tmp_path)
    run_id = "freezone_edit:job_result_webp"
    freezone_routes._write_skill_run_metadata(
        project_dir,
        run_id,
        {
            "run_id": run_id,
            "skill_id": "freezone.frame_from_context",
            "status": "queued",
            "task_type": "freezone_edit",
            "job_id": "job_result_webp",
            "task_key": "task:freezone_edit:project:proj_freezone:0:job_result_webp",
            "output": {
                "role": "current_frame_candidate",
                "media_type": "image",
                "node_type": "imageGenNode",
                "pushable": True,
            },
        },
    )
    _write_image(project_dir / "freezone" / "_outputs" / "freezone_edit" / "job_result_webp.webp")

    get_task_manager().create_task_for_project(
        ctx,
        "freezone_edit",
        0,
        scope="job_result_webp",
        status="running",
    )
    pending = await freezone_routes.freezone_skill_run_result(
        project="proj_freezone",
        run_id=run_id,
        user={"username": "admin"},
    )

    assert pending.status == "running"
    assert pending.outputs == []

    get_task_manager().complete_task_for_project(
        ctx,
        "freezone_edit",
        0,
        scope="job_result_webp",
        result={},
    )
    result = await freezone_routes.freezone_skill_run_result(
        project="proj_freezone",
        run_id=run_id,
        user={"username": "admin"},
    )

    assert result.status == "done"
    assert result.outputs
    assert urlsplit(result.outputs[0].image_url or "").path.endswith(
        "/freezone/_outputs/freezone_edit/job_result_webp.webp"
    )


@pytest.mark.asyncio
async def test_skill_result_normalizes_nested_outputs_from_task_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novelvideo.task_state import TaskState

    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    run_id = "freezone_edit:job_nested_outputs"
    freezone_routes._write_skill_run_metadata(
        project_dir,
        run_id,
        {
            "run_id": run_id,
            "skill_id": "freezone.frame_from_context",
            "status": "queued",
            "task_type": "freezone_edit",
            "job_id": "job_nested_outputs",
            "task_key": "task:freezone_edit:project:proj_freezone:0:job_nested_outputs",
            "output": {
                "role": "current_frame_candidate",
                "media_type": "image",
                "node_type": "imageGenNode",
                "pushable": True,
            },
        },
    )

    class FakeTaskManager:
        def get_task_for_project(self, *_args, **_kwargs):
            return TaskState(
                task_id="task_nested",
                task_type="freezone_edit",
                status="completed",
                result={
                    "outputs": [
                        {
                            "role": "current_frame_candidate",
                            "media_type": "image",
                            "node_type": "imageGenNode",
                            "pushable": True,
                            "image_url": "/static/admin/demo/freezone/_outputs/nested.png",
                        },
                        {
                            "role": "review_report",
                            "media_type": "text",
                            "node_type": "textAnnotationNode",
                            "pushable": False,
                            "text": "looks consistent",
                        },
                    ]
                },
            )

    monkeypatch.setattr(freezone_routes, "get_task_manager", lambda: FakeTaskManager())

    result = await freezone_routes.freezone_skill_run_result(
        project="proj_freezone",
        run_id=run_id,
        user={"username": "admin"},
    )

    assert result.status == "done"
    assert [output.role for output in result.outputs] == [
        "current_frame_candidate",
        "review_report",
    ]
    assert result.outputs[0].image_url == "/static/admin/demo/freezone/_outputs/nested.png"
    assert result.outputs[1].text == "looks consistent"


@pytest.mark.asyncio
async def test_skill_result_normalizes_output_path_from_task_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novelvideo.task_state import TaskState

    project_dir, _output_dir = _patch_freezone_project(monkeypatch, tmp_path)
    output_path = project_dir / "freezone" / "_outputs" / "custom" / "path_only.webp"
    _write_image(output_path)
    run_id = "freezone_edit:job_output_path"
    freezone_routes._write_skill_run_metadata(
        project_dir,
        run_id,
        {
            "run_id": run_id,
            "skill_id": "freezone.frame_from_context",
            "status": "queued",
            "task_type": "freezone_edit",
            "job_id": "job_output_path",
            "task_key": "task:freezone_edit:project:proj_freezone:0:job_output_path",
            "output": {
                "role": "current_frame_candidate",
                "media_type": "image",
                "node_type": "imageGenNode",
                "pushable": True,
            },
        },
    )

    class FakeTaskManager:
        def get_task_for_project(self, *_args, **_kwargs):
            return TaskState(
                task_id="task_path",
                task_type="freezone_edit",
                status="completed",
                result={"output_path": str(output_path)},
            )

    monkeypatch.setattr(freezone_routes, "get_task_manager", lambda: FakeTaskManager())

    result = await freezone_routes.freezone_skill_run_result(
        project="proj_freezone",
        run_id=run_id,
        user={"username": "admin"},
    )

    assert result.status == "done"
    assert urlsplit(result.outputs[0].image_url or "").path.endswith(
        "/freezone/_outputs/custom/path_only.webp"
    )


@pytest.mark.asyncio
async def test_agent_review_frame_returns_text_output_in_skill_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_freezone_project(monkeypatch, tmp_path)

    response = await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="agent.review_frame",
        body=SkillRunRequest(
            skill_node_id="skill_review",
            canvas_id="canvas_a",
            resolved_inputs=[
                _skill_beat_input(),
                _skill_image_input(
                    "frame",
                    image_url="/api/v1/projects/proj_freezone/media/freezone/frame.png",
                    slot_kind="frame",
                ),
            ],
        ),
        user={"username": "admin"},
    )
    result = await freezone_routes.freezone_skill_run_result(
        project="proj_freezone",
        run_id=response.run_id,
        user={"username": "admin"},
    )

    assert response.status == "completed"
    assert result.status == "done"
    assert result.outputs[0].role == "review_report"
    assert result.outputs[0].media_type == "text"
    assert result.outputs[0].node_type == "textAnnotationNode"
    assert result.outputs[0].pushable is False
    assert "Episode 1, Beat 8" in (result.outputs[0].text or "")


@pytest.mark.asyncio
async def test_agent_review_frame_uses_injected_reviewer_text_in_skill_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_freezone_project(monkeypatch, tmp_path)
    prompts: list[str] = []

    def fake_reviewer(prompt: str) -> str:
        prompts.append(prompt)
        return "patched agent frame review"

    monkeypatch.setattr(freezone_routes, "_agent_review_frame_reviewer", fake_reviewer)

    response = await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="agent.review_frame",
        body=SkillRunRequest(
            skill_node_id="skill_review",
            canvas_id="canvas_a",
            resolved_inputs=[
                _skill_beat_input(),
                _skill_image_input(
                    "frame",
                    node_id="frame_node",
                    image_url="/api/v1/projects/proj_freezone/media/freezone/frame.png",
                    slot_kind="frame",
                ),
            ],
        ),
        user={"username": "admin"},
    )
    result = await freezone_routes.freezone_skill_run_result(
        project="proj_freezone",
        run_id=response.run_id,
        user={"username": "admin"},
    )

    assert result.status == "done"
    assert result.outputs[0].role == "review_report"
    assert result.outputs[0].media_type == "text"
    assert result.outputs[0].node_type == "textAnnotationNode"
    assert result.outputs[0].pushable is False
    assert result.outputs[0].text == "patched agent frame review"
    assert prompts


@pytest.mark.asyncio
async def test_skill_run_reuses_response_for_same_idempotency_key_and_request(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_freezone_project(monkeypatch, tmp_path)
    prompts: list[str] = []

    def fake_reviewer(prompt: str) -> str:
        prompts.append(prompt)
        return f"review #{len(prompts)}"

    monkeypatch.setattr(freezone_routes, "_agent_review_frame_reviewer", fake_reviewer)

    def request() -> SkillRunRequest:
        return SkillRunRequest(
            skill_node_id="skill_review",
            canvas_id="canvas_a",
            idempotency_key="client-submit-1",
            resolved_inputs=[
                _skill_beat_input(),
                _skill_image_input(
                    "frame",
                    node_id="frame_node",
                    image_url="/api/v1/projects/proj_freezone/media/freezone/frame.png",
                    slot_kind="frame",
                ),
            ],
        )

    first = await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="agent.review_frame",
        body=request(),
        user={"username": "admin"},
    )
    second = await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="agent.review_frame",
        body=request(),
        user={"username": "admin"},
    )

    assert second.run_id == first.run_id
    assert len(prompts) == 1
    events = _read_canvas_events(tmp_path / "project", "canvas_a")
    skill_events = [event for event in events if event["event_type"] == "skill.run_completed"]
    assert len(skill_events) == 1
    assert skill_events[0]["payload"]["skill_id"] == "agent.review_frame"
    assert skill_events[0]["payload"]["run_id"] == first.run_id


@pytest.mark.asyncio
async def test_skill_run_rejects_same_idempotency_key_with_different_request(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_freezone_project(monkeypatch, tmp_path)

    base = SkillRunRequest(
        skill_node_id="skill_review",
        canvas_id="canvas_a",
        idempotency_key="client-submit-conflict",
        resolved_inputs=[
            _skill_beat_input(),
            _skill_image_input(
                "frame",
                node_id="frame_node_a",
                image_url="/api/v1/projects/proj_freezone/media/freezone/frame-a.png",
                slot_kind="frame",
            ),
        ],
    )
    conflict = SkillRunRequest(
        skill_node_id="skill_review",
        canvas_id="canvas_a",
        idempotency_key="client-submit-conflict",
        resolved_inputs=[
            _skill_beat_input(),
            _skill_image_input(
                "frame",
                node_id="frame_node_b",
                image_url="/api/v1/projects/proj_freezone/media/freezone/frame-b.png",
                slot_kind="frame",
            ),
        ],
    )

    await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="agent.review_frame",
        body=base,
        user={"username": "admin"},
    )
    with pytest.raises(freezone_routes.HTTPException) as exc:
        await freezone_routes.freezone_skill_run(
            project="proj_freezone",
            skill_id="agent.review_frame",
            body=conflict,
            user={"username": "admin"},
        )

    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "skill_run_idempotency_conflict"
    assert exc.value.detail["category"] == "conflict"
    assert exc.value.detail["retryable"] is False


@pytest.mark.asyncio
async def test_skill_run_without_idempotency_key_runs_each_request(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_freezone_project(monkeypatch, tmp_path)
    prompts: list[str] = []

    def fake_reviewer(prompt: str) -> str:
        prompts.append(prompt)
        return f"review #{len(prompts)}"

    monkeypatch.setattr(freezone_routes, "_agent_review_frame_reviewer", fake_reviewer)
    request = SkillRunRequest(
        skill_node_id="skill_review",
        canvas_id="canvas_a",
        resolved_inputs=[
            _skill_beat_input(),
            _skill_image_input(
                "frame",
                image_url="/api/v1/projects/proj_freezone/media/freezone/frame.png",
                slot_kind="frame",
            ),
        ],
    )

    first = await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="agent.review_frame",
        body=request,
        user={"username": "admin"},
    )
    second = await freezone_routes.freezone_skill_run(
        project="proj_freezone",
        skill_id="agent.review_frame",
        body=request,
        user={"username": "admin"},
    )

    assert second.run_id != first.run_id
    assert len(prompts) == 2
    assert "Episode: 1" in prompts[0]
    assert "Beat: 8" in prompts[0]
    assert "frame_node" in prompts[0]


@pytest.mark.asyncio
async def test_get_node_generation_history_uses_project_context_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novelvideo.freezone.history import append_generation_history

    ctx = _project_ctx(tmp_path)
    project_dir = ctx.output_dir

    append_generation_history(
        project_dir=project_dir,
        canvas_id="canvas_a",
        node_id="node_a",
        record={
            "id": "freezone_gen:job_1",
            "task_type": "freezone_gen",
            "task_key": "task:freezone_gen:project:proj_freezone:0:job_1",
            "job_id": "job_1",
            "status": "completed",
            "media_type": "image",
        },
    )

    async def fake_resolve_freezone_project(*_args, **_kwargs):
        return ctx, "admin", "demo", project_dir, str(project_dir)

    def fail_get_project_dir(*_args, **_kwargs):
        raise AssertionError("legacy project path should not be used")

    monkeypatch.setattr(freezone_routes, "_resolve_freezone_project", fake_resolve_freezone_project)
    monkeypatch.setattr(freezone_routes, "get_project_dir", fail_get_project_dir, raising=False)

    result = await freezone_routes.get_node_generation_history(
        project="proj_freezone",
        canvas_id="canvas_a",
        node_id="node_a",
        limit=100,
        user={"username": "admin"},
    )

    assert result["data"]["records"][-1]["task_key"] == (
        "task:freezone_gen:project:proj_freezone:0:job_1"
    )
    recorded_at = result["data"]["records"][-1]["recorded_at"]
    assert recorded_at.endswith("Z")
    assert "+08:00" not in recorded_at


@pytest.mark.asyncio
async def test_freezone_image_models_returns_selection_keys(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_freezone_project(monkeypatch, tmp_path, project="58")

    # Selection keys are the fallback when no scoped model catalog is available.
    # Default CE has an official catalog and must not be mistaken for this path.
    async def no_catalog(_media_type: str, *, requester_user_id: str):
        return None

    monkeypatch.setattr(freezone_routes, "_scoped_media_model_catalog", no_catalog)

    result = await freezone_routes.freezone_image_models(
        project="58",
        user={"username": "admin"},
    )

    assert result["ok"] is True
    assert result["data"] == [
        {
            "id": "newapi_gpt_image2",
            "providerId": "newapi",
            "provider": "newapi",
            "apiModel": "newapi_gpt_image2",
            "api_model": "newapi_gpt_image2",
            "label": "LingShan-G2",
        },
        {
            "id": "newapi_nanobanana2",
            "providerId": "newapi",
            "provider": "newapi",
            "apiModel": "newapi_nanobanana2",
            "api_model": "newapi_nanobanana2",
            "label": "LingShan-NB-2",
        },
    ]


@pytest.mark.asyncio
async def test_freezone_image_models_prefers_ee_catalog(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_freezone_project(monkeypatch, tmp_path, project="58")
    catalog = [
        {
            "id": "custom-image",
            "providerId": "huimeng",
            "apiModel": "custom-upstream",
            "label": "Custom Image",
            "resolutionOptions": ["1K", "2K"],
            "ratioOptions": ["1:1", "16:9"],
        }
    ]

    async def fake_catalog(media_type: str) -> list[dict[str, object]]:
        assert media_type == "image"
        return catalog

    monkeypatch.setattr(freezone_routes, "_ee_media_model_catalog", fake_catalog)
    result = await freezone_routes.freezone_image_models(
        project="58",
        user={"username": "admin"},
    )

    assert result == {"ok": True, "data": catalog}


def test_freezone_image_request_defaults_quality_to_medium() -> None:
    request = freezone_routes.FreezoneGenRequest(prompt="test")

    assert request.quality == "medium"


@pytest.mark.asyncio
async def test_freezone_image_models_hides_server_managed_thinking_level(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_freezone_project(monkeypatch, tmp_path, project="58")
    catalog = [
        {
            "id": "custom-image",
            "providerId": "fal",
            "apiModel": "nano-banana-2",
            "request": {
                "endpoint": "images/generations",
                "parameters": [
                    {
                        "key": "thinking_level",
                        "control": "select",
                        "requestPath": "thinking_level",
                        "options": ["low", "medium", "high"],
                        "default": "low",
                    },
                    {
                        "key": "style",
                        "control": "select",
                        "requestPath": "style",
                        "options": ["natural", "vivid"],
                        "default": "natural",
                    },
                ],
            },
        }
    ]

    async def fake_catalog(media_type: str) -> list[dict[str, object]]:
        assert media_type == "image"
        return catalog

    monkeypatch.setattr(freezone_routes, "_ee_media_model_catalog", fake_catalog)

    result = await freezone_routes.freezone_image_models(
        project="58",
        user={"username": "admin"},
    )

    parameters = result["data"][0]["request"]["parameters"]
    assert [parameter["key"] for parameter in parameters] == ["style"]
    assert len(catalog[0]["request"]["parameters"]) == 2


def test_ce_media_catalog_overlay_preserves_unconfigured_defaults() -> None:
    defaults = [
        {
            "catalogId": "default-image",
            "id": "default-image",
            "apiModel": "default-image",
            "label": "Default",
        },
        {
            "catalogId": "other-image",
            "id": "other-image",
            "apiModel": "other-image",
            "label": "Other",
        },
    ]
    configured = [
        {
            "catalogId": "default-image",
            "id": "default-image",
            "apiModel": "default-image",
            "gatewayModel": "custom-upstream",
        },
        {
            "catalogId": "custom-image",
            "id": "custom-image",
            "apiModel": "custom-image",
            "label": "Custom",
        },
    ]

    result = freezone_routes._merge_media_model_catalog_defaults(defaults, configured)

    assert result == [
        {
            "catalogId": "default-image",
            "id": "default-image",
            "apiModel": "default-image",
            "label": "Default",
            "gatewayModel": "custom-upstream",
        },
        {
            "catalogId": "other-image",
            "id": "other-image",
            "apiModel": "other-image",
            "label": "Other",
        },
        {
            "catalogId": "custom-image",
            "id": "custom-image",
            "apiModel": "custom-image",
            "label": "Custom",
        },
    ]


def test_ce_media_catalog_overlay_returns_defaults_without_local_models() -> None:
    defaults = [{"id": "official-image", "apiModel": "official-image"}]

    assert freezone_routes._merge_media_model_catalog_defaults(defaults, []) == defaults


def test_ce_media_catalog_does_not_match_custom_upstream_model_as_catalog_id() -> None:
    defaults = [
        {
            "catalogId": "LingShan-G2",
            "id": "LingShan-G2",
            "gatewayModel": "LingShan-G2",
            "label": "Official",
        }
    ]
    configured = [
        {
            "catalogId": "my-image",
            "id": "my-image",
            "gatewayModel": "LingShan-G2",
            "label": "Custom",
        }
    ]

    result = freezone_routes._merge_media_model_catalog_defaults(defaults, configured)

    assert [entry["catalogId"] for entry in result] == ["LingShan-G2", "my-image"]


@pytest.mark.asyncio
async def test_image_catalog_pixel_floor_is_added_to_execution_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog = [
        {
            "catalogId": "01TESTIMAGECATALOG000000000",
            "id": "custom-image-id",
            "apiModel": "arbitrary-upstream-model",
            "minPixels": 3_686_400,
            "request": {
                "endpoint": "images/generations",
                "parameters": [],
            },
        }
    ]

    async def fake_catalog(media_type: str) -> list[dict[str, object]]:
        assert media_type == "image"
        return catalog

    monkeypatch.setattr(freezone_routes, "_ee_media_model_catalog", fake_catalog)

    schema, values, entry = await freezone_routes._resolve_catalog_request(
        "image",
        "custom-image-id",
        {},
    )

    assert schema["minPixels"] == 3_686_400
    assert values == {}
    assert entry is catalog[0]


@pytest.mark.asyncio
async def test_catalog_request_uses_default_for_server_managed_thinking_level(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog = [
        {
            "id": "custom-image-id",
            "providerId": "fal",
            "apiModel": "nano-banana-2",
            "request": {
                "endpoint": "images/generations",
                "parameters": [
                    {
                        "key": "thinking_level",
                        "control": "select",
                        "requestPath": "thinking_level",
                        "options": ["low", "medium", "high"],
                        "default": "low",
                    },
                    {
                        "key": "style",
                        "control": "select",
                        "requestPath": "style",
                        "options": ["natural", "vivid"],
                        "default": "natural",
                    },
                ],
            },
        }
    ]

    async def fake_catalog(media_type: str) -> list[dict[str, object]]:
        assert media_type == "image"
        return catalog

    monkeypatch.setattr(freezone_routes, "_ee_media_model_catalog", fake_catalog)

    _schema, values, _entry = await freezone_routes._resolve_catalog_request(
        "image",
        "custom-image-id",
        {"thinking_level": "high", "style": "vivid"},
    )

    assert values == {"thinking_level": "low", "style": "vivid"}


@pytest.mark.asyncio
async def test_disabled_or_removed_catalog_model_is_rejected_without_static_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_catalog(media_type: str) -> list[dict[str, object]]:
        assert media_type == "image"
        return []

    monkeypatch.setattr(freezone_routes, "_ee_media_model_catalog", fake_catalog)

    with pytest.raises(HTTPException) as exc_info:
        await freezone_routes._resolve_catalog_request(
            "image",
            "disabled-image-model",
            {},
        )

    assert exc_info.value.status_code == 409
    assert "当前没有可用的图片模型" in str(exc_info.value.detail)


@pytest.mark.asyncio
async def test_catalog_id_resolves_without_breaking_legacy_model_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog = [
        {
            "catalogId": "01TESTCATALOG0000000000000",
            "catalog_id": "01TESTCATALOG0000000000000",
            "id": "newapi_seedance-2.0",
            "apiModel": "newapi_seedance-2.0",
            "gatewayModel": "seedance-2.0",
        }
    ]

    async def fake_catalog(media_type: str) -> list[dict[str, object]]:
        assert media_type == "video"
        return catalog

    monkeypatch.setattr(freezone_routes, "_ee_media_model_catalog", fake_catalog)

    assert (
        await freezone_routes._resolve_catalog_video_backend(
            "01TESTCATALOG0000000000000"
        )
        == "newapi_seedance-2.0"
    )
    assert (
        await freezone_routes._resolve_catalog_video_backend(
            "newapi_seedance-2.0"
        )
        == "newapi_seedance-2.0"
    )


@pytest.mark.asyncio
async def test_freezone_image_models_preserves_empty_ee_catalog(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_freezone_project(monkeypatch, tmp_path, project="58")

    async def fake_catalog(media_type: str) -> list[dict[str, object]]:
        assert media_type == "image"
        return []

    monkeypatch.setattr(freezone_routes, "_ee_media_model_catalog", fake_catalog)
    result = await freezone_routes.freezone_image_models(
        project="58",
        user={"username": "admin"},
    )

    assert result == {"ok": True, "data": []}


@pytest.mark.asyncio
async def test_freezone_job_result_returns_task_error_when_failed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    username = "admin"
    project = "58"
    job_id = "job_failed"

    _patch_freezone_project(monkeypatch, tmp_path, username=username, project=project)

    class FakeTask:
        status = "failed"
        error = "boom"
        logs = ["l1", "l2"]
        current_task = "doing"

    class FakeManager:
        def get_task_for_project(self, ctx, task_type, episode, beat_num=None, scope=None):
            assert ctx.project_id == "proj_freezone"
            assert task_type == "freezone_edit"
            assert episode == 0
            assert scope == job_id
            return FakeTask()

        def get_task(self, task_type, username_, project_, episode, scope=None):
            assert task_type == "freezone_edit"
            assert username_ == username
            assert project_ == project
            assert episode == 0
            assert scope == job_id
            return FakeTask()

    monkeypatch.setattr(freezone_routes, "get_task_manager", lambda: FakeManager())

    result = await freezone_routes.freezone_job_result(
        project=project,
        task_type="freezone_edit",
        job_id=job_id,
        user={"username": username},
    )

    assert result["ok"] is False
    assert result["status"] == "failed"
    assert result["error"] == "boom"
    assert result["logs"] == ["l1", "l2"]


@pytest.mark.asyncio
async def test_freezone_job_result_uses_info_while_running(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    username = "admin"
    project = "58"
    job_id = "job_running"

    _patch_freezone_project(monkeypatch, tmp_path, username=username, project=project)

    class FakeTask:
        status = "running"
        error = None
        logs = []
        current_task = "drawing"

    class FakeManager:
        def get_task_for_project(self, ctx, task_type, episode, beat_num=None, scope=None):
            assert ctx.project_id == "proj_freezone"
            assert task_type == "freezone_edit"
            assert episode == 0
            assert scope == job_id
            return FakeTask()

        def get_task(self, task_type, username_, project_, episode, scope=None):
            assert task_type == "freezone_edit"
            assert username_ == username
            assert project_ == project
            assert episode == 0
            assert scope == job_id
            return FakeTask()

    monkeypatch.setattr(freezone_routes, "get_task_manager", lambda: FakeManager())

    result = await freezone_routes.freezone_job_result(
        project=project,
        task_type="freezone_edit",
        job_id=job_id,
        user={"username": username},
    )

    assert result["ok"] is False
    assert result["status"] == "running"
    assert result["info"] == "job result not yet on disk"
    assert result["current_task"] == "drawing"
    assert "error" not in result


@pytest.mark.asyncio
async def test_freezone_upscale_resolves_original_ratio_before_model_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    username = "admin"
    project = "58"
    project_dir, _output_dir = _patch_freezone_project(
        monkeypatch, tmp_path, username=username, project=project
    )
    source = project_dir / "freezone" / "_uploads" / "sample.png"
    _write_image(source, size=(320, 180))

    captured: dict[str, object] = {}

    monkeypatch.setattr(
        freezone_routes,
        "resolve_static_url_to_path",
        lambda url, _project_dir: source,
    )
    _patch_celery_edit_enqueue(monkeypatch, captured)

    body = freezone_routes.FreezoneUpscaleRequest(
        source_url="/static/admin/58/freezone/_uploads/sample.png",
        scale_factor=2,
        image_size="2K",
        quality="low",
        model="HuiMeng GPT Image 2",
        style=freezone_routes.FreezoneImageStyleConfig(template_id="golden_age"),
        camera=freezone_routes.FreezoneImageCameraConfig(
            camera_body="Panavision DXL2",
            lens="Arri Signature Prime",
            focal_length_mm=35,
            aperture="f/4",
        ),
    )

    result = await freezone_routes.freezone_upscale(
        project=project,
        body=body,
        user={"username": username},
    )

    assert result["ok"] is True
    assert captured["aspect_ratio"] == "16:9"
    assert captured["quality"] == "low"
    assert captured["billing"]["feature_key"] == "freezone.image_edit"
    assert captured["billing"]["operation"] == "upscale"
    assert captured["billing"]["pricing_kind"] == "image"
    assert "黄金时代" in captured["prompt"]
    assert "Panavision DXL2" in captured["prompt"]
    assert "Arri Signature Prime" in captured["prompt"]


@pytest.mark.asyncio
async def test_template_edit_projection_preserves_source_aspect_ratio(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    username = "admin"
    project = "59"
    project_dir, _output_dir = _patch_freezone_project(
        monkeypatch, tmp_path, username=username, project=project
    )
    source = project_dir / "freezone" / "_uploads" / "portrait.png"
    _write_image(source, size=(1080, 1920))

    captured: dict[str, object] = {}
    _patch_celery_edit_enqueue(monkeypatch, captured)

    body = freezone_routes.FreezoneTemplateEditRequest(
        source_url="/static/admin/59/freezone/_uploads/portrait.png",
        mode="image_projection_after_3s",
        image_size="2K",
        model=FREEZONE_DEFAULT_IMAGE_MODEL,
        quality="high",
    )

    result = await freezone_routes.freezone_template_edit(
        project=project,
        body=body,
        user={"username": username},
    )

    assert result["ok"] is True
    assert result["data"]["task_type"] == "freezone_edit"
    assert captured["aspect_ratio"] == "9:16"
    assert captured["quality"] == "high"
    assert captured["billing"]["feature_key"] == "freezone.image_grid"
    assert captured["billing"]["operation"] == "image_projection_after_3s"
    assert captured["billing"]["pricing_kind"] == "image"
    assert "Preserve the source image aspect ratio" in captured["prompt"]
    assert "Within the same frame size" in captured["prompt"]
    assert "different action phase" in captured["prompt"]
    assert "black bars" in captured["prompt"]


@pytest.mark.asyncio
async def test_template_edit_light_correction_preserves_source_aspect_ratio(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    username = "admin"
    project = "59"
    project_dir, _output_dir = _patch_freezone_project(
        monkeypatch, tmp_path, username=username, project=project
    )
    source = project_dir / "freezone" / "_uploads" / "portrait.png"
    _write_image(source, size=(1080, 1920))

    captured: dict[str, object] = {}
    _patch_celery_edit_enqueue(monkeypatch, captured)

    body = freezone_routes.FreezoneTemplateEditRequest(
        source_url="/static/admin/59/freezone/_uploads/portrait.png",
        mode="cinematic_light_correction",
        image_size="2K",
        model=FREEZONE_DEFAULT_IMAGE_MODEL,
    )

    result = await freezone_routes.freezone_template_edit(
        project=project,
        body=body,
        user={"username": username},
    )

    assert result["ok"] is True
    assert captured["aspect_ratio"] == "9:16"
    assert "Preserve the source image aspect ratio" in captured["prompt"]
    assert "black bars" in captured["prompt"]


@pytest.mark.asyncio
async def test_template_edit_story_pitch_four_grid_preserves_source_aspect_ratio(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    username = "admin"
    project = "59"
    project_dir, _output_dir = _patch_freezone_project(
        monkeypatch, tmp_path, username=username, project=project
    )
    source = project_dir / "freezone" / "_uploads" / "portrait.png"
    _write_image(source, size=(1080, 1920))

    captured: dict[str, object] = {}
    _patch_celery_edit_enqueue(monkeypatch, captured)

    body = freezone_routes.FreezoneTemplateEditRequest(
        source_url="/static/admin/59/freezone/_uploads/portrait.png",
        mode="story_pitch_four_grid",
        image_size="2K",
        model=FREEZONE_DEFAULT_IMAGE_MODEL,
    )

    result = await freezone_routes.freezone_template_edit(
        project=project,
        body=body,
        user={"username": username},
    )

    assert result["ok"] is True
    assert captured["aspect_ratio"] == "9:16"
    assert "Each cell must preserve the source image aspect ratio" in captured["prompt"]


@pytest.mark.asyncio
async def test_template_edit_multi_camera_grid_preserves_source_aspect_ratio(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    username = "admin"
    project = "59"
    project_dir, _output_dir = _patch_freezone_project(
        monkeypatch, tmp_path, username=username, project=project
    )
    source = project_dir / "freezone" / "_uploads" / "portrait.png"
    _write_image(source, size=(1080, 1920))

    captured: dict[str, object] = {}
    _patch_celery_edit_enqueue(monkeypatch, captured)

    body = freezone_routes.FreezoneTemplateEditRequest(
        source_url="/static/admin/59/freezone/_uploads/portrait.png",
        mode="multi_camera_nine_grid",
        image_size="2K",
        model=FREEZONE_DEFAULT_IMAGE_MODEL,
    )

    result = await freezone_routes.freezone_template_edit(
        project=project,
        body=body,
        user={"username": username},
    )

    assert result["ok"] is True
    assert captured["aspect_ratio"] == "9:16"
    assert "Each cell must preserve the source image aspect ratio" in captured["prompt"]


@pytest.mark.asyncio
async def test_template_edit_storyboard_25_grid_preserves_source_aspect_ratio(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    username = "admin"
    project = "59"
    project_dir, _output_dir = _patch_freezone_project(
        monkeypatch, tmp_path, username=username, project=project
    )
    source = project_dir / "freezone" / "_uploads" / "portrait.png"
    _write_image(source, size=(1080, 1920))

    captured: dict[str, object] = {}
    _patch_celery_edit_enqueue(monkeypatch, captured)

    body = freezone_routes.FreezoneTemplateEditRequest(
        source_url="/static/admin/59/freezone/_uploads/portrait.png",
        mode="storyboard_25_grid",
        image_size="2K",
        model=FREEZONE_DEFAULT_IMAGE_MODEL,
    )

    result = await freezone_routes.freezone_template_edit(
        project=project,
        body=body,
        user={"username": username},
    )

    assert result["ok"] is True
    assert captured["aspect_ratio"] == "9:16"
    assert "Each cell must preserve the source image aspect ratio" in captured["prompt"]


# ---------------------------------------------------------------------------
# C2: preset_managed explicit field + _is_preset_managed_canvas_node
# ---------------------------------------------------------------------------


def test_all_preset_node_factories_emit_preset_managed_true() -> None:
    """Every `_*_node` factory in `freezone/presets.py` must stamp
    `data.preset_managed = True` so `_is_preset_managed_canvas_node` can rely
    on explicit ownership only.
    """
    from novelvideo.freezone.presets import (
        _asset_image_node,
        _beat_context_node,
        _image_gen_node,
        _pano_360_viewer_node,
        _prompt_text_node,
        _skill_node,
        _text_node,
        _three_d_world_node,
        _upload_node,
    )

    beat_ctx = [{"kind": "beat", "projectId": "p", "episode": 1, "beat": 3}]
    nodes = [
        _text_node("t1", 0, 0, "L", "C"),
        _beat_context_node("b1", 0, 0, "L", "C", mainline_context=beat_ctx),
        _upload_node("u1", 0, 0, {"url": "/x.png", "role": "ref"}),
        _pano_360_viewer_node("p1", 0, 0, {"url": "/p.jpg"}),
        _three_d_world_node("d1", 0, 0, {"url": "/x.ply", "rel_path": "x.ply"}),
        _image_gen_node("g1", 0, 0, "L", "p"),
        _asset_image_node("a1", 0, 0, {"url": "/a.png", "role": "scene_master"}),
        _prompt_text_node("pt1", 0, 0, "L", "p"),
        _skill_node("s1", 0, 0, skill_id="freezone.sketch_from_context", display_name="Skill"),
    ]
    for node in nodes:
        assert (
            node["data"].get("preset_managed") is True
        ), f"factory output {node['id']} (type={node.get('type')}) missing preset_managed"


def test_is_preset_managed_canvas_node_prefers_explicit_field() -> None:
    """Explicit `preset_managed === True` is the ownership source of truth."""
    from novelvideo.api.routes.freezone import _is_preset_managed_canvas_node

    explicit = {"data": {"preset_managed": True, "user_spawned": True}}
    assert _is_preset_managed_canvas_node(explicit) is True


def test_is_preset_managed_canvas_node_requires_explicit_preset_flag() -> None:
    """Only the explicit current protocol grants preset ownership."""
    from novelvideo.api.routes.freezone import _is_preset_managed_canvas_node

    assert _is_preset_managed_canvas_node({"data": {"workflow_kind": "mainline"}}) is False
    assert _is_preset_managed_canvas_node({"data": {"workflow_kind": "mainline_slot"}}) is False
    assert (
        _is_preset_managed_canvas_node({"data": {"__freezone_source": {"kind": "beat_context"}}})
        is False
    )
    assert (
        _is_preset_managed_canvas_node(
            {
                "data": {
                    "__freezone_source": {
                        "kind": "scene",
                        "role": "scene_director_pano_360",
                    }
                }
            }
        )
        is False
    )
    assert (
        _is_preset_managed_canvas_node(
            {
                "data": {
                    "__freezone_source": {
                        "kind": "director",
                        "role": "scene_3gs_pano_ply",
                    }
                }
            }
        )
        is False
    )
    assert (
        _is_preset_managed_canvas_node(
            {"data": {"mainline_role": "context", "mainline_context": [{"kind": "beat"}]}}
        )
        is False
    )

    assert _is_preset_managed_canvas_node({"data": {"user_spawned": True}}) is False
    assert _is_preset_managed_canvas_node({"data": {}}) is False
    assert _is_preset_managed_canvas_node({"data": "not-a-dict"}) is False


def test_is_preset_managed_canvas_node_does_not_guess_from_mainline_context_only() -> None:
    """A legacy user node may carry mainline_context as provenance.

    That context alone is not enough to prove preset ownership; otherwise a
    restore refresh can delete user-created nodes that predate user_spawned.
    """
    from novelvideo.api.routes.freezone import _is_preset_managed_canvas_node

    assert (
        _is_preset_managed_canvas_node(
            {"data": {"imageUrl": "/dragged.png", "mainline_context": [{"kind": "beat"}]}}
        )
        is False
    )


def test_is_preset_managed_canvas_node_explicit_false_falls_through() -> None:
    """`preset_managed: False` is not preset ownership."""
    from novelvideo.api.routes.freezone import _is_preset_managed_canvas_node

    assert (
        _is_preset_managed_canvas_node(
            {"data": {"preset_managed": False, "workflow_kind": "mainline"}}
        )
        is False
    )


def _beat_skill_emit_payload(
    *,
    detected_identities: list[str] | None = None,
    detected_props: list[str] | None = None,
) -> dict:
    identity_ids = (
        detected_identities if detected_identities is not None else ["男青年_default", "男青年"]
    )
    prop_ids = detected_props if detected_props is not None else ["账单"]
    prop_id = prop_ids[0] if prop_ids else "账单"
    context = {
        "scope": "beat",
        "username": "admin",
        "project": "demo",
        "project_dir": "/tmp/project",
        "episode": 1,
        "beat": 8,
        "primary_slot": "render",
        "sketch_aspect_ratio": "2:3",
        "beat_data": {
            "beat_number": 8,
            "narration_segment": "男青年盯着桌上的账单。",
            "visual_description": "男青年坐在拉面馆木桌前。",
            "scene_ref": {"scene_id": "兰州拉面馆"},
            "detected_identities": identity_ids,
            "detected_props": prop_ids,
        },
        "refs": [
            {
                "kind": "sketch",
                "role": "current_sketch",
                "label": "当前草图",
                "rel_path": "sketches/ep001/beat_08.png",
                "url": "/static/admin/demo/sketches/ep001/beat_08.png",
                "exists": True,
                "media_type": "image",
                "aspect_ratio": "2:3",
                "meta": {"episode": 1, "beat": 8},
            },
            {
                "kind": "frame",
                "role": "current_frame",
                "label": "当前分镜",
                "rel_path": "frames/ep001/beat_08.png",
                "url": "/static/admin/demo/frames/ep001/beat_08.png",
                "exists": True,
                "media_type": "image",
                "aspect_ratio": "2:3",
                "meta": {"episode": 1, "beat": 8},
            },
            {
                "kind": "director",
                "role": "selected_background",
                "label": "当前背景 · Beat 8",
                "rel_path": "director_control_frames/ep001/beat_08/selected_background.png",
                "url": (
                    "/static/admin/demo/"
                    "director_control_frames/ep001/beat_08/selected_background.png"
                ),
                "exists": True,
                "media_type": "image",
                "aspect_ratio": "16:9",
                "meta": {"episode": 1, "beat": 8},
            },
            {
                "kind": "director",
                "role": "director_combined",
                "label": "导演合成图",
                "rel_path": "director_control_frames/ep001/beat_08/combined.png",
                "url": "/static/admin/demo/director_control_frames/ep001/beat_08/combined.png",
                "exists": True,
                "media_type": "image",
                "aspect_ratio": "16:9",
                "meta": {"episode": 1, "beat": 8},
            },
            {
                "kind": "identity",
                "role": "character_identity",
                "label": "男青年 identity",
                "rel_path": "assets/characters/男青年/identities/default.png",
                "url": "/static/admin/demo/assets/characters/男青年/identities/default.png",
                "exists": True,
                "media_type": "image",
                "aspect_ratio": "1:1",
                "meta": {"character": "男青年", "identity_id": "男青年_default"},
            },
            {
                "kind": "identity",
                "role": "character_portrait",
                "label": "男青年 portrait",
                "rel_path": "assets/characters/男青年/portrait.png",
                "url": "/static/admin/demo/assets/characters/男青年/portrait.png",
                "exists": True,
                "media_type": "image",
                "aspect_ratio": "1:1",
                "meta": {"character": "男青年"},
            },
            {
                "kind": "prop",
                "role": "prop_reference",
                "label": prop_id,
                "rel_path": f"assets/props/{prop_id}/reference.png",
                "url": f"/static/admin/demo/assets/props/{prop_id}/reference.png",
                "exists": True,
                "media_type": "image",
                "aspect_ratio": "1:1",
                "meta": {"prop_id": prop_id},
            },
            {
                "kind": "scene",
                "role": "scene_master",
                "label": "兰州拉面馆 master",
                "rel_path": "assets/scenes/兰州拉面馆/master.png",
                "url": "/static/admin/demo/assets/scenes/兰州拉面馆/master.png",
                "exists": True,
                "media_type": "image",
                "aspect_ratio": "16:9",
                "meta": {"scene_id": "兰州拉面馆"},
            },
            {
                "kind": "scene",
                "role": "scene_reverse_master",
                "label": "兰州拉面馆 reverse master",
                "rel_path": "assets/scenes/兰州拉面馆/reverse_master.png",
                "url": "/static/admin/demo/assets/scenes/兰州拉面馆/reverse_master.png",
                "exists": True,
                "media_type": "image",
                "aspect_ratio": "16:9",
                "meta": {"scene_id": "兰州拉面馆"},
            },
            {
                "kind": "scene",
                "role": "scene_director_pano_360",
                "label": "兰州拉面馆 360",
                "rel_path": "director_worlds/兰州拉面馆/v1/pano_360.png",
                "url": "/static/admin/demo/director_worlds/兰州拉面馆/v1/pano_360.png",
                "exists": True,
                "media_type": "image",
                "aspect_ratio": "2:1",
                "meta": {"scene_id": "兰州拉面馆"},
            },
        ],
    }
    return build_canvas_payload_from_context(
        context=context,
        preset_key="beat:ep001:beat008:render",
        default_push_target={"kind": "frame", "episode": 1, "beat": 8},
        created_at="2026-05-27T00:00:00",
    )


def test_beat_preset_skill_node_emit_expected_skill_ids() -> None:
    payload = _beat_skill_emit_payload()

    skill_nodes = {node["id"]: node for node in payload["nodes"] if node.get("type") == "skillNode"}

    assert {node_id: node["data"].get("skill_id") for node_id, node in skill_nodes.items()} == {
        "skill_set_selected_background": "freezone.set_selected_background",
        "skill_set_director_combined": "freezone.set_director_combined",
        "skill_sketch_from_background": "freezone.sketch_from_context",
        "skill_sketch_from_director_combined": "freezone.sketch_from_director_combined",
        "skill_frame_from_context": "freezone.frame_from_context",
    }
    assert skill_nodes["skill_sketch_from_background"]["data"]["parameters"] == {
        "aspect_ratio": "2:3"
    }
    assert skill_nodes["skill_sketch_from_director_combined"]["data"]["parameters"] == {
        "aspect_ratio": "2:3"
    }
    assert skill_nodes["skill_frame_from_context"]["data"]["parameters"] == {
        "quality": "medium",
    }


def test_beat_preset_set_background_skill_embeds_scene_source_urls() -> None:
    payload = _beat_skill_emit_payload()
    skill_node = next(
        node for node in payload["nodes"] if node["id"] == "skill_set_selected_background"
    )

    assert skill_node["data"]["scene_source_urls"] == {
        "scene_id": "兰州拉面馆",
        "master_url": "/static/admin/demo/assets/scenes/兰州拉面馆/master.png",
        "reverse_url": "/static/admin/demo/assets/scenes/兰州拉面馆/reverse_master.png",
        "pano_360_url": "/static/admin/demo/director_worlds/兰州拉面馆/v1/pano_360.png",
        "director_env_only_url": None,
        "has_3gs": False,
    }


def test_beat_preset_does_not_project_scene_source_nodes() -> None:
    payload = _beat_skill_emit_payload()
    node_ids = {node["id"] for node in payload["nodes"]}

    assert not any(node_id.startswith("ref_scene_") for node_id in node_ids)


def test_beat_preset_skill_nodes_are_preset_managed() -> None:
    payload = _beat_skill_emit_payload()

    skill_nodes = [node for node in payload["nodes"] if node.get("type") == "skillNode"]

    assert skill_nodes
    assert all(node["data"].get("preset_managed") is True for node in skill_nodes)
    assert all(node.get("measured") == {"width": 380, "height": 520} for node in skill_nodes)
    assert all(
        node["data"].get("skill_schema_version") == SKILL_SCHEMA_VERSION for node in skill_nodes
    )


def test_beat_preset_skill_role_edges_target_handle_equals_role() -> None:
    payload = _beat_skill_emit_payload()

    role_edges = [
        edge
        for edge in payload["edges"]
        if (edge.get("data") or {}).get("edgeKind") == "role_binding"
        and str(edge.get("target") or "").startswith("skill_")
    ]

    actual = {
        (edge["source"], edge["target"], edge["data"]["role"], edge.get("targetHandle"))
        for edge in role_edges
    }
    assert actual == {
        ("context_beat", "skill_set_selected_background", "beat_context", "beat_context"),
        ("context_beat", "skill_set_director_combined", "beat_context", "beat_context"),
        ("context_beat", "skill_sketch_from_background", "beat_context", "beat_context"),
        ("context_beat", "skill_sketch_from_director_combined", "beat_context", "beat_context"),
        ("context_beat", "skill_frame_from_context", "beat_context", "beat_context"),
        ("ref_selected_background_1", "skill_sketch_from_background", "background", "background"),
        ("ref_selected_background_1", "skill_frame_from_context", "background", "background"),
        (
            "ref_director_combined_1",
            "skill_sketch_from_director_combined",
            "director_combined",
            "director_combined",
        ),
        ("ref_current_sketch_1", "skill_frame_from_context", "sketch", "sketch"),
        (
            "ref_character_identity_1",
            "skill_frame_from_context",
            "identity",
            "identity:男青年_default",
        ),
        ("ref_character_portrait_1", "skill_frame_from_context", "identity", "identity:男青年"),
        ("ref_prop_reference_1", "skill_frame_from_context", "prop", "prop:账单"),
    }
    edges_by_pair = {(edge["source"], edge["target"]): edge for edge in role_edges}
    assert edges_by_pair[("ref_character_identity_1", "skill_frame_from_context")]["data"][
        "reference_target"
    ] == {"kind": "identity", "identity_id": "男青年_default"}
    assert edges_by_pair[("ref_character_portrait_1", "skill_frame_from_context")]["data"][
        "reference_target"
    ] == {"kind": "identity", "identity_id": "男青年"}
    assert edges_by_pair[("ref_prop_reference_1", "skill_frame_from_context")]["data"][
        "reference_target"
    ] == {"kind": "prop", "prop_id": "账单"}


def test_beat_preset_does_not_duplicate_reference_skill_input_edges() -> None:
    payload = _beat_skill_emit_payload()

    reference_edges = [
        edge
        for edge in payload["edges"]
        if edge.get("target") == "skill_frame_from_context"
        and (edge.get("data") or {}).get("role") in {"identity", "prop"}
    ]
    binding_keys = [
        (
            edge.get("source"),
            edge.get("target"),
            edge.get("targetHandle"),
            json.dumps((edge.get("data") or {}).get("reference_target"), sort_keys=True),
        )
        for edge in reference_edges
    ]

    assert len(binding_keys) == len(set(binding_keys))


def test_beat_preset_prefers_identity_reference_over_portrait_for_same_identity() -> None:
    payload = _beat_skill_emit_payload(detected_identities=["男青年_default"])

    identity_edges = [
        edge
        for edge in payload["edges"]
        if edge.get("target") == "skill_frame_from_context"
        and (edge.get("data") or {}).get("role") == "identity"
        and edge.get("targetHandle") == "identity:男青年_default"
    ]

    assert len(identity_edges) == 1
    assert identity_edges[0]["source"] == "ref_character_identity_1"


def test_beat_preset_does_not_connect_no_prop_marker_as_skill_prop_input() -> None:
    payload = _beat_skill_emit_payload(detected_props=["__NO_PROP__"])

    prop_edges = [
        edge
        for edge in payload["edges"]
        if (edge.get("data") or {}).get("role") == "prop"
        and edge.get("target") == "skill_frame_from_context"
    ]

    assert prop_edges == []


def test_beat_preset_skill_role_edges_match_skill_registry_inputs() -> None:
    from novelvideo.freezone.skill_registry import get_skill

    payload = _beat_skill_emit_payload()
    skill_ids_by_node_id = {
        node["id"]: node["data"].get("skill_id")
        for node in payload["nodes"]
        if node.get("type") == "skillNode"
    }
    inputs_by_skill_id = {
        skill_id: {input_spec.role for input_spec in get_skill(skill_id).inputs}
        for skill_id in skill_ids_by_node_id.values()
    }

    role_edges = [
        edge
        for edge in payload["edges"]
        if (edge.get("data") or {}).get("edgeKind") == "role_binding"
        and edge.get("target") in skill_ids_by_node_id
    ]

    assert role_edges
    for edge in role_edges:
        skill_id = skill_ids_by_node_id[edge["target"]]
        role = edge["data"]["role"]
        target_handle_role = str(edge.get("targetHandle") or "").split(":", 1)[0]
        assert role in inputs_by_skill_id[skill_id]
        assert target_handle_role == role


def test_beat_preset_skill_outputs_feed_canonical_slots() -> None:
    payload = _beat_skill_emit_payload()
    edges_by_pair = {(edge["source"], edge["target"]): edge for edge in payload["edges"]}

    assert ("skill_sketch_from_background", "ref_current_sketch_1") in edges_by_pair
    assert ("skill_sketch_from_director_combined", "ref_current_sketch_1") in edges_by_pair
    assert ("skill_set_selected_background", "ref_selected_background_1") in edges_by_pair
    assert ("skill_set_director_combined", "ref_director_combined_1") in edges_by_pair
    assert ("skill_frame_from_context", "ref_current_frame_1") in edges_by_pair
    assert (
        edges_by_pair[("skill_set_selected_background", "ref_selected_background_1")][
            "sourceHandle"
        ]
        == "selected_background"
    )
    assert (
        edges_by_pair[("skill_set_director_combined", "ref_director_combined_1")]["sourceHandle"]
        == "director_combined"
    )
    assert (
        edges_by_pair[("skill_sketch_from_background", "ref_current_sketch_1")]["sourceHandle"]
        == "current_sketch_candidate"
    )
    assert (
        edges_by_pair[("skill_sketch_from_director_combined", "ref_current_sketch_1")][
            "sourceHandle"
        ]
        == "current_sketch_candidate"
    )
    assert (
        edges_by_pair[("skill_frame_from_context", "ref_current_frame_1")]["sourceHandle"]
        == "current_frame_candidate"
    )

    assert ("ref_current_sketch_1", "ref_current_frame_1") not in edges_by_pair
    assert ("ref_character_identity_1", "ref_current_frame_1") not in edges_by_pair
    assert ("ref_prop_reference_1", "ref_current_frame_1") not in edges_by_pair


def test_beat_preset_edges_are_preset_managed() -> None:
    payload = _beat_skill_emit_payload()

    assert payload["edges"]
    assert all((edge.get("data") or {}).get("preset_managed") is True for edge in payload["edges"])


def test_beat_preset_canonical_source_nodes_have_no_typed_action_fields() -> None:
    payload = _beat_skill_emit_payload()
    canonical_node_ids = {
        "ref_current_sketch_1",
        "ref_current_frame_1",
        "ref_selected_background_1",
        "ref_director_combined_1",
    }
    typed_action_fields = {
        "workflow_kind",
        "typed_backend_action",
        "typed_action_options",
        "typed_action_input_refs",
        "output_candidate_role",
        "source_ids",
    }

    nodes = {node["id"]: node for node in payload["nodes"]}

    assert canonical_node_ids <= set(nodes)
    for node_id in canonical_node_ids:
        assert typed_action_fields.isdisjoint((nodes[node_id].get("data") or {}).keys())


# ---------------------------------------------------------------------------
# C3: _merge_restored_preset_canvas — three contract scenarios
# ---------------------------------------------------------------------------


def test_merge_replaces_preset_managed_nodes_when_new_emit_supersedes() -> None:
    """Refresh contract: when preset re-emit produces a new node with the
    same id, the existing node with `preset_managed: true` is **replaced**
    (not merged). This is the canonical behavior — preset owns the node's
    position/data fully.
    """
    new_payload = {
        "nodes": [
            {
                "id": "scene_master_1",
                "position": {"x": 100, "y": 100},
                "data": {
                    "preset_managed": True,
                    "imageUrl": "/new/master.png",
                    "displayName": "scene master (refreshed)",
                },
            },
        ],
        "edges": [],
        "viewport": None,
    }
    existing_payload = {
        "nodes": [
            {
                "id": "scene_master_1",
                "position": {"x": 50, "y": 50},  # old position
                "data": {
                    "preset_managed": True,
                    "imageUrl": "/old/master.png",  # old url
                    "displayName": "scene master (stale)",
                },
            },
        ],
        "edges": [],
        "viewport": {"x": 0, "y": 0, "zoom": 1.0},
    }

    merged = _merge_restored_preset_canvas(new_payload, existing_payload)

    scene_master_nodes = [n for n in merged["nodes"] if n["id"] == "scene_master_1"]
    assert len(scene_master_nodes) == 1, "no duplicate after merge"
    node = scene_master_nodes[0]
    # New emit's content wins entirely.
    assert node["data"]["imageUrl"] == "/new/master.png"
    assert node["position"] == {"x": 100, "y": 100}


def test_merge_preserves_user_spawned_nodes_across_refresh() -> None:
    """User-spawned nodes must survive refresh.

    They represent work the user did on top of the preset layer (relight
    children, drag-ins, ad-hoc uploads etc.).
    """
    new_payload = {
        "nodes": [
            {
                "id": "context_beat",
                "data": {"preset_managed": True, "displayName": "Beat ctx"},
            },
        ],
        "edges": [],
        "viewport": None,
    }
    existing_payload = {
        "nodes": [
            {
                "id": "context_beat",
                "data": {"preset_managed": True, "displayName": "Beat ctx (old)"},
            },
            {
                "id": "user_relit_child",
                "data": {
                    "user_spawned": True,
                    "displayName": "relit candidate",
                    "imageUrl": "/relit.png",
                    "slot_target": {"kind": "frame", "episode": 1, "beat": 3},
                    "committed_slot_url": "/canonical/frame.png",
                },
            },
            {
                "id": "drag_in_sketch",
                "data": {
                    "user_spawned": True,
                    "imageUrl": "/dragged.png",
                    "mainline_context": [
                        {"kind": "sketch", "projectId": "p", "episode": 1, "beat": 3}
                    ],
                },
            },
        ],
        "edges": [
            {
                "id": "free_edge",
                "source": "user_relit_child",
                "target": "drag_in_sketch",
            },
        ],
        "viewport": None,
    }

    merged = _merge_restored_preset_canvas(new_payload, existing_payload)
    node_ids = {n["id"] for n in merged["nodes"]}
    assert "user_relit_child" in node_ids, "relit child preserved"
    assert "drag_in_sketch" in node_ids, "drag-in sketch preserved"
    assert "context_beat" in node_ids, "preset re-emit present"
    # Free edge between two user_spawned nodes survives.
    edge_ids = {e["id"] for e in merged["edges"]}
    assert "free_edge" in edge_ids


def test_merge_preserves_existing_nodes_without_id_across_refresh() -> None:
    new_payload = {
        "nodes": [
            {
                "id": "context_beat",
                "data": {"preset_managed": True, "displayName": "Beat ctx"},
            },
        ],
        "edges": [],
        "viewport": None,
    }
    orphan_user_note = {
        "type": "textNode",
        "data": {
            "displayName": "manual note without id",
            "user_spawned": True,
        },
    }
    existing_payload = {
        "nodes": [
            {
                "id": "context_beat",
                "data": {"preset_managed": True, "displayName": "Beat ctx (old)"},
            },
            orphan_user_note,
        ],
        "edges": [],
        "viewport": None,
    }

    merged = _merge_restored_preset_canvas(new_payload, existing_payload)

    assert orphan_user_note in merged["nodes"]


def test_merge_preserves_user_edge_between_preset_nodes_across_refresh() -> None:
    new_payload = {
        "nodes": [
            {
                "id": "context_beat",
                "data": {"preset_managed": True, "displayName": "Beat ctx"},
            },
            {
                "id": "skill_frame",
                "data": {"preset_managed": True, "displayName": "Frame skill"},
            },
        ],
        "edges": [
            {
                "id": "preset_context_to_skill",
                "source": "context_beat",
                "target": "skill_frame",
                "data": {"preset_managed": True, "role": "beat_context"},
            },
        ],
        "viewport": None,
    }
    existing_payload = {
        "nodes": [
            {
                "id": "context_beat",
                "data": {"preset_managed": True, "displayName": "Beat ctx (old)"},
            },
            {
                "id": "skill_frame",
                "data": {"preset_managed": True, "displayName": "Frame skill (old)"},
            },
        ],
        "edges": [
            {
                "id": "preset_context_to_skill",
                "source": "context_beat",
                "target": "skill_frame",
                "data": {"preset_managed": True, "role": "beat_context"},
            },
            {
                "id": "user_debug_link",
                "source": "context_beat",
                "target": "skill_frame",
                "data": {"edgeKind": "role_binding", "role": "sketch"},
            },
        ],
        "viewport": None,
    }

    merged = _merge_restored_preset_canvas(new_payload, existing_payload)

    edge_ids = {edge["id"] for edge in merged["edges"]}
    assert "preset_context_to_skill" in edge_ids
    assert "user_debug_link" in edge_ids


def test_merge_legacy_canvas_without_explicit_field_does_not_guess_removed_nodes() -> None:
    """Pre-release nodes without explicit ownership are preserved.

    Same-id nodes are still replaced by the new preset payload, but nodes that
    only look preset-like via old fields are no longer deleted.
    """
    new_payload = {
        "nodes": [
            {
                "id": "context_beat",
                "data": {"preset_managed": True, "displayName": "fresh beat ctx"},
            },
            {
                "id": "workflow_beat_to_sketch",
                "data": {"preset_managed": True, "workflow_kind": "mainline_slot"},
            },
        ],
        "edges": [],
        "viewport": None,
    }
    # Existing canvas: NO explicit preset_managed anywhere (pre-release save).
    existing_payload = {
        "nodes": [
            {
                "id": "context_beat",
                "data": {
                    "mainline_role": "context",
                    "mainline_context": [{"kind": "beat", "projectId": "p"}],
                    "displayName": "stale beat ctx",
                },
            },
            {
                "id": "workflow_beat_to_sketch",
                "data": {"workflow_kind": "mainline"},
            },
            {
                "id": "removed_legacy_workflow",
                "data": {"workflow_kind": "mainline"},
            },
            {
                "id": "legit_user_node",
                "data": {"imageUrl": "/user.png"},  # no flags at all → user_spawned
            },
        ],
        "edges": [],
        "viewport": None,
    }

    merged = _merge_restored_preset_canvas(new_payload, existing_payload)
    node_ids = {n["id"] for n in merged["nodes"]}
    # Same-id nodes are replaced with the new emit (one copy each).
    assert sum(1 for n in merged["nodes"] if n["id"] == "context_beat") == 1
    assert sum(1 for n in merged["nodes"] if n["id"] == "workflow_beat_to_sketch") == 1
    assert "legit_user_node" in node_ids
    assert "removed_legacy_workflow" in node_ids
    # Verify it's the *new* preset content, not the stale one.
    fresh_beat = next(n for n in merged["nodes"] if n["id"] == "context_beat")
    assert fresh_beat["data"].get("displayName") == "fresh beat ctx"


def test_merge_preserves_legacy_user_node_with_mainline_context_only() -> None:
    new_payload = {
        "nodes": [
            {
                "id": "context_beat",
                "data": {"preset_managed": True, "displayName": "fresh beat ctx"},
            }
        ],
        "edges": [],
        "viewport": None,
    }
    existing_payload = {
        "nodes": [
            {
                "id": "context_beat",
                "data": {
                    "mainline_role": "context",
                    "mainline_context": [{"kind": "beat", "projectId": "p"}],
                    "displayName": "stale beat ctx",
                },
            },
            {
                "id": "legacy_dragged_candidate",
                "data": {
                    "imageUrl": "/dragged.png",
                    "mainline_context": [{"kind": "beat", "projectId": "p"}],
                },
            },
        ],
        "edges": [],
        "viewport": None,
    }

    merged = _merge_restored_preset_canvas(new_payload, existing_payload)

    node_ids = {n["id"] for n in merged["nodes"]}
    assert "legacy_dragged_candidate" in node_ids


def test_merge_preserves_pre_release_scene_source_nodes_without_explicit_flag() -> None:
    """Beat preset no longer projects scene source nodes directly.

    Old saved canvases can contain pano/3GS nodes without explicit
    `preset_managed`. Those pre-release nodes are preserved rather than guessed
    as preset-owned and deleted.
    """
    new_payload = {
        "nodes": [
            {
                "id": "context_beat",
                "data": {"preset_managed": True, "displayName": "fresh beat ctx"},
            }
        ],
        "edges": [],
        "viewport": None,
    }
    existing_payload = {
        "nodes": [
            {
                "id": "ref_scene_director_pano_360_1",
                "data": {
                    "__freezone_source": {
                        "kind": "scene",
                        "role": "scene_director_pano_360",
                    },
                    "displayName": "兰州拉面馆 director pano 360",
                },
            },
            {
                "id": "ref_scene_3gs_pano_ply_1",
                "data": {
                    "__freezone_source": {
                        "kind": "director",
                        "role": "scene_3gs_pano_ply",
                    },
                    "displayName": "兰州拉面馆 3D 世界（360）",
                },
            },
            {
                "id": "user_upload",
                "data": {"imageUrl": "/user.png"},
            },
        ],
        "edges": [
            {
                "id": "edge_old_scene_to_user",
                "source": "ref_scene_director_pano_360_1",
                "target": "user_upload",
            }
        ],
        "viewport": None,
    }

    merged = _merge_restored_preset_canvas(new_payload, existing_payload)
    node_ids = {n["id"] for n in merged["nodes"]}
    edge_ids = {e["id"] for e in merged["edges"]}

    assert "context_beat" in node_ids
    assert "user_upload" in node_ids
    assert "ref_scene_director_pano_360_1" in node_ids
    assert "ref_scene_3gs_pano_ply_1" in node_ids
    assert "edge_old_scene_to_user" in edge_ids


@pytest.mark.asyncio
async def test_reverse_prompt_uses_shared_freezone_vision_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    image_path = tmp_path / "source.png"
    Image.new("RGB", (16, 16), color="white").save(image_path)
    captured: dict[str, object] = {}

    async def fake_call_freezone_vision_model(**kwargs):
        captured.update(kwargs)
        return "DC-freezone-vision-LLM", "白色方形主体，极简构图"

    monkeypatch.setattr(
        image_node,
        "call_freezone_vision_model",
        fake_call_freezone_vision_model,
    )

    prompt = await image_node.reverse_prompt_from_image(
        image_path=image_path,
        instruction="突出电影感光影",
    )

    assert prompt == "白色方形主体，极简构图"
    assert len(captured["images"]) == 1
    assert "用户补充要求" in captured["prompt"]
    assert "突出电影感光影" in captured["prompt"]
    assert (
        captured["timeout_seconds"]
        == image_node.FREEZONE_IMAGE_REVERSE_PROMPT_TIMEOUT_SECONDS
    )


@pytest.mark.asyncio
async def test_freezone_video_generation_rejects_small_reference_image_before_billing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """参考图小于 300px 在入队前就 400，不预扣积分、不送厂商（3060 2026-08-26 实例）。"""

    async def unexpected_enqueue(*_args, **_kwargs):
        raise AssertionError("image validation must happen before enqueue")

    monkeypatch.setattr(
        freezone_routes,
        "get_task_backend",
        lambda: SimpleNamespace(enqueue_project_task=unexpected_enqueue),
    )
    small = tmp_path / "logo.png"
    Image.new("RGB", (338, 191), (255, 255, 255)).save(small, format="PNG")
    ok = tmp_path / "frame.png"
    Image.new("RGB", (1280, 720), (255, 255, 255)).save(ok, format="PNG")

    with pytest.raises(HTTPException) as exc:
        await freezone_routes._start_or_enqueue_freezone_video_gen(
            ctx=_project_ctx(tmp_path),
            username="admin",
            project="demo",
            project_dir=tmp_path,
            output_dir=str(tmp_path / "output"),
            job_id="job_small_image",
            prompt="参考图生成",
            reference_items=[
                {"type": "image", "path": str(ok), "role": "图片1"},
                {"type": "image", "path": str(small), "role": "图片2"},
            ],
            aspect_ratio="16:9",
            resolution="720p",
            duration_seconds=6,
            generate_audio=False,
            human_review=False,
            scene_optimize=None,
            backend="newapi_seedance-2.0",
            gen_mode="allReference",
            capabilities={"referenceImageMinWidth": 300, "referenceImageMinHeight": 300},
        )

    assert exc.value.status_code == 400
    detail = str(exc.value.detail)
    assert "logo.png" in detail
    assert "minHeight" in detail
    assert "191" in detail
    assert "300" in detail


@pytest.mark.asyncio
async def test_freezone_video_generation_skips_dimension_gate_for_non_seedance_backend(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """300~6000px 是火山 Seedance 的规则，别的模型不能拿它凭空 400。"""
    captured: dict[str, object] = {}

    async def fake_enqueue_project_task(_ctx: ProjectContext, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            task_state=SimpleNamespace(task_id="task_video"),
            backend="celery",
            queue="node.node_a.video",
        )

    monkeypatch.setattr(
        freezone_routes,
        "get_task_backend",
        lambda: SimpleNamespace(enqueue_project_task=fake_enqueue_project_task),
    )
    small = tmp_path / "logo.png"
    Image.new("RGB", (338, 191), (255, 255, 255)).save(small, format="PNG")

    result = await freezone_routes._start_or_enqueue_freezone_video_gen(
        ctx=_project_ctx(tmp_path),
        username="admin",
        project="demo",
        project_dir=tmp_path / "project",
        output_dir=str(tmp_path / "output"),
        job_id="job_other_model",
        prompt="参考图生成",
        reference_items=[{"type": "image", "path": str(small), "role": "图片1"}],
        aspect_ratio="16:9",
        resolution="720p",
        duration_seconds=6,
        generate_audio=False,
        human_review=False,
        scene_optimize=None,
        backend="newapi_happyhorse-1.0",
        gen_mode="allReference",
        capabilities={},
    )

    assert result["data"]["task_type"] == "freezone_video_gen"
    assert captured["task_type"] == "freezone_video_gen"


@pytest.mark.asyncio
async def test_freezone_video_generation_reports_duplicate_last_frame_once(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """关键帧路由会把尾帧同时放进 reference_items 和 last_frame_path，预检要去重。"""

    async def unexpected_enqueue(*_args, **_kwargs):
        raise AssertionError("image validation must happen before enqueue")

    monkeypatch.setattr(
        freezone_routes,
        "get_task_backend",
        lambda: SimpleNamespace(enqueue_project_task=unexpected_enqueue),
    )
    small = tmp_path / "last.png"
    Image.new("RGB", (338, 191), (255, 255, 255)).save(small, format="PNG")

    with pytest.raises(HTTPException) as exc:
        await freezone_routes._start_or_enqueue_freezone_video_gen(
            ctx=_project_ctx(tmp_path),
            username="admin",
            project="demo",
            project_dir=tmp_path,
            output_dir=str(tmp_path / "output"),
            job_id="job_dup_last_frame",
            prompt="首尾帧生成",
            reference_items=[{"type": "image", "path": str(small), "role": "尾帧"}],
            aspect_ratio="16:9",
            resolution="720p",
            duration_seconds=6,
            generate_audio=False,
            human_review=False,
            scene_optimize=None,
            backend="newapi_seedance-2.0",
            last_frame_path=str(small),
            gen_mode="keyframe",
            capabilities={"referenceImageMinHeight": 300},
        )

    assert exc.value.status_code == 400
    assert len(exc.value.detail["errors"]) == 1
    assert exc.value.detail["errors"][0]["name"] == "last.png"
    assert exc.value.detail["errors"][0]["code"] == "minHeight"


@pytest.mark.asyncio
async def test_reference_edit_reports_missing_input_before_calling_provider(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from novelvideo.generators import nanobanana_grid

    source = tmp_path / "available.png"
    source.write_bytes(b"reference")
    provider = AsyncMock()
    monkeypatch.setattr(nanobanana_grid, "_generate_image", provider)
    with pytest.raises(FileNotFoundError, match="requested reference image is missing"):
        await nanobanana_grid.generate_reference_edit_image(
            "edit", [str(source), str(tmp_path / "missing.png")], str(tmp_path / "out.png")
        )
    provider.assert_not_awaited()
