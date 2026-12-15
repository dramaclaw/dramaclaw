"""OSS presign helpers used by Seedance2 human-review media uploads.

The bucket is initialized lazily. Missing credentials or missing ``oss2`` SDK
return ``None`` so local development can continue without OSS.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Optional

logger = logging.getLogger("novelvideo.oss_client")

_bucket_lock = threading.Lock()
_bucket_state: dict = {"bucket": None, "tried": False}

_presign_cache: dict[tuple[str, int], tuple[str, float]] = {}
_presign_cache_lock = threading.Lock()

_static_ready_cache: set[tuple[str, int]] = set()
_static_ready_cache_lock = threading.Lock()

_SAFETY_WINDOW_S = 60.0


def _monotonic() -> float:
    return time.monotonic()


def _read_creds() -> tuple[Optional[str], Optional[str], Optional[str], Optional[str]]:
    from novelvideo import config

    endpoint = getattr(config, "OSS_PUBLIC_ENDPOINT", None) or getattr(config, "OSS_ENDPOINT", None)
    return (
        endpoint,
        getattr(config, "OSS_BUCKET", None),
        getattr(config, "OSS_ACCESS_KEY_ID", None),
        getattr(config, "OSS_ACCESS_KEY_SECRET", None),
    )


def get_bucket():
    """Return a lazy ``oss2.Bucket`` singleton, or ``None`` if OSS is unavailable."""

    if _bucket_state["bucket"] is not None:
        return _bucket_state["bucket"]
    if _bucket_state["tried"]:
        return _bucket_state["bucket"]

    with _bucket_lock:
        if _bucket_state["tried"]:
            return _bucket_state["bucket"]
        _bucket_state["tried"] = True

        endpoint, bucket_name, access_key_id, access_key_secret = _read_creds()
        if not (endpoint and bucket_name and access_key_id and access_key_secret):
            logger.info("OSS creds incomplete; presign disabled")
            return None
        try:
            import oss2

            auth = oss2.Auth(access_key_id, access_key_secret)
            bucket = oss2.Bucket(auth, endpoint, bucket_name)
            _bucket_state["bucket"] = bucket
            logger.info("OSS bucket ready: endpoint=%s bucket=%s", endpoint, bucket_name)
            return bucket
        except Exception as exc:
            logger.warning("OSS init failed (%s); presign disabled", exc)
            return None


def local_path_to_key(local_path: str | Path) -> Optional[str]:
    """Map an ``OUTPUT_DIR`` local path to an OSS object key."""

    from novelvideo import config

    try:
        path = Path(local_path).resolve()
        root = Path(config.OUTPUT_DIR).resolve()
        rel = path.relative_to(root)
    except Exception:
        return None
    rel_key = "/".join(rel.parts)
    prefix = str(getattr(config, "OSS_OBJECT_PREFIX", "") or "").strip("/")
    return f"{prefix}/{rel_key}" if prefix else rel_key


def presign_get(key: str, expires: int) -> Optional[str]:
    bucket = get_bucket()
    if bucket is None:
        return None
    try:
        return bucket.sign_url("GET", key, expires, slash_safe=True)
    except Exception as exc:
        logger.warning("presign failed key=%s: %s", key, exc)
        return None


def presign_get_cached(key: str, mtime_ns: int, expires: int) -> Optional[str]:
    now = _monotonic()
    cache_key = (key, int(mtime_ns))
    reuse_window = max(0.0, float(expires) - _SAFETY_WINDOW_S)

    with _presign_cache_lock:
        entry = _presign_cache.get(cache_key)
        if entry is not None:
            url, signed_at = entry
            if now - signed_at < reuse_window:
                return url
            _presign_cache.pop(cache_key, None)

    url = presign_get(key, expires)
    if url is None:
        return None
    with _presign_cache_lock:
        _presign_cache[cache_key] = (url, now)
    return url


def object_exists(key: str) -> bool:
    bucket = get_bucket()
    if bucket is None:
        return False
    try:
        return bool(bucket.object_exists(key))
    except Exception as exc:
        logger.warning("OSS object_exists failed key=%s: %s", key, exc)
        return False


def maybe_presign_existing_output(
    local_path: str | Path,
    *,
    expires: int | None = None,
) -> Optional[str]:
    """Presign an ``OUTPUT_DIR`` file only if the OSS object already exists."""

    from novelvideo import config

    key = local_path_to_key(local_path)
    if key is None:
        return None
    if not object_exists(key):
        return None
    expire_seconds = int(expires or getattr(config, "OSS_PRESIGN_EXPIRES", 900))
    return presign_get(key, expire_seconds)


def upload_output_object(local_path: str | Path, key: str) -> bool:
    """Upload a local OUTPUT_DIR file to OSS using the provided object key."""

    bucket = get_bucket()
    if bucket is None:
        return False
    try:
        bucket.put_object_from_file(key, str(local_path))
        return True
    except Exception as exc:
        logger.warning("OSS upload failed key=%s local_path=%s: %s", key, local_path, exc)
        return False


def presign_or_upload_output(
    local_path: str | Path,
    *,
    expires: int | None = None,
) -> Optional[str]:
    """Presign an OUTPUT_DIR file, uploading it first if the object is missing."""

    from novelvideo import config

    key = local_path_to_key(local_path)
    if key is None:
        return None
    if not object_exists(key) and not upload_output_object(local_path, key):
        return None
    expire_seconds = int(expires or getattr(config, "OSS_PRESIGN_EXPIRES", 900))
    return presign_get(key, expire_seconds)


def _head_content_length(head_result) -> int | None:
    value = getattr(head_result, "content_length", None)
    if value is None:
        headers = getattr(head_result, "headers", {}) or {}
        value = headers.get("Content-Length") or headers.get("content-length")
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _head_last_modified_ts(head_result) -> float | None:
    value = getattr(head_result, "last_modified", None)
    if value is None:
        headers = getattr(head_result, "headers", {}) or {}
        value = headers.get("Last-Modified") or headers.get("last-modified")
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return parsedate_to_datetime(str(value)).timestamp()
    except Exception:
        return None


_HASH_CHUNK_BYTES = 1024 * 1024


def _head_crc64(head_result) -> int | None:
    """OSS 整个对象的 CRC64-ECMA（`x-oss-hash-crc64ecma`），分片上传的对象也有。"""
    value = getattr(head_result, "_server_crc", None)
    if value is None:
        headers = getattr(head_result, "headers", {}) or {}
        value = headers.get("x-oss-hash-crc64ecma") or headers.get("X-Oss-Hash-Crc64ecma")
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _head_plain_md5(head_result) -> str | None:
    """ETag 只有单次 PutObject 产生的对象才等于内容 MD5；分片上传的带 `-`，不能当内容用。"""
    value = getattr(head_result, "etag", None)
    if value is None:
        headers = getattr(head_result, "headers", {}) or {}
        value = headers.get("ETag") or headers.get("etag")
    if not value:
        return None
    etag = str(value).strip().strip('"').upper()
    if len(etag) != 32 or "-" in etag:
        return None
    return etag


def _local_crc64(local_path: str | Path) -> int | None:
    try:
        from oss2.utils import Crc64
    except Exception:  # noqa: BLE001 - 没有 SDK 就算不出来，交给调用方回退
        return None
    crc = Crc64()
    with open(local_path, "rb") as fh:
        for chunk in iter(lambda: fh.read(_HASH_CHUNK_BYTES), b""):
            crc.update(chunk)
    return int(crc.crc)


def _local_md5(local_path: str | Path) -> str:
    digest = hashlib.md5(usedforsecurity=False)
    with open(local_path, "rb") as fh:
        for chunk in iter(lambda: fh.read(_HASH_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def object_matches_local(key: str, local_path: str | Path) -> bool:
    """远端对象的内容是否就是本地文件的当前版本。

    ossfs 写回有延迟：本地文件刚被原地覆盖时，OSS 上可能还是旧版本，大小一样、
    Last-Modified 也可能只差一两秒，时间戳判不准。这里直接比内容：优先 OSS 全量
    CRC64（分片上传也有），其次单次上传对象的 ETag（即 MD5）。拿不到 head、大小不
    等、两种校验和都没有或对不上，一律按「不确定」返回 False，由调用方回退。
    本地文件要读一遍算校验和；回退拷贝是读一遍再写一遍，仍然省一半。
    """
    bucket = get_bucket()
    if bucket is None:
        return False
    head_object = getattr(bucket, "head_object", None)
    if not callable(head_object):
        return False
    try:
        local_stat = Path(local_path).stat()
        head = head_object(key)
    except Exception as exc:
        logger.debug("OSS head_object failed key=%s: %s", key, exc)
        return False
    remote_size = _head_content_length(head)
    if remote_size is None or remote_size != int(local_stat.st_size):
        return False
    try:
        remote_crc = _head_crc64(head)
        if remote_crc is not None:
            local_crc = _local_crc64(local_path)
            return local_crc is not None and local_crc == remote_crc
        remote_md5 = _head_plain_md5(head)
        if remote_md5 is not None:
            return _local_md5(local_path) == remote_md5
    except OSError as exc:
        logger.debug("cannot checksum %s for OSS comparison: %s", local_path, exc)
        return False
    return False


def _static_object_ready(local_path: str | Path, key: str, version_key: int) -> bool:
    from novelvideo import config

    if not getattr(config, "OSS_STATIC_REQUIRE_READY", True):
        return True

    cache_key = (key, int(version_key))
    with _static_ready_cache_lock:
        if cache_key in _static_ready_cache:
            return True

    bucket = get_bucket()
    if bucket is None:
        return False
    head_object = getattr(bucket, "head_object", None)
    if not callable(head_object):
        return True

    try:
        local_stat = Path(local_path).stat()
    except OSError:
        return False

    attempts = max(1, int(getattr(config, "OSS_STATIC_READY_PROBE_ATTEMPTS", 3)))
    probe_delay = max(0.0, float(getattr(config, "OSS_STATIC_READY_PROBE_DELAY_SECONDS", 0.15)))

    for attempt in range(attempts):
        try:
            head = head_object(key)
        except Exception:
            head = None

        if head is not None:
            remote_size = _head_content_length(head)
            remote_mtime = _head_last_modified_ts(head)
            size_ready = remote_size is None or remote_size == int(local_stat.st_size)
            mtime_ready = remote_mtime is None or remote_mtime + 2.0 >= float(local_stat.st_mtime)
            if size_ready and mtime_ready:
                with _static_ready_cache_lock:
                    _static_ready_cache.add(cache_key)
                return True

        if attempt < attempts - 1 and probe_delay > 0:
            time.sleep(probe_delay)

    return False


def maybe_presign_static(local_path: str | Path, version_key: int) -> Optional[str]:
    from novelvideo import config

    if not getattr(config, "STATIC_VIA_OSS", False):
        return None
    key = local_path_to_key(local_path)
    if key is None:
        return None
    if not _static_object_ready(local_path, key, int(version_key)):
        return None
    return presign_get_cached(
        key,
        int(version_key),
        int(getattr(config, "OSS_STATIC_PRESIGN_EXPIRES", 3600)),
    )


def static_oss_configured() -> bool:
    """Whether project static media is stored in and delivered from OSS.

    Decided by configuration, not by whether the client came up: a deployment
    configured for OSS keeps its media on an ossfs mount, so a failed client
    must not push it onto local image decoding.
    """

    from novelvideo import config

    return bool(getattr(config, "STATIC_VIA_OSS", False))


# OSS image processing rejects sources above 20MB; skip the round-trip for those.
_IMAGE_PROCESS_MAX_SOURCE_BYTES = 20 * 1024 * 1024
_IMAGE_PROCESS_WEBP_QUALITY = 80

# (key, mtime_ns, size) -> ETag of the OSS object confirmed to hold that local
# version. Only positive results are kept; an unready object is re-checked.
_variant_source_cache: dict[tuple[str, int, int], str] = {}
_variant_source_cache_lock = threading.Lock()
_VARIANT_SOURCE_CACHE_MAX = 4096

# (key, source ETag, max_edge) -> monotonic time after which to try OSS again.
_variant_failures: dict[tuple[str, str, int], float] = {}
_variant_failure_lock = threading.Lock()
_VARIANT_FAILURE_RETRY_SECONDS = 300.0


def image_variant_process(max_edge: int) -> str:
    """The x-oss-process rule for a WebP copy whose longest edge is ``max_edge``.

    ``auto-orient`` matches what the browser shows for EXIF-rotated photos, and
    ``m_lfit`` never upscales a source that is already smaller.
    """

    return (
        f"image/auto-orient,1/resize,l_{int(max_edge)},m_lfit"
        f"/format,webp/quality,q_{_IMAGE_PROCESS_WEBP_QUALITY}"
    )


def static_image_source_etag(
    local_path: str | Path, version_key: int, size: int
) -> Optional[str]:
    """ETag of the OSS object that holds this local file's current version.

    Judged from one HEAD, never by reading the source on the request path. The
    object must have the local size and must not predate the local write:
    Last-Modified has one-second resolution, so the local mtime is floored, and
    there is no further tolerance. An equal-size older object left by ossfs
    write-back lag therefore fails, and the caller redirects instead of caching
    it under the new version. Clock skew can only make a fresh object look
    unready, which costs one more redirect.

    Confirmed versions are remembered per process; failures are re-checked.
    Returns ``None`` whenever the caller should fall back to the original.
    """

    from novelvideo import config

    if not getattr(config, "OSS_IMAGE_PROCESS", False):
        return None
    if not static_oss_configured():
        return None
    if int(size) > _IMAGE_PROCESS_MAX_SOURCE_BYTES:
        return None
    key = local_path_to_key(local_path)
    if key is None:
        return None
    cache_key = (key, int(version_key), int(size))
    with _variant_source_cache_lock:
        cached = _variant_source_cache.get(cache_key)
    if cached is not None:
        return cached
    bucket = get_bucket()
    head_object = getattr(bucket, "head_object", None) if bucket is not None else None
    if not callable(head_object):
        return None
    try:
        head = head_object(key)
    except Exception as exc:
        logger.debug("OSS head_object failed key=%s: %s", key, type(exc).__name__)
        return None
    if _head_content_length(head) != int(size):
        return None
    remote_ts = _head_last_modified_ts(head)
    if remote_ts is None or remote_ts < int(version_key) // 1_000_000_000:
        return None
    etag = str(getattr(head, "etag", "") or "").strip().strip('"')
    if not etag:
        return None
    with _variant_source_cache_lock:
        if len(_variant_source_cache) >= _VARIANT_SOURCE_CACHE_MAX:
            _variant_source_cache.clear()
        _variant_source_cache[cache_key] = etag
    return etag


def fetch_static_image_variant(
    local_path: str | Path, source_etag: str, max_edge: int
) -> Optional[bytes]:
    """Fetch a downscaled WebP rendered by OSS from exactly ``source_etag``.

    ``If-Match`` pins the rendering to the object version that was checked, so
    an overwrite landing in between fails instead of serving other bytes.
    A failure is remembered for a while, so a source OSS cannot process (or a
    bucket without image processing) costs one round-trip, not one per request.
    Returns ``None`` on any failure so the caller falls back to the original.
    """

    bucket = get_bucket()
    if bucket is None:
        return None
    key = local_path_to_key(local_path)
    if key is None:
        return None
    failure_key = (key, source_etag, int(max_edge))
    now = _monotonic()
    with _variant_failure_lock:
        retry_at = _variant_failures.get(failure_key)
        if retry_at is not None and now < retry_at:
            return None
    try:
        result = bucket.get_object(
            key,
            process=image_variant_process(max_edge),
            headers={"If-Match": f'"{source_etag}"'},
        )
        return result.read()
    except Exception as exc:
        logger.warning(
            "OSS image process failed key=%s max_edge=%s: %s",
            key,
            max_edge,
            type(exc).__name__,
        )
        with _variant_failure_lock:
            if len(_variant_failures) >= _VARIANT_SOURCE_CACHE_MAX:
                _variant_failures.clear()
            _variant_failures[failure_key] = now + _VARIANT_FAILURE_RETRY_SECONDS
        return None


def maybe_presign_download(local_path: str | Path) -> Optional[str]:
    from novelvideo import config

    if not getattr(config, "DOWNLOAD_VIA_OSS", False):
        return None
    key = local_path_to_key(local_path)
    if key is None:
        return None
    return presign_get(key, int(getattr(config, "OSS_PRESIGN_EXPIRES", 900)))


def _reset_for_tests() -> None:
    with _bucket_lock:
        _bucket_state["bucket"] = None
        _bucket_state["tried"] = False
    with _presign_cache_lock:
        _presign_cache.clear()
    with _static_ready_cache_lock:
        _static_ready_cache.clear()
    with _variant_source_cache_lock:
        _variant_source_cache.clear()
    with _variant_failure_lock:
        _variant_failures.clear()
