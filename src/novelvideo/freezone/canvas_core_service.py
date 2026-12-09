# SPDX-License-Identifier: Elastic-2.0
# Copyright (c) 2026 ClaymoreLab
"""Standalone HTTP service for the canvas core worker pool."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import signal
import threading
import time
from typing import Any

from novelvideo.freezone.canvas_core_pool import (
    CanvasCoreError,
    CanvasCorePool,
    _WorkerError,
    canvas_core_bundle_path,
)

PROTOCOL_VERSION = 1
logger = logging.getLogger(__name__)

_POOL_STATUSES = {
    "canvas_core_busy": 429,
    "canvas_core_timeout": 504,
    "canvas_core_crashed": 502,
    "canvas_core_protocol": 502,
    "canvas_core_unavailable": 503,
}


@dataclass(frozen=True)
class Config:
    host: str
    port: int
    slots: int
    max_queued: int
    max_pending_bytes: int
    default_timeout_ms: int


def load_config(environ: Mapping[str, str | None] | None = None) -> Config:
    if environ is None:
        environ = {
            "DRAMACLAW_CANVAS_CORE_HOST": os.environ.get("DRAMACLAW_CANVAS_CORE_HOST", None),
            "DRAMACLAW_CANVAS_CORE_PORT": os.environ.get("DRAMACLAW_CANVAS_CORE_PORT", None),
            "DRAMACLAW_CANVAS_CORE_SLOTS": os.environ.get("DRAMACLAW_CANVAS_CORE_SLOTS", None),
            "DRAMACLAW_CANVAS_CORE_MAX_QUEUED": os.environ.get(
                "DRAMACLAW_CANVAS_CORE_MAX_QUEUED", None
            ),
            "DRAMACLAW_CANVAS_CORE_MAX_PENDING_BYTES": os.environ.get(
                "DRAMACLAW_CANVAS_CORE_MAX_PENDING_BYTES", None
            ),
            "DRAMACLAW_CANVAS_CORE_DEFAULT_TIMEOUT_MS": os.environ.get(
                "DRAMACLAW_CANVAS_CORE_DEFAULT_TIMEOUT_MS", None
            ),
        }

    def integer(key: str, default: int, minimum: int, maximum: int | None = None) -> int:
        name = f"DRAMACLAW_CANVAS_CORE_{key}"
        raw = environ.get(name)
        try:
            value = default if raw is None else int(raw)
        except ValueError as exc:
            raise ValueError(f"{name} must be an integer") from exc
        if maximum is not None and not minimum <= value <= maximum:
            raise ValueError(f"{name} must be between {minimum} and {maximum}")
        if value < minimum:
            raise ValueError(f"{name} must be at least {minimum}")
        return value

    host = environ.get("DRAMACLAW_CANVAS_CORE_HOST")
    return Config(
        host="127.0.0.1" if host is None else host,
        port=integer("PORT", 8790, 0, 65535),
        slots=integer("SLOTS", 2, 1),
        max_queued=integer("MAX_QUEUED", 32, 0),
        max_pending_bytes=integer("MAX_PENDING_BYTES", 67108864, 0),
        default_timeout_ms=integer("DEFAULT_TIMEOUT_MS", 15000, 1),
    )


def bundle_sha256(path: str | Path) -> str | None:
    try:
        with Path(path).open("rb") as bundle:
            return hashlib.file_digest(bundle, "sha256").hexdigest()
    except OSError:
        return None


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, config: Config, bundle_path: Path) -> None:
        self.bundle_sha256 = bundle_sha256(bundle_path)
        self.default_timeout_seconds = config.default_timeout_ms / 1000
        self.pool = CanvasCorePool(
            bundle_path, size=config.slots, call_timeout_seconds=self.default_timeout_seconds
        )
        self._max_in_flight = config.slots + config.max_queued
        self._max_pending_bytes = config.max_pending_bytes
        self._condition = threading.Condition()
        self._in_flight = 0
        self._pending_bytes = 0
        self._active_calls = 0
        self._closing = False
        super().__init__((config.host, config.port), _Handler)

    def admit(self, length: int) -> bool:
        with self._condition:
            if (
                self._in_flight >= self._max_in_flight
                or self._pending_bytes + length > self._max_pending_bytes
            ):
                return False
            self._in_flight += 1
            self._pending_bytes += length
            return True

    def release(self, length: int) -> None:
        with self._condition:
            self._in_flight -= 1
            self._pending_bytes -= length

    def call_value(self, op: str, payload: dict, timeout_seconds: float) -> Any:
        with self._condition:
            if self._closing:
                raise CanvasCoreError("canvas_core_unavailable", "Canvas core service is closing")
            self._active_calls += 1
        try:
            return self.pool.call_value(op, payload, timeout_seconds=timeout_seconds)
        finally:
            with self._condition:
                self._active_calls -= 1
                if self._active_calls == 0:
                    self._condition.notify_all()

    def server_close(self) -> None:
        with self._condition:
            self._closing = True
        try:
            self.pool.close()
            # Pool callers reap workers that were starting or executing when close was called.
            with self._condition:
                self._condition.wait_for(lambda: self._active_calls == 0)
        finally:
            super().server_close()


def _failure(error: CanvasCoreError, request_id: str | None = None) -> dict:
    return {
        "id": request_id,
        "ok": False,
        "error": {"code": error.code, "message": str(error), "details": error.details},
    }


def _reject_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def handle_one_request(self) -> None:
        self._started = time.monotonic()
        try:
            super().handle_one_request()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def __getattr__(self, name: str) -> Any:
        # BaseHTTPRequestHandler looks up do_<method> before dispatching.
        if name.startswith("do_"):
            return self._not_found
        raise AttributeError(name)

    def _send_json(self, status: int, response: dict) -> None:
        body = json.dumps(response).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _not_found(self) -> None:
        self._send_json(404, _failure(CanvasCoreError("not_found", "Route not found")))

    def do_GET(self) -> None:
        if self.path != "/healthz":
            self._not_found()
            return
        try:
            self.server.call_value("ping", {}, self.server.default_timeout_seconds)
        except CanvasCoreError as exc:
            self._send_json(503, _failure(exc))
        else:
            self._send_json(
                200,
                {
                    "ok": True,
                    "protocol_version": PROTOCOL_VERSION,
                    "bundle_sha256": self.server.bundle_sha256,
                },
            )

    def do_POST(self) -> None:
        if self.path != "/v1/call":
            self._not_found()
            return
        try:
            length = self._content_length()
        except ValueError:
            error = CanvasCoreError("invalid_request", "A valid Content-Length is required")
            self._send_json(400, _failure(error))
            return
        if not self.server.admit(length):
            error = CanvasCoreError("canvas_core_busy", "Canvas core service is busy")
            self._send_json(429, _failure(error))
            return
        try:
            status, response = self._call(length)
        finally:
            self.server.release(length)
        self._send_json(status, response)

    def _content_length(self) -> int:
        values = self.headers.get_all("Content-Length", [])
        if len(values) == 1:
            value = values[0].strip(" \t")
            if value.isascii() and value.isdecimal():
                return int(value)
        raise ValueError("Invalid Content-Length")

    def _read_object(self, length: int) -> dict:
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ValueError("Incomplete request body")
        body = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
        if not isinstance(body, dict):
            raise ValueError("Expected a JSON object")
        return body

    def _call(self, length: int) -> tuple[int, dict]:
        try:
            body = self._read_object(length)
        except (ValueError, RecursionError):
            return 400, _failure(CanvasCoreError("invalid_request", "Expected a JSON object"))

        request_id = body.get("id")
        op = body.get("op")
        payload = body.get("payload")
        timeout_ms = body.get("timeout_ms")
        protocol_version = body.get("protocol_version")
        client_hash = body.get("bundle_sha256")
        if (
            not isinstance(request_id, str)
            or not isinstance(op, str)
            or not isinstance(payload, dict)
            or type(timeout_ms) is not int
            or timeout_ms <= 0
            or type(protocol_version) is not int
            or not isinstance(client_hash, str)
        ):
            error = CanvasCoreError("invalid_request", "Missing or invalid request field")
            return 400, _failure(error, request_id if isinstance(request_id, str) else None)

        if protocol_version != PROTOCOL_VERSION:
            error = CanvasCoreError(
                "canvas_core_version_mismatch", f"Expected protocol version {PROTOCOL_VERSION}"
            )
            return 409, _failure(error, request_id)

        server_hash = self.server.bundle_sha256
        if server_hash is not None and client_hash != server_hash:
            logger.warning(
                "canvas-core bundle hash mismatch: client=%r server=%s", client_hash, server_hash
            )

        remaining = timeout_ms / 1000 - (time.monotonic() - self._started)
        if remaining <= 0:
            error = CanvasCoreError("canvas_core_timeout", "Canvas core call timed out")
            return 504, _failure(error, request_id)
        try:
            result = self.server.call_value(op, payload, remaining)
        except _WorkerError as exc:
            return 200, _failure(exc, request_id)
        except CanvasCoreError as exc:
            return _POOL_STATUSES[exc.code], _failure(exc, request_id)
        return 200, {"id": request_id, "ok": True, "result": result}


def build_server(config: Config) -> _Server:
    return _Server(config, canvas_core_bundle_path())


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    try:
        server = build_server(load_config())
    except (ValueError, OSError) as exc:
        logger.error("canvas-core startup failed: %s", exc)
        return 1

    stopping = False

    def stop(signum: int, frame: Any) -> None:
        nonlocal stopping
        if not stopping:
            stopping = True
            threading.Thread(target=server.shutdown, daemon=True).start()

    try:
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        logger.info("canvas-core listening on %s:%s", *server.server_address)
        server.serve_forever()
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
