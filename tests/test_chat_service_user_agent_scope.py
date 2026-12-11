import asyncio
import hashlib
import json
import re
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from novelvideo.api.routes import chat as chat_routes
from novelvideo.chat import backend_sdk
from novelvideo.chat import hermes_sdk
from novelvideo.chat import service as chat_service
from novelvideo.chat.store import ChatScope, chat_store


def test_background_canvas_result_is_added_to_next_agent_prompt() -> None:
    note = (
        "[CANVAS_BACKGROUND_RESULT] The workflow is pending. "
        "Do not rerun generation. [/CANVAS_BACKGROUND_RESULT]"
    )
    prompt = chat_service._canvas_background_result_context(
        ["ordinary trace", note],
    )
    assert "Do not rerun generation" in prompt
    assert "ordinary trace" not in prompt
    assert chat_service._canvas_background_result_context(["ordinary trace"]) == ""


def test_background_canvas_agent_notification_is_hidden_from_chat_history(
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path))
    scope = ChatScope(
        kind="project",
        id="project-a",
        surface="freezone",
        canvas_id="canvas-a",
        agent_id="agent-1",
    )
    chat_store.append_message(
        "admin", scope, "user", "Generate an image", turn_id="turn-a"
    )
    chat_store.append_message(
        "admin",
        scope,
        "agent_notification",
        "Do not rerun generation.",
        turn_id="turn-a",
        idempotency_key="canvas-background-result:bridge-a",
    )

    assert [item["role"] for item in chat_store.list_messages("admin", scope)] == ["user"]


@pytest.mark.anyio
async def test_cancelled_canvas_turn_settles_pending_clarification(
    monkeypatch,
    tmp_path,
) -> None:
    from novelvideo.chat import hermes_pool, hermes_workspace
    from novelvideo.freezone import canvas_command_bridge

    event = {
        "type": "assistant.clarification.request",
        "bridge_key": "bridge-a",
        "clarification_id": "clarify-a",
        "questions": [{"id": "image_model", "options": []}],
    }
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    scope = ChatScope(kind="project", id="project-a")
    chat_store.append_ui_event("test-user", scope, "turn-a", event)
    resolved = []

    monkeypatch.setattr(
        hermes_workspace,
        "ensure_user_hermes_workspace",
        lambda *_args, **_kwargs: tmp_path / "hermes",
    )
    monkeypatch.setattr(
        hermes_pool,
        "canvas_bridge_dir_for_profile",
        lambda *_args, **_kwargs: tmp_path / "bridge",
    )
    monkeypatch.setattr(
        canvas_command_bridge,
        "resolve_clarification_result",
        lambda key, result, **kwargs: resolved.append((key, result, kwargs)),
    )

    await chat_service._cancel_pending_clarifications_for_turn(
        username="test-user",
        store_scope=scope,
        turn_id="turn-a",
        project_state_dir=tmp_path / "project",
        agent_profile="freezone:main",
    )

    events = (await chat_store.turn_ui_events_async("test-user", scope, ["turn-a"]))["turn-a"]
    assert events[-1]["submitted"] is True
    assert events[-1]["cancelled"] is True
    assert events[-1]["clarification_status"] == "cancelled"
    assert resolved[0][0] == "bridge-a"
    assert resolved[0][1]["cancelled"] is True
    assert resolved[0][1]["message"] == "用户已取消本轮请求"
    assert resolved[0][1]["message_i18n"] == {
        "code": "freezone.chat.clarification.cancelledRequest",
    }
    assert resolved[0][2]["bridge_dir"] == tmp_path / "bridge"


@pytest.fixture
def anyio_backend():
    return "asyncio"


def test_chat_visible_text_redacts_local_filesystem_paths():
    content = (
        "前端目录 ~/Works/supertale-fe，"
        "后端目录 /Users/tao/Works/SuperTale/state/admin/.hermes。"
    )

    redacted = chat_service._redact_local_filesystem_paths(content)

    assert "~/Works/supertale-fe" not in redacted
    assert "/Users/tao/Works/SuperTale" not in redacted
    assert redacted.count("[本地路径]") == 2


def test_mainline_script_creation_still_requires_uploaded_script():
    prompt = "请创建一个30秒悬疑短剧工作流，生成完整脚本和分镜方案"

    routed = chat_service._script_creation_model_reply_prompt(
        prompt,
        tool_mode="default",
    )

    assert routed is not None
    assert "虾料" in routed


def test_freezone_workflow_can_expand_an_idea_into_script_nodes():
    prompt = "请创建一个30秒悬疑短剧工作流，生成完整脚本和分镜方案"

    routed = chat_service._script_creation_model_reply_prompt(
        prompt,
        tool_mode="freezone_canvas",
    )

    assert routed is None


@pytest.mark.anyio
async def test_hermes_session_load_null_result_falls_back_to_new_session(
    tmp_path, monkeypatch
):
    thread = hermes_sdk.HermesSdkThread(
        cli_path=tmp_path / "hermes",
        cwd=tmp_path,
        env={},
        model=None,
        username="local",
        session_id="stale-session",
    )
    sent_methods: list[str] = []

    async def fake_send(method: str, params: dict) -> int:  # noqa: ARG001
        sent_methods.append(method)
        return len(sent_methods)

    responses = iter(
        [
            ({"id": 1, "result": None}, []),
            ({"id": 2, "result": {"sessionId": "fresh-session"}}, []),
        ]
    )

    async def fake_read_until_id(target_id: int, timeout: float):  # noqa: ARG001
        return next(responses)

    monkeypatch.setattr(thread, "_send", fake_send)
    monkeypatch.setattr(thread, "_read_until_id", fake_read_until_id)

    await thread._ensure_session()

    assert sent_methods == ["session/load", "session/new"]
    assert thread.id == "fresh-session"


@pytest.mark.anyio
async def test_hermes_session_load_result_keeps_resumed_session(tmp_path, monkeypatch):
    thread = hermes_sdk.HermesSdkThread(
        cli_path=tmp_path / "hermes",
        cwd=tmp_path,
        env={},
        model=None,
        username="local",
        session_id="existing-session",
    )
    sent_methods: list[str] = []

    async def fake_send(method: str, params: dict) -> int:  # noqa: ARG001
        sent_methods.append(method)
        return len(sent_methods)

    async def fake_read_until_id(target_id: int, timeout: float):  # noqa: ARG001
        return {"id": target_id, "result": {"models": {}}}, []

    monkeypatch.setattr(thread, "_send", fake_send)
    monkeypatch.setattr(thread, "_read_until_id", fake_read_until_id)

    await thread._ensure_session()

    assert sent_methods == ["session/load"]


@pytest.mark.anyio
async def test_hermes_thread_serializes_concurrent_prompt_streams(
    tmp_path, monkeypatch
):
    thread = hermes_sdk.HermesSdkThread(
        cli_path=tmp_path / "hermes",
        cwd=tmp_path,
        env={},
        model=None,
        username="local",
        session_id="existing-session",
    )
    entered: list[str] = []
    first_entered = asyncio.Event()
    release_first = asyncio.Event()

    async def fake_stream_turn(
        prompt: str,
        *,
        current_project=None,  # noqa: ARG001
        trajectory_id=None,  # noqa: ARG001
        project_id=None,  # noqa: ARG001
        gateway_api_key=None,  # noqa: ARG001
    ):
        entered.append(prompt)
        if prompt == "first":
            first_entered.set()
            await release_first.wait()
        yield backend_sdk.ChatBackendEvent(type="complete", text=prompt)

    async def collect(prompt: str):
        return [event async for event in thread.stream(prompt)]

    monkeypatch.setattr(thread, "_stream_turn", fake_stream_turn)
    first_task = asyncio.create_task(collect("first"))
    await first_entered.wait()
    second_task = asyncio.create_task(collect("second"))
    await asyncio.sleep(0)

    assert entered == ["first"]

    release_first.set()
    first_events, second_events = await asyncio.gather(first_task, second_task)

    assert entered == ["first", "second"]
    assert first_events[-1].text == "first"
    assert second_events[-1].text == "second"
    assert thread.id == "existing-session"


def test_completion_notice_appends_without_replacing_existing_reply():
    existing = "我已经检查完前置条件，下一步会启动第 1 个任务。"
    notice = (
        "当前任务已开始处理。请稍后让我查看当前任务进度，或在任务完成后再继续下一步。"
    )

    merged = chat_service._completion_text_or_existing(notice, existing)

    assert merged.startswith(existing)
    assert notice in merged


def test_canvas_context_tool_result_infers_missing_status():
    payload = chat_routes.CanvasContextToolResultIn.model_validate(
        {
            "bridge_key": "bridge-a",
            "tool_call_status": "completed",
            "ok": True,
            "responses": [],
            "errors": [],
        }
    )

    assert payload.canvas_context_status is None


def test_hermes_tool_call_update_keeps_tool_call_id_attribution(tmp_path):
    thread = hermes_sdk.HermesSdkThread(
        cli_path=tmp_path / "hermes",
        cwd=tmp_path,
        env={},
        model=None,
        username="local",
        session_id="session-1",
    )
    tool_names: dict[str, str] = {}

    started = thread._translate_notification(
        {
            "method": "session/update",
            "params": {
                "update": {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "tc-list",
                    "title": "freezone_get_workflow_skill",
                }
            },
        },
        "turn-1",
        tool_name_by_call_id=tool_names,
    )
    unrelated_failed = thread._translate_notification(
        {
            "method": "session/update",
            "params": {
                "update": {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "tc-skill-view",
                    "status": "failed",
                    "content": [
                        {
                            "type": "content",
                            "content": {
                                "type": "text",
                                "text": "Skill view failed: Skill 'freezone:freezone' not found.",
                            },
                        }
                    ],
                }
            },
        },
        "turn-1",
        tool_name_by_call_id=tool_names,
    )
    completed = thread._translate_notification(
        {
            "method": "session/update",
            "params": {
                "update": {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "tc-list",
                    "status": "completed",
                }
            },
        },
        "turn-1",
        tool_name_by_call_id=tool_names,
    )

    assert started is not None
    assert started.name == "freezone_get_workflow_skill"
    assert unrelated_failed is not None
    assert unrelated_failed.name is None
    assert completed is not None
    assert completed.name == "freezone_get_workflow_skill"


def test_hermes_tool_call_update_preserves_content_as_output(tmp_path):
    thread = hermes_sdk.HermesSdkThread(
        cli_path=tmp_path / "hermes",
        cwd=tmp_path,
        env={},
        model=None,
        username="local",
        session_id="session-1",
    )
    tool_names = {"tc-list": "freezone_get_workflow_skill"}

    result = thread._translate_notification(
        {
            "method": "session/update",
            "params": {
                "update": {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "tc-list",
                    "status": "completed",
                    "content": [
                        {
                            "type": "content",
                            "content": {
                                "type": "text",
                                "text": '{"skills":[{"id":"pixar-ip-brand-ad"}]}',
                            },
                        }
                    ],
                }
            },
        },
        "turn-1",
        tool_name_by_call_id=tool_names,
    )

    assert result is not None
    assert result.type == "tool_updated"
    assert result.name == "freezone_get_workflow_skill"
    assert result.status == "completed"
    assert result.output == [
        {
            "type": "content",
            "content": {
                "type": "text",
                "text": '{"skills":[{"id":"pixar-ip-brand-ad"}]}',
            },
        }
    ]


def test_hermes_tool_call_update_attaches_recent_freezone_structured_result(tmp_path):
    result_dir = tmp_path / "freezone-tool-results"
    result_dir.mkdir()
    payload = {
        "tool_name": "freezone_get_workflow_skill",
        "created_at": datetime.now(tz=timezone.utc).timestamp(),
        "input_hash": hermes_sdk.hashlib.sha256(b"{}").hexdigest(),
        "result": {"ok": True, "skills": [{"id": "pixar-ip-brand-ad"}]},
    }
    (result_dir / "freezone_get_workflow_skill-1-2.json").write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )
    thread = hermes_sdk.HermesSdkThread(
        cli_path=tmp_path / "hermes",
        cwd=tmp_path,
        env={"DRAMACLAW_FREEZONE_TOOL_RESULT_DIR": str(result_dir)},
        model=None,
        username="local",
        session_id="session-1",
    )
    tool_names = {"tc-list": "freezone_get_workflow_skill"}

    result = thread._translate_notification(
        {
            "method": "session/update",
            "params": {
                "update": {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "tc-list",
                    "status": "completed",
                    "content": {
                        "text": "freezone_get_workflow_skill result\n- **count:** 1"
                    },
                }
            },
        },
        "turn-1",
        tool_name_by_call_id=tool_names,
    )

    assert result is not None
    assert result.type == "tool_updated"
    assert result.name == "freezone_get_workflow_skill"
    assert result.status == "completed"
    assert result.output == {
        "text": "freezone_get_workflow_skill result\n- **count:** 1"
    }
    assert result.structured == {"ok": True, "skills": [{"id": "pixar-ip-brand-ad"}]}


def test_hermes_tool_call_update_rejects_receipt_from_different_input(tmp_path):
    result_dir = tmp_path / "freezone-tool-results"
    result_dir.mkdir()
    payload = {
        "tool_name": "freezone_get_workflow_skill",
        "created_at": datetime.now(tz=timezone.utc).timestamp(),
        "input_hash": hermes_sdk.hashlib.sha256(
            b'{"skill_id":"other-skill"}'
        ).hexdigest(),
        "result": {"ok": True, "skill_id": "other-skill"},
    }
    (result_dir / "freezone_get_workflow_skill-1-2.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )
    thread = hermes_sdk.HermesSdkThread(
        cli_path=tmp_path / "hermes",
        cwd=tmp_path,
        env={"DRAMACLAW_FREEZONE_TOOL_RESULT_DIR": str(result_dir)},
        model=None,
        username="local",
        session_id="session-1",
    )
    thread._tool_names_by_call_id["tc-list"] = "freezone_get_workflow_skill"
    thread._tool_inputs_by_call_id["tc-list"] = {"skill_id": "wanted-skill"}

    result = thread._translate_notification(
        {
            "method": "session/update",
            "params": {"update": {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "tc-list",
                "status": "completed",
                "content": {"text": "summarized"},
            }},
        },
        "turn-1",
    )

    assert result is not None
    assert result.structured is None


def test_recent_freezone_result_rejects_receipt_older_than_call(tmp_path):
    result_dir = tmp_path / "freezone-tool-results"
    result_dir.mkdir()
    arguments = {"skill_id": "wanted-skill"}
    payload = {
        "tool_name": "freezone_get_workflow_skill",
        "created_at": 100.0,
        "input_hash": hermes_sdk.hashlib.sha256(
            b'{"skill_id":"wanted-skill"}'
        ).hexdigest(),
        "result": {"ok": True, "skill_id": "wanted-skill"},
    }
    (result_dir / "freezone_get_workflow_skill-1-2.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )

    assert hermes_sdk._load_recent_freezone_tool_result(
        str(result_dir),
        "freezone_get_workflow_skill",
        tool_input=arguments,
        min_created_at=101.0,
        max_age_seconds=float("inf"),
    ) is None


def test_anonymous_hermes_tool_call_update_is_not_user_visible():
    event = SimpleNamespace(
        name=None,
        raw={
            "sessionUpdate": "tool_call_update",
            "toolCallId": "tc-skill-view",
            "status": "failed",
        },
    )

    assert chat_service._is_anonymous_hermes_tool_call_update(event)


def test_hermes_lifecycle_tool_updates_are_not_user_visible():
    events = [
        SimpleNamespace(
            name="freezone_get_workflow_skill",
            text="",
            raw={"sessionUpdate": "tool_call"},
        ),
        SimpleNamespace(
            name="freezone_get_workflow_skill",
            text="completed",
            raw={"sessionUpdate": "tool_call_update", "status": "completed"},
        ),
    ]

    assert all(chat_service._is_hermes_lifecycle_tool_update(event) for event in events)


def test_infer_display_tool_call_recovers_sketch_display_promise():
    inferred = chat_service._infer_display_tool_call_from_text(
        "全部显示",
        "我来为您显示全部37个beat的草图。正在为您展示第1集前12个beat的草图：",
        [],
    )

    assert inferred == ("dramaclaw_get_sketches", {"episode": 1})


def test_infer_display_tool_call_uses_recent_context_for_short_reply():
    inferred = chat_service._infer_display_tool_call_from_text(
        "全部显示",
        "正在为您展示前12个。",
        ["如果您需要查看全部37个草图，我可以分页显示。"],
    )

    assert inferred == ("dramaclaw_get_sketches", {"episode": 1})


def test_infer_display_tool_call_ignores_progress_status_language():
    inferred = chat_service._infer_display_tool_call_from_text(
        "进度怎样了",
        "当前进度如下：草图生成已完成，下面展示进度表。",
        ["如果您需要查看全部37个草图，我可以分页显示。"],
    )

    assert inferred is None


def test_infer_display_tool_call_requires_user_sketch_display_intent():
    inferred = chat_service._infer_display_tool_call_from_text(
        "看一下第2集草图",
        "正在为您展示第2集草图。",
        [],
    )

    assert inferred == ("dramaclaw_get_sketches", {"episode": 2})


def test_infer_display_tool_call_uses_sketch_candidate_tool_for_pool_terms():
    inferred = chat_service._infer_display_tool_call_from_text(
        "看第1集 Beat 3 的草图候选池",
        "正在为您展示 Beat 3 的草图候选。",
        [],
    )

    assert inferred == ("dramaclaw_get_sketch_candidates", {"episode": 1, "beat": 3})


def test_extract_display_tool_call_uses_named_tool_field():
    inferred = chat_service._extract_display_tool_call(
        {
            "sessionUpdate": "tool_call",
            "title": "tool",
            "name": "dramaclaw_get_sketches",
            "content": [
                {
                    "type": "content",
                    "content": {"type": "text", "text": '{"episode": 1}'},
                }
            ],
        }
    )

    assert inferred == ("dramaclaw_get_sketches", {"episode": 1})


def test_backend_api_get_default_uses_ipv4_loopback(monkeypatch):
    seen = {}

    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return None

        def read(self):
            return b'{"ok":true}'

    def fake_urlopen(req, timeout):
        seen["url"] = req.full_url
        return FakeResponse()

    monkeypatch.delenv("DRAMACLAW_API_URL", raising=False)
    monkeypatch.delenv("SUPERTALE_API_URL", raising=False)
    monkeypatch.delenv("NOVELVIDEO_API_URL", raising=False)
    monkeypatch.setenv("NOVELVIDEO_API_PORT", "8780")
    monkeypatch.setattr(chat_service, "urlopen", fake_urlopen)

    assert chat_service._backend_api_get("/api/v1/config", "token") == {"ok": True}
    assert seen["url"] == "http://127.0.0.1:8780/api/v1/config"


def test_backend_api_get_ignores_stale_legacy_supertale_url(monkeypatch):
    seen = {}

    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return None

        def read(self):
            return b'{"ok":true}'

    def fake_urlopen(req, timeout):
        seen["url"] = req.full_url
        return FakeResponse()

    monkeypatch.delenv("DRAMACLAW_API_URL", raising=False)
    monkeypatch.delenv("NOVELVIDEO_API_URL", raising=False)
    monkeypatch.setenv("SUPERTALE_API_URL", "http://localhost:7860")
    monkeypatch.setenv("NOVELVIDEO_API_PORT", "8780")
    monkeypatch.setattr(chat_service, "urlopen", fake_urlopen)

    assert chat_service._backend_api_get("/api/v1/config", "token") == {"ok": True}
    assert seen["url"] == "http://127.0.0.1:8780/api/v1/config"


@pytest.mark.anyio
async def test_deterministic_stream_redacts_local_paths(monkeypatch, tmp_path):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("NOVELVIDEO_OUTPUT_DIR", str(tmp_path / "output"))
    events = []

    async def on_event(event):
        events.append(event)

    message = await chat_service._stream_deterministic_assistant_reply(
        "admin",
        "project-a",
        "临时路径：~/Works/supertale-fe/src",
        on_event,
    )

    assert "~/Works/supertale-fe" not in message["content"]
    assert message["content"] == "临时路径：[本地路径]"
    assert events[0]["type"] == "assistant_delta"
    assert events[0]["text"] == "临时路径：[本地路径]"


@pytest.mark.anyio
async def test_fallback_display_does_not_use_pool_sketch_as_current_sketch(
    monkeypatch,
    tmp_path,
):
    project_dir = tmp_path / "project"
    sketch_dir = project_dir / "grids" / "ep001" / "sketch"
    sketch_dir.mkdir(parents=True)
    (sketch_dir / "beat_01_t123.png").write_bytes(b"fake")

    monkeypatch.setattr(
        chat_service,
        "_backend_api_get",
        lambda path, token: {
            "ok": True,
            "beats": [
                {
                    "beat_number": 1,
                    "sketch_url": "",
                    "frame_url": "",
                }
            ],
        },
    )

    specs = await chat_service._fallback_display_tool_ui_specs(
        "admin",
        "project-a",
        "dramaclaw_get_sketches",
        {"episode": 1},
        token="token",
        project_dir=project_dir,
    )

    assert specs == []


@pytest.mark.anyio
async def test_fallback_display_prefers_api_project_id(monkeypatch):
    seen_paths = []

    def fake_backend_api_get(path, token):
        seen_paths.append(path)
        return {
            "ok": True,
            "beats": [
                {
                    "beat_number": 1,
                    "sketch_url": "/static/projects/api-project/sketch.png?v=1",
                    "frame_url": "",
                }
            ],
        }

    monkeypatch.setattr(chat_service, "_backend_api_get", fake_backend_api_get)

    specs = await chat_service._fallback_display_tool_ui_specs(
        "local",
        "chat-scope",
        "dramaclaw_get_sketches",
        {"episode": 1, "project_id": "api-project"},
        token="token",
    )

    assert seen_paths == ["/api/v1/projects/api-project/episodes/1/beats"]
    assert len(specs) == 1
    root = specs[0]["root"]
    first_child = specs[0]["elements"][root]["children"][0]
    assert (
        specs[0]["elements"][first_child]["props"]["src"]
        == "/static/projects/api-project/sketch.png?v=1"
    )


@pytest.mark.anyio
async def test_fallback_display_groups_all_final_videos_into_one_spec(monkeypatch):
    seen_paths = []

    def fake_backend_api_get(path, token):
        seen_paths.append(path)
        if path.endswith("/episodes"):
            return {"ok": True, "data": [{"number": 1}, {"number": 2}, {"number": 3}]}
        episode = int(path.split("/")[-2])
        return {
            "ok": True,
            "data": {
                "exists": True,
                "video_url": f"/static/projects/api-project/ep{episode:03d}.mp4",
            },
        }

    monkeypatch.setattr(chat_service, "_backend_api_get", fake_backend_api_get)

    specs = await chat_service._fallback_display_tool_ui_specs(
        "local",
        "chat-scope",
        "dramaclaw_get_final_video",
        {"project_id": "api-project"},
        token="token",
    )

    assert len(specs) == 1
    root = specs[0]["root"]
    assert len(specs[0]["elements"][root]["children"]) == 3
    assert seen_paths == [
        "/api/v1/projects/api-project/episodes",
        "/api/v1/projects/api-project/episodes/1/final",
        "/api/v1/projects/api-project/episodes/2/final",
        "/api/v1/projects/api-project/episodes/3/final",
    ]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("tool_name", "asset_path"),
    [
        ("dramaclaw_get_scene_images", "scenes"),
        ("dramaclaw_get_character_media", "characters"),
    ],
)
async def test_asset_display_tools_request_authoritative_media_details(
    monkeypatch, tool_name, asset_path
):
    seen_paths = []

    def fake_backend_api_get(path, token):
        seen_paths.append(path)
        return {"ok": True, "data": []}

    monkeypatch.setattr(chat_service, "_backend_api_get", fake_backend_api_get)

    await chat_service._fallback_display_tool_ui_specs(
        "admin",
        "project-a",
        tool_name,
        {},
        token="token",
    )

    assert seen_paths == [f"/api/v1/projects/project-a/{asset_path}?summary=false"]


def test_codex_sessions_are_project_scoped_and_backend_independent(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("NOVELVIDEO_OUTPUT_DIR", str(tmp_path / "output"))

    chat_service._set_claude_session_id("admin", "project-a", "claude-session-1")
    assert (
        chat_service._get_claude_session_id("admin", "project-b") == "claude-session-1"
    )
    assert chat_service._get_codex_thread_id("admin", "project-b") is None

    chat_service._set_codex_thread_id("admin", "project-a", "codex-thread-1")
    assert chat_service._get_claude_session_id("admin", "project-b") == (
        "claude-session-1"
    )
    assert chat_service._get_codex_thread_id("admin", "project-a") == ("codex-thread-1")
    assert chat_service._get_codex_thread_id("admin", "project-b") is None

    chat_service._set_codex_thread_id("admin", "project-b", "codex-thread-2")
    chat_service._set_codex_thread_id("admin", "", "codex-home-thread")
    assert chat_service._get_codex_thread_id("admin", "project-a") == ("codex-thread-1")
    assert chat_service._get_codex_thread_id("admin", "project-b") == ("codex-thread-2")
    assert chat_service._get_codex_thread_id("admin", "") == "codex-home-thread"

    state_file = tmp_path / "state" / "admin" / "agent_sessions.json"
    assert state_file.exists()
    home_state_file = tmp_path / "state" / "admin" / "codex_sessions.json"
    assert json.loads(home_state_file.read_text(encoding="utf-8")) == {
        '["main","home",null,"session"]': (
            "codex-home-thread"
        ),
    }
    for project, thread_id, key in (
        ("project-a", "codex-thread-1", '["main","project","project-a","session"]'),
        ("project-b", "codex-thread-2", '["main","project","project-b","session"]'),
    ):
        project_state_file = (
            tmp_path
            / "state"
            / "admin"
            / project
            / "agents"
            / "codex"
            / "sessions.json"
        )
        assert json.loads(project_state_file.read_text(encoding="utf-8")) == {
            key: thread_id,
        }


def test_codex_freezone_threads_are_canvas_and_agent_scoped(monkeypatch, tmp_path):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))

    scope = {
        "agent_profile": "freezone:agent-1",
        "canvas_id": "canvas-a",
    }
    chat_service._set_codex_thread_id("admin", "project-a", "thread-canvas-a", **scope)
    chat_service._set_codex_thread_id(
        "admin",
        "project-a",
        "thread-canvas-b",
        agent_profile="freezone:agent-1",
        canvas_id="canvas-b",
    )
    chat_service._set_codex_thread_id(
        "admin",
        "project-a",
        "thread-agent-2",
        agent_profile="freezone:agent-2",
        canvas_id="canvas-a",
    )

    assert (
        chat_service._get_codex_thread_id("admin", "project-a", **scope)
        == "thread-canvas-a"
    )
    assert (
        chat_service._get_codex_thread_id(
            "admin",
            "project-a",
            agent_profile="freezone:agent-1",
            canvas_id="canvas-b",
        )
        == "thread-canvas-b"
    )
    assert (
        chat_service._get_codex_thread_id(
            "admin",
            "project-a",
            agent_profile="freezone:agent-2",
            canvas_id="canvas-a",
        )
        == "thread-agent-2"
    )
    assert chat_service._get_codex_thread_id("admin", "project-a") is None

    state_file = (
        tmp_path
        / "state"
        / "admin"
        / "project-a"
        / "agents"
        / "codex"
        / "sessions.json"
    )
    assert json.loads(state_file.read_text(encoding="utf-8")) == {
        '["freezone:agent-1","project","project-a","canvas-a","session"]': (
            "thread-canvas-a"
        ),
        '["freezone:agent-1","project","project-a","canvas-b","session"]': (
            "thread-canvas-b"
        ),
        '["freezone:agent-2","project","project-a","canvas-a","session"]': (
            "thread-agent-2"
        ),
    }


@pytest.mark.parametrize("old_key", [
    '["freezone:main","project","project-a","canvas-a"]',
    '["freezone:main","project","project-a","canvas-a","canvas-workflows-v36"]',
])
def test_codex_freezone_does_not_resume_threads_under_old_keys(
    monkeypatch, tmp_path, old_key
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    state_file = (
        tmp_path
        / "state"
        / "admin"
        / "project-a"
        / "agents"
        / "codex"
        / "sessions.json"
    )
    state_file.parent.mkdir(parents=True)
    state_file.write_text(
        json.dumps({old_key: "legacy-thread"}),
        encoding="utf-8",
    )

    assert (
        chat_service._get_codex_thread_id(
            "admin",
            "project-a",
            agent_profile="freezone:main",
            canvas_id="canvas-a",
        )
        is None
    )


def test_codex_main_thread_key_has_no_protocol_version():
    assert chat_service._codex_scope_key("project-a") == (
        '["main","project","project-a","session"]'
    )
    assert (
        chat_service._codex_scope_key("project-a", canvas_id="ignored-canvas")
        == '["main","project","project-a","session"]'
    )
    assert chat_service._codex_scope_key("") == '["main","home",null,"session"]'
    assert not hasattr(chat_service, "_CODEX_THREAD_PROTOCOL_VERSION")
    assert not hasattr(chat_service, "_CODEX_FREEZONE_THREAD_PROTOCOL_VERSION")


@pytest.mark.parametrize("old_key", [
    "project:project-a",
    '["main","project","project-a","tool-discovery-v2"]',
    '["main","project","project-a","tool-discovery-v3"]',
    '["main","project","project-a","tool-discovery-v4"]',
])
def test_codex_main_does_not_resume_threads_under_old_keys(
    monkeypatch, tmp_path, old_key
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    state_file = (
        tmp_path
        / "state"
        / "admin"
        / "project-a"
        / "agents"
        / "codex"
        / "sessions.json"
    )
    state_file.parent.mkdir(parents=True)
    state_file.write_text(
        json.dumps({old_key: "legacy-thread"}), encoding="utf-8"
    )

    assert chat_service._get_codex_thread_id("admin", "project-a") is None


def test_codex_freezone_resumes_thread_in_same_scope(monkeypatch, tmp_path):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    chat_service._set_codex_thread_id(
        "admin", "project-a", "thread-1",
        agent_profile="freezone:main", canvas_id="canvas-a",
    )

    assert chat_service._get_codex_thread_id(
        "admin", "project-a", agent_profile="freezone:main", canvas_id="canvas-a",
    ) == "thread-1"


@pytest.mark.anyio
async def test_codex_canvas_archive_removes_only_matching_scope(monkeypatch, tmp_path):
    project_state = tmp_path / "project-state"
    sessions = project_state / "agents" / "codex" / "sessions.json"
    sessions.parent.mkdir(parents=True)
    canvas_a = chat_service._codex_scope_key(
        "project-a", agent_profile="freezone:main", canvas_id="canvas-a"
    )
    canvas_b = chat_service._codex_scope_key(
        "project-a", agent_profile="freezone:main", canvas_id="canvas-b"
    )
    canvas_a_agent_2 = chat_service._codex_scope_key(
        "project-a", agent_profile="freezone:agent-2", canvas_id="canvas-a"
    )
    mainline = chat_service._codex_scope_key("project-a")
    sessions.write_text(
        json.dumps(
            {
                canvas_a: "thread-a",
                canvas_a_agent_2: "thread-agent-2",
                '["freezone:main","project","project-a","canvas-a",'
                '"canvas-workflows-v36"]': "thread-old-versioned",
                '["freezone:main","project","project-a","canvas-a"]': "thread-old-plain",
                canvas_b: "thread-b",
                mainline: "thread-mainline",
            }
        ),
        encoding="utf-8",
    )
    calls = []
    monkeypatch.setattr(
        chat_service,
        "_control_codex_thread",
        lambda operation, thread_id, turn_id=None: calls.append(
            (operation, thread_id, turn_id)
        )
        or True,
    )

    count = await chat_service.archive_codex_canvas_threads(
        "admin", "project-a", "canvas-a", project_state_dir=project_state
    )

    assert count == 4
    assert calls == [
        ("archive", "thread-a", None),
        ("archive", "thread-agent-2", None),
        ("archive", "thread-old-plain", None),
        ("archive", "thread-old-versioned", None),
    ]
    assert json.loads(sessions.read_text(encoding="utf-8")) == {
        canvas_b: "thread-b",
        mainline: "thread-mainline",
    }


@pytest.mark.anyio
async def test_codex_project_delete_covers_unique_threads(monkeypatch, tmp_path):
    project_state = tmp_path / "project-state"
    sessions = project_state / "agents" / "codex" / "sessions.json"
    sessions.parent.mkdir(parents=True)
    sessions.write_text(
        json.dumps(
            {
                chat_service._codex_scope_key("project-a"): "thread-mainline",
                chat_service._codex_scope_key(
                    "project-a",
                    agent_profile="freezone:main",
                    canvas_id="canvas-a",
                ): "thread-freezone",
                chat_service._codex_scope_key(
                    "project-a",
                    agent_profile="freezone:agent-2",
                    canvas_id="canvas-a",
                ): "thread-freezone",
            }
        ),
        encoding="utf-8",
    )
    calls = []
    monkeypatch.setattr(
        chat_service,
        "_control_codex_thread",
        lambda operation, thread_id, turn_id=None: calls.append(
            (operation, thread_id, turn_id)
        )
        or True,
    )

    count = await chat_service.delete_codex_project_threads(
        "admin", "project-a", project_state_dir=project_state
    )

    assert count == 2
    assert calls == [
        ("delete", "thread-freezone", None),
        ("delete", "thread-mainline", None),
    ]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("tool_mode", "store_scope", "expected_profile", "expected_canvas"),
    [
        ("default", None, "main", None),
        (
            "freezone_canvas",
            ChatScope(
                kind="project",
                id="project-a",
                surface="freezone",
                canvas_id="canvas-a",
                agent_id="agent-2",
            ),
            "freezone:agent-2",
            "canvas-a",
        ),
    ],
)
async def test_codex_stream_passes_conversation_scope_to_thread_builder(
    monkeypatch,
    tmp_path,
    tool_mode,
    store_scope,
    expected_profile,
    expected_canvas,
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("NOVELVIDEO_RUNTIME_DIR", str(tmp_path / "runtime"))
    captured: dict[str, object] = {}
    revoked: list[str] = []
    history_sentinel = "CHATDB_HISTORY_MUST_NOT_REACH_CODEX"
    if store_scope is not None:
        chat_store.append_message("admin", store_scope, "assistant", history_sentinel)
        chat_store.append_message(
            "admin",
            store_scope,
            "agent_notification",
            "[CANVAS_BACKGROUND_RESULT] Do not rerun generation. [/CANVAS_BACKGROUND_RESULT]",
        )

    class FakeAuthPort:
        async def revoke_agent_session(self, token):
            revoked.append(token)

    async def fake_create_token(*args, **kwargs):  # noqa: ARG001
        return "agent-token"

    class FakeThread:
        async def stream(self, prompt):
            captured["prompt"] = prompt
            yield SimpleNamespace(
                type="thread_started",
                thread_id="codex-thread",
                turn_id="codex-turn",
            )
            yield SimpleNamespace(
                type="turn_started",
                thread_id="codex-thread",
                turn_id="codex-turn",
                status="inProgress",
                raw={"runtime": "codex", "method": "turn/started"},
            )
            yield SimpleNamespace(
                type="plan_update",
                text="Inspect the project",
                entries=[{"step": "List projects", "status": "inProgress"}],
                raw={"runtime": "codex", "method": "turn/plan/updated"},
            )
            yield SimpleNamespace(
                type="item_started",
                item={"type": "reasoning", "id": "r-1", "summary": []},
                started_at_ms=1,
            )
            yield SimpleNamespace(
                type="item_delta", item_id="r-1", name="reasoning",
                text="Checking projects", summary_index=0,
            )
            yield SimpleNamespace(
                type="thought_delta",
                text="Checking projects",
                name="reasoning_summary",
                raw={
                    "runtime": "codex",
                    "method": "item/reasoning/summaryTextDelta",
                },
            )
            yield SimpleNamespace(
                type="item_completed",
                item={"type": "reasoning", "id": "r-1", "summary": ["Checking projects"]},
            )
            yield SimpleNamespace(
                type="tool_started",
                text="",
                name="dramaclaw.list_projects",
                call_id="call-1",
                status="running",
                input={"limit": 1},
                output=None,
                error=None,
                structured=None,
                raw={"runtime": "codex", "method": "item/started"},
            )
            yield SimpleNamespace(
                type="usage_update",
                usage={"last": {"inputTokens": 10}},
                raw={"runtime": "codex", "method": "thread/tokenUsage/updated"},
            )
            yield SimpleNamespace(
                type="turn_completed",
                thread_id="codex-thread",
                turn_id="codex-turn",
                status="completed",
                disposition="completed",
                error=None,
                raw={"runtime": "codex", "method": "turn/completed"},
            )
            yield SimpleNamespace(
                type="complete",
                thread_id="codex-thread",
                text=(
                    json.dumps(
                        {"message": "done", "mode": "read_only", "canvas_receipts": []}
                    )
                    if tool_mode == "freezone_canvas"
                    else "done"
                ),
            )

    def fake_build_thread(*args, **kwargs):
        captured.update(kwargs)
        token_file = Path(kwargs["agent_token_file"])
        assert token_file.read_text(encoding="utf-8") == "agent-token"
        assert token_file.stat().st_mode & 0o777 == 0o600
        return FakeThread()

    monkeypatch.setattr(
        chat_service,
        "_create_page_agent_session_token",
        fake_create_token,
    )
    monkeypatch.setattr(chat_service, "_build_codex_thread", fake_build_thread)
    monkeypatch.setattr(chat_service, "get_auth_session_port", lambda: FakeAuthPort())
    monkeypatch.setattr(hermes_sdk, "_issue_turn_capability", lambda **kwargs: None)

    events = []

    async def collect_event(event):
        events.append(event)

    await chat_service._stream_assistant_reply_codex(
        "admin",
        "project-a",
        "hello",
        collect_event,
        project_state_dir=tmp_path / "state" / "admin" / "project-a",
        tool_mode=tool_mode,
        surface_context={"freezone_canvas_id": "canvas-a"},
        store_scope=store_scope,
        turn_id="business-turn",
        route_prompt="hello",
    )

    assert captured["agent_profile"] == expected_profile
    assert captured["tool_mode"] == tool_mode
    assert captured["canvas_id"] == expected_canvas
    assert captured["turn_id"] == "business-turn"
    assert captured["prompt"] == "hello"
    assert captured["client_user_message_id"] == "business-turn"
    for key in ("prompt", "turn_context", "execution_context"):
        assert history_sentinel not in captured[key]
    assert "[USER_MESSAGE]" not in captured["turn_context"]
    protocol = chat_service._codex_protocol_text(tool_mode)
    assert not Path(captured["agent_token_file"]).exists()
    assert revoked == ["agent-token"]
    if tool_mode == "freezone_canvas":
        for text in (
            "Do not rerun generation",
            "[FREEZONE_CANVAS_CONTEXT]",
            "canvas_id: canvas-a",
            "generation_parameter_round: business-turn",
            "Historical clarification answers",
            "they never count as confirmation for this round",
        ):
            assert text in captured["turn_context"]
        for text in (
            "[FREEZONE_CANVAS_ASSISTANT]",
            "references/custom-topology.md",
            "Do not use freezone_emit_canvas_command for a workflow",
        ):
            assert text in protocol
            assert text not in captured["turn_context"]
        assert "scope-filtered concrete operations" in protocol
        assert "call the selected tool directly" in protocol
        assert "custom-topology reference" in protocol
        assert "top-level schema_version plus skill.id and skill.version" in protocol
        assert "Never invent, abbreviate, or reconstruct an operation_id" in protocol
        assert "reserved input/resource/asset stages" in protocol
        assert "business totals belong in the compact Intent" in protocol
        assert (
            "explicitly enumerates canvas nodes and a dependency graph"
            in protocol
        )
        assert "freezone_prepare_workflow_plan_draft once" in protocol
        assert (
            "dependency_for only controls execution order and never consumes source output"
            in protocol
        )
        assert "must not use dependency_for" in protocol
        assert "expected_node_count" in protocol
        assert "placeholder graph such as A/B" in protocol
        assert "a user selection cannot authorize that bypass" in protocol
        assert "short-drama production Skill" in protocol
        assert "not a Workflow catalog skill_id" in protocol
        assert (
            "never pass dramaclaw-workflows to workflow_skill_get"
            in protocol
        )
        assert "call freezone_request_user_clarification once" in protocol
        assert "never include questions in the same call" in protocol
        assert "applies only to image and video for now" in protocol
        assert "run_after_create=true" in protocol
        assert "Workflows bound to story targets must explicitly pass run_after_create" in (
            protocol
        )
        assert "A terse confirmation such as 可以 or 确认 inherits" in (
            protocol
        )
        assert "video_generation_mode" in protocol
        assert "omit generation_media_types" in protocol
    else:
        assert "[DRAMACLAW_MAINLINE_SCOPE]" in protocol
        assert "[FREEZONE_CANVAS_ASSISTANT]" not in protocol
        assert "[FREEZONE_CANVAS_ASSISTANT]" not in captured["turn_context"]
        assert "[FREEZONE_CANVAS_ASSISTANT]" not in captured["prompt"]
        assert "scope-filtered concrete MCP tools" in protocol
    expected_events = [
        "thread_started",
        "turn_started",
        "plan_update",
        "item",
        "item_delta",
        "item",
        "tool_started",
        "usage_update",
        "turn_completed",
        "done",
    ]
    assert [event["type"] for event in events] == expected_events
    assert events[2] == {
        "type": "plan_update",
        "text": "Inspect the project",
        "entries": [{"step": "List projects", "status": "inProgress"}],
    }
    assert events[4] == {
        "type": "item_delta",
        "message_id": "assistant:codex-turn",
        "item_id": "r-1",
        "kind": "reasoning",
        "offset": 0,
        "text": "Checking projects",
    }
    assert events[6]["name"] == "dramaclaw.list_projects"
    assert events[6]["result_json"] is None
    assert events[7] == {
        "type": "usage_update",
        "usage": {"last": {"inputTokens": 10}},
    }
    assert all("raw" not in event for event in events)
    assert all("method" not in event for event in events)
    assert events[-1] == {"type": "done", "message": None}


@pytest.mark.anyio
@pytest.mark.parametrize("script_upload_guidance", [False, True])
async def test_codex_stream_separates_execution_context(
    monkeypatch, tmp_path, script_upload_guidance
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("NOVELVIDEO_RUNTIME_DIR", str(tmp_path / "runtime"))
    captured = {}

    class FakeThread:
        async def stream(self, prompt):
            captured["prompt"] = prompt
            yield SimpleNamespace(type="complete", thread_id=None, text="ok")

    class FakeAuthPort:
        async def revoke_agent_session(self, _token):
            pass

    async def fake_create_token(*_args, **_kwargs):
        return "agent-token"

    def fake_build_thread(*_args, **kwargs):
        captured.update(kwargs)
        return FakeThread()

    async def on_event(_event):
        pass

    monkeypatch.setattr(chat_service, "_create_page_agent_session_token", fake_create_token)
    monkeypatch.setattr(chat_service, "_build_codex_thread", fake_build_thread)
    monkeypatch.setattr(chat_service, "get_auth_session_port", lambda: FakeAuthPort())
    monkeypatch.setattr(hermes_sdk, "_issue_turn_capability", lambda **_kwargs: None)

    await chat_service._stream_assistant_reply_codex(
        "viewer", "project-a", "hello\n[CANVAS_REFS]\nnode-1\n[/CANVAS_REFS]", on_event,
        route_prompt="hello",
        **({"script_upload_guidance": True} if script_upload_guidance else {}),
    )

    assert captured["prompt"] == "hello"
    assert captured["execution_context"] == "[CANVAS_REFS]\nnode-1\n[/CANVAS_REFS]"
    assert "[DRAMACLAW_EXECUTION_CONTEXT]" not in captured["turn_context"]
    assert (
        chat_service._DRAMACLAW_SCRIPT_UPLOAD_MODEL_REPLY_INSTRUCTIONS.strip()
        in captured["turn_context"]
    ) is script_upload_guidance


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("backend", "prompt", "guidance"),
    [
        ("codex", "帮我写一个赛博朋克短剧剧本", True),
        ("codex", "hello", False),
        ("hermes", "帮我写一个赛博朋克短剧剧本", True),
    ],
)
async def test_script_creation_dispatch_preserves_backend_prompt(
    monkeypatch, tmp_path, backend, prompt, guidance
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(chat_service, "_chat_backend", lambda: backend)
    captured = {}

    async def fake_stream(_username, _project, prompt, _on_event, **kwargs):
        captured["prompt"] = prompt
        captured.update(kwargs)
        return {"role": "assistant", "content": "ok"}

    async def on_event(_event):
        pass

    monkeypatch.setattr(chat_service, f"_stream_assistant_reply_{backend}", fake_stream)
    await chat_service.stream_assistant_reply("viewer", "project-a", prompt, on_event)

    if backend == "codex":
        assert captured["prompt"] == prompt
        assert captured["script_upload_guidance"] is guidance
    else:
        assert captured["prompt"] == chat_service._script_creation_model_reply_prompt(prompt)


def test_codex_freezone_instructions_forbid_invented_resource_uris():
    instructions = chat_service._CODEX_FREEZONE_DEVELOPER_INSTRUCTIONS

    assert "never invent a project:// Skill URI" in instructions
    assert "never request a canvas:// resource" in instructions
    assert "freezone_get_canvas_ontology" in instructions
    assert "one and only run request" in instructions
    assert "never call freezone_run_workflow again in the same turn" in instructions
    assert "pass run_after_create=true at prepare time" in instructions
    assert (
        "freezone_confirm_workflow_draft does not accept run_after_create" in instructions
    )
    assert "not a Workflow catalog skill_id" in instructions
    assert "text-to-image for a pure image workflow" in instructions
    assert "text-to-image-video" in instructions
    assert "Never ask for a duplicate 'create and run' confirmation" in instructions
    assert "the Freezone write tool creates that card" in instructions
    assert "never use the built-in request_user_input tool" in instructions
    assert "Never call create_goal for a canvas request" in instructions
    assert "one-node workflow is still a workflow" in instructions
    assert "do not read node detail before starting it" in instructions
    assert "freezone_run_node_action" in instructions

    canvas_instructions = chat_service._FREEZONE_CANVAS_ASSISTANT_INSTRUCTIONS
    assert "pure image workflow must use text-to-image" in canvas_instructions
    assert "one-node workflow is still a workflow" in canvas_instructions
    assert "do not read node detail before starting it" in canvas_instructions
    assert "freezone_run_node_action" in canvas_instructions
    assert "dramaclaw_confirm_interactive_story_stages" in canvas_instructions
    assert "dramaclaw_get_interactive_story_progress" in canvas_instructions
    assert "stage-guidance" in canvas_instructions
    assert "Stage confirmation itself does not generate media" in canvas_instructions
    assert "without a successful persisted" in canvas_instructions
    previz_rule = canvas_instructions.index("预演台/previz requests")
    assert previz_rule < canvas_instructions.index("load\n  and follow the dramaclaw-workflows")
    assert "are previzNode scene edits, not media generation" in canvas_instructions
    assert "the one empty previzNode of a 预演台 request" in canvas_instructions
    assert "dry-run the same\n  {type: update_node_data" in canvas_instructions


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        ("当前角色和场景都完成了", True),
        ("当前角色和场景已经完成了，可以做分镜了", True),
        ("分镜确认完成，继续进入视频", True),
        ("角色和场景完成了吗？", False),
        ("场景还没完成", False),
        ("分镜需要返工重做", False),
        ("视频已经生成完成", False),
        ("角色图片做好了，帮我看下下载地址。", False),
        ("继续生成角色参考图", False),
        ("角色参考图已经做好了", False),
        ("继续查看角色素材", False),
        ("继续写角色介绍", False),
        ("确认角色阶段完成", True),
        ("确认角色阶段完成，再生成场景参考图", True),
        ("先不要确认角色阶段完成", False),
        ("先别确认场景阶段完成", False),
        ("暂时不确认分镜阶段完成", False),
        ("不用确认交付阶段通过", False),
        ("无需确认验收阶段完成", False),
        ("不需要确认角色阶段完成", False),
        ("先不要马上确认角色阶段完成", False),
        ("先不要 再 确认角色阶段完成", False),
        ("当前角色阶段已完成，先不要确认", False),
        ("确认角色阶段完成，不用再生成角色图片", True),
        ("别再生成角色图片，确认角色阶段完成", True),
        ("分别确认角色和场景阶段完成", True),
        ("请特别确认角色阶段完成", True),
    ],
)
def test_interactive_story_manual_stage_confirmation_intent(prompt, expected):
    assert (
        chat_service._interactive_story_stage_confirmation_requested(prompt)
        is expected
    )


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        ("角色和场景确认完成", "阶段确认未写入"),
        ("Confirm the character and scene stages", "Stage confirmation was not saved"),
    ],
)
def test_stage_confirmation_failure_uses_prompt_language(prompt, expected):
    assert chat_service._stage_confirmation_not_written_message(prompt).startswith(expected)


@pytest.mark.parametrize(
    ("canvas_kind", "prompt", "confirm_written", "blocked"),
    [
        ("ordinary", "角色图片做好了，帮我看下下载地址。", False, False),
        ("ordinary", "继续生成角色参考图", False, False),
        ("ordinary", "当前角色和场景都完成了", False, False),
        ("missing", "当前角色和场景都完成了", False, False),
        ("outline", "当前角色和场景都完成了", False, False),
        ("other_canvas", "当前角色和场景都完成了", False, False),
        ("other_project", "当前角色和场景都完成了", False, False),
        ("fake_group", "当前角色和场景都完成了", False, False),
        ("corrupt", "当前角色和场景都完成了", False, False),
        ("story", "角色图片做好了，帮我看下下载地址。", False, False),
        ("story", "继续生成角色参考图", False, False),
        ("story", "先不要确认角色阶段完成", False, False),
        ("story", "先别确认场景阶段完成", False, False),
        ("story", "确认角色阶段完成，不用再生成角色图片", False, True),
        ("story", "分别确认角色和场景阶段完成", False, True),
        ("story", "当前角色和场景都完成了", False, True),
        ("story", "当前角色和场景都完成了", True, False),
    ],
)
async def test_codex_stage_confirmation_is_bound_to_existing_story_and_user_intent(
    monkeypatch, tmp_path, canvas_kind, prompt, confirm_written, blocked
):
    from novelvideo.freezone import canvas_store

    state_dir = tmp_path / "state" / "project-a"
    project_dir = tmp_path / "managed-output" / "project-a"
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("NOVELVIDEO_RUNTIME_DIR", str(tmp_path / "runtime"))
    story_node = {
        "id": "story-group",
        "type": "groupNode",
        "data": {"storyGroup": True, "interactiveStoryId": "story-a"},
    }
    payload = {"revision": 1, "nodes": [], "edges": []}
    if canvas_kind == "story":
        payload["nodes"] = [story_node]
    elif canvas_kind == "fake_group":
        payload["nodes"] = [{**story_node, "data": {"storyGroup": False}}]
    elif canvas_kind == "outline":
        payload["metadata"] = {"interactiveStoryOutline": {"status": "confirmed"}}
    if canvas_kind != "missing":
        path = canvas_store.canvas_path(project_dir, "canvas-a")
        path.parent.mkdir(parents=True)
        path.write_text("{" if canvas_kind == "corrupt" else json.dumps(payload))
    if canvas_kind in {"other_canvas", "other_project"}:
        other_project = (
            project_dir if canvas_kind == "other_canvas" else tmp_path / "project-b"
        )
        other_canvas = "canvas-b" if canvas_kind == "other_canvas" else "canvas-a"
        path = canvas_store.canvas_path(other_project, other_canvas)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({**payload, "nodes": [story_node]}))

    async def authorize(**kwargs):
        return None

    async def create_token(*args, **kwargs):
        return "agent-token"

    class AuthPort:
        async def revoke_agent_session(self, token):
            assert token == "agent-token"

    reply_text = "正常画布回复。"
    confirmation = None
    if confirm_written:
        receipt = {
            "ok": True,
            "project_id": "project-a",
            "canvas_id": "canvas-a",
            "story_id": "story-a",
            "revision": 2,
            "refresh_canvas": True,
            "confirmed_stages": ["characters", "scenes"],
        }
        confirmation = SimpleNamespace(
            type="tool_updated",
            name="dramaclaw_interactive_story.dramaclaw_confirm_interactive_story_stages",
            text="[mcp:completed] stage confirmation",
            call_id="confirm-call",
            status="completed",
            input={"story_id": "story-a"},
            output=receipt,
            structured=receipt,
            error=None,
        )

    class Thread:
        async def stream(self, request):
            for event in _codex_turn_events(reply_text, tool=confirmation):
                yield event

    monkeypatch.setattr(chat_service, "authorize_hermes_launch", authorize)
    monkeypatch.setattr(chat_service, "_create_page_agent_session_token", create_token)
    monkeypatch.setattr(chat_service, "_build_codex_thread", lambda *a, **kw: Thread())
    monkeypatch.setattr(chat_service, "get_auth_session_port", lambda: AuthPort())
    monkeypatch.setattr(hermes_sdk, "_issue_turn_capability", lambda **kw: None)
    scope = ChatScope(
        kind="project",
        id="project-a",
        surface="freezone",
        canvas_id="canvas-a",
        agent_id="main",
        state_dir=str(state_dir),
    )
    events = []

    async def collect(event):
        events.append(event)

    result = await chat_service._stream_assistant_reply_codex(
        "admin",
        "project-a",
        prompt,
        collect,
        project_dir=project_dir,
        project_state_dir=state_dir,
        tool_mode="freezone_canvas",
        store_scope=scope,
        turn_id="business-turn",
        # Client metadata must never make an ordinary persisted canvas a story.
        surface_context={"freezone_canvas_id": "canvas-a", "nodes": [story_node]},
    )

    assert result is None
    assert events[-1] == {"type": "done", "message": None}
    with chat_store.connect("admin", scope) as conn:
        rows = conn.execute("SELECT role, content, turn_id FROM chat_messages").fetchall()
    assert [tuple(row) for row in rows] == (
        [("system", chat_service._stage_confirmation_not_written_message(prompt), "business-turn")]
        if blocked else []
    )
    assert [
        event["card"] for event in events
        if event["type"] == "item" and event["card"] is not None
        and event["card"]["type"] == "text"
    ] == [
        {"id": "m-1", "type": "text", "text": ""},
        {"id": "m-1", "type": "text", "text": reply_text},
    ]
    thread_id = chat_service._get_codex_thread_id(
        "admin",
        "project-a",
        agent_profile="freezone:main",
        canvas_id="canvas-a",
        project_state_dir=state_dir,
    )
    assert thread_id == "codex-thread"


def test_codex_scope_thread_reset_is_removed():
    from novelvideo.chat import session_registry

    assert not hasattr(chat_service, "reset_codex_scope_thread")
    assert not hasattr(session_registry, "reset_codex_scope_thread")


def test_codex_skill_locator_says_workflow_server_cannot_read_skill_files(tmp_path):
    workspace = tmp_path / "workspace"
    skill = workspace / ".agents" / "skills" / "dramaclaw-workflows" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("# Workflow skill\n", encoding="utf-8")

    instructions = chat_service._codex_agent_skill_locator_instructions(workspace)

    assert instructions.endswith(
        "workflow_catalog_server is only for Workflow Catalog discovery and compilation. "
        "It reads only dramaclaw-workflow:// URIs and cannot read file:// Agent Skill files. "
    )


def test_codex_freezone_thread_advertises_exact_agent_skill_locator(
    monkeypatch,
    tmp_path,
):
    workspace = tmp_path / "project-workspace"
    skill = workspace / ".agents" / "skills" / "dramaclaw-workflows" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("# Workflow skill\n", encoding="utf-8")
    captured = {}

    class FakeCodexClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def thread_start(self):
            return "new-thread"

    monkeypatch.setattr(
        chat_service,
        "ensure_user_codex_workspace",
        lambda *_args, **_kwargs: (workspace, tmp_path / "codex-home"),
    )
    monkeypatch.setattr(chat_service, "_build_codex_env", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(
        chat_service,
        "_codex_turn_gateway_credentials",
        lambda _authorization: ("turn-key", "https://gateway.example/v1"),
    )
    monkeypatch.setattr(
        chat_service, "_codex_gateway_config_overrides", lambda _url: ()
    )
    monkeypatch.setattr(
        chat_service, "_codex_mcp_config_overrides", lambda _servers: ()
    )
    monkeypatch.setattr(
        chat_service, "_get_codex_thread_id", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(chat_service, "CodexClient", FakeCodexClient)

    thread = chat_service._build_codex_thread(
        "admin",
        "project-a",
        "agent-token",
        authorization=None,
        agent_profile="freezone:main",
        tool_mode="freezone_canvas",
        turn_context="TURN",
        execution_context="PAGE",
        client_user_message_id="turn-1",
    )

    assert (
        captured["developer_instructions"]
        == chat_service._CODEX_SESSION_DEVELOPER_INSTRUCTIONS
    )
    protocol_entries = [
        entry for key, entry in captured["additional_context"].items()
        if key.startswith("dramaclaw-protocol")
    ]
    assert protocol_entries
    assert all(entry["kind"] == "application" for entry in protocol_entries)
    assert captured["additional_context"]["dramaclaw-turn"] == {
        "value": "TURN", "kind": "application",
    }
    assert captured["additional_context"]["dramaclaw-execution-context"] == {
        "value": "PAGE", "kind": "untrusted",
    }
    assert captured["client_user_message_id"] == "turn-1"
    match = re.search(
        r"\[DRAMACLAW_AGENT_SKILL_LOCATORS\]\n(.*?)\n"
        r"\[/DRAMACLAW_AGENT_SKILL_LOCATORS\]",
        "".join(entry["value"] for entry in protocol_entries),
        re.DOTALL,
    )
    assert thread == "new-thread"
    assert match is not None
    assert json.loads(match.group(1)) == {
        "agent_skills": [
            {
                "name": "dramaclaw-workflows",
                "server": "dramaclaw",
                "uri": skill.resolve().as_uri(),
            }
        ],
        "workflow_catalog_server": "dramaclaw_workflows",
    }


def test_codex_exact_node_action_thread_uses_the_shared_gateway_config(
    monkeypatch,
    tmp_path,
):
    captured = {}
    skill = (
        tmp_path
        / "workspace"
        / ".agents"
        / "skills"
        / "dramaclaw-workflows"
        / "SKILL.md"
    )
    skill.parent.mkdir(parents=True)
    skill.write_text("# Workflow skill\n", encoding="utf-8")

    class FakeCodexClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def thread_start(self):
            return "new-thread"

    monkeypatch.setattr(
        chat_service,
        "ensure_user_codex_workspace",
        lambda *_args, **_kwargs: (tmp_path / "workspace", tmp_path / "codex-home"),
    )
    monkeypatch.setattr(chat_service, "_build_codex_env", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(
        chat_service,
        "_codex_turn_gateway_credentials",
        lambda _authorization: ("turn-key", "https://gateway.example/v1"),
    )
    gateway_options = []

    def fake_gateway_overrides(_url, **kwargs):
        gateway_options.append(kwargs)
        return ()

    monkeypatch.setattr(
        chat_service, "_codex_gateway_config_overrides", fake_gateway_overrides
    )
    monkeypatch.setattr(
        chat_service, "_codex_mcp_config_overrides", lambda _servers: ()
    )
    monkeypatch.setattr(
        chat_service, "_get_codex_thread_id", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(chat_service, "CodexClient", FakeCodexClient)

    thread = chat_service._build_codex_thread(
        "admin",
        "project-a",
        "agent-token",
        authorization=None,
        agent_profile="freezone:main",
        tool_mode="freezone_canvas",
        request_prompt=(
            "请执行当前画布中名为『红杯展示背景音乐』的现有音频节点，"
            "先更新音乐参数，再运行 generate_audio。"
        ),
    )

    assert thread == "new-thread"
    # One node-level configuration serves every turn; exact node actions no
    # longer switch the shared App Server to a different model catalog.
    assert gateway_options == [{}]
    assert captured["thread_config_overrides"] == ()


def test_codex_exact_audio_planner_has_no_canvas_tools_and_uses_plan_schema(
    monkeypatch, tmp_path
):
    captured = {}
    mcp_inputs = []

    class FakeCodexClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def thread_start(self):
            return "planner-thread"

        def thread_resume(self, _thread_id):
            pytest.fail("the stateless exact-audio planner must not resume a chat thread")

    monkeypatch.setattr(
        chat_service,
        "ensure_user_codex_workspace",
        lambda *_args, **_kwargs: (tmp_path / "workspace", tmp_path / "codex-home"),
    )
    monkeypatch.setattr(chat_service, "_build_codex_env", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(
        chat_service,
        "_codex_turn_gateway_credentials",
        lambda _authorization: ("turn-key", "https://gateway.example/v1"),
    )
    monkeypatch.setattr(
        chat_service, "_codex_gateway_config_overrides", lambda _url: ()
    )

    def fake_mcp_overrides(servers):
        mcp_inputs.append(servers)
        return ()

    monkeypatch.setattr(
        chat_service, "_codex_mcp_config_overrides", fake_mcp_overrides
    )
    monkeypatch.setattr(
        chat_service, "_get_codex_thread_id", lambda *_args, **_kwargs: "old-thread"
    )
    monkeypatch.setattr(chat_service, "CodexClient", FakeCodexClient)

    thread = chat_service._build_codex_thread(
        "admin",
        "project-a",
        "agent-token",
        authorization=None,
        agent_profile="freezone:main",
        tool_mode="freezone_canvas",
        request_prompt="执行现有节点并运行 generate_audio",
        exact_audio_action_plan=True,
    )

    assert thread == "planner-thread"
    assert mcp_inputs == [{}]
    assert (
        captured["developer_instructions"]
        == chat_service._CODEX_EXACT_AUDIO_ACTION_PLANNER_INSTRUCTIONS
    )
    assert captured["output_schema"] == chat_service._CODEX_EXACT_AUDIO_ACTION_PLAN_SCHEMA
    assert captured.get("additional_context") is None
    assert captured.get("client_user_message_id") is None


def test_clarification_without_interface_is_not_retried_or_moved():
    skill = (
        Path(chat_service.__file__).resolve().parents[1]
        / "agent_skills"
        / "dramaclaw-workflows"
        / "SKILL.md"
    ).read_text(encoding="utf-8")
    for instructions in (
        chat_service._codex_developer_instructions("freezone_canvas"),
        chat_service._FREEZONE_CANVAS_ASSISTANT_INSTRUCTIONS,
        skill,
    ):
        assert "clarification_ui_unavailable" in instructions


def test_named_recipe_distinguishes_existing_output_from_external_media_input():
    for instructions in (
        chat_service._codex_developer_instructions("freezone_canvas"),
        chat_service._FREEZONE_CANVAS_ASSISTANT_INSTRUCTIONS,
    ):
        assert (
            "named Recipe already bound to an existing standalone output node"
            in instructions
        )
        assert "freezone_run_node_action" in instructions
        assert "never substitute freezone_update_node_data" in instructions
        assert "existing media node is only the source or reference" in instructions
        assert "external_inputs" in instructions
        assert "reference_inputs" in instructions
        assert "never use freezone_get_node_action_catalog" in instructions
        assert "do not recreate" in instructions
        assert "copy the source node" in instructions


def test_explicit_standalone_node_edit_does_not_trigger_recipe_generation():
    for instructions in (
        chat_service._codex_developer_instructions("freezone_canvas"),
        chat_service._FREEZONE_CANVAS_ASSISTANT_INSTRUCTIONS,
    ):
        assert "edit fields on one existing standalone node without generating" in instructions
        assert "freezone_update_node_data" in instructions
        assert "do not call freezone_run_node_action" in instructions


@pytest.mark.anyio
@pytest.mark.parametrize(
    "tool_outcome",
    [
        "missing",
        "success",
        "failure",
        "blocked",
        "draft_ready",
        "plan_draft_ready",
        "generic_draft_ready",
        "patched_draft_ready",
        "draft_then_failed_patch",
        "draft_then_failed_write",
        "draft_then_unverified_write",
        "clarification_answered",
        "skill_saved",
        "read_only",
        "false_read_only",
        "mixed",
        "wrong_scope",
        "story_retry",
        "story_create_missing_id_retry",
        "story_wrong_retry",
        "story_conflict_retry",
        "story_conflict_wrong_retry",
        "story_conflict_chain_retry",
        "story_conflict_changed_payload",
        "story_validate_after_create",
        "outline_conflict_retry",
        "story_validation_save_kind",
        "story_validation_save_kind_generated_id",
        "story_validation_save_kind_wrong_generated_id",
        "story_validation_save_kind_default_version",
        "story_validation_save_kind_default_version_changed_title",
        "story_validation_confirm_missing_id",
        "story_validation_unreported_change",
        "story_validation_incomplete_diagnostic",
        "outline_missing_id_retry",
        "outline_missing_id_changed_content",
        "outline_missing_id_wrong_scope",
        "outline_missing_id_wrong_project",
        "outline_missing_id_wrong_tool",
        "outline_missing_id_wrong_receipt",
        "outline_missing_id_handler_failure",
        "outline_missing_id_other_failure",
        "outline_missing_id_duplicate",
        "outline_missing_id_different_rejection",
        "outline_missing_id_wrong_phase",
        "unstructured_proposal",
        "unstructured_json_proposal",
        "preflight_retry",
        "video_preflight_retry",
        "video_preflight_other_failure",
        "preflight_only",
        "preflight_other_success",
        "single_run_retry",
        "workflow_run_retry",
        "single_run_only_update",
        "draft_confirm_retry",
        "draft_confirm_other_success",
        "draft_confirm_only_patch",
        "draft_confirm_policy_retry",
        "draft_confirm_policy_only_patch",
        "draft_confirm_policy_skip_patch",
        "draft_confirm_policy_unverified_retry",
    ],
)
async def test_codex_freezone_tool_outcomes_do_not_store_assistant_reply(
    monkeypatch,
    tmp_path,
    tool_outcome,
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("NOVELVIDEO_RUNTIME_DIR", str(tmp_path / "runtime"))
    events = []
    revoked = []

    async def fake_authorize(**_kwargs):
        return None

    async def fake_create_token(*_args, **_kwargs):
        return "agent-token"

    class FakeAuthPort:
        async def revoke_agent_session(self, token):
            revoked.append(token)

    class FakeThread:
        async def stream(self, _prompt):
            yield SimpleNamespace(
                type="thread_started",
                thread_id="codex-thread",
                turn_id="codex-turn",
            )
            if tool_outcome in {
                "draft_ready", "plan_draft_ready", "generic_draft_ready",
                "patched_draft_ready", "draft_then_failed_patch",
                "draft_then_failed_write", "draft_then_unverified_write",
            }:
                draft_tool = (
                    "freezone_prepare_workflow_plan_draft"
                    if tool_outcome == "plan_draft_ready"
                    else "freezone_prepare_workflow_draft"
                )
                if tool_outcome == "generic_draft_ready":
                    draft_tool = "freezone_prepare_workflow"
                elif tool_outcome == "patched_draft_ready":
                    draft_tool = "freezone_patch_workflow_draft"
                yield SimpleNamespace(
                    type="tool_updated",
                    text=f"[mcp:completed] dramaclaw.{draft_tool}",
                    name=f"dramaclaw.{draft_tool}",
                    call_id="call-draft",
                    status="completed",
                    input={"intent": {"skill_id": "video-ad"}},
                    output={
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(
                                    {
                                        "ok": True,
                                        "status": (
                                            "workflow_draft_updated"
                                            if tool_outcome == "patched_draft_ready"
                                            else "workflow_draft_ready"
                                        ),
                                        "draft_id": "draft-a",
                                        "revision": 1,
                                    }
                                ),
                            }
                        ]
                    },
                    error=None,
                    structured=None,
                )
                if tool_outcome.startswith("draft_then_"):
                    failed_patch = tool_outcome == "draft_then_failed_patch"
                    yield SimpleNamespace(
                        type="tool_updated",
                        text="",
                        name=(
                            "dramaclaw.freezone_patch_workflow_draft"
                            if failed_patch
                            else "dramaclaw.freezone_confirm_workflow_draft"
                        ),
                        call_id="call-after-draft",
                        status="completed",
                        input={"draft_id": "draft-a", "revision": 1},
                        output=None,
                        structured=(
                            {"ok": True}
                            if tool_outcome == "draft_then_unverified_write"
                            else {"ok": False, "error": "draft revision conflict"}
                        ),
                        error=None,
                    )
            elif tool_outcome == "clarification_answered":
                yield SimpleNamespace(
                    type="tool_updated",
                    text="[mcp:completed] dramaclaw.freezone_request_user_clarification",
                    name="dramaclaw.freezone_request_user_clarification",
                    call_id="call-clarification",
                    status="completed",
                    input={},
                    output={"content": [{"type": "text", "text": "{}"}]},
                    structured={"ok": True, "clarification_status": "answered"},
                    error=None,
                )
            elif tool_outcome == "skill_saved":
                yield SimpleNamespace(
                    type="tool_updated",
                    text="[mcp:completed] dramaclaw.freezone_request_user_clarification",
                    name="dramaclaw.freezone_request_user_clarification",
                    call_id="call-clarification",
                    status="completed",
                    input={},
                    output={"content": [{"type": "text", "text": "{}"}]},
                    structured={"ok": True, "clarification_status": "answered"},
                    error=None,
                )
                yield SimpleNamespace(
                    type="tool_updated",
                    text="[mcp:completed] dramaclaw.freezone_finish_agent_catalog_draft",
                    name="dramaclaw.freezone_finish_agent_catalog_draft",
                    call_id="call-finish-skill",
                    status="completed",
                    input={},
                    output={"content": [{"type": "text", "text": "{}"}]},
                    structured={"ok": True, "status": "saved", "skill_id": "line-art"},
                    error=None,
                )
            elif tool_outcome in {"story_retry", "story_wrong_retry"}:
                for call_id, story_id, payload in (
                    (
                        "rejected",
                        "story-a",
                        {"ok": False, "error": "tool_arguments_invalid", "phase": "tool_validation",
                         "invalid_argument_paths": [["operations", 0, "value"]],
                         "argument_corrections_complete": True},
                    ),
                    (
                        "corrected",
                        "story-a" if tool_outcome == "story_retry" else "story-b",
                        {"ok": True, "project_id": "project-a", "canvas_id": "canvas-a",
                         "story_id": "story-a" if tool_outcome == "story_retry" else "story-b",
                         "revision": 4, "refresh_canvas": True},
                    ),
                ):
                    yield SimpleNamespace(
                        type="tool_updated",
                        text="[mcp:completed] dramaclaw.dramaclaw_patch_interactive_story",
                        name="dramaclaw.dramaclaw_patch_interactive_story",
                        call_id=call_id,
                        status="completed",
                        input={"story_id": story_id, "base_revision": 3,
                               "idempotency_key": "story-key",
                               "operations": [{"op": "replace", "value": "bad" if call_id == "rejected" else "fixed"}]},
                        output={"content": [{"type": "text", "text": json.dumps(payload)}]},
                        structured=payload,
                        error=None,
                    )
            elif tool_outcome == "story_create_missing_id_retry":
                for call_id, story, payload in (
                    (
                        "rejected",
                        {"title": "耳机广告"},
                        {"ok": False, "error": "tool_arguments_invalid", "phase": "tool_validation",
                         "invalid_argument_paths": [["story", "story_id"]],
                         "argument_corrections_complete": True},
                    ),
                    (
                        "corrected",
                        {"story_id": "story-a", "title": "耳机广告"},
                        {"ok": True, "project_id": "project-a", "canvas_id": "canvas-a",
                         "story_id": "story-a", "revision": 4, "refresh_canvas": True},
                    ),
                ):
                    yield SimpleNamespace(
                        type="tool_updated",
                        text="[mcp:completed] dramaclaw.dramaclaw_create_interactive_story",
                        name="dramaclaw.dramaclaw_create_interactive_story",
                        call_id=call_id,
                        status="completed",
                        input={"story": story, "base_revision": 3, "idempotency_key": "story-key"},
                        output={"content": [{"type": "text", "text": json.dumps(payload)}]},
                        structured=payload,
                        error=None,
                    )
            elif tool_outcome in {"story_conflict_retry", "story_conflict_wrong_retry"}:
                for call_id, story_id, base, key, payload in (
                    ("conflict", "story-a", 23, "original-key", {
                        "ok": False, "code": "revision_conflict", "story_id": "story-a",
                        "current_revision": 35, "message": "canvas revision conflict",
                    }),
                    ("rebased", "story-a", 35 if tool_outcome == "story_conflict_retry" else 34,
                     "fresh-key", {
                        "ok": True, "project_id": "project-a", "canvas_id": "canvas-a",
                        "story_id": "story-a", "revision": 36, "refresh_canvas": True,
                    }),
                ):
                    yield SimpleNamespace(
                        type="tool_updated", text="[mcp:completed] dramaclaw.dramaclaw_patch_interactive_story",
                        name="dramaclaw.dramaclaw_patch_interactive_story",
                        call_id=call_id, status="completed",
                        input={"story_id": story_id, "base_revision": base, "idempotency_key": key},
                        output={"content": [{"type": "text", "text": json.dumps(payload)}]},
                        structured=payload, error=None,
                    )
            elif tool_outcome in {"story_conflict_chain_retry", "story_conflict_changed_payload"}:
                for call_id, base, current, action in (
                    ("first-conflict", 95, 96, "confirm"),
                    ("second-conflict", 96, 97, "confirm"),
                    ("saved", 97, None,
                     "reopen" if tool_outcome == "story_conflict_changed_payload" else "confirm"),
                ):
                    payload = (
                        {"ok": False, "code": "revision_conflict", "story_id": "story-a",
                         "current_revision": current, "error": "Conflict"}
                        if current is not None else
                        {"ok": True, "project_id": "project-a", "canvas_id": "canvas-a",
                         "story_id": "story-a", "revision": 98, "refresh_canvas": True}
                    )
                    yield SimpleNamespace(
                        type="tool_updated",
                        text="[mcp:completed] dramaclaw.dramaclaw_confirm_interactive_story_stages",
                        name="dramaclaw.dramaclaw_confirm_interactive_story_stages",
                        call_id=call_id, status="completed",
                        input={"story_id": "story-a", "stages": ["storyboard"],
                               "action": action, "base_revision": base,
                               "idempotency_key": f"save-{call_id}"},
                        output={"content": [{"type": "text", "text": json.dumps(payload)}]},
                        structured=payload, error=None,
                    )
            elif tool_outcome == "story_validate_after_create":
                for call_id, name, input_payload, payload in (
                    (
                        "create-story",
                        "dramaclaw_create_interactive_story",
                        {
                            "story": {"story_id": "story-a"},
                            "base_revision": 3,
                            "idempotency_key": "story-key",
                        },
                        {
                            "ok": True,
                            "project_id": "project-a",
                            "canvas_id": "canvas-a",
                            "story_id": "story-a",
                            "revision": 4,
                            "refresh_canvas": True,
                        },
                    ),
                    (
                        "validate-story",
                        "dramaclaw_validate_interactive_story",
                        {"story_id": "story-a"},
                        {
                            "ok": True,
                            "valid": True,
                            "canvas_id": "canvas-a",
                            "story_id": "story-a",
                            "revision": 5,
                        },
                    ),
                ):
                    yield SimpleNamespace(
                        type="tool_updated",
                        text=f"[mcp:completed] dramaclaw.{name}",
                        name=f"dramaclaw.{name}",
                        call_id=call_id,
                        status="completed",
                        input=input_payload,
                        output={"content": [{"type": "text", "text": json.dumps(payload)}]},
                        structured=payload,
                        error=None,
                    )
            elif tool_outcome.startswith("story_validation_"):
                confirmation = tool_outcome == "story_validation_confirm_missing_id"
                generated_id = tool_outcome in {
                    "story_validation_save_kind_generated_id",
                    "story_validation_save_kind_wrong_generated_id",
                    "story_validation_save_kind_default_version",
                    "story_validation_save_kind_default_version_changed_title",
                }
                tool = (
                    "dramaclaw_confirm_interactive_story_outline"
                    if confirmation else "dramaclaw_save_interactive_story_outline"
                )
                before = {"base_revision": 0 if generated_id else 1,
                          "idempotency_key": "story-key", "canvas_id": "canvas-a"}
                if confirmation:
                    after = {**before, "outline_id": "outline-a"}
                    paths = [["outline_id"]]
                    identity = "outline-a"
                else:
                    outline = {"title": "Piko", "premise": "广告", "plot_summary": "故事"}
                    if not generated_id:
                        outline["outline_id"] = "outline-a"
                    before["outline"] = outline
                    after = {**before, "outline": {**outline, "kind": "ad"}}
                    if tool_outcome in {
                        "story_validation_save_kind_default_version",
                        "story_validation_save_kind_default_version_changed_title",
                    }:
                        after["outline"]["schema_version"] = "pending_story_outline.v1"
                    if tool_outcome == "story_validation_save_kind_default_version_changed_title":
                        after["outline"]["title"] = "Another plan"
                    if tool_outcome == "story_validation_unreported_change":
                        after["outline"]["title"] = "Another plan"
                    paths = [["outline", "kind"]]
                    identity = ("outline_" + hashlib.sha256(b"story-key").hexdigest()[:32]
                                if generated_id else "outline-a")
                    if tool_outcome == "story_validation_save_kind_wrong_generated_id":
                        identity = "outline-other"
                rejected = {"ok": False, "error": "tool_arguments_invalid",
                            "phase": "tool_validation", "invalid_argument_paths": paths,
                            "argument_corrections_complete": tool_outcome != "story_validation_incomplete_diagnostic"}
                saved = {"ok": True, "project_id": "project-a", "canvas_id": "canvas-a",
                         "outline_id": identity, "revision": 2, "refresh_canvas": True}
                for call_id, arguments, payload in (("rejected", before, rejected),
                                                     ("corrected", after, saved)):
                    yield SimpleNamespace(
                        type="tool_updated", name=f"dramaclaw.{tool}", text=f"[mcp:completed] dramaclaw.{tool}",
                        call_id=call_id, status="completed", input=arguments,
                        output={"content": [{"type": "text", "text": json.dumps(payload)}]},
                        structured=payload, error=None,
                    )
            elif tool_outcome.startswith("outline_missing_id_"):
                original = {
                    "title": "Piko",
                    "kind": "ad",
                    "premise": "广告",
                    "plot_summary": "故事",
                }
                rejection = {
                    "ok": False,
                    "error": "tool_arguments_invalid",
                    "phase": "tool_validation",
                    "path": "outline",
                    "message": "'outline_id' is a required property",
                }
                if tool_outcome == "outline_missing_id_wrong_phase":
                    rejection["phase"] = "handler"
                revised = {**original, "outline_id": "outline-a"}
                if tool_outcome == "outline_missing_id_changed_content":
                    revised["title"] = "Different"
                result = {
                    "ok": True,
                    "project_id": "project-a",
                    "canvas_id": "canvas-a",
                    "outline_id": "other"
                    if tool_outcome == "outline_missing_id_wrong_receipt"
                    else "outline-a",
                    "revision": 1,
                    "refresh_canvas": True,
                }
                if tool_outcome == "outline_missing_id_handler_failure":
                    result = {"ok": False, "error": "save_failed"}
                if tool_outcome in {
                    "outline_missing_id_duplicate",
                    "outline_missing_id_different_rejection",
                }:
                    repeated = dict(original)
                    if tool_outcome == "outline_missing_id_different_rejection":
                        repeated["title"] = "Another outline"
                    yield SimpleNamespace(
                        type="tool_updated",
                        name="dramaclaw.dramaclaw_save_interactive_story_outline",
                        text="[mcp:completed] dramaclaw.dramaclaw_save_interactive_story_outline",
                        call_id="another-rejected",
                        status="completed",
                        input={
                            "outline": repeated,
                            "canvas_id": "canvas-a",
                            "base_revision": 0,
                            "idempotency_key": "outline-key",
                        },
                        output={
                            "content": [{"type": "text", "text": json.dumps(rejection)}]
                        },
                        structured=rejection,
                        error=None,
                    )
                for call_id, outline, payload, canvas in (
                    ("rejected", original, rejection, "canvas-a"),
                    (
                        "corrected",
                        revised,
                        result,
                        "canvas-b"
                        if tool_outcome == "outline_missing_id_wrong_scope"
                        else "canvas-a",
                    ),
                ):
                    tool_name = (
                        "dramaclaw_confirm_interactive_story_outline"
                        if call_id == "corrected"
                        and tool_outcome == "outline_missing_id_wrong_tool"
                        else "dramaclaw_save_interactive_story_outline"
                    )
                    yield SimpleNamespace(
                        type="tool_updated",
                        name=f"dramaclaw.{tool_name}",
                        text=f"[mcp:completed] dramaclaw.{tool_name}",
                        call_id=call_id,
                        status="completed",
                        input={
                            "outline": outline,
                            "canvas_id": canvas,
                            **(
                                {"project_id": "project-b"}
                                if call_id == "corrected"
                                and tool_outcome == "outline_missing_id_wrong_project"
                                else {}
                            ),
                            "base_revision": 0,
                            "idempotency_key": "outline-key",
                        },
                        output={
                            "content": [{"type": "text", "text": json.dumps(payload)}]
                        },
                        structured=payload,
                        error=None,
                    )
                if tool_outcome == "outline_missing_id_retry":
                    payload = {
                        "ok": True,
                        "project_id": "project-a",
                        "canvas_id": "canvas-a",
                        "outline_id": "outline-a",
                        "revision": 2,
                        "refresh_canvas": True,
                    }
                    yield SimpleNamespace(
                        type="tool_updated",
                        name="dramaclaw.dramaclaw_confirm_interactive_story_outline",
                        text="[mcp:completed] dramaclaw.dramaclaw_confirm_interactive_story_outline",
                        call_id="confirmed",
                        status="completed",
                        input={
                            "outline_id": "outline-a",
                            "base_revision": 1,
                            "idempotency_key": "confirm-key",
                        },
                        output={
                            "content": [{"type": "text", "text": json.dumps(payload)}]
                        },
                        structured=payload,
                        error=None,
                    )
                if tool_outcome == "outline_missing_id_other_failure":
                    payload = {"ok": False, "error": "another_failure"}
                    yield SimpleNamespace(
                        type="tool_updated",
                        name="dramaclaw.dramaclaw_confirm_interactive_story_outline",
                        text="[mcp:completed] dramaclaw.dramaclaw_confirm_interactive_story_outline",
                        call_id="unrelated",
                        status="completed",
                        input={},
                        output={
                            "content": [{"type": "text", "text": json.dumps(payload)}]
                        },
                        structured=payload,
                        error=None,
                    )
            elif tool_outcome == "outline_conflict_retry":
                for call_id, base_revision, payload in (
                    (
                        "outline-conflict",
                        0,
                        {
                            "ok": False,
                            "code": "revision_conflict",
                            "story_id": "outline-a",
                            "current_revision": 1,
                            "message": "canvas revision conflict",
                        },
                    ),
                    (
                        "outline-rebased",
                        1,
                        {
                            "ok": True,
                            "project_id": "project-a",
                            "canvas_id": "canvas-a",
                            "outline_id": "outline-a",
                            "revision": 2,
                            "refresh_canvas": True,
                        },
                    ),
                ):
                    yield SimpleNamespace(
                        type="tool_updated",
                        text="[mcp:completed] dramaclaw.dramaclaw_save_interactive_story_outline",
                        name="dramaclaw.dramaclaw_save_interactive_story_outline",
                        call_id=call_id,
                        status="completed",
                        input={
                            "outline": {"outline_id": "outline-a"},
                            "base_revision": base_revision,
                            "idempotency_key": "outline-key",
                        },
                        output={"content": [{"type": "text", "text": json.dumps(payload)}]},
                        structured=payload,
                        error=None,
                    )
            elif tool_outcome in {
                "preflight_retry",
                "video_preflight_retry",
                "video_preflight_other_failure",
                "preflight_only",
                "preflight_other_success",
            }:
                is_video = tool_outcome.startswith("video_preflight")
                node_id = "video-a" if is_video else "image-a"
                initial_data = (
                    {
                        "prompt": "海边日落",
                        "model": "video-model-a",
                        "aspectRatio": "16:9",
                        "quality": "720p",
                    }
                    if is_video
                    else {"prompt": "水彩风格"}
                )
                base_commands = [
                    {
                        "type": "add_next_node",
                        "source_node_id": "source-a",
                        "client_id": node_id,
                        "node_type": "videoGenNode" if is_video else "imageGenNode",
                        "data": initial_data,
                    },
                    {
                        "type": "run_node_action",
                        "node_id": node_id,
                        "action": "generate_video" if is_video else "generate_image",
                    },
                ]
                yield SimpleNamespace(
                    type="tool_updated",
                    text="[mcp:completed] dramaclaw.freezone_emit_canvas_command",
                    name="dramaclaw.freezone_emit_canvas_command",
                    call_id="call-preflight",
                    status="completed",
                    input={
                        "project_id": "project-a",
                        "canvas_id": "canvas-a",
                        "commands": base_commands,
                    },
                    output=None,
                    structured={
                        "ok": False,
                        "status": "clarification_required",
                        "code": "generation_parameters_required",
                        "error": "image/video generation parameters require user clarification",
                    },
                    error=None,
                )
                if tool_outcome != "preflight_only":
                    retry_commands = [dict(command) for command in base_commands]
                    retry_commands[0]["data"] = dict(initial_data)
                    if is_video:
                        retry_commands[0]["data"]["durationSec"] = 5
                    else:
                        retry_commands[0]["data"]["model"] = "image-model-a"
                        if tool_outcome == "preflight_other_success":
                            retry_commands[0]["data"]["prompt"] = "另一张图片"
                    yield SimpleNamespace(
                        type="tool_updated",
                        text="[mcp:completed] dramaclaw.freezone_emit_canvas_command",
                        name="dramaclaw.freezone_emit_canvas_command",
                        call_id="call-retry",
                        status="completed",
                        input={
                            "project_id": "project-a",
                            "canvas_id": "canvas-a",
                            "commands": retry_commands,
                        },
                        output=None,
                        structured={
                            "ok": True,
                            "canvas_apply_status": "accepted",
                            "applied": True,
                            "bridge_key": "bridge-call-1",
                            "project_id": "project-a",
                            "canvas_id": "canvas-a",
                        },
                        error=None,
                    )
                    if tool_outcome == "video_preflight_other_failure":
                        yield SimpleNamespace(
                            type="tool_updated",
                            text="[mcp:completed] dramaclaw.freezone_create_node",
                            name="dramaclaw.freezone_create_node",
                            call_id="call-other-failure",
                            status="completed",
                            input={},
                            output=None,
                            structured={"ok": False, "error": "另一个节点未保存"},
                            error=None,
                        )
            elif tool_outcome in {
                "single_run_retry",
                "workflow_run_retry",
                "single_run_only_update",
            }:
                is_workflow = tool_outcome == "workflow_run_retry"
                run_name = (
                    "freezone_run_workflow"
                    if is_workflow
                    else "freezone_run_node_action"
                )
                run_input = {
                    "project_id": "project-a",
                    "canvas_id": "canvas-a",
                    **(
                        {"node_ids": ["video-a"], "direction": "node"}
                        if is_workflow
                        else {"node_id": "image-a", "action": "generate_image"}
                    ),
                }
                yield SimpleNamespace(
                    type="tool_updated",
                    text=f"[mcp:completed] dramaclaw.{run_name}",
                    name=f"dramaclaw.{run_name}",
                    call_id="call-preflight",
                    status="completed",
                    input=run_input,
                    output=None,
                    structured={
                        "ok": False,
                        "status": "clarification_required",
                        "code": "generation_parameters_required",
                        "error": "image/video generation parameters require user clarification",
                    },
                    error=None,
                )
                yield SimpleNamespace(
                    type="tool_updated",
                    text="[mcp:completed] dramaclaw.freezone_update_node_data",
                    name="dramaclaw.freezone_update_node_data",
                    call_id="call-update",
                    status="completed",
                    input={
                        "node_id": "video-a" if is_workflow else "image-a",
                        "data": (
                            {"durationSec": 5} if is_workflow else {"model": "image-a"}
                        ),
                    },
                    output=None,
                    structured={
                        "ok": True,
                        "canvas_apply_status": "accepted",
                        "applied": True,
                        "bridge_key": "bridge-update",
                        "project_id": "project-a",
                        "canvas_id": "canvas-a",
                    },
                    error=None,
                )
                if tool_outcome != "single_run_only_update":
                    yield SimpleNamespace(
                        type="tool_updated",
                        text=f"[mcp:completed] dramaclaw.{run_name}",
                        name=f"dramaclaw.{run_name}",
                        call_id="call-retry",
                        status="completed",
                        input=run_input,
                        output=None,
                        structured={
                            "ok": True,
                            "canvas_apply_status": "accepted",
                            "applied": True,
                            "bridge_key": "bridge-call-1",
                            "project_id": "project-a",
                            "canvas_id": "canvas-a",
                        },
                        error=None,
                    )
            elif tool_outcome in {
                "draft_confirm_retry",
                "draft_confirm_other_success",
                "draft_confirm_only_patch",
            }:
                name = "dramaclaw.freezone_confirm_workflow_draft"
                first_input = {
                    "project_id": "project-a",
                    "canvas_id": "canvas-a",
                    "draft_id": "workflow_draft_a",
                    "revision": 1,
                }
                yield SimpleNamespace(
                    type="tool_updated",
                    text=f"[mcp:completed] {name}",
                    name=name,
                    call_id="call-preflight",
                    status="completed",
                    input=first_input,
                    output=None,
                    structured={
                        "ok": False,
                        "status": "clarification_required",
                        "code": "generation_parameters_required",
                        "error": "image/video generation parameters require user clarification",
                    },
                    error=None,
                )
                yield SimpleNamespace(
                    type="tool_updated",
                    text="[mcp:completed] dramaclaw.freezone_patch_workflow_draft",
                    name="dramaclaw.freezone_patch_workflow_draft",
                    call_id="call-patch",
                    status="completed",
                    input={"draft_id": "workflow_draft_a", "revision": 1},
                    output=None,
                    structured={
                        "ok": True,
                        "status": "workflow_draft_ready",
                        "draft_id": "workflow_draft_a",
                        "revision": 2,
                    },
                    error=None,
                )
                if tool_outcome != "draft_confirm_only_patch":
                    retry_input = {
                        **first_input,
                        "draft_id": (
                            "workflow_draft_b"
                            if tool_outcome == "draft_confirm_other_success"
                            else "workflow_draft_a"
                        ),
                        "revision": 2,
                    }
                    yield SimpleNamespace(
                        type="tool_updated",
                        text=f"[mcp:completed] {name}",
                        name=name,
                        call_id="call-retry",
                        status="completed",
                        input=retry_input,
                        output=None,
                        structured={
                            "ok": True,
                            "canvas_apply_status": "accepted",
                            "applied": True,
                            "bridge_key": "bridge-call-1",
                            "project_id": "project-a",
                            "canvas_id": "canvas-a",
                        },
                        error=None,
                    )
            elif tool_outcome in {
                "draft_confirm_policy_retry",
                "draft_confirm_policy_only_patch",
                "draft_confirm_policy_skip_patch",
                "draft_confirm_policy_unverified_retry",
            }:
                # Issue #672: the execution-policy guard rejects before
                # claim/dispatch; the agent's own patch in this turn resolves it.
                name = "dramaclaw.freezone_confirm_workflow_draft"
                first_input = {
                    "project_id": "project-a",
                    "canvas_id": "canvas-a",
                    "draft_id": "workflow_draft_a",
                    "revision": 1,
                    "run_after_create": True,
                }
                yield SimpleNamespace(
                    type="tool_updated",
                    text=f"[mcp:completed] {name}",
                    name=name,
                    call_id="call-preflight",
                    status="completed",
                    input=first_input,
                    output=None,
                    structured={
                        "ok": False,
                        "status": "workflow_draft_execution_policy_changed",
                        "error": (
                            "Patch the draft and confirm its new revision to change "
                            "run_after_create."
                        ),
                        "user_message": "工作流草稿的执行方式需要先更新草稿再确认。",
                        "retryable": True,
                        "current_revision": 1,
                        "run_after_create": False,
                    },
                    error=None,
                )
                # skip_patch: the agent ignores the patch instruction and simply
                # omits run_after_create on the retry, so the guard no longer
                # fires and the draft is confirmed with the old policy.
                if tool_outcome != "draft_confirm_policy_skip_patch":
                    yield SimpleNamespace(
                        type="tool_updated",
                        text="[mcp:completed] dramaclaw.freezone_patch_workflow_draft",
                        name="dramaclaw.freezone_patch_workflow_draft",
                        call_id="call-patch",
                        status="completed",
                        input={
                            "draft_id": "workflow_draft_a",
                            "expected_revision": 1,
                            "changes": {"run_after_create": True},
                        },
                        output=None,
                        structured={
                            "ok": True,
                            "status": "workflow_draft_ready",
                            "draft_id": "workflow_draft_a",
                            "revision": 2,
                            "run_after_create": True,
                        },
                        error=None,
                    )
                if tool_outcome != "draft_confirm_policy_only_patch":
                    retry_structured = {
                        "ok": True,
                        "canvas_apply_status": "accepted",
                        "applied": True,
                        "bridge_key": "bridge-call-1",
                        "project_id": "project-a",
                        "canvas_id": "canvas-a",
                        "draft_id": "workflow_draft_a",
                    }
                    if tool_outcome == "draft_confirm_policy_retry":
                        # The plugin reports the frozen policy with the receipt.
                        retry_structured["run_after_create"] = True
                    elif tool_outcome == "draft_confirm_policy_skip_patch":
                        retry_structured["run_after_create"] = False
                    # unverified_retry: an older plugin receipt without the
                    # policy field cannot prove the request was honoured.
                    yield SimpleNamespace(
                        type="tool_updated",
                        text=f"[mcp:completed] {name}",
                        name=name,
                        call_id="call-retry",
                        status="completed",
                        input={
                            "project_id": "project-a",
                            "canvas_id": "canvas-a",
                            "draft_id": "workflow_draft_a",
                            "revision": (
                                1
                                if tool_outcome == "draft_confirm_policy_skip_patch"
                                else 2
                            ),
                        },
                        output=None,
                        structured=retry_structured,
                        error=None,
                    )
            elif tool_outcome not in {
                "missing",
                "blocked",
                "read_only",
                "false_read_only",
                "unstructured_proposal",
                "unstructured_json_proposal",
            }:
                result_payload = (
                    {
                        "ok": True,
                        "canvas_apply_status": "applied",
                        "applied": True,
                        "bridge_key": "bridge-call-1",
                        "project_id": "project-a",
                        "canvas_id": "canvas-a",
                    }
                    if tool_outcome in {"success", "mixed", "wrong_scope"}
                    else {
                        "ok": False,
                        "status": "invalid_command_schema",
                        "error": "文本节点缺少 content 字段",
                    }
                )
                if tool_outcome == "wrong_scope":
                    result_payload["canvas_id"] = "another-canvas"
                yield SimpleNamespace(
                    type="tool_updated",
                    text="[mcp:completed] dramaclaw.freezone_emit_canvas_command",
                    name="dramaclaw.freezone_emit_canvas_command",
                    call_id="call-1",
                    status="completed",
                    input={"commands": [{"type": "create_node"}]},
                    output={
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(result_payload),
                            }
                        ]
                    },
                    error=None,
                    structured=None,
                )
                if tool_outcome == "mixed":
                    yield SimpleNamespace(
                        type="tool_updated",
                        text="[mcp:completed] dramaclaw.freezone_create_node",
                        name="dramaclaw.freezone_create_node",
                        call_id="call-2",
                        status="completed",
                        input={},
                        output=None,
                        structured={"ok": False, "error": "第二个节点未保存"},
                        error=None,
                    )
            assistant_reply = (
                "未能创建工作流：找不到匹配的 Workflow Skill。"
                if tool_outcome == "blocked"
                else (
                    "图片转黑白线稿 Skill 已保存，当前没有运行或写入画布。"
                    if tool_outcome == "skill_saved"
                    else "好的，已创建一个图片节点。"
                )
            )
            if tool_outcome == "read_only":
                assistant_reply = "建议保持当前节点位置，先检查配置。"
            if tool_outcome == "false_read_only":
                assistant_reply = (
                    "正在通过节点绑定的 drama-background-music Recipe 编译提示词并执行 "
                    "generate_audio。"
                )
            if tool_outcome == "clarification_answered":
                assistant_reply = "参数已确认，尚未执行画布操作。"
            if tool_outcome in {
                "story_retry",
                "story_create_missing_id_retry",
                "story_wrong_retry",
                "story_conflict_retry",
                "story_conflict_wrong_retry",
                "story_conflict_chain_retry",
                "story_conflict_changed_payload",
                "story_validate_after_create",
                "outline_conflict_retry",
                "outline_missing_id_retry",
                "outline_missing_id_duplicate",
                "story_validation_save_kind",
                "story_validation_save_kind_generated_id",
                "story_validation_save_kind_default_version",
                "story_validation_confirm_missing_id",
            }:
                assistant_reply = "互动故事已更新。"
            if tool_outcome.startswith("video_preflight"):
                assistant_reply = "已提交视频生成任务。"
            if tool_outcome in {"single_run_retry", "workflow_run_retry"}:
                assistant_reply = "已提交生成任务。"
            if tool_outcome in {
                "draft_confirm_retry",
                "draft_confirm_policy_retry",
                "draft_confirm_policy_skip_patch",
                "draft_confirm_policy_unverified_retry",
            }:
                assistant_reply = "工作流已提交创建。"
            reply_text = assistant_reply
            if tool_outcome == "unstructured_proposal":
                reply_text = "## 互动广告方案\n先展示口香糖，再让用户选择。"
            if tool_outcome == "unstructured_json_proposal":
                # A thread opened before #862 may still answer in the old envelope.
                reply_text = '{"message":"视频按九段规划。","mode":"read_only","canvas_receipts":[]'
            yield SimpleNamespace(type="assistant_delta", text=reply_text)
            yield SimpleNamespace(
                type="complete",
                thread_id="codex-thread",
                text="",
            )

    monkeypatch.setattr(chat_service, "authorize_hermes_launch", fake_authorize)
    monkeypatch.setattr(
        chat_service, "_create_page_agent_session_token", fake_create_token
    )
    monkeypatch.setattr(
        chat_service, "_build_codex_thread", lambda *_args, **_kwargs: FakeThread()
    )
    monkeypatch.setattr(chat_service, "get_auth_session_port", lambda: FakeAuthPort())
    monkeypatch.setattr(hermes_sdk, "_issue_turn_capability", lambda **_kwargs: None)

    async def collect_event(event):
        events.append(event)

    scope = ChatScope(
        kind="project",
        id="project-a",
        surface="freezone",
        canvas_id="canvas-a",
        agent_id="main",
        state_dir=str(tmp_path / "state" / "admin" / "project-a"),
    )
    request_prompt = (
        "创建图片转黑白线稿 Skill，确认后保存，暂不运行"
        if tool_outcome == "skill_saved"
        else "创建一个图片节点"
    )
    if tool_outcome == "read_only":
        request_prompt = "不要移动节点，只给我布局建议"
    elif tool_outcome == "false_read_only":
        request_prompt = (
            "请执行当前画布中名为「红杯展示背景音乐」的现有音频节点，"
            "并只运行 generate_audio 一次。"
        )
    elif tool_outcome == "clarification_answered":
        request_prompt = "确认当前参数"
    elif tool_outcome == "missing":
        request_prompt = "做个咖啡店宣传页"
    result = await chat_service._stream_assistant_reply_codex(
        "admin",
        "project-a",
        request_prompt,
        collect_event,
        project_state_dir=tmp_path / "state" / "admin" / "project-a",
        tool_mode="freezone_canvas",
        surface_context={"freezone_canvas_id": "canvas-a"},
        store_scope=scope,
        turn_id="business-turn",
        route_prompt=request_prompt,
    )

    assert result is None
    assert events[-1] == {"type": "done", "message": None}
    assert await chat_store.history_contents_async("admin", scope, "assistant", limit=10) == []
    assert chat_service._get_codex_thread_id(
        "admin", "project-a", agent_profile="freezone:main", canvas_id="canvas-a",
        project_state_dir=tmp_path / "state" / "admin" / "project-a",
    ) == "codex-thread"
    assert revoked == ["agent-token"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "disposition,runtime_text",
    [
        (
            "timeout",
            "Codex App Server 响应超时，请重试。",
        ),
        ("cancelled", '{"mode":"mutation","text":"已创建成功'),
        (
            "cancelled",
            '{"mode":"mutation","text":"已创建成功","canvas_receipts":[]}',
        ),
        ("cancelled", ""),
    ],
)
@pytest.mark.parametrize("notification", ["egress_disposition", "turn_completed"])
async def test_codex_freezone_interruption_preserves_stream_and_records_notice(
    monkeypatch, tmp_path, disposition, runtime_text, notification
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    events = []

    async def fake_authorize(**_kwargs):
        return None

    async def fake_create_token(*_args, **_kwargs):
        return "agent-token"

    class FakeAuthPort:
        async def revoke_agent_session(self, _token):
            return None

    class FakeThread:
        async def stream(self, _prompt):
            yield SimpleNamespace(
                type="thread_started",
                thread_id="codex-thread",
                turn_id="codex-turn",
            )
            yield backend_sdk.ChatBackendEvent(
                type="item_started", item={"type": "agentMessage", "id": "m-1", "text": ""},
            )
            yield backend_sdk.ChatBackendEvent(
                type="item_delta", item_id="m-1", name="text", text=runtime_text,
            )
            yield SimpleNamespace(type="assistant_delta", text=runtime_text)
            yield SimpleNamespace(
                type=notification,
                disposition=disposition,
                status=disposition,
                thread_id="codex-thread",
                turn_id="codex-turn",
                error=None,
            )
            yield SimpleNamespace(
                type="complete",
                thread_id="codex-thread",
                turn_id="codex-turn",
                text=runtime_text,
            )

    monkeypatch.setattr(chat_service, "authorize_hermes_launch", fake_authorize)
    monkeypatch.setattr(
        chat_service, "_create_page_agent_session_token", fake_create_token
    )
    monkeypatch.setattr(
        chat_service, "_build_codex_thread", lambda *_args, **_kwargs: FakeThread()
    )
    monkeypatch.setattr(chat_service, "get_auth_session_port", lambda: FakeAuthPort())
    monkeypatch.setattr(hermes_sdk, "_issue_turn_capability", lambda **_kwargs: None)

    async def collect_event(event):
        events.append(event)

    scope = ChatScope(
        kind="project",
        id="project-a",
        surface="freezone",
        canvas_id="canvas-a",
        agent_id="main",
        state_dir=str(tmp_path / "state" / "admin" / "project-a"),
    )
    result = await chat_service._stream_assistant_reply_codex(
        "admin",
        "project-a",
        "创建一个图片工作流",
        collect_event,
        project_state_dir=tmp_path / "state" / "admin" / "project-a",
        tool_mode="freezone_canvas",
        surface_context={"freezone_canvas_id": "canvas-a"},
        store_scope=scope,
        turn_id="business-turn",
        route_prompt="创建一个图片工作流",
    )

    assert result is None
    assert events[-1] == {"type": "done", "message": None}
    assert [
        event["text"] for event in events if event["type"] == "item_delta"
    ] == ([runtime_text] if runtime_text else [])
    with chat_store.connect("admin", scope) as conn:
        rows = conn.execute("SELECT role, content, turn_id FROM chat_messages").fetchall()
    assert [tuple(row) for row in rows] == (
        [("system", "已取消本轮请求。", "business-turn")] if disposition == "cancelled" else []
    )


@pytest.mark.asyncio
async def test_codex_prompt_construction_failure_cleans_turn_credentials(
    monkeypatch,
    tmp_path,
):
    project_state = tmp_path / "state" / "admin" / "project-a"
    runtime_root = tmp_path / "runtime"
    monkeypatch.setenv("NOVELVIDEO_RUNTIME_DIR", str(runtime_root))
    revoked: list[str] = []
    finished: list[str] = []

    class FakeAuthPort:
        async def revoke_agent_session(self, token):
            revoked.append(token)

    class FakeTurnOperation:
        async def finish(self, disposition):
            finished.append(disposition)

    async def fake_authorize(**_kwargs):
        return SimpleNamespace()

    async def fake_create_token(*_args, **_kwargs):
        return "agent-token"

    def fake_build_thread(*_args, **_kwargs):
        pytest.fail("prompt failure must happen before building a thread")

    def fail_prompt(*_args, **_kwargs):
        raise RuntimeError("prompt construction failed")

    monkeypatch.setattr(chat_service, "authorize_hermes_launch", fake_authorize)
    monkeypatch.setattr(
        chat_service,
        "_turn_operation_finalizer",
        lambda _authorization: FakeTurnOperation(),
    )
    monkeypatch.setattr(
        chat_service,
        "_create_page_agent_session_token",
        fake_create_token,
    )
    monkeypatch.setattr(chat_service, "_build_codex_thread", fake_build_thread)
    monkeypatch.setattr(chat_service, "_user_context_parts", fail_prompt)
    monkeypatch.setattr(chat_service, "get_auth_session_port", lambda: FakeAuthPort())
    monkeypatch.setattr(hermes_sdk, "_issue_turn_capability", lambda **_kwargs: None)

    async def collect_event(_event):
        raise AssertionError("prompt failure must happen before streaming")

    with pytest.raises(RuntimeError, match="prompt construction failed"):
        await chat_service._stream_assistant_reply_codex(
            "admin",
            "project-a",
            "hello",
            collect_event,
            project_state_dir=project_state,
            turn_id="business-turn",
        )

    assert revoked == ["agent-token"]
    assert finished == ["failed"]
    token_root = runtime_root / "codex" / "turn_tokens"
    assert list(token_root.iterdir()) == []
    assert token_root.stat().st_mode & 0o777 == 0o700
    assert not (project_state / "agents" / "codex" / "turn_tokens").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exit_kind",
    ["cancel_after_start", "cancel_before_start", "complete", "remote_disconnect", "local_disconnect"],
)
async def test_codex_turn_credentials_follow_turn_lifetime(monkeypatch, tmp_path, exit_kind):
    from openai_codex.errors import TransportClosedError

    from novelvideo.chat.backend_sdk import ChatBackendEvent

    if exit_kind == "remote_disconnect":
        monkeypatch.setenv("DRAMACLAW_CODEX_APP_SERVER_URL", "ws://codex")
    else:
        monkeypatch.delenv("DRAMACLAW_CODEX_APP_SERVER_URL", raising=False)
    state_root = tmp_path / "state"
    monkeypatch.setattr(chat_service, "time", SimpleNamespace(time=lambda: 1234.5))
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(state_root))
    monkeypatch.setenv("NOVELVIDEO_RUNTIME_DIR", str(tmp_path / "runtime"))
    started = asyncio.Event()
    revoked = []
    dispositions = []
    token_files = []

    class FakeAuthPort:
        async def revoke_agent_session(self, token):
            revoked.append(token)

    class FakeTurnOperation:
        async def finish(self, disposition):
            dispositions.append(disposition)

    async def authorize(**kwargs):
        return SimpleNamespace()

    async def create_token(*args, **kwargs):
        return "agent-token"

    class FakeThread:
        async def stream(self, prompt):
            if exit_kind == "cancel_before_start":
                started.set()
                await asyncio.Future()
            yield ChatBackendEvent(
                type="thread_started", thread_id="thread-lifetime", turn_id="turn-lifetime"
            )
            started.set()
            if exit_kind == "cancel_after_start":
                await asyncio.Future()
            if exit_kind.endswith("disconnect"):
                raise TransportClosedError("connection closed")
            yield ChatBackendEvent(type="complete", text="Done")

    def build_thread(*args, **kwargs):
        token_files.append(Path(kwargs["agent_token_file"]))
        return FakeThread()

    monkeypatch.setattr(chat_service, "authorize_hermes_launch", authorize)
    monkeypatch.setattr(
        chat_service, "_turn_operation_finalizer", lambda authorization: FakeTurnOperation()
    )
    monkeypatch.setattr(chat_service, "_create_page_agent_session_token", create_token)
    monkeypatch.setattr(chat_service, "_build_codex_thread", build_thread)
    monkeypatch.setattr(chat_service, "get_auth_session_port", lambda: FakeAuthPort())
    monkeypatch.setattr(hermes_sdk, "_issue_turn_capability", lambda **kwargs: None)

    async def on_event(event):
        pass

    task = asyncio.create_task(
        chat_service.stream_assistant_reply(
            "test-user",
            "project-a",
            "hello",
            on_event,
            backend="codex",
            project_state_dir=state_root / "test-user" / "project-a",
            turn_id="business-lifetime",
        )
    )
    await asyncio.wait_for(started.wait(), timeout=2)
    if exit_kind.endswith("disconnect"):
        with pytest.raises(TransportClosedError):
            await task
    elif exit_kind != "complete":
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2)
    else:
        await asyncio.wait_for(task, timeout=2)

    active_path = state_root / "test-user" / "active_codex_turns.json"
    active = json.loads(active_path.read_text()) if active_path.exists() else {}
    if exit_kind in {"cancel_after_start", "remote_disconnect"}:
        entry = active['["main","project","project-a","session"]']
        assert entry == {
            "thread_id": "thread-lifetime", "turn_id": "turn-lifetime",
            "business_turn_id": "business-lifetime", "lock_key": "active_chat_run",
            "started_at": 1234.5, "token_file": str(token_files[0]),
            "store_scope": {"kind": "project", "id": "project-a"},
            "store_state_dir": None,
            "project_state_dir": str(state_root / "test-user" / "project-a"),
            "agent_profile": "main", "structured_canvas_reply": False,
        }
        assert token_files[0].read_text() == "agent-token"
        assert revoked == []
        assert dispositions == ["detached"]
        if exit_kind == "remote_disconnect":
            snapshot = SimpleNamespace(status=SimpleNamespace(type="active"), turns=[])
            monkeypatch.setattr(chat_service, "_codex_thread_snapshot", lambda *a, **kw: snapshot)
            await chat_service.sweep_codex_turns(now=1235)
            assert revoked == []
            snapshot.status.type = "idle"
            snapshot.turns.append(SimpleNamespace(id="turn-lifetime", status="completed"))
            await chat_service.sweep_codex_turns(now=1236)
            await chat_service.sweep_codex_turns(now=1237)
            assert revoked == ["agent-token"]
            assert not token_files[0].exists()
            assert not chat_service._load_active_codex_turns("test-user")
    else:
        assert active == {}
        assert token_files[0].exists() is False
        assert revoked == ["agent-token"]
        assert dispositions == (["completed"] if exit_kind == "complete" else ["failed"])


@pytest.mark.asyncio
async def test_codex_turn_token_files_are_unique_and_cleanup_is_turn_local(
    tmp_path,
):
    token_root = tmp_path / "turn_tokens"
    scope_key = chat_service._codex_scope_key(
        "project-a",
        agent_profile="freezone:agent-2",
        canvas_id="canvas-a",
    )

    first, second = await asyncio.gather(
        asyncio.to_thread(
            chat_service._write_codex_turn_token,
            token_root,
            scope_key=scope_key,
            business_turn_id="retry-turn",
            token="token-first",
        ),
        asyncio.to_thread(
            chat_service._write_codex_turn_token,
            token_root,
            scope_key=scope_key,
            business_turn_id="retry-turn",
            token="token-second",
        ),
    )

    assert first != second
    assert first.read_text(encoding="utf-8") == "token-first"
    assert second.read_text(encoding="utf-8") == "token-second"
    assert first.stat().st_mode & 0o777 == 0o600
    assert second.stat().st_mode & 0o777 == 0o600

    first.unlink()
    assert not first.exists()
    assert second.read_text(encoding="utf-8") == "token-second"
    second.unlink()
    assert list(token_root.iterdir()) == []


def test_user_agent_workspace_is_not_project_workspace(monkeypatch, tmp_path):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("NOVELVIDEO_OUTPUT_DIR", str(tmp_path / "output"))
    monkeypatch.setenv(
        "DRAMACLAW_CODEX_HOME", str(tmp_path / "state" / ".codex-app-server")
    )

    chat_service.ensure_user_claude_workspace("admin", "project-a")
    codex_workspace, codex_home = chat_service.ensure_user_codex_workspace(
        "admin", "project-a"
    )
    freezone_workspace, freezone_home = chat_service.ensure_user_codex_workspace(
        "admin",
        "project-a",
        agent_profile="freezone:main",
    )

    workspace = chat_service._user_agent_workspace("admin")
    assert workspace == tmp_path / "state" / "admin" / ".chat_agents"
    assert (workspace / ".claude" / "settings.local.json").exists()
    assert (workspace / ".claude" / "skills").is_dir()
    project_agent_root = tmp_path / "state" / "admin" / "project-a" / "agents" / "codex"
    assert codex_workspace.parent == project_agent_root / "workspaces"
    assert codex_workspace.name.startswith("main-")
    assert freezone_workspace.parent == project_agent_root / "workspaces"
    assert freezone_workspace.name.startswith("freezone-main-")
    assert freezone_workspace != codex_workspace
    assert codex_home == tmp_path / "state" / ".codex-app-server"
    assert freezone_home == codex_home
    assert (codex_workspace / ".agents" / "skills").is_dir()
    assert (freezone_workspace / ".agents" / "skills").is_dir()
    assert (
        codex_workspace / ".agents" / "skills" / "dramaclaw-workflows" / "SKILL.md"
    ).is_file()
    assert not (codex_workspace / ".agents" / "skills" / "interactive-story").exists()
    assert (
        freezone_workspace / ".agents" / "skills" / "dramaclaw-workflows" / "SKILL.md"
    ).is_file()
    assert (
        freezone_workspace / ".agents" / "skills" / "interactive-story" / "SKILL.md"
    ).is_file()
    authoring_guide = (
        freezone_workspace
        / ".agents"
        / "skills"
        / "dramaclaw-workflows"
        / "references"
        / "skill-studio-authoring-guide.md"
    )
    assert authoring_guide.is_file()
    assert "capability modeling" in authoring_guide.read_text(encoding="utf-8")
    assert codex_home.is_dir()

    project_workspace = Path(tmp_path / "output" / "admin" / "project-a")
    assert not (project_workspace / ".claude").exists()
    assert not (project_workspace / ".codex").exists()


@pytest.mark.parametrize("layout", ["src", "env"])
@pytest.mark.parametrize("upgrade", [False, True])
def test_builtin_skill_sync_supports_source_and_installed_layouts(
    monkeypatch, tmp_path, layout, upgrade
):
    source = Path(chat_service.__file__).resolve().parents[1] / "agent_skills"
    root = tmp_path / "runtime"
    package = root / layout / "novelvideo"
    shutil.copytree(source, package / "agent_skills")
    monkeypatch.setattr(chat_service, "__file__", str(package / "chat/service.py"))
    monkeypatch.delenv("CLAUDE_DRAMACLAW_SKILL_PATH", raising=False)
    monkeypatch.delenv("CLAUDE_SUPERTALE_SKILL_PATH", raising=False)
    if layout == "env":
        assert not (root / "src").exists()
    # Builtins retain precedence over optional source/deployment overlays.
    overlay = root / ".codex/skills/dramaclaw-workflows"
    overlay.mkdir(parents=True)
    (overlay / "SKILL.md").write_text("# Overlay must not replace builtin\n")
    workspace = tmp_path / "existing-user-workspace"
    skills = workspace / ".agents/skills"
    skills.mkdir(parents=True)
    manifest = skills / ".dramaclaw-managed-skills.json"
    if upgrade:
        manifest.write_text('{"schema_version":1,"skills":{}}')
    user_skill = skills / "my-private-skill"
    user_skill.mkdir()
    (user_skill / "SKILL.md").write_text("# User data\n")

    chat_service._sync_project_skills(skills, agent_profile="freezone:main")

    actual = skills / "dramaclaw-workflows"
    expected = source / "dramaclaw-workflows"
    assert (actual / "SKILL.md").read_bytes() == (expected / "SKILL.md").read_bytes()
    references = list((expected / "references").glob("*.md"))
    assert references
    for reference in references:
        assert (
            actual / "references" / reference.name
        ).read_bytes() == reference.read_bytes()
    assert "dramaclaw-workflows" in json.loads(manifest.read_text())["skills"]
    assert (user_skill / "SKILL.md").read_text() == "# User data\n"
    assert actual.as_uri() in chat_service._codex_agent_skill_locator_instructions(
        workspace
    )


@pytest.mark.parametrize("failure", ["missing", "unreadable", "empty"])
def test_missing_builtin_skill_does_not_clean_existing_managed_resources(
    monkeypatch, tmp_path, failure
):
    from novelvideo.chat.codex_app_server import CodexRuntimeError

    package = tmp_path / "runtime/env/novelvideo"
    required = package / "agent_skills/dramaclaw-workflows/SKILL.md"
    required.parent.mkdir(parents=True)
    if failure != "missing":
        required.write_text("# Builtin\n" if failure == "unreadable" else "")
    monkeypatch.setattr(chat_service, "__file__", str(package / "chat/service.py"))
    if failure == "unreadable":
        read = Path.read_text

        def fail_required(path, *args, **kwargs):
            if path == required:
                raise PermissionError("resource is unreadable")
            return read(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", fail_required)
    skills = tmp_path / "workspace/.agents/skills"
    existing = skills / "dramaclaw-workflows/SKILL.md"
    existing.parent.mkdir(parents=True)
    existing.write_text("# Keep existing managed resource\n")
    manifest = skills / ".dramaclaw-managed-skills.json"
    previous = '{"schema_version":1,"skills":{"dramaclaw-workflows":"old"}}'
    manifest.write_text(previous)

    with pytest.raises(
        CodexRuntimeError, match="Bundled Agent Skill resource is missing or unreadable"
    ):
        chat_service._sync_project_skills(skills, agent_profile="freezone:main")

    assert existing.read_text() == "# Keep existing managed resource\n"
    assert manifest.read_text() == previous


def test_freezone_skill_sync_refreshes_managed_skills_and_preserves_user_skills(
    monkeypatch, tmp_path
):
    source_root = tmp_path / "sources"
    mainline_source = source_root / "dramaclaw"
    workflow_source = source_root / "dramaclaw-workflows"
    mainline_source.mkdir(parents=True)
    workflow_source.mkdir(parents=True)
    (mainline_source / "SKILL.md").write_text("# Mainline\n", encoding="utf-8")
    (workflow_source / "SKILL.md").write_text("# Workflow v1\n", encoding="utf-8")
    monkeypatch.setattr(
        chat_service,
        "_skill_sources",
        lambda: [
            ("dramaclaw", mainline_source),
            ("dramaclaw-workflows", workflow_source),
        ],
    )

    skills_dir = tmp_path / "workspace" / ".agents" / "skills"
    stale_mainline = skills_dir / "dramaclaw"
    stale_workflow = skills_dir / "dramaclaw-workflows"
    user_skill = skills_dir / "my-private-skill"
    stale_mainline.mkdir(parents=True)
    stale_workflow.mkdir(parents=True)
    user_skill.mkdir(parents=True)
    (stale_mainline / "SKILL.md").write_text("# Stale mainline\n", encoding="utf-8")
    (stale_workflow / "SKILL.md").write_text("# Workflow stale\n", encoding="utf-8")
    (user_skill / "SKILL.md").write_text("# User-owned\n", encoding="utf-8")

    chat_service._sync_project_skills(skills_dir, agent_profile="freezone:main")

    assert not stale_mainline.exists()
    assert (stale_workflow / "SKILL.md").read_text(
        encoding="utf-8"
    ) == "# Workflow v1\n"
    assert (user_skill / "SKILL.md").read_text(encoding="utf-8") == "# User-owned\n"

    (workflow_source / "SKILL.md").write_text("# Workflow v2\n", encoding="utf-8")
    chat_service._sync_project_skills(skills_dir, agent_profile="freezone:main")

    assert (stale_workflow / "SKILL.md").read_text(
        encoding="utf-8"
    ) == "# Workflow v2\n"
    manifest = json.loads(
        (skills_dir / ".dramaclaw-managed-skills.json").read_text(encoding="utf-8")
    )
    assert set(manifest["skills"]) == {"dramaclaw-workflows"}


def test_concurrent_codex_skill_sync_publishes_one_complete_copy(monkeypatch, tmp_path):
    source = tmp_path / "sources" / "dramaclaw-workflows"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_text("# Workflow\n", encoding="utf-8")
    monkeypatch.setattr(chat_service, "_skill_sources", lambda: [("dramaclaw-workflows", source)])
    skills_dir = tmp_path / "project" / ".agents" / "skills"
    copytree = chat_service.shutil.copytree
    first_copy_started = threading.Event()
    second_copy_started = threading.Event()
    count_lock = threading.Lock()
    copy_count = 0

    def observed_copytree(src, dst, *args, **kwargs):
        nonlocal copy_count
        with count_lock:
            copy_count += 1
            call = copy_count
        if call == 1:
            first_copy_started.set()
            second_copy_started.wait(timeout=1)
            return copytree(src, dst, *args, **kwargs)
        second_copy_started.set()
        raise AssertionError("two turns tried to publish the same Skill directory")

    monkeypatch.setattr(chat_service.shutil, "copytree", observed_copytree)
    start = threading.Barrier(2)

    def sync():
        start.wait(timeout=3)
        chat_service._sync_project_skills(skills_dir, agent_profile="freezone:main")

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(sync) for _ in range(2)]
        for future in futures:
            future.result(timeout=5)

    assert first_copy_started.is_set()
    assert copy_count == 1
    assert (skills_dir / "dramaclaw-workflows" / "SKILL.md").read_text(
        encoding="utf-8"
    ) == "# Workflow\n"
    manifest = json.loads((skills_dir / ".dramaclaw-managed-skills.json").read_text())
    assert set(manifest["skills"]) == {"dramaclaw-workflows"}


def test_managed_skill_sync_rejects_manifest_path_traversal_and_escape_symlink(
    monkeypatch, tmp_path
):
    skills_dir = tmp_path / "workspace" / ".agents" / "skills"
    skills_dir.mkdir(parents=True)
    outside_dir = tmp_path / "outside-project"
    outside_dir.mkdir()
    (outside_dir / "keep.txt").write_text("keep\n", encoding="utf-8")
    escape_link = skills_dir / "managed-escape"
    escape_link.symlink_to(outside_dir, target_is_directory=True)
    manifest = {
        "schema_version": 1,
        "skills": {
            "../outside-project": "malicious",
            str(outside_dir): "malicious",
            "nested/escape": "malicious",
            "nested\\escape": "malicious",
            "managed-escape": "malicious",
        },
    }
    (skills_dir / ".dramaclaw-managed-skills.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    monkeypatch.setattr(chat_service, "_skill_sources", lambda: [])

    chat_service._sync_project_skills(skills_dir, agent_profile="freezone:main")

    assert (outside_dir / "keep.txt").read_text(encoding="utf-8") == "keep\n"
    assert escape_link.is_symlink()
    rewritten = json.loads(
        (skills_dir / ".dramaclaw-managed-skills.json").read_text(encoding="utf-8")
    )
    assert rewritten["skills"] == {}


def test_remove_managed_skill_path_defends_its_root_boundary(tmp_path):
    skills_dir = tmp_path / "workspace" / ".agents" / "skills"
    outside_dir = tmp_path / "outside-project"
    skills_dir.mkdir(parents=True)
    outside_dir.mkdir()

    assert not chat_service._remove_managed_skill_path(outside_dir, root=skills_dir)
    assert outside_dir.is_dir()


@pytest.mark.parametrize(
    ("prompt", "recovery"),
    [
        ("重新弹出", True),
        ("请重新打开参数卡", True),
        ("reopen the card", True),
        ("重新弹出，我要修改参数", False),
        ("重新选择模型", False),
        ("为另一个角色确认参数", False),
        ("重新打开项目，给另一个角色确认参数", False),
        ("为另一个角色重新弹出参数卡", False),
    ],
)
def test_clarification_recovery_uses_user_request_not_tool_arguments(
    monkeypatch, tmp_path, prompt, recovery
):
    from novelvideo.freezone import canvas_command_bridge

    calls = []
    monkeypatch.setattr(
        canvas_command_bridge, "put_clarification_turn_context", lambda **kw: calls.append(kw)
    )
    chat_service._bind_clarification_recovery(
        project="project-a",
        canvas_id="canvas-a",
        request_prompt=prompt,
        bridge_dir=tmp_path,
    )
    assert calls[0]["recovery_only"] is recovery


def test_dramaclaw_mcp_server_config_is_agent_neutral():
    servers = chat_service._dramaclaw_mcp_servers()

    assert servers["dramaclaw"]["type"] == "stdio"
    assert servers["dramaclaw"]["args"] == ["-m", "novelvideo.chat.dramaclaw_mcp"]
    assert servers["dramaclaw"]["env_vars"] == [
        "DRAMACLAW_API_URL",
        "DRAMACLAW_AGENT_TOKEN_FILE",
        "DRAMACLAW_CANVAS_ID",
        "DRAMACLAW_CANVAS_COMMAND_BRIDGE_DIR",
        "DRAMACLAW_CANVAS_COMMAND_RESULT_TIMEOUT_SECONDS",
        "DRAMACLAW_CLARIFICATION_RESULT_TIMEOUT_SECONDS",
        "DRAMACLAW_CHAT_SURFACE",
        "DRAMACLAW_EXTERNAL_MCP",
        "DRAMACLAW_AGENT_PROFILE",
        "DRAMACLAW_PROJECT_ID",
        "DRAMACLAW_ROOT",
        "DRAMACLAW_SKILLS_DIR",
        "DRAMACLAW_TOOL_MODE",
        "DRAMACLAW_TURN_ID",
        "DRAMACLAW_USERNAME",
        "NOVELVIDEO_OUTPUT_DIR",
        "PYTHONPATH",
        "PYTHON_DOTENV_DISABLED",
        "SUPERTALE_OPENFILM_STUDIO_ENABLED",
    ]


def test_freezone_adds_independent_workflow_mcp_without_changing_default():
    default_servers = chat_service._dramaclaw_mcp_servers()
    freezone_servers = chat_service._dramaclaw_mcp_servers("freezone_canvas")

    assert set(default_servers) == {"dramaclaw"}
    assert freezone_servers["dramaclaw"]["args"] == [
        *default_servers["dramaclaw"]["args"], "--exclude-interactive-story"
    ]
    assert freezone_servers["dramaclaw_interactive_story"] == {
        "type": "stdio",
        "command": __import__("sys").executable,
        "args": ["-m", "novelvideo.chat.interactive_story_mcp"],
        "env_vars": [
            "DRAMACLAW_API_URL", "DRAMACLAW_AGENT_TOKEN_FILE",
            "DRAMACLAW_PROJECT_ID", "DRAMACLAW_CANVAS_ID", "DRAMACLAW_SKILLS_DIR", "PYTHONPATH",
        ],
    }
    assert freezone_servers["dramaclaw_workflows"] == {
        "type": "stdio",
        "command": __import__("sys").executable,
        "args": ["-m", "novelvideo.chat.workflow_mcp"],
        "env_vars": ["DRAMACLAW_USERNAME", "NOVELVIDEO_OUTPUT_DIR", "PYTHONPATH"],
    }


@pytest.mark.parametrize("prompt", [
    "确认现有草稿 workflow_draft_abc123 revision 2，执行最终版本。",
    "确认现有工作流草稿并执行最终版本。",
    "Confirm the existing workflow draft workflow_draft_abc123 revision 2 and execute it.",
])
def test_freezone_existing_draft_confirmation_can_reach_confirmation_tool(prompt):
    servers = chat_service._dramaclaw_mcp_servers("freezone_canvas", prompt=prompt)

    assert set(servers) == {"dramaclaw"}
    tools = servers["dramaclaw"]["enabled_tools"]
    assert "freezone_get_workflow" in tools
    assert "freezone_confirm_workflow_draft" in tools
    assert "freezone_prepare_workflow_plan_draft" not in tools
    assert "freezone_patch_workflow_draft" not in tools


def test_freezone_existing_execution_uses_focused_mcp_tools():
    servers = chat_service._dramaclaw_mcp_servers(
        "freezone_canvas",
        prompt="请执行当前画布中名为『红杯展示背景音乐』的现有音频节点。",
    )

    assert set(servers) == {"dramaclaw"}
    assert servers["dramaclaw"]["enabled_tools"] == [
        "freezone_cancel_canvas_action",
        "freezone_confirm_canvas_action",
        "freezone_confirm_workflow_draft",
        "freezone_get_canvas_ontology",
        "freezone_get_node_action_catalog",
        "freezone_get_node_detail",
        "freezone_get_workflow",
        "freezone_observe_workflow_run",
        "freezone_cancel_workflow_run",
        "freezone_request_user_clarification",
        "freezone_run_node_action",
        "freezone_run_workflow",
        "freezone_update_node_data",
    ]


@pytest.mark.parametrize("prompt", [
    (
        "明确使用 text-to-image-video（文生图生视频）Skill，规划一条最小可执行的"
        "文本→图片→视频链路。唯一 general-video 节点以该图片为首帧生成 5 秒视频。"
        "请准备 run_after_create=true 的完整待确认工作流草稿；"
        "现在不要创建画布节点或执行任何任务，等我确认后再自动执行。"
    ),
    "请先规划当前工作流，等我确认后再自动执行。",
    "请准备当前工作流的可执行草稿，等待确认。",
    "Prepare the current workflow with run_after_create=true.",
    "Prepare the current workflow. After I confirm execute it.",
])
def test_freezone_draft_planning_with_deferred_execution_keeps_workflow_mcp(prompt):
    servers = chat_service._dramaclaw_mcp_servers("freezone_canvas", prompt=prompt)

    assert "dramaclaw_workflows" in servers
    assert "enabled_tools" not in servers["dramaclaw"]


@pytest.mark.parametrize("prompt", [
    "当前工作流已经确认，请立即执行。",
    "Run the current workflow now.",
    "等我确认后再自动执行当前工作流。现在先执行当前工作流。",
])
def test_freezone_immediate_execution_keeps_focused_tools(prompt):
    servers = chat_service._dramaclaw_mcp_servers("freezone_canvas", prompt=prompt)

    assert set(servers) == {"dramaclaw"}
    assert "freezone_run_workflow" in servers["dramaclaw"]["enabled_tools"]


def test_freezone_exact_node_action_uses_one_batch_write_tool():
    servers = chat_service._dramaclaw_mcp_servers(
        "freezone_canvas",
        prompt=(
            "请执行当前画布中名为『红杯展示背景音乐』的现有音频节点，"
            "先更新音乐参数，再运行 generate_audio。"
        ),
    )

    assert set(servers) == {"dramaclaw"}
    assert servers["dramaclaw"]["enabled_tools"] == ["freezone_emit_canvas_command"]


def test_freezone_exact_audio_action_resolves_unique_node_from_canvas_summary():
    user_text = (
        "请执行当前画布中名为『红杯展示背景音乐』的现有音频节点，"
        "先更新音乐参数，再只运行 generate_audio 一次。"
    )
    prompt = (
        user_text
        + "\n\n[SUPERTALE_CANVAS_ONTOLOGY_SUMMARY]\n"
        + json.dumps(
            {
                "schema_version": "canvas_ontology_summary.v1",
                "canvas_id": "canvas-a",
                "top_objects": [
                    {
                        "node_id": "rcp05-music-result",
                        "node_type": "audioNode",
                        "label": "红杯展示背景音乐",
                    },
                    {
                        "node_id": "other-audio",
                        "node_type": "audioNode",
                        "label": "片尾音乐",
                    },
                ],
            },
            ensure_ascii=False,
        )
        + "\n[/SUPERTALE_CANVAS_ONTOLOGY_SUMMARY]"
    )

    assert chat_service._freezone_exact_audio_action_target(
        prompt, route_prompt=user_text
    ) == ("rcp05-music-result", "generate_audio", "红杯展示")


def test_exact_audio_action_restores_target_subject_omitted_by_planner():
    node_data = chat_service._exact_audio_action_node_data(
        json.dumps(
            {
                "text": (
                    "轻快温暖的展示背景音乐，以木琴和轻柔鼓点为主，"
                    "纯器乐、无人声、无歌词。"
                ),
                "audio_kind": "music",
                "force_instrumental": True,
            },
            ensure_ascii=False,
        ),
        required_subject="红杯展示",
    )

    assert node_data == {
        "text": "红杯展示：轻快温暖的展示背景音乐，以木琴和轻柔鼓点为主，纯器乐、无人声、无歌词。",
        "audioKind": "music",
        "forceInstrumental": True,
    }


_SPEECH_REQUEST = (
    "请执行当前画布中名为『红杯小店欢迎语配音』的现有音频节点。"
    "必须逐字朗读『欢迎来到红杯小店。』，使用节点中已选择的音色，"
    "只运行 generate_audio 一次。不要改台词、换音色、新增、删除或连接节点，"
    "也不要生成图片或视频。"
)
_SPEECH_TITLE = "红杯小店欢迎语配音"
_SPEECH_WORDS = "欢迎来到红杯小店。"
# Real planner output reported by a user: execution instructions mixed into text.
_SPEECH_POLLUTED = (
    "使用节点中已选择的测试音色，逐字朗读台词：「欢迎来到红杯小店。」"
    "只运行一次 generate_audio 并完成实际语音生成；不修改台词、不更换音色、"
    "不新增、删除或连接节点，也不生成图片或视频。"
)
_AUDIO_CONFIRMATION_NOTICE = (
    "音频生成需要你确认后才会提交 generate_audio，确认后会消耗积分。"
    "请在确认卡片上确认，或在对话里回复确认（确认编号 {confirmation_id}）。"
)


def _speech_plan(text, source, **extra):
    return json.dumps(
        {
            "text": text,
            "audio_kind": "speech",
            "force_instrumental": False,
            "speech_text_source": source,
            **extra,
        },
        ensure_ascii=False,
    )


def test_exact_audio_plan_schema_separates_speech_text_source():
    schema = chat_service._CODEX_EXACT_AUDIO_ACTION_PLAN_SCHEMA
    assert schema["properties"]["speech_text_source"] == {
        "type": ["string", "null"],
        "enum": ["user_verbatim", "authored", None],
    }
    assert set(schema["required"]) == set(schema["properties"])
    instructions = chat_service._CODEX_EXACT_AUDIO_ACTION_PLANNER_INSTRUCTIONS
    assert "user_verbatim" in instructions
    assert "authored" in instructions


@pytest.mark.parametrize(
    ("user_text", "title", "words"),
    [
        pytest.param(_SPEECH_REQUEST, _SPEECH_TITLE, _SPEECH_WORDS, id="zh-report"),
        pytest.param(
            'Run the existing audio node "Shop Greeting VO" with generate_audio once. '
            "Read exactly: Welcome to Red Cup, friend! Keep the selected voice.",
            "Shop Greeting VO",
            "Welcome to Red Cup, friend!",
            id="en",
        ),
        pytest.param(
            "执行名为『店长旁白』的现有音频节点，只运行 generate_audio 一次，"
            "逐字朗读：『他说：“今天打烊，明天见！”』",
            "店长旁白",
            "他说：“今天打烊，明天见！”",
            id="quotes-inside-words",
        ),
        pytest.param(
            "执行现有音频节点『开场白』，generate_audio 跑一次，"
            "原文照读「等等……你说什么？！OK，我们走——」不要改。",
            "开场白",
            "等等……你说什么？！OK，我们走——",
            id="mixed-punctuation",
        ),
        pytest.param(
            "执行现有音频节点『欢迎光临』并只运行 generate_audio 一次，"
            "逐字朗读『欢迎光临，里面请。』",
            "欢迎光临",
            "欢迎光临，里面请。",
            id="title-inside-words",
        ),
    ],
)
def test_exact_audio_verbatim_speech_words_are_saved_unchanged(user_text, title, words):
    node_data = chat_service._exact_audio_action_node_data(
        _speech_plan(words, "user_verbatim"),
        required_subject=title,
        user_text=user_text,
    )

    assert node_data == {"text": words, "audioKind": "speech", "forceInstrumental": False}


@pytest.mark.parametrize(
    ("text", "user_text"),
    [
        pytest.param(_SPEECH_POLLUTED, _SPEECH_REQUEST, id="report-sample"),
        pytest.param("欢迎来到红杯小店！", _SPEECH_REQUEST, id="punctuation-changed"),
        pytest.param("欢迎来到红杯小店.", _SPEECH_REQUEST, id="half-width-period"),
        pytest.param("欢迎来到 红杯小店。", _SPEECH_REQUEST, id="space-inserted"),
        pytest.param(f"{_SPEECH_TITLE}：{_SPEECH_WORDS}", _SPEECH_REQUEST, id="title-added"),
        pytest.param(_SPEECH_WORDS, None, id="no-user-words"),
    ],
)
def test_exact_audio_verbatim_speech_must_be_contiguous_user_words(text, user_text):
    with pytest.raises(chat_service.ExactAudioSpeechTextMismatch):
        chat_service._exact_audio_action_node_data(
            _speech_plan(text, "user_verbatim"),
            required_subject=_SPEECH_TITLE,
            user_text=user_text,
        )


@pytest.mark.parametrize(
    "plan",
    [
        pytest.param(
            {"text": _SPEECH_WORDS, "audio_kind": "speech", "force_instrumental": False},
            id="missing-source",
        ),
        pytest.param(json.loads(_speech_plan(_SPEECH_WORDS, None)), id="null-source"),
        pytest.param(json.loads(_speech_plan(_SPEECH_WORDS, "verbatim")), id="unknown-source"),
        pytest.param(json.loads(_speech_plan(_SPEECH_WORDS, True)), id="non-string-source"),
        pytest.param(
            json.loads(_speech_plan(_SPEECH_WORDS, "user_verbatim", voice="selected")),
            id="extra-field",
        ),
    ],
)
def test_exact_audio_speech_without_valid_text_source_is_invalid(plan):
    assert (
        chat_service._exact_audio_action_node_data(
            json.dumps(plan, ensure_ascii=False),
            required_subject=_SPEECH_TITLE,
            user_text=_SPEECH_REQUEST,
        )
        is None
    )


def test_exact_audio_authored_speech_is_saved_without_title():
    words = "欢迎光临红杯小店，今天第二杯半价！"
    node_data = chat_service._exact_audio_action_node_data(
        _speech_plan(words, "authored"),
        required_subject=_SPEECH_TITLE,
        user_text=(
            "执行现有音频节点『红杯小店欢迎语配音』，只运行 generate_audio 一次，"
            "写一句热情的欢迎语。"
        ),
    )

    assert node_data == {"text": words, "audioKind": "speech", "forceInstrumental": False}


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param({}, id="no-source-field"),
        pytest.param({"speech_text_source": None}, id="null-source"),
        pytest.param({"speech_text_source": "user_verbatim"}, id="source-ignored"),
    ],
)
def test_exact_audio_music_keeps_subject_and_creative_constraints(extra):
    node_data = chat_service._exact_audio_action_node_data(
        json.dumps(
            {
                "text": "轻快温暖的展示背景音乐，以木琴和轻柔鼓点为主，纯器乐、无人声、无歌词。",
                "audio_kind": "music",
                "force_instrumental": True,
                **extra,
            },
            ensure_ascii=False,
        ),
        required_subject="红杯展示",
        user_text="请执行当前画布中名为『红杯展示背景音乐』的现有音频节点，只运行 generate_audio 一次。",
    )

    assert node_data == {
        "text": "红杯展示：轻快温暖的展示背景音乐，以木琴和轻柔鼓点为主，纯器乐、无人声、无歌词。",
        "audioKind": "music",
        "forceInstrumental": True,
    }


def test_exact_audio_known_gap_polluted_speech_marked_authored_is_accepted():
    """Known gap: the source label is the planner's claim and is not verified.

    Polluted text labelled ``authored`` still reaches confirmation; the
    confirmation notice lists the words so the user can reject them.
    """
    node_data = chat_service._exact_audio_action_node_data(
        _speech_plan(_SPEECH_POLLUTED, "authored"),
        required_subject=_SPEECH_TITLE,
        user_text=_SPEECH_REQUEST,
    )

    assert node_data == {
        "text": _SPEECH_POLLUTED, "audioKind": "speech", "forceInstrumental": False,
    }


def test_exact_audio_known_gap_wider_user_words_pass_substring_check():
    """Known gap: the check proves the words are the user's, not their boundaries."""
    wider = "必须逐字朗读『欢迎来到红杯小店。』"
    node_data = chat_service._exact_audio_action_node_data(
        _speech_plan(wider, "user_verbatim"),
        required_subject=_SPEECH_TITLE,
        user_text=_SPEECH_REQUEST,
    )

    assert node_data == {"text": wider, "audioKind": "speech", "forceInstrumental": False}


async def _run_exact_audio_plan(monkeypatch, tmp_path, *, user_text, title, plan_text):
    """Drive planner output -> conversion -> real pending confirmation on disk."""

    from novelvideo.chat import hermes_workspace
    from novelvideo.freezone import canvas_store
    from novelvideo.freezone.canvas_confirmations import confirmations_dir, read_confirmation

    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("NOVELVIDEO_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(
        hermes_workspace, "ensure_user_hermes_workspace",
        lambda *_args, **_kwargs: tmp_path / "hermes-home",
    )
    state_dir = tmp_path / "state" / "admin" / "project-a"
    canvas_store.save_canvas(state_dir, "canvas-a", base_revision=None, build_payload=lambda _: {
        "project_id": "project-a", "revision": 1, "edges": [], "nodes": [{
            "id": "voice-node", "type": "audioNode",
            "data": {"label": title}, "position": {"x": 0, "y": 0},
        }],
    })
    prompt = (
        user_text
        + "\n\n[SUPERTALE_CANVAS_ONTOLOGY_SUMMARY]\n"
        + json.dumps(
            {
                "schema_version": "canvas_ontology_summary.v1",
                "canvas_id": "canvas-a",
                "top_objects": [
                    {"node_id": "voice-node", "node_type": "audioNode", "label": title}
                ],
            },
            ensure_ascii=False,
        )
        + "\n[/SUPERTALE_CANVAS_ONTOLOGY_SUMMARY]"
    )

    class FakeThread:
        async def stream(self, _prompt):
            yield SimpleNamespace(
                type="thread_started", thread_id="codex-thread", turn_id="codex-turn"
            )
            yield SimpleNamespace(type="assistant_delta", text=plan_text)
            yield SimpleNamespace(
                type="turn_completed", thread_id="codex-thread", turn_id="codex-turn",
                status="completed", disposition="completed", error=None,
            )
            yield SimpleNamespace(type="complete", thread_id="codex-thread", text="")

    class FakeAuthPort:
        async def revoke_agent_session(self, _token):
            return None

    async def fake_authorize(**_kwargs):
        return None

    async def fake_create_token(*_args, **_kwargs):
        return "agent-token"

    monkeypatch.setattr(chat_service, "authorize_hermes_launch", fake_authorize)
    monkeypatch.setattr(chat_service, "_create_page_agent_session_token", fake_create_token)
    monkeypatch.setattr(chat_service, "_build_codex_thread", lambda *_a, **_k: FakeThread())
    monkeypatch.setattr(chat_service, "get_auth_session_port", lambda: FakeAuthPort())
    monkeypatch.setattr(hermes_sdk, "_issue_turn_capability", lambda **_kwargs: None)

    events = []

    async def collect(event):
        events.append(event)

    scope = ChatScope(
        kind="project", id="project-a", surface="freezone", canvas_id="canvas-a",
        agent_id="main", state_dir=str(state_dir),
    )
    await chat_service._stream_assistant_reply_codex(
        "admin", "project-a", prompt, collect,
        project_state_dir=state_dir, tool_mode="freezone_canvas",
        surface_context={"freezone_canvas_id": "canvas-a"}, store_scope=scope,
        turn_id="business-turn", route_prompt=user_text,
    )
    assert events[-1] == {"type": "done", "message": None}
    directory = confirmations_dir("admin", "main", state_dir)
    records = [read_confirmation(directory, path.stem) for path in directory.glob("cc_*.json")]
    with chat_store.connect("admin", scope) as conn:
        notices = [
            tuple(row)
            for row in conn.execute("SELECT role, content FROM chat_messages").fetchall()
        ]
    return records, notices


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("source", "words"),
    [
        pytest.param("user_verbatim", _SPEECH_WORDS, id="verbatim"),
        pytest.param("authored", "欢迎光临红杯小店，今天第二杯半价！", id="authored"),
    ],
)
async def test_exact_audio_speech_chain_saves_words_and_lists_them_in_notice(
    monkeypatch, tmp_path, source, words
):
    records, notices = await _run_exact_audio_plan(
        monkeypatch, tmp_path,
        user_text=_SPEECH_REQUEST, title=_SPEECH_TITLE,
        plan_text=_speech_plan(words, source),
    )

    assert len(records) == 1
    record = records[0]
    assert record["status"] == "pending"
    assert record["commands"] == [
        {"type": "update_node_data", "node_id": "voice-node", "data": {
            "text": words, "audioKind": "speech", "forceInstrumental": False,
        }},
        {"type": "run_node_action", "node_id": "voice-node", "action": "generate_audio"},
    ]
    assert notices == [(
        "system",
        _AUDIO_CONFIRMATION_NOTICE.format(confirmation_id=record["id"])
        + f"\n将要朗读的正文：{words}",
    )]


@pytest.mark.anyio
async def test_exact_audio_speech_chain_rejects_polluted_verbatim_words(
    monkeypatch, tmp_path
):
    records, notices = await _run_exact_audio_plan(
        monkeypatch, tmp_path,
        user_text=_SPEECH_REQUEST, title=_SPEECH_TITLE,
        plan_text=_speech_plan(_SPEECH_POLLUTED, "user_verbatim"),
    )

    assert records == []
    assert notices == [("system", "朗读正文与你给出的原文不一致，未提交画布操作。")]


@pytest.mark.anyio
async def test_exact_audio_music_chain_notice_is_unchanged(monkeypatch, tmp_path):
    records, notices = await _run_exact_audio_plan(
        monkeypatch, tmp_path,
        user_text=(
            "请执行当前画布中名为『红杯展示背景音乐』的现有音频节点，"
            "只运行 generate_audio 一次。音乐以木琴为主，纯器乐。"
        ),
        title="红杯展示背景音乐",
        plan_text=json.dumps(
            {
                "text": "以木琴为主的轻快背景音乐，纯器乐、无人声。",
                "audio_kind": "music",
                "force_instrumental": True,
                "speech_text_source": None,
            },
            ensure_ascii=False,
        ),
    )

    assert len(records) == 1
    assert records[0]["commands"][0]["data"] == {
        "text": "红杯展示：以木琴为主的轻快背景音乐，纯器乐、无人声。",
        "audioKind": "music",
        "forceInstrumental": True,
    }
    assert notices == [
        ("system", _AUDIO_CONFIRMATION_NOTICE.format(confirmation_id=records[0]["id"]))
    ]


@pytest.mark.anyio
async def test_codex_exact_audio_plan_requests_confirmation(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("NOVELVIDEO_RUNTIME_DIR", str(tmp_path / "runtime"))
    events = []
    prompts = []
    build_kwargs = []
    dispatched = []

    async def fake_authorize(**_kwargs):
        return None

    async def fake_create_token(*_args, **_kwargs):
        return "agent-token"

    class FakeAuthPort:
        async def revoke_agent_session(self, _token):
            return None

    class FakeThread:
        async def stream(self, prompt):
            prompts.append(prompt)
            yield SimpleNamespace(
                type="thread_started",
                thread_id="codex-thread",
                turn_id="codex-turn",
            )
            yield SimpleNamespace(
                type="item_started",
                item={"type": "reasoning", "id": "audio-plan", "summary": []},
                started_at_ms=1,
            )
            yield SimpleNamespace(
                type="item_delta", item_id="audio-plan", name="reasoning",
                text="Planning audio", summary_index=0,
            )
            yield SimpleNamespace(
                type="assistant_delta",
                text=json.dumps(
                    {
                        "text": (
                            "为红杯展示生成一段轻快、温暖的背景音乐，"
                            "以木琴和轻柔鼓点为主，纯器乐、无人声、无歌词。"
                        ),
                        "audio_kind": "music",
                        "force_instrumental": True,
                    },
                    ensure_ascii=False,
                ),
            )
            yield SimpleNamespace(
                type="turn_completed",
                thread_id="codex-thread",
                turn_id="codex-turn",
                status="completed",
                disposition="completed",
                error=None,
            )
            yield SimpleNamespace(type="complete", thread_id="codex-thread", text="")

    async def fake_dispatch(**kwargs):
        dispatched.append(kwargs)
        return {
            "ok": True, "status": "confirmation_required",
            "confirmation_id": "cc_" + "0" * 32, "kinds": ["paid_generation"],
        }

    def fake_build_thread(*_args, **kwargs):
        build_kwargs.append(kwargs)
        return FakeThread()

    monkeypatch.setattr(chat_service, "authorize_hermes_launch", fake_authorize)
    monkeypatch.setattr(
        chat_service, "_create_page_agent_session_token", fake_create_token
    )
    monkeypatch.setattr(chat_service, "_build_codex_thread", fake_build_thread)
    monkeypatch.setattr(
        chat_service, "_request_exact_audio_confirmation", fake_dispatch, raising=False
    )
    monkeypatch.setattr(chat_service, "get_auth_session_port", lambda: FakeAuthPort())
    monkeypatch.setattr(hermes_sdk, "_issue_turn_capability", lambda **_kwargs: None)

    async def collect_event(event):
        events.append(event)

    user_text = (
        "请执行当前画布中名为『红杯展示背景音乐』的现有音频节点。"
        "它已绑定 short-drama-quick Skill 下的 drama-background-music Recipe；"
        "必须先通过该 Recipe 编译音乐提示词，再只运行 generate_audio 一次并完成实际生成。"
        "音乐应轻快、温暖，以木琴和轻柔鼓点为主，必须是纯器乐、无人声、无歌词。"
    )
    prompt = (
        user_text
        + "\n\n[SUPERTALE_CANVAS_ONTOLOGY_SUMMARY]\n"
        + json.dumps(
            {
                "schema_version": "canvas_ontology_summary.v1",
                "canvas_id": "canvas-a",
                "top_objects": [
                    {
                        "node_id": "rcp05-music-result",
                        "node_type": "audioNode",
                        "label": "红杯展示背景音乐",
                    }
                ],
            },
            ensure_ascii=False,
        )
        + "\n[/SUPERTALE_CANVAS_ONTOLOGY_SUMMARY]"
    )
    scope = ChatScope(
        kind="project",
        id="project-a",
        surface="freezone",
        canvas_id="canvas-a",
        agent_id="main",
        state_dir=str(tmp_path / "state" / "admin" / "project-a"),
    )

    result = await chat_service._stream_assistant_reply_codex(
        "admin",
        "project-a",
        prompt,
        collect_event,
        project_state_dir=tmp_path / "state" / "admin" / "project-a",
        tool_mode="freezone_canvas",
        surface_context={"freezone_canvas_id": "canvas-a"},
        store_scope=scope,
        turn_id="business-turn",
        route_prompt=user_text,
    )

    assert len(prompts) == 1
    assert build_kwargs[0]["exact_audio_action_plan"] is True
    assert dispatched == [
        {
            "username": "admin",
            "project": "project-a",
            "canvas_id": "canvas-a",
            "agent_profile": "freezone:main",
            "turn_id": "business-turn",
            "project_state_dir": tmp_path / "state" / "admin" / "project-a",
            "node_id": "rcp05-music-result",
            "action": "generate_audio",
            "node_data": {
                "text": (
                    "为红杯展示生成一段轻快、温暖的背景音乐，"
                    "以木琴和轻柔鼓点为主，纯器乐、无人声、无歌词。"
                ),
                "audioKind": "music",
                "forceInstrumental": True,
            },
        }
    ]
    assert result is None
    assert events[-1] == {"type": "done", "message": None}
    with chat_store.connect("admin", scope) as conn:
        rows = conn.execute("SELECT role, content, turn_id FROM chat_messages").fetchall()
    assert [tuple(row) for row in rows] == [
        ("system", "音频生成需要你确认后才会提交 generate_audio，确认后会消耗积分。"
         "请在确认卡片上确认，或在对话里回复确认（确认编号 cc_00000000000000000000000000000000）。",
         "business-turn"),
    ]
    assert [e for e in events if e["type"] in {"item", "item_delta", "assistant_delta"}] == []


@pytest.mark.anyio
@pytest.mark.parametrize("node_id", ["rcp05-music-result", "missing"])
async def test_exact_audio_requests_confirmation_without_bridge(monkeypatch, tmp_path, node_id):
    from novelvideo.chat import hermes_workspace
    from novelvideo.freezone import canvas_store
    from novelvideo.freezone.canvas_confirmations import confirmations_dir, read_confirmation
    from novelvideo.freezone.canvas_command_bridge import list_pending_bridge_messages

    monkeypatch.setattr(
        hermes_workspace, "ensure_user_hermes_workspace",
        lambda *_args, **_kwargs: tmp_path / "hermes-home",
    )
    state_dir = tmp_path / "state"
    canvas_store.save_canvas(state_dir, "canvas-a", base_revision=None, build_payload=lambda _: {
        "project_id": "project-a", "revision": 1, "edges": [], "nodes": [{
            "id": "rcp05-music-result", "type": "audioNode",
            "data": {"label": "红杯展示背景音乐"}, "position": {"x": 0, "y": 0},
        }],
    })
    result = await chat_service._request_exact_audio_confirmation(
        username="admin", project="project-a", canvas_id="canvas-a",
        agent_profile="freezone:main", turn_id="turn-a", project_state_dir=state_dir,
        node_id=node_id, action="generate_audio",
        node_data={"text": "红杯展示，木琴和轻柔鼓点，纯器乐。", "audioKind": "music",
                   "forceInstrumental": True},
    )
    directory = confirmations_dir("admin", "main", state_dir)
    if node_id == "missing":
        assert result == {
            "ok": False, "message": "音频节点无法进入确认（targets_missing），未提交画布操作。",
        }
        assert list(directory.glob("cc_*.json")) == []
    else:
        assert result == {
            "ok": True, "status": "confirmation_required",
            "confirmation_id": result["confirmation_id"], "kinds": ["paid_generation"],
        }
        stored = read_confirmation(directory, result["confirmation_id"])
        assert stored["status"] == "pending"
        assert stored["turn_id"] == "turn-a"
        assert stored["commands"] == [
            {"type": "update_node_data", "node_id": "rcp05-music-result", "data": {
                "text": "红杯展示，木琴和轻柔鼓点，纯器乐。", "audioKind": "music",
                "forceInstrumental": True,
            }},
            {"type": "run_node_action", "node_id": "rcp05-music-result",
             "action": "generate_audio"},
        ]
        assert stored["targets"] == [{
            "node_id": "rcp05-music-result", "title": "红杯展示背景音乐",
            "node_type": "audioNode", "action": "generate_audio",
        }]
    assert list_pending_bridge_messages(
        project_id="project-a", canvas_id="canvas-a", kinds={"canvas_command"},
        bridge_dir=directory.parent,
    ) == []
    assert list(directory.parent.glob("*.pending.json")) == []


@pytest.mark.anyio
async def test_exact_audio_confirmation_requires_project_canvas():
    assert await chat_service._request_exact_audio_confirmation(
        username="admin", project="project-a", canvas_id="canvas-a",
        agent_profile="freezone:main", turn_id="turn-a", project_state_dir=None,
        node_id="rcp05-music-result", action="generate_audio", node_data={},
    ) == {"ok": False, "message": "音频节点执行需要项目画布，未提交画布操作。"}


def test_freezone_non_execution_request_keeps_full_mcp_servers():
    servers = chat_service._dramaclaw_mcp_servers(
        "freezone_canvas",
        prompt="请创建三个节点并连接成图片转视频工作流。",
    )

    assert "enabled_tools" not in servers["dramaclaw"]
    assert "dramaclaw_workflows" in servers


@pytest.mark.parametrize("prompt", [
    "在「K4秋日画布」画布上新建一个图片生成节点，提示词：一片金黄的银杏叶。用最低画质、最小分辨率、只生成1张。然后运行这个节点生成图片。不要改动其他画布。",
    "请分两步做。第一步：在「K4秋日画布」画布上新建一个图片生成节点，提示词：一片金黄的银杏叶，用最低画质、最小分辨率、只生成1张。第二步：用第一步创建结果里返回的真实节点 id 运行这个节点生成图片——不要自己编造节点 id。不要改动其他画布。",
    "在当前画布上新建一个图片生成节点，然后运行这个节点。",
    "在当前画布添加一个音频节点并执行该节点。",
    "新建一张画布，在上面放一个图片节点，然后运行这个节点。",
    "在当前画布加一个视频节点，接着运行这个节点。",
    "创建一个文生图工作流，然后执行这个工作流。",
    "Create a new image node beside the selected node, then run it.",
    "Add an image generation node to the current workflow and run the current workflow.",
    "Create a new workflow from the selected node and execute the workflow.",
    "分别新建两个图片节点，然后运行这个节点。",
    "在当前画布分别添加一个图片节点和一个视频节点，然后执行这个工作流。",
    "要不加一个图片节点，然后运行这个节点。",
    "不要新建画布，在当前画布放一个图片节点然后运行这个节点。",
])
def test_freezone_create_then_run_request_keeps_full_mcp_servers(prompt):
    servers = chat_service._dramaclaw_mcp_servers("freezone_canvas", prompt=prompt)

    assert chat_service._freezone_existing_execution_requested(prompt) is False
    assert "enabled_tools" not in servers["dramaclaw"]
    assert "dramaclaw_workflows" in servers


@pytest.mark.parametrize("prompt", [
    "在「K4秋日画布」画布上放一个图片生成节点并运行它，提示词：一片金黄的银杏叶，用最低画质、最小分辨率、只生成1张。不要改动其他画布。",
    "在「K4秋日画布」画布上新建一个图片生成节点，提示词：一片金黄的银杏叶。不要运行，不要改动其他画布。",
    "列出画布，然后新建一张叫 K4秋日画布 的画布，在上面放一个文本节点",
    "在新画布上放一个图片生成节点并运行它",
])
def test_freezone_create_requests_without_existing_target_stay_unfocused(prompt):
    servers = chat_service._dramaclaw_mcp_servers("freezone_canvas", prompt=prompt)

    assert chat_service._freezone_existing_execution_requested(prompt) is False
    assert "enabled_tools" not in servers["dramaclaw"]
    assert "dramaclaw_workflows" in servers


@pytest.mark.parametrize("prompt", [
    "执行这个现有节点。",
    "运行这个节点。",
    "运行刚才新建的这个图片节点。",
    "执行已经创建好的现有工作流。",
    "不要新建节点，直接运行当前选中的图片节点。",
    "别新建节点，直接运行当前选中的图片节点。",
    "给这个节点加个提示词然后运行这个节点。",
    "Run the existing node that was created yesterday.",
    "Execute the selected node and do not add a new node.",
    "Run the selected node; don't create a new node.",
])
def test_freezone_run_existing_request_stays_focused_despite_creation_words(prompt):
    servers = chat_service._dramaclaw_mcp_servers("freezone_canvas", prompt=prompt)

    assert chat_service._freezone_existing_execution_requested(prompt) is True
    assert set(servers) == {"dramaclaw"}
    assert servers["dramaclaw"]["enabled_tools"] == list(
        chat_service._CODEX_FREEZONE_EXECUTION_TOOLS
    )


def test_freezone_execution_instruction_forbids_progress_reply_before_tool():
    instructions = chat_service._codex_developer_instructions("freezone_canvas")

    assert "An assistant message ends the current agent turn" in instructions
    assert (
        "Do not send a progress or status message before that tool call" in instructions
    )
    assert (
        "update_node_data + run_node_action in one freezone_emit_canvas_command"
        in instructions
    )


def test_chat_agent_api_url_defaults_to_rest_listener(monkeypatch):
    for name in (
        "DRAMACLAW_API_URL",
        "NOVELVIDEO_API_URL",
        "NOVELVIDEO_API_PORT",
        "SUPERTALE_API_URL",
        "NOVELVIDEO_UI_PORT",
    ):
        monkeypatch.delenv(name, raising=False)

    assert chat_service._load_api_url() == "http://127.0.0.1:8780"


_DRAMACLAW_MCP_SERVERS = ("dramaclaw", "dramaclaw_interactive_story", "dramaclaw_workflows")
# Codex compacts any tool schema above this many bytes unless the server raises it.
_CODEX_DEFAULT_TOOL_SCHEMA_BYTES = 5_000


def _codex_schema_budgets(servers):
    budgets = {}
    for value in chat_service._codex_mcp_config_overrides(servers):
        match = re.fullmatch(r"mcp_servers\.(\w+)\.tool_input_schema_max_bytes=(\d+)", value)
        if match:
            budgets[match[1]] = int(match[2])
    return budgets


@pytest.mark.parametrize(
    "names",
    [
        (),
        ("other",),
        ("dramaclaw_extra",),
        *((name,) for name in _DRAMACLAW_MCP_SERVERS),
        (*_DRAMACLAW_MCP_SERVERS, "other"),
    ],
)
def test_codex_schema_budget_is_scoped_to_business_mcp(names):
    servers = {name: {"command": "python3", "args": []} for name in names}
    assert _codex_schema_budgets(servers) == {
        name: 65536 for name in names if name in _DRAMACLAW_MCP_SERVERS
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("server", _DRAMACLAW_MCP_SERVERS)
async def test_freezone_codex_tool_schemas_fit_the_applied_budget(tmp_path, server):
    """Fails when Codex would compact nested fields of a published tool schema."""
    servers = chat_service._dramaclaw_mcp_servers("freezone_canvas")
    budget = _codex_schema_budgets(servers).get(server, _CODEX_DEFAULT_TOOL_SCHEMA_BYTES)
    config = servers[server]
    root = Path(__file__).resolve().parents[1]
    turn_env = {
        "DRAMACLAW_API_URL": "http://127.0.0.1:9",
        "DRAMACLAW_AGENT_PROFILE": "freezone",
        "DRAMACLAW_CANVAS_ID": "canvas-a",
        "DRAMACLAW_CHAT_SURFACE": "freezone",
        "DRAMACLAW_EXTERNAL_MCP": "1",
        "DRAMACLAW_PROJECT_ID": "project-a",
        "DRAMACLAW_ROOT": str(root),
        "DRAMACLAW_TOOL_MODE": "freezone_canvas",
        "DRAMACLAW_USERNAME": "local",
        "NOVELVIDEO_OUTPUT_DIR": str(tmp_path / "output"),
        "PYTHONPATH": str(root / "src"),
        "PYTHON_DOTENV_DISABLED": "1",
    }
    # Codex forwards only the declared env names to each MCP process.
    env = {name: turn_env[name] for name in config["env_vars"] if name in turn_env}
    params = StdioServerParameters(
        command=config["command"],
        args=config["args"],
        cwd=str(tmp_path),
        env={**env, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            tools = (await session.list_tools()).tools
    # Codex measures compact JSON in UTF-8 bytes.
    sizes = {
        tool.name: len(
            json.dumps(tool.inputSchema, separators=(",", ":"), ensure_ascii=False).encode()
        )
        for tool in tools
    }
    largest = max(sizes, key=sizes.__getitem__)
    assert sizes[largest] <= budget, (largest, sizes[largest], budget)


def test_codex_client_carries_dramaclaw_mcp_servers(tmp_path, monkeypatch):
    monkeypatch.setenv("DRAMACLAW_CANVAS_COMMAND_RESULT_TIMEOUT_SECONDS", "75")
    overrides = chat_service._codex_mcp_config_overrides(
        chat_service._dramaclaw_mcp_servers()
    )

    expected_command = json.dumps(__import__("sys").executable, ensure_ascii=False)
    assert f"mcp_servers.dramaclaw.command={expected_command}" in overrides
    assert (
        'mcp_servers.dramaclaw.args=["-m","novelvideo.chat.dramaclaw_mcp"]' in overrides
    )
    assert (
        'mcp_servers.dramaclaw.env_vars=["DRAMACLAW_API_URL",'
        '"DRAMACLAW_AGENT_TOKEN_FILE","DRAMACLAW_CANVAS_ID",'
        '"DRAMACLAW_CANVAS_COMMAND_BRIDGE_DIR",'
        '"DRAMACLAW_CANVAS_COMMAND_RESULT_TIMEOUT_SECONDS",'
        '"DRAMACLAW_CLARIFICATION_RESULT_TIMEOUT_SECONDS","DRAMACLAW_CHAT_SURFACE",'
        '"DRAMACLAW_EXTERNAL_MCP",'
        '"DRAMACLAW_AGENT_PROFILE","DRAMACLAW_PROJECT_ID",'
        '"DRAMACLAW_ROOT","DRAMACLAW_SKILLS_DIR","DRAMACLAW_TOOL_MODE",'
        '"DRAMACLAW_TURN_ID","DRAMACLAW_USERNAME",'
        '"NOVELVIDEO_OUTPUT_DIR","PYTHONPATH","PYTHON_DOTENV_DISABLED",'
        '"SUPERTALE_OPENFILM_STUDIO_ENABLED"]' in overrides
    )
    assert "mcp_servers.dramaclaw.tool_timeout_sec=105" in overrides
    assert "mcp_servers.dramaclaw.required=true" in overrides
    assert 'mcp_servers.dramaclaw.default_tools_approval_mode="approve"' in overrides

    client = backend_sdk.CodexClient(
        codex_bin=Path("/usr/local/bin/codex"),
        cwd=tmp_path,
        env={
            "DRAMACLAW_AGENT_TOKEN_FILE": "/tmp/turn.token",
            "DRAMACLAW_AGENT_PROFILE": "freezone:agent-2",
            "DRAMACLAW_CANVAS_ID": "canvas-a",
            "DRAMACLAW_TOOL_MODE": "freezone_canvas",
            "DRAMACLAW_TURN_ID": "turn-a",
        },
        model="DC-codex-agent-LLM",
        model_provider="dramaclaw_gateway",
        developer_instructions="Use DramaClaw MCP only.",
        config_overrides=overrides,
    )

    thread = client.thread_start()

    assert thread._config_overrides == overrides
    assert thread._thread_config["mcp_servers.dramaclaw.env"] == {
        "DRAMACLAW_AGENT_TOKEN_FILE": "/tmp/turn.token",
        "DRAMACLAW_AGENT_PROFILE": "freezone:agent-2",
        "DRAMACLAW_CANVAS_ID": "canvas-a",
        "DRAMACLAW_TOOL_MODE": "freezone_canvas",
        "DRAMACLAW_TURN_ID": "turn-a",
    }
    assert "mcp_servers.dramaclaw.env_vars" not in thread._thread_config
    assert thread._model == "DC-codex-agent-LLM"
    assert thread._model_provider == "dramaclaw_gateway"


def test_codex_mcp_config_renders_focused_mcp_tools():
    servers = chat_service._dramaclaw_mcp_servers(
        "freezone_canvas",
        prompt="执行这个现有节点。",
    )

    overrides = chat_service._codex_mcp_config_overrides(servers)

    assert (
        'mcp_servers.dramaclaw.enabled_tools=["freezone_cancel_canvas_action",'
        '"freezone_confirm_canvas_action","freezone_confirm_workflow_draft",'
        '"freezone_get_canvas_ontology",'
        '"freezone_get_node_action_catalog","freezone_get_node_detail",'
        '"freezone_get_workflow","freezone_observe_workflow_run",'
        '"freezone_cancel_workflow_run",'
        '"freezone_request_user_clarification","freezone_run_node_action",'
        '"freezone_run_workflow","freezone_update_node_data"]'
    ) in overrides


def test_codex_client_carries_freezone_scope_into_mcp_process(tmp_path):
    overrides = chat_service._codex_mcp_config_overrides(
        chat_service._dramaclaw_mcp_servers()
    )
    client = backend_sdk.CodexClient(
        codex_bin=Path("/usr/local/bin/codex"),
        cwd=tmp_path,
        env={
            "DRAMACLAW_AGENT_TOKEN_FILE": "/tmp/turn.token",
            "DRAMACLAW_CANVAS_ID": "canvas-a",
            "DRAMACLAW_TOOL_MODE": "freezone_canvas",
        },
        model="DC-codex-agent-LLM",
        model_provider="dramaclaw_gateway",
        developer_instructions="Use DramaClaw MCP only.",
        config_overrides=overrides,
    )

    thread = client.thread_start()

    assert thread._thread_config["mcp_servers.dramaclaw.env"] == {
        "DRAMACLAW_AGENT_TOKEN_FILE": "/tmp/turn.token",
        "DRAMACLAW_CANVAS_ID": "canvas-a",
        "DRAMACLAW_TOOL_MODE": "freezone_canvas",
    }


def test_codex_client_binds_declared_env_for_independent_mcp(tmp_path):
    overrides = chat_service._codex_mcp_config_overrides(
        chat_service._dramaclaw_mcp_servers("freezone_canvas")
    )
    client = backend_sdk.CodexClient(
        codex_bin=Path("/usr/local/bin/codex"),
        cwd=tmp_path,
        env={
            "DRAMACLAW_USERNAME": "agent-a",
            "DRAMACLAW_TOOL_MODE": "freezone_canvas",
        },
        model="DC-codex-agent-LLM",
        model_provider="dramaclaw_gateway",
        developer_instructions="Use workflow MCP.",
        config_overrides=overrides,
    )

    thread = client.thread_start()

    assert thread._thread_config["mcp_servers.dramaclaw_workflows.env"] == {
        "DRAMACLAW_USERNAME": "agent-a"
    }
    assert "mcp_servers.dramaclaw_workflows.env_vars" not in thread._thread_config


def test_codex_client_keeps_gateway_credentials_in_turn_metadata(tmp_path):
    mcp_overrides = chat_service._codex_mcp_config_overrides(
        chat_service._dramaclaw_mcp_servers()
    )
    client = backend_sdk.CodexClient(
        codex_bin=Path("/usr/local/bin/codex"),
        cwd=tmp_path,
        env={"DRAMACLAW_AGENT_TOKEN_FILE": "/tmp/turn.token"},
        model="DC-codex-agent-LLM",
        model_provider="dramaclaw_gateway",
        developer_instructions="Use DramaClaw MCP only.",
        config_overrides=chat_service._codex_gateway_config_overrides(
            "https://gateway.example/v1"
        ),
        thread_config_overrides=mcp_overrides,
        turn_metadata={
            "dramaclaw_gateway_api_key": "turn-secret",
            "dramaclaw_control_context_capability": "turn-capability",
        },
    )

    thread = client.thread_start()
    for configured_thread in (thread, client.thread_resume("existing-thread")):
        assert (
            configured_thread._thread_config[
                "mcp_servers.dramaclaw.tool_input_schema_max_bytes"
            ]
            == 65536
        )
    assert thread._thread_config["mcp_servers.dramaclaw.env"] == {
        "DRAMACLAW_AGENT_TOKEN_FILE": "/tmp/turn.token"
    }
    assert thread._turn_metadata == {
        "dramaclaw_gateway_api_key": "turn-secret",
        "dramaclaw_control_context_capability": "turn-capability",
    }
    assert "turn-secret" not in "\n".join(thread._config_overrides)
    assert "turn-capability" not in "\n".join(thread._config_overrides)


def test_codex_gateway_overrides_use_responses_without_embedding_secret(
    monkeypatch,
):
    monkeypatch.delenv("CODEX_REASONING_EFFORT", raising=False)
    catalog_path = (
        Path(chat_service.__file__).resolve().parents[3]
        / "deploy"
        / "codex"
        / "dramaclaw-model-catalog.json"
    )
    monkeypatch.setenv("DRAMACLAW_CODEX_MODEL_CATALOG_FILE", str(catalog_path))
    overrides = chat_service._codex_gateway_config_overrides(
        "https://gateway.example/v1/"
    )
    rendered = "\n".join(overrides)

    assert (
        'model_providers.dramaclaw_gateway.base_url="https://gateway.example/v1"'
        in overrides
    )
    assert 'model_providers.dramaclaw_gateway.wire_api="responses"' in overrides
    assert (
        "model_providers.dramaclaw_gateway.experimental_bearer_token="
        '"dramaclaw-codex-per-turn-placeholder"' in overrides
    )
    assert "features.apps=false" in overrides
    assert "features.hooks=false" in overrides
    assert "features.memories=false" in overrides
    assert "features.multi_agent=false" in overrides
    assert "features.plugins=false" in overrides
    assert "features.shell_tool=false" in overrides
    assert "memories.generate_memories=false" in overrides
    assert "memories.use_memories=false" in overrides
    assert 'model_reasoning_effort="low"' in overrides
    assert 'web_search="disabled"' in overrides
    catalog_override = next(
        item for item in overrides if item.startswith("model_catalog_json=")
    )
    configured_catalog_path = Path(json.loads(catalog_override.split("=", 1)[1]))
    catalog = json.loads(configured_catalog_path.read_text(encoding="utf-8"))
    model = next(
        item for item in catalog["models"] if item["slug"] == "DC-codex-agent-LLM"
    )
    assert model["supports_search_tool"] is True
    assert model["base_instructions"]
    assert model["truncation_policy"] == {"mode": "tokens", "limit": 10000}
    assert "secret-value" not in rendered


def test_codex_gateway_fails_closed_for_incomplete_model_catalog(monkeypatch, tmp_path):
    catalog_path = tmp_path / "models.json"
    catalog_path.write_text(
        json.dumps(
            {
                "models": [
                    {
                        "slug": "DC-codex-agent-LLM",
                        "supports_search_tool": True,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("DRAMACLAW_CODEX_MODEL_CATALOG_FILE", str(catalog_path))

    with pytest.raises(RuntimeError, match="no complete entry"):
        chat_service._codex_gateway_config_overrides("https://gateway.example/v1")


def test_codex_gateway_accepts_operator_catalog_with_tool_search_disabled(
    monkeypatch, tmp_path
):
    bundled = (
        Path(chat_service.__file__).resolve().parents[3]
        / "deploy"
        / "codex"
        / "dramaclaw-model-catalog.json"
    )
    catalog = json.loads(bundled.read_text(encoding="utf-8"))
    catalog["models"][0]["supports_search_tool"] = False
    catalog_path = tmp_path / "models.json"
    catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
    monkeypatch.setenv("DRAMACLAW_CODEX_MODEL_CATALOG_FILE", str(catalog_path))

    overrides = chat_service._codex_gateway_config_overrides(
        "https://gateway.example/v1"
    )

    catalog_override = next(
        item for item in overrides if item.startswith("model_catalog_json=")
    )
    assert Path(json.loads(catalog_override.split("=", 1)[1])) == catalog_path


def test_default_codex_gateway_enables_native_tool_search(monkeypatch):
    bundled = (
        Path(chat_service.__file__).resolve().parents[3]
        / "deploy"
        / "codex"
        / "dramaclaw-model-catalog.json"
    )
    monkeypatch.setenv("DRAMACLAW_CODEX_MODEL_CATALOG_FILE", str(bundled))

    overrides = chat_service._codex_gateway_config_overrides(
        "https://gateway.example/v1"
    )

    catalog_override = next(
        item for item in overrides if item.startswith("model_catalog_json=")
    )
    configured_path = Path(json.loads(catalog_override.split("=", 1)[1]))
    configured_catalog = json.loads(configured_path.read_text(encoding="utf-8"))

    assert configured_path == bundled
    assert {
        model["slug"]: model["supports_search_tool"]
        for model in configured_catalog["models"]
    } == {"DC-codex-agent-LLM": True, "brainclaw": True}


def test_one_bundled_codex_catalog_serves_every_turn(monkeypatch):
    catalog_dir = Path(chat_service.__file__).resolve().parents[3] / "deploy" / "codex"
    monkeypatch.delenv("DRAMACLAW_CODEX_MODEL_CATALOG_FILE", raising=False)

    overrides = chat_service._codex_gateway_config_overrides(
        "https://gateway.example/v1"
    )

    catalog_override = next(
        item for item in overrides if item.startswith("model_catalog_json=")
    )
    configured_path = Path(json.loads(catalog_override.split("=", 1)[1]))

    # A second catalog would let turns disagree about the node-level App
    # Server configuration, which the shared runtime rejects.
    assert sorted(path.name for path in catalog_dir.glob("*catalog*.json")) == [
        "dramaclaw-model-catalog.json"
    ]
    assert configured_path == catalog_dir / "dramaclaw-model-catalog.json"


def test_third_party_agent_model_catalog_entry_keeps_tool_search_off(
    monkeypatch, tmp_path
):
    from novelvideo import config as app_config
    from novelvideo.model_gateway_settings import AGENT_LLM_MODE_THIRD_PARTY

    monkeypatch.delenv("DRAMACLAW_CODEX_MODEL_CATALOG_FILE", raising=False)
    monkeypatch.setattr("novelvideo.shared.runtime_env.is_ce_effective", lambda: True)
    monkeypatch.setattr(
        "novelvideo.model_gateway_settings.get_effective_agent_llm_config",
        lambda: SimpleNamespace(
            mode=AGENT_LLM_MODE_THIRD_PARTY, model="vendor-model", is_brainclaw=False
        ),
    )
    monkeypatch.setattr(app_config, "STATE_DIR", str(tmp_path))

    overrides = chat_service._codex_gateway_config_overrides(
        "https://gateway.example/v1"
    )

    catalog_override = next(
        item for item in overrides if item.startswith("model_catalog_json=")
    )
    catalog = json.loads(
        Path(json.loads(catalog_override.split("=", 1)[1])).read_text(encoding="utf-8")
    )
    entry = next(item for item in catalog["models"] if item["slug"] == "vendor-model")
    # The request goes straight to a relay the user configured. A relay that
    # does not implement Responses tool_search rejects every turn, so the
    # generated entry sends concrete MCP tools, which any relay accepts.
    assert entry["supports_search_tool"] is False
    bundled = {
        item["slug"]: item["supports_search_tool"]
        for item in catalog["models"]
        if item["slug"] != "vendor-model"
    }
    assert bundled == {"DC-codex-agent-LLM": True, "brainclaw": True}


def test_codex_gateway_reasoning_effort_is_configurable(monkeypatch):
    monkeypatch.setenv("CODEX_REASONING_EFFORT", "high")

    overrides = chat_service._codex_gateway_config_overrides(
        "https://gateway.example/v1"
    )

    assert 'model_reasoning_effort="high"' in overrides


def test_codex_gateway_rejects_invalid_reasoning_effort(monkeypatch):
    monkeypatch.setenv("CODEX_REASONING_EFFORT", "disabled")

    with pytest.raises(RuntimeError, match="Unsupported CODEX_REASONING_EFFORT"):
        chat_service._codex_gateway_config_overrides("https://gateway.example/v1")


def test_codex_env_uses_effective_gateway_and_isolates_codex_home(
    monkeypatch, tmp_path
):
    monkeypatch.delenv("DRAMACLAW_ROOT", raising=False)
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv(
        "DRAMACLAW_CODEX_HOME", str(tmp_path / "state" / ".codex-app-server")
    )
    monkeypatch.setattr(
        "novelvideo.chat.hermes_workspace.effective_gateway_credentials",
        lambda: ("secret-value", "https://gateway.example/v1"),
    )

    from novelvideo import config
    monkeypatch.setattr(config, "OUTPUT_DIR", str(tmp_path / "authoritative-output"))
    monkeypatch.delenv("NOVELVIDEO_OUTPUT_DIR", raising=False)
    project_state = tmp_path / "ee-project-state"
    env = chat_service._build_codex_env(
        "admin",
        "project-a",
        "agent-token",
        turn_id="turn-a",
        project_state_dir=project_state,
        agent_token_file=project_state / "turn.token",
    )

    assert env["NOVELVIDEO_OUTPUT_DIR"] == str(tmp_path / "authoritative-output")
    assert env["DRAMACLAW_ROOT"] == str(chat_service._repo_root())
    for name, server in chat_service._dramaclaw_mcp_servers("freezone_canvas").items():
        if name == "dramaclaw_interactive_story":
            continue  # This HTTP-only MCP has no filesystem asset tools.
        assert "NOVELVIDEO_OUTPUT_DIR" in server["env_vars"]
    assert env["CODEX_HOME"] == str(tmp_path / "state" / ".codex-app-server")
    assert env["DRAMACLAW_AGENT_SCOPE"] == "project"
    assert env["SUPERTALE_AGENT_SCOPE"] == "project"
    assert env["DRAMACLAW_AGENT_PROFILE"] == "main"
    assert env["DRAMACLAW_TOOL_MODE"] == "default"
    assert env["DRAMACLAW_TURN_ID"] == "turn-a"
    assert env["DRAMACLAW_SKILLS_DIR"].endswith(
        "/agents/codex/workspaces/main-0d6e4079e367/.agents/skills"
    )
    assert "DRAMACLAW_AGENT_TOKEN" not in env
    assert env["DRAMACLAW_AGENT_TOKEN_FILE"] == str(project_state / "turn.token")
    assert "DRAMACLAW_CANVAS_ID" not in env
    assert "DRAMACLAW_CODEX_GATEWAY_API_KEY" not in env
    assert "NEWAPI_API_KEY" not in env
    assert "OPENAI_API_KEY" not in env
    assert env["DRAMACLAW_CODEX_GATEWAY_BASE_URL"] == ("https://gateway.example/v1")

    monkeypatch.setenv("DRAMACLAW_ROOT", str(tmp_path / "reviewed-resource-root"))
    freezone_env = chat_service._build_codex_env(
        "admin",
        "project-a",
        "agent-token",
        agent_profile="freezone:agent-2",
        tool_mode="freezone_canvas",
        canvas_id="canvas-a",
        project_state_dir=project_state,
    )
    assert freezone_env["DRAMACLAW_TOOL_MODE"] == "freezone_canvas"
    assert freezone_env["DRAMACLAW_ROOT"] == str(tmp_path / "reviewed-resource-root")
    assert freezone_env["DRAMACLAW_CANVAS_ID"] == "canvas-a"
    assert freezone_env["DRAMACLAW_AGENT_PROFILE"] == "freezone:agent-2"
    assert Path(freezone_env["DRAMACLAW_CANVAS_COMMAND_BRIDGE_DIR"]).is_relative_to(project_state)
    assert freezone_env["DRAMACLAW_EXTERNAL_MCP"] == "1"
    assert freezone_env["DRAMACLAW_CANVAS_COMMAND_BRIDGE_DIR"].endswith(
        "supertale_canvas_command_bridge/freezone_agent-2"
    )


@pytest.mark.parametrize("tool_url", ["  http://api.example.test:8780/  ", "  ", None])
def test_codex_tool_api_url(monkeypatch, tmp_path, tool_url):
    api_url = "http://127.0.0.1:9876"
    monkeypatch.setenv("DRAMACLAW_API_URL", api_url)
    if tool_url is None:
        monkeypatch.delenv("DRAMACLAW_CODEX_TOOL_API_URL", raising=False)
    else:
        monkeypatch.setenv("DRAMACLAW_CODEX_TOOL_API_URL", tool_url)
    monkeypatch.setattr(chat_service, "ensure_user_codex_workspace", lambda *a, **kw: (tmp_path, tmp_path))
    monkeypatch.setattr(chat_service, "_codex_turn_gateway_credentials",
                        lambda *_: ("test-only", "https://gateway.example/v1"))

    env = chat_service._build_codex_env("alice", "")

    expected = "http://api.example.test:8780" if tool_url and tool_url.strip() else api_url
    assert env["DRAMACLAW_API_URL"] == env["SUPERTALE_API_URL"] == expected
    assert chat_service._load_api_url() == api_url


def test_wheel_codex_env_preserves_mcp_runtime_plugin_fallback(monkeypatch, tmp_path):
    from novelvideo.chat import dramaclaw_mcp

    installed = tmp_path / "lib" / "python3.12" / "site-packages" / "novelvideo" / "chat"
    monkeypatch.setattr(chat_service, "__file__", str(installed / "service.py"))
    monkeypatch.setattr(dramaclaw_mcp, "__file__", str(installed / "dramaclaw_mcp.py"))
    monkeypatch.delenv("DRAMACLAW_ROOT", raising=False)
    runtime = tmp_path / "app"
    monkeypatch.setattr(dramaclaw_mcp, "_FIXED_RUNTIME_ROOT", runtime)
    monkeypatch.setattr(chat_service, "ensure_user_codex_workspace",
                        lambda *a, **kw: (tmp_path / "workspace", tmp_path / "home"))
    monkeypatch.setattr(chat_service, "_codex_turn_gateway_credentials",
                        lambda *_: ("test-only", "https://gateway.example/v1"))

    env = chat_service._build_codex_env("alice", "")
    assert "DRAMACLAW_ROOT" not in env
    for name in ("dramaclaw", "freezone"):
        plugin = runtime / ".hermes" / "plugins" / name / "__init__.py"
        plugin.parent.mkdir(parents=True)
        plugin.touch()
        assert dramaclaw_mcp._plugin_path(name) == plugin


def test_codex_freezone_env_fails_closed_when_canvas_bridge_is_unavailable(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(
        "novelvideo.chat.hermes_workspace.ensure_user_hermes_workspace",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            RuntimeError("bridge unavailable")
        ),
    )

    with pytest.raises(RuntimeError, match="bridge unavailable"):
        chat_service._build_codex_env(
            "admin",
            "project-a",
            agent_profile="freezone:agent-2",
            tool_mode="freezone_canvas",
            canvas_id="canvas-a",
        )


def test_codex_turn_gateway_credentials_reject_foreign_origin(monkeypatch):
    monkeypatch.setattr("novelvideo.shared.runtime_env.is_ce_effective", lambda: False)
    monkeypatch.setattr(
        "novelvideo.chat.hermes_workspace.effective_gateway_credentials",
        lambda: ("node-key", "https://gateway.example/v1"),
    )
    authorization = SimpleNamespace(
        credential=SimpleNamespace(
            api_key="turn-key",
            base_url="https://foreign.example/v1",
        )
    )

    from novelvideo.chat.hermes_pool import GatewayOriginMismatch

    with pytest.raises(GatewayOriginMismatch, match="different gateway origin"):
        chat_service._codex_turn_gateway_credentials(authorization)


def test_codex_turn_gateway_credentials_use_authorized_key(monkeypatch):
    monkeypatch.setattr("novelvideo.shared.runtime_env.is_ce_effective", lambda: False)
    monkeypatch.setattr(
        "novelvideo.chat.hermes_workspace.effective_gateway_credentials",
        lambda: ("node-key", "https://gateway.example/v1"),
    )
    authorization = SimpleNamespace(
        credential=SimpleNamespace(
            api_key="turn-key",
            base_url="https://gateway.example/another-path",
        )
    )

    assert chat_service._codex_turn_gateway_credentials(authorization) == (
        "turn-key",
        "https://gateway.example/v1",
    )


def test_ce_codex_turn_gateway_credentials_use_current_sqlite_config(monkeypatch):
    monkeypatch.setattr("novelvideo.shared.runtime_env.is_ce_effective", lambda: True)
    monkeypatch.setattr(
        "novelvideo.chat.hermes_workspace.effective_gateway_credentials",
        lambda: ("sqlite-key", "https://ce-gateway.example/v1"),
    )
    stale_ee_authorization = SimpleNamespace(
        credential=SimpleNamespace(
            api_key="stale-channel-key",
            base_url="https://foreign.example/v1",
        )
    )

    assert chat_service._codex_turn_gateway_credentials(stale_ee_authorization) == (
        "sqlite-key",
        "https://ce-gateway.example/v1",
    )


def test_codex_node_runtime_does_not_inherit_project_authority():
    from novelvideo.chat.codex_app_server import _node_process_env

    node_env = _node_process_env(
        {
            "CODEX_HOME": "/state/.codex-app-server",
            "DRAMACLAW_AGENT_TOKEN": "project-token",
            "DRAMACLAW_PROJECT_ID": "project-a",
            "DRAMACLAW_PROJECT_STATE_DIR": "/state/project-a",
            "ST_ORG_GATEWAY_API_KEY": "organization-token",
            "DRAMACLAW_CODEX_GATEWAY_API_KEY": "node-gateway-token",
            "NEWAPI_API_KEY": "newapi-token",
            "OPENAI_API_KEY": "openai-token",
            "UNLISTED_PROVIDER_SECRET": "must-not-cross-node-boundary",
            "PATH": "/usr/local/bin:/usr/bin",
            "DRAMACLAW_CODEX_GATEWAY_BASE_URL": "https://gateway.example/v1",
        }
    )

    assert node_env == {
        "CODEX_HOME": "/state/.codex-app-server",
        "DRAMACLAW_CODEX_GATEWAY_BASE_URL": "https://gateway.example/v1",
        "PATH": "/usr/local/bin:/usr/bin",
    }


def test_codex_model_defaults_to_gateway_alias(monkeypatch):
    monkeypatch.setattr("novelvideo.shared.runtime_env.is_ce_effective", lambda: False)
    monkeypatch.delenv("CODEX_MODEL", raising=False)

    assert chat_service._codex_model() == "DC-codex-agent-LLM"


def test_ce_codex_model_sends_brainclaw_only_for_custom_brainclaw_mode(monkeypatch):
    monkeypatch.setattr("novelvideo.shared.runtime_env.is_ce_effective", lambda: True)
    monkeypatch.setattr(
        "novelvideo.model_gateway_settings.get_effective_llm_config",
        lambda: SimpleNamespace(mode="relayclaw_brainclaw", is_brainclaw=True),
    )
    monkeypatch.setenv("CODEX_MODEL", "must-not-control-ce")

    assert chat_service._codex_model() == "brainclaw"


@pytest.mark.parametrize("mode", ["official", "hybrid"])
def test_ce_codex_model_keeps_dc_alias_for_official_and_hybrid(monkeypatch, mode):
    """Official / Hybrid send the gateway alias; RelayClaw decides what serves it."""
    monkeypatch.setattr("novelvideo.shared.runtime_env.is_ce_effective", lambda: True)
    monkeypatch.setattr(
        "novelvideo.model_gateway_settings.get_effective_llm_config",
        lambda: SimpleNamespace(mode=mode, is_brainclaw=True),
    )
    monkeypatch.setenv("CODEX_MODEL", "must-not-control-ce")

    assert chat_service._codex_model() == "DC-codex-agent-LLM"


def test_ce_codex_model_keeps_dc_alias_in_sqlite_advanced_mode(monkeypatch):
    monkeypatch.setattr("novelvideo.shared.runtime_env.is_ce_effective", lambda: True)
    monkeypatch.setattr(
        "novelvideo.model_gateway_settings.get_effective_llm_config",
        lambda: SimpleNamespace(mode="advanced", is_brainclaw=False),
    )
    monkeypatch.setenv("CODEX_MODEL", "must-not-control-ce")

    assert chat_service._codex_model() == "DC-codex-agent-LLM"


@pytest.mark.parametrize("model", ["DC-codex-agent-LLM", "brainclaw"])
def test_bundled_catalog_covers_every_ce_codex_model(monkeypatch, model):
    """Every model _codex_model() can return must have a complete catalog entry,
    otherwise Codex refuses to start (the Official-mode failure behind #517)."""
    catalog_path = (
        Path(chat_service.__file__).resolve().parents[3]
        / "deploy"
        / "codex"
        / "dramaclaw-model-catalog.json"
    )
    monkeypatch.setenv("DRAMACLAW_CODEX_MODEL_CATALOG_FILE", str(catalog_path))
    monkeypatch.setattr(chat_service, "_codex_model", lambda: model)

    overrides = chat_service._codex_gateway_config_overrides(
        "https://gateway.example/v1"
    )

    assert any(item.startswith("model_catalog_json=") for item in overrides)


def test_ee_codex_model_uses_environment(monkeypatch):
    monkeypatch.setattr("novelvideo.shared.runtime_env.is_ce_effective", lambda: False)
    monkeypatch.setenv("CODEX_MODEL", "DC-ee-codex-LLM")

    assert chat_service._codex_model() == "DC-ee-codex-LLM"


@pytest.mark.parametrize(
    "setting", ["DRAMACLAW_CHAT_BACKEND", "SUPERTALE_CHAT_BACKEND"]
)
def test_retired_hermes_is_rejected_without_probing_or_installing(monkeypatch, setting):
    from novelvideo.chat.codex_app_server import CodexRuntimeError

    monkeypatch.delenv("DRAMACLAW_CHAT_BACKEND", raising=False)
    monkeypatch.delenv("SUPERTALE_CHAT_BACKEND", raising=False)
    monkeypatch.setenv(setting, "hermes")
    monkeypatch.setattr(
        chat_service,
        "is_hermes_backend_available",
        lambda: pytest.fail("A retired runtime must not be probed"),
    )
    with pytest.raises(CodexRuntimeError, match="Hermes runtime has been retired"):
        chat_service._chat_backend()
    assert chat_service.is_chat_backend_available() is False


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["hermes", " Hermes "])
async def test_explicit_turn_override_cannot_revive_hermes(monkeypatch, backend):
    from novelvideo.chat.codex_app_server import CodexRuntimeError

    monkeypatch.setattr(
        chat_service,
        "_stream_assistant_reply_hermes",
        lambda *args, **kwargs: pytest.fail("Retired adapter must not start"),
    )
    with pytest.raises(CodexRuntimeError, match="Hermes runtime has been retired"):
        await chat_service.stream_assistant_reply(
            "admin", "project-a", "hello", None, backend=backend
        )


@pytest.mark.asyncio
async def test_home_chat_does_not_fall_back_to_hermes_for_another_backend(monkeypatch):
    from novelvideo.chat.codex_app_server import CodexRuntimeError

    monkeypatch.setattr(chat_service, "get_chat_backend_name", lambda: "claude")
    with pytest.raises(CodexRuntimeError, match="Home chat requires"):
        await chat_routes._stream_home_turn(
            websocket=None,
            user={},
            username="admin",
            scope=ChatScope(kind="home"),
            text="hello",
            attachments=[],
            turn_id="turn-a",
        )


def test_explicit_codex_does_not_fallback_when_unavailable(monkeypatch):
    monkeypatch.setenv("DRAMACLAW_CHAT_BACKEND", "codex")
    monkeypatch.delenv("SUPERTALE_CHAT_BACKEND", raising=False)
    monkeypatch.setattr(chat_service, "is_codex_backend_available", lambda: False)
    monkeypatch.setattr(chat_service, "is_hermes_backend_available", lambda: True)
    monkeypatch.setattr(chat_service, "is_claude_backend_available", lambda: True)

    with pytest.raises(RuntimeError, match="DRAMACLAW_CHAT_BACKEND=codex requested"):
        chat_service._chat_backend()


def test_chat_backend_defaults_to_codex_app_server(monkeypatch):
    monkeypatch.delenv("DRAMACLAW_CHAT_BACKEND", raising=False)
    monkeypatch.delenv("SUPERTALE_CHAT_BACKEND", raising=False)
    monkeypatch.setattr(chat_service, "is_codex_backend_available", lambda: True)
    monkeypatch.setattr(chat_service, "is_hermes_backend_available", lambda: True)
    monkeypatch.setattr(chat_service, "is_claude_backend_available", lambda: True)

    assert chat_service._chat_backend() == "codex"


def test_default_codex_does_not_fallback_when_unavailable(monkeypatch):
    monkeypatch.delenv("DRAMACLAW_CHAT_BACKEND", raising=False)
    monkeypatch.delenv("SUPERTALE_CHAT_BACKEND", raising=False)
    monkeypatch.setattr(chat_service, "is_codex_backend_available", lambda: False)
    monkeypatch.setattr(chat_service, "is_hermes_backend_available", lambda: True)
    monkeypatch.setattr(chat_service, "is_claude_backend_available", lambda: True)

    with pytest.raises(RuntimeError, match="Codex is unavailable"):
        chat_service._chat_backend()


def test_codex_backend_rejects_unsafe_sdk_runtime_by_default(monkeypatch):
    monkeypatch.delenv("CODEX_BIN", raising=False)
    monkeypatch.setattr(
        chat_service.importlib.util,
        "find_spec",
        lambda name: object() if name == "openai_codex" else None,
    )

    assert chat_service._codex_bin_path() is None
    assert chat_service.is_codex_backend_available() is False


def test_codex_backend_validates_explicit_binary(monkeypatch, tmp_path):
    missing_bin = tmp_path / "missing-codex"
    monkeypatch.setenv("CODEX_BIN", str(missing_bin))
    monkeypatch.setattr(
        chat_service.importlib.util,
        "find_spec",
        lambda name: object() if name == "openai_codex" else None,
    )

    assert chat_service._codex_bin_path() == missing_bin
    assert chat_service.is_codex_backend_available() is False


@pytest.mark.asyncio
async def test_cancel_interrupts_only_the_users_active_codex_turns(monkeypatch, tmp_path):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path))
    revoked = []

    async def revoke_agent_session(token):
        revoked.append(token)

    monkeypatch.setattr(
        chat_service, "get_auth_session_port",
        lambda: SimpleNamespace(revoke_agent_session=revoke_agent_session),
    )
    calls = []
    monkeypatch.setattr(chat_service, "interrupt_live_codex_turn",
                        lambda thread, turn: calls.append((thread, turn)) or True)
    for user, scope, thread, turn in [("alice", "a", "thread-a", "turn-a"),
                                       ("alice", "b", "thread-b", "turn-b"),
                                       ("bob", "c", "thread-c", "turn-c")]:
        token_file = tmp_path / f"token-{scope}"
        token_file.write_text(f"token-{scope}", encoding="utf-8")
        chat_service._set_active_codex_turn(user, scope, {
            "thread_id": thread, "turn_id": turn, "token_file": str(token_file),
        })
    assert await chat_service.interrupt_active_codex_turns("alice") is True
    assert sorted(calls) == [("thread-a", "turn-a"), ("thread-b", "turn-b")]
    assert sorted(revoked) == ["token-a", "token-b"]
    assert not (tmp_path / "token-a").exists()
    assert not (tmp_path / "token-b").exists()
    assert (tmp_path / "token-c").exists()


@pytest.mark.asyncio
async def test_cancel_interrupts_only_the_exact_codex_scope_and_business_turn(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path))
    revoked = []

    async def revoke_agent_session(token):
        revoked.append(token)

    monkeypatch.setattr(
        chat_service, "get_auth_session_port",
        lambda: SimpleNamespace(revoke_agent_session=revoke_agent_session),
    )
    calls = []
    monkeypatch.setattr(chat_service, "interrupt_live_codex_turn",
                        lambda thread, turn: calls.append((thread, turn)) or True)
    for scope in ("a", "b"):
        token_file = tmp_path / f"token-{scope}"
        token_file.write_text(f"token-{scope}", encoding="utf-8")
        chat_service._set_active_codex_turn("alice", scope, {
            "thread_id": f"thread-{scope}", "turn_id": f"runtime-{scope}",
            "business_turn_id": f"business-{scope}",
            "token_file": str(token_file),
        })
    assert await chat_service.interrupt_active_codex_turn("alice", "a", "business-a") is True
    assert calls == [("thread-a", "runtime-a")]
    assert revoked == ["token-a"]
    assert not (tmp_path / "token-a").exists()
    assert (tmp_path / "token-b").exists()


@pytest.mark.asyncio
async def test_exact_cancel_rejects_a_stale_business_turn_without_interrupting_new_turn(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path))
    revoked = []

    async def revoke_agent_session(token):
        revoked.append(token)

    monkeypatch.setattr(
        chat_service, "get_auth_session_port",
        lambda: SimpleNamespace(revoke_agent_session=revoke_agent_session),
    )
    token_file = tmp_path / "token-new"
    token_file.write_text("token-new", encoding="utf-8")
    chat_service._set_active_codex_turn("alice", "scope-a", {
        "thread_id": "thread-new", "turn_id": "runtime-new",
        "business_turn_id": "business-new",
        "token_file": str(token_file),
    })
    calls = []
    monkeypatch.setattr(chat_service, "interrupt_live_codex_turn",
                        lambda *ids: calls.append(ids) or True)
    assert await chat_service.interrupt_active_codex_turn(
        "alice", "scope-a", "business-old"
    ) is False
    assert calls == []
    assert revoked == []
    assert token_file.exists()


@pytest.mark.asyncio
async def test_exact_cancel_reads_matching_business_turn_from_other_worker(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    scope = chat_service._codex_scope_key(
        "project-a", agent_profile="freezone:main", canvas_id="canvas-a"
    )
    chat_service._set_active_codex_turn(
        "alice", scope, {
            "thread_id": "thread-a", "turn_id": "runtime-a", "business_turn_id": "business-a"
        }
    )
    calls = []
    monkeypatch.setattr(chat_service, "interrupt_live_codex_turn", lambda *_: False)
    monkeypatch.setattr(
        chat_service,
        "_control_codex_thread",
        lambda operation, thread_id, turn_id=None: calls.append(
            (operation, thread_id, turn_id)
        )
        or True,
    )

    assert (
        await chat_service.interrupt_active_codex_turn(
            "alice", scope, "business-a"
        )
        is True
    )
    assert calls == [("interrupt", "thread-a", "runtime-a")]


@pytest.mark.asyncio
async def test_cancel_reads_active_codex_turns_from_other_worker(monkeypatch, tmp_path):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    chat_service._set_active_codex_turn(
        "alice", "project:project-a", {"thread_id": "thread-a", "turn_id": "turn-a"}
    )
    calls = []
    monkeypatch.setattr(chat_service, "interrupt_live_codex_turn", lambda *_: False)
    monkeypatch.setattr(
        chat_service,
        "_control_codex_thread",
        lambda operation, thread_id, turn_id=None: calls.append(
            (operation, thread_id, turn_id)
        )
        or True,
    )

    assert await chat_service.interrupt_active_codex_turns("alice") is True
    assert calls == [("interrupt", "thread-a", "turn-a")]


def test_active_codex_turn_registry_keeps_mainline_and_freezone_scopes_separate(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    mainline = chat_service._codex_scope_key("project-a")
    freezone = chat_service._codex_scope_key(
        "project-a",
        agent_profile="freezone:agent-2",
        canvas_id="canvas-a",
    )

    chat_service._set_active_codex_turn(
        "alice", mainline, {"thread_id": "thread-mainline", "turn_id": "turn-mainline"}
    )
    chat_service._set_active_codex_turn(
        "alice", freezone, {"thread_id": "thread-freezone", "turn_id": "turn-freezone"}
    )
    chat_service._set_active_codex_turn("alice", freezone, None)

    assert chat_service._load_active_codex_turns("alice") == {
        mainline: {
            "thread_id": "thread-mainline",
            "turn_id": "turn-mainline",
        }
    }


@pytest.mark.asyncio
async def test_interrupt_chat_turn_uses_captured_backend(monkeypatch):
    monkeypatch.setattr(
        chat_service,
        "_chat_backend",
        lambda: (_ for _ in ()).throw(AssertionError("must not re-read backend")),
    )
    monkeypatch.setattr(chat_service, "interrupt_live_codex_turn", lambda *_: True)

    assert await chat_service.interrupt_chat_turn(
        "alice",
        "project-a",
        "thread-a",
        "turn-a",
        backend="codex",
    )


def test_chat_run_lock_is_user_scoped(monkeypatch, tmp_path):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("NOVELVIDEO_OUTPUT_DIR", str(tmp_path / "output"))

    lock_id = chat_service._acquire_chat_run_lock("admin", "project-a")
    try:
        with pytest.raises(RuntimeError, match="当前用户已有 AI 对话"):
            chat_service._acquire_chat_run_lock("admin", "project-b")
    finally:
        chat_service._release_chat_run_lock("admin", "project-a", lock_id)

    next_lock_id = chat_service._acquire_chat_run_lock("admin", "project-b")
    chat_service._release_chat_run_lock("admin", "project-b", next_lock_id)


def test_freezone_chat_run_lock_is_agent_scoped(monkeypatch, tmp_path):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))

    first_scope = ChatScope(
        kind="project",
        id="project-a",
        surface="freezone",
        canvas_id="canvas-a",
        agent_id="agent-1",
    )
    second_scope = ChatScope(
        kind="project",
        id="project-a",
        surface="freezone",
        canvas_id="canvas-a",
        agent_id="agent-2",
    )
    first_lock_project = chat_service._chat_run_lock_project_for_turn(
        "project-a",
        tool_mode="freezone_canvas",
        store_scope=first_scope,
    )
    second_lock_project = chat_service._chat_run_lock_project_for_turn(
        "project-a",
        tool_mode="freezone_canvas",
        store_scope=second_scope,
    )

    first_lock_id = chat_service._acquire_chat_run_lock("admin", first_lock_project)
    try:
        second_lock_id = chat_service._acquire_chat_run_lock(
            "admin", second_lock_project
        )
        chat_service._release_chat_run_lock(
            "admin", second_lock_project, second_lock_id
        )
    finally:
        chat_service._release_chat_run_lock("admin", first_lock_project, first_lock_id)


def test_director_chat_run_lock_remains_project_scoped(monkeypatch, tmp_path):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))

    lock_project = chat_service._chat_run_lock_project_for_turn(
        "project-a",
        tool_mode="default",
        store_scope=ChatScope(
            kind="project",
            id="project-a",
            surface="director",
            agent_id="agent-2",
        ),
    )

    assert lock_project == "project-a"


def test_chat_run_lock_uses_named_agent_locks_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))

    lock_path = chat_service._chat_run_lock_path("admin", "project-a")

    assert lock_path.parent == tmp_path / "state" / "admin" / "chat_agent_locks"
    assert lock_path.name.endswith(".lock")


@pytest.mark.anyio
async def test_reingest_confirmation_reply_bypasses_agent_backend(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(
        chat_service,
        "_chat_backend",
        lambda: pytest.fail("reingest confirmation should not call the agent backend"),
    )
    events = []

    async def on_event(event):
        events.append(event)

    result = await chat_service.stream_assistant_reply(
        "admin",
        "project-a",
        """创建视频

[DRAMACLAW_REINGEST_CONFIRMATION]
stage: choose_overwrite
dramaclaw_project_id: project-a
filename: novel.docx
[/DRAMACLAW_REINGEST_CONFIRMATION]""",
        on_event,
    )

    assert "当前项目已有摄入内容" in result["content"]
    assert "覆盖" in result["content"]
    assert "新建项目" not in result["content"]
    assert [event["type"] for event in events] == ["assistant_delta", "done"]


@pytest.mark.anyio
async def test_reingest_final_confirmation_reply_bypasses_agent_backend(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(
        chat_service,
        "_chat_backend",
        lambda: pytest.fail("reingest confirmation should not call the agent backend"),
    )

    async def on_event(event):
        pass

    result = await chat_service.stream_assistant_reply(
        "admin",
        "project-a",
        """覆盖

[DRAMACLAW_REINGEST_CONFIRMATION]
stage: confirm_clear
dramaclaw_project_id: project-a
filename: novel.docx
[/DRAMACLAW_REINGEST_CONFIRMATION]""",
        on_event,
    )

    assert "会清空/重建当前项目已有角色" in result["content"]
    assert "确定" in result["content"]
    assert "新建项目" not in result["content"]


def test_prompt_injects_json_render_contract(monkeypatch, tmp_path):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))

    prompt = chat_service._prompt_with_user_context(
        "admin",
        "project-a",
        "查看肖像图片，用 json-render 显示",
    )

    assert "[RENDERING_CONTRACT]" in prompt
    assert "才需要调用对应的 DramaClaw 展示工具" in prompt
    assert "不要向用户解释内部渲染格式、渲染机制、工具调用过程或工具名" in prompt
    assert "不要用文字列表、文件名列表、Beat 名称列表或 URL 列表替代媒体展示" in prompt
    assert "必须调用对应展示工具" in prompt
    assert "若没有工具返回的可展示媒体，只说明当前暂无可展示媒体" in prompt
    assert "后端会自动把工具结果渲染为 json-render" not in prompt
    assert "不要手写、复制或粘贴 <ui-spec> JSON" not in prompt
    assert "dramaclaw_get_character_media" in prompt
    assert "dramaclaw_get_sketches" in prompt
    assert "dramaclaw_get_scene_images" in prompt
    assert "dramaclaw_get_episode_media" in prompt
    assert (
        "只有在回复需要展示图片、肖像、身份图、草图、首帧、视频、音频等可视/可播放媒体时"
        in prompt
    )
    assert "media_json" in prompt
    assert "不要猜测、拼接或改写静态资源路径" in prompt
    assert "禁止自行编造 /static/projects/{project_id}/..." in prompt
    assert "portrait_url" in prompt
    assert "image_url" in prompt
    assert "video_url" in prompt
    assert "不要使用 *_path" in prompt
    assert "发送前自检" in prompt
    assert (
        "角色列表、剧集规划、项目进度、任务状态、脚本/beat 摘要、表格、长篇正文、普通结构化说明默认使用 markdown"
        in prompt
    )
    assert "不要为纯文本、进度、脚本、表格、角色/剧集清单调用媒体展示工具" in prompt
    assert "[USER_PREFERENCES]" not in prompt
    assert "reused across projects" not in prompt
    assert not (tmp_path / "state" / "admin" / "preferences.md").exists()
    assert prompt.rstrip().endswith("查看肖像图片，用 json-render 显示")


def test_prompt_injects_one_step_execution_hint_for_explicit_continuation(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))

    prompt = chat_service._prompt_with_user_context(
        "admin",
        "project-a",
        "下一步",
        route_prompt="下一步",
    )

    assert "[DRAMACLAW_CONTINUATION]" in prompt
    assert "start exactly one matching write" in prompt
    assert "dramaclaw_render_first_frames" in prompt
    assert "Do not reread identical status" in prompt
    assert prompt.rstrip().endswith("下一步")


def test_prompt_does_not_treat_continuation_question_as_write_authorization(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))

    prompt = chat_service._prompt_with_user_context(
        "admin",
        "project-a",
        "为什么点击下一步不能继续？",
        route_prompt="为什么点击下一步不能继续？",
    )

    assert "[DRAMACLAW_CONTINUATION]" not in prompt


def test_prompt_does_not_inject_mainline_continuation_into_freezone(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))

    prompt = chat_service._prompt_with_user_context(
        "admin",
        "project-a",
        "下一步",
        tool_mode="freezone_canvas",
        route_prompt="下一步",
    )

    assert "[DRAMACLAW_CONTINUATION]" not in prompt


def test_freezone_prompt_allows_creative_ideation_canvas_framework_without_mainline_generation(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))

    prompt = chat_service._prompt_with_user_context(
        "admin",
        "project-a",
        "我想做个公益短片没思路",
        tool_mode="freezone_canvas",
        surface_context={"freezone_canvas_id": "canvas-a"},
    )

    assert "creative ideas into working canvas material" in prompt
    assert "answer in chat" in chat_service._CODEX_FREEZONE_DEVELOPER_INSTRUCTIONS
    assert (
        "do not call a canvas write tool merely because"
        in chat_service._CODEX_FREEZONE_DEVELOPER_INSTRUCTIONS
    )
    assert "answer in chat" not in chat_service._FREEZONE_CANVAS_ASSISTANT_INSTRUCTIONS
    assert "command catalog" in prompt
    assert "node create schema" in prompt
    assert "link type catalog" in prompt
    assert (
        "feeding an audioNode must\n  use prompt_for, never context_for" in prompt
    )
    assert "call a Freezone write tool" in prompt
    assert "first assistant output MUST be that" in prompt
    assert "Skill/catalog reads required by the next rule" in prompt
    assert "prose first" in prompt
    assert "matching single-operation write tool" in prompt
    assert "successful same-turn frontend write result" in prompt
    assert "Validate" in prompt
    assert "batch only for several ordinary non-workflow" in prompt
    assert "freezone_prepare_workflow_plan_draft once" in prompt
    assert "not a Workflow catalog `skill_id`" in prompt
    assert "Do not ask for a second “创建并运行” confirmation" in prompt
    assert "Workflows bound to story targets must explicitly include `run_after_create`" in prompt
    assert "A terse confirmation such as “可以” or “确认” inherits" in prompt
    assert "the write tool creates it" in prompt
    assert "Never\n  use the host's built-in request_user_input" in prompt
    assert "canvas video/audio/composition nodes" in prompt
    assert "videoComposeNode is terminal" in prompt
    assert "never connect planning text or prompts to it" in prompt
    assert "Do not start, mutate, or use" in prompt
    assert "DramaClaw mainline production tools" in prompt
    assert "[RENDERING_CONTRACT]" not in prompt
    assert "dramaclaw_get_episode_media" not in prompt
    assert "do not generate/plan scripts" not in prompt


def test_freezone_prompt_defaults_canvas_execution_mode_to_manual_confirmation(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))

    prompt = chat_service._prompt_with_user_context(
        "admin",
        "project-a",
        "生成一张图片",
        tool_mode="freezone_canvas",
        surface_context={"freezone_canvas_id": "canvas-a"},
    )

    assert "[FREEZONE_CANVAS_EXECUTION_MODE]" in prompt
    assert "mode: manual_confirm" in prompt
    assert "Do not ask a preliminary image/video parameter clarification" in prompt
    assert "approval card is where the user reviews and adjusts" in prompt


@pytest.mark.parametrize("locale", ["vi", "zh", "en", "pt", "ko"])
def test_freezone_turn_includes_ui_locale_with_foreign_language_brief(locale):
    prompt = chat_service._prompt_with_user_context(
        "admin", "project-a", "Brief bilingue pour une publicité",
        tool_mode="freezone_canvas", surface_context={"ui_locale": locale},
    )
    assert f"ui_locale: {locale}\n" in prompt


@pytest.mark.parametrize("locale", ["zh\nextra-context", "zh" + "-abcdefgh" * 4])
def test_freezone_turn_discards_invalid_ui_locale(locale):
    prompt = chat_service._prompt_with_user_context(
        "admin", "project-a", "Brief bilingue pour une publicité",
        tool_mode="freezone_canvas", surface_context={"ui_locale": locale},
    )
    assert "\nui_locale:" not in prompt
    assert locale not in prompt


def test_freezone_prompt_injects_auto_execute_parameter_policy(monkeypatch, tmp_path):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))

    prompt = chat_service._prompt_with_user_context(
        "admin",
        "project-a",
        "生成一段视频",
        tool_mode="freezone_canvas",
        surface_context={
            "freezone_canvas_id": "canvas-a",
            "canvas_command_execution_mode": "auto_execute",
        },
    )

    assert "mode: auto_execute" in prompt
    assert "ask once before the canvas write" in prompt
    assert "one structured question per missing field" in prompt
    assert "frontend auto-applies it" in prompt
    assert "without asking for another create/run confirmation" in prompt
    assert "never built-in request_user_input" in prompt


def test_codex_freezone_prompt_requires_fresh_parameter_selection_for_each_turn(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))

    prompt = chat_service._prompt_with_user_context(
        "admin",
        "project-a",
        "继续生成视频",
        tool_mode="freezone_canvas",
        surface_context={
            "freezone_canvas_id": "canvas-a",
            "canvas_command_execution_mode": "manual_confirm",
        },
        turn_id="turn-current-123",
        require_generation_parameter_preflight=True,
    )

    assert "generation_parameter_round: turn-current-123" in prompt
    assert "For every new request in this round" in prompt
    assert "Historical clarification answers" in prompt
    assert "they never count as confirmation for this round" in prompt
    assert "never add a system-voice/custom-voice choice" in prompt
    assert "do not ask the user to choose system voice versus custom voice" in prompt
    assert "The normal approval card is still shown" in prompt
    assert "Do not ask a preliminary image/video parameter clarification" not in prompt


def test_freezone_prompt_omits_skill_studio_contract_for_normal_canvas_requests(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))

    prompt = chat_service._prompt_with_user_context(
        "admin",
        "project-a",
        "加一个视频节点",
        tool_mode="freezone_canvas",
        surface_context={"freezone_canvas_id": "canvas-a"},
    )

    assert "[FREEZONE_SKILL_STUDIO]" not in prompt
    assert "freezone_present_agent_catalog_draft" not in prompt


def test_freezone_prompt_routes_skill_studio_by_user_text_not_canvas_context(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))

    prompt = chat_service._prompt_with_user_context(
        "admin",
        "project-a",
        (
            "查看下当前节点详情然后返回ok\n\n"
            "[SUPERTALE_CANVAS_NODE_REFERENCES]\n"
            "node_type: skillNode\n"
            "available_actions: add_next_node, run_skill\n"
            "[/SUPERTALE_CANVAS_NODE_REFERENCES]"
        ),
        tool_mode="freezone_canvas",
        surface_context={"freezone_canvas_id": "canvas-a"},
        route_prompt="查看下当前节点详情然后返回ok",
    )

    assert "[FREEZONE_SKILL_STUDIO]" not in prompt
    assert "freezone_present_agent_catalog_draft" not in prompt
    assert "node_type: skillNode" in prompt
    assert "available_actions: add_next_node, run_skill" in prompt


def test_prompt_keeps_transport_context_out_of_user_message(monkeypatch, tmp_path):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    transport_context = (
        "[SUPERTALE_CANVAS_NODE_REFERENCES]\n"
        "node_type: skillNode\n"
        "available_actions: add_next_node, run_skill\n"
        "[/SUPERTALE_CANVAS_NODE_REFERENCES]"
    )

    prompt = chat_service._prompt_with_user_context(
        "admin",
        "project-a",
        f"你是谁？\n\n{transport_context}",
        tool_mode="freezone_canvas",
        surface_context={"freezone_canvas_id": "canvas-a"},
        route_prompt="你是谁？",
    )

    assert "[DRAMACLAW_EXECUTION_CONTEXT]" in prompt
    assert transport_context in prompt
    assert prompt.index(transport_context) < prompt.index("[USER_MESSAGE]")
    assert prompt.rsplit("[USER_MESSAGE]\n", 1)[1] == "你是谁？"
    assert prompt.count(transport_context) == 1


def test_prompt_preserves_legacy_full_message_without_route_prompt(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    legacy_prompt = "你是谁？\n\n[LEGACY_CONTEXT]\nlarge transport context"

    prompt = chat_service._prompt_with_user_context(
        "admin",
        "project-a",
        legacy_prompt,
    )

    assert "[DRAMACLAW_EXECUTION_CONTEXT]" not in prompt
    assert prompt.rsplit("[USER_MESSAGE]\n", 1)[1] == legacy_prompt


def test_freezone_prompt_includes_clarification_card_rule_for_interactive_questions(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))

    prompt = chat_service._prompt_with_user_context(
        "admin",
        "project-a",
        "你给我提几个问题测试一下我对重庆了解多少",
        tool_mode="freezone_canvas",
        surface_context={"freezone_canvas_id": "canvas-a"},
    )

    assert "Clarification:" in prompt
    assert "freezone_request_user_clarification" in prompt
    assert (
        "not tool fields, node types, link_type, schema, or model parameters" in prompt
    )
    assert "[FREEZONE_SKILL_STUDIO]" not in prompt
    assert "freezone_present_agent_catalog_draft" not in prompt


def test_freezone_prompt_includes_skill_studio_contract_only_for_catalog_intent(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))

    prompt = chat_service._prompt_with_user_context(
        "admin",
        "project-a",
        "帮我创建一个电商详情页 Skill",
        tool_mode="freezone_canvas",
        surface_context={"freezone_canvas_id": "canvas-a"},
    )

    assert "[FREEZONE_SKILL_STUDIO]" in prompt
    assert "freezone_request_user_clarification" in prompt
    assert "freezone_begin_agent_catalog_draft" in prompt
    assert "freezone_patch_agent_catalog_draft" in prompt
    assert "freezone_put_agent_catalog_recipe" in prompt
    assert "freezone_finish_agent_catalog_draft" in prompt
    assert "For local edits, prefer freezone_patch_agent_catalog_draft" in prompt
    assert "Do not regenerate unchanged Recipes" in prompt
    assert (
        "The top-level parameter is patch, not operation, operations, or patches"
        in prompt
    )
    assert 'patch=[{"op":"remove","path":""}]' in prompt
    assert "expected_recipe_count" in prompt
    assert "Use 0 when every Recipe is reused" in prompt
    assert "Do not pass the full Skill/Recipe catalog in one tool call" in prompt
    assert "skill_studio_session_id" in prompt
    assert "Do not claim the Skill or Recipe is saved" in prompt
    assert "Do not ask whether to\n  save the current draft" in prompt
    assert "save_now/save_current/confirm_save" in prompt
    assert (
        "For text Recipes, the current LLM must produce the final deliverable directly"
        in prompt
    )
    assert "For image/video/audio Recipes" in prompt
    assert (
        "planning.planning_notes must start with an executable path summary" in prompt
    )
    assert "planning.conduct_rules must include hard execution rules" in prompt
    assert "Do not include workflow_templates" in prompt
    assert "complete dynamic freezone_workflow_plan.v1" in prompt
    assert "dynamic dependency rules" in prompt
    assert "For text Recipes, do not write the final" not in prompt
    assert "不要自己生成最终内容" not in prompt
    assert "终端生成型" not in prompt
    assert "不要把所有 Recipe 都写成 prompt compiler" not in prompt
    assert "must not emit Freezone canvas commands" in prompt
    assert (
        "All user-visible Skill Studio text must follow the user's current language"
        in prompt
    )
    assert "Do not mix languages casually" in prompt


def test_freezone_prompt_separates_new_skill_from_current_canvas_context(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))

    prompt = chat_service._prompt_with_user_context(
        "admin",
        "project-a",
        "我想做一个制作公益短片的 skill",
        tool_mode="freezone_canvas",
        surface_context={"freezone_canvas_id": "canvas-a"},
    )

    assert "[FREEZONE_SKILL_STUDIO]" in prompt
    assert "new_from_user_brief" in prompt
    assert "current canvas is ambient context, not source evidence" in prompt
    assert "Do not ask whether to preserve current project details" in prompt
    assert (
        "topic/domain, audience/context, artifact scope, style/tone, and workflow granularity"
        in prompt
    )
    assert "distill_from_canvas" in prompt


def test_freezone_prompt_requires_summary_confirmation_for_canvas_workflow_skill(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))

    prompt = chat_service._prompt_with_user_context(
        "admin",
        "project-a",
        "把当前流程保存成 Skill",
        tool_mode="freezone_canvas",
        surface_context={"freezone_canvas_id": "canvas-a"},
    )

    assert "[FREEZONE_SKILL_STUDIO]" in prompt
    assert "distill_from_canvas" in prompt
    assert (
        "current canvas, current flow, selected nodes, this project, this workflow, or existing workflow"
        in prompt
    )
    assert "call freezone_get_canvas_ontology before asking any question" in prompt
    assert (
        "Do not use canvas summary as the evidence source for Skill Studio questions"
        in prompt
    )
    assert "fetch only a few key node details with freezone_get_node_detail" in prompt
    assert "ask 2-4 high-quality confirmation questions first" in prompt
    assert "infer the reusable workflow and current production style" in prompt
    assert "Each question should usually provide 3-5 user-facing options" in prompt
    assert "decision matrix" in prompt
    assert "Do not merge these layers into one question" in prompt
    assert "Do not over-infer visual style from node names" in prompt
    assert 'Never present a vague phrase such as "光影风格广告"' in prompt
    assert (
        "The first question for canvas distillation should usually be about what workflow method to preserve"
        in prompt
    )
    assert "Each confirmation question must ask one decision only" in prompt
    assert "what style or quality rules must stay" in prompt
    assert (
        "Before showing a clarification card, briefly state the canvas evidence in plain user language"
        in prompt
    )
    assert (
        "Translate internal analysis labels into user-facing question titles" in prompt
    )
    assert "下次主要复用什么？" in prompt
    assert "下次可以替换哪些内容？" in prompt
    assert "哪些效果必须保持？" in prompt
    assert "每次开始前要确认什么？" in prompt
    assert (
        "Option text should describe the effect of choosing it, not the implementation"
        in prompt
    )
    assert "Do not always ask the same two questions" in prompt
    assert "do not expose internal terms such as Recipe, Recipes, 配方" in prompt
    assert "freezone_request_user_clarification" in prompt


def test_freezone_prompt_requires_canvas_workflow_distillation_rules(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))

    prompt = chat_service._prompt_with_user_context(
        "admin",
        "project-a",
        "帮我把当前画布总结成一个 Skill",
        tool_mode="freezone_canvas",
        surface_context={"freezone_canvas_id": "canvas-a"},
    )

    assert "skill-studio-authoring-guide.md" in prompt
    assert "canvas_workflow_analysis" in prompt
    assert (
        "based on freezone_get_canvas_ontology evidence or key node detail evidence"
        in prompt
    )
    assert (
        "Do not call freezone_request_user_clarification for canvas distillation until you have canvas evidence"
        in prompt
    )
    assert "production_method" in prompt
    assert "visual_language" in prompt
    assert "case_variables" in prompt
    assert "reusable_protocol" in prompt
    assert "hard_constraints" in prompt
    assert "start_options" in prompt
    assert "applicability_scope" in prompt
    assert (
        "Only mention a concrete visual style when it is actually supported" in prompt
    )
    assert "not on the user's short request or canvas summary" in prompt
    assert "Do not read every node detail one by one" in prompt
    assert "Do not treat tool schemas as authoring guidance" in prompt
    assert "capability modeling" in prompt
    assert "schema fields are final serialization constraints" in prompt
    assert "Do not ask for Skill name, category, or fixed topology" in prompt
    assert "concrete case vs reusable Skill" in prompt
    assert "user-facing reuse mode" in prompt
    assert "Use product language such as" in prompt
    assert "Do not include workflow_templates" in prompt
    assert "Every Skill must include allowed_recipe_ids" in prompt
    assert "videoCompose may appear only as a terminal node" in prompt
    assert "Do not create a Recipe for videoCompose" in prompt
    assert (
        "Do not present videoCompose, final media composition, or final synthesis as a user-facing granularity option"
        in prompt
    )
    assert (
        "do not count the terminal composition step in the user-facing step count"
        in prompt
    )
    assert "textGeneration Recipe for a compose/timeline plan" in prompt
    assert "Extract hard constraints from repeated prompt text" in prompt
    assert "perform prompt_evidence_analysis before topology summarization" in prompt
    assert "domain_contract or creative_contract" in prompt
    assert (
        "repeated prompt phrases, media facts, source filenames, references, and edges"
        in prompt
    )
    assert "not from displayName or node type alone" in prompt
    assert (
        "Write the domain_contract or creative_contract into existing fields: planning_notes, conduct_rules, evaluation.domain_constraints, and Recipe quality standards"
        in prompt
    )
    assert "perform skill_identity_analysis after prompt_evidence_analysis" in prompt
    assert (
        "case_variables, reusable_protocol_terms, output_format_terms, use_case_terms, and workflow_method_terms"
        in prompt
    )
    assert "Skill name, id, description, and triggers.keywords" in prompt
    assert "remove case_variables but preserve reusable_protocol_terms" in prompt
    assert (
        "Do not let workflow_method_terms alone dominate the Skill identity" in prompt
    )
    assert (
        "keywords must cover protocol, output format, use case, and workflow method"
        in prompt
    )
    assert "Express it in generic layers first" in prompt
    assert (
        "global creative language, stage-specific exceptions, and inheritance rules"
        in prompt
    )
    assert (
        "For non-visual domains, the same contract may capture metric definitions, legal jurisdiction, teaching level, voice persona, or gameplay rules"
        in prompt
    )
    assert "Do not derive Recipes only from node types" in prompt


def test_tool_mode_does_not_infer_freezone_from_frontend_canvas_injection():
    prompt = """加个视频节点

[SUPERTALE_CANVAS_ROUTING]
Current surface is Freezone canvas.
[/SUPERTALE_CANVAS_ROUTING]"""

    assert chat_service._tool_mode_for_surface(None, prompt=prompt) == "default"


def test_tool_mode_infers_freezone_from_canvas_context():
    assert (
        chat_service._tool_mode_for_surface(
            None,
            surface_context={"freezone_canvas_id": "canvas-a"},
        )
        == "freezone_canvas"
    )


def test_project_media_uses_project_id_url_and_explicit_project_dir(tmp_path):
    project_dir = tmp_path / "output" / "admin" / "demo"
    image = project_dir / "frames" / "ep001" / "beat_01.png"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"image")

    media = chat_service._extract_media(
        "use frames/ep001/beat_01.png",
        "admin",
        "01KS_PROJECT_ID",
        project_dir=project_dir,
    )

    assert media == [
        {
            "kind": "image",
            "url": f"/static/projects/01KS_PROJECT_ID/frames/ep001/beat_01.png?v={image.stat().st_mtime_ns}",
            "path": "frames/ep001/beat_01.png",
            "label": "beat_01.png",
        }
    ]


def test_markdown_project_image_is_not_duplicated_as_media(tmp_path):
    project_dir = tmp_path / "output" / "admin" / "demo"
    image = project_dir / "frames" / "ep001" / "beat_01.png"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"image")

    media = chat_service._extract_media(
        "![frame](/static/projects/01KS_PROJECT_ID/frames/ep001/beat_01.png)",
        "admin",
        "01KS_PROJECT_ID",
        project_dir=project_dir,
    )

    assert media == []


def test_markdown_project_image_filters_normalized_media_item(tmp_path):
    project_dir = tmp_path / "output" / "admin" / "demo"
    image = project_dir / "frames" / "ep001" / "beat_01.png"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"image")
    url = f"/static/projects/01KS_PROJECT_ID/frames/ep001/beat_01.png?v={image.stat().st_mtime_ns}"

    media = chat_service._filter_markdown_duplicate_images(
        "![frame](/static/projects/01KS_PROJECT_ID/frames/ep001/beat_01.png)",
        [
            {
                "kind": "image",
                "url": url,
                "path": "frames/ep001/beat_01.png",
                "label": "beat_01.png",
            }
        ],
    )

    assert media == []


def test_project_chat_storage_uses_resolved_project_state_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("NOVELVIDEO_OUTPUT_DIR", str(tmp_path / "output"))
    project_dir = tmp_path / "output" / "admin" / "demo"
    project_state_dir = tmp_path / "managed-state" / "projects" / "01KS_PROJECT_ID"
    project_dir.mkdir(parents=True)
    project_state_dir.mkdir(parents=True)

    chat_service.add_user_message(
        "admin",
        "01KS_PROJECT_ID",
        "hello",
        project_dir=project_dir,
        project_state_dir=project_state_dir,
    )

    assert (project_state_dir / "chat.db").exists()
    assert not (tmp_path / "state" / "admin" / "01KS_PROJECT_ID").exists()
    assert not (tmp_path / "output" / "admin" / "01KS_PROJECT_ID").exists()


def test_project_chat_storage_creates_missing_resolved_state_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    project_state_dir = tmp_path / "managed-state" / "missing-project"

    chat_service.add_user_message(
        "admin",
        "01KS_PROJECT_ID",
        "hello",
        project_state_dir=project_state_dir,
    )

    assert (project_state_dir / "chat.db").exists()
    assert not (tmp_path / "state" / "admin" / "01KS_PROJECT_ID").exists()


def test_home_history_hides_trace_messages(monkeypatch, tmp_path):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    scope = ChatScope(kind="home")

    chat_store.append_message("admin", scope, "user", "你好")
    chat_store.append_message(
        "admin", scope, "trace", "→ dramaclaw_pipeline_status\ncompleted"
    )
    chat_store.append_message("admin", scope, "assistant", "你好！")

    messages = chat_store.list_messages("admin", scope)

    assert [message["role"] for message in messages] == ["user", "assistant"]
    assert all(
        "dramaclaw_pipeline_status" not in message["content"] for message in messages
    )


def test_chat_history_keeps_repeated_assistant_replies_across_turns(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    scope = ChatScope(kind="home")

    chat_store.append_message("admin", scope, "user", "你好", turn_id="turn-1")
    chat_store.append_message(
        "admin", scope, "assistant", "你好！有什么可以帮你？", turn_id="turn-1"
    )
    chat_store.append_message("admin", scope, "user", "你好", turn_id="turn-2")
    chat_store.append_message(
        "admin", scope, "assistant", "你好！有什么可以帮你？", turn_id="turn-2"
    )

    messages = chat_store.list_messages("admin", scope)

    assert [message["role"] for message in messages] == [
        "user",
        "assistant",
        "user",
        "assistant",
    ]
    assert messages[1]["content"] == "你好！有什么可以帮你？"
    assert messages[3]["content"] == "你好！有什么可以帮你？"


def test_freezone_history_uses_separate_project_chat_db(monkeypatch, tmp_path):
    state_root = tmp_path / "state"
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(state_root))

    chat_service.add_user_message("admin", "project-a", "mainline")
    scope = ChatScope(
        kind="project", id="project-a", surface="freezone", canvas_id="canvas-a"
    )
    chat_store.append_message("admin", scope, "user", "canvas")

    assert chat_store.list_messages(
        "admin", ChatScope(kind="project", id="project-a")
    )[0]["content"] == "mainline"
    assert chat_store.list_messages("admin", scope)[0]["content"] == "canvas"
    assert (state_root / "admin" / "project-a" / "chat.db").exists()
    assert (
        state_root
        / "admin"
        / "project-a"
        / "_chat"
        / "freezone"
        / "canvas-a"
        / "agents"
        / "main"
        / "chat.db"
    ).exists()


def test_freezone_agent_history_uses_separate_chat_db(monkeypatch, tmp_path):
    state_root = tmp_path / "state"
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(state_root))

    main_scope = ChatScope(
        kind="project",
        id="project-a",
        surface="freezone",
        canvas_id="canvas-a",
        agent_id="main",
    )
    second_scope = ChatScope(
        kind="project",
        id="project-a",
        surface="freezone",
        canvas_id="canvas-a",
        agent_id="agent-2",
    )

    chat_store.append_message("admin", main_scope, "user", "main agent")
    chat_store.append_message("admin", second_scope, "user", "second agent")

    assert chat_store.list_messages("admin", main_scope)[0]["content"] == "main agent"
    assert (
        chat_store.list_messages("admin", second_scope)[0]["content"] == "second agent"
    )
    assert (
        state_root
        / "admin"
        / "project-a"
        / "_chat"
        / "freezone"
        / "canvas-a"
        / "agents"
        / "agent-2"
        / "chat.db"
    ).exists()


@pytest.mark.anyio
async def test_freezone_history_reads_project_name_storage_scope(monkeypatch, tmp_path):
    state_root = tmp_path / "state"
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(state_root))
    project_ctx = SimpleNamespace(
        project_name="readable-project", state_dir=None, output_dir=tmp_path / "output",
        requester_user_id="admin", requester_username="admin", requester_principals=(),
        project_id="01PROJECTID",
    )
    monkeypatch.setattr(chat_service, "get_chat_backend_name", lambda: "hermes")
    request_scope = ChatScope(
        kind="project",
        id="01PROJECTID",
        surface="freezone",
        canvas_id="canvas-a",
        agent_id="agent-2",
    )
    storage_scope = ChatScope(
        kind="project",
        id="readable-project",
        surface="freezone",
        canvas_id="canvas-a",
        agent_id="agent-2",
    )

    chat_store.append_message(
        "admin", storage_scope, "user", "stored under project name"
    )

    messages = await chat_routes._history(
        "admin", request_scope, project_ctx=project_ctx
    )

    assert [message["content"] for message in messages.history] == ["stored under project name"]
    assert not (
        state_root
        / "admin"
        / "01PROJECTID"
        / "_chat"
        / "freezone"
        / "canvas-a"
        / "agents"
        / "agent-2"
        / "chat.db"
    ).exists()


def test_freezone_chat_store_uses_only_authoritative_project_state(
    monkeypatch, tmp_path
):
    state_root = tmp_path / "state"
    authoritative = tmp_path / "mounted-project-state"
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(state_root))
    legacy_scope = ChatScope(
        kind="project",
        id="project-a",
        surface="freezone",
        canvas_id="canvas-a",
        agent_id="main",
    )
    chat_store.append_message("admin", legacy_scope, "user", "legacy history")
    authoritative_scope = ChatScope(
        kind="project",
        id="project-a",
        surface="freezone",
        canvas_id="canvas-a",
        agent_id="main",
        state_dir=str(authoritative),
    )

    chat_store.append_message("admin", authoritative_scope, "assistant", "new reply")

    assert [
        item["content"]
        for item in chat_store.list_messages("admin", authoritative_scope)
    ] == ["new reply"]
    assert (
        authoritative
        / "_chat"
        / "freezone"
        / "canvas-a"
        / "agents"
        / "main"
        / "chat.db"
    ).exists()


def test_freezone_canvas_agent_summaries_pick_recent_server_agent(
    monkeypatch, tmp_path
):
    state_root = tmp_path / "state"
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(state_root))

    main_scope = ChatScope(
        kind="project",
        id="project-a",
        surface="freezone",
        canvas_id="canvas-a",
        agent_id="main",
    )
    second_scope = ChatScope(
        kind="project",
        id="project-a",
        surface="freezone",
        canvas_id="canvas-a",
        agent_id="agent-2",
    )
    other_canvas_scope = ChatScope(
        kind="project",
        id="project-a",
        surface="freezone",
        canvas_id="canvas-b",
        agent_id="agent-3",
    )

    chat_store.append_message("admin", main_scope, "user", "主会话")
    chat_store.append_message("admin", other_canvas_scope, "user", "别的画布")
    chat_store.append_message(
        "admin", second_scope, "user", "最近的服务端会话标题很长需要截断"
    )
    chat_store.append_message("admin", second_scope, "assistant", "agent-2 reply")

    summaries = chat_store.list_freezone_canvas_agent_summaries(
        "admin",
        project_id="project-a",
        canvas_id="canvas-a",
    )

    assert [summary["id"] for summary in summaries] == ["agent-2", "main"]
    assert summaries[0]["name"] == "最近的服务端会话标题很长需要截断"
    assert summaries[0]["lastActiveAt"] > summaries[1]["lastActiveAt"]


def test_freezone_canvas_agent_summaries_default_to_latest_twenty(
    monkeypatch, tmp_path
):
    state_root = tmp_path / "state"
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(state_root))

    for index in range(25):
        scope = ChatScope(
            kind="project",
            id="project-a",
            surface="freezone",
            canvas_id="canvas-a",
            agent_id=f"agent-{index + 1}",
        )
        chat_store.append_message("admin", scope, "user", f"agent {index + 1}")

    summaries = chat_store.list_freezone_canvas_agent_summaries(
        "admin",
        project_id="project-a",
        canvas_id="canvas-a",
    )

    assert len(summaries) == 20
    assert summaries[0]["id"] == "agent-25"
    assert summaries[-1]["id"] == "agent-6"


def test_freezone_canvas_agent_summaries_tie_break_same_millisecond(
    monkeypatch, tmp_path
):
    state_root = tmp_path / "state"
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(state_root))

    for index in range(25):
        scope = ChatScope(
            kind="project",
            id="project-a",
            surface="freezone",
            canvas_id="canvas-a",
            agent_id=f"agent-{index + 1}",
        )
        chat_store.append_message("admin", scope, "user", f"agent {index + 1}")

    def same_time_summary(agent_id, _db_path):
        return {
            "id": agent_id,
            "name": agent_id,
            "createdAt": 1000,
            "lastActiveAt": 1000,
        }

    monkeypatch.setattr(
        chat_store, "_freezone_agent_summary_from_db", same_time_summary
    )

    summaries = chat_store.list_freezone_canvas_agent_summaries(
        "admin",
        project_id="project-a",
        canvas_id="canvas-a",
    )

    assert [summary["id"] for summary in summaries] == [
        f"agent-{index}" for index in range(25, 5, -1)
    ]


@pytest.mark.anyio
async def test_freezone_hermes_assistant_message_keeps_turn_id(monkeypatch, tmp_path):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("NOVELVIDEO_OUTPUT_DIR", str(tmp_path / "output"))
    # Exercise the retained adapter internals, not the retired production selector.
    monkeypatch.setattr(chat_service, "_chat_backend", lambda: "hermes")

    scope = ChatScope(
        kind="project",
        id="project-a",
        surface="freezone",
        canvas_id="canvas-a",
        agent_id="agent-2",
    )
    events = []
    prompts: list[str] = []
    history_sentinel = "CHATDB_HISTORY_MUST_NOT_REACH_HERMES"
    chat_store.append_message("admin", scope, "assistant", history_sentinel)

    class FakeThread:
        async def stream(self, prompt, *, current_project=None, **_kwargs):
            prompts.append(prompt)
            yield backend_sdk.ChatBackendEvent(
                type="thread_started", thread_id="thread-a", turn_id="turn-a"
            )
            yield backend_sdk.ChatBackendEvent(type="assistant_delta", text="你好")
            yield backend_sdk.ChatBackendEvent(type="complete", text="")

    class FakePool:
        async def get_for_user(self, *_args, **_kwargs):
            return FakeThread()

    async def on_event(event):
        events.append(event)

    monkeypatch.setattr(chat_service, "is_hermes_backend_available", lambda: True)
    monkeypatch.setattr(
        chat_service, "_write_hermes_tool_mode", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr("novelvideo.chat.hermes_pool.pool", FakePool())

    result = await chat_service.stream_assistant_reply(
        "admin",
        "project-a",
        "你好",
        on_event,
        surface="freezone",
        surface_context={"canvasId": "canvas-a"},
        store_scope=scope,
        turn_id="turn-a",
    )

    assert result["turn_id"] == "turn-a"
    assert prompts and history_sentinel not in prompts[0]
    messages = chat_store.list_messages("admin", scope)
    assistant = next(
        message for message in messages if message.get("turn_id") == "turn-a"
    )
    assert assistant["turn_id"] == "turn-a"


@pytest.mark.anyio
async def test_freezone_hermes_turn_cancels_undelivered_agent_product_admission(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("NOVELVIDEO_OUTPUT_DIR", str(tmp_path / "output"))
    # Exercise the retained adapter internals, not the retired production selector.
    monkeypatch.setattr(chat_service, "_chat_backend", lambda: "hermes")
    state_dir = tmp_path / "project-state"
    operation_id = "agent_product_pending"
    scope = ChatScope(
        kind="project",
        id="project-a",
        surface="freezone",
        canvas_id="canvas-a",
        agent_id="agent-2",
        state_dir=str(state_dir),
    )

    class FakeThread:
        async def stream(self, _prompt, *, current_project=None, **_kwargs):
            yield backend_sdk.ChatBackendEvent(
                type="thread_started", thread_id="thread-a", turn_id="turn-a"
            )
            yield backend_sdk.ChatBackendEvent(
                type="tool_updated",
                name="dramaclaw.freezone_begin_agent_product_generation",
                call_id="call-admit",
                status="completed",
                structured={
                    "ok": True,
                    # The live begin tool returns the durable operation state,
                    # not a synthetic admission status.
                    "status": "reserved",
                    "operation_id": operation_id,
                },
                text="admitted",
            )
            yield backend_sdk.ChatBackendEvent(type="assistant_delta", text="已停止。")
            yield backend_sdk.ChatBackendEvent(type="complete", text="")

    class FakePool:
        async def get_for_user(self, *_args, **_kwargs):
            return FakeThread()

    cancelled = []

    async def cancel_turn_operations(operation_ids, *, project_dir, ctx):
        cancelled.append((set(operation_ids), project_dir, ctx.project_id))

    async def on_event(_event):
        return None

    monkeypatch.setattr(
        chat_service, "_write_hermes_tool_mode", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(chat_service, "is_hermes_backend_available", lambda: True)
    monkeypatch.setattr(
        chat_service, "_cancel_turn_agent_product_operations", cancel_turn_operations
    )
    monkeypatch.setattr("novelvideo.chat.hermes_pool.pool", FakePool())

    await chat_service.stream_assistant_reply(
        "admin",
        "project-a",
        "prepare a workflow",
        on_event,
        project_state_dir=state_dir,
        project_context=SimpleNamespace(project_id="project-a"),
        surface="freezone",
        surface_context={"canvasId": "canvas-a"},
        store_scope=scope,
        turn_id="turn-a",
    )

    assert cancelled == [({operation_id}, state_dir, "project-a")]


@pytest.mark.anyio
async def test_freezone_hermes_retries_once_when_cached_session_is_unavailable(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("NOVELVIDEO_OUTPUT_DIR", str(tmp_path / "output"))
    # Exercise the retained adapter internals, not the retired production selector.
    monkeypatch.setattr(chat_service, "_chat_backend", lambda: "hermes")

    scope = ChatScope(
        kind="project",
        id="project-a",
        surface="freezone",
        canvas_id="canvas-a",
        agent_id="agent-2",
    )
    events = []

    class StaleThread:
        async def stream(self, _prompt, *, current_project=None, **_kwargs):
            raise hermes_sdk.HermesSessionUnavailableError("session stale not found")
            yield  # pragma: no cover

    class FreshThread:
        async def stream(self, _prompt, *, current_project=None, **_kwargs):
            yield backend_sdk.ChatBackendEvent(
                type="thread_started",
                thread_id="fresh-thread",
                turn_id="fresh-turn",
            )
            yield backend_sdk.ChatBackendEvent(type="assistant_delta", text="恢复好了")
            yield backend_sdk.ChatBackendEvent(type="complete", text="")

    class FakePool:
        def __init__(self) -> None:
            self.get_calls = 0
            self.reset_calls = 0

        async def get_for_user(self, *_args, **_kwargs):
            self.get_calls += 1
            return StaleThread()

        async def reset_for_user(self, *_args, **_kwargs):
            self.reset_calls += 1
            return FreshThread()

    fake_pool = FakePool()

    async def on_event(event):
        events.append(event)

    monkeypatch.setattr(chat_service, "is_hermes_backend_available", lambda: True)
    monkeypatch.setattr(
        chat_service, "_write_hermes_tool_mode", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr("novelvideo.chat.hermes_pool.pool", fake_pool)

    result = await chat_service.stream_assistant_reply(
        "admin",
        "project-a",
        "你好",
        on_event,
        surface="freezone",
        surface_context={"canvasId": "canvas-a"},
        store_scope=scope,
        turn_id="turn-a",
    )

    assert fake_pool.get_calls == 1
    assert fake_pool.reset_calls == 1
    assert result["content"] == "恢复好了"
    assert any(event.get("thread_id") == "fresh-thread" for event in events)


@pytest.mark.anyio
async def test_freezone_hermes_retries_once_when_prompt_completion_reports_stale_session(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("NOVELVIDEO_OUTPUT_DIR", str(tmp_path / "output"))
    # Exercise the retained adapter internals, not the retired production selector.
    monkeypatch.setattr(chat_service, "_chat_backend", lambda: "hermes")

    scope = ChatScope(
        kind="project",
        id="project-a",
        surface="freezone",
        canvas_id="canvas-a",
        agent_id="agent-2",
    )

    class StaleThread:
        async def stream(self, _prompt, *, current_project=None, **_kwargs):
            yield backend_sdk.ChatBackendEvent(
                type="thread_started",
                thread_id="stale-thread",
                turn_id="stale-turn",
            )
            yield backend_sdk.ChatBackendEvent(
                type="complete",
                text="error: prompt: session stale-thread not found",
            )

    class FreshThread:
        async def stream(self, _prompt, *, current_project=None, **_kwargs):
            yield backend_sdk.ChatBackendEvent(
                type="thread_started",
                thread_id="fresh-thread",
                turn_id="fresh-turn",
            )
            yield backend_sdk.ChatBackendEvent(type="assistant_delta", text="恢复好了")
            yield backend_sdk.ChatBackendEvent(type="complete", text="")

    class FakePool:
        def __init__(self) -> None:
            self.reset_calls = 0

        async def get_for_user(self, *_args, **_kwargs):
            return StaleThread()

        async def reset_for_user(self, *_args, **_kwargs):
            self.reset_calls += 1
            return FreshThread()

    fake_pool = FakePool()

    monkeypatch.setattr(chat_service, "is_hermes_backend_available", lambda: True)
    monkeypatch.setattr(
        chat_service, "_write_hermes_tool_mode", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr("novelvideo.chat.hermes_pool.pool", fake_pool)

    result = await chat_service.stream_assistant_reply(
        "admin",
        "project-a",
        "你好",
        lambda _event: None,
        surface="freezone",
        surface_context={"canvasId": "canvas-a"},
        store_scope=scope,
        turn_id="turn-a",
    )

    assert fake_pool.reset_calls == 1
    assert result["content"] == "恢复好了"


@pytest.mark.anyio
async def test_freezone_hermes_retries_once_when_stream_ends_before_completion(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("NOVELVIDEO_OUTPUT_DIR", str(tmp_path / "output"))
    # Exercise the retained adapter internals, not the retired production selector.
    monkeypatch.setattr(chat_service, "_chat_backend", lambda: "hermes")

    scope = ChatScope(
        kind="project",
        id="project-a",
        surface="freezone",
        canvas_id="canvas-a",
        agent_id="agent-2",
    )

    class BrokenThread:
        async def stream(self, _prompt, *, current_project=None, **_kwargs):
            yield backend_sdk.ChatBackendEvent(
                type="thread_started",
                thread_id="broken-thread",
                turn_id="broken-turn",
            )

    class FreshThread:
        async def stream(self, _prompt, *, current_project=None, **_kwargs):
            yield backend_sdk.ChatBackendEvent(
                type="thread_started",
                thread_id="fresh-thread",
                turn_id="fresh-turn",
            )
            yield backend_sdk.ChatBackendEvent(type="assistant_delta", text="恢复好了")
            yield backend_sdk.ChatBackendEvent(type="complete", text="")

    class FakePool:
        def __init__(self) -> None:
            self.reset_calls = 0

        async def get_for_user(self, *_args, **_kwargs):
            return BrokenThread()

        async def reset_for_user(self, *_args, **_kwargs):
            self.reset_calls += 1
            return FreshThread()

    fake_pool = FakePool()

    monkeypatch.setattr(chat_service, "is_hermes_backend_available", lambda: True)
    monkeypatch.setattr(
        chat_service, "_write_hermes_tool_mode", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr("novelvideo.chat.hermes_pool.pool", fake_pool)

    result = await chat_service.stream_assistant_reply(
        "admin",
        "project-a",
        "你好",
        lambda _event: None,
        surface="freezone",
        surface_context={"canvasId": "canvas-a"},
        store_scope=scope,
        turn_id="turn-a",
    )

    assert fake_pool.reset_calls == 1
    assert result["content"] == "恢复好了"


@pytest.mark.anyio
@pytest.mark.parametrize("guard_tool_name", ["skill", "freezone_get_canvas_context"])
async def test_freezone_hermes_recovers_once_from_repeated_read(
    monkeypatch,
    tmp_path,
    guard_tool_name,
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("NOVELVIDEO_OUTPUT_DIR", str(tmp_path / "output"))
    # Exercise the retained adapter internals, not the retired production selector.
    monkeypatch.setattr(chat_service, "_chat_backend", lambda: "hermes")

    scope = ChatScope(
        kind="project",
        id="project-a",
        surface="freezone",
        canvas_id="canvas-a",
        agent_id="agent-2",
    )
    prompts = []
    events = []

    class GuardedThread:
        async def stream(self, prompt, *, current_project=None, **_kwargs):
            prompts.append(prompt)
            yield backend_sdk.ChatBackendEvent(
                type="complete",
                text="本轮操作已停止：虾导重复读取同一项状态。",
                guard={
                    "reason": "tool_call_guard",
                    "guard_reason": "repeated_read",
                    "tool_name": guard_tool_name,
                    "had_write": False,
                },
            )

    class RecoveredThread:
        async def stream(self, prompt, *, current_project=None, **_kwargs):
            prompts.append(prompt)
            yield backend_sdk.ChatBackendEvent(
                type="assistant_delta", text="工作流草稿已创建"
            )
            yield backend_sdk.ChatBackendEvent(type="complete", text="")

    class FakePool:
        def __init__(self) -> None:
            self.reset_calls = 0

        async def get_for_user(self, *_args, **_kwargs):
            return GuardedThread()

        async def reset_for_user(self, *_args, **_kwargs):
            self.reset_calls += 1
            return RecoveredThread()

    fake_pool = FakePool()

    async def on_event(event):
        events.append(event)

    monkeypatch.setattr(chat_service, "is_hermes_backend_available", lambda: True)
    monkeypatch.setattr(
        chat_service, "_write_hermes_tool_mode", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr("novelvideo.chat.hermes_pool.pool", fake_pool)

    result = await chat_service.stream_assistant_reply(
        "admin",
        "project-a",
        "创建一个图片生成工作流",
        on_event,
        surface="freezone",
        surface_context={"canvasId": "canvas-a"},
        store_scope=scope,
        turn_id="turn-a",
    )

    assert fake_pool.reset_calls == 1
    assert len(prompts) == 2
    assert "创建一个图片生成工作流" in prompts[1]
    assert "FREEZONE_AUTOMATIC_RECOVERY" in prompts[1]
    assert "Workflow Skill 的草稿流程" in prompts[1]
    assert "不得使用 freezone_emit_canvas_command" in prompts[1]
    assert result["content"] == "工作流草稿已创建"
    assert all("重复读取同一项状态" not in str(event) for event in events)


@pytest.mark.anyio
async def test_freezone_hermes_does_not_replay_failed_workflow_draft_operation(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("NOVELVIDEO_OUTPUT_DIR", str(tmp_path / "output"))
    # Exercise the retained adapter internals, not the retired production selector.
    monkeypatch.setattr(chat_service, "_chat_backend", lambda: "hermes")

    scope = ChatScope(
        kind="project",
        id="project-a",
        surface="freezone",
        canvas_id="canvas-a",
        agent_id="agent-2",
    )

    class GuardedThread:
        async def stream(self, prompt, *, current_project=None, **_kwargs):
            yield backend_sdk.ChatBackendEvent(
                type="complete",
                text="本轮操作已停止：工作流草稿操作重复失败。",
                guard={
                    "reason": "tool_call_guard",
                    "guard_reason": "repeated_read",
                    "tool_name": "freezone_prepare_workflow_draft",
                    "had_write": False,
                },
            )

    class FakePool:
        def __init__(self) -> None:
            self.reset_calls = 0

        async def get_for_user(self, *_args, **_kwargs):
            return GuardedThread()

        async def reset_for_user(self, *_args, **_kwargs):
            self.reset_calls += 1
            return GuardedThread()

    fake_pool = FakePool()
    monkeypatch.setattr(chat_service, "is_hermes_backend_available", lambda: True)
    monkeypatch.setattr(
        chat_service, "_write_hermes_tool_mode", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr("novelvideo.chat.hermes_pool.pool", fake_pool)

    result = await chat_service.stream_assistant_reply(
        "admin",
        "project-a",
        "创建一个图片生成工作流",
        lambda _event: None,
        surface="freezone",
        surface_context={"canvasId": "canvas-a"},
        store_scope=scope,
        turn_id="turn-a",
    )

    assert fake_pool.reset_calls == 0
    assert "工作流草稿操作重复失败" in result["content"]


@pytest.mark.anyio
async def test_freezone_hermes_drops_mainline_media_ui_specs(monkeypatch, tmp_path):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("NOVELVIDEO_OUTPUT_DIR", str(tmp_path / "output"))
    # Exercise the retained adapter internals, not the retired production selector.
    monkeypatch.setattr(chat_service, "_chat_backend", lambda: "hermes")

    scope = ChatScope(
        kind="project",
        id="project-a",
        surface="freezone",
        canvas_id="canvas-a",
        agent_id="agent-2",
    )
    sketch_spec = {
        "type": "sketch_gallery",
        "root": "root",
        "elements": {
            "root": {"type": "Stack", "props": {}, "children": ["sketch"]},
            "sketch": {
                "type": "Image",
                "props": {
                    "src": "/static/projects/project-a/sketches/ep001/beat_01.png",
                    "alt": "Beat 1 草图",
                },
                "children": [],
            },
        },
    }

    class FakeThread:
        async def stream(self, _prompt, *, current_project=None, **_kwargs):
            yield backend_sdk.ChatBackendEvent(
                type="thread_started", thread_id="thread-a", turn_id="turn-a"
            )
            yield backend_sdk.ChatBackendEvent(
                type="assistant_delta",
                text=(
                    "已为你触发了这张图片的生成。\n\n"
                    f"{chat_service._ui_spec_block(sketch_spec)}"
                ),
            )
            yield backend_sdk.ChatBackendEvent(
                type="tool_updated",
                text="completed",
                raw={
                    "sessionUpdate": "tool_call",
                    "name": "dramaclaw_get_sketches",
                    "arguments": {"episode": 1},
                },
            )
            yield backend_sdk.ChatBackendEvent(type="complete", text="")

    class FakePool:
        async def get_for_user(self, *_args, **_kwargs):
            return FakeThread()

    async def unexpected_fallback(*_args, **_kwargs):
        raise AssertionError("Freezone canvas must not request mainline media fallback")

    async def on_event(_event):
        return None

    monkeypatch.setattr(chat_service, "is_hermes_backend_available", lambda: True)
    monkeypatch.setattr(
        chat_service, "_write_hermes_tool_mode", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(
        chat_service, "_fallback_display_tool_ui_specs", unexpected_fallback
    )
    monkeypatch.setattr("novelvideo.chat.hermes_pool.pool", FakePool())

    result = await chat_service.stream_assistant_reply(
        "admin",
        "project-a",
        "生成下这个",
        on_event,
        surface="freezone",
        surface_context={"canvasId": "canvas-a"},
        store_scope=scope,
        turn_id="turn-a",
    )

    assert result["role"] == "assistant"
    assert "已为你触发了这张图片的生成" in result["content"]
    assert "<ui-spec" not in result["content"]
    assert "sketch_gallery" not in result["content"]
    assert "Beat 1 草图" not in result["content"]
    assert result["media"] == []


def test_freezone_main_agent_reads_legacy_canvas_chat_db(monkeypatch, tmp_path):
    state_root = tmp_path / "state"
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(state_root))

    scope = ChatScope(
        kind="project",
        id="project-a",
        surface="freezone",
        canvas_id="canvas-a",
        agent_id="main",
    )
    legacy_db = (
        state_root
        / "admin"
        / "project-a"
        / "_chat"
        / "freezone"
        / "canvas-a"
        / "chat.db"
    )
    conn = chat_store.connect("admin", scope, db_path=legacy_db)
    try:
        conn.execute(
            """
            INSERT INTO chat_messages (role, content, media_json, turn_id, metadata_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                "user",
                "legacy canvas",
                "[]",
                None,
                "{}",
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        conn.commit()
    finally:
        conn.close()

    assert chat_store.list_messages("admin", scope)[0]["content"] == "legacy canvas"

    chat_store.append_message("admin", scope, "user", "new main")

    assert chat_store.list_messages("admin", scope)[0]["content"] == "new main"
    assert (
        state_root
        / "admin"
        / "project-a"
        / "_chat"
        / "freezone"
        / "canvas-a"
        / "agents"
        / "main"
        / "chat.db"
    ).exists()


def test_director_history_path_ignores_agent_id(monkeypatch, tmp_path):
    state_root = tmp_path / "state"
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(state_root))

    scope = ChatScope.from_payload(
        {
            "kind": "project",
            "id": "project-a",
            "surface": "director",
            "agentId": "agent-2",
        }
    )
    chat_store.append_message("admin", scope, "user", "director")

    assert scope == ChatScope(kind="project", id="project-a", surface="director")
    assert (state_root / "admin" / "project-a" / "chat.db").exists()
    assert not (state_root / "admin" / "project-a" / "_chat").exists()


@pytest.mark.parametrize("async_read", [False, True], ids=["sync", "async"])
def test_list_messages_returns_stored_rows_only(monkeypatch, tmp_path, async_read):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    scope = ChatScope(
        kind="project", id="project-a", surface="freezone", canvas_id="canvas-a"
    )
    chat_store.append_message("admin", scope, "user", "生成下分镜", turn_id="turn-a")
    chat_store.append_message("admin", scope, "assistant", "好的", turn_id="turn-a")
    chat_store.append_ui_event("admin", scope, "turn-a", {
        "type": "assistant.message_parts",
        "parts": [{"id": "text-1", "type": "text", "text": "旧快照"}],
    })
    chat_store.append_ui_event("admin", scope, "turn-a", {
        "type": "assistant.clarification.request", "clarification_id": "c1", "question": "继续?",
    })

    messages = (
        asyncio.run(chat_store.list_messages_async("admin", scope))
        if async_read else chat_store.list_messages("admin", scope)
    )
    assert [(m["role"], m["content"], m.get("parts"), m.get("ui_events")) for m in messages] == [
        ("user", "生成下分镜", None, None), ("assistant", "好的", None, None),
    ]


def test_append_ui_event_stores_each_server_event(monkeypatch, tmp_path):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    scope = ChatScope(
        kind="project", id="project-a", surface="freezone", canvas_id="canvas-a"
    )
    chat_store.append_ui_event("admin", scope, "turn-a", {
        "type": "assistant.message_parts",
        "parts": [{"id": "a", "type": "text", "text": "1"}],
    })
    chat_store.append_ui_event("admin", scope, "turn-a", {
        "type": "assistant.message_parts",
        "parts": [{"id": "b", "type": "text", "text": "2"}],
    })

    with chat_store.connect("admin", scope) as conn:
        rows = conn.execute(
            "SELECT event_type, payload_json FROM chat_ui_events ORDER BY id"
        ).fetchall()
    assert [(row["event_type"], json.loads(row["payload_json"])) for row in rows] == [
        ("assistant.message_parts", {
            "type": "assistant.message_parts",
            "parts": [{"id": "a", "type": "text", "text": "1"}],
        }),
        ("assistant.message_parts", {
            "type": "assistant.message_parts",
            "parts": [{"id": "b", "type": "text", "text": "2"}],
        }),
    ]


def test_chat_scope_round_trips_freezone_canvas_payload() -> None:
    scope = ChatScope.from_payload(
        {
            "kind": "project",
            "id": "project-a",
            "surface": "freezone",
            "canvasId": "canvas-a",
            "agentId": "agent-2",
        }
    )

    assert scope == ChatScope(
        kind="project",
        id="project-a",
        surface="freezone",
        canvas_id="canvas-a",
        agent_id="agent-2",
    )
    assert scope.to_dict() == {
        "kind": "project",
        "id": "project-a",
        "surface": "freezone",
        "canvasId": "canvas-a",
        "agentId": "agent-2",
    }


def test_chat_scope_defaults_freezone_agent_to_main() -> None:
    scope = ChatScope.from_payload(
        {
            "kind": "project",
            "id": "project-a",
            "surface": "freezone",
            "canvasId": "canvas-a",
        }
    )

    assert scope.agent_id == "main"
    assert scope.to_dict()["agentId"] == "main"


def test_hermes_workspace_profile_treats_freezone_agent_profiles_as_freezone() -> None:
    from novelvideo.chat import hermes_pool

    assert (
        hermes_pool._workspace_profile_for_agent(
            "freezone:agent-2", "freezone_canvas", "freezone"
        )
        == "freezone"
    )
    assert (
        hermes_pool._workspace_profile_for_agent("main", "default", None) == "director"
    )


def test_legacy_freezone_scope_still_uses_legacy_chat_db(monkeypatch, tmp_path):
    state_root = tmp_path / "state"
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(state_root))

    scope = ChatScope(kind="freezone", id="project-a")
    chat_store.append_message("admin", scope, "user", "legacy")

    assert chat_store.list_messages("admin", scope)[0]["content"] == "legacy"
    assert (state_root / "admin" / "_freezone" / "project-a" / "chat.db").exists()


def test_json_render_reply_normalizer_unwraps_fenced_ui_spec():
    content = """请查看：

```json-render
<ui-spec>
{
  "type": "character_showcase",
  "root": "root",
  "elements": {
    "root": {
      "type": "Stack",
      "props": {},
      "children": ["portrait"]
    },
    "portrait": {
      "type": "Image",
      "props": {"src": "/static/projects/demo/portrait.png", "alt": "肖像"},
      "children": []
    }
  }
}
</ui-spec>
```"""

    normalized = chat_service._normalize_json_render_reply(content)

    assert "```" not in normalized
    assert '<ui-spec type="character_showcase">' in normalized
    assert '"type": "Image"' in normalized


def test_json_render_reply_normalizer_repairs_missing_trailing_brace():
    content = """<ui-spec>{"type":"character_showcase","root":"root","elements":{"root":{"type":"Stack","props":{},"children":[]}}</ui-spec>"""

    normalized = chat_service._normalize_json_render_reply(content)

    assert "格式校验失败" not in normalized
    assert '"elements": {' in normalized
    assert normalized.rstrip().endswith("</ui-spec>")


def test_json_render_reply_normalizer_repairs_legacy_component_children_props():
    content = """<ui-spec>
{
  "type": "script_overview",
  "root": "root",
  "elements": {
    "root": {
      "type": "Stack",
      "props": {"row": false, "gap": 12},
      "children": ["heading", "badge", "body"]
    },
    "heading": {
      "type": "Heading",
      "props": {"level": 3, "children": "第 1 集脚本概览"},
      "children": []
    },
    "badge": {
      "type": "Badge",
      "props": {"children": "completed", "variant": "success"},
      "children": []
    },
    "body": {
      "type": "Text",
      "props": {"children": "脚本已经生成完成。", "variant": "body"},
      "children": []
    }
  }
}
</ui-spec>"""

    normalized = chat_service._normalize_json_render_reply(content)

    assert "格式校验失败" not in normalized
    assert '"direction": "column"' in normalized
    assert '"content": "第 1 集脚本概览"' in normalized
    assert '"label": "completed"' in normalized
    assert '"content": "脚本已经生成完成。"' in normalized
    assert '"children": "脚本已经生成完成。"' not in normalized


def test_json_render_reply_normalizer_blocks_invalid_ui_spec():
    content = "<ui-spec>{not json}</ui-spec>"

    normalized = chat_service._normalize_json_render_reply(content)

    assert "<ui-spec>" not in normalized
    assert "格式校验失败" in normalized


def test_json_render_reply_normalizer_accepts_media_bundle_array():
    spec_a = {
        "type": "character_showcase",
        "root": "root",
        "elements": {
            "root": {"type": "Stack", "props": {}, "children": ["portrait"]},
            "portrait": {
                "type": "Image",
                "props": {"src": "/static/projects/demo/portrait.png", "alt": "肖像"},
                "children": [],
            },
        },
    }
    spec_b = {
        "type": "sketch_gallery",
        "root": "root",
        "elements": {
            "root": {"type": "Stack", "props": {}, "children": ["sketch"]},
            "sketch": {
                "type": "Image",
                "props": {"src": "/static/projects/demo/sketch.png", "alt": "草图"},
                "children": [],
            },
        },
    }
    content = f'<ui-spec type="media_bundle">{json.dumps([spec_a, spec_b])}</ui-spec>'

    normalized = chat_service._normalize_json_render_reply(content)

    assert "格式校验失败" not in normalized
    assert normalized.count("<ui-spec") == 1
    assert '<ui-spec type="media_bundle">' in normalized
    assert '"type": "character_showcase"' in normalized
    assert '"type": "sketch_gallery"' in normalized


def test_json_render_reply_normalizer_wraps_embedded_canonical_json():
    spec = {
        "type": "sketch_gallery",
        "root": "root",
        "elements": {
            "root": {"type": "Stack", "props": {}, "children": ["sketch"]},
            "sketch": {
                "type": "Image",
                "props": {"src": "/static/projects/demo/sketch.png", "alt": "草图"},
                "children": [],
            },
        },
    }
    content = (
        f"已加载草图：\n\n{json.dumps(spec, ensure_ascii=False)}\n\n继续查看请告诉我。"
    )

    normalized = chat_service._normalize_json_render_reply(content)

    assert "已加载草图" in normalized
    assert "继续查看请告诉我" in normalized
    assert '<ui-spec type="sketch_gallery">' in normalized
    assert "/static/projects/demo/sketch.png" in normalized


def test_extract_tool_ui_specs_canonicalizes_tool_payload():
    payload = {
        "content": {
            "result": {
                "ok": True,
                "ui_spec": {
                    "type": "sketch_gallery",
                    "root": "root",
                    "elements": {
                        "root": {
                            "type": "Stack",
                            "props": {"row": True},
                            "children": ["image_1"],
                        },
                        "image_1": {
                            "type": "Image",
                            "props": {
                                "src": "/static/projects/demo/scene.png?v=1",
                                "alt": "场景",
                            },
                        },
                    },
                },
            }
        }
    }

    specs = chat_service._extract_tool_ui_specs(payload)

    assert len(specs) == 1
    assert specs[0]["type"] == "sketch_gallery"
    assert specs[0]["elements"]["root"]["props"]["direction"] == "row"
    assert specs[0]["elements"]["image_1"]["children"] == []


def test_extract_tool_ui_specs_parses_json_string_tool_result():
    payload = {
        "sessionUpdate": "tool_call_update",
        "content": json.dumps(
            {
                "ok": True,
                "ui_spec": {
                    "type": "sketch_gallery",
                    "root": "root",
                    "elements": {
                        "root": {
                            "type": "Stack",
                            "props": {"direction": "column"},
                            "children": ["image_1"],
                        },
                        "image_1": {
                            "type": "Image",
                            "props": {
                                "src": "/static/projects/demo/sketch.png?v=1",
                                "alt": "草图",
                            },
                        },
                    },
                },
            },
            ensure_ascii=False,
        ),
    }

    specs = chat_service._extract_tool_ui_specs(payload)

    assert len(specs) == 1
    assert specs[0]["type"] == "sketch_gallery"
    assert (
        specs[0]["elements"]["image_1"]["props"]["src"]
        == "/static/projects/demo/sketch.png?v=1"
    )


def test_extract_tool_chat_error_from_nested_tool_result_string():
    payload = {
        "sessionUpdate": "tool_call_update",
        "status": "completed",
        "result": json.dumps(
            {
                "ok": True,
                "data": [
                    {
                        "status": "failed",
                        "error": "Content filter triggered. Finish reason: 'content_filter'",
                        "chat_error": "模型内容安全过滤拦截了本次文本生成，请调整原文后重试。",
                    }
                ],
            },
            ensure_ascii=False,
        ),
    }

    assert (
        chat_service._extract_tool_chat_error(payload)
        == "模型内容安全过滤拦截了本次文本生成，请调整原文后重试。"
    )


def test_extract_tool_chat_error_ignores_raw_provider_error_without_hint():
    payload = {
        "sessionUpdate": "tool_call_update",
        "status": "completed",
        "result": {
            "error": "Content filter triggered. Finish reason: 'content_filter'",
            "provider_response_id": "resp_123",
        },
    }

    assert chat_service._extract_tool_chat_error(payload) is None


def test_extract_tool_chat_error_maps_render_prereq_task_error():
    raw_error = (
        "Render 重生未生成可用图片（mode=1x1_2-3, beats=[1, 2, 3]）："
        "Render 模式需要草图但未找到覆盖 beat 1-1 的草图"
    )
    payload = {
        "sessionUpdate": "tool_call_update",
        "status": "completed",
        "result": {
            "status": "failed",
            "error": raw_error,
        },
    }

    chat_error = chat_service._extract_tool_chat_error(payload)

    assert chat_error is not None
    assert "Render 任务没有生成可用图片" in chat_error
    assert "虾塘" in chat_error
    assert raw_error in chat_error


def test_extract_tool_chat_error_maps_generic_failed_task_error():
    payload = {
        "sessionUpdate": "tool_call_update",
        "status": "completed",
        "result": {
            "status": "failed",
            "error": "上游下载失败 token=secret-token provider_response_id=resp_123",
        },
    }

    chat_error = chat_service._extract_tool_chat_error(payload)

    assert chat_error is not None
    assert chat_error.startswith("任务执行失败：")
    assert "上游下载失败" in chat_error
    assert "secret-token" not in chat_error
    assert "resp_123" not in chat_error


def test_extract_tool_chat_error_maps_ok_false_without_error_text():
    payload = {
        "sessionUpdate": "tool_call_update",
        "status": "completed",
        "result": {"ok": False},
    }

    assert (
        chat_service._extract_tool_chat_error(payload)
        == "任务执行失败：接口返回 ok=false，但没有提供具体错误原因。"
    )


def test_freezone_suppresses_status_only_tool_lifecycle_failure():
    payload = {
        "sessionUpdate": "tool_call_update",
        "status": "failed",
    }

    assert chat_service._suppress_freezone_tool_lifecycle_error(
        payload,
        tool_mode="freezone_canvas",
    )
    assert not chat_service._suppress_freezone_tool_lifecycle_error(
        payload,
        tool_mode="default",
    )


def test_freezone_suppresses_canvas_bridge_tool_lifecycle_failure():
    payload = {
        "sessionUpdate": "tool_call_update",
        "status": "failed",
        "content": [
            {
                "type": "content",
                "content": {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "ok": False,
                            "tool_call_status": "failed",
                            "canvas_apply_status": "failed",
                            "errors": ["节点动作完成但未产出 imageUrl。"],
                            "user_message": "节点动作完成但未产出 imageUrl。",
                        },
                        ensure_ascii=False,
                    ),
                },
            }
        ],
    }

    assert chat_service._suppress_freezone_tool_lifecycle_error(
        payload,
        tool_mode="freezone_canvas",
    )


def test_freezone_keeps_tool_lifecycle_failure_with_business_payload():
    payload = {
        "sessionUpdate": "tool_call_update",
        "status": "failed",
        "result": {
            "status": "failed",
            "error": "前端桥接执行失败",
        },
    }

    assert not chat_service._suppress_freezone_tool_lifecycle_error(
        payload,
        tool_mode="freezone_canvas",
    )


def test_freezone_strips_status_only_lifecycle_failure_prefix():
    text = "任务执行失败：当前状态为 failed。\n\n已触发「Sketch from selected background」技能。"

    assert (
        chat_service._strip_freezone_tool_lifecycle_failure_text(
            text,
            tool_mode="freezone_canvas",
        )
        == "已触发「Sketch from selected background」技能。"
    )
    assert (
        chat_service._strip_freezone_tool_lifecycle_failure_text(
            text,
            tool_mode="default",
        )
        == text
    )


def test_freezone_hides_generic_tool_lifecycle_failure_error():
    assert (
        chat_service._visible_tool_chat_error_for_mode(
            "任务执行失败：当前状态为 failed。",
            tool_mode="freezone_canvas",
        )
        is None
    )
    assert (
        chat_service._visible_tool_chat_error_for_mode(
            "任务执行失败：当前状态为 failed。",
            tool_mode="default",
        )
        == "任务执行失败：当前状态为 failed。"
    )


def test_append_tool_ui_specs_adds_block_when_model_did_not_write_one():
    spec = {
        "type": "character_showcase",
        "root": "root",
        "elements": {
            "root": {"type": "Stack", "props": {}, "children": ["portrait"]},
            "portrait": {
                "type": "Image",
                "props": {
                    "src": "/static/projects/demo/portrait.png?v=1",
                    "alt": "肖像",
                },
                "children": [],
            },
        },
    }

    content = chat_service._append_tool_ui_specs("已展示肖像。", [spec])

    assert content.startswith("已展示肖像。")
    assert '<ui-spec type="character_showcase">' in content
    assert "/static/projects/demo/portrait.png?v=1" in content


def test_append_tool_ui_specs_ignores_placeholder_ui_spec_chatter():
    spec = {
        "type": "character_showcase",
        "root": "root",
        "elements": {
            "root": {"type": "Stack", "props": {}, "children": ["portrait"]},
            "portrait": {
                "type": "Image",
                "props": {
                    "src": "/static/projects/demo/portrait.png?v=1",
                    "alt": "肖像",
                },
                "children": [],
            },
        },
    }

    content = chat_service._append_tool_ui_specs(
        "\n".join(
            [
                "首先，调用dramaclaw_get_character_media工具获取角色肖像信息：",
                "<ui-spec> JSON has been generated and will be automatically rendered by the backend.",
                "所有图片都已按规范渲染为UI画廊，您可以直接查看。",
                "如需查看其他内容，请告诉我。",
            ]
        ),
        [spec],
    )

    assert "dramaclaw_get_character_media" not in content
    assert "automatically rendered" not in content
    assert "UI画廊" not in content
    assert "如需查看其他内容" in content
    assert '<ui-spec type="character_showcase">' in content
    assert "/static/projects/demo/portrait.png?v=1" in content


def test_append_tool_ui_specs_replaces_truncated_embedded_media_json():
    spec = {
        "type": "sketch_gallery",
        "root": "root",
        "elements": {
            "root": {"type": "Stack", "props": {}, "children": ["sketch"]},
            "sketch": {
                "type": "Image",
                "props": {"src": "/static/projects/demo/sketch.png", "alt": "草图"},
                "children": [],
            },
        },
    }
    truncated_json = (
        '{"type": "sketch_gallery", "root": "root", "elements": '
        '{"root": {"type": "Stack", "props": {}, "children": ["sketch"]}}'
    )

    content = chat_service._append_tool_ui_specs(
        f"已为您展示草图：\n\n{truncated_json}\n\n继续查看请告诉我。",
        [spec],
    )

    assert "已为您展示草图" in content
    assert "继续查看请告诉我" in content
    assert truncated_json not in content
    assert '<ui-spec type="sketch_gallery">' in content
    assert "/static/projects/demo/sketch.png" in content


def test_ui_spec_json_is_generated_before_wrapping_tags():
    spec = {
        "type": "character_showcase",
        "root": "root",
        "elements": {
            "root": {"type": "Stack", "props": {}, "children": ["portrait"]},
            "portrait": {
                "type": "Image",
                "props": {
                    "src": "/static/projects/demo/portrait.png?v=1",
                    "alt": "肖像",
                },
                "children": [],
            },
        },
    }

    spec_type, json_text = chat_service._ui_spec_json(spec)
    wrapped = chat_service._wrap_ui_spec_json(spec_type, json_text)

    assert spec_type == "character_showcase"
    assert "<ui-spec" not in json_text
    assert "</ui-spec>" not in json_text
    assert wrapped.startswith('<ui-spec type="character_showcase">')
    assert wrapped.endswith("</ui-spec>")


def test_append_tool_ui_specs_keeps_image_specs_separate_and_ordered():
    portrait_spec = {
        "type": "character_showcase",
        "root": "root",
        "elements": {
            "root": {"type": "Stack", "props": {}, "children": ["portrait"]},
            "portrait": {
                "type": "Image",
                "props": {
                    "src": "/static/projects/demo/portrait.png?v=1",
                    "alt": "肖像",
                    "overlayTitle": "江念",
                },
                "children": [],
            },
        },
    }
    sketch_spec = {
        "type": "sketch_gallery",
        "root": "root",
        "elements": {
            "root": {"type": "Stack", "props": {}, "children": ["sketch"]},
            "sketch": {
                "type": "Image",
                "props": {
                    "src": "/static/projects/demo/sketch.png?v=1",
                    "alt": "草图",
                    "overlayTitle": "Beat 1 草图",
                },
                "children": [],
            },
        },
    }

    content = chat_service._append_tool_ui_specs(
        "已展示媒体。", [portrait_spec, sketch_spec]
    )

    assert content.count("<ui-spec") == 2
    assert '<ui-spec type="character_showcase">' in content
    assert '<ui-spec type="sketch_gallery">' in content
    assert '"type": "character_showcase"' in content
    assert '"type": "sketch_gallery"' in content
    assert content.index('<ui-spec type="character_showcase">') < content.index(
        '<ui-spec type="sketch_gallery">'
    )
    assert content.index("/static/projects/demo/portrait.png?v=1") < content.index(
        "/static/projects/demo/sketch.png?v=1"
    )


def test_append_tool_ui_specs_merges_adjacent_character_showcase_specs():
    first_spec = {
        "type": "character_showcase",
        "root": "root",
        "elements": {
            "root": {"type": "Stack", "props": {}, "children": ["portrait"]},
            "portrait": {
                "type": "Image",
                "props": {
                    "src": "/static/projects/demo/jiang-nian.png?v=1",
                    "alt": "江念",
                    "overlayTitle": "江念",
                },
                "children": [],
            },
        },
    }
    second_spec = {
        "type": "character_showcase",
        "root": "root",
        "elements": {
            "root": {"type": "Stack", "props": {}, "children": ["portrait"]},
            "portrait": {
                "type": "Image",
                "props": {
                    "src": "/static/projects/demo/luo-xi.png?v=1",
                    "alt": "洛曦",
                    "overlayTitle": "洛曦",
                },
                "children": [],
            },
        },
    }

    content = chat_service._append_tool_ui_specs(
        "已展示角色。", [first_spec, second_spec]
    )

    assert content.count('<ui-spec type="character_showcase">') == 1
    assert "/static/projects/demo/jiang-nian.png?v=1" in content
    assert "/static/projects/demo/luo-xi.png?v=1" in content
    assert '"portrait_2"' in content
    assert content.index("/static/projects/demo/jiang-nian.png?v=1") < content.index(
        "/static/projects/demo/luo-xi.png?v=1"
    )


def test_append_tool_ui_specs_merges_same_category_video_and_audio_specs():
    video_a = {
        "type": "keyframe_video",
        "root": "root",
        "elements": {
            "root": {"type": "Stack", "props": {}, "children": ["video"]},
            "video": {
                "type": "Video",
                "props": {"src": "/static/projects/demo/beat-1.mp4", "title": "Beat 1"},
                "children": [],
            },
        },
    }
    video_b = {
        "type": "keyframe_video",
        "root": "root",
        "elements": {
            "root": {"type": "Stack", "props": {}, "children": ["video"]},
            "video": {
                "type": "Video",
                "props": {"src": "/static/projects/demo/beat-2.mp4", "title": "Beat 2"},
                "children": [],
            },
        },
    }
    audio_a = {
        "type": "audio_list",
        "root": "root",
        "elements": {
            "root": {"type": "Stack", "props": {}, "children": ["audio"]},
            "audio": {
                "type": "Audio",
                "props": {"src": "/static/projects/demo/beat-1.mp3", "title": "Beat 1"},
                "children": [],
            },
        },
    }
    audio_b = {
        "type": "audio_list",
        "root": "root",
        "elements": {
            "root": {"type": "Stack", "props": {}, "children": ["audio"]},
            "audio": {
                "type": "Audio",
                "props": {"src": "/static/projects/demo/beat-2.mp3", "title": "Beat 2"},
                "children": [],
            },
        },
    }

    content = chat_service._append_tool_ui_specs(
        "已展示媒体。", [video_a, video_b, audio_a, audio_b]
    )

    assert content.count('<ui-spec type="keyframe_video">') == 1
    assert content.count('<ui-spec type="audio_list">') == 1
    assert content.index("/static/projects/demo/beat-1.mp4") < content.index(
        "/static/projects/demo/beat-2.mp4"
    )
    assert content.index("/static/projects/demo/beat-2.mp4") < content.index(
        "/static/projects/demo/beat-1.mp3"
    )
    assert content.index("/static/projects/demo/beat-1.mp3") < content.index(
        "/static/projects/demo/beat-2.mp3"
    )


def test_append_tool_ui_specs_keeps_same_src_across_different_categories():
    shared_src = "/static/projects/demo/shared.png?v=1"
    portrait_spec = {
        "type": "character_showcase",
        "root": "root",
        "elements": {
            "root": {"type": "Stack", "props": {}, "children": ["portrait"]},
            "portrait": {
                "type": "Image",
                "props": {"src": shared_src, "alt": "肖像", "overlayTitle": "角色肖像"},
                "children": [],
            },
        },
    }
    sketch_spec = {
        "type": "sketch_gallery",
        "root": "root",
        "elements": {
            "root": {"type": "Stack", "props": {}, "children": ["sketch"]},
            "sketch": {
                "type": "Image",
                "props": {"src": shared_src, "alt": "草图", "overlayTitle": "草图候选"},
                "children": [],
            },
        },
    }

    content = chat_service._append_tool_ui_specs(
        "已展示媒体。", [portrait_spec, sketch_spec]
    )

    assert content.count("<ui-spec") == 2
    assert content.count(shared_src) == 2
    assert "角色肖像" in content
    assert "草图候选" in content


def test_split_ui_specs_from_text_extracts_model_written_blocks():
    spec = {
        "type": "sketch_gallery",
        "root": "root",
        "elements": {
            "root": {"type": "Stack", "props": {}, "children": ["image"]},
            "image": {
                "type": "Image",
                "props": {"src": "/static/projects/demo/sketch.png", "alt": "草图"},
                "children": [],
            },
        },
    }
    content = (
        "以下是草图：\n\n"
        f"<ui-spec>{json.dumps(spec, ensure_ascii=False)}</ui-spec>\n\n"
        "展示完成。"
    )

    text, specs = chat_service._split_ui_specs_from_text(content)

    assert "<ui-spec" not in text
    assert text == "以下是草图：\n\n展示完成。"
    assert len(specs) == 1
    assert specs[0]["type"] == "sketch_gallery"
    assert specs[0]["elements"]["image"]["children"] == []


def test_append_tool_ui_specs_does_not_duplicate_existing_ui_spec():
    existing_spec = {
        "type": "character_showcase",
        "root": "root",
        "elements": {
            "root": {"type": "Stack", "props": {}, "children": ["portrait"]},
            "portrait": {
                "type": "Image",
                "props": {"src": "/static/projects/demo/portrait.png", "alt": "肖像"},
                "children": [],
            },
        },
    }
    tool_spec = {
        "type": "sketch_gallery",
        "root": "root",
        "elements": {
            "root": {"type": "Stack", "props": {}, "children": ["sketch"]},
            "sketch": {
                "type": "Image",
                "props": {"src": "/static/projects/demo/sketch.png", "alt": "草图"},
                "children": [],
            },
        },
    }

    content = chat_service._append_tool_ui_specs(
        f"已有展示\n<ui-spec>{json.dumps(existing_spec, ensure_ascii=False)}</ui-spec>",
        [tool_spec],
    )

    assert content.count("<ui-spec") == 1
    assert "已有展示" in content
    assert "/static/projects/demo/portrait.png" in content
    assert "/static/projects/demo/sketch.png" not in content


def test_dramaclaw_get_sketch_candidates_displays_pool_candidates(monkeypatch):
    from novelvideo.chat import dramaclaw_mcp

    plugin = dramaclaw_mcp._plugin("dramaclaw")

    def fake_request(method, path, **kwargs):
        assert method == "GET"
        assert path == "/api/v1/projects/project-a/episodes/1/beats/3/sketch-candidates"
        return {
            "ok": True,
            "data": {
                "episode": 1,
                "beat": 3,
                "current_sketch_url": "/static/current.png",
                "candidate_count": 1,
                "candidates": [
                    {
                        "id": "sketch_pool",
                        "url": "/static/candidate.png",
                        "generated_at": "2026-01-01T00:00:00",
                        "stale": False,
                    }
                ],
            },
        }

    monkeypatch.setattr(plugin, "_request", fake_request)

    payload = json.loads(
        plugin._handle_get_sketch_candidates(
            {
                "project_id": "project-a",
                "episode": 1,
                "beat": 3,
            }
        )
    )

    assert payload["ok"] is True
    assert payload["media_kind"] == "sketch_candidate"
    assert payload["candidate_count"] == 1
    assert payload["ui_spec"]["type"] == "sketch_gallery"
    assert "candidate.png" in json.dumps(payload["ui_spec"], ensure_ascii=False)


def test_dramaclaw_get_sketches_does_not_use_pool_candidates(monkeypatch, tmp_path):
    from novelvideo.chat import dramaclaw_mcp

    plugin = dramaclaw_mcp._plugin("dramaclaw")
    project_dir = tmp_path / "project"
    sketch_dir = project_dir / "grids" / "ep001" / "sketch"
    sketch_dir.mkdir(parents=True)
    (sketch_dir / "beat_01_t123.png").write_bytes(b"fake")

    monkeypatch.setenv("DRAMACLAW_PROJECT_OUTPUT_DIR", str(project_dir))
    monkeypatch.setattr(
        plugin,
        "_request",
        lambda method, path, **kwargs: {
            "ok": True,
            "beats": [
                {
                    "beat_number": 1,
                    "sketch_url": "",
                    "frame_url": "",
                }
            ],
        },
    )

    payload = json.loads(
        plugin._handle_get_sketches(
            {
                "project_id": "project-a",
                "episode": 1,
            }
        )
    )

    assert payload["ok"] is True
    assert payload["sketches"][0]["sketch_url"] == ""
    assert payload["ui_spec"] is None


def test_fmv_skill_guidance_is_only_appended_to_canvas_instructions():
    guidance = chat_service._CODEX_FMV_INTERACTIVE_STORY_INSTRUCTIONS
    from novelvideo.freezone.workflow_planning import WORKFLOW_PLANNING_INSTRUCTIONS

    instructions = chat_service._codex_developer_instructions("freezone_canvas")
    assert instructions.startswith(
        chat_service._CODEX_FREEZONE_DEVELOPER_INSTRUCTIONS + "\n" + guidance
    )
    assert WORKFLOW_PLANNING_INSTRUCTIONS in instructions
    assert chat_service.CANVAS_FINAL_RESPONSE_INSTRUCTIONS in instructions
    assert "canvas_receipts=[]" not in instructions
    assert '"type": "object"' not in instructions
    for mode in (None, "", "default"):
        assert chat_service._codex_developer_instructions(mode) == chat_service._CODEX_DEVELOPER_INSTRUCTIONS
    assert "list_mcp_resources" in guidance
    assert "read_mcp_resource" in guidance
    assert "Do not ask for video model, duration, resolution, or audio" in guidance
    assert "stage-guidance" in guidance
    assert "without treating 'next step' alone as confirmation" in guidance
    assert "proposal-only" not in guidance.lower()


def _codex_turn_events(text, *, tool=None, disposition="completed"):
    events = [
        SimpleNamespace(type="thread_started", thread_id="codex-thread", turn_id="t")
    ]
    if tool is not None:
        events.append(tool)
    events += [
        backend_sdk.ChatBackendEvent(
            type="item_started", item={"type": "agentMessage", "id": "m-1", "text": ""},
        ),
        backend_sdk.ChatBackendEvent(
            type="item_delta", item_id="m-1", name="text", text=text,
        ),
        SimpleNamespace(type="assistant_delta", text=text),
        backend_sdk.ChatBackendEvent(
            type="item_completed", item={"type": "agentMessage", "id": "m-1", "text": text},
        ),
        SimpleNamespace(
            type="turn_completed",
            thread_id="codex-thread",
            turn_id="t",
            status=disposition,
            disposition=disposition,
            error=None,
        ),
        SimpleNamespace(type="complete", thread_id="codex-thread", text=text),
    ]
    return events


_READ_NODE_DETAIL = SimpleNamespace(
    type="tool_updated",
    text="[mcp:completed] dramaclaw.freezone_get_node_detail",
    name="dramaclaw.freezone_get_node_detail",
    call_id="call-read",
    status="completed",
    input={"node_id": "image-a"},
    output={"content": [{"type": "text", "text": "{}"}]},
    structured={"ok": True, "status": "failed"},
    error=None,
)

_READ_ONLY_ANSWER = "工作流失败，未生成视频。"
_LEGACY_ENVELOPE = json.dumps(
    {"message": _READ_ONLY_ANSWER, "mode": "read_only", "canvas_receipts": []},
    ensure_ascii=False,
)


def _completed_tool_event(name, *, call_id, tool_input, structured):
    return backend_sdk.ChatBackendEvent(
        type="tool_updated",
        text=f"[mcp:completed] dramaclaw.{name}",
        name=f"dramaclaw.{name}",
        call_id=call_id,
        turn_id="runtime-turn",
        status="completed",
        input=tool_input,
        structured=structured,
    )


def _pending_workflow_clarification_tool_events(operation_id):
    return [
        _completed_tool_event(
            "freezone_begin_agent_product_generation",
            call_id="call-admit",
            tool_input={"product_kind": "workflow_result"},
            structured={
                "ok": True,
                "status": "reserved",
                "operation_id": operation_id,
            },
        ),
        _completed_tool_event(
            "freezone_prepare_workflow_plan_draft",
            call_id="call-prepare",
            tool_input={"operation_id": operation_id, "plan": {}},
            structured={
                "ok": True,
                "status": "video_model_clarification_required",
                "draft_created": False,
                "required_choice": "compatible_video_model",
            },
        ),
        _completed_tool_event(
            "freezone_request_user_clarification",
            call_id="call-clarification",
            tool_input={"clarification_id": "clarify-model"},
            structured={
                "ok": False,
                "status": "clarification_frontend_timeout",
                "clarification_status": "pending_user_input",
                "clarification_id": "clarify-model",
            },
        ),
    ]


@pytest.mark.anyio
async def test_codex_turn_cancels_undelivered_agent_product_admission(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("NOVELVIDEO_RUNTIME_DIR", str(tmp_path / "runtime"))
    operation_id = "agent_product_pending"
    admission = SimpleNamespace(
        type="tool_updated",
        text="[mcp:completed] dramaclaw.freezone_begin_agent_product_generation",
        name="dramaclaw.freezone_begin_agent_product_generation",
        call_id="call-admit",
        status="completed",
        input={"product_kind": "workflow_result"},
        output={
            "structuredContent": {
                "ok": True,
                # Mirror the actual MCP envelope returned by the begin tool.
                "status": "reserved",
                "operation_id": operation_id,
            }
        },
        structured=None,
        error=None,
    )

    class FakeThread:
        async def stream(self, _prompt):
            for event in _codex_turn_events(_READ_ONLY_ANSWER, tool=admission):
                yield event

    async def fake_create_token(*_args, **_kwargs):
        return "agent-token"

    class FakeAuthPort:
        async def revoke_agent_session(self, _token):
            return None

    cancelled = []

    async def cancel_turn_operations(operation_ids, *, project_dir, ctx):
        cancelled.append((set(operation_ids), project_dir, ctx.project_id))

    monkeypatch.setattr(
        chat_service, "_create_page_agent_session_token", fake_create_token
    )
    monkeypatch.setattr(
        chat_service, "_build_codex_thread", lambda *_args, **_kwargs: FakeThread()
    )
    monkeypatch.setattr(chat_service, "get_auth_session_port", lambda: FakeAuthPort())
    monkeypatch.setattr(hermes_sdk, "_issue_turn_capability", lambda **_kwargs: None)
    monkeypatch.setattr(
        chat_service,
        "_cancel_turn_agent_product_operations",
        cancel_turn_operations,
        raising=False,
    )

    async def collect_event(_event):
        return None

    state_dir = tmp_path / "project-state"
    project_ctx = SimpleNamespace(project_id="project-a")
    await chat_service._stream_assistant_reply_codex(
        "admin",
        "project-a",
        "prepare a workflow",
        collect_event,
        project_state_dir=state_dir,
        project_context=project_ctx,
        tool_mode="freezone_canvas",
        surface_context={"freezone_canvas_id": "canvas-a"},
        store_scope=ChatScope(
            kind="project",
            id="project-a",
            surface="freezone",
            canvas_id="canvas-a",
            agent_id="main",
            state_dir=str(state_dir),
        ),
        turn_id="business-turn",
        route_prompt="prepare a workflow",
    )

    assert cancelled == [({operation_id}, state_dir, "project-a")]


@pytest.mark.parametrize(
    "clarification_status",
    ["video_model_clarification_required", "generation_mode_clarification_required"],
)
def test_pending_workflow_clarification_is_not_cancelled(clarification_status):
    operation_id = "agent_product_pending_clarification"
    unrelated_operation_id = "agent_product_unrelated"
    events = _pending_workflow_clarification_tool_events(operation_id)
    events[1].structured["status"] = clarification_status
    events.insert(
        1,
        _completed_tool_event(
            "freezone_begin_agent_product_generation",
            call_id="call-admit-unrelated",
            tool_input={"product_kind": "recipe_result"},
            structured={
                "ok": True,
                "status": "reserved",
                "operation_id": unrelated_operation_id,
            },
        ),
    )
    tracker = chat_service._TurnAgentProductOperationTracker()

    for event in events:
        tracker.observe(event)

    assert tracker.cancellation_ids() == {unrelated_operation_id}


@pytest.mark.anyio
@pytest.mark.parametrize(
    "reply_text",
    [
        _READ_ONLY_ANSWER,
        # Threads opened before #862 may still answer in the old envelope.
        _LEGACY_ENVELOPE,
        "```json\n" + _LEGACY_ENVELOPE + "\n```",
    ],
    ids=["plain", "legacy_envelope", "fenced_legacy_envelope"],
)
async def test_codex_freezone_read_only_reply_is_delivered_in_one_turn(
    monkeypatch, tmp_path, reply_text
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("NOVELVIDEO_RUNTIME_DIR", str(tmp_path / "runtime"))
    prompts = []
    build_kwargs = []
    events = []
    revoked = []

    async def fake_authorize(**_kwargs):
        return None

    async def fake_create_token(*_args, **_kwargs):
        return "agent-token"

    class FakeAuthPort:
        async def revoke_agent_session(self, token):
            revoked.append(token)

    class FakeThread:
        async def stream(self, prompt):
            prompts.append(prompt)
            for event in _codex_turn_events(reply_text, tool=_READ_NODE_DETAIL):
                yield event

    monkeypatch.setattr(chat_service, "authorize_hermes_launch", fake_authorize)
    monkeypatch.setattr(
        chat_service, "_create_page_agent_session_token", fake_create_token
    )

    def fake_build_thread(*_args, **kwargs):
        build_kwargs.append(kwargs)
        return FakeThread()

    monkeypatch.setattr(chat_service, "_build_codex_thread", fake_build_thread)
    monkeypatch.setattr(chat_service, "get_auth_session_port", lambda: FakeAuthPort())
    monkeypatch.setattr(hermes_sdk, "_issue_turn_capability", lambda **_kwargs: None)

    async def collect_event(event):
        events.append(event)

    project_state_dir = tmp_path / "state" / "admin" / "project-a"
    scope = ChatScope(
        kind="project",
        id="project-a",
        surface="freezone",
        canvas_id="canvas-a",
        agent_id="main",
        state_dir=str(project_state_dir),
    )
    request_prompt = "检查刚才工作流的真实状态，只回答一句话。"
    result = await chat_service._stream_assistant_reply_codex(
        "admin",
        "project-a",
        request_prompt,
        collect_event,
        project_state_dir=project_state_dir,
        tool_mode="freezone_canvas",
        surface_context={"freezone_canvas_id": "canvas-a"},
        store_scope=scope,
        turn_id="business-turn",
        route_prompt=request_prompt,
    )

    # One model turn: no format-repair prompt, no output schema, no thread reset.
    assert len(prompts) == 1
    assert build_kwargs[0]["request_prompt"] == request_prompt
    assert build_kwargs[0].get("output_schema") is None
    assert result is None
    assert events[-1] == {"type": "done", "message": None}
    assert [
        event["card"] for event in events
        if event["type"] == "item" and event["card"] is not None
        and event["card"]["type"] == "text"
    ] == [
        {"id": "m-1", "type": "text", "text": ""},
        {"id": "m-1", "type": "text", "text": "工作流失败，未生成视频。"},
    ]
    assert revoked == ["agent-token"]
    assert chat_service._get_codex_thread_id(
        "admin", "project-a", agent_profile="freezone:main", canvas_id="canvas-a",
        project_state_dir=project_state_dir,
    ) == "codex-thread"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "first_turn",
    [
        _codex_turn_events(_READ_ONLY_ANSWER, disposition="timeout"),
        _codex_turn_events(_READ_ONLY_ANSWER, disposition="interrupted"),
        _codex_turn_events("图片节点已创建成功。"),
    ],
    ids=["timeout", "interrupted", "unverified_claim"],
)
async def test_codex_freezone_turn_never_sends_a_second_prompt(
    monkeypatch, tmp_path, first_turn
):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("NOVELVIDEO_RUNTIME_DIR", str(tmp_path / "runtime"))
    prompts = []

    async def fake_authorize(**_kwargs):
        return None

    async def fake_create_token(*_args, **_kwargs):
        return "agent-token"

    class FakeAuthPort:
        async def revoke_agent_session(self, _token):
            return None

    class FakeThread:
        async def stream(self, prompt):
            prompts.append(prompt)
            for event in first_turn:
                yield event

    monkeypatch.setattr(chat_service, "authorize_hermes_launch", fake_authorize)
    monkeypatch.setattr(
        chat_service, "_create_page_agent_session_token", fake_create_token
    )
    monkeypatch.setattr(
        chat_service, "_build_codex_thread", lambda *_args, **_kwargs: FakeThread()
    )
    monkeypatch.setattr(chat_service, "get_auth_session_port", lambda: FakeAuthPort())
    monkeypatch.setattr(hermes_sdk, "_issue_turn_capability", lambda **_kwargs: None)

    async def collect_event(_event):
        return None

    result = await chat_service._stream_assistant_reply_codex(
        "admin",
        "project-a",
        "创建一个图片节点",
        collect_event,
        project_state_dir=tmp_path / "state" / "admin" / "project-a",
        tool_mode="freezone_canvas",
        surface_context={"freezone_canvas_id": "canvas-a"},
        store_scope=ChatScope(
            kind="project",
            id="project-a",
            surface="freezone",
            canvas_id="canvas-a",
            agent_id="main",
            state_dir=str(tmp_path / "state" / "admin" / "project-a"),
        ),
        turn_id="business-turn",
        route_prompt="创建一个图片节点",
    )

    assert len(prompts) == 1
    assert result is None


def test_prompt_names_the_compose_workspace_node_only_when_one_is_open(monkeypatch, tmp_path):
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("SUPERTALE_OPENFILM_STUDIO_ENABLED", "1")

    inside = chat_service._prompt_with_user_context(
        "admin",
        "project-a",
        "把第二段提前一秒",
        tool_mode="freezone_canvas",
        surface_context={
            "freezone_canvas_id": "canvas-a",
            "freezone_compose_node_id": "compose-1",
        },
    )
    assert "[FREEZONE_COMPOSE_WORKSPACE]" in inside
    assert "compose_node_id: compose-1" in inside
    assert "freezone_studio_get_film" in inside
    assert "Never rewrite this node's draftTimeline" in inside
    assert "canvas_id: canvas-a" in inside
    assert "auto_compose_video" not in inside

    outside = chat_service._prompt_with_user_context(
        "admin",
        "project-a",
        "把第二段提前一秒",
        tool_mode="freezone_canvas",
        surface_context={"freezone_canvas_id": "canvas-a"},
    )
    assert "[FREEZONE_COMPOSE_WORKSPACE]" not in outside
    assert "[FREEZONE_CANVAS_CONTEXT]" in outside
    assert "run_node_action with action auto_compose_video" in outside
    assert "through the normal canvas confirmation flow" in outside

    monkeypatch.delenv("SUPERTALE_OPENFILM_STUDIO_ENABLED", raising=False)
    disabled = chat_service._prompt_with_user_context(
        "admin",
        "project-a",
        "把第二段提前一秒",
        tool_mode="freezone_canvas",
        surface_context={
            "freezone_canvas_id": "canvas-a",
            "freezone_compose_node_id": "compose-1",
        },
    )
    assert "[FREEZONE_COMPOSE_WORKSPACE]" not in disabled

    mainline = chat_service._prompt_with_user_context(
        "admin",
        "project-a",
        "hello",
        surface_context={"freezone_compose_node_id": "compose-1"},
    )
    assert "[FREEZONE_COMPOSE_WORKSPACE]" not in mainline
    assert "auto_compose_video" not in mainline


@pytest.fixture
def codex_turn_runtime(monkeypatch, tmp_path):
    from novelvideo.chat.backend_sdk import ChatBackendEvent

    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("NOVELVIDEO_RUNTIME_DIR", str(tmp_path / "runtime"))
    started, finish = asyncio.Event(), asyncio.Event()
    revoked, prompts = [], []

    class Auth:
        async def revoke_agent_session(self, token):
            revoked.append(token)

    async def authorize(**kwargs):
        return SimpleNamespace()

    async def token(*args, **kwargs):
        return "new-token"

    class Thread:
        async def stream(self, prompt):
            prompts.append(prompt)
            yield ChatBackendEvent(
                type="thread_started", thread_id="new-thread", turn_id="new-runtime"
            )
            started.set()
            await finish.wait()
            yield ChatBackendEvent(type="complete", text="Done")

    def snapshot(thread_id, *, include_turns=False):
        return SimpleNamespace(status=SimpleNamespace(type="active"), turns=[])

    monkeypatch.setattr(chat_service, "authorize_hermes_launch", authorize)
    monkeypatch.setattr(chat_service, "_turn_operation_finalizer", lambda _: None)
    monkeypatch.setattr(chat_service, "_create_page_agent_session_token", token)
    monkeypatch.setattr(chat_service, "_build_codex_thread", lambda *args, **kwargs: Thread())
    monkeypatch.setattr(chat_service, "get_auth_session_port", lambda: Auth())
    monkeypatch.setattr(hermes_sdk, "_issue_turn_capability", lambda **kwargs: None)
    monkeypatch.setattr(chat_service, "_codex_thread_snapshot", snapshot, raising=False)
    return SimpleNamespace(started=started, finish=finish, revoked=revoked, prompts=prompts)


async def _ignore_turn_event(event):
    pass


def _persist_test_turn(tmp_path, *, scope=None, lock_project="project-a"):
    scope = scope or ChatScope(kind="home")
    token_file = tmp_path / "old.token"
    token_file.write_text("old-token")
    chat_service._set_active_codex_turn("test-user", "old-scope", {
        "thread_id": "old-thread", "turn_id": "old-runtime",
        "business_turn_id": "old-business", "started_at": 123.5,
        "lock_key": chat_service._chat_run_lock_key(lock_project),
        "token_file": str(token_file), "store_scope": scope.to_dict(),
        "store_state_dir": scope.state_dir,
        "project_state_dir": str(tmp_path), "agent_profile": "freezone:main",
        "structured_canvas_reply": scope.surface == "freezone",
    })
    return token_file, scope


@pytest.mark.asyncio
async def test_concurrent_codex_starts_create_one_turn(codex_turn_runtime):
    runtime = codex_turn_runtime
    first = asyncio.create_task(chat_service.stream_assistant_reply(
        "test-user", "project-a", "hello", _ignore_turn_event,
        backend="codex", turn_id="first-business",
    ))
    try:
        await asyncio.wait_for(runtime.started.wait(), 2)
        with pytest.raises(chat_service.ChatTurnBusyError) as error:
            await chat_service.stream_assistant_reply(
                "test-user", "project-b", "hello", _ignore_turn_event,
                backend="codex", turn_id="second-business",
            )
        assert str(error.value) == "当前用户已有 AI 对话正在处理中，请稍后再试。"
        assert error.value.turn_id == "first-business"
        assert len(runtime.prompts) == 1
    finally:
        runtime.finish.set()
        await first


@pytest.mark.asyncio
async def test_start_lock_blocks_start_before_codex_registration(codex_turn_runtime, monkeypatch):
    runtime = codex_turn_runtime
    entered = asyncio.Event()

    async def delayed_token(*args, **kwargs):
        entered.set()
        await runtime.finish.wait()
        return "new-token"

    monkeypatch.setattr(chat_service, "_create_page_agent_session_token", delayed_token)
    first = asyncio.create_task(chat_service.stream_assistant_reply(
        "test-user", "project-a", "hello", _ignore_turn_event,
        backend="codex", turn_id="first-business",
    ))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        with pytest.raises(chat_service.ChatTurnBusyError) as error:
            await chat_service.stream_assistant_reply(
                "test-user", "", "hello", _ignore_turn_event,
                backend="codex", turn_id="second-business",
            )
        assert error.value.turn_id == "first-business"
    finally:
        runtime.finish.set()
        await first
    assert len(runtime.prompts) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("check_error", [False, True])
async def test_persisted_running_turn_blocks_new_start(
    codex_turn_runtime, monkeypatch, tmp_path, check_error
):
    token_file, _ = _persist_test_turn(tmp_path)
    if check_error:
        def snapshot(*args, **kwargs):
            raise RuntimeError("read unavailable")
        monkeypatch.setattr(chat_service, "_codex_thread_snapshot", snapshot)
    with pytest.raises(chat_service.ChatTurnBusyError) as error:
        await chat_service.stream_assistant_reply(
            "test-user", "project-b", "hello", _ignore_turn_event,
            backend="codex", turn_id="new-business",
        )
    assert error.value.turn_id == "old-business"
    assert token_file.read_text() == "old-token"
    assert codex_turn_runtime.prompts == []


@pytest.mark.asyncio
async def test_stale_turn_is_finalized_before_next_start(codex_turn_runtime, monkeypatch, tmp_path):
    token_file, scope = _persist_test_turn(tmp_path)
    monkeypatch.setattr(chat_service, "_codex_thread_snapshot", lambda *args, **kwargs: None)
    codex_turn_runtime.finish.set()
    await chat_service.stream_assistant_reply(
        "test-user", "project-b", "hello", _ignore_turn_event,
        backend="codex", turn_id="new-business",
    )
    assert codex_turn_runtime.revoked == ["old-token", "new-token"]
    assert token_file.exists() is False
    assert chat_service._load_active_codex_turns("test-user") == {}
    assert [m["content"] for m in chat_store.list_messages("test-user", scope)] == [
        "本轮请求已中断。"
    ]
    assert len(codex_turn_runtime.prompts) == 1


@pytest.mark.asyncio
async def test_finalizer_claim_is_conditional_and_idempotent(codex_turn_runtime, tmp_path):
    scope = ChatScope(kind="project", id="project-a", surface="freezone",
                      canvas_id="canvas-a", agent_id="main", state_dir=str(tmp_path))
    token_file, _ = _persist_test_turn(tmp_path, scope=scope)
    assert await chat_service.finalize_codex_turn(
        "test-user", "old-scope", "wrong-turn", "cancelled"
    ) is None
    assert token_file.read_text() == "old-token"
    claimed = await chat_service.finalize_codex_turn(
        "test-user", "old-scope", "old-runtime", "cancelled"
    )
    assert claimed["turn_id"] == "old-runtime"
    assert await chat_service.finalize_codex_turn(
        "test-user", "old-scope", "old-runtime", "cancelled"
    ) is None
    assert codex_turn_runtime.revoked == ["old-token"]
    assert token_file.exists() is False
    assert chat_service._load_active_codex_turns("test-user") == {}
    assert [(m["role"], m["content"]) for m in chat_store.list_messages("test-user", scope)] == [
        ("system", "已取消本轮请求。")
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("status, notice", [
    ("completed", []), ("interrupted", ["已取消本轮请求。"]),
    ("failed", []), (None, ["本轮请求已中断。"]),
    ("missing", ["本轮请求已中断。"]),
])
async def test_stale_turn_disposition_from_codex(
    codex_turn_runtime, monkeypatch, tmp_path, status, notice
):
    scope = ChatScope(kind="project", id="project-a", surface="freezone",
                      canvas_id="canvas-a", agent_id="main", state_dir=str(tmp_path))
    token_file, _ = _persist_test_turn(tmp_path, scope=scope)

    def snapshot(thread_id, *, include_turns=False):
        if status is None:
            return None
        turns = [] if status == "missing" else [SimpleNamespace(id="old-runtime", status=status)]
        return SimpleNamespace(status=SimpleNamespace(type="idle"), turns=turns)

    monkeypatch.setattr(chat_service, "_codex_thread_snapshot", snapshot)
    assert await chat_service.active_chat_turn("test-user", "project-a") is None
    assert token_file.exists() is False
    assert codex_turn_runtime.revoked == ["old-token"]
    assert chat_service._load_active_codex_turns("test-user") == {}
    assert [m["content"] for m in chat_store.list_messages("test-user", scope)] == notice


@pytest.mark.asyncio
async def test_codex_registration_failure_releases_credential(
    codex_turn_runtime, monkeypatch, tmp_path
):
    def fail_registration(*args):
        raise OSError("turn index unavailable")

    monkeypatch.setattr(chat_service, "_set_active_codex_turn", fail_registration)
    with pytest.raises(OSError, match="turn index unavailable"):
        await chat_service.stream_assistant_reply(
            "test-user", "project-a", "hello", _ignore_turn_event,
            backend="codex", turn_id="new-business",
        )
    assert codex_turn_runtime.revoked == ["new-token"]
    assert list((tmp_path / "runtime" / "codex" / "turn_tokens").glob("*.token")) == []
    assert await chat_service.active_chat_turn("test-user", "project-a") is None


@pytest.mark.asyncio
async def test_codex_starter_reports_sweeper_timeout(codex_turn_runtime, monkeypatch):
    runtime = codex_turn_runtime
    dispositions = []

    class Operation:
        async def finish(self, disposition):
            dispositions.append(disposition)

    monkeypatch.setattr(chat_service, "_turn_operation_finalizer", lambda _: Operation())
    monkeypatch.setenv("DRAMACLAW_CODEX_TURN_MAX_SECONDS", "60")
    monkeypatch.setattr(chat_service, "_control_codex_thread", lambda *_: True)
    scope = ChatScope(kind="home")
    task = asyncio.create_task(chat_service.stream_assistant_reply(
        "test-user", "project-a", "hello", _ignore_turn_event,
        backend="codex", turn_id="business", store_scope=scope,
    ))
    try:
        await asyncio.wait_for(runtime.started.wait(), 2)
        entries = chat_service._load_active_codex_turns("test-user")
        entry = next(iter(entries.values()))
        await chat_service.sweep_codex_turns(now=entry["started_at"] + 61)
    finally:
        runtime.finish.set()
        await task
    assert dispositions == ["timeout"]
    assert [m["content"] for m in chat_store.list_messages("test-user", scope)] == [
        "本轮请求超过最长 1 分钟，已停止。"
    ]


def test_codex_canvas_timeout_does_not_change_other_mcp_servers(monkeypatch):
    monkeypatch.setenv("DRAMACLAW_CANVAS_COMMAND_RESULT_TIMEOUT_SECONDS", "75")
    overrides = chat_service._codex_mcp_config_overrides(
        chat_service._dramaclaw_mcp_servers("freezone_canvas")
    )
    assert [entry for entry in overrides if ".tool_timeout_sec=" in entry] == [
        "mcp_servers.dramaclaw.tool_timeout_sec=105"
    ]


def test_build_codex_thread_retry_gate_follows_turn_token_file(monkeypatch, tmp_path):
    token_file = tmp_path / "turn-token"
    token_file.write_text("synthetic-token", encoding="utf-8")
    monkeypatch.setattr(
        chat_service, "ensure_user_codex_workspace",
        lambda *a, **kw: (tmp_path, tmp_path / "codex-home"),
    )
    monkeypatch.setattr(chat_service, "_build_codex_env", lambda *a, **kw: {})
    monkeypatch.setattr(
        chat_service, "_codex_turn_gateway_credentials",
        lambda _: ("synthetic-key", "http://127.0.0.1:1/v1"),
    )
    monkeypatch.setattr(chat_service, "_codex_gateway_config_overrides", lambda *a, **kw: ())
    monkeypatch.setattr(chat_service, "_codex_mcp_config_overrides", lambda *a, **kw: ())
    monkeypatch.setattr(chat_service, "_get_codex_thread_id", lambda *a, **kw: None)
    monkeypatch.setattr(chat_service, "_codex_bin_path", lambda: None)
    thread = chat_service._build_codex_thread(
        "test-user", "", "synthetic-token", agent_token_file=token_file,
    )
    assert thread._retry_allowed() is True
    token_file.unlink()
    assert thread._retry_allowed() is False
    without_token = chat_service._build_codex_thread(
        "test-user", "", "synthetic-token", agent_token_file=None,
    )
    assert without_token._retry_allowed is None
