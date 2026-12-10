# SPDX-License-Identifier: Elastic-2.0
# Copyright (c) 2026 ClaymoreLab
"""Standalone HTTP service for the canvas core worker pool."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Mapping
from concurrent.futures import Future, wait
from dataclasses import dataclass
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
from itertools import accumulate
import json
import logging
import os
from pathlib import Path
import signal
import socket
import threading
import time
from typing import Any

from novelvideo.freezone.canvas_core_pool import (
    CanvasCoreError,
    CanvasCorePool,
    _WorkerError,
    canvas_core_bundle_path,
)

# Bump only for incompatible changes to the wire protocol or canvas semantics.
# The service rejects other versions with 409 (canvas_core_version_mismatch).
# Callers neither retry nor fall back, so during a rolling release with a bump,
# old callers still draining or awaiting replacement get 409 from the new service.
# When bumping, accept the previous version too for one release, or release
# during a maintenance window.
PROTOCOL_VERSION = 1
REQUEST_READ_TIMEOUT_SECONDS = 10
LISTEN_BACKLOG = 128
HEALTH_FRESH_SECONDS = 30
HEALTH_PING_TIMEOUT_SECONDS = 2
MAX_TIMEOUT_MS = 600000
MAX_DISCARD_BYTES = 8 * 1024 * 1024

_SHUTDOWN_RESPONSE_SECONDS = 3
logger = logging.getLogger(__name__)

_POOL_STATUSES = {
    "canvas_core_busy": 429,
    "canvas_core_timeout": 504,
    "canvas_core_crashed": 502,
    "canvas_core_protocol": 502,
    "canvas_core_unavailable": 503,
}
_ERROR_RESULTS = {
    "canvas_core_busy": "busy",
    "canvas_core_timeout": "timeout",
    "canvas_core_crashed": "crashed",
    "canvas_core_protocol": "protocol",
    "canvas_core_unavailable": "unavailable",
    "canvas_core_version_mismatch": "version_mismatch",
    "invalid_request": "invalid_request",
    "internal_error": "internal_error",
}
_METRICS_CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
_BUCKET_LIMITS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 15, 30, 60)
_BUCKET_LABELS = (*(f"{limit:g}" for limit in _BUCKET_LIMITS), "+Inf")


def _metric_header(name: str, kind: str, description: str) -> str:
    return f"# HELP {name} {description}\n# TYPE {name} {kind}\n"


def _scalar_metric(name: str, kind: str, description: str, value: int) -> str:
    return _metric_header(name, kind, description) + f"{name} {value}\n"


class _Histogram:
    def __init__(self) -> None:
        self._buckets = [0] * len(_BUCKET_LABELS)
        self._sum = 0.0

    def observe(self, seconds: float) -> None:
        self._buckets[bisect_left(_BUCKET_LIMITS, seconds)] += 1
        self._sum += seconds

    def render(self, name: str, op: str | None = None) -> list[str]:
        labels = "" if op is None else f'{{op="{op}"}}'
        bucket_prefix = "" if op is None else f'op="{op}",'
        counts = list(accumulate(self._buckets))
        return [
            *(
                f'{name}_bucket{{{bucket_prefix}le="{limit}"}} {count}\n'
                for limit, count in zip(_BUCKET_LABELS, counts)
            ),
            f"{name}_sum{labels} {self._sum}\n",
            f"{name}_count{labels} {counts[-1]}\n",
        ]


class _CallMetrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._results = dict.fromkeys(("ok", "worker_error", *_ERROR_RESULTS.values()), 0)
        self._queue_wait = _Histogram()
        self._execution: dict[str, _Histogram] = {}

    def record_result(self, status: int, response: dict) -> None:
        if status == 200:
            result = "ok" if response["ok"] else "worker_error"
        else:
            result = _ERROR_RESULTS.get(response["error"]["code"], "internal_error")
        with self._lock:
            self._results[result] += 1

    def observe(self, op: str, queue_wait: float, execution: float | None) -> None:
        with self._lock:
            self._queue_wait.observe(queue_wait)
            if execution is not None:
                if op not in self._execution:
                    self._execution[op] = _Histogram()
                self._execution[op].observe(execution)

    def render(self) -> str:
        calls = "canvas_core_calls_total"
        queue_wait = "canvas_core_queue_wait_seconds"
        execution = "canvas_core_execution_seconds"
        with self._lock:
            lines = [_metric_header(calls, "counter", "Finished canvas core calls by result.")]
            lines.extend(
                f'{calls}{{result="{result}"}} {count}\n' for result, count in self._results.items()
            )
            lines.append(_metric_header(queue_wait, "histogram", "Time to acquire a worker slot."))
            lines.extend(self._queue_wait.render(queue_wait))
            lines.append(_metric_header(execution, "histogram", "Time exchanging with a worker."))
            for op, histogram in self._execution.items():
                lines.extend(histogram.render(execution, op))
        return "".join(lines)


@dataclass(frozen=True)
class Config:
    host: str
    port: int
    slots: int
    max_queued: int
    max_pending_bytes: int
    shutdown_grace_ms: int = 20000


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
            "DRAMACLAW_CANVAS_CORE_SHUTDOWN_GRACE_MS": os.environ.get(
                "DRAMACLAW_CANVAS_CORE_SHUTDOWN_GRACE_MS", None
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
        shutdown_grace_ms=integer("SHUTDOWN_GRACE_MS", 20000, 0),
    )


def bundle_sha256(path: str | Path) -> str | None:
    try:
        with Path(path).open("rb") as bundle:
            return hashlib.file_digest(bundle, "sha256").hexdigest()
    except OSError:
        return None


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = LISTEN_BACKLOG

    def __init__(self, config: Config, bundle_path: Path) -> None:
        self.bundle_sha256 = bundle_sha256(bundle_path)
        self.read_timeout_seconds = REQUEST_READ_TIMEOUT_SECONDS
        self.health_fresh_seconds = HEALTH_FRESH_SECONDS
        self.health_ping_timeout_seconds = HEALTH_PING_TIMEOUT_SECONDS
        self._shutdown_grace_seconds = config.shutdown_grace_ms / 1000
        self.call_metrics = _CallMetrics()
        self._health_check = threading.local()
        self.pool = CanvasCorePool(
            bundle_path,
            size=config.slots,
            observer=self._observe_call,
        )
        self._slots = config.slots
        self._max_queued = config.max_queued
        self._max_in_flight = config.slots + config.max_queued
        self._max_pending_bytes = config.max_pending_bytes
        self._condition = threading.Condition()
        self._in_flight = 0
        self._pending_bytes = 0
        self._open_connections = 0
        self._last_exchange: float | None = None
        self._health_ping: Future[None] | None = None
        self._closing = False
        super().__init__((config.host, config.port), _Handler)

    def _observe_call(self, op: str, queue_wait: float, execution: float | None) -> None:
        if not getattr(self._health_check, "active", False):
            self.call_metrics.observe(op, queue_wait, execution)

    def render_metrics(self) -> bytes:
        stats = self.pool.stats()
        with self._condition:
            pending_bytes = self._pending_bytes
        gauges = (
            ("slots", "Configured Node worker slots.", self._slots),
            ("queue_limit", "Configured limit on queued calls.", self._max_queued),
            ("pending_request_bytes", "Pending admitted request bytes.", pending_bytes),
            ("pending_request_bytes_limit", "Pending request byte limit.", self._max_pending_bytes),
            ("calls_in_progress", "Worker slots currently checked out.", stats.in_use),
            ("calls_queued", "Calls waiting for a worker slot.", stats.waiting),
        )
        metrics = [
            _scalar_metric(f"canvas_core_{name}", "gauge", description, value)
            for name, description, value in gauges
        ]
        metrics.append(self.call_metrics.render())
        metrics.append(
            _scalar_metric("canvas_core_node_workers", "gauge", "Live Node workers.", stats.workers)
        )
        metrics.append(
            _scalar_metric(
                "canvas_core_node_worker_discards_total", "counter", "Discarded Node workers.",
                stats.discards,
            )
        )
        return "".join(metrics).encode("utf-8")

    def get_request(self) -> tuple[socket.socket, tuple[str, int]]:
        request = super().get_request()
        with self._condition:
            self._open_connections += 1
        return request

    def close_request(self, request: socket.socket) -> None:
        try:
            super().close_request(request)
        finally:
            with self._condition:
                self._open_connections -= 1
                if self._open_connections == 0:
                    self._condition.notify_all()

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
            if self._in_flight == 0:
                self._condition.notify_all()

    def call_value(self, op: str, payload: dict, timeout_seconds: float) -> Any:
        if self._closing:
            raise CanvasCoreError("canvas_core_unavailable", "Canvas core service is closing")
        try:
            result = self.pool.call_value(op, payload, timeout_seconds=timeout_seconds)
        except _WorkerError:
            self._record_exchange()
            raise
        except CanvasCoreError as exc:
            if self._closing:
                raise CanvasCoreError(
                    "canvas_core_unavailable", "Canvas core service is closing"
                ) from exc
            raise
        self._record_exchange()
        return result

    def _record_exchange(self) -> None:
        with self._condition:
            self._last_exchange = time.monotonic()

    def check_health(self, started: float) -> None:
        with self._condition:
            if (
                self._last_exchange is not None
                and time.monotonic() - self._last_exchange < self.health_fresh_seconds
            ):
                return
            ping = self._health_ping
            leader = ping is None
            if ping is None:
                self._health_ping = ping = Future()

        if leader:
            self._health_check.active = True
            try:
                self.call_value("ping", {}, self.health_ping_timeout_seconds)
            except Exception as exc:
                ping.set_exception(exc)
            else:
                ping.set_result(None)
            finally:
                self._health_check.active = False
                with self._condition:
                    self._health_ping = None
        else:
            remaining = started + self.health_ping_timeout_seconds - time.monotonic()
            if remaining <= 0 or not wait((ping,), timeout=remaining).done:
                raise CanvasCoreError("canvas_core_timeout", "Canvas core health check timed out")
        ping.result()

    def server_close(self) -> None:
        super().server_close()
        with self._condition:
            self._condition.wait_for(
                lambda: self._in_flight == 0 or self._closing, self._shutdown_grace_seconds
            )
            if self._closing:
                return
            self._closing = True
        self.pool.close()
        with self._condition:
            self._condition.wait_for(
                lambda: self._open_connections == 0, _SHUTDOWN_RESPONSE_SECONDS
            )


def _failure(error: CanvasCoreError, request_id: str | None = None) -> dict:
    return {
        "id": request_id,
        "ok": False,
        "error": {"code": error.code, "message": str(error), "details": error.details},
    }


def _reject_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


class _RequestReadAborted(Exception):
    pass


class _RequestReader(io.RawIOBase):
    """Apply the same deadline to every socket read, including buffered header parsing."""

    def __init__(self, connection: socket.socket, deadline: float) -> None:
        self._connection = connection
        self._deadline = deadline

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise _RequestReadAborted
        try:
            self._connection.settimeout(remaining)
            size = self._connection.recv_into(buffer)
        except OSError as exc:
            raise _RequestReadAborted from exc
        if size == 0:
            raise _RequestReadAborted
        return size


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def setup(self) -> None:
        self._started = time.monotonic()
        self._admitted_length: int | None = None
        self._request_id: str | None = None
        self.request_version = self.protocol_version
        self.command = None
        super().setup()
        self.rfile.close()
        deadline = self._started + self.server.read_timeout_seconds
        self.rfile = io.BufferedReader(_RequestReader(self.connection, deadline))

    def handle_one_request(self) -> None:
        try:
            super().handle_one_request()
        except (_RequestReadAborted, ConnectionError):
            pass
        except Exception:
            self._send_internal_error()
        finally:
            self.close_connection = True
            if self._admitted_length is not None:
                self.server.release(self._admitted_length)

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def __getattr__(self, name: str) -> Any:
        # BaseHTTPRequestHandler looks up do_<method> before dispatching.
        if name.startswith("do_"):
            return self._respond
        raise AttributeError(name)

    def _send_json(self, status: int, response: dict) -> None:
        body = json.dumps(response).encode("utf-8")
        if self.command == "POST" and self.path == "/v1/call":
            self.server.call_metrics.record_result(status, response)
        self._send_body(status, body, "application/json")

    def _send_body(self, status: int, body: bytes, content_type: str) -> None:
        try:
            self.connection.settimeout(_SHUTDOWN_RESPONSE_SECONDS)
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except OSError:
            self.close_connection = True

    def _respond(self) -> None:
        try:
            if self.command == "GET" and self.path == "/metrics":
                self._send_body(200, self.server.render_metrics(), _METRICS_CONTENT_TYPE)
                return
            if self.command == "GET" and self.path == "/livez":
                self._send_json(200, {"ok": True})
                return
            status, response = self._dispatch()
            self._send_json(status, response)
        except _RequestReadAborted:
            raise
        except Exception:
            self._send_internal_error()

    def _send_internal_error(self) -> None:
        logger.exception("Unexpected canvas core request error")
        error = CanvasCoreError("internal_error", "Internal server error")
        self._send_json(500, _failure(error, self._request_id))

    def _dispatch(self) -> tuple[int, dict]:
        length = self._content_length()
        if length is None:
            error = CanvasCoreError("invalid_request", "A valid Content-Length is required")
            return 400, _failure(error)
        is_call = self.command == "POST" and self.path == "/v1/call"
        if is_call and self.server.admit(length):
            self._admitted_length = length
            return self._call(length)
        if length <= MAX_DISCARD_BYTES:
            self._read_body(length, discard=True)
        if is_call:
            error = CanvasCoreError("canvas_core_busy", "Canvas core service is busy")
            return 429, _failure(error)
        if self.command == "GET" and self.path == "/healthz":
            return self._health()
        return 404, _failure(CanvasCoreError("not_found", "Route not found"))

    def _health(self) -> tuple[int, dict]:
        try:
            self.server.check_health(self._started)
        except CanvasCoreError as exc:
            return 503, _failure(exc)
        return 200, {
            "ok": True,
            "protocol_version": PROTOCOL_VERSION,
            "bundle_sha256": self.server.bundle_sha256,
        }

    def _content_length(self) -> int | None:
        values = self.headers.get_all("Content-Length", [])
        if not values and self.command != "POST":
            return 0
        if len(values) == 1:
            value = values[0].strip(" \t")
            if value.isascii() and value.isdecimal():
                try:
                    return int(value)
                except ValueError:
                    pass
        return None

    def _read_body(self, length: int, *, discard: bool = False) -> bytearray:
        body = bytearray()
        while length:
            chunk = self.rfile.read1(min(length, 65536))
            length -= len(chunk)
            if not discard:
                body.extend(chunk)
        return body

    def _call(self, length: int) -> tuple[int, dict]:
        raw = self._read_body(length)
        try:
            body = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
            if not isinstance(body, dict):
                raise ValueError("Expected a JSON object")
        except (ValueError, RecursionError):
            return 400, _failure(CanvasCoreError("invalid_request", "Expected a JSON object"))

        request_id = body.get("id")
        self._request_id = request_id if isinstance(request_id, str) else None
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
            or not 0 < timeout_ms <= MAX_TIMEOUT_MS
            or type(protocol_version) is not int
            or not isinstance(client_hash, str)
        ):
            error = CanvasCoreError("invalid_request", "Missing or invalid request field")
            return 400, _failure(error, self._request_id)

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
