from pathlib import Path

import pytest
from fastapi import HTTPException
from types import SimpleNamespace

from novelvideo.api.routes import freezone as routes


def test_project_media_rejects_other_project(tmp_path):
    with pytest.raises(HTTPException):
        routes._image_output_source(
            tmp_path,
            SimpleNamespace(project_id="mine"),
            "admin",
            "mine",
            "/static/projects/other/image.png",
        )


def test_project_media_rejects_traversal(tmp_path):
    with pytest.raises(HTTPException):
        routes._image_output_source(
            tmp_path,
            SimpleNamespace(project_id="mine"),
            "admin",
            "mine",
            "/static/projects/mine/../../secret.png",
        )


def test_dedicated_animation_schema():
    from novelvideo.api.schemas import (
        FreezoneImageAnimateRequest,
        FreezoneVideoGenRequest,
    )

    assert FreezoneImageAnimateRequest(image_url="/image", model="LingShan-G26-Fast").canvas_id == ""
    assert "image_animate_gif" not in FreezoneVideoGenRequest.model_fields


@pytest.mark.asyncio
async def test_gif_missing_source(tmp_path):
    from novelvideo.freezone.image_outputs import transcode_gif

    with pytest.raises(ValueError):
        await transcode_gif(tmp_path / "missing.mp4", tmp_path / "result.gif")


@pytest.fixture
def derived_project(monkeypatch, tmp_path):
    ctx = SimpleNamespace(project_id="mine", requester_user_id="admin", output_dir=tmp_path)

    async def project(*args, **kwargs):
        return ctx, "admin", "mine", tmp_path, str(tmp_path)

    monkeypatch.setattr(routes, "_resolve_freezone_project", project)
    return ctx


@pytest.mark.parametrize("kind", ["svg", "gif"])
@pytest.mark.parametrize("selection", [
    {}, {"model": ""}, {"model": "  "}, {"catalog_id": "LingShan-G26-Fast"},
])
async def test_derived_image_requires_explicit_model_before_enqueue(
    kind, selection, monkeypatch, derived_project,
):
    import json
    from PIL import Image
    from novelvideo.api.schemas import FreezoneImageAnimateRequest, FreezoneImageVectorizeRequest
    from novelvideo.model_gateway_settings import get_bundled_media_model_catalog

    Image.new("RGB", (288, 512)).save(derived_project.output_dir / "image.png")

    async def catalog(*args, **kwargs):
        return get_bundled_media_model_catalog("image")

    monkeypatch.setattr(routes, "_scoped_media_model_catalog", catalog)
    monkeypatch.setattr(
        routes, "_enqueue_claimed_workflow_media", lambda **kw: pytest.fail("unquoted job queued")
    )
    request = FreezoneImageVectorizeRequest if kind == "svg" else FreezoneImageAnimateRequest
    route = routes.freezone_image_vectorize if kind == "svg" else routes.freezone_image_animate
    body = request(
        image_url="/static/projects/mine/image.png", canvas_id="canvas", node_id="result", **selection,
    )
    with pytest.raises(HTTPException) as exc:
        await route("mine", body, {})
    assert exc.value.status_code == 409
    detail = json.loads(exc.value.detail)
    assert detail["message_code"] == "canvas.derivedMedia.refreshQuote"
    assert "刷新" in detail["message"] and "报价" in detail["message"]


async def test_existing_video_gif_retry_needs_no_model_or_image_billing(monkeypatch, derived_project):
    from novelvideo.api.schemas import FreezoneImageAnimateGifRequest

    source = derived_project.output_dir / "video.mp4"
    source.touch()

    async def enqueue(**kwargs):
        return kwargs

    monkeypatch.setattr(routes, "_enqueue_freezone_background_job", enqueue)
    body = FreezoneImageAnimateGifRequest(video_url="/static/projects/mine/video.mp4")
    job = await routes.freezone_image_animate_gif("mine", body, {})
    assert job["task_type"] == "freezone_image_animate_gif"
    assert job["queue_kind"] == "ffmpeg"
    assert job["payload"]["video_path"] == str(source)
    assert "billing" not in job["payload"]


@pytest.mark.parametrize("kind", ["svg", "gif"])
@pytest.mark.parametrize("phone", [False, True], ids=["small", "large-phone"])
@pytest.mark.parametrize("model", ["LingShan-G26-Fast", "LingShan-G26-Pro"])
async def test_derived_image_uses_newapi_image_job(monkeypatch, derived_project, kind, phone, model):
    import base64
    import io

    import httpx
    from PIL import ExifTags, Image
    from novelvideo import config
    from novelvideo.api.schemas import FreezoneImageAnimateRequest, FreezoneImageVectorizeRequest
    from novelvideo.model_gateway_settings import get_bundled_media_model_catalog
    from novelvideo.storage import media_relay
    from novelvideo.task_backend.runners import freezone

    source = derived_project.output_dir / ("phone.jpg" if phone else "image.png")
    if phone:
        exif = Image.Exif()
        exif[ExifTags.Base.Orientation] = 6
        Image.new("RGB", (2048, 1152), "orange").save(
            source, format="MPO", save_all=True, exif=exif,
            append_images=[Image.new("RGB", (256, 144), "blue")],
        )
    else:
        Image.new("RGB", (288, 512), "orange").save(source)
    original = source.read_bytes()

    async def catalog(media_type, *, requester_user_id):
        assert (media_type, requester_user_id) == ("image", "admin")
        entries = get_bundled_media_model_catalog("image")
        for entry in entries:
            if entry["apiModel"] == "LingShan-G26-Pro":
                entry.update(id="pro-id", catalogId="pro-id", catalog_id="pro-id")
        return entries

    async def enqueue(**kwargs):
        return kwargs

    monkeypatch.setattr(routes, "_scoped_media_model_catalog", catalog)
    monkeypatch.setattr(routes, "_enqueue_claimed_workflow_media", enqueue)
    request = FreezoneImageVectorizeRequest if kind == "svg" else FreezoneImageAnimateRequest
    route = routes.freezone_image_vectorize if kind == "svg" else routes.freezone_image_animate
    selection = {"model": model}
    if model.endswith("Pro"):
        selection["catalog_id"] = "pro-id"
    job = await route(
        "mine",
        request(
            image_url=f"/static/projects/mine/{source.name}", canvas_id="canvas",
            node_id="result", **selection,
        ),
        {},
    )
    assert job["task_type"] == "freezone_gen"
    payload = job["payload"]
    assert payload["reference_paths"] == [str(source)]
    assert payload["node_id"] == "result"
    assert payload["canvas_id"] == "canvas"
    assert payload["model_params"] == {"output_format": kind}
    assert payload["billing"]["pricing_kind"] == "image"
    assert payload["billing"]["pricing_model"] == model
    assert payload["model_id"] == selection.get("catalog_id", model)
    assert payload["billing"]["pricing_quantity"] == 1
    assert payload["billing"]["pricing_params"] == {"size": "1K", "quality": "low"}

    posted = []
    result = b'<svg xmlns="http://www.w3.org/2000/svg"><path d="M0 0L10 10"/></svg>'
    if kind == "gif":
        data = io.BytesIO()
        Image.new("RGB", (16, 16), "red").save(
            data,
            format="GIF",
            save_all=True,
            loop=0,
            append_images=[Image.new("RGB", (16, 16), "blue")],
            duration=200,
        )
        result = data.getvalue()

    def handle(request):
        import json

        assert request.url.path == "/v1/images/edits"
        posted.append(json.loads(request.content))
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(result).decode()}]})

    uploads = []

    def upload(data, **kwargs):
        uploads.append(data)
        return "https://media.example/ref.jpg"

    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(handle), **kw)
    )
    monkeypatch.setenv("NEWAPI_IMAGE_EDIT_REFERENCE_FORMAT", "images")
    monkeypatch.setattr(media_relay, "get_media_relay", lambda: SimpleNamespace(upload_bytes=upload))
    monkeypatch.setattr(
        config,
        "get_effective_newapi_gateway_config",
        lambda: SimpleNamespace(
            api_key="test",
            base_url="https://example.test/v1",
        ),
    )
    monkeypatch.setattr(freezone, "_update", lambda *args, **kw: None)
    monkeypatch.setattr(freezone, "_append_node_history", lambda **kw: None)
    monkeypatch.setattr(
        "novelvideo.api.deps.make_static_url_for_context",
        lambda ctx, rel, **kw: "/static/projects/mine/" + rel,
    )
    completed = await freezone._run_freezone_gen_async(job, derived_project)
    assert source.read_bytes() == original
    assert len(uploads) == 1
    with Image.open(io.BytesIO(uploads[0])) as reference:
        assert reference.format == "JPEG"
        expected = (621, 1104) if kind == "gif" else (1152, 2048)
        assert reference.size == (expected if phone else (288, 512))
    assert len(posted) == 1
    wire = posted[0]
    assert wire["image"] == ["https://media.example/ref.jpg"]
    assert wire["model"] == model
    assert wire["quality"] == "low"
    assert wire["output_format"] == kind
    assert wire["metadata"] == {"ratio": "9:16", "resolution": "1k"}
    assert (wire["width"], wire["height"]) == (624, 1104)
    assert set(wire) == {
        "model", "prompt", "n", "image", "metadata", "width", "height",
        "quality", "output_format", "response_format",
    }
    assert wire["n"] == 1
    assert completed["output_url"].endswith("." + kind)
    assert Path(completed["output_path"]).read_bytes() == result
    monkeypatch.setattr(
        routes,
        "get_task_manager",
        lambda: SimpleNamespace(get_task_for_project=lambda *a, **kw: None),
    )
    monkeypatch.setattr(
        routes, "make_static_url_for_context", lambda ctx, rel, **kw: "/static/projects/mine/" + rel
    )
    recovered = await routes.freezone_job_result("mine", "freezone_gen", job["job_id"], {})
    assert recovered["data"]["url"] == completed["output_url"]


@pytest.mark.parametrize(
    "kind, content",
    [
        ("gif", b"not a gif"),
        ("svg", b"not an svg"),
        (
            "svg",
            b'<?xml version="1.0" encoding="UTF-7"?><svg xmlns="http://www.w3.org/2000/svg"><path/></svg>',
        ),
        (
            "svg",
            b'<?xml-stylesheet href="https://example.com"?><svg xmlns="http://www.w3.org/2000/svg"><path/></svg>',
        ),
        ("svg", b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><rect/></svg>'),
        ("svg", b'<svg xmlns="http://www.w3.org/2000/svg"><script/></svg>'),
        (
            "svg",
            b'<svg xmlns="http://www.w3.org/2000/svg"><image href="https://example.com"/></svg>',
        ),
        (
            "svg",
            b'<svg xmlns="http://www.w3.org/2000/svg"><path fill="url(https://example.com)"/></svg>',
        ),
    ],
)
def test_invalid_derived_output_is_rejected(kind, content):
    from novelvideo.freezone.image_outputs import validate_derived_output

    with pytest.raises(ValueError):
        validate_derived_output(kind, content)


def test_local_conversion_queue_placement():
    from novelvideo.task_backend.runners import freezone  # noqa: F401 -- registers conversion runners
    from novelvideo.task_backend.registry import (
        project_task_lane,
        project_task_requires_home_node,
    )

    for task in ("freezone_image_animate_gif", "freezone_image_vectorize"):
        assert project_task_lane(task) == "ffmpeg"
        assert project_task_requires_home_node(task) is (task == "freezone_image_vectorize")


@pytest.mark.asyncio
async def test_real_ffmpeg_gif(tmp_path):
    import shutil
    import subprocess
    from novelvideo.freezone.image_outputs import transcode_gif
    from PIL import Image

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg unavailable")
    source = tmp_path / "source.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=red:s=64x64:d=0.4",
            "-y",
            str(source),
        ],
        check=True,
    )
    output = await transcode_gif(source, tmp_path / "result.gif")
    with Image.open(output) as image:
        assert image.format == "GIF"
        assert image.width == 480


@pytest.mark.asyncio
async def test_conversion_timeout_kills_process_and_cleans_output(tmp_path):
    import sys
    from novelvideo.freezone.image_outputs import _convert
    import asyncio

    output = tmp_path / "partial.gif"
    temporary = tmp_path / "partial.partial.gif"
    temporary.write_bytes(b"partial")
    with pytest.raises(asyncio.TimeoutError):
        await _convert(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            output,
            timeout=0.05,
            max_bytes=100,
        )
    assert not output.exists()
    assert not temporary.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("queue_fails", [False, True])
async def test_video_completion_schedules_gif_without_losing_paid_video(
    monkeypatch, tmp_path, queue_fails, caplog
):
    from novelvideo.task_backend.runners import video
    from novelvideo.freezone import jobs
    from novelvideo.task_backend import client

    ctx = SimpleNamespace(output_dir=tmp_path, state_dir=tmp_path / "state", project_id="mine")
    source = tmp_path / "video.mp4"
    source.write_bytes(b"video")

    async def generate(**kwargs):
        return source

    captured = {}

    async def enqueue(ctx, **kwargs):
        captured.update(kwargs)
        if queue_fails:
            raise RuntimeError("broker unavailable")
        return SimpleNamespace(queue="node.local.ffmpeg")

    monkeypatch.setattr(jobs, "run_freezone_video_gen", generate)
    monkeypatch.setattr(client, "enqueue_project_task", enqueue)
    monkeypatch.setattr(
        video,
        "get_task_manager",
        lambda: SimpleNamespace(update_progress_for_project=lambda *a, **kw: None),
    )
    monkeypatch.setattr(video, "_append_freezone_video_node_history", lambda **kw: None)
    monkeypatch.setattr(
        "novelvideo.api.deps.make_static_url_for_context",
        lambda ctx, rel, **kw: "/static/projects/mine/" + rel,
    )
    result = await video._run_freezone_video_gen_async(
        {"payload": {"job_id": "job", "image_animate_gif": True}}, ctx
    )
    assert result["output_url"].endswith("video.mp4")
    assert captured["queue_kind"] == "ffmpeg"
    assert captured["task_type"] == "freezone_image_animate_gif"
    if queue_fails:
        assert result["gif_enqueue_error"]
        assert "automatic GIF dispatch failed" in caplog.text
        assert "video_job=job" in caplog.text
        assert "project=mine" in caplog.text
    else:
        assert result["gif_job_id"] == "job-gif"


@pytest.mark.asyncio
async def test_real_vectorize(tmp_path, monkeypatch):
    import os
    import shutil
    from PIL import Image
    from novelvideo.freezone.image_outputs import vectorize_image

    monkeypatch.setenv(
        "PATH", os.environ["PATH"] + ":" + str(Path.home() / ".cargo/bin")
    )
    if not shutil.which("vtracer"):
        pytest.skip("vtracer unavailable")
    source = tmp_path / "source.png"
    Image.new("RGB", (32, 32), "red").save(source)
    output = await vectorize_image(source, tmp_path / "result.svg")
    assert "<svg" in output.read_text()


@pytest.mark.asyncio
async def test_job_result_preserves_gif_child_reference(tmp_path, monkeypatch):
    ctx = SimpleNamespace(project_id="mine")

    async def project(*a, **kw):
        return ctx, "admin", "mine", tmp_path, str(tmp_path)

    out = tmp_path / "freezone/_outputs/freezone_video_gen/job.mp4"
    out.parent.mkdir(parents=True)
    out.write_bytes(b"video")
    task = SimpleNamespace(
        status="completed",
        result={
            "gif_job_id": "job-gif",
            "gif_task_type": "freezone_image_animate_gif",
            "gif_task_key": "child-key",
        },
    )
    monkeypatch.setattr(routes, "_resolve_freezone_project", project)
    monkeypatch.setattr(
        routes,
        "get_task_manager",
        lambda: SimpleNamespace(get_task_for_project=lambda *a, **kw: task),
    )
    monkeypatch.setattr(
        routes,
        "make_static_url_for_context",
        lambda ctx, rel, **kw: "/static/projects/mine/" + rel,
    )
    result = await routes.freezone_job_result("mine", "freezone_video_gen", "job", {})
    assert result["data"]["gif_job_id"] == "job-gif"
    assert result["data"]["gif_task_key"] == "child-key"


@pytest.mark.asyncio
async def test_gif_rejects_playlist_input(tmp_path):
    import shutil
    from novelvideo.freezone.image_outputs import transcode_gif

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg unavailable")
    playlist = tmp_path / "source.m3u8"
    playlist.write_text(
        "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\n/another-project/private.ts\n#EXT-X-ENDLIST\n"
    )
    output = tmp_path / "result.gif"
    with pytest.raises(RuntimeError):
        await transcode_gif(playlist, output)
    assert not output.exists()


@pytest.mark.parametrize("kind", ["svg", "gif"])
@pytest.mark.parametrize("visible", [True, False])
async def test_derived_image_requires_visible_g26_and_format(kind, visible, tmp_path, monkeypatch):
    from novelvideo.api.schemas import FreezoneImageAnimateRequest
    from PIL import Image

    Image.new("RGB", (64, 64), "orange").save(tmp_path / "image.png")
    ctx = SimpleNamespace(project_id="mine", requester_user_id="user")

    async def project(*args, **kwargs):
        assert kwargs["required_role"] == "editor"
        return ctx, "admin", "mine", tmp_path, str(tmp_path)

    async def catalog(media_type, *, requester_user_id):
        assert requester_user_id == "user"
        if not visible:
            return [{"apiModel": "LingShan-G2", "providerId": "newapi"}]
        from novelvideo.model_gateway_settings import get_bundled_media_model_catalog

        entry = next(
            m for m in get_bundled_media_model_catalog("image")
            if m["apiModel"] == "LingShan-G26-Fast"
        )
        entry["request"]["parameters"] = [{
            "key": "output_format", "requestPath": "output_format", "control": "select",
            "options": ["gif" if kind == "svg" else "svg"],
        }]
        public = routes._public_media_model_catalog([entry])[0]
        assert public["derivedOutputFormats"] == ["gif" if kind == "svg" else "svg"]
        return [entry]

    monkeypatch.setattr(routes, "_resolve_freezone_project", project)
    monkeypatch.setattr(routes, "_scoped_media_model_catalog", catalog)
    monkeypatch.setattr(
        routes, "_enqueue_claimed_workflow_media", lambda **kw: pytest.fail("queued")
    )
    with pytest.raises(HTTPException) as exc:
        await routes._generate_derived_image(
            "mine",
            FreezoneImageAnimateRequest(
                image_url="/static/projects/mine/image.png", model="LingShan-G26-Fast",
            ),
            {},
            kind,
        )
    assert exc.value.status_code == 409


@pytest.mark.parametrize("catalog_id", ["LingShan-G26-Fast", "unavailable"])
async def test_pro_does_not_fall_back_to_fast(catalog_id, tmp_path, monkeypatch):
    from PIL import Image
    from novelvideo.api.schemas import FreezoneImageAnimateRequest
    from novelvideo.model_gateway_settings import get_bundled_media_model_catalog

    Image.new("RGB", (64, 64), "orange").save(tmp_path / "image.png")

    async def project(*args, **kwargs):
        ctx = SimpleNamespace(project_id="mine", requester_user_id="user")
        return ctx, "admin", "mine", tmp_path, str(tmp_path)

    async def catalog(*args, **kwargs):
        return get_bundled_media_model_catalog("image")

    monkeypatch.setattr(routes, "_resolve_freezone_project", project)
    monkeypatch.setattr(routes, "_scoped_media_model_catalog", catalog)
    monkeypatch.setattr(
        routes, "_enqueue_claimed_workflow_media", lambda **kw: pytest.fail("queued")
    )
    body = FreezoneImageAnimateRequest(
        image_url="/static/projects/mine/image.png", model="LingShan-G26-Pro", catalog_id=catalog_id,
    )
    with pytest.raises(HTTPException) as exc:
        await routes.freezone_image_animate("mine", body, {})
    assert exc.value.status_code in (400, 409)


def test_single_frame_gif_cannot_replace_a_result(tmp_path):
    from PIL import Image
    from novelvideo.freezone.image_outputs import write_derived_output

    file = tmp_path / "image.gif"
    Image.new("RGB", (8, 8), "red").save(file)
    invalid = file.read_bytes()
    file.unlink()
    with pytest.raises(ValueError):
        write_derived_output(file, "gif", invalid)
    assert not list(tmp_path.iterdir())


def test_gif_frame_and_sheet_fit_gateway_and_provider_limits():
    from novelvideo.freezone.image_outputs import DERIVED_IMAGE_DIMENSIONS
    from novelvideo.model_gateway_settings import get_bundled_media_model_catalog

    model = next(
        m for m in get_bundled_media_model_catalog("image") if m["apiModel"] == "LingShan-G26-Fast"
    )
    assert set(model["ratioOptions"]) == DERIVED_IMAGE_DIMENSIONS.keys()
    for ratio, (width, height) in DERIVED_IMAGE_DIMENSIONS.items():
        w, h = map(int, ratio.split(":"))
        assert width / height == pytest.approx(w / h, rel=0.01)
        assert width % 16 == height % 16 == 0
        assert 655360 <= width * height <= 8294400 / 9
        assert 3 * max(width, height) <= 3840


async def test_ordinary_image_requests_cannot_select_native_outputs(monkeypatch):
    from novelvideo.model_gateway_settings import get_bundled_media_model_catalog

    async def catalog(media_type, *, requester_user_id):
        models = get_bundled_media_model_catalog(media_type)
        entry = next(m for m in models if m["apiModel"] == "LingShan-G26-Fast")
        entry["request"]["parameters"][0]["default"] = "gif"
        return [entry]

    monkeypatch.setattr(routes, "_scoped_media_model_catalog", catalog)
    schema, params, entry = await routes._resolve_catalog_request(
        "image", "LingShan-G26-Fast", {"output_format": "svg"},
        mode="image_to_image", requester_user_id="user",
    )
    assert "output_format" not in params
    assert schema["parameters"][0].get("default") is None
    assert entry["request"]["parameters"][0]["default"] == "gif"
    public = routes._public_media_model_catalog([entry])[0]
    assert public["request"]["parameters"] == []
    assert public["derivedOutputFormats"] == ["svg", "gif"]
    assert entry["request"]["parameters"][0]["requestPath"] == "output_format"


@pytest.mark.parametrize("orientation", [1, 6, 8])
def test_g26_accepts_phone_jpeg_and_uses_relay_orientation(tmp_path, orientation):
    from io import BytesIO
    from PIL import ExifTags, Image
    from novelvideo.freezone.reference_validation import validate_reference_media
    from novelvideo.freezone.video_node import supported_image_aspect_ratio
    from novelvideo.model_gateway_settings import get_bundled_media_model_catalog
    from novelvideo.storage.media_relay import IMAGE_TRANSFORM_AI_REFERENCE_JPEG, transform_image_bytes

    source = tmp_path / "phone.jpg"
    exif = Image.Exif()
    exif[ExifTags.Base.Orientation] = orientation
    Image.new("RGB", (400, 300), "orange").save(
        source, format="MPO", save_all=True, exif=exif,
        append_images=[Image.new("RGB", (200, 150), "blue")],
    )
    model = next(
        m for m in get_bundled_media_model_catalog("image") if m["apiModel"] == "LingShan-G26-Fast"
    )
    reference, _ = transform_image_bytes(
        source.read_bytes(), ext="jpg", image_transform=IMAGE_TRANSFORM_AI_REFERENCE_JPEG
    )
    with Image.open(BytesIO(reference)) as relayed:
        assert relayed.format == "JPEG"
        assert relayed.size == ((400, 300) if orientation == 1 else (300, 400))
    ratio = supported_image_aspect_ratio(str(source), model["ratioOptions"])
    assert ratio == ("4:3" if orientation == 1 else "3:4")
    assert validate_reference_media([{"type": "image", "path": str(source)}], model, tmp_path) == []
