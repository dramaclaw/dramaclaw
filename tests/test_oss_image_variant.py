"""OSS image processing for downscaled /static variants."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from novelvideo import config
from novelvideo.utils import oss_client

_LOCAL_MTIME = 1_800_000_000.25


class _Result:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body


class _Head:
    def __init__(self, etag: str, size: int, last_modified: float) -> None:
        self.etag = f'"{etag}"'
        self.content_length = size
        self.last_modified = last_modified


class _Bucket:
    """One OSS object whose upload may lag behind the local file."""

    def __init__(self, size: int) -> None:
        self.head = _Head("E1", size, int(_LOCAL_MTIME) + 1)
        self.error: Exception | None = None
        self.heads = 0
        self.calls: list[tuple[str, str, dict]] = []

    def head_object(self, key):
        self.heads += 1
        return self.head

    def get_object(self, key, process=None, headers=None):
        self.calls.append((key, process, dict(headers or {})))
        if self.error is not None:
            raise self.error
        return _Result(b"webp")


@pytest.fixture
def source(tmp_path) -> Path:
    path = tmp_path / "u" / "p" / "a.png"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"A" * 1024)
    os.utime(path, (_LOCAL_MTIME, _LOCAL_MTIME))
    return path


@pytest.fixture
def bucket(monkeypatch, tmp_path, source):
    fake = _Bucket(source.stat().st_size)
    monkeypatch.setattr(config, "STATIC_VIA_OSS", True)
    monkeypatch.setattr(config, "OSS_IMAGE_PROCESS", True)
    monkeypatch.setattr(config, "OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(config, "OSS_OBJECT_PREFIX", "output")
    monkeypatch.setattr(oss_client, "get_bucket", lambda: fake)
    oss_client._reset_for_tests()
    yield fake
    oss_client._reset_for_tests()


def _etag(path: Path, size: int | None = None):
    stat = path.stat()
    return oss_client.static_image_source_etag(
        path, stat.st_mtime_ns, stat.st_size if size is None else size
    )


def test_renders_a_webp_pinned_to_the_checked_object(bucket, source):
    assert _etag(source) == "E1"

    assert oss_client.fetch_static_image_variant(source, "E1", 640) == b"webp"
    assert bucket.calls == [
        (
            "output/u/p/a.png",
            "image/auto-orient,1/resize,l_640,m_lfit/format,webp/quality,q_80",
            {"If-Match": '"E1"'},
        )
    ]


def test_the_source_is_never_read_on_the_request_path(bucket, source, monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("source read on the request path")

    monkeypatch.setattr(oss_client, "_local_crc64", forbidden)
    monkeypatch.setattr(oss_client, "_local_md5", forbidden)
    assert _etag(source) == "E1"


def test_an_equal_size_stale_object_is_never_used(bucket, source):
    """ossfs write-back lag after an in-place overwrite of the same size."""

    bucket.head = _Head("OLD", 1024, int(_LOCAL_MTIME) - 1)
    assert _etag(source) is None

    bucket.head = _Head("NEW", 1024, int(_LOCAL_MTIME) + 1)  # write-back lands
    assert _etag(source) == "NEW"


def test_an_upload_in_the_same_second_counts_as_current(bucket, source):
    bucket.head = _Head("E2", 1024, int(_LOCAL_MTIME))
    assert _etag(source) == "E2"


def test_a_size_mismatch_is_not_current(bucket, source):
    bucket.head = _Head("E3", 999, int(_LOCAL_MTIME) + 5)
    assert _etag(source) is None


def test_a_confirmed_version_is_not_checked_again(bucket, source):
    assert _etag(source) == _etag(source)
    assert bucket.heads == 1


@pytest.mark.parametrize("flag", ["STATIC_VIA_OSS", "OSS_IMAGE_PROCESS"])
def test_either_switch_off_falls_back(bucket, source, monkeypatch, flag):
    monkeypatch.setattr(config, flag, False)
    assert _etag(source) is None
    assert bucket.heads == 0


def test_a_source_over_the_processing_limit_is_not_sent(bucket, source):
    assert _etag(source, size=20 * 1024 * 1024 + 1) is None
    assert bucket.heads == 0


def test_a_processing_failure_is_remembered(bucket, source, monkeypatch):
    bucket.error = RuntimeError("ImageProcessNotEnabled")
    now = [1000.0]
    monkeypatch.setattr(oss_client, "_monotonic", lambda: now[0])

    assert oss_client.fetch_static_image_variant(source, "E1", 640) is None
    assert oss_client.fetch_static_image_variant(source, "E1", 640) is None
    assert len(bucket.calls) == 1

    # Another size, or a new source version, is tried on its own.
    oss_client.fetch_static_image_variant(source, "E1", 320)
    oss_client.fetch_static_image_variant(source, "E2", 640)
    assert len(bucket.calls) == 3

    bucket.error = None
    now[0] += oss_client._VARIANT_FAILURE_RETRY_SECONDS
    assert oss_client.fetch_static_image_variant(source, "E1", 640) == b"webp"


def test_storage_mode_follows_configuration_not_the_client(monkeypatch):
    monkeypatch.setattr(oss_client, "get_bucket", lambda: None)
    monkeypatch.setattr(config, "STATIC_VIA_OSS", True)
    assert oss_client.static_oss_configured() is True
    monkeypatch.setattr(config, "STATIC_VIA_OSS", False)
    assert oss_client.static_oss_configured() is False
