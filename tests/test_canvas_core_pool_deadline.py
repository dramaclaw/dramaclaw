# SPDX-License-Identifier: Elastic-2.0
# Copyright (c) 2026 ClaymoreLab
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading
import time

import pytest

from canvas_core_requirements import requires_node
from novelvideo.freezone.canvas_core_pool import CanvasCoreError, CanvasCorePool

WORKER = Path(__file__).parent / "fixtures/canvas_core_fake_worker.mjs"
pytestmark = requires_node


@pytest.fixture
def pool():
    instance = CanvasCorePool(WORKER, size=1, call_timeout_seconds=5)
    try:
        instance.warm()
        yield instance
    finally:
        instance.close()


@pytest.fixture
def start_wait(pool, monkeypatch):
    started = threading.Event()
    exchange = pool._exchange

    def observed_exchange(child, op, payload, timeout_seconds):
        if op == "wait":
            started.set()
        return exchange(child, op, payload, timeout_seconds)

    monkeypatch.setattr(pool, "_exchange", observed_exchange)

    with ThreadPoolExecutor(max_workers=1) as executor:
        def submit(ms, **kwargs):
            future = executor.submit(pool.call, "wait", {"ms": ms}, **kwargs)
            assert started.wait(2)
            return future

        yield submit


def test_queue_expiry_does_not_send_request(pool, start_wait):
    running = start_wait(600, timeout_seconds=5)
    started = time.monotonic()
    with pytest.raises(CanvasCoreError) as error:
        pool.call("ping", {}, timeout_seconds=0.1)
    assert error.value.code == "canvas_core_timeout"
    assert time.monotonic() - started < 0.5

    result = running.result(timeout=2)
    assert result["count"] == 2
    assert pool.call("ping", {}) == {"pid": result["pid"], "count": 3}


def test_execution_expiry_discards_child(pool):
    before = pool.call("ping", {})
    started = time.monotonic()
    with pytest.raises(CanvasCoreError) as error:
        pool.call_value("sleep", {}, timeout_seconds=0.2)
    assert error.value.code == "canvas_core_timeout"
    assert time.monotonic() - started < 1.5
    after = pool.call("ping", {})
    assert after["pid"] != before["pid"]
    assert after["count"] == 1


def test_queue_and_execution_share_budget(pool, start_wait):
    running = start_wait(300, timeout_seconds=5)
    with pytest.raises(CanvasCoreError) as error:
        pool.call("wait", {"ms": 400}, timeout_seconds=0.5)
    assert error.value.code == "canvas_core_timeout"

    result = running.result(timeout=2)
    after = pool.call("ping", {})
    assert after["pid"] != result["pid"]
    assert after["count"] == 1


def test_expiry_after_acquire_keeps_child(pool, monkeypatch):
    before = pool.call("ping", {})
    acquire = pool._acquire

    def delayed_acquire(*args, **kwargs):
        child = acquire(*args, **kwargs)
        time.sleep(0.1)
        return child

    with monkeypatch.context() as patch:
        patch.setattr(pool, "_acquire", delayed_acquire)
        with pytest.raises(CanvasCoreError) as error:
            pool.call("ping", {}, timeout_seconds=0.05)
    assert error.value.code == "canvas_core_timeout"
    assert pool.call("ping", {}) == {"pid": before["pid"], "count": 3}


def test_default_queue_expiry_is_busy(pool, start_wait):
    running = start_wait(600)
    pool.call_timeout_seconds = 0.05
    with pytest.raises(CanvasCoreError) as error:
        pool.call("ping", {})
    assert error.value.code == "canvas_core_busy"
    assert running.result(timeout=2)["count"] == 2


@pytest.mark.parametrize("method", ["call", "call_value"])
@pytest.mark.parametrize("timeout_seconds", [0, -1])
def test_nonpositive_timeout_raises_value_error(pool, method, timeout_seconds):
    with pytest.raises(ValueError):
        getattr(pool, method)("ping", {}, timeout_seconds=timeout_seconds)
