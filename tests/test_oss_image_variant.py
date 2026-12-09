"""OSS image processing for downscaled /static variants."""

from __future__ import annotations

from pathlib import Path

import pytest

from novelvideo import config
from novelvideo.utils import oss_client


class _Result:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body


class _Bucket:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[tuple[str, str]] = []

    def get_object(self, key, process=None):
        self.calls.append((key, process))
        if self.error is not None:
            raise self.error
        return _Result(b"webp")


@pytest.fixture
def bucket(monkeypatch, tmp_path):
    fake = _Bucket()
    monkeypatch.setattr(config, "STATIC_VIA_OSS", True)
    monkeypatch.setattr(config, "OSS_IMAGE_PROCESS", True)
    monkeypatch.setattr(config, "OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(config, "OSS_OBJECT_PREFIX", "output")
    monkeypatch.setattr(oss_client, "get_bucket", lambda: fake)
    monkeypatch.setattr(oss_client, "_static_object_ready", lambda *_args: True)
    return fake


def _fetch(tmp_path: Path, size: int = 1024):
    return oss_client.fetch_static_image_variant(
        tmp_path / "u" / "p" / "a.png", 7, size, 640
    )


def test_fetches_a_resized_webp_of_the_static_object(bucket, tmp_path):
    assert _fetch(tmp_path) == b"webp"
    assert bucket.calls == [
        (
            "output/u/p/a.png",
            "image/auto-orient,1/resize,l_640,m_lfit/format,webp/quality,q_80",
        )
    ]


@pytest.mark.parametrize("flag", ["STATIC_VIA_OSS", "OSS_IMAGE_PROCESS"])
def test_either_switch_off_falls_back(bucket, tmp_path, monkeypatch, flag):
    monkeypatch.setattr(config, flag, False)
    assert _fetch(tmp_path) is None
    assert bucket.calls == []


def test_a_source_over_the_processing_limit_is_not_sent(bucket, tmp_path):
    assert _fetch(tmp_path, size=20 * 1024 * 1024 + 1) is None
    assert bucket.calls == []


def test_an_object_not_yet_written_back_falls_back(bucket, tmp_path, monkeypatch):
    monkeypatch.setattr(oss_client, "_static_object_ready", lambda *_args: False)
    assert _fetch(tmp_path) is None
    assert bucket.calls == []


def test_an_oss_error_falls_back_without_raising(bucket, tmp_path):
    bucket.error = RuntimeError("ImageTooLarge")
    assert _fetch(tmp_path) is None


def test_static_via_oss_needs_a_bucket(monkeypatch):
    monkeypatch.setattr(config, "STATIC_VIA_OSS", True)
    monkeypatch.setattr(oss_client, "get_bucket", lambda: None)
    assert oss_client.static_via_oss_enabled() is False
