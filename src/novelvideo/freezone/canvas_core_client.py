# SPDX-License-Identifier: Elastic-2.0
# Copyright (c) 2026 ClaymoreLab
"""Synchronous HTTP client for the canvas core service."""

from __future__ import annotations

import http.client
import io
from ipaddress import AddressValueError, IPv4Address
import json
import logging
import socket
import threading
import time
from typing import Any
from urllib.parse import urlsplit
import uuid

from novelvideo.freezone import canvas_core_pool, canvas_core_service
from novelvideo.freezone.agent_canvas_metrics import count, observe
from novelvideo.freezone.canvas_core_pool import CanvasCoreError

RESPONSE_GRACE_SECONDS = 2
HEALTH_TIMEOUT_SECONDS = 5

logger = logging.getLogger(__name__)


class CanvasCoreServiceError(CanvasCoreError):
    """A failure in a call to the remote canvas-core service."""


class _RemoteWorkerError(canvas_core_pool._WorkerError, CanvasCoreServiceError):
    """A business error returned by the remote worker."""


def normalize_base_url(base_url: str) -> str:
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in base_url):
        raise ValueError("URL must not contain whitespace or control characters")
    try:
        url = urlsplit(base_url)
    except ValueError:
        raise ValueError("invalid host or URL authority") from None
    if url.scheme not in {"http", "https"}:
        raise ValueError("scheme must be http or https")
    if "@" in url.netloc:
        raise ValueError("userinfo is not allowed")
    host = url.hostname
    if not host or "\\" in host:
        raise ValueError("a valid host is required")
    if "]" in url.netloc:
        suffix = url.netloc.partition("]")[2]
        if not url.netloc.startswith("[") or (suffix and not suffix.startswith(":")):
            raise ValueError("invalid bracketed host")
    else:
        try:
            IPv4Address(host)
        except AddressValueError:
            try:
                host.encode("idna")
            except UnicodeError:
                raise ValueError("host is not a valid host name") from None
    if "?" in base_url or "#" in base_url:
        raise ValueError("query and fragment are not allowed")
    if url.path not in {"", "/"}:
        raise ValueError("path must be empty or /")
    try:
        port = url.port
    except ValueError as exc:
        raise ValueError("port must be an integer between 1 and 65535") from exc
    if port == 0 or url.netloc.endswith(":"):
        raise ValueError("port must be an integer between 1 and 65535")
    if port is None:
        port = 443 if url.scheme == "https" else 80
    authority = f"[{host}]" if url.netloc.startswith("[") else host
    return f"{url.scheme}://{authority}:{port}"


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("socket deadline expired")
    return remaining


def _connect(address: tuple[str, int], deadline: float) -> socket.socket:
    host, port = address
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    last_error = OSError("host resolved to no addresses")
    for family, kind, protocol, _, sockaddr in addresses:
        timeout = _remaining(deadline)
        try:
            sock = socket.socket(family, kind, protocol)
        except OSError as exc:
            last_error = exc
            continue
        try:
            sock.settimeout(timeout)
            sock.connect(sockaddr)
            sock.settimeout(_remaining(deadline))
            return sock
        except OSError as exc:
            sock.close()
            last_error = exc
    raise last_error


class _CompleteResponseBuffer(io.BufferedReader):
    def readline(self, size: int = -1) -> bytes:
        line = super().readline(size)
        # http.client otherwise accepts EOF as the end of headers or chunk trailers.
        if len(line) != size and not line.endswith(b"\n"):
            raise http.client.IncompleteRead(line)
        return line


class _ResponseReader(io.RawIOBase):
    def __init__(self, connection: socket.socket, deadline: float, *, recover: bool) -> None:
        self._connection = connection
        self._deadline = deadline
        self._recover = recover

    def makefile(self, mode: str) -> io.BufferedReader:
        if self._recover:
            return _CompleteResponseBuffer(self)
        return io.BufferedReader(self)

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        # HTTPResponse can perform multiple socket reads while parsing a single header or body.
        self._connection.settimeout(_remaining(self._deadline))
        return self._connection.recv_into(buffer)


class CanvasCoreClient:
    def __init__(self, base_url: str, *, call_timeout_seconds: float = 15):
        self.base_url = normalize_base_url(base_url)
        self.call_timeout_seconds = call_timeout_seconds
        self._closed = False
        self._bundle_sha256: str | None = None
        self._bundle_lock = threading.Lock()

    def close(self) -> None:
        self._closed = True

    def _check_open(self) -> None:
        if self._closed:
            raise CanvasCoreServiceError("canvas_core_unavailable", "Canvas core client is closed")

    def _client_error(
        self, code: str, description: str, *, details: dict | None = None,
    ) -> CanvasCoreServiceError:
        return CanvasCoreServiceError(
            code,
            f"The canvas-core service {description}. "
            "Your request is not the cause. The deployment operator needs to check "
            "the canvas-core service.",
            details=details,
        )

    def _protocol_error(self, reason: str) -> CanvasCoreServiceError:
        return self._client_error(
            "canvas_core_protocol", f"returned an invalid response ({reason})",
        )

    def _request(
        self, method: str, path: str, started: float, budget: float, body: bytes | None = None,
    ) -> tuple[int, dict]:
        url = urlsplit(self.base_url)
        deadline = started + budget
        connection_type = (
            http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        )
        connection = connection_type(url.hostname, url.port)
        # http.client otherwise gives each address and the TLS handshake the original timeout.
        connection._create_connection = lambda address, *_: _connect(address, deadline)
        sent = False
        send_error = None
        try:
            _remaining(deadline)
            connection.connect()
            sock = connection.sock
            assert sock is not None
            connection.putrequest(method, path)
            connection.putheader("Connection", "close")
            if body is not None:
                connection.putheader("Content-Type", "application/json")
                connection.putheader("Content-Length", str(len(body)))
            try:
                sock.settimeout(_remaining(deadline))
                connection.endheaders()
                if body is not None:
                    sock.settimeout(_remaining(deadline))
                    connection.send(body)
            except TimeoutError:
                raise
            except OSError as exc:
                # The service can reject a request before it finishes reading the body.
                send_error = exc
            else:
                sent = True

            reader = _ResponseReader(sock, deadline, recover=send_error is not None)
            with http.client.HTTPResponse(reader, method=method) as reply:
                reply.begin()
                status, raw = reply.status, reply.read()
                if send_error is not None:
                    _remaining(deadline)
        except (OSError, UnicodeError, http.client.HTTPException) as exc:
            cause = send_error if send_error is not None else exc
            if not isinstance(cause, (OSError, UnicodeError)):
                raise self._protocol_error(type(cause).__name__) from cause
            if sent and isinstance(cause, TimeoutError):
                raise self._client_error(
                    "canvas_core_timeout",
                    f"did not respond within {budget:g} s ({type(cause).__name__})",
                ) from cause
            raise self._client_error(
                "canvas_core_unavailable",
                f"is unreachable (connection failed: {type(cause).__name__})",
            ) from cause
        finally:
            connection.close()

        try:
            response = json.loads(raw, parse_constant=canvas_core_service._reject_constant)
        except (ValueError, RecursionError) as exc:
            raise self._protocol_error("body is not valid JSON") from exc
        if not isinstance(response, dict):
            raise self._protocol_error("expected a JSON object")
        return status, response

    def _check_response(
        self, status: int, response: dict, *, request_id: str | None = None,
    ) -> None:
        ok = response.get("ok")
        if request_id is not None and response.get("id") != request_id:
            if ok is not False or "id" not in response or response["id"] is not None:
                raise self._protocol_error("response id mismatch")
        error = response.get("error")
        details = error.get("details", {}) if isinstance(error, dict) else {}
        if not isinstance(details, dict):
            raise self._protocol_error("error details must be an object")
        if ok is True and status == 200:
            return
        if (
            ok is not False
            or not isinstance(error, dict)
            or not isinstance(error.get("code"), str)
            or not isinstance(error.get("message"), str)
        ):
            raise self._protocol_error(f"invalid response envelope (HTTP {status})")
        code, message = error["code"], error["message"]
        if status == 400 and request_id is not None:
            raise self._client_error(
                "canvas_core_protocol",
                f"rejected the request envelope ({message})",
                details=details,
            )
        if status == 200 and request_id is not None:
            raise _RemoteWorkerError(code, message, details=details)
        raise CanvasCoreServiceError(code, f"canvas-core service error: {message}", details=details)

    def call(self, op: str, payload: dict, *, timeout_seconds: float | None = None) -> dict:
        return self._call(op, payload, timeout_seconds=timeout_seconds, any_result=False)

    def call_value(self, op: str, payload: dict, *, timeout_seconds: float | None = None) -> Any:
        return self._call(op, payload, timeout_seconds=timeout_seconds, any_result=True)

    def _call(
        self, op: str, payload: dict, *, timeout_seconds: float | None, any_result: bool,
    ) -> Any:
        started = time.monotonic()
        label = canvas_core_pool.metric_op_label(op)
        try:
            self._check_open()
            budget = self.call_timeout_seconds if timeout_seconds is None else timeout_seconds
            if not budget > 0:
                raise ValueError("timeout_seconds must be positive")
            with self._bundle_lock:
                if self._bundle_sha256 is None:
                    self._bundle_sha256 = canvas_core_service.bundle_sha256(
                        canvas_core_pool.canvas_core_bundle_path()
                    ) or ""
            request_id = str(uuid.uuid4())
            body = json.dumps({
                "id": request_id,
                "op": op,
                "payload": payload,
                "timeout_ms": max(1, int(budget * 1000)),
                "protocol_version": canvas_core_service.PROTOCOL_VERSION,
                "bundle_sha256": self._bundle_sha256,
            }).encode()
            status, response = self._request(
                "POST", "/v1/call", started, budget + RESPONSE_GRACE_SECONDS, body,
            )
            self._check_response(status, response, request_id=request_id)
            if "result" not in response:
                raise self._protocol_error("result is missing")
            result = response["result"]
            if not any_result and not isinstance(result, dict):
                raise self._protocol_error("result must be an object")
            return result
        except CanvasCoreError as exc:
            count(f"canvas_core.{label}.error.{exc.code}")
            level = logging.WARNING if exc.code == "invalid_request" else logging.ERROR
            cause = f" cause={str(exc.__cause__)!r}" if exc.__cause__ is not None else ""
            logger.log(
                level, "canvas_core remote op=%s failed code=%s address=%s: %s%s",
                op, exc.code, self.base_url, exc, cause,
            )
            raise
        finally:
            observe(f"canvas_core.{label}.ms", (time.monotonic() - started) * 1000)

    def warm(self) -> None:
        started = time.monotonic()
        self._check_open()
        status, response = self._request("GET", "/healthz", started, HEALTH_TIMEOUT_SECONDS)
        self._check_response(status, response)
        version = response.get("protocol_version")
        expected = canvas_core_service.PROTOCOL_VERSION
        if type(version) is not int or version != expected:
            raise self._client_error(
                "canvas_core_version_mismatch",
                f"uses protocol version {version!r} but this client expects {expected}",
            )
