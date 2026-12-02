from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from tests.support.video_receipts import receipt_file, receipt_ref

pytestmark = pytest.mark.m09


def test_ce_does_not_expose_archive_delivery_port(monkeypatch) -> None:
    import novelvideo.ports as ports

    monkeypatch.setattr(ports.runtime_env, "edition", lambda: "ce")

    def forbidden(_name: str):
        raise AssertionError("CE must not resolve the EE archive delivery port")

    monkeypatch.setattr(ports, "get_port", forbidden)

    assert ports.get_video_result_delivery() is None


def test_ee_resolves_archive_delivery_port(monkeypatch) -> None:
    import novelvideo.ports as ports

    delivery = object()
    monkeypatch.setattr(ports.runtime_env, "edition", lambda: "ee")
    monkeypatch.setattr(
        ports,
        "get_port",
        lambda name: delivery if name == "video_result_delivery" else None,
    )

    assert ports.get_video_result_delivery() is delivery


class _ArchiveDelivery:
    def __init__(self) -> None:
        self.calls = 0

    async def deliver(self, *, source, output_path: str):
        from novelvideo.ports.video_delivery import VideoDeliveryReceipt

        self.calls += 1
        Path(output_path).write_bytes(b"archived-video")
        return VideoDeliveryReceipt(
            method="download",
            size=len(b"archived-video"),
            sha256=hashlib.sha256(b"archived-video").hexdigest(),
        )


def _archive_payload(status: str, *, retryable: bool) -> dict:
    payload = {"status": status, "retryable": retryable}
    if status == "success":
        payload.update(
            {
                "asset_id": 17,
                "storage_provider": "aliyun_oss",
                "bucket": "gateway-archive",
                "object_key": "newapi/results/task/video.mp4",
                "url": "https://archive.example/video.mp4?signature=fresh",
                "content_type": "video/mp4",
                "size": len(b"archived-video"),
                "sha256": hashlib.sha256(b"archived-video").hexdigest(),
            }
        )
    return payload


@pytest.mark.asyncio
async def test_newapi_waits_for_archive_then_delivers_without_resubmitting(
    monkeypatch, tmp_path: Path
) -> None:
    from novelvideo.generators import video_generator as module
    from novelvideo.generators.video_generator import (
        NewApiVideoGenerator,
        VideoGenStatus,
    )

    generator = NewApiVideoGenerator(
        api_key="test-key", endpoint="https://gateway.example/v1", model="video-model"
    )
    delivery = _ArchiveDelivery()
    calls = {"submit": 0, "poll": 0, "confirm": 0, "refund": 0}

    async def submit(*_args, **_kwargs):
        calls["submit"] += 1
        return {"id": "task-1"}

    async def poll(*_args, **_kwargs):
        calls["poll"] += 1
        archive = _archive_payload(
            "pending" if calls["poll"] == 1 else "success",
            retryable=calls["poll"] == 1,
        )
        return {
            "code": "success",
            "data": {
                "status": "success",
                "task_id": "task-1",
                "result_url": "https://upstream.example/video.mp4",
                "archive": archive,
            },
        }

    async def reserve(*_args, **_kwargs):
        return "reservation-1"

    async def confirm(*_args, **_kwargs):
        calls["confirm"] += 1

    async def refund(*_args, **_kwargs):
        calls["refund"] += 1

    async def forbidden(*_args, **_kwargs):
        raise AssertionError("archived result must not use the legacy downloader")

    monkeypatch.setattr(generator, "_post_json", submit)
    monkeypatch.setattr(generator, "_get_json", poll)
    monkeypatch.setattr(generator, "_download_video", forbidden)
    monkeypatch.setattr(module, "get_video_result_delivery", lambda: delivery)
    monkeypatch.setattr(module, "_reserve_video_model_call", reserve)
    monkeypatch.setattr(module, "_confirm_video_model_call", confirm)
    monkeypatch.setattr(module, "_refund_video_model_call", refund)

    output = tmp_path / "video.mp4"
    result = await generator.generate(
        image_path=None,
        prompt="test",
        output_path=str(output),
        poll_interval=0,
        max_polls=2,
    )

    assert result.status is VideoGenStatus.DONE
    assert result.video_url == "https://archive.example/video.mp4?signature=fresh"
    assert output.read_bytes() == b"archived-video"
    assert calls == {"submit": 1, "poll": 2, "confirm": 1, "refund": 0}
    assert delivery.calls == 1


@pytest.mark.asyncio
async def test_newapi_archive_timeout_confirms_generation_and_never_refunds(
    monkeypatch, tmp_path: Path
) -> None:
    from novelvideo.generators import video_generator as module
    from novelvideo.generators.video_generator import (
        NewApiVideoGenerator,
        VideoGenStatus,
    )

    generator = NewApiVideoGenerator(
        api_key="test-key", endpoint="https://gateway.example/v1", model="video-model"
    )
    settlements = {"confirm": 0, "refund": 0}

    async def reserve(*_args, **_kwargs):
        return "reservation-1"

    async def confirm(*_args, **_kwargs):
        settlements["confirm"] += 1

    async def refund(*_args, **_kwargs):
        settlements["refund"] += 1

    async def submit(*_args, **_kwargs):
        return {"id": "task-1"}

    async def poll(*_args, **_kwargs):
        return {
            "status": "success",
            "archive": _archive_payload("pending", retryable=True),
        }

    monkeypatch.setattr(generator, "_post_json", submit)
    monkeypatch.setattr(generator, "_get_json", poll)
    monkeypatch.setattr(module, "get_video_result_delivery", lambda: _ArchiveDelivery())
    monkeypatch.setattr(module, "_reserve_video_model_call", reserve)
    monkeypatch.setattr(module, "_confirm_video_model_call", confirm)
    monkeypatch.setattr(module, "_refund_video_model_call", refund)

    result = await generator.generate(
        image_path=None,
        prompt="test",
        output_path=str(tmp_path / "video.mp4"),
        poll_interval=0,
        max_polls=1,
    )

    assert result.status is VideoGenStatus.FAILED
    assert result.error == "VIDEO_ARCHIVE_PENDING"
    assert settlements == {"confirm": 1, "refund": 0}


@pytest.mark.asyncio
async def test_newapi_delivery_retry_repolls_archive_without_regenerating(
    monkeypatch, tmp_path: Path
) -> None:
    from novelvideo.generators import video_generator as module
    from novelvideo.generators.video_generator import (
        NewApiVideoGenerator,
        VideoGenStatus,
    )
    from novelvideo.ports.video_delivery import VideoDeliveryError, VideoDeliveryReceipt

    generator = NewApiVideoGenerator(
        api_key="test-key", endpoint="https://gateway.example/v1", model="video-model"
    )
    calls = {"submit": 0, "poll": 0, "delivery": 0, "confirm": 0, "refund": 0}

    class RetryDelivery:
        async def deliver(self, *, source, output_path: str):
            calls["delivery"] += 1
            if calls["delivery"] == 1:
                raise VideoDeliveryError(
                    "VIDEO_PROJECT_OSS_COPY_FAILED", retryable=True
                )
            Path(output_path).write_bytes(b"archived-video")
            return VideoDeliveryReceipt(
                method="oss_copy",
                size=len(b"archived-video"),
                sha256=hashlib.sha256(b"archived-video").hexdigest(),
            )

    async def submit(*_args, **_kwargs):
        calls["submit"] += 1
        return {"id": "task-1"}

    async def poll(*_args, **_kwargs):
        calls["poll"] += 1
        archive = _archive_payload("success", retryable=False)
        archive["url"] = f"https://archive.example/video.mp4?attempt={calls['poll']}"
        return {"status": "success", "archive": archive}

    async def reserve(*_args, **_kwargs):
        return "reservation-1"

    async def confirm(*_args, **_kwargs):
        calls["confirm"] += 1

    async def refund(*_args, **_kwargs):
        calls["refund"] += 1

    monkeypatch.setattr(generator, "_post_json", submit)
    monkeypatch.setattr(generator, "_get_json", poll)
    monkeypatch.setattr(module, "get_video_result_delivery", lambda: RetryDelivery())
    monkeypatch.setattr(module, "_reserve_video_model_call", reserve)
    monkeypatch.setattr(module, "_confirm_video_model_call", confirm)
    monkeypatch.setattr(module, "_refund_video_model_call", refund)

    result = await generator.generate(
        image_path=None,
        prompt="test",
        output_path=str(tmp_path / "video.mp4"),
        poll_interval=0,
        max_polls=2,
    )

    assert result.status is VideoGenStatus.DONE
    assert result.video_url.endswith("attempt=2")
    assert calls == {"submit": 1, "poll": 2, "delivery": 2, "confirm": 1, "refund": 0}


@pytest.mark.asyncio
async def test_newapi_terminal_archive_failure_does_not_deliver_or_refund(
    monkeypatch, tmp_path: Path
) -> None:
    from novelvideo.generators import video_generator as module
    from novelvideo.generators.video_generator import (
        NewApiVideoGenerator,
        VideoGenStatus,
    )

    generator = NewApiVideoGenerator(
        api_key="test-key", endpoint="https://gateway.example/v1", model="video-model"
    )
    calls = {"confirm": 0, "refund": 0}

    async def reserve(*_args, **_kwargs):
        return "reservation-1"

    async def confirm(*_args, **_kwargs):
        calls["confirm"] += 1

    async def refund(*_args, **_kwargs):
        calls["refund"] += 1

    async def submit(*_args, **_kwargs):
        return {"id": "task-1"}

    async def poll(*_args, **_kwargs):
        return {
            "status": "success",
            "archive": _archive_payload("failed", retryable=False),
        }

    async def forbidden(*_args, **_kwargs):
        raise AssertionError("terminal archive failure cannot enter delivery")

    monkeypatch.setattr(generator, "_post_json", submit)
    monkeypatch.setattr(generator, "_get_json", poll)
    monkeypatch.setattr(generator, "_download_video", forbidden)
    monkeypatch.setattr(module, "get_video_result_delivery", lambda: _ArchiveDelivery())
    monkeypatch.setattr(module, "_reserve_video_model_call", reserve)
    monkeypatch.setattr(module, "_confirm_video_model_call", confirm)
    monkeypatch.setattr(module, "_refund_video_model_call", refund)

    result = await generator.generate(
        image_path=None,
        prompt="test",
        output_path=str(tmp_path / "video.mp4"),
        poll_interval=0,
        max_polls=1,
    )

    assert result.status is VideoGenStatus.FAILED
    assert result.error == "VIDEO_ARCHIVE_FAILED"
    assert result.task_id == "task-1"
    assert calls == {"confirm": 1, "refund": 0}


@pytest.mark.asyncio
async def test_newapi_without_copy_port_keeps_legacy_url_delivery(
    monkeypatch, tmp_path: Path
) -> None:
    from novelvideo.generators import video_generator as module
    from novelvideo.generators.video_generator import (
        NewApiVideoGenerator,
        VideoGenStatus,
    )
    from novelvideo.ports.video_delivery import VideoDeliveryReceipt

    generator = NewApiVideoGenerator(
        api_key="test-key", endpoint="https://gateway.example/v1", model="video-model"
    )
    calls = {"submit": 0, "poll": 0, "download": 0, "confirm": 0, "refund": 0}
    submitted_payload: dict = {}

    async def submit(_url, payload, **_kwargs):
        calls["submit"] += 1
        submitted_payload.update(payload)
        return {"id": "task-legacy"}

    async def poll(*_args, **_kwargs):
        calls["poll"] += 1
        return {
            "status": "success",
            "task_id": "task-legacy",
            "url": "https://upstream.example/video.mp4",
        }

    async def download(url: str, output_path: str):
        calls["download"] += 1
        assert url == "https://upstream.example/video.mp4"
        payload = b"legacy-video"
        Path(output_path).write_bytes(payload)
        return VideoDeliveryReceipt(
            method="download",
            size=len(payload),
            sha256=hashlib.sha256(payload).hexdigest(),
        )

    async def reserve(*_args, **_kwargs):
        return "reservation-legacy"

    async def confirm(*_args, **_kwargs):
        calls["confirm"] += 1

    async def refund(*_args, **_kwargs):
        calls["refund"] += 1

    monkeypatch.setattr(generator, "_post_json", submit)
    monkeypatch.setattr(generator, "_get_json", poll)
    monkeypatch.setattr(generator, "_download_video", download)
    monkeypatch.setattr(module, "get_video_result_delivery", lambda: None)
    monkeypatch.setattr(module, "_reserve_video_model_call", reserve)
    monkeypatch.setattr(module, "_confirm_video_model_call", confirm)
    monkeypatch.setattr(module, "_refund_video_model_call", refund)

    output = tmp_path / "video.mp4"
    result = await generator.generate(
        image_path=None,
        prompt="test",
        output_path=str(output),
        poll_interval=0,
        max_polls=1,
    )

    assert result.status is VideoGenStatus.DONE
    assert output.read_bytes() == b"legacy-video"
    assert submitted_payload["response_format"] == "url"
    assert calls == {"submit": 1, "poll": 1, "download": 1, "confirm": 1, "refund": 0}


@pytest.mark.asyncio
async def test_newapi_copy_enabled_requires_archive(
    monkeypatch, tmp_path: Path
) -> None:
    from novelvideo.generators import video_generator as module
    from novelvideo.generators.video_generator import (
        NewApiVideoGenerator,
        VideoGenStatus,
    )

    generator = NewApiVideoGenerator(
        api_key="test-key", endpoint="https://gateway.example/v1", model="video-model"
    )
    calls = {"confirm": 0, "refund": 0}

    async def submit(*_args, **_kwargs):
        return {"id": "task-without-archive"}

    async def poll(*_args, **_kwargs):
        return {
            "status": "success",
            "task_id": "task-without-archive",
            "result_url": "https://upstream.example/video.mp4",
        }

    async def forbidden_download(*_args, **_kwargs):
        raise AssertionError("copy-enabled EE must not download without archive")

    async def reserve(*_args, **_kwargs):
        return "reservation-1"

    async def confirm(*_args, **_kwargs):
        calls["confirm"] += 1

    async def refund(*_args, **_kwargs):
        calls["refund"] += 1

    monkeypatch.setattr(generator, "_post_json", submit)
    monkeypatch.setattr(generator, "_get_json", poll)
    monkeypatch.setattr(generator, "_download_video", forbidden_download)
    monkeypatch.setattr(module, "get_video_result_delivery", lambda: _ArchiveDelivery())
    monkeypatch.setattr(module, "_reserve_video_model_call", reserve)
    monkeypatch.setattr(module, "_confirm_video_model_call", confirm)
    monkeypatch.setattr(module, "_refund_video_model_call", refund)

    result = await generator.generate(
        image_path=None,
        prompt="test",
        output_path=str(tmp_path / "video.mp4"),
        poll_interval=0,
        max_polls=1,
    )

    assert result.status is VideoGenStatus.FAILED
    assert result.error == "VIDEO_ARCHIVE_MISSING"
    assert calls == {"confirm": 1, "refund": 0}


@pytest.mark.asyncio
async def test_ce_ignores_advertised_archive_and_downloads_result_url(
    monkeypatch, tmp_path: Path
) -> None:
    from novelvideo.generators import video_generator as module
    from novelvideo.generators.video_generator import (
        NewApiVideoGenerator,
        VideoGenStatus,
    )
    from novelvideo.ports.video_delivery import VideoDeliveryReceipt

    generator = NewApiVideoGenerator(
        api_key="test-key", endpoint="https://gateway.example/v1", model="video-model"
    )
    calls = {"poll": 0, "download": 0}

    async def submit(*_args, **_kwargs):
        return {"id": "task-ce"}

    async def poll(*_args, **_kwargs):
        calls["poll"] += 1
        return {
            "status": "success",
            "task_id": "task-ce",
            "result_url": "https://gateway.example/result.mp4",
            "archive": _archive_payload("pending", retryable=True),
        }

    async def download(url: str, output_path: str):
        calls["download"] += 1
        assert url == "https://gateway.example/result.mp4"
        payload = b"ce-result-url"
        Path(output_path).write_bytes(payload)
        return VideoDeliveryReceipt(
            method="download",
            size=len(payload),
            sha256=hashlib.sha256(payload).hexdigest(),
        )

    async def reserve(*_args, **_kwargs):
        return "reservation-ce"

    async def confirm(*_args, **_kwargs):
        return None

    monkeypatch.setattr(generator, "_post_json", submit)
    monkeypatch.setattr(generator, "_get_json", poll)
    monkeypatch.setattr(generator, "_download_video", download)
    monkeypatch.setattr(module, "get_video_result_delivery", lambda: None)
    monkeypatch.setattr(module, "_reserve_video_model_call", reserve)
    monkeypatch.setattr(module, "_confirm_video_model_call", confirm)

    output = tmp_path / "video.mp4"
    result = await generator.generate(
        image_path=None,
        prompt="test",
        output_path=str(output),
        poll_interval=0,
        max_polls=1,
    )

    assert result.status is VideoGenStatus.DONE
    assert result.video_url == "https://gateway.example/result.mp4"
    assert output.read_bytes() == b"ce-result-url"
    assert calls == {"poll": 1, "download": 1}


class _Content:
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    async def iter_chunked(self, _size: int):
        for chunk in self._chunks:
            yield chunk


class _Response:
    status = 200

    def __init__(self, chunks: list[bytes]) -> None:
        self.content = _Content(chunks)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None


class _Session:
    def __init__(self, chunks: list[bytes], **_kwargs) -> None:
        self._chunks = chunks

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    def get(self, _url: str):
        return _Response(self._chunks)


@pytest.mark.asyncio
async def test_result_url_download_is_streamed_verified_and_atomic(
    monkeypatch, tmp_path: Path
) -> None:
    from novelvideo.utils import media_download

    from novelvideo.generators import video_generator

    monkeypatch.setattr(video_generator, "_STATUS_MAX_BYTES", 8)
    chunks = [b"first-", b"second-", b"third"]
    payload = b"".join(chunks)
    monkeypatch.setattr(
        media_download.aiohttp,
        "ClientSession",
        lambda **kwargs: _Session(chunks, **kwargs),
    )
    output = tmp_path / "video.mp4"

    receipt = await media_download.download_to_path(
        "https://archive.example/video.mp4",
        str(output),
        expected_size=len(payload),
        expected_sha256=hashlib.sha256(payload).hexdigest(),
    )

    assert receipt.method == "download"
    assert receipt.size == len(payload)
    assert output.read_bytes() == payload
    assert [path for path in tmp_path.iterdir() if path.name.endswith(".part")] == []


@pytest.mark.asyncio
async def test_result_url_download_keeps_existing_file_on_integrity_failure(
    monkeypatch, tmp_path: Path
) -> None:
    from novelvideo.ports.video_delivery import VideoDeliveryError
    from novelvideo.utils import media_download

    monkeypatch.setattr(
        media_download.aiohttp,
        "ClientSession",
        lambda **kwargs: _Session([b"new"], **kwargs),
    )
    output = tmp_path / "video.mp4"
    output.write_bytes(b"old")

    with pytest.raises(VideoDeliveryError, match="VIDEO_ARCHIVE_SHA256_MISMATCH"):
        await media_download.download_to_path(
            "https://archive.example/video.mp4",
            str(output),
            expected_sha256=hashlib.sha256(b"different").hexdigest(),
        )

    assert output.read_bytes() == b"old"
    assert [path for path in tmp_path.iterdir() if path.name.endswith(".part")] == []


@pytest.mark.asyncio
async def test_result_url_download_rejects_malformed_data_url(
    tmp_path: Path,
) -> None:
    from novelvideo.ports.video_delivery import VideoDeliveryError
    from novelvideo.utils.media_download import download_to_path

    output = tmp_path / "video.mp4"
    with pytest.raises(VideoDeliveryError) as captured:
        await download_to_path("data:video/mp4,not-base64", str(output))

    assert captured.value.code == "VIDEO_DATA_URL_INVALID"
    assert captured.value.retryable is False
    assert not output.exists()
    assert [path for path in tmp_path.iterdir() if path.name.endswith(".part")] == []


@pytest.mark.asyncio
async def test_newapi_replacement_resumes_the_accepted_freezone_job(monkeypatch, tmp_path):
    import asyncio
    from unittest.mock import AsyncMock

    from novelvideo.generators import video_generator as module

    first = module.NewApiVideoGenerator(
        api_key="test-key", endpoint="https://gateway.example/v1", model="video-model"
    )
    replacement = module.NewApiVideoGenerator(
        api_key="test-key", endpoint="https://gateway.example/v1", model="video-model"
    )
    submit = AsyncMock(return_value={"id": "provider-task"})
    for generator in (first, replacement):
        monkeypatch.setattr(generator, "_post_json", submit)
    monkeypatch.setattr(first, "_get_json", AsyncMock(side_effect=asyncio.CancelledError))
    poll = AsyncMock(return_value={
        "data": {"status": "success", "archive": _archive_payload("success", retryable=False)}
    })
    monkeypatch.setattr(replacement, "_get_json", poll)
    monkeypatch.setattr(module, "get_video_result_delivery", _ArchiveDelivery)
    reserve = AsyncMock(return_value="original-reservation")
    confirm = AsyncMock()
    monkeypatch.setattr(module, "_reserve_video_model_call", reserve)
    monkeypatch.setattr(module, "_confirm_video_model_call", confirm)

    output = tmp_path / "video.mp4"
    kwargs = dict(image_path=None, prompt="Red cup", output_path=str(output),
                  accepted_job_receipt=receipt_ref(tmp_path, "accepted"),
                  poll_interval=0, max_polls=1)
    with pytest.raises(module.VideoSubmissionUnknown, match="accepted_poll_incomplete"):
        await first.generate(**kwargs)

    result = await replacement.generate(**kwargs)

    assert result.status is module.VideoGenStatus.DONE
    assert output.read_bytes() == b"archived-video"
    submit.assert_awaited_once()
    poll.assert_awaited_once_with("https://gateway.example/v1/video/generations/provider-task")
    reserve.assert_awaited_once()
    confirm.assert_awaited_once()
    assert confirm.await_args.kwargs["reservation_id"] == "original-reservation"


async def _accept_freezone_job_then_lose_the_worker(monkeypatch, module, receipt, output):
    """Submit one job, write its receipt, and die while polling."""
    import asyncio
    from unittest.mock import AsyncMock

    first = module.NewApiVideoGenerator(
        api_key="test-key", endpoint="https://gateway.example/v1", model="video-model"
    )
    monkeypatch.setattr(first, "_post_json", AsyncMock(return_value={"id": "provider-task"}))
    monkeypatch.setattr(first, "_get_json", AsyncMock(side_effect=asyncio.CancelledError))
    monkeypatch.setattr(
        module, "_reserve_video_model_call", AsyncMock(return_value="original-reservation")
    )
    with pytest.raises(module.VideoSubmissionUnknown, match="accepted_poll_incomplete"):
        await first.generate(image_path=None, prompt="Red cup", output_path=str(output),
                             accepted_job_receipt=receipt, poll_interval=0, max_polls=1)
    assert receipt_file(receipt).exists()


async def _redeliver_freezone_job(monkeypatch, module, receipt, output, *, api_key):
    from unittest.mock import AsyncMock

    replacement = module.NewApiVideoGenerator(
        api_key=api_key, endpoint="https://gateway.example/v1", model="video-model"
    )
    submit = AsyncMock(return_value={"id": "second-provider-task"})
    poll = AsyncMock(return_value={"data": {"status": "success"}})
    reserve = AsyncMock(return_value="second-reservation")
    refund = AsyncMock()
    monkeypatch.setattr(replacement, "_post_json", submit)
    monkeypatch.setattr(replacement, "_get_json", poll)
    monkeypatch.setattr(module, "_reserve_video_model_call", reserve)
    monkeypatch.setattr(module, "_refund_video_model_call", refund)
    with pytest.raises(module.VideoSubmissionUnknown) as pending:
        await replacement.generate(
            image_path=None,
            prompt="Red cup",
            output_path=str(output),
            accepted_job_receipt=receipt,
            poll_interval=0,
            max_polls=1,
        )
    submit.assert_not_awaited()
    poll.assert_not_awaited()
    reserve.assert_not_awaited()
    refund.assert_not_awaited()
    assert receipt_file(receipt).exists()
    assert not output.exists()
    return pending.value


@pytest.mark.asyncio
async def test_newapi_redelivery_preserves_credits_when_receipt_route_changed(
    monkeypatch, tmp_path
):
    from novelvideo.generators import video_generator as module

    receipt = receipt_ref(tmp_path, "accepted")
    output = tmp_path / "video.mp4"
    await _accept_freezone_job_then_lose_the_worker(monkeypatch, module, receipt, output)

    pending = await _redeliver_freezone_job(
        monkeypatch, module, receipt, output, api_key="another-account-key"
    )
    assert pending.reason == "route_changed"
    assert pending.reservation_id == ""


@pytest.mark.parametrize(
    ("corrupt", "released"),
    [
        pytest.param(lambda data: "{not json", [], id="invalid-json"),
        pytest.param(lambda data: "[]", [], id="not-an-object"),
        pytest.param(lambda data: {"route": data["route"]}, [], id="only-route"),
        pytest.param(
            lambda data: {k: v for k, v in data.items() if k != "task_id"},
            ["original-reservation"],
            id="missing-task-id",
        ),
        pytest.param(
            lambda data: {**data, "task_id": ""}, ["original-reservation"], id="empty-task-id"
        ),
        pytest.param(
            lambda data: {k: v for k, v in data.items() if k != "route"},
            ["original-reservation"],
            id="missing-route",
        ),
        pytest.param(
            lambda data: {k: v for k, v in data.items() if k != "reservation_id"},
            [],
            id="missing-reservation",
        ),
    ],
)
@pytest.mark.asyncio
async def test_newapi_redelivery_preserves_evidence_when_receipt_is_corrupt(
    monkeypatch, tmp_path, corrupt, released
):
    import json

    from novelvideo.generators import video_generator as module

    receipt = receipt_ref(tmp_path, "accepted")
    output = tmp_path / "video.mp4"
    await _accept_freezone_job_then_lose_the_worker(monkeypatch, module, receipt, output)
    content = corrupt(json.loads(receipt_file(receipt).read_text()))
    receipt_file(receipt).write_text(content if isinstance(content, str) else json.dumps(content))

    pending = await _redeliver_freezone_job(
        monkeypatch, module, receipt, output, api_key="test-key"
    )
    assert pending.reason in {"unreadable_receipt", "invalid_receipt", "route_changed"}
    assert pending.reservation_id == (
        released[0] if released and pending.reason != "route_changed" else ""
    )


@pytest.mark.asyncio
async def test_freezone_video_lost_response_stops_duplicate_submit_and_preserves_credit(
    monkeypatch, tmp_path
):
    from unittest.mock import AsyncMock
    from novelvideo.generators import video_generator as module

    generator = module.NewApiVideoGenerator(
        api_key="test", endpoint="https://gateway.invalid/v1", model="video-model"
    )
    submit = AsyncMock(side_effect=TimeoutError("response lost"))
    reserve = AsyncMock(return_value="reservation")
    refund = AsyncMock()
    monkeypatch.setattr(generator, "_post_json", submit)
    monkeypatch.setattr(module, "_reserve_video_model_call", reserve)
    monkeypatch.setattr(module, "_refund_video_model_call", refund)
    kwargs = dict(
        image_path=None,
        prompt="cup",
        output_path=str(tmp_path / "cup.mp4"),
        accepted_job_receipt=receipt_ref(tmp_path, "job"),
    )
    for _ in range(2):
        with pytest.raises(RuntimeError, match="VIDEO_SUBMISSION_UNKNOWN"):
            await generator.generate(**kwargs)
    submit.assert_awaited_once()
    reserve.assert_awaited_once()
    refund.assert_not_awaited()
