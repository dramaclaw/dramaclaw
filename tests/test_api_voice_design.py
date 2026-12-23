"""Contract fixtures; the ASGI app below is deliberately not the production app."""

from importlib import import_module

import pytest
from pydantic import ValidationError


REQUEST_ID = "178727cd-e421-451c-87e7-68779d72a8ec"
SAVE_ID = "ca8fd0be-a220-4de4-bf4e-8d430788b698"
CREATE = {
    "catalog_id": "design",
    "config_digest": "d" * 64,
    "surface": "supertale",
    "request_id": REQUEST_ID,
    "description": " 六十岁左右的男人 ",
    "preview_text": " 今天的天气很好，我们沿着河边慢慢走回家。 ",
}


def contract():
    return import_module("novelvideo.api.routes.voice_design")


def test_create_normalizes_unicode_and_defaults():
    model = contract().VoiceDesignCreateRequest.model_validate(CREATE)
    assert model.description == "六十岁左右的男人"
    assert model.preview_text == CREATE["preview_text"].strip()
    assert model.language == "zh"
    assert model.model_dump(mode="json")["request_id"] == REQUEST_ID


@pytest.mark.parametrize(
    "field,value",
    [
        ("request_id", "../bad"),
        ("description", "  "),
        ("description", "声" * 501),
        ("preview_text", "字" * 14),
        ("preview_text", "字" * 61),
        ("language", "fr"),
        ("model", "voice-enrollment"),
        ("description", 123),
    ],
)
def test_create_rejects_invalid_input(field, value):
    with pytest.raises(ValidationError):
        contract().VoiceDesignCreateRequest.model_validate({**CREATE, field: value})


READY = {
    "candidate_id": REQUEST_ID,
    "status": "ready",
    "model": None,
    "description": "沙哑男声",
    "preview_text": CREATE["preview_text"].strip(),
    "language": "zh",
    "preview_url": f"/api/v1/projects/demo/voice-design/candidates/{REQUEST_ID}/audio",
    "mime_type": "audio/mpeg",
    "duration_seconds": 8.4,
    "sha256": "a" * 64,
    "created_at": "2026-10-30T00:00:00Z",
    "expires_at": "2026-10-30T01:00:00Z",
}
FAILURE = {
    "code": "provider_unavailable",
    "message": "服务暂时不可用",
    "retryable": True,
}
CANDIDATES = {
    "generating": {"candidate_id": REQUEST_ID, "status": "generating", "model": None},
    "ready": READY,
    "failed": {
        "candidate_id": REQUEST_ID,
        "status": "failed",
        "failure": FAILURE,
        "model": None,
    },
    "unknown": {
        "candidate_id": REQUEST_ID,
        "status": "unknown",
        "model": None,
        "failure": {
            "code": "generation_unknown",
            "message": "请先查询原请求",
            "retryable": True,
        },
    },
    "expired": {"candidate_id": REQUEST_ID, "status": "expired", "model": None},
}
SAVE_CHARACTER = {
    "save_request_id": SAVE_ID,
    "candidate_id": REQUEST_ID,
    "expected_slot": {"path": "", "sha256": "", "updated_at": ""},
}
SAVE_USER = {"save_request_id": SAVE_ID, "candidate_id": REQUEST_ID, "name": "沙哑男声"}
SLOT = {
    "slot": "default",
    "label": "默认",
    "path": "voices/default.mp3",
    "url": "/audio",
    "sha256": "a" * 64,
    "updated_at": "2026-10-30T00:00:00Z",
    "inherited_from_default": False,
    "required": True,
}
USER_VOICE = {
    "voice_id": "fv_0123456789abcdef",
    "scope": "user_custom",
    "label": "沙哑男声",
    "name": "沙哑男声",
    "path": "_account/freezone/audio/voices/fv_0123456789abcdef/reference.mp3",
    "url": "",
    "exists": True,
    "sha256": "a" * 64,
    "duration_ms": 8400,
    "mime_type": "audio/mpeg",
    "created_at": "2026-10-30T00:00:00Z",
    "updated_at": "2026-10-30T00:00:00Z",
    "source_filename": "reference.mp3",
}
# Independent expectations also freeze the HTTP/retry policy for all public errors.
ERRORS = [
    (401, "unauthenticated", False),
    (403, "voice_design_forbidden", False),
    (404, "project_not_found", False),
    (404, "character_not_found", False),
    (404, "candidate_not_found", False),
    (404, "candidate_audio_missing", False),
    (409, "idempotency_conflict", False),
    (409, "candidate_not_ready", True),
    (409, "slot_changed", False),
    (409, "slot_occupied", False),
    (409, "voice_name_taken", False),
    (410, "candidate_expired", False),
    (422, "invalid_input", False),
    (422, "content_rejected", False),
    (422, "candidate_duration_exceeded", False),
    (402, "insufficient_credits", False),
    (429, "rate_limited", True),
    (429, "voice_design_quota_exceeded", True),
    (502, "provider_unavailable", True),
    (502, "provider_bad_audio", True),
    (504, "generation_unknown", True),
    (503, "voice_design_unavailable", False),
    (500, "candidate_persist_failed", True),
    (500, "save_failed", True),
]


def error_fixture(code, retryable):
    return {
        "ok": False,
        "error": "可向用户展示的原因",
        "code": code,
        "retryable": retryable,
        "request_id": REQUEST_ID,
    }


@pytest.mark.parametrize("length", [15, 60])
def test_unicode_counts_codepoints_after_trim(length):
    value = contract().VoiceDesignCreateRequest.model_validate(
        {
            **CREATE,
            "description": "声" * 500,
            "preview_text": "  " + "😀" * length + "  ",
        }
    )
    assert len(value.preview_text) == length
    assert len(value.description) == 500


@pytest.mark.parametrize("state", CANDIDATES)
def test_candidate_states_and_http_expiry_boundary(state):
    from pydantic import TypeAdapter

    model = contract()
    parsed = TypeAdapter(model.Candidate).validate_python(CANDIDATES[state])
    assert parsed.status == state
    if state == "expired":
        with pytest.raises(ValidationError):
            model.CandidateResponse.model_validate(
                {"ok": True, "data": CANDIDATES[state]}
            )
    else:
        response = model.CandidateResponse.model_validate(
            {"ok": True, "data": CANDIDATES[state]}
        )
        assert response.model_dump(mode="json")["data"]["candidate_id"] == REQUEST_ID


@pytest.mark.parametrize(
    "state,missing",
    [("ready", key) for key in READY if key != "model"]
    + [("failed", "failure"), ("unknown", "failure")],
)
def test_state_required_fields(state, missing):
    value = {k: v for k, v in CANDIDATES[state].items() if k != missing}
    with pytest.raises(ValidationError):
        contract().CandidateResponse.model_validate({"ok": True, "data": value})


@pytest.mark.parametrize(
    "field,value",
    [
        ("duration_seconds", 15.1),
        ("duration_seconds", 0),
        ("duration_seconds", float("nan")),
        ("sha256", "A" * 64),
        ("mime_type", "text/plain"),
        ("preview_url", "https://provider.example/secret"),
        (
            "preview_url",
            f"/api/v1/projects/demo/voice-design/candidates/{SAVE_ID}/audio",
        ),
        ("created_at", "2026-10-30T00:00:00"),
        ("created_at", "2026-10-30T00:00:00+08:00"),
        ("expires_at", "2026-10-29T00:00:00Z"),
        ("voice", "provider-handle"),
    ],
)
def test_ready_rejects_invalid_media_metadata(field, value):
    with pytest.raises(ValidationError):
        contract().CandidateReady.model_validate({**READY, field: value})


def test_save_requests_and_existing_payloads():
    model = contract()
    assert (
        model.SaveCharacterVoiceRequest.model_validate(SAVE_CHARACTER).replace_existing
        is False
    )
    assert model.SaveCharacterVoiceRequest.model_validate(
        {**SAVE_CHARACTER, "replace_existing": True}
    ).replace_existing
    for cls, payload in [
        (model.CharacterVoiceResponse, SLOT),
        (model.UserVoiceResponse, USER_VOICE),
    ]:
        assert (
            cls.model_validate({"ok": True, "data": payload}).model_dump(mode="json")[
                "data"
            ]
            == payload
        )
    assert (
        model.SaveUserVoiceRequest.model_validate(
            {**SAVE_USER, "name": "  a\x00b  "}
        ).name
        == "ab"
    )
    assert (
        model.SaveUserVoiceRequest.model_validate({**SAVE_USER, "name": " "}).name
        == "未命名音色"
    )
    assert (
        len(
            model.SaveUserVoiceRequest.model_validate(
                {**SAVE_USER, "name": "声" * 90}
            ).name
        )
        == 80
    )


@pytest.mark.parametrize(
    "model_name,payload,field,value",
    [
        ("SaveCharacterVoiceRequest", SAVE_CHARACTER, "replace_existing", "true"),
        ("SaveCharacterVoiceRequest", SAVE_CHARACTER, "expected_slot", {"sha256": ""}),
        ("SaveCharacterVoiceRequest", SAVE_CHARACTER, "candidate_id", "../bad"),
        ("SaveUserVoiceRequest", SAVE_USER, "save_request_id", "../bad"),
        ("SaveUserVoiceRequest", SAVE_USER, "username", "other"),
        ("SaveUserVoiceRequest", SAVE_USER, "owner", "other"),
        ("SaveUserVoiceRequest", SAVE_USER, "name", 17),
    ],
)
def test_save_rejects_invalid_inputs(model_name, payload, field, value):
    with pytest.raises(ValidationError):
        getattr(contract(), model_name).model_validate({**payload, field: value})


@pytest.mark.parametrize("status,code,retryable", ERRORS)
def test_error_policy_and_retryability(status, code, retryable):
    model = contract()
    assert model.ERROR_POLICY[code] == (status, retryable)
    assert (
        model.VoiceDesignError.model_validate(error_fixture(code, retryable)).code
        == code
    )
    with pytest.raises(ValidationError):
        model.VoiceDesignError.model_validate(error_fixture(code, not retryable))
    with pytest.raises(ValidationError):
        model.Failure.model_validate(
            {"code": code, "message": "失败", "retryable": not retryable}
        )


@pytest.mark.parametrize(
    "details",
    [
        {"api_key": "secret"},
        {"path": "/internal/audio"},
        {"voice": "handle"},
        {"field": "api_key"},
        {"retry_after_seconds": -1},
        {"duration_seconds": float("inf")},
    ],
)
def test_error_details_reject_non_whitelisted_fields(details):
    with pytest.raises(ValidationError):
        contract().VoiceDesignError.model_validate(
            {**error_fixture("invalid_input", False), "details": details}
        )


@pytest.fixture
def client():
    from fastapi import FastAPI
    from fastapi.exceptions import RequestValidationError
    from fastapi.responses import JSONResponse
    from fastapi.testclient import TestClient

    model = contract()
    app = FastAPI()

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        # Do not echo Pydantic input, ctx or a raw exception in a public error.
        error = model.VoiceDesignError.model_validate(
            error_fixture("invalid_input", False)
        )
        return JSONResponse(
            status_code=422, content=error.model_dump(mode="json", exclude_none=True)
        )

    @app.post(
        "/candidates",
        response_model=model.CandidateAcceptedResponse,
        status_code=202,
        responses={422: {"model": model.VoiceDesignError}},
    )
    def create(body: model.VoiceDesignCreateRequest):
        return {
            "ok": True,
            "data": {
                "candidate_id": body.request_id,
                "status": "generating",
                "model": None,
            },
        }

    @app.get(
        "/candidates/{state}",
        response_model=model.CandidateResponse,
        responses={410: {"model": model.VoiceDesignError}},
    )
    def query(state: str):
        if state == "expired":
            return JSONResponse(
                status_code=410, content=error_fixture("candidate_expired", False)
            )
        return {"ok": True, "data": CANDIDATES[state]}

    @app.post(
        "/save-character",
        response_model=model.CharacterVoiceResponse,
        responses={409: {"model": model.VoiceDesignError}},
    )
    def save_character(body: model.SaveCharacterVoiceRequest):
        if body.expected_slot.path and not body.replace_existing:
            return JSONResponse(
                status_code=409, content=error_fixture("slot_occupied", False)
            )
        return {"ok": True, "data": SLOT}

    @app.post("/save-user", response_model=model.UserVoiceResponse)
    def save_user(body: model.SaveUserVoiceRequest):
        return {
            "ok": True,
            "data": {**USER_VOICE, "name": body.name, "label": body.name},
        }

    return TestClient(app)


def test_asgi_envelopes_and_replacement(client):
    created = client.post("/candidates", json=CREATE)
    assert created.status_code == 202
    assert created.json() == {"ok": True, "data": CANDIDATES["generating"]}
    for state in ("ready", "failed", "unknown"):
        result = client.get(f"/candidates/{state}")
        assert result.status_code == 200
        assert result.json()["data"]["status"] == state
    expired = client.get("/candidates/expired")
    assert expired.status_code == 410
    assert expired.json()["code"] == "candidate_expired"
    invalid = client.post("/candidates", json={**CREATE, "api_key": "must-not-echo"})
    assert invalid.status_code == 422
    assert invalid.json() == error_fixture("invalid_input", False)
    assert "must-not-echo" not in invalid.text
    assert client.post("/save-character", json=SAVE_CHARACTER).json()["data"] == SLOT
    occupied = {
        **SAVE_CHARACTER,
        "expected_slot": {k: SLOT[k] for k in ("path", "sha256", "updated_at")},
    }
    denied = client.post("/save-character", json=occupied)
    assert denied.status_code == 409
    assert denied.json()["code"] == "slot_occupied"
    assert (
        client.post(
            "/save-character", json={**occupied, "replace_existing": True}
        ).status_code
        == 200
    )
    assert client.post("/save-user", json=SAVE_USER).json()["data"] == USER_VOICE


def test_openapi_exports_input_limits_discriminators_and_errors(client):
    schema = client.get("/openapi.json").json()
    components = schema["components"]["schemas"]
    create = components["VoiceDesignCreateRequest"]
    assert create["additionalProperties"] is False
    assert create["properties"]["preview_text"]["minLength"] == 15
    assert create["properties"]["preview_text"]["maxLength"] == 60
    assert create["properties"]["request_id"]["format"] == "uuid"
    query = schema["paths"]["/candidates/{state}"]["get"]["responses"]
    assert "410" in query
    ref = query["200"]["content"]["application/json"]["schema"]["$ref"].split("/")[-1]
    mapping = components[ref]["properties"]["data"]["discriminator"]["mapping"]
    assert set(mapping) == {"generating", "ready", "failed", "unknown"}
    assert set(components["ExpectedSlot"]["required"]) == {
        "path",
        "sha256",
        "updated_at",
    }
    assert (
        components["SaveCharacterVoiceRequest"]["properties"]["replace_existing"][
            "default"
        ]
        is False
    )
    assert components["ErrorDetails"]["additionalProperties"] is False


@pytest.fixture
def production_api(tmp_path, monkeypatch, request):
    import sys
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from novelvideo.api.auth import get_api_user
    from novelvideo.project_context import ProjectContext
    from novelvideo.audio.voice_design_storage import VoiceDesignStorage

    module = contract()
    ctx = ProjectContext(
        "project",
        "demo",
        "user",
        "owner",
        "owner",
        "user",
        "user",
        (),
        "editor",
        "local",
        tmp_path / "out",
        tmp_path / "state",
        tmp_path / "runtime",
        True,
    )
    state = SimpleNamespace(
        ctx=ctx,
        calls=[],
        enabled=True,
        queue_error=False,
        store=VoiceDesignStorage(ctx, quota_path=tmp_path / "quota.sqlite3"),
    )

    async def resolve(**kwargs):
        from fastapi import HTTPException

        if state.ctx.effective_role == "viewer" and kwargs["required_role"] == "editor":
            raise HTTPException(403, "secret path /private/config")
        return state.ctx

    class ServiceError(Exception):
        def __init__(self, code):
            self.code = code

    async def config(**kwargs):
        if not state.enabled or kwargs["catalog_id"] not in state.models:
            raise ServiceError("voice_design_unavailable")
        model = state.models[kwargs["catalog_id"]]
        return SimpleNamespace(
            config_digest=model["config_digest"],
            snapshot=lambda: model,
            billing_params=lambda: {
                "feature_key": "audio.voice_design",
                "item_count": 1,
                "catalog_id": model["catalog_id"],
                "voice_design_config": model,
            },
        )

    state.models = {
        "design": {
            "catalog_id": "design",
            "label": "CosyVoice",
            "model": "voice-enrollment",
            "mode": "resource",
            "target_model": {"catalog_id": "target", "model": "cosyvoice-v3.5-flash"},
            "config_digest": "d" * 64,
            "execution_mode": "gateway",
        },
        "qwen": {
            "catalog_id": "qwen",
            "label": "Qwen",
            "model": "qwen-voice-design",
            "mode": "resource",
            "target_model": {
                "catalog_id": "qwen-tts",
                "model": "qwen3-tts-vd-2026-01-26",
            },
            "config_digest": "e" * 64,
            "execution_mode": "gateway",
        },
        "seed": {
            "catalog_id": "seed",
            "label": "Seed Audio",
            "model": "seed-audio-1.0",
            "mode": "prompted_speech",
            "target_model": None,
            "config_digest": "f" * 64,
            "execution_mode": "gateway",
        },
    }

    async def list_configs(**kwargs):
        if not state.enabled:
            raise ServiceError("voice_design_unavailable")
        return [await config(catalog_id=key, **kwargs) for key in state.models]

    async def enqueue(*args, **kwargs):
        state.calls.append(kwargs)
        if state.queue_error:
            raise RuntimeError("secret provider key")

    if getattr(request, "param", None) != "real_service":
        monkeypatch.setitem(
            sys.modules,
            "novelvideo.audio.voice_design_service",
            SimpleNamespace(
                resolve_voice_design_config=config,
                list_voice_design_configs=list_configs,
                VoiceDesignError=ServiceError,
            ),
        )
    monkeypatch.setattr(module, "resolve_project_context", resolve)
    monkeypatch.setattr(
        module,
        "VoiceDesignStorage",
        lambda ctx: VoiceDesignStorage(ctx, quota_path=tmp_path / "quota.sqlite3"),
    )
    monkeypatch.setattr(module, "enqueue_project_task", enqueue)
    app = FastAPI()
    app.include_router(module.router, prefix="/api/v1")
    app.dependency_overrides[get_api_user] = lambda: {"user_id": "user"}
    state.client = TestClient(app)
    state.url = "/api/v1/projects/project/voice-design/candidates"
    return state


def test_real_create_replay_and_conflict(production_api):
    s = production_api
    first = s.client.post(s.url, json=CREATE)
    assert first.status_code == 202
    assert s.client.post(s.url, json=CREATE).json() == first.json()
    assert len(s.calls) == 1
    assert s.calls[0]["scope"] == s.store.task_scope(REQUEST_ID)
    assert s.calls[0]["payload"]["candidate_id"] == REQUEST_ID
    changed = s.client.post(s.url, json={**CREATE, "description": "different"})
    assert changed.status_code == 409
    assert changed.json()["code"] == "idempotency_conflict"


def test_real_queue_failure_recovers_same_candidate(production_api):
    s = production_api
    s.queue_error = True
    failed = s.client.post(s.url, json=CREATE)
    assert failed.status_code == 504
    assert failed.json()["retryable"] is True
    assert failed.json()["code"] == "generation_unknown"
    assert "secret" not in failed.text
    assert s.store.get(REQUEST_ID)["status"] == "generating"
    s.queue_error = False
    assert s.client.post(s.url, json=CREATE).status_code == 202
    assert s.calls[0]["scope"] == s.calls[1]["scope"]
    s.store.claim(REQUEST_ID)
    s.store.mark_unknown(REQUEST_ID)
    assert s.client.post(s.url, json=CREATE).json()["data"]["status"] == "unknown"
    assert len(s.calls) == 2


def make_ready(s, create=CREATE):
    from hashlib import sha256

    candidate_id = create["request_id"]
    assert s.client.post(s.url, json=create).status_code == 202
    s.store.claim(candidate_id)
    path = s.store.output_path(candidate_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"0123456789")
    s.store.complete(
        candidate_id, duration_seconds=3, sha256=sha256(path.read_bytes()).hexdigest()
    )
    return path


def test_real_recent_candidates_empty_and_openapi(production_api):
    s = production_api
    response = s.client.get(s.url)
    assert response.status_code == 200
    assert response.json() == {"ok": True, "data": {"candidates": [], "next_cursor": None, "retention_seconds": 604800}}
    schema = s.client.get("/openapi.json").json()
    assert (
        "get" in schema["paths"]["/api/v1/projects/{project}/voice-design/candidates"]
    )
    items = schema["components"]["schemas"]["CandidateList"]["properties"]["candidates"]
    assert items["maxItems"] == 100
    assert items["items"]["$ref"].endswith("/CandidateReady")


def test_real_recent_candidates_return_latest_five(production_api):
    from uuid import uuid4

    s = production_api
    ids = [str(uuid4()) for _ in range(6)]
    for candidate_id in ids:
        make_ready(s, {**CREATE, "request_id": candidate_id})
    items = s.client.get(s.url).json()["data"]["candidates"]
    assert [item["candidate_id"] for item in items] == list(reversed(ids[-5:]))
    assert len(s.calls) == 6


def test_real_recent_candidates_page_without_eviction_or_model_call(production_api):
    from uuid import uuid4

    s = production_api
    ids = [str(uuid4()) for _ in range(7)]
    for candidate_id in ids:
        make_ready(s, {**CREATE, "request_id": candidate_id})
    collected = []
    cursor = None
    while True:
        params = {"limit": 2}
        if cursor:
            params["cursor"] = cursor
        response = s.client.get(s.url, params=params)
        assert response.status_code == 200, response.text
        page = response.json()["data"]
        assert page["retention_seconds"] == 604800
        collected.extend(item["candidate_id"] for item in page["candidates"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert collected == list(reversed(ids))
    assert len(s.calls) == 7
    assert s.client.get(s.url + "/" + ids[0]).status_code == 200
    for params in ({"limit": 0}, {"limit": 101}, {"cursor": "not-a-cursor"}):
        response = s.client.get(s.url, params=params)
        assert response.status_code == 422
        assert response.json()["code"] == "invalid_input"


def test_real_candidate_library_publish_is_explicit_idempotent_and_editor_only(production_api, monkeypatch):
    from dataclasses import replace
    from novelvideo.freezone.video_node import load_video_character_library

    s = production_api
    make_ready(s)
    role_file = s.ctx.output_dir / "assets/characters/hero/voices/voice_default.mp3"
    role_file.parent.mkdir(parents=True)
    role_file.write_bytes(b"formal voice unchanged")
    url = s.url + f"/{REQUEST_ID}/save-to-library"
    body = {"save_request_id": SAVE_ID, "name": " Project voice "}
    s.ctx = replace(s.ctx, effective_role="viewer")
    assert s.client.post(url, json=body).status_code == 403
    assert load_video_character_library(s.ctx.output_dir) == []
    s.ctx = replace(s.ctx, effective_role="editor")
    result = s.client.post(url, json=body)
    assert result.status_code == 200, result.text
    data = result.json()["data"]
    assert set(data) == {"asset_id", "name", "url", "sha256", "duration_seconds"}
    assert data["name"] == "Project voice"
    assert data["url"].startswith("/static/projects/project/assets/audio/voice-design/")
    assert role_file.read_bytes() == b"formal voice unchanged"
    assert s.client.post(url, json=body).json() == result.json()
    assert len(load_video_character_library(s.ctx.output_dir)) == 1
    assert s.client.get(s.url).json()["data"]["candidates"] == []
    assert len(s.calls) == 1
    from novelvideo.api.routes import freezone

    # Exercise the real shared-library resolver and viewer read route. Private
    # candidate ownership remains independent of project asset visibility.
    monkeypatch.setattr(freezone, "resolve_project_context", contract().resolve_project_context)
    s.client.app.include_router(freezone.router, prefix="/api/v1")
    s.ctx = replace(s.ctx, requester_user_id="other", effective_role="viewer")
    shared = s.client.get("/api/v1/projects/project/freezone/video/character-library")
    assert shared.status_code == 200, shared.text
    assert shared.json()["data"][0]["voice_design"]["asset_id"] == data["asset_id"]
    assert s.client.get(s.url).json()["data"]["candidates"] == []
    assert s.client.post(url, json=body).status_code == 403
    assert len(s.calls) == 1


def test_real_recent_legacy_candidate_does_not_invent_model(production_api):
    import sqlite3

    s = production_api
    make_ready(s)
    with sqlite3.connect(s.store.db_path) as db:
        db.execute(
            "UPDATE candidates SET model_snapshot=NULL,catalog_id=NULL,config_digest=NULL"
        )
    items = s.client.get(s.url).json()["data"]["candidates"]
    assert len(items) == 1
    assert items[0]["model"] is None
    assert items[0]["candidate_id"] == REQUEST_ID


def test_real_library_publish_concurrent_retries_converge(production_api):
    from concurrent.futures import ThreadPoolExecutor
    from novelvideo.freezone.video_node import load_video_character_library

    s = production_api
    make_ready(s)
    url = s.url + f"/{REQUEST_ID}/save-to-library"
    body = {"save_request_id": SAVE_ID, "name": "Shared voice"}
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(lambda _: s.client.post(url, json=body), range(2)))
    assert [response.status_code for response in responses] == [200, 200]
    assert responses[0].json() == responses[1].json()
    assert len(load_video_character_library(s.ctx.output_dir)) == 1
    assert len(list((s.ctx.output_dir / "assets/audio/voice-design").glob("*.mp3"))) == 1
    assert len(s.calls) == 1


def test_real_recent_candidates_reuse_snapshot_without_gateway_or_catalog(
    production_api,
):
    from dataclasses import replace
    from uuid import uuid4

    s = production_api
    make_ready(s)
    newer_id = str(uuid4())
    original_prompt = "A clear and calm voice"
    make_ready(
        s,
        {
            **CREATE,
            "request_id": newer_id,
            "catalog_id": "seed",
            "config_digest": "f" * 64,
            "description": original_prompt,
        },
    )
    s.enabled = False
    s.models = {}
    s.ctx = replace(s.ctx, effective_role="viewer")
    response = s.client.get(s.url)
    assert response.status_code == 200
    items = response.json()["data"]["candidates"]
    assert [item["candidate_id"] for item in items] == [newer_id, REQUEST_ID]
    assert items[0]["description"] == original_prompt
    assert items[0]["model"]["model"] == "seed-audio-1.0"
    assert items[1]["model"]["model"] == "voice-enrollment"
    for item in items:
        contract().CandidateReady.model_validate(item)
        assert s.client.get(item["preview_url"]).content == b"0123456789"
    assert len(s.calls) == 2


@pytest.mark.parametrize("scope", ["requester_user_id", "project_id"])
def test_real_recent_candidates_are_requester_and_project_private(
    production_api, scope
):
    from dataclasses import replace

    s = production_api
    make_ready(s)
    s.ctx = replace(s.ctx, **{scope: "other"})
    response = s.client.get(s.url)
    assert response.status_code == 200
    assert response.json() == {"ok": True, "data": {"candidates": [], "next_cursor": None, "retention_seconds": 604800}}
    assert len(s.calls) == 1


def test_real_recent_candidates_exclude_successful_saves_and_expire(production_api):
    import sqlite3
    from uuid import uuid4

    s = production_api
    path = make_ready(s)
    s.store.save_receipt(SAVE_ID, REQUEST_ID, "account", "voice", None)
    assert len(s.client.get(s.url).json()["data"]["candidates"]) == 1
    s.store.save_receipt(SAVE_ID, REQUEST_ID, "account", "voice", {"voice_id": "saved"})
    assert s.client.get(s.url).json()["data"]["candidates"] == []
    unsaved_id = str(uuid4())
    temporary = make_ready(s, {**CREATE, "request_id": unsaved_id})
    with sqlite3.connect(s.store.db_path) as db:
        db.execute("UPDATE candidates SET expires_at=0")
    assert s.client.get(s.url).json()["data"]["candidates"] == []
    assert not temporary.exists() and not path.exists()


def test_real_recent_candidates_require_authentication_and_home_node(
    production_api,
    monkeypatch,
):
    from fastapi import HTTPException
    from novelvideo.api.auth import get_api_user

    s = production_api

    def wrong_home(*args, **kwargs):
        raise HTTPException(503, "private internal home node")

    monkeypatch.setattr(contract(), "require_project_home_node", wrong_home)
    response = s.client.get(s.url)
    assert response.status_code == 503
    assert response.json()["code"] == "voice_design_unavailable"
    assert "private" not in response.text

    def denied():
        raise HTTPException(401, "secret authentication details")

    s.client.app.dependency_overrides[get_api_user] = denied
    response = s.client.get(s.url)
    assert response.status_code == 401
    assert response.json()["code"] == "unauthenticated"
    assert "secret" not in response.text


@pytest.mark.parametrize(
    "status,code", [(403, "voice_design_forbidden"), (404, "project_not_found")]
)
def test_real_recent_candidates_require_project_viewer(
    production_api,
    monkeypatch,
    status,
    code,
):
    from fastapi import HTTPException

    async def denied(**kwargs):
        assert kwargs["required_role"] == "viewer"
        raise HTTPException(status, "private project membership details")

    monkeypatch.setattr(contract(), "resolve_project_context", denied)
    response = production_api.client.get(production_api.url)
    assert response.status_code == status
    assert response.json()["code"] == code
    assert "private" not in response.text


def test_real_audio_range_etag_and_disabled_existing_access(production_api):
    from dataclasses import replace

    s = production_api
    make_ready(s)
    s.enabled = False
    s.ctx = replace(s.ctx, effective_role="viewer")
    assert s.client.get(s.url + "/" + REQUEST_ID).json()["data"]["status"] == "ready"
    audio = s.client.get(s.url + "/" + REQUEST_ID + "/audio")
    assert audio.content == b"0123456789"
    assert audio.headers["cache-control"] == "private, no-store"
    assert audio.headers["etag"].startswith('"')
    partial = s.client.get(
        s.url + "/" + REQUEST_ID + "/audio", headers={"range": "bytes=2-4"}
    )
    assert partial.status_code == 206 and partial.content == b"234"
    assert partial.headers["content-range"] == "bytes 2-4/10"
    assert (
        s.client.get(
            s.url + "/" + REQUEST_ID + "/audio", headers={"range": "bytes=20-30"}
        ).status_code
        == 416
    )
    assert (
        s.client.get(
            s.url + "/" + REQUEST_ID + "/audio", headers={"range": "bytes=0-1,3-4"}
        ).status_code
        == 416
    )
    assert len(s.calls) == 1
    assert s.client.post(s.url, json=CREATE).status_code == 403


def test_real_isolation_validation_and_missing_audio(production_api):
    from dataclasses import replace

    s = production_api
    path = make_ready(s)
    s.ctx = replace(s.ctx, requester_user_id="other")
    assert s.client.get(s.url + "/" + REQUEST_ID).status_code == 404
    assert s.client.get(s.url + "/" + REQUEST_ID + "/audio").status_code == 404
    s.ctx = replace(s.ctx, requester_user_id="user")
    path.unlink()
    assert (
        s.client.get(s.url + "/" + REQUEST_ID + "/audio").json()["code"]
        == "candidate_audio_missing"
    )
    invalid = s.client.post(s.url, json={**CREATE, "token": "top-secret"})
    assert invalid.status_code == 422
    assert invalid.json()["code"] == "invalid_input"
    assert "top-secret" not in invalid.text
    s.enabled = False
    from uuid import uuid4

    assert (
        s.client.post(s.url, json={**CREATE, "request_id": str(uuid4())}).status_code
        == 503
    )


def test_real_pending_and_expired(production_api):
    s = production_api
    s.client.post(s.url, json=CREATE)
    assert s.client.get(s.url + "/" + REQUEST_ID + "/audio").status_code == 409
    s.store.claim(REQUEST_ID)
    s.store.mark_unknown(REQUEST_ID)
    assert (
        s.client.get(s.url + "/" + REQUEST_ID).json()["data"]["failure"]["code"]
        == "generation_unknown"
    )


def test_real_expired_candidate_returns_410(production_api):
    s = production_api
    make_ready(s)
    import sqlite3

    with sqlite3.connect(s.store.db_path) as db:
        db.execute("UPDATE candidates SET expires_at=0")
    for suffix in ["", "/audio"]:
        response = s.client.get(s.url + "/" + REQUEST_ID + suffix)
        assert response.status_code == 410
        assert response.json()["code"] == "candidate_expired"
    assert s.client.post(s.url, json=CREATE).status_code == 410


def test_real_authentication_failure_is_safe_envelope(production_api):
    from fastapi import HTTPException
    from novelvideo.api.auth import get_api_user

    s = production_api

    def denied():
        raise HTTPException(401, "secret authentication details")

    s.client.app.dependency_overrides[get_api_user] = denied
    response = s.client.get(s.url + "/" + REQUEST_ID)
    assert response.status_code == 401
    assert response.json()["code"] == "unauthenticated"
    assert "secret" not in response.text


def test_real_registration():
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    from novelvideo.api import api_router
    from novelvideo.api.auth import get_api_user

    app = FastAPI()
    app.include_router(api_router)

    def denied():
        raise HTTPException(401)

    app.dependency_overrides[get_api_user] = denied
    client = TestClient(app)
    for suffix in ["", "/audio"]:
        response = client.get(
            f"/api/v1/projects/project/voice-design/candidates/{REQUEST_ID}{suffix}"
        )
        assert response.status_code == 401
        assert response.json()["code"] == "unauthenticated"


@pytest.mark.parametrize(
    "status,code",
    [
        (402, "insufficient_credits"),
        (429, "rate_limited"),
        (403, "voice_design_forbidden"),
    ],
)
def test_real_admission_failure_keeps_status_and_sanitizes(
    production_api, monkeypatch, status, code
):
    from fastapi import HTTPException

    s = production_api

    async def reject(*args, **kwargs):
        raise HTTPException(status, "secret credentials and paths")

    monkeypatch.setattr(contract(), "enqueue_project_task", reject)
    response = s.client.post(s.url, json=CREATE)
    assert response.status_code == status
    assert response.json()["code"] == code
    assert "secret" not in response.text


def test_surface_required_and_existing_categories_only():
    with pytest.raises(ValidationError):
        contract().VoiceDesignCreateRequest.model_validate(
            {k: v for k, v in CREATE.items() if k != "surface"}
        )
    with pytest.raises(ValidationError):
        contract().VoiceDesignCreateRequest.model_validate(
            {**CREATE, "surface": "audio"}
        )


@pytest.mark.parametrize(
    "surface,product_surface", [("supertale", "mainline"), ("canvas", "freezone")]
)
def test_source_persists_across_queue_recovery(
    production_api, surface, product_surface
):
    s = production_api
    body = {**CREATE, "surface": surface}
    s.queue_error = True
    assert s.client.post(s.url, json=body).status_code == 504
    s.queue_error = False
    assert s.client.post(s.url, json=body).status_code == 202
    assert s.store.get(REQUEST_ID)["surface"] == surface
    assert [call["product_surface"] for call in s.calls] == [
        product_surface,
        product_surface,
    ]
    changed = {**body, "surface": "canvas" if surface == "supertale" else "supertale"}
    response = s.client.post(s.url, json=changed)
    assert response.status_code == 409
    assert response.json()["code"] == "idempotency_conflict"
    assert len(s.calls) == 2


@pytest.mark.parametrize("surface", ["supertale", "canvas"])
def test_project_quote_uses_authorized_context(production_api, monkeypatch, surface):
    import sys
    from dataclasses import replace

    s = production_api
    seen = []

    async def quote(*, ctx, surface, catalog_id):
        seen.append((ctx, surface, catalog_id))
        return {
            "ok": True,
            "data": {"cost": 1, "display": "1", "unit": "call", "quantity": 1},
        }

    monkeypatch.setattr(
        sys.modules["novelvideo.audio.voice_design_service"],
        "quote_voice_design",
        quote,
        raising=False,
    )
    url = s.url.removesuffix("/candidates") + "/quote"
    response = s.client.get(url, params={"surface": surface, "catalog_id": "design"})
    assert response.status_code == 200
    assert response.json()["data"]["cost"] == 1
    assert seen == [(s.ctx, surface, "design")]
    assert s.client.get(url).status_code == 422
    assert s.client.get(url, params={"surface": "audio"}).status_code == 422
    s.ctx = replace(s.ctx, effective_role="viewer")
    assert (
        s.client.get(
            url, params={"surface": surface, "catalog_id": "design"}
        ).status_code
        == 403
    )
    assert len(seen) == 1


def test_actual_task_manager_isolates_requester_with_same_uuid(
    production_api, monkeypatch
):
    from dataclasses import replace
    from novelvideo.task_state import TaskStateManager

    manager = TaskStateManager()
    results = []

    async def enqueue(ctx, **kwargs):
        task, reserved = manager.reserve_task_for_project(
            ctx, kwargs["task_type"], 0, scope=kwargs["scope"], metadata={}
        )
        results.append((task.task_id, reserved))

    monkeypatch.setattr(contract(), "enqueue_project_task", enqueue)
    s = production_api
    assert s.client.post(s.url, json=CREATE).status_code == 202
    s.ctx = replace(s.ctx, requester_user_id="second-user")
    assert s.client.post(s.url, json=CREATE).status_code == 202
    assert [r[1] for r in results] == [True, True]
    assert results[0][0] != results[1][0]


def test_audio_rejects_symlink_parent(production_api):
    s = production_api
    path = make_ready(s)
    parent = path.parent
    moved = parent.with_name("formal")
    parent.rename(moved)
    parent.symlink_to(moved, target_is_directory=True)
    response = s.client.get(s.url + "/" + REQUEST_ID + "/audio")
    assert response.status_code == 500
    assert response.json()["code"] == "candidate_persist_failed"
    assert (moved / path.name).read_bytes() == b"0123456789"


def test_final_app_lifespan_cleans_old_users_without_requests(
    production_api, monkeypatch
):
    from importlib import import_module
    from types import SimpleNamespace
    from threading import Event
    from fastapi.testclient import TestClient
    from novelvideo.audio.voice_design_storage import sweep_candidates
    from novelvideo.ports import registry
    from novelvideo import sqlite_pragmas
    from novelvideo.shared import runtime_env
    from novelvideo.chat.director_auto import coordinator

    s = production_api
    path = make_ready(s)
    import sqlite3

    with sqlite3.connect(s.store.db_path) as db:
        db.execute("UPDATE candidates SET expires_at=1")

    async def noop(*args, **kwargs):
        pass

    original_get = registry.get_port
    from novelvideo.ports.local.project import SQLiteProjectRegistry

    monkeypatch.setattr("novelvideo.ports.get_project_registry", SQLiteProjectRegistry)
    monkeypatch.setattr(registry, "ensure_bootstrap", lambda: None)
    monkeypatch.setattr(
        registry,
        "get_port",
        lambda name: (
            SimpleNamespace(on_startup=noop, on_shutdown=noop)
            if name == "lifecycle"
            else original_get(name)
        ),
    )
    monkeypatch.setattr(sqlite_pragmas, "litestream_enabled", lambda: False)
    monkeypatch.setattr(runtime_env, "is_ce_effective", lambda: False)
    monkeypatch.setattr(coordinator, "resume", noop)
    monkeypatch.setattr(coordinator, "shutdown", noop)
    completed = Event()

    def sweep():
        sweep_candidates(quota_path=s.store.quota_path)
        completed.set()

    monkeypatch.setattr(contract(), "sweep_candidates", sweep)
    app = import_module("novelvideo.api.app").create_app()
    with TestClient(app):
        assert completed.wait(3)
        assert not path.exists()
        task = app.state.voice_design_cleanup
        assert not task.done()
    assert task.cancelled()


def test_legacy_bindings_survive_generation(production_api):
    import asyncio
    from novelvideo.models import NovelCharacter, CharacterIdentity
    from novelvideo.sqlite_store import SQLiteStore
    from novelvideo.seedance2_i2v.voice_clone import resolve_character_voice

    s = production_api
    paths = {}
    for slot in ("default", "child", "identity"):
        path = s.ctx.output_dir / f"{slot}.mp3"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(slot.encode())
        paths[slot] = path.name
    identity = CharacterIdentity(
        identity_id="legacy",
        identity_name="legacy",
        character_name="hero",
        age_group="child",
        reference_audio_path=paths["identity"],
    )
    character = NovelCharacter(
        name="hero",
        reference_audio_path=paths["default"],
        voice_samples_by_age_group={
            "child": {"path": paths["child"], "sha256": "", "updated_at": ""}
        },
        identities_json="[]",
    )
    character.identities = [identity]

    async def seed():
        store = SQLiteStore(
            "demo", output_dir=str(s.ctx.output_dir), state_dir=str(s.ctx.state_dir)
        )
        await store.initialize()
        await store.add_character(character)
        await store.close()

    asyncio.run(seed())
    before = character.model_dump()
    tiers = [
        resolve_character_voice(
            project_dir=s.ctx.output_dir, character=character, identity=i
        ).tier
        for i in (
            None,
            CharacterIdentity(
                identity_id="age",
                identity_name="age",
                character_name="hero",
                age_group="child",
            ),
            identity,
        )
    ]
    assert tiers == ["character_default", "age_group_preset", "identity_override"]
    make_ready(s)

    async def read():
        store = SQLiteStore(
            "demo", output_dir=str(s.ctx.output_dir), state_dir=str(s.ctx.state_dir)
        )
        await store.initialize()
        result = await store.get_character_from_graph("hero")
        await store.close()
        return result

    after = asyncio.run(read())
    # Database row timestamps are independent of the binding contract.
    assert {k: v for k, v in after.model_dump().items() if k != "updated_at"} == {
        k: v for k, v in before.items() if k != "updated_at"
    }
    assert [
        resolve_character_voice(
            project_dir=s.ctx.output_dir, character=after, identity=i
        ).tier
        for i in (
            None,
            CharacterIdentity(
                identity_id="age",
                identity_name="age",
                character_name="hero",
                age_group="child",
            ),
            identity,
        )
    ] == tiers
    assert all(
        (s.ctx.output_dir / path).read_bytes() == slot.encode()
        for slot, path in paths.items()
    )


@pytest.fixture
def generated_user_api(production_api, monkeypatch, tmp_path):
    from novelvideo.api.routes import freezone
    from novelvideo.freezone import audio_node

    s = production_api
    monkeypatch.setattr(
        freezone, "resolve_project_context", contract().resolve_project_context
    )
    monkeypatch.setattr(freezone, "VoiceDesignStorage", contract().VoiceDesignStorage)
    monkeypatch.setattr(audio_node, "OUTPUT_DIR", tmp_path / "accounts")
    monkeypatch.setattr(audio_node, "_duration_ms", lambda path: 3000)

    class EmptyStore:
        async def list_characters(self):
            return []

    async def store(ctx):
        return EmptyStore()

    monkeypatch.setattr(freezone, "make_sqlite_store_for_context", store)
    s.client.app.include_router(freezone.router, prefix="/api/v1")
    s.save_url = "/api/v1/projects/project/freezone/audio/voices/save-generated"
    s.references_url = "/api/v1/projects/project/freezone/audio/references"
    s.audio_node = audio_node
    s.freezone = freezone
    return s


def test_generated_user_voice_save_and_replay(generated_user_api):
    s = generated_user_api
    path = make_ready(s)
    s.enabled = False
    first = s.client.post(s.save_url, json=SAVE_USER)
    assert first.status_code == 200, first.text
    voice = first.json()["data"]
    assert voice["scope"] == "user_custom" and voice["voice_id"].startswith("fv_")
    assert voice["sha256"] == s.store.get(REQUEST_ID)["sha256"]
    assert s.client.get(voice["url"]).content == path.read_bytes()
    assert s.client.post(s.save_url, json=SAVE_USER).json() == first.json()
    references = s.client.get(s.references_url).json()["data"]
    assert references["available"] == references["user_voices"] == [voice]
    assert len(s.calls) == 1
    for change in ({"name": "other"}, {"candidate_id": SAVE_ID}):
        response = s.client.post(s.save_url, json={**SAVE_USER, **change})
        assert response.status_code == 409
        assert response.json()["code"] == "idempotency_conflict"
        assert response.json()["request_id"] == SAVE_ID
    s.store.clock = lambda: 10**12
    s.store.cleanup()
    assert not path.exists()
    assert s.client.post(s.save_url, json=SAVE_USER).json() == first.json()
    assert s.client.get(voice["url"]).content == b"0123456789"


def test_generated_user_voice_belongs_to_requester(generated_user_api):
    s = generated_user_api
    make_ready(s)
    voice = s.client.post(s.save_url, json=SAVE_USER).json()["data"]
    assert s.ctx.owner_username != s.ctx.requester_username
    assert s.audio_node.list_user_audio_voices(s.ctx.owner_username) == []
    assert (
        s.audio_node.list_user_audio_voices(s.ctx.requester_username)[0]["voice_id"]
        == voice["voice_id"]
    )
    assert (
        s.client.post(s.save_url, json={**SAVE_USER, "username": "owner"}).status_code
        == 422
    )


@pytest.mark.parametrize(
    "body", [b"{bad json", b'{"voices": "bad"}', b'{"voices": [null]}']
)
def test_generated_user_voice_rejects_corrupt_index(generated_user_api, body):
    s = generated_user_api
    make_ready(s)
    index = s.audio_node.user_audio_voices_index_path("user")
    index.parent.mkdir(parents=True, exist_ok=True)
    index.write_bytes(body)
    response = s.client.post(s.save_url, json=SAVE_USER)
    assert response.status_code == 500
    assert response.json()["code"] == "save_failed"
    upload = s.client.post(
        s.save_url.removesuffix("/save-generated"),
        files={"file": ("voice.mp3", b"upload", "audio/mpeg")},
    )
    assert upload.status_code == 400
    assert index.read_bytes() == body


def test_generated_user_voice_lock_timeout_is_retryable_without_publication(
    generated_user_api, monkeypatch
):
    import portalocker

    s = generated_user_api
    preview = make_ready(s)
    original_preview = preview.read_bytes()
    directory = s.audio_node.user_audio_voices_dir("user")
    directory.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(s.audio_node, "_USER_AUDIO_VOICE_LOCK_TIMEOUT_SECONDS", 0)
    with (directory / ".voices.lock").open("a+b") as holder:
        portalocker.lock(holder, portalocker.LOCK_EX | portalocker.LOCK_NB)
        try:
            response = s.client.post(s.save_url, json=SAVE_USER)
        finally:
            portalocker.unlock(holder)
    assert response.status_code == 500
    assert response.json()["code"] == "save_failed"
    assert response.json()["retryable"] is True
    assert s.store.get(REQUEST_ID)["status"] == "ready"
    assert preview.read_bytes() == original_preview
    assert s.audio_node.list_user_audio_voices("user") == []
    assert not s.audio_node.user_audio_voices_index_path("user").exists()
    recovered = s.client.post(s.save_url, json=SAVE_USER)
    assert recovered.status_code == 200, recovered.text
    assert len(s.audio_node.list_user_audio_voices("user")) == 1


def test_generated_user_voice_isolation_and_readiness(generated_user_api):
    from dataclasses import replace

    s = generated_user_api
    original = s.ctx
    make_ready(s)
    for changed in (
        replace(original, requester_user_id="other", requester_username="other"),
        replace(original, project_id="other"),
    ):
        s.ctx = changed
        response = s.client.post(s.save_url, json=SAVE_USER)
        assert (
            response.status_code == 404
            and response.json()["code"] == "candidate_not_found"
        )
    s.ctx = replace(original, effective_role="viewer")
    assert s.client.post(s.save_url, json=SAVE_USER).status_code == 403
    s.ctx = original
    assert (
        s.client.post(s.url, json={**CREATE, "request_id": SAVE_ID}).status_code == 202
    )
    response = s.client.post(s.save_url, json={**SAVE_USER, "candidate_id": SAVE_ID})
    assert (
        response.status_code == 409 and response.json()["code"] == "candidate_not_ready"
    )
    s.store.clock = lambda: 10**12
    s.store.cleanup()
    response = s.client.post(s.save_url, json=SAVE_USER)
    assert (
        response.status_code == 410 and response.json()["code"] == "candidate_expired"
    )


def test_generated_user_voice_recovers_interrupted_receipt(
    generated_user_api, monkeypatch
):
    import sqlite3
    from novelvideo.audio.voice_design_storage import VoiceDesignStorage

    s = generated_user_api
    make_ready(s)
    original = VoiceDesignStorage.save_receipt
    failures = []

    def interrupted(storage, request_id, candidate_id, kind, target, result):
        if kind == "account" and result is not None and not failures:
            failures.append(True)
            raise sqlite3.OperationalError("simulated interrupted receipt")
        return original(storage, request_id, candidate_id, kind, target, result)

    monkeypatch.setattr(VoiceDesignStorage, "save_receipt", interrupted)
    assert s.client.post(s.save_url, json=SAVE_USER).status_code == 500
    published = s.audio_node.list_user_audio_voices("user")
    assert len(published) == 1
    s.store.clock = lambda: 10**12
    s.store.cleanup()
    response = s.client.post(s.save_url, json=SAVE_USER)
    assert response.status_code == 200
    assert response.json()["data"]["voice_id"] == published[0]["voice_id"]
    assert len(s.audio_node.list_user_audio_voices("user")) == 1
    assert s.store.receipt(SAVE_ID, "account")["result"] is not None


def _concurrent_user_voice_upload(output, event, queue, number):
    from pathlib import Path
    from novelvideo.freezone import audio_node

    audio_node.OUTPUT_DIR = Path(output)
    audio_node._duration_ms = lambda path: 0
    event.wait(10)
    try:
        voice = audio_node.create_user_audio_voice(
            username="user",
            name=f"upload-{number}",
            filename="upload.mp3",
            content=b"upload",
        )
        queue.put(voice["voice_id"])
    except Exception as exc:
        queue.put(str(exc))


def test_generated_user_voice_concurrent_upload(generated_user_api):
    import multiprocessing

    s = generated_user_api
    make_ready(s)
    s.audio_node.create_user_audio_voice(
        username="user", name="existing", filename="old.mp3", content=b"old"
    )
    context = multiprocessing.get_context("spawn")
    event, queue = context.Event(), context.Queue()
    processes = [
        context.Process(
            target=_concurrent_user_voice_upload,
            args=(str(s.audio_node.OUTPUT_DIR), event, queue, i),
        )
        for i in range(4)
    ]
    for process in processes:
        process.start()
    event.set()
    try:
        response = s.client.post(s.save_url, json=SAVE_USER)
        assert response.status_code == 200
        ids = [queue.get(timeout=10) for _ in processes]
        assert all(voice_id.startswith("fv_") for voice_id in ids)
    finally:
        for process in processes:
            process.join(10)
            if process.is_alive():
                process.kill()
                process.join()
    records = s.audio_node.list_user_audio_voices("user")
    assert len(records) == 6
    assert {r["name"] for r in records} == {
        "existing",
        SAVE_USER["name"],
        *(f"upload-{i}" for i in range(4)),
    }
    assert all(r["exists"] for r in records)


def test_candidate_reused_across_character_and_canvas(generated_user_api, monkeypatch):
    import asyncio
    from novelvideo.api.routes import characters
    from novelvideo.models import NovelCharacter
    from novelvideo.sqlite_store import SQLiteStore

    s = generated_user_api
    path = make_ready(s)
    content = path.read_bytes()

    async def exercise():
        store = SQLiteStore(
            "demo", output_dir=str(s.ctx.output_dir), state_dir=str(s.ctx.state_dir)
        )
        await store.initialize()
        try:
            await store.add_character(NovelCharacter(name="hero"))

            async def resolve(*args, **kwargs):
                return (
                    s.ctx,
                    "owner",
                    "demo",
                    s.ctx.output_dir,
                    str(s.ctx.output_dir),
                    store,
                )

            monkeypatch.setattr(characters, "_resolve_character_project", resolve)
            monkeypatch.setattr(
                characters, "VoiceDesignStorage", contract().VoiceDesignStorage
            )
            monkeypatch.setattr(
                characters,
                "make_static_url_for_context",
                lambda ctx, rel, local_path=None: "/static/" + rel,
            )
            s.client.app.include_router(characters.router, prefix="/api/v1")
            invalid = s.client.post(
                "/api/v1/projects/project/characters/hero/voice-samples/default/save-generated",
                json={**SAVE_CHARACTER, "username": "owner"},
            )
            assert invalid.status_code == 422
            assert invalid.json()["request_id"] == SAVE_ID
            character = await characters.save_generated_character_voice(
                project="project",
                name="hero",
                slot="default",
                body=contract().SaveCharacterVoiceRequest.model_validate(
                    SAVE_CHARACTER
                ),
                user={"user_id": "user"},
            )
            voice = s.client.post(s.save_url, json=SAVE_USER)
            assert voice.status_code == 200
            assert s.store.receipt(SAVE_ID, "character") is not None
            assert s.store.receipt(SAVE_ID, "account") is not None
            s.store.clock = lambda: 10**12
            s.store.cleanup()
            assert not path.exists()
            assert (
                s.ctx.output_dir / character["data"]["path"]
            ).read_bytes() == content
            assert s.client.get(voice.json()["data"]["url"]).content == content
            assert len(s.calls) == 1
        finally:
            await store.close()

    asyncio.run(exercise())


@pytest.mark.asyncio
async def test_generated_user_voice_cancellation_finishes_publication(
    generated_user_api, monkeypatch
):
    import asyncio
    import threading

    s = generated_user_api
    make_ready(s)
    entered, release = threading.Event(), threading.Event()
    original = s.freezone.create_user_audio_voice

    def slow(**kwargs):
        entered.set()
        assert release.wait(10)
        return original(**kwargs)

    monkeypatch.setattr(s.freezone, "create_user_audio_voice", slow)
    task = asyncio.create_task(
        s.freezone.save_generated_freezone_audio_voice(
            project="project",
            body=contract().SaveUserVoiceRequest.model_validate(SAVE_USER),
            user={"user_id": "user"},
        )
    )
    assert await asyncio.to_thread(entered.wait, 5)
    task.cancel()
    release.set()
    try:
        await task
    except asyncio.CancelledError:
        pass
    assert s.store.receipt(SAVE_ID, "account")["result"] is not None
    assert s.client.post(s.save_url, json=SAVE_USER).status_code == 200
    assert len(s.audio_node.list_user_audio_voices("user")) == 1


@pytest.mark.parametrize("catalog_id", ["design", "qwen", "seed"])
def test_selected_model_is_persisted_and_replay_survives_catalog_removal(
    production_api, catalog_id
):
    s = production_api
    expected = s.models[catalog_id]
    listing = s.client.get(s.url.removesuffix("/candidates") + "/models")
    assert listing.status_code == 200
    assert listing.json()["data"]["models"] == list(s.models.values())
    body = {
        **CREATE,
        "catalog_id": catalog_id,
        "config_digest": expected["config_digest"],
    }
    first = s.client.post(s.url, json=body)
    assert first.status_code == 202
    assert first.json()["data"]["model"] == expected
    assert s.store.get(REQUEST_ID)["model"] == expected
    assert s.calls[0]["payload"]["billing"]["catalog_id"] == catalog_id
    assert s.calls[0]["payload"]["billing"]["voice_design_config"] == expected
    s.models.clear()
    assert s.client.get(s.url + "/" + REQUEST_ID).json()["data"]["model"] == expected
    assert s.client.post(s.url, json=body).json() == first.json()
    assert len(s.calls) == 1
    assert (
        s.client.post(s.url, json={**body, "catalog_id": "another"}).status_code == 409
    )
    assert (
        s.client.post(s.url, json={**body, "config_digest": "0" * 64}).status_code
        == 409
    )


@pytest.mark.parametrize("production_api", ["real_service"], indirect=True)
@pytest.mark.parametrize("model", ["seed-audio-1.0", "seed-audio-1.5"])
def test_ce_official_voice_design_only_presets_seed(production_api, monkeypatch, tmp_path, model):
    from novelvideo import config
    from novelvideo.audio import voice_design_service as service
    from novelvideo.model_gateway_settings import get_official_media_model_catalog
    from novelvideo.ports.registry import PortNotRegistered

    def missing_catalog(name):
        raise PortNotRegistered(name)

    monkeypatch.setattr(service, "get_port", missing_catalog)
    monkeypatch.setattr(config, "STATE_DIR", tmp_path)
    monkeypatch.setenv("ST_EDITION", "ce")
    monkeypatch.delenv("VOICE_DESIGN_TEST_REPLAY", raising=False)

    s = production_api
    listing = s.client.get(s.url.removesuffix("/candidates") + "/models")
    assert listing.status_code == 200
    catalog = {entry["id"]: entry for entry in get_official_media_model_catalog("audio")}
    assert catalog["seed-audio-1.5"]["request"]["endpoint"] == "audio/tasks"
    choices = listing.json()["data"]["models"]
    assert [item["model"] for item in choices] == ["seed-audio-1.0", "seed-audio-1.5"]
    selected = next(item for item in choices if item["model"] == model)
    assert catalog[selected["catalog_id"]]["request"]["endpoint"] == "audio/speech"
    assert selected["mode"] == "prompted_speech"
    assert selected["target_model"] is None

    candidate = s.client.post(
        s.url,
        json={
            **CREATE,
            "catalog_id": selected["catalog_id"],
            "config_digest": selected["config_digest"],
        },
    )
    assert candidate.status_code == 202
    assert candidate.json()["data"]["model"] == selected
    billing_config = s.calls[0]["payload"]["billing"]["voice_design_config"]
    assert billing_config["model"] == model
    assert billing_config.get("target_model") is None
    assert billing_config["config_digest"] == selected["config_digest"]


def test_create_requires_selected_catalog_and_current_digest(production_api):
    s = production_api
    for field in ("catalog_id", "config_digest"):
        assert (
            s.client.post(
                s.url,
                json={key: value for key, value in CREATE.items() if key != field},
            ).status_code
            == 422
        )
    assert (
        s.client.post(s.url, json={**CREATE, "catalog_id": "hidden"}).status_code == 503
    )
    assert (
        s.client.post(s.url, json={**CREATE, "config_digest": "0" * 64}).status_code
        == 503
    )
    assert s.store.get(REQUEST_ID) is None
    assert s.calls == []


def test_model_snapshot_contract_has_no_target_for_prompted_speech():
    from pydantic import TypeAdapter

    schema = TypeAdapter(contract().ModelSnapshot)
    resource = {
        "catalog_id": "qwen",
        "label": "Qwen",
        "model": "qwen-voice-design",
        "mode": "resource",
        "target_model": {"catalog_id": "tts", "model": "qwen3-tts-vd-2026-01-26"},
        "config_digest": "a" * 64,
        "execution_mode": "gateway",
    }
    assert schema.validate_python(resource).mode == "resource"
    with pytest.raises(ValidationError):
        schema.validate_python({**resource, "target_model": None})
    prompted = {**resource, "mode": "prompted_speech", "target_model": None}
    assert schema.validate_python(prompted).target_model is None
    with pytest.raises(ValidationError):
        schema.validate_python({**prompted, "target_model": resource["target_model"]})
