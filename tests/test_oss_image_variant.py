"""OSS image processing for downscaled /static variants."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from novelvideo import config
from novelvideo.utils import oss_client


class _Result:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body


class _Head:
    def __init__(self, body: bytes) -> None:
        self.etag = hashlib.md5(body).hexdigest().upper()
        self.content_length = len(body)
        self._server_crc = None


class _Bucket:
    """One OSS object whose content may lag behind the local file."""

    def __init__(self, body: bytes) -> None:
        self.body = body
        self.error: Exception | None = None
        self.heads = 0
        self.calls: list[tuple[str, str, dict]] = []

    def head_object(self, key):
        self.heads += 1
        return _Head(self.body)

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
    return path


@pytest.fixture
def bucket(monkeypatch, tmp_path, source):
    fake = _Bucket(source.read_bytes())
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
    etag = _etag(source)
    assert etag == hashlib.md5(source.read_bytes()).hexdigest().upper()

    assert oss_client.fetch_static_image_variant(source, etag, 640) == b"webp"
    assert bucket.calls == [
        (
            "output/u/p/a.png",
            "image/auto-orient,1/resize,l_640,m_lfit/format,webp/quality,q_80",
            {"If-Match": f'"{etag}"'},
        )
    ]


def test_an_equal_size_stale_object_is_never_used(bucket, source):
    """ossfs write-back lag after an in-place overwrite of the same size."""

    source.write_bytes(b"B" * 1024)  # local is new, OSS still holds the A bytes
    assert _etag(source) is None

    bucket.body = source.read_bytes()  # write-back lands
    assert _etag(source) == hashlib.md5(b"B" * 1024).hexdigest().upper()


def test_a_confirmed_version_is_not_checked_again(bucket, source):
    first = _etag(source)
    assert _etag(source) == first
    assert bucket.heads == 1


@pytest.mark.parametrize("flag", ["STATIC_VIA_OSS", "OSS_IMAGE_PROCESS"])
def test_either_switch_off_falls_back(bucket, source, monkeypatch, flag):
    monkeypatch.setattr(config, flag, False)
    assert _etag(source) is None
    assert bucket.heads == 0


def test_a_source_over_the_processing_limit_is_not_sent(bucket, source):
    assert _etag(source, size=20 * 1024 * 1024 + 1) is None
    assert bucket.heads == 0


def test_an_oss_error_falls_back_without_raising(bucket, source):
    bucket.error = RuntimeError("PreconditionFailed")
    assert oss_client.fetch_static_image_variant(source, "X", 640) is None


def test_storage_mode_follows_configuration_not_the_client(monkeypatch):
    monkeypatch.setattr(oss_client, "get_bucket", lambda: None)
    monkeypatch.setattr(config, "STATIC_VIA_OSS", True)
    assert oss_client.static_oss_configured() is True
    monkeypatch.setattr(config, "STATIC_VIA_OSS", False)
    assert oss_client.static_oss_configured() is False
