# SPDX-License-Identifier: Elastic-2.0
# Copyright (c) 2026 ClaymoreLab
"""Bounded, synchronous pool of isolated canvas computation workers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import selectors
import shutil
import subprocess
import threading
import time
from typing import TYPE_CHECKING, Any
import uuid

from novelvideo.freezone.agent_canvas_metrics import count, observe
from novelvideo.task_backend.subprocesses import (
    RestrictedSubprocessPolicy,
    _has_network_argument,
)

if TYPE_CHECKING:
    from novelvideo.freezone.canvas_core_client import CanvasCoreClient

logger = logging.getLogger(__name__)

# Mirrors the operations array in worker.ts and bounds metric cardinality.
KNOWN_OPS: frozenset[str] = frozenset(
    {
        "plan_canvas_creation",
        "describe_canvases",
        "recipe_compile_request",
        "recipe_compile_result",
        "ping",
        "story_attach",
        "plan_workflow",
        "apply_commands",
        "answer_context",
        "image_generation_request",
        "image_generation_patch",
        "video_generation_request",
        "video_generation_patch",
        "audio_generation_request",
        "audio_generation_patch",
        "text_generation_request",
        "text_generation_patch",
        "generation_error_describe",
        "image_tool_request",
        "image_tool_patch",
        "image_tool_place",
        "audio_translate_request",
        "audio_translate_patch",
        "world_generation_request",
        "world_generation_patch",
        "world_generation_upstream",
    }
)


def metric_op_label(op: str) -> str:
    return op if op in KNOWN_OPS else "other"


@dataclass(frozen=True)
class _PoolStats:
    in_use: int
    waiting: int
    workers: int
    discards: int


class CanvasCoreError(RuntimeError):
    def __init__(self, code: str, message: str, *, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.details = dict(details) if isinstance(details, dict) else {}


class _WorkerError(CanvasCoreError):
    """A valid worker response; the process remains usable."""


def _log_failure(op: str, error: CanvasCoreError) -> None:
    level = logging.WARNING if error.code == "invalid_request" else logging.ERROR
    logger.log(level, "canvas_core op=%s failed: %s: %s", op, error.code, error)


class _Child:
    def __init__(self, process: subprocess.Popen):
        self.process = process
        self.calls = 0

    def close(self) -> None:
        process = self.process
        if process.poll() is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        process.wait()
        for stream in (process.stdin, process.stdout):
            if stream is not None:
                stream.close()


def _drain_stderr(process: subprocess.Popen) -> None:
    assert process.stderr is not None
    with process.stderr:
        while line := process.stderr.readline(2048):
            logger.warning(
                "canvas_core stderr: %s", line.decode("utf-8", errors="replace").rstrip()
            )
            while line and not line.endswith(b"\n"):
                line = process.stderr.readline(2048)


class CanvasCorePool:
    def __init__(
        self,
        bundle_path: str | Path,
        *,
        size: int = 2,
        call_timeout_seconds: float = 15,
        max_old_space_mb: int = 512,
        max_calls_per_child: int = 500,
        observer: Callable[[str, float, float | None], None] | None = None,
    ):
        if min(size, call_timeout_seconds, max_old_space_mb, max_calls_per_child) <= 0:
            raise ValueError("canvas core pool limits must be positive")
        self.bundle_path = Path(bundle_path).resolve()
        self.size = size
        self.call_timeout_seconds = call_timeout_seconds
        self.max_old_space_mb = max_old_space_mb
        self.max_calls_per_child = max_calls_per_child
        self._observer = observer
        self._condition = threading.Condition()
        self._idle: list[_Child] = []
        self._children: set[_Child] = set()
        self._total = 0
        self._waiting = 0
        self._discards = 0
        self._closed = False

    def stats(self) -> _PoolStats:
        with self._condition:
            in_use = self._total - len(self._idle)
            waiting = self._waiting
            children = tuple(self._children)
            discards = self._discards
        workers = sum(child.process.poll() is None for child in children)
        return _PoolStats(in_use, waiting, workers, discards)

    def spawn_spec(self) -> tuple[list[str], Path, dict[str, str]]:
        node = shutil.which("node")
        if node is None or not self.bundle_path.is_file():
            raise CanvasCoreError(
                "canvas_core_unavailable", "Node or canvas core bundle unavailable"
            )
        command = [
            node,
            "--permission",
            f"--allow-fs-read={self.bundle_path}",
            "--import",
            "data:text/javascript,delete globalThis.fetch;delete globalThis.WebSocket",
            f"--max-old-space-size={self.max_old_space_mb}",
            str(self.bundle_path),
        ]
        policy = RestrictedSubprocessPolicy(tuple(command), self.bundle_path.parent, {})
        assert not _has_network_argument(policy.command)
        return list(policy.command), policy.cwd, dict(policy.env)

    def _spawn(self) -> _Child:
        command, cwd, env = self.spawn_spec()
        try:
            process = subprocess.Popen(
                command,
                cwd=cwd,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
            )
        except OSError as exc:
            raise CanvasCoreError("canvas_core_unavailable", "Cannot launch canvas core") from exc
        threading.Thread(target=_drain_stderr, args=(process,), daemon=True).start()
        return _Child(process)

    def _acquire(self, timeout_seconds: float, *, deadline: float | None = None) -> _Child:
        wait_until = time.monotonic() + timeout_seconds if deadline is None else deadline
        with self._condition:
            while True:
                if self._closed:
                    raise CanvasCoreError("canvas_core_unavailable", "Canvas core pool is closed")
                if self._idle:
                    return self._idle.pop()
                if self._total < self.size:
                    self._total += 1
                    break
                remaining = wait_until - time.monotonic()
                if remaining <= 0:
                    if deadline is not None:
                        raise CanvasCoreError("canvas_core_timeout", "Canvas core call timed out")
                    raise CanvasCoreError("canvas_core_busy", "Canvas core pool is busy")
                self._waiting += 1
                try:
                    self._condition.wait(remaining)
                finally:
                    self._waiting -= 1
        try:
            child = self._spawn()
        except BaseException:
            with self._condition:
                self._total -= 1
                self._condition.notify_all()
            raise
        with self._condition:
            closed = self._closed
            if not closed:
                self._children.add(child)
        if closed:
            child.close()
            with self._condition:
                self._total -= 1
                self._condition.notify_all()
            raise CanvasCoreError("canvas_core_unavailable", "Canvas core pool is closed")
        return child

    def _release(self, child: _Child, *, discard: bool) -> None:
        with self._condition:
            discard = discard or self._closed
            if not discard:
                self._idle.append(child)
                self._condition.notify_all()
                return
        # Retiring a process must not hold the pool mutex.
        child.close()
        with self._condition:
            self._children.discard(child)
            self._total -= 1
            self._discards += 1
            self._condition.notify_all()

    def _exchange(self, child: _Child, op: str, payload: dict, timeout_seconds: float) -> Any:
        process = child.process
        assert process.stdin is not None and process.stdout is not None
        request_id = str(uuid.uuid4())
        request = (json.dumps({"id": request_id, "op": op, "payload": payload}) + "\n").encode()
        deadline = time.monotonic() + timeout_seconds
        write_fd, read_fd = process.stdin.fileno(), process.stdout.fileno()
        os.set_blocking(write_fd, False)
        os.set_blocking(read_fd, False)
        response = bytearray()
        with selectors.DefaultSelector() as selector:
            selector.register(write_fd, selectors.EVENT_WRITE)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    raise CanvasCoreError("canvas_core_timeout", "Canvas core call timed out")
                if request:
                    sent = os.write(write_fd, request)
                    request = request[sent:]
                    if not request:
                        selector.unregister(write_fd)
                        selector.register(read_fd, selectors.EVENT_READ)
                else:
                    chunk = os.read(read_fd, 65536)
                    if not chunk:
                        raise CanvasCoreError("canvas_core_crashed", "Canvas core exited")
                    response.extend(chunk)
                    if b"\n" in chunk:
                        break
        try:
            message = json.loads(response)
            if not isinstance(message, dict) or message.get("id") != request_id:
                raise ValueError("response id mismatch")
            if message.get("ok") is True and "result" in message:
                return message["result"]
            error = message.get("error")
            if (
                message.get("ok") is not False
                or not isinstance(error, dict)
                or not isinstance(error.get("code"), str)
                or not isinstance(error.get("message"), str)
            ):
                raise ValueError("invalid response")
        except (ValueError, UnicodeError) as exc:
            raise CanvasCoreError("canvas_core_protocol", "Invalid canvas core response") from exc
        raise _WorkerError(error["code"], error["message"], details=error.get("details"))

    def call(self, op: str, payload: dict, *, timeout_seconds: float | None = None) -> dict:
        """Call the worker with an optional budget shared by queueing and execution."""
        return self._call(op, payload, any_result=False, timeout_seconds=timeout_seconds)

    def call_value(self, op: str, payload: dict, *, timeout_seconds: float | None = None) -> Any:
        """Like ``call``, but the worker result may be any JSON value (null, bool, ...)."""
        return self._call(op, payload, any_result=True, timeout_seconds=timeout_seconds)

    def _call(
        self, op: str, payload: dict, *, any_result: bool, timeout_seconds: float | None
    ) -> Any:
        started = time.monotonic()
        if timeout_seconds is not None and not timeout_seconds > 0:
            raise ValueError("timeout_seconds must be positive")
        deadline = started + timeout_seconds if timeout_seconds is not None else None
        exchange_timeout = self.call_timeout_seconds
        label = metric_op_label(op)
        acquired = exchange_started = None
        child = None
        discard = True
        try:
            child = self._acquire(exchange_timeout, deadline=deadline)
            acquired = time.monotonic()
            if deadline is not None:
                exchange_timeout = deadline - acquired
                if exchange_timeout <= 0:
                    discard = False
                    raise CanvasCoreError("canvas_core_timeout", "Canvas core call timed out")
            exchange_started = time.monotonic()
            try:
                result = self._exchange(child, op, payload, exchange_timeout)
            except _WorkerError:
                child.calls += 1
                discard = child.calls >= self.max_calls_per_child
                raise
            except (OSError, ValueError) as exc:
                raise CanvasCoreError("canvas_core_crashed", "Canvas core pipe closed") from exc
            if not any_result and not isinstance(result, dict):
                raise CanvasCoreError("canvas_core_protocol", "Invalid canvas core response")
            child.calls += 1
            discard = child.calls >= self.max_calls_per_child
            return result
        except CanvasCoreError as exc:
            count(f"canvas_core.{label}.error.{exc.code}")
            _log_failure(op, exc)
            raise
        finally:
            finished = time.monotonic()
            if child is not None:
                self._release(child, discard=discard)
            observe(f"canvas_core.{label}.ms", (time.monotonic() - started) * 1000)
            if self._observer is not None:
                self._observer(
                    label,
                    (acquired or finished) - started,
                    None if exchange_started is None else finished - exchange_started,
                )

    def warm(self) -> None:
        children = []
        try:
            for _ in range(self.size):
                child = self._acquire(self.call_timeout_seconds)
                children.append(child)
                try:
                    self._exchange(child, "ping", {}, self.call_timeout_seconds)
                except (OSError, ValueError) as exc:
                    raise CanvasCoreError("canvas_core_crashed", "Canvas core pipe closed") from exc
                child.calls += 1
        except BaseException as exc:
            if isinstance(exc, CanvasCoreError):
                _log_failure("ping", exc)
            for child in children:
                self._release(child, discard=True)
            raise
        else:
            for child in children:
                self._release(child, discard=child.calls >= self.max_calls_per_child)

    def close(self) -> None:
        with self._condition:
            self._closed = True
            children = list(self._children)
            self._condition.notify_all()
        # Kill active workers to wake callers; each owner closes its own pipes.
        for child in children:
            try:
                child.process.kill()
            except ProcessLookupError:
                pass
        with self._condition:
            idle, self._idle = self._idle, []
        for child in idle:
            self._release(child, discard=True)


_pool: CanvasCorePool | CanvasCoreClient | None = None
_pool_lock = threading.Lock()


def canvas_core_bundle_path() -> Path:
    default = Path(__file__).resolve().parents[3] / (
        "frontend/dist-canvas-server/canvas-core-worker.mjs"
    )
    return Path(os.environ.get("DRAMACLAW_CANVAS_CORE_BUNDLE", str(default)))


def canvas_core_unavailable_reason() -> str | None:
    url = os.environ.get("DRAMACLAW_CANVAS_CORE_URL", "").strip()
    if url:
        try:
            _normalize_service_url(url)
        except CanvasCoreError as exc:
            return str(exc)
        return None
    if shutil.which("node") is None:
        return "Node.js was not found on PATH."
    bundle = canvas_core_bundle_path()
    if not bundle.is_file():
        return f"Canvas core bundle {bundle} is missing; run `pnpm run build:canvas-server` in frontend/."
    return None


def _normalize_service_url(url: str) -> str:
    from novelvideo.freezone.canvas_core_client import CanvasCoreServiceError, normalize_base_url

    try:
        return normalize_base_url(url)
    except ValueError as exc:
        raise CanvasCoreServiceError(
            "canvas_core_unavailable",
            "DRAMACLAW_CANVAS_CORE_URL is not a valid canvas-core service URL: "
            f"{exc}. Set it to http(s)://host:port, or unset it to use the in-process pool.",
        ) from exc


def get_canvas_core_pool() -> CanvasCorePool | CanvasCoreClient:
    global _pool
    url = os.environ.get("DRAMACLAW_CANVAS_CORE_URL", "").strip()
    with _pool_lock:
        if url:
            from novelvideo.freezone.canvas_core_client import CanvasCoreClient

            base_url = _normalize_service_url(url)
            if (
                not isinstance(_pool, CanvasCoreClient)
                or _pool.base_url != base_url
                or _pool._closed
            ):
                _pool = CanvasCoreClient(base_url)
        elif not isinstance(_pool, CanvasCorePool) or _pool._closed:
            _pool = CanvasCorePool(canvas_core_bundle_path())
        return _pool
