from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import portalocker
import respx
from httpx import Response

from novelvideo import config
from novelvideo.api.routes import freezone as freezone_routes
from novelvideo.freezone import audio_node
from novelvideo.freezone.audio_node import (
    USER_VOICE_SCOPE,
    create_user_audio_voice,
    freezone_audio_eleven_music_output_path,
    freezone_audio_speech_output_path,
    list_user_audio_voices,
    resolve_user_audio_voice,
    user_audio_voices_index_path,
)
from novelvideo.model_gateway_settings import save_custom_newapi_gateway


@pytest.mark.parametrize("phase", ["acquire", "release"])
def test_account_voice_lock_maps_io_failure_and_closes_fd(tmp_path, monkeypatch, phase):
    monkeypatch.setattr(audio_node, "OUTPUT_DIR", tmp_path)
    path = audio_node.user_audio_voices_dir("alice") / ".voices.lock"
    original_lock, original_unlock = portalocker.lock, portalocker.unlock
    handles = []

    def fail(stream, *_flags):
        handles.append(stream)
        raise portalocker.exceptions.LockException("filesystem lock failed")

    monkeypatch.setattr(portalocker, "lock" if phase == "acquire" else "unlock", fail)
    with pytest.raises(OSError, match="voice storage lock"):
        with audio_node._user_audio_voice_lock("alice"):
            pass
    assert len(handles) == 1 and handles[0].closed
    with path.open("a+b") as probe:
        original_lock(probe, portalocker.LOCK_EX | portalocker.LOCK_NB)
        original_unlock(probe)


def test_account_voice_lock_excludes_other_writers_and_releases_after_error(tmp_path, monkeypatch):
    monkeypatch.setattr(audio_node, "OUTPUT_DIR", tmp_path)
    path = audio_node.user_audio_voices_dir("alice") / ".voices.lock"
    with pytest.raises(RuntimeError, match="save failed"):
        with audio_node._user_audio_voice_lock("alice"):
            with path.open("a+b") as probe:
                with pytest.raises(portalocker.exceptions.AlreadyLocked):
                    portalocker.lock(probe, portalocker.LOCK_EX | portalocker.LOCK_NB)
            raise RuntimeError("save failed")
    with path.open("a+b") as probe:
        portalocker.lock(probe, portalocker.LOCK_EX | portalocker.LOCK_NB)
        portalocker.unlock(probe)


@pytest.fixture(autouse=True)
def local_media_storage(monkeypatch):
    # These tests exercise audio delivery, not user-owned storage/network I/O.
    # Storage admission failures are covered by test_media_storage_preflight.
    from novelvideo.storage import media_preflight
    from novelvideo.model_gateway_settings import EffectiveMediaRelayConfig

    monkeypatch.setattr(media_preflight, "effective_media_storage_config", lambda: EffectiveMediaRelayConfig(
        source="environment", provider="aliyun_oss", ttl_seconds=1800,
        endpoint="", bucket="", access_key_id="", access_key_secret="",
    ))


class FakeTTSGenerator:
    calls = []

    async def generate(self, *, prompt, audio_url, output_path, emotion_prompt=""):
        from novelvideo.generators.tts_generator import TTSResult

        self.__class__.calls.append(
            {
                "prompt": prompt,
                "audio_url": audio_url,
                "output_path": Path(output_path),
                "emotion_prompt": emotion_prompt,
            }
        )
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_bytes(b"generated-audio")
        return TTSResult(success=True, audio_path=str(output_path), duration_seconds=1.25)


def _isolate_settings_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(config, "STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("ST_EDITION", "ce")
    monkeypatch.delenv("ST_CONTROL_PLANE_DSN", raising=False)
    monkeypatch.delenv("MODEL_GATEWAY_MODE", raising=False)


class FakeProjectStore:
    def __init__(self, project_dir: Path, state_dir: Path | None = None):
        self.project_dir = str(project_dir)
        self.state_dir = str(state_dir or project_dir)

    async def list_characters(self):
        from novelvideo.models import CharacterIdentity, NovelCharacter

        reference = (
            Path(self.project_dir)
            / "assets"
            / "characters"
            / "陆辰"
            / "identities"
            / "青年_voice.wav"
        )
        reference.parent.mkdir(parents=True, exist_ok=True)
        reference.write_bytes(b"main-character-reference")
        character = NovelCharacter(name="陆辰", gender="男", is_main=True)
        character.identities = [
            CharacterIdentity(
                identity_id="陆辰_青年",
                character_name="陆辰",
                identity_name="青年",
                reference_audio_path="assets/characters/陆辰/identities/青年_voice.wav",
                reference_audio_sha256="main-character-hash",
            )
        ]
        return [character]


def test_user_audio_voice_is_account_scoped_and_resolvable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(audio_node, "OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(audio_node, "_duration_ms", lambda _path: 1234)

    created = create_user_audio_voice(
        username="admin",
        name="  我的音色  ",
        filename="sample.mp3",
        content=b"fake-audio-bytes",
        mime_type="audio/mpeg",
    )

    assert created["scope"] == USER_VOICE_SCOPE
    assert created["voice_id"].startswith("fv_")
    assert created["name"] == "我的音色"
    assert created["duration_ms"] == 1234
    assert created["exists"] is True
    assert created["path"].startswith("_account/freezone/audio/voices/")
    assert "voices" in user_audio_voices_index_path("admin").read_text(encoding="utf-8")

    listed = list_user_audio_voices("admin")
    assert [item["voice_id"] for item in listed] == [created["voice_id"]]

    resolved = resolve_user_audio_voice("admin", created["voice_id"])
    assert resolved.source == USER_VOICE_SCOPE
    assert resolved.audio_path.exists()
    assert resolved.audio_path.read_bytes() == b"fake-audio-bytes"
    assert len(resolved.sha256) == 64


@pytest.mark.asyncio
async def test_newapi_audio_uses_saved_custom_gateway_before_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_settings_db(monkeypatch, tmp_path)
    monkeypatch.setenv("NEWAPI_API_KEY", "sk-env-secret")
    monkeypatch.setenv("NEWAPI_BASE_URL", "https://env.example/v1")
    save_custom_newapi_gateway(
        base_url="https://custom.example",
        api_key="sk-custom-secret",
        activate=True,
    )

    with respx.mock(assert_all_called=True) as router:
        route = router.post("https://custom.example/v1/audio/speech").mock(
            return_value=Response(
                200,
                content=b"audio-bytes",
                headers={"content-type": "audio/mpeg"},
            )
        )

        output_path = tmp_path / "audio.mp3"
        await audio_node._write_newapi_audio_speech(
            output_path=output_path,
            model="LingShan-MU-11",
            input_text="quiet piano",
        )

    assert output_path.read_bytes() == b"audio-bytes"
    request = route.calls.last.request
    assert request.headers["authorization"] == "Bearer sk-custom-secret"


@pytest.mark.asyncio
async def test_newapi_audio_retries_transient_gateway_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_settings_db(monkeypatch, tmp_path)
    save_custom_newapi_gateway(
        base_url="https://custom.example",
        api_key="sk-custom-secret",
        activate=True,
    )
    sleeps: list[int] = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(audio_node.asyncio, "sleep", fake_sleep)
    with respx.mock(assert_all_called=True) as router:
        route = router.post("https://custom.example/v1/audio/speech").mock(
            side_effect=[
                Response(502, text="read fal tts audio failed: connection reset by peer"),
                Response(
                    200,
                    content=b"audio-bytes",
                    headers={"content-type": "audio/mpeg"},
                ),
            ]
        )

        output_path = tmp_path / "audio.mp3"
        await audio_node._write_newapi_audio_speech(
            output_path=output_path,
            model="LingShan-MU-11",
            input_text="quiet piano",
        )

    assert output_path.read_bytes() == b"audio-bytes"
    assert len(route.calls) == 2
    assert sleeps == [1]


def test_user_audio_voice_names_are_unique_per_account(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(audio_node, "OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(audio_node, "_duration_ms", lambda _path: 1000)

    def create(name: str, username: str = "admin") -> dict:
        return create_user_audio_voice(
            username=username, name=name, filename="a.mp3", content=b"audio"
        )

    create("可莉")
    with pytest.raises(audio_node.DuplicateVoiceNameError):
        create("  可莉 ")
    # 其他账号不受影响
    create("可莉", username="other")
    # 上传克隆的名字来自文件名，重名时自动加序号
    def upload(name: str) -> dict:
        return create_user_audio_voice(
            username="admin", name=name, filename="a.mp3", content=b"audio", auto_rename=True
        )

    assert upload("可莉")["name"] == "可莉 (2)"
    assert upload(" 可莉")["name"] == "可莉 (3)"
    assert audio_node.user_audio_voice_name_taken("admin", "可莉")
    assert not audio_node.user_audio_voice_name_taken("admin", "迪卢克")
    assert [v["name"] for v in list_user_audio_voices("admin")] == ["可莉", "可莉 (2)", "可莉 (3)"]


def test_concurrent_same_name_uploads_all_succeed_with_unique_names(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """选名与写入在同一把账号锁内：并发同名上传不会有一个撞名失败。"""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    monkeypatch.setattr(audio_node, "OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(audio_node, "_duration_ms", lambda _path: 1000)
    workers = 6
    barrier = Barrier(workers)

    def upload(_: int) -> str:
        barrier.wait()
        return create_user_audio_voice(
            username="admin",
            name="Narrator",
            filename="a.mp3",
            content=b"audio",
            auto_rename=True,
        )["name"]

    with ThreadPoolExecutor(max_workers=workers) as pool:
        names = list(pool.map(upload, range(workers)))

    expected = {"Narrator"} | {f"Narrator ({i})" for i in range(2, workers + 1)}
    assert set(names) == expected
    assert {v["name"] for v in list_user_audio_voices("admin")} == expected


def test_delete_user_audio_voice_removes_record_and_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(audio_node, "OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(audio_node, "_duration_ms", lambda _path: 1000)
    keep = create_user_audio_voice(
        username="admin", name="迪卢克", filename="a.mp3", content=b"audio"
    )
    gone = create_user_audio_voice(
        username="admin", name="可莉", filename="a.mp3", content=b"audio"
    )
    voices_dir = audio_node.user_audio_voices_dir("admin")
    assert (voices_dir / gone["voice_id"]).is_dir()

    assert audio_node.delete_user_audio_voice("admin", gone["voice_id"]) is True
    assert [v["voice_id"] for v in list_user_audio_voices("admin")] == [keep["voice_id"]]
    assert not (voices_dir / gone["voice_id"]).exists()
    assert (voices_dir / keep["voice_id"]).is_dir()
    with pytest.raises(RuntimeError):
        audio_node.resolve_user_audio_voice("admin", gone["voice_id"])
    # 删掉后同名可以重新用
    assert not audio_node.user_audio_voice_name_taken("admin", "可莉")
    # 不存在 / 别人的 / 路径穿越都不删任何东西
    assert audio_node.delete_user_audio_voice("admin", gone["voice_id"]) is False
    assert audio_node.delete_user_audio_voice("other", keep["voice_id"]) is False
    assert audio_node.delete_user_audio_voice("admin", "..") is False
    assert (voices_dir / keep["voice_id"]).is_dir()


def test_create_user_audio_voice_rejects_unsupported_extension(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(audio_node, "OUTPUT_DIR", str(tmp_path))

    with pytest.raises(ValueError, match="unsupported voice audio format"):
        create_user_audio_voice(
            username="admin",
            name="bad",
            filename="sample.txt",
            content=b"fake-audio-bytes",
        )


def test_freezone_audio_ref_payload_never_trusts_external_paths(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    external = tmp_path / "outside.mp3"
    external.write_bytes(b"audio")

    payload = freezone_routes._freezone_audio_ref_payload(
        username="admin",
        project="demo",
        project_id="proj_demo",
        project_dir=project_dir,
        scope="identity",
        label="身份声线",
        path=str(external),
        identity_id="林小满_青年",
    )

    assert payload["path"] == str(external)
    assert payload["url"] == ""
    assert payload["exists"] is False
    assert payload["identity_id"] == "林小满_青年"


def test_freezone_audio_ref_payload_builds_project_static_url(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    audio = project_dir / "assets" / "characters" / "林小满" / "voices" / "voice_default.mp3"
    audio.parent.mkdir(parents=True)
    audio.write_bytes(b"audio")

    payload = freezone_routes._freezone_audio_ref_payload(
        username="admin",
        project="demo",
        project_id="proj_demo",
        project_dir=project_dir,
        scope="character_default",
        label="林小满 · 默认声线",
        path="assets/characters/林小满/voices/voice_default.mp3",
        character_name="林小满",
        slot="default",
    )

    assert payload["exists"] is True
    assert payload["url"].startswith(
        "/static/projects/proj_demo/assets/characters/%E6%9E%97%E5%B0%8F%E6%BB%A1/voices/voice_default.mp3"
    )
    assert payload["character_name"] == "林小满"
    assert payload["slot"] == "default"


@pytest.mark.asyncio
async def test_freezone_audio_references_use_requester_account_voices(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    seen_usernames: list[str] = []

    ctx = SimpleNamespace(
        project_id="proj_demo",
        owner_username="owner",
        project_name="demo",
        requester_username="viewer",
        state_dir=tmp_path / "state" / "owner" / "demo",
    )

    async def fake_resolve(*_args, **_kwargs):
        return ctx, "owner", "demo", tmp_path, str(tmp_path)

    class Store:
        async def list_characters(self):
            return []

    async def fake_store(_ctx):
        return Store()

    def fake_list_user_audio_voices(username: str):
        seen_usernames.append(username)
        return [
            {
                "scope": USER_VOICE_SCOPE,
                "voice_id": "fv_viewer",
                "label": "Viewer Voice",
                "path": "_account/freezone/audio/voices/fv_viewer.mp3",
                "exists": True,
            }
        ]

    monkeypatch.setattr(freezone_routes, "_resolve_freezone_project", fake_resolve)
    monkeypatch.setattr(freezone_routes, "make_sqlite_store_for_context", fake_store)
    monkeypatch.setattr(freezone_routes, "list_user_audio_voices", fake_list_user_audio_voices)
    monkeypatch.setattr(
        freezone_routes,
        "load_narrator_reference_audio_from_state_dir",
        lambda *_args, **_kwargs: {},
    )
    monkeypatch.setattr(
        freezone_routes,
        "load_effective_narration_style_for_voice_from_state_dir",
        lambda *_args, **_kwargs: {},
    )

    result = await freezone_routes.freezone_audio_references(
        "proj_demo",
        user={"username": "viewer"},
    )

    assert seen_usernames == ["viewer"]
    assert result["data"]["user_voices"][0]["url"] == (
        "/api/v1/projects/proj_demo/freezone/audio/voices/fv_viewer/media"
    )


@pytest.mark.asyncio
async def test_user_custom_voice_generation_uses_requester_account(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    seen: list[tuple[str, str]] = []

    def fake_resolve_user_audio_voice(username: str, voice_id: str):
        seen.append((username, voice_id))
        return audio_node.FreezoneVoiceRefResolution(
            tmp_path / "viewer_voice.mp3",
            "sha",
            USER_VOICE_SCOPE,
        )

    monkeypatch.setattr(audio_node, "resolve_user_audio_voice", fake_resolve_user_audio_voice)

    resolved = await audio_node._resolve_voice_ref(
        store=SimpleNamespace(),
        username="owner",
        account_voice_username="viewer",
        project_dir=tmp_path,
        voice_ref={"scope": USER_VOICE_SCOPE, "voice_id": "fv_viewer"},
    )

    assert seen == [("viewer", "fv_viewer")]
    assert resolved is not None
    assert resolved.source == USER_VOICE_SCOPE


@pytest.mark.asyncio
async def test_audio_references_exclude_user_voice_directory(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(audio_node, "OUTPUT_DIR", str(tmp_path))
    relative_path = "_account/freezone/audio/voices/fv_directory/reference.wav"
    (tmp_path / "viewer" / relative_path).mkdir(parents=True)
    audio_node._write_user_voice_records(
        "viewer",
        [{"voice_id": "fv_directory", "path": relative_path, "sha256": "cached-sha"}],
    )
    ctx = SimpleNamespace(
        project_id="proj_demo",
        requester_username="viewer",
        state_dir=tmp_path / "state" / "owner" / "demo",
    )

    async def fake_resolve(*_args, **_kwargs):
        return ctx, "owner", "demo", tmp_path, str(tmp_path)

    class Store:
        async def list_characters(self):
            return []

        async def close(self):
            return None

    async def fake_store(_ctx):
        return Store()

    monkeypatch.setattr(freezone_routes, "_resolve_freezone_project", fake_resolve)
    monkeypatch.setattr(
        freezone_routes,
        "make_sqlite_store_for_context",
        fake_store,
    )
    monkeypatch.setattr(
        freezone_routes,
        "load_narrator_reference_audio_from_state_dir",
        lambda *_args, **_kwargs: {},
    )
    monkeypatch.setattr(
        freezone_routes,
        "load_effective_narration_style_for_voice_from_state_dir",
        lambda *_args, **_kwargs: "third_person",
    )

    result = await freezone_routes.freezone_audio_references(
        "proj_demo",
        user={"username": "viewer"},
    )

    assert result["data"]["user_voices"][0]["exists"] is False
    assert result["data"]["available"] == []


@pytest.mark.asyncio
async def test_user_voice_media_resolves_off_loop_and_hides_read_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from fastapi import HTTPException

    ctx = SimpleNamespace(requester_username="viewer")

    async def fake_resolve(*_args, **_kwargs):
        return ctx, "owner", "demo", tmp_path, str(tmp_path)

    event_loop_thread = threading.get_ident()
    resolver_threads: list[int] = []
    leaked_path = tmp_path / "private" / "account-voice.wav"

    def unreadable(_username: str, _voice_id: str):
        resolver_threads.append(threading.get_ident())
        raise PermissionError(f"permission denied: {leaked_path}")

    monkeypatch.setattr(freezone_routes, "_resolve_freezone_project", fake_resolve)
    monkeypatch.setattr(freezone_routes, "resolve_user_audio_voice", unreadable)

    with pytest.raises(HTTPException) as exc_info:
        await freezone_routes.get_freezone_audio_voice_media(
            "proj_demo",
            "fv_unreadable",
            user={"username": "viewer"},
        )

    assert exc_info.value.status_code == 404
    assert exc_info.value.detail == "声线文件无法读取，请重新选择或检查文件是否完整"
    assert str(leaked_path) not in str(exc_info.value.detail)
    assert resolver_threads
    assert all(thread_id != event_loop_thread for thread_id in resolver_threads)


@pytest.mark.asyncio
async def test_resolve_speech_voice_reports_missing_project_narrator(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        audio_node,
        "load_effective_narration_style_for_voice_from_state_dir",
        lambda *_args: "third_person",
    )
    monkeypatch.setattr(
        audio_node,
        "load_narrator_reference_audio_from_state_dir",
        lambda *_args: {},
    )

    with pytest.raises(audio_node.VoicePrerequisiteError) as caught:
        await audio_node.resolve_speech_voice(
            store=FakeProjectStore(tmp_path),
            username="alice",
            project="demo",
            project_dir=tmp_path,
            voice_ref={"scope": "project_narrator"},
        )

    assert caught.value.error_code == "voice_prereq_required"
    assert str(caught.value) == "项目解说人声线未配置，请上传或录制解说人音频"


@pytest.mark.asyncio
async def test_resolve_speech_voice_reports_unreadable_project_narrator(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        audio_node,
        "load_effective_narration_style_for_voice_from_state_dir",
        lambda *_args: "third_person",
    )
    monkeypatch.setattr(
        audio_node,
        "load_narrator_reference_audio_from_state_dir",
        lambda *_args: {"path": "assets/narrator/missing.wav"},
    )

    with pytest.raises(audio_node.VoicePrerequisiteError) as caught:
        await audio_node.resolve_speech_voice(
            store=FakeProjectStore(tmp_path),
            username="alice",
            project="demo",
            project_dir=tmp_path,
            voice_ref={"scope": "project_narrator"},
        )

    assert str(caught.value) == "解说人声线文件无法读取，请检查文件是否完整"


@pytest.mark.asyncio
async def test_resolve_speech_voice_returns_explicit_user_voice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected = audio_node.FreezoneVoiceRefResolution(
        tmp_path / "voice.mp3",
        "sha",
        USER_VOICE_SCOPE,
    )
    monkeypatch.setattr(audio_node, "resolve_user_audio_voice", lambda *_args: expected)
    monkeypatch.setattr(
        audio_node,
        "load_effective_narration_style_for_voice_from_state_dir",
        lambda *_args: "third_person",
    )

    narration_style, resolved = await audio_node.resolve_speech_voice(
        store=SimpleNamespace(state_dir=str(tmp_path)),
        username="owner",
        account_voice_username="viewer",
        project="demo",
        project_dir=tmp_path,
        voice_ref={"scope": USER_VOICE_SCOPE, "voice_id": "fv_viewer"},
    )

    assert narration_style == "third_person"
    assert resolved is expected


@pytest.mark.asyncio
async def test_freezone_audio_speech_drama_first_person_uses_project_narrator(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novelvideo.project_config import set_narrator_reference_audio, update_project_config_file
    from novelvideo.seedance2_i2v.voice_clone import file_sha256

    project_dir = tmp_path / "output" / "alice" / "demo"
    narrator = project_dir / "assets" / "narrator" / "voice.wav"
    narrator.parent.mkdir(parents=True, exist_ok=True)
    narrator.write_bytes(b"project-narrator-reference")
    narrator_sha = file_sha256(narrator)
    monkeypatch.setattr("novelvideo.project_config.OUTPUT_DIR", tmp_path / "state")
    monkeypatch.setattr(audio_node, "IndexTTS2FalClient", FakeTTSGenerator)
    monkeypatch.setattr(
        "novelvideo.seedance2_i2v.voice_clone.build_reference_audio_url",
        AsyncMock(return_value="https://relay.example/voice.wav"),
    )
    FakeTTSGenerator.calls = []
    set_narrator_reference_audio(
        "alice",
        "demo",
        relative_path="assets/narrator/voice.wav",
        sha256=narrator_sha,
        updated_at="2026-05-12T00:00:00+00:00",
    )
    update_project_config_file(
        "alice",
        "demo",
        lambda config: config.update(
            {"spine_template": "drama", "narration_style": "first_person"}
        ),
    )

    result = await audio_node.generate_freezone_audio_speech(
            store=FakeProjectStore(project_dir, tmp_path / "state" / "alice" / "demo"),
        username="alice",
        project="demo",
        project_dir=project_dir,
        job_id="job-1",
        text="画外音响起。",
    )

    assert result.voice_source == "project_narrator"
    assert result.voice_sha256 == narrator_sha
    assert FakeTTSGenerator.calls == [
        {
            "prompt": "画外音响起。",
            "audio_url": "https://relay.example/voice.wav",
            "output_path": freezone_audio_speech_output_path(project_dir, "job-1"),
            "emotion_prompt": "以第三人称旁白视角，用客观冷静的解说语气朗读",
        }
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["seed-audio-1.0", "index-tts-2"])
async def test_clone_worker_sends_selected_model_and_relay_url(tmp_path, monkeypatch, model):
    from unittest.mock import AsyncMock, Mock
    from novelvideo.storage import media_relay

    url = "https://1.1.1.1/reference.wav?signature=fixture"
    upload = Mock(return_value=url)
    monkeypatch.setattr(media_relay, "upload_media_bytes", upload)
    monkeypatch.setattr(media_relay, "media_relay_ttl_seconds", lambda *, minimum: minimum)

    sample = tmp_path / "voice.wav"
    sample.write_bytes(b"reference recording")
    monkeypatch.setattr(audio_node, "resolve_speech_voice", AsyncMock(return_value=(
        "third_person", audio_node.FreezoneVoiceRefResolution(sample, "sha", "user_custom")
    )))
    client = Mock(return_value=FakeTTSGenerator())
    monkeypatch.setattr(audio_node, "IndexTTS2FalClient", client)
    result = await audio_node.generate_freezone_audio_speech(
        store=None, username="alice", project="demo", project_dir=tmp_path, job_id="clone",
        text="Test.", clone_model=model,
    )
    client.assert_called_once_with(provider="newapi", model=model, egress_context=None)
    assert result.model == model
    assert FakeTTSGenerator.calls[-1]["audio_url"] == url
    upload.assert_called_once_with(sample.read_bytes(), ext="wav", ttl=7200, resource_type="video")


@pytest.mark.asyncio
async def test_clone_without_gateway_key_never_uploads_reference(tmp_path, monkeypatch):
    from novelvideo.generators import indextts2_fal

    monkeypatch.setattr(config, "get_effective_newapi_gateway_config", lambda: SimpleNamespace(
        api_key="", base_url="https://gateway.invalid"
    ))
    sample = tmp_path / "voice.wav"
    sample.write_bytes(b"private reference")
    monkeypatch.setattr(audio_node, "resolve_speech_voice", AsyncMock(return_value=(
        "third_person", audio_node.FreezoneVoiceRefResolution(sample, "sha", "user_custom")
    )))
    relay = AsyncMock()
    dispatch = AsyncMock()
    reserve = AsyncMock()
    monkeypatch.setattr("novelvideo.seedance2_i2v.voice_clone.build_reference_audio_url", relay)
    monkeypatch.setattr(indextts2_fal.IndexTTS2FalClient, "_generate_via_newapi", dispatch)
    monkeypatch.setattr(indextts2_fal, "_reserve_tts_model_call", reserve)
    with pytest.raises(RuntimeError, match="API key not set"):
        await audio_node.generate_freezone_audio_speech(
            store=None, username="alice", project="demo", project_dir=tmp_path,
            job_id="clone", text="Test.", clone_model="seed-audio-1.0",
        )
    relay.assert_not_called()
    dispatch.assert_not_called()
    reserve.assert_not_called()


def test_failed_clone_relay_skips_model_and_refunds_task_reservation(tmp_path, monkeypatch):
    import asyncio
    from unittest.mock import Mock

    from novelvideo.generators import indextts2_fal
    from novelvideo.ports.usage import FeatureSettlementResolution
    from novelvideo.storage import media_relay
    from novelvideo.storage.media_errors import MediaStorageUnavailable
    from novelvideo.task_backend import run_core
    from test_task_timeout import _FakeTaskManager, _verified_delivery

    monkeypatch.setattr(config, "get_effective_newapi_gateway_config", lambda: SimpleNamespace(
        api_key="fixture", base_url="https://gateway.invalid"
    ))

    sample = tmp_path / "voice.wav"
    sample.write_bytes(b"reference")
    monkeypatch.setattr(audio_node, "resolve_speech_voice", AsyncMock(return_value=(
        "third_person", audio_node.FreezoneVoiceRefResolution(sample, "sha", "user_custom")
    )))
    generate = AsyncMock()
    reserve_model = AsyncMock()
    monkeypatch.setattr(audio_node.IndexTTS2FalClient, "generate", generate)
    monkeypatch.setattr(indextts2_fal, "_reserve_tts_model_call", reserve_model)
    upload = Mock(side_effect=OSError("private signed URL must not be echoed"))
    monkeypatch.setattr(media_relay, "upload_media_bytes", upload)
    monkeypatch.setattr(media_relay, "media_relay_ttl_seconds", lambda **_: 7200)
    meter = SimpleNamespace(
        set_llm_usage_context=Mock(),
        clear_llm_usage_context=Mock(),
        resolve_feature_credit_reservation=AsyncMock(return_value=FeatureSettlementResolution(
            outcome="resolved", reservation_id="audio-res", feature_key="freezone.audio_speech",
            model_call_credit_policy="feature_included",
        )),
        settle_cancelled_feature_credit_reservation=AsyncMock(),
        settle_feature_credit_reservation=AsyncMock(),
    )
    monkeypatch.setattr(run_core, "get_usage_meter", lambda: meter)
    monkeypatch.setattr(run_core, "is_cancel_requested", AsyncMock(return_value=False))
    monkeypatch.setattr(run_core, "_emit_project_task_metrics", AsyncMock())
    monkeypatch.setattr(run_core, "_ensure_builtin_runners_registered", lambda: None)

    def run_clone(_envelope, _ctx):
        return asyncio.run(audio_node.generate_freezone_audio_speech(
            store=None, username="alice", project="demo", project_dir=tmp_path, job_id="clone",
            text="Test.", clone_model="seed-audio-1.0",
        ))

    monkeypatch.setattr(run_core, "get_project_task_runner", lambda _task_type: run_clone)
    manager = _FakeTaskManager()
    with pytest.raises(MediaStorageUnavailable, match="MEDIA_RELAY_AUDIO_UNAVAILABLE"):
        run_core.run_project_task_core_sync(
            _verified_delivery(task_type="freezone_audio_speech"),
            SimpleNamespace(project_id="proj_timeout", requester_user_id="usr_1", is_home_node=True),
            manager, run_task_id="task_1",
        )
    assert manager.failed and "private signed URL" not in str(manager.failed)
    upload.assert_called_once()
    generate.assert_not_awaited()
    reserve_model.assert_not_awaited()
    meter.settle_cancelled_feature_credit_reservation.assert_awaited_once()
    assert meter.settle_cancelled_feature_credit_reservation.await_args.args == ("audio-res",)
    meter.settle_feature_credit_reservation.assert_not_awaited()


@pytest.mark.asyncio
async def test_freezone_audio_preset_speech_does_not_require_reference_voice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict] = []
    local_egress_context = object()

    async def fake_write_edge_tts_speech(**kwargs):
        calls.append(kwargs)
        output_path = Path(kwargs["output_path"])
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b"preset-speech")

    monkeypatch.setattr(audio_node, "_write_edge_tts_speech", fake_write_edge_tts_speech)
    monkeypatch.setattr(audio_node, "_duration_ms", lambda _path: 1234)

    result = await audio_node.generate_freezone_audio_speech(
        store=SimpleNamespace(),
        username="alice",
        project="demo",
        project_dir=tmp_path,
        job_id="speech-preset-1",
        text="欢迎使用运动相机。",
        emotion_prompt="自然、有活力",
        speech_mode="preset",
        # Previously generated workflows may still carry this retired default.
        preset_model="qwen3-tts-flash",
        preset_voice="Serena",
        egress_context=local_egress_context,
    )

    assert result.model == "edge-tts"
    assert result.voice_source == "preset:Serena"
    assert result.voice_sha256 == ""
    assert result.duration_ms == 1234
    assert calls == [
        {
            "output_path": freezone_audio_speech_output_path(tmp_path, "speech-preset-1"),
            "input_text": "欢迎使用运动相机。",
            "voice": "zh-CN-XiaoxiaoNeural",
            "egress_context": local_egress_context,
        }
    ]


@pytest.mark.asyncio
async def test_edge_preset_writer_forwards_egress_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict = {}
    local_egress_context = object()

    class FakeEdgeTTSGenerator:
        def __init__(self, *, voice, egress_context=None):
            captured.update(voice=voice, egress_context=egress_context)

        async def generate(self, **_kwargs):
            return SimpleNamespace(success=True)

    monkeypatch.setattr(
        "novelvideo.generators.tts_generator.EdgeTTSGenerator",
        FakeEdgeTTSGenerator,
    )

    await audio_node._write_edge_tts_speech(
        output_path=tmp_path / "speech.mp3",
        input_text="测试旁白。",
        voice="zh-CN-XiaoxiaoNeural",
        egress_context=local_egress_context,
    )

    assert captured == {
        "voice": "zh-CN-XiaoxiaoNeural",
        "egress_context": local_egress_context,
    }


@pytest.mark.asyncio
async def test_freezone_audio_eleven_music_uses_newapi_music_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict] = []

    async def fake_write_newapi_audio_speech(**kwargs):
        calls.append(kwargs)
        output_path = Path(kwargs["output_path"])
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b"music")

    monkeypatch.setattr(audio_node, "_write_newapi_audio_speech", fake_write_newapi_audio_speech)
    monkeypatch.setattr(audio_node, "_duration_ms", lambda _path: 0)

    result = await audio_node.generate_freezone_audio_eleven_music(
        project_dir=tmp_path,
        job_id="music-1",
        prompt="Mysterious original soundtrack, rainforest.",
        music_length_ms=30_000,
        force_instrumental=True,
        respect_sections_durations=True,
        output_format="mp3_44100_128",
    )

    assert result.model == "LingShan-MU-11"
    assert result.duration_ms == 30_000
    assert result.voice_source == "LingShan-MU-11"
    assert calls == [
        {
            "output_path": freezone_audio_eleven_music_output_path(tmp_path, "music-1"),
            "model": "LingShan-MU-11",
            "input_text": "Mysterious original soundtrack, rainforest.",
            "response_format": "mp3",
            "metadata": {
                "music_length_ms": 30_000,
                "force_instrumental": True,
                "respect_sections_durations": True,
                "output_format": "mp3_44100_128",
            },
            "timeout_seconds": 900.0,
        }
    ]


@pytest.mark.asyncio
async def test_freezone_audio_eleven_music_rejects_out_of_range_length(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="music_length_ms"):
        await audio_node.generate_freezone_audio_eleven_music(
            project_dir=tmp_path,
            job_id="music-short",
            prompt="short sting",
            music_length_ms=2999,
        )


async def test_delete_freezone_audio_voice_route_uses_requester_account(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi import HTTPException

    ctx = SimpleNamespace(requester_username="viewer")
    calls: list[tuple[str, str]] = []

    async def fake_resolve(*_args, **_kwargs):
        return ctx, "owner", "demo", tmp_path, str(tmp_path)

    def fake_delete(username: str, voice_id: str) -> bool:
        calls.append((username, voice_id))
        return voice_id == "fv_mine"

    monkeypatch.setattr(freezone_routes, "_resolve_freezone_project", fake_resolve)
    monkeypatch.setattr(freezone_routes, "delete_user_audio_voice", fake_delete)

    result = await freezone_routes.delete_freezone_audio_voice(
        "proj_demo", "fv_mine", user={"username": "viewer"}
    )
    assert result == {"ok": True, "data": {"voice_id": "fv_mine"}}
    with pytest.raises(HTTPException) as exc:
        await freezone_routes.delete_freezone_audio_voice(
            "proj_demo", "fv_missing", user={"username": "viewer"}
        )
    assert exc.value.status_code == 404
    assert calls == [("viewer", "fv_mine"), ("viewer", "fv_missing")]
