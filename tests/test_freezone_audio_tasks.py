import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from novelvideo.freezone import audio_tasks as audio
from novelvideo.media_model_request_schema import validate_media_model_catalog_config


@pytest.fixture(autouse=True)
def isolated_storage(monkeypatch):
    monkeypatch.setattr(
        "novelvideo.storage.media_preflight.require_ce_media_storage", AsyncMock()
    )


def test_reference_preflight_rejects_short_audio(tmp_path):
    import wave

    path = tmp_path / "input.wav"
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(bytes(16000 * 2))
    with pytest.raises(ValueError, match="duration"):
        audio.inspect_source(tmp_path, "input.wav", "audio")
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(bytes(3 * 16000 * 2))
    assert audio.inspect_source(tmp_path, "input.wav", "audio")[0] == path


@pytest.mark.parametrize(("width", "height", "reason"), [
    (2520, 1080, "总像素 2,721,600，超过上限 2,086,876。建议按原比例导出为 1680 × 720"),
    (480, 640, "低于下限 407,696。建议按原比例导出为 720 × 960"),
    (1920, 600, "请裁剪或补边"),
    (299, 720, "宽和高均须在 300–6000"),
    (1680, 720, None),
])
def test_input_video_dimensions(tmp_path, monkeypatch, width, height, reason):
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"video")
    monkeypatch.setattr(audio, "_ffprobe", lambda _: {
        "format": {"format_name": "mov,mp4", "duration": "10.13"},
        "streams": [{"codec_type": "video", "width": width, "height": height}],
    })
    if reason is None:
        assert audio.inspect_media_path(path, "video", False)[0] == path
    else:
        with pytest.raises(ValueError) as exc:
            audio.inspect_media_path(path, "video", False)
        assert f"视频未提交：输入尺寸为 {width} × {height}" in str(exc.value)
        assert reason in str(exc.value)


async def test_bundle_separates_seed_speech_and_async_tasks(monkeypatch):
    from novelvideo.api.routes.freezone import _audio_clone_choices
    from novelvideo.model_gateway_settings import get_bundled_media_model_catalog

    models = {m["id"]: m for m in get_bundled_media_model_catalog("audio")}
    assert models["seed-audio-1.0"]["request"]["endpoint"] == "audio/speech"
    monkeypatch.setattr(
        "novelvideo.audio.voice_design_service.project_audio_catalog",
        AsyncMock(return_value=(list(models.values()), False)),
    )
    choices = await _audio_clone_choices(SimpleNamespace(requester_user_id="u", project_id="p"))
    assert choices[0]["id"] == "seed-audio-1.0"
    assert [c for c in choices if c["model"] == "seed-audio-1.5"] == [
        {
            "id": "seed-audio-1.5-speech",
            "label": "Seed Audio 1.5",
            "model": "seed-audio-1.5",
            "requiresVoiceId": False,
        }
    ]
    for op in ("video", "dubbing", "separation"):
        tasks = audio.audio_task_models(models.values(), local=False, operation=op)
        assert [m["id"] for m in tasks if m["id"].startswith("seed-audio-1.5")] == [
            "seed-audio-1.5"
        ]


@pytest.mark.parametrize("media_type,endpoint", [("video", "video/generations"), ("audio", "audio/speech")])
def test_audio_task_operations_only_on_async_audio_models(media_type, endpoint):
    with pytest.raises(ValueError, match="audioTaskOperations"):
        validate_media_model_catalog_config(
            {"request": {"endpoint": endpoint, "parameters": []}, "audioTaskOperations": None},
            media_type,
        )


def test_task_catalog_does_not_expose_speech_models():
    entries = [
        {"id": "tts", "request": {"endpoint": "audio/speech"}},
        {
            "id": "task",
            "gatewayModel": "upstream",
            "request": {"endpoint": "audio/tasks"},
            "audioTaskOperations": ["separation"],
        },
    ]
    assert [
        m["model"]
        for m in audio.audio_task_models(entries, local=True, operation="separation")
    ] == ["task"]
    assert not audio.audio_task_models(entries, local=False, operation="dubbing")
    validate_media_model_catalog_config({"request": entries[0]["request"]}, "audio")
    validate_media_model_catalog_config(
        {"request": entries[1]["request"], "audioTaskOperations": ["separation"]},
        "audio",
    )
    with pytest.raises(ValueError):
        validate_media_model_catalog_config(
            {"request": entries[0]["request"], "audioTaskOperations": ["separation"]},
            "audio",
        )


@pytest.mark.parametrize(
    "fields",
    [
        {"operation": "video", "input": ""},
        {
            "operation": "video",
            "input": "speech",
            "account_voice_id": "voice",
            "voice_url": "file.wav",
        },
        {"operation": "separation", "input": "music", "account_voice_id": "voice"},
        {"operation": "dubbing", "target_language": "en", "account_voice_id": "voice"},
        {"operation": "separation", "input": "vocals", "voice_url": "b.wav"},
        {"operation": "dubbing", "input": "script", "target_language": "en"},
        {"operation": "dubbing", "target_language": "invalid"},
    ],
)
def test_invalid_input_combinations(fields):
    with pytest.raises(ValueError):
        audio.AudioTaskInput(
            model_id="test", source_url="a.wav", **fields
        ).validate_inputs()


@pytest.mark.parametrize(
    "operation,text,language,media,account_voice",
    [
        ("video", "Read this", "", "video", False),
        ("video", "Read this", "", "video", True),
        ("dubbing", "", "en", "video", False),
        ("separation", "vocals", "", "audio", False),
    ],
)
@pytest.mark.parametrize("organization", [False, True])
async def test_canvas_to_gateway_and_resume(
    tmp_path, monkeypatch, operation, text, language, media, account_voice, organization
):
    calls = []

    def respond(req):
        calls.append(req)
        assert req.headers["Authorization"] == "Bearer fake"
        if req.method == "POST":
            assert req.url.path == "/v1/audio/tasks"
            assert req.headers["Idempotency-Key"] == "job"
            fields = {"input": text} if text else {"target_language": language}
            assert json.loads(req.content) == {
                "model": "seed-audio-1.5",
                "operation": operation,
                "references": [{"type": media, "url": "https://media.example/input"}]
                + (
                    [{"type": "audio", "url": "https://media.example/voice"}]
                    if account_voice
                    else []
                ),
                **fields,
            }
            return httpx.Response(200, json={"id": "task123", "status": "queued"})
        assert req.url.path == "/v1/audio/tasks/task123"
        return httpx.Response(
            200,
            json={
                "id": "task123",
                "status": "succeeded",
                "results": [
                    {
                        "type": "audio",
                        "url": "https://out.example/1.wav",
                        "label": "voice",
                    },
                    {
                        "type": "audio",
                        "url": "https://out.example/2.wav",
                        "label": "music",
                    },
                ] + ([
                    {"type": "subtitle", "url": "https://out.example/translated",
                     "format": "srt", "label": "subtitles"},
                    {"type": "subtitle", "url": "https://out.example/source.jsonl",
                     "label": "subtitles_source"},
                ] if operation == "dubbing" else []),
            },
        )

    client = httpx.AsyncClient
    monkeypatch.setattr(
        audio,
        "AsyncClient",
        lambda **kw: client(transport=httpx.MockTransport(respond), **kw),
    )
    monkeypatch.setattr(audio, "inspect_source", lambda *a: (Path("input"), 4096))

    def resolve_sample(username, voice_id):
        assert (username, voice_id) == ("requester", "fv_a")
        return SimpleNamespace(audio_path=Path("voice.wav"))

    def inspect_sample(path, kind, voice):
        assert (path, kind, voice) == (Path("voice.wav"), "audio", True)
        return path, 100

    monkeypatch.setattr(audio, "resolve_user_audio_voice", resolve_sample)
    monkeypatch.setattr(audio, "inspect_media_path", inspect_sample)
    relay = AsyncMock(
        side_effect=lambda path, **kw: "https://media.example/" + path.stem
    )
    monkeypatch.setattr(audio, "relay_audio_task_reference", relay)
    monkeypatch.setattr(
        audio, "download_public_media", AsyncMock(return_value=b"track")
    )
    monkeypatch.setattr(
        audio,
        "get_newapi_runtime_credentials",
        lambda: ("fake", "https://gateway.example/v1"),
    )
    monkeypatch.setattr(audio, "is_ce_effective", lambda: True)
    monkeypatch.setattr(
        "novelvideo.api.deps.make_static_url_for_context",
        lambda ctx, path: "/static/" + path,
    )
    ctx = SimpleNamespace(
        state_dir=tmp_path / "state",
        output_dir=tmp_path / "out",
        owner_type="user",
        requester_username="requester",
    )
    payload = {
        "job_id": "job",
        "gateway_model": "seed-audio-1.5",
        "request": {
            "operation": operation,
            "model_id": "seed",
            "source_url": "source",
            "input": text,
            "target_language": language,
            "account_voice_id": "fv_a" if account_voice else "",
        },
    }
    trusted = None
    if organization:
        from novelvideo.ports.authz import BillingPrincipal
        from novelvideo.ports.model_credentials import CredentialReference

        ctx.project_id, ctx.requester_user_id = "project", "editor"
        ctx.owner_type, ctx.owner_id = "organization", "org"
        trusted = audio.TrustedEgressContext(
            "env", "project", audio.TASK_TYPE, "editor", "root", "admission", "now",
            "member", 1, BillingPrincipal("organization", "org"),
            CredentialReference("organization", "key", 7, "org"),
        )
        monkeypatch.setattr(audio, "is_ce_effective", lambda: False)
        monkeypatch.setattr(audio, "get_newapi_runtime_credentials", lambda: pytest.fail("platform key used"))
        resolver = AsyncMock(return_value=SimpleNamespace(api_key="fake", base_url="https://org.example/v1"))
        monkeypatch.setattr("novelvideo.generators.tts_generator.resolve_audio_gateway_credential", resolver)
        port = AsyncMock()
        port.claim.return_value = SimpleNamespace(won=True, operation=SimpleNamespace(operation_id="op", version=1), transition_token="t")
        port.mark_accepted.return_value = SimpleNamespace(version=2)
        monkeypatch.setattr("novelvideo.ports.get_egress_operation_port", lambda: port)
    result = await audio.run_audio_task(ctx, payload, context=trusted)
    assert [row["label"] for row in result["results"][:2]] == ["voice", "music"]
    if operation == "dubbing":
        translated, original = result["results"][2:]
        assert (translated["format"], translated["language"]) == ("srt", "en")
        assert original["format"] == "jsonl" and "language" not in original
    assert len(list(ctx.output_dir.rglob("*.wav"))) == 2
    await audio.run_audio_task(ctx, payload, context=trusted)
    assert [req.method for req in calls] == ["POST", "GET", "GET"]
    assert relay.await_count == (2 if account_voice else 1)
    if organization:
        assert all(req.url.host == "org.example" for req in calls)
        assert all(call.kwargs["context"] is trusted for call in relay.await_args_list)
        port.claim.assert_awaited_once()
        port.mark_completed.assert_awaited_once()


async def test_organization_requires_verified_context(tmp_path, monkeypatch):
    monkeypatch.setattr(audio, "get_newapi_runtime_credentials", lambda: pytest.fail("platform key used"))
    with pytest.raises(ValueError, match="verified project identity"):
        await audio.run_audio_task(SimpleNamespace(owner_type="organization"), {})


def test_billing_uses_source_duration_and_catalog_identity(tmp_path, monkeypatch):
    (tmp_path / "input.wav").write_bytes(b"audio")
    monkeypatch.setattr(audio, "_ffprobe", lambda _: {
        "format": {"format_name": "wav", "duration": "10.13"},
        "streams": [{"codec_type": "audio"}],
    })
    request = audio.AudioTaskInput(operation="separation", model_id="seed", source_url="input.wav", input="voice")
    billing = audio.audio_task_billing(tmp_path, request, {"catalog_id": "opaque", "model": "upstream"})
    assert billing["pricing_metrics"] == {"call_count": 1, "item_count": 1, "duration_seconds": 11}
    assert billing["catalog_id"] == "opaque" and billing["feature_key"] == "freezone.audio_stem_separation"


async def test_ee_audio_submit_uses_project_catalog_and_rejects_hidden_operation(tmp_path, monkeypatch):
    from fastapi import HTTPException
    from novelvideo.api.routes import freezone

    ctx = SimpleNamespace(owner_type="organization", requester_user_id="user", project_id="project")
    monkeypatch.setattr("novelvideo.shared.runtime_env.uses_local_ce_runtime", lambda: False)
    monkeypatch.setattr(freezone, "_resolve_freezone_project", AsyncMock(return_value=(
        ctx, "user", "project", tmp_path, str(tmp_path),
    )))
    catalog = AsyncMock(return_value=([{
        "id": "seed", "catalogId": "opaque", "gatewayModel": "gateway-model",
        "request": {"endpoint": "audio/tasks"}, "audioTaskOperations": ["separation"],
    }], False))
    monkeypatch.setattr("novelvideo.audio.voice_design_service.project_audio_catalog", catalog)
    enqueue = AsyncMock()
    monkeypatch.setattr(freezone, "_enqueue_freezone_background_job", enqueue)
    monkeypatch.setattr(audio, "_inspect_media", lambda *args: (None, 100, 12))
    await freezone.freezone_audio_creation("project", audio.AudioTaskInput(
        model_id="seed", operation="separation", source_url="a.wav", input="voice",
    ), {})
    catalog.assert_awaited_once_with(user_id="user", project_id="project")
    args = enqueue.await_args.kwargs["payload"]
    assert args["billing"]["pricing_metrics"]["duration_seconds"] == 12
    assert args["billing"]["catalog_id"] == "opaque" and args["gateway_model"] == "gateway-model"
    with pytest.raises(HTTPException) as error:
        await freezone.freezone_audio_creation("project", audio.AudioTaskInput(
            model_id="seed", operation="dubbing", source_url="v.mp4", target_language="en",
        ), {})
    assert error.value.status_code == 409
    enqueue.assert_awaited_once()


@pytest.mark.parametrize("operation,feature,unit", [
    ("video", "freezone.video_voiceover", "call"),
    ("dubbing", "freezone.video_dubbing", "second"),
    ("separation", "freezone.audio_stem_separation", "second"),
])
async def test_project_quote_prices_one_call_or_source_seconds_without_enqueue(
    tmp_path, monkeypatch, operation, feature, unit,
):
    from fastapi import HTTPException
    from novelvideo.api.routes import freezone

    ctx = SimpleNamespace(requester_user_id="viewer")
    resolve = AsyncMock(return_value=(ctx, "", "", tmp_path, ""))
    enqueue = AsyncMock()
    monkeypatch.setattr(freezone, "_resolve_freezone_project", resolve)
    monkeypatch.setattr(freezone, "_enqueue_freezone_background_job", enqueue)
    monkeypatch.setattr(freezone, "_audio_creation_models", AsyncMock(return_value=[
        {"id": "selected", "catalog_id": "catalog", "model": "upstream"},
    ]))
    req = audio.AudioTaskQuoteInput(operation=operation, model_id="selected", source_url="source")
    monkeypatch.setattr("novelvideo.shared.runtime_env.uses_local_ce_runtime", lambda: True)
    with pytest.raises(HTTPException) as error:
        await freezone.freezone_audio_creation_quote("project", req, {})
    assert error.value.status_code == 404
    monkeypatch.setattr("novelvideo.shared.runtime_env.uses_local_ce_runtime", lambda: False)
    monkeypatch.setattr(audio, "_inspect_media", lambda path, media, voice: (path, 1000, 11))

    async def price(*, kind, model, params, product_surface, quantity, user_id):
        assert (kind, model, product_surface, quantity, user_id) == ("feature", feature, "freezone", 1, "viewer")
        assert (params["catalog_id"], params["pricing_model"]) == ("catalog", "upstream")
        metrics = params["pricing_metrics"]
        assert metrics == {"call_count": 1, "item_count": 1, "duration_seconds": 11}
        return SimpleNamespace(total_cost=3 * metrics["call_count" if unit == "call" else "duration_seconds"])

    monkeypatch.setattr("novelvideo.ports.get_credit_quote", lambda: SimpleNamespace(generation_credit_quote=price))
    response = await freezone.freezone_audio_creation_quote("project", req, {})
    assert response["data"]["cost"] == (3 if unit == "call" else 33)
    resolve.assert_awaited_once_with("project", {}, required_role="viewer")
    enqueue.assert_not_awaited()


async def test_relay_failure_never_dispatches(tmp_path, monkeypatch):
    ctx = SimpleNamespace(state_dir=tmp_path, output_dir=tmp_path, owner_type="user")
    monkeypatch.setattr(audio, "is_ce_effective", lambda: True)
    monkeypatch.setattr(
        audio, "get_newapi_runtime_credentials", lambda: ("fake", "https://gw/v1")
    )
    monkeypatch.setattr(audio, "inspect_source", lambda *a: (Path("local.wav"), 1024))
    monkeypatch.setattr(
        audio,
        "relay_audio_task_reference",
        AsyncMock(side_effect=ValueError("relay failed")),
    )
    dispatch = AsyncMock()
    monkeypatch.setattr(audio, "dispatch", dispatch)
    with pytest.raises(ValueError, match="relay failed"):
        await audio.run_audio_task(
            ctx,
            {
                "job_id": "abc",
                "gateway_model": "seed",
                "request": {
                    "operation": "separation",
                    "input": "voice",
                    "model_id": "seed",
                    "source_url": "local.wav",
                },
            },
        )
    dispatch.assert_not_awaited()


async def test_missing_account_sample_never_uploads_or_dispatches(
    tmp_path, monkeypatch
):
    ctx = SimpleNamespace(
        state_dir=tmp_path,
        output_dir=tmp_path,
        owner_type="user",
        requester_username="viewer",
    )
    monkeypatch.setattr(
        audio,
        "get_newapi_runtime_credentials",
        lambda: ("fake", "https://gateway.example/v1"),
    )
    monkeypatch.setattr(audio, "is_ce_effective", lambda: True)
    monkeypatch.setattr(
        audio, "inspect_source", lambda *a: (tmp_path / "scene.mp4", 100)
    )

    def missing(username, voice_id):
        assert (username, voice_id) == ("viewer", "fv_deleted")
        raise RuntimeError("voice unavailable")

    monkeypatch.setattr(audio, "resolve_user_audio_voice", missing)
    relay, dispatch = AsyncMock(), AsyncMock()
    monkeypatch.setattr(audio, "relay_audio_task_reference", relay)
    monkeypatch.setattr(audio, "dispatch", dispatch)
    with pytest.raises(RuntimeError, match="voice unavailable"):
        await audio.run_audio_task(
            ctx,
            {
                "job_id": "job",
                "gateway_model": "seed",
                "request": {
                    "model_id": "seed",
                    "operation": "video",
                    "source_url": "scene.mp4",
                    "input": "Read this",
                    "account_voice_id": "fv_deleted",
                },
            },
        )
    relay.assert_not_awaited()
    dispatch.assert_not_awaited()


async def test_old_gateway_does_not_fall_back(tmp_path):
    calls = []

    def old(req):
        calls.append(req.url.path)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(old)) as client:
        with pytest.raises(ValueError, match="audio/tasks"):
            await audio.dispatch(
                client, "https://gw/v1", "key", {}, "job", tmp_path / "receipt"
            )
    assert calls == ["/v1/audio/tasks"]
