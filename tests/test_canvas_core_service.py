# SPDX-License-Identifier: Elastic-2.0
# Copyright (c) 2026 ClaymoreLab
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict
import hashlib
from http.client import HTTPConnection
import json
import logging
import os
from pathlib import Path
import selectors
import socket
import subprocess
import sys
import threading
import time

import pytest

from canvas_core_requirements import requires_node

WORKER = Path(__file__).resolve().parent / "fixtures/canvas_core_fake_worker.mjs"
WORKER_HASH = hashlib.sha256(WORKER.read_bytes()).hexdigest()
HEALTH_OK = (200, {"ok": True, "protocol_version": 1, "bundle_sha256": WORKER_HASH})
SERVICE = "novelvideo.freezone.canvas_core_service"
PREFIX = "DRAMACLAW_CANVAS_CORE_"
pytestmark = requires_node


def call_body(op="ping", payload=None, **fields):
    return {
        "id": "request-1",
        "op": op,
        "payload": {} if payload is None else payload,
        "timeout_ms": 5000,
        "protocol_version": 1,
        "bundle_sha256": WORKER_HASH,
        **fields,
    }


def request(address, method, path, body=None, headers=None, *, timeout=5, sent=None):
    connection = HTTPConnection(*address, timeout=timeout)
    try:
        connection.request(method, path, body, headers or {})
        if sent is not None:
            sent.set()
        with connection.getresponse() as response:
            return response.status, json.load(response)
    finally:
        connection.close()


def call(address, op="ping", payload=None, *, client_timeout=5, **fields):
    body = json.dumps(call_body(op, payload, **fields))
    return request(address, "POST", "/v1/call", body, timeout=client_timeout)


def result(response):
    status, body = response
    assert status == 200
    assert body == {"id": "request-1", "ok": True, "result": body["result"]}
    return body["result"]


def assert_error(response, status, code, *, request_id="request-1"):
    actual_status, body = response
    assert actual_status == status
    error = body["error"]
    assert body == {"id": request_id, "ok": False, "error": error}
    assert error == {"code": code, "message": error["message"], "details": error["details"]}
    assert isinstance(error["message"], str)
    assert isinstance(error["details"], dict)


@pytest.fixture
def service_module():
    from novelvideo.freezone import canvas_core_service

    return canvas_core_service


@pytest.fixture
def start_server(service_module, monkeypatch):
    monkeypatch.setenv(f"{PREFIX}BUNDLE", str(WORKER))
    servers = []

    def start(**overrides):
        config = service_module.load_config(
            {
                f"{PREFIX}{key}": str(value)
                for key, value in {"PORT": 0, "SLOTS": 1, **overrides}.items()
            }
        )
        server = service_module.build_server(config)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        servers.append((server, thread))
        return server

    yield start
    for server, thread in reversed(servers):
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
        assert not thread.is_alive()


@pytest.fixture
def address(start_server):
    return start_server().server_address


@pytest.fixture
def start_wait(monkeypatch):
    with ThreadPoolExecutor(max_workers=1) as executor:

        def start(server, ms):
            started = threading.Event()
            exchange = server.pool._exchange

            def observed_exchange(child, op, payload, timeout_seconds):
                if op == "wait":
                    started.set()
                return exchange(child, op, payload, timeout_seconds)

            monkeypatch.setattr(server.pool, "_exchange", observed_exchange)
            running = executor.submit(call, server.server_address, "wait", {"ms": ms})
            assert started.wait(3)
            return running

        yield start


def test_success_allows_null_result(address):
    ping = result(call(address))
    assert type(ping["pid"]) is int
    assert ping["pid"] > 0
    assert ping == {"pid": ping["pid"], "count": 1}
    assert result(call(address, "null_result")) is None


@pytest.mark.parametrize(
    "op,payload,expected",
    [
        ("fail", {}, {"code": "bad_input", "message": "bad input", "details": {}}),
        (
            "invalid_request_details",
            {"details": {"field": "x"}},
            {"code": "invalid_request", "message": "invalid request", "details": {"field": "x"}},
        ),
    ],
)
def test_business_error_is_passed_through(address, op, payload, expected):
    assert call(address, op, payload) == (
        200,
        {"id": "request-1", "ok": False, "error": expected},
    )


@pytest.mark.parametrize("body", ["{", "[]", '{"value": NaN}'])
def test_bad_json_body(address, body):
    assert_error(
        request(address, "POST", "/v1/call", body), 400, "invalid_request", request_id=None
    )


@pytest.mark.parametrize("field", ["timeout_ms", "protocol_version"])
def test_missing_field(address, field):
    body = call_body()
    del body[field]
    assert_error(request(address, "POST", "/v1/call", json.dumps(body)), 400, "invalid_request")


@pytest.mark.parametrize(
    "fields", [{"timeout_ms": 0}, {"timeout_ms": True}, {"protocol_version": True}, {"payload": []}]
)
def test_bad_field(address, fields):
    assert_error(call(address, **fields), 400, "invalid_request")


@pytest.mark.parametrize("timeout_ms", [600000, 600001, 10**12])
def test_timeout_ms_upper_bound(address, timeout_ms):
    response = call(address, timeout_ms=timeout_ms)
    if timeout_ms == 600000:
        assert result(response)["count"] == 1
    else:
        assert_error(response, 400, "invalid_request")


@pytest.mark.parametrize("length", [None, "wrong", "-1", "+1"])
def test_missing_or_invalid_content_length(address, length):
    connection = HTTPConnection(*address, timeout=5)
    try:
        connection.putrequest("POST", "/v1/call")
        if length is not None:
            connection.putheader("Content-Length", length)
        connection.endheaders()
        with connection.getresponse() as response:
            assert_error(
                (response.status, json.load(response)), 400, "invalid_request", request_id=None
            )
    finally:
        connection.close()


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/unknown"),
        ("GET", "/v1/call"),
        ("POST", "/healthz"),
        ("POST", "/livez"),
        ("UNRECOGNIZED", "/v1/call"),
    ],
)
def test_unknown_route(address, method, path):
    assert_error(request(address, method, path), 404, "not_found", request_id=None)


def test_version_mismatch_does_not_reach_node(address):
    before = result(call(address))
    assert_error(call(address, protocol_version=2), 409, "canvas_core_version_mismatch")
    assert result(call(address)) == {"pid": before["pid"], "count": 2}


def test_bundle_hash_mismatch_warns_once(address, caplog):
    client_hash = "0" * 64
    with caplog.at_level(logging.WARNING, logger=SERVICE):
        assert result(call(address, bundle_sha256=client_hash))["count"] == 1
    records = [record for record in caplog.records if record.name == SERVICE]
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert client_hash in records[0].getMessage()
    assert WORKER_HASH in records[0].getMessage()


def test_queue_timeout_does_not_reach_node(start_server, start_wait):
    server = start_server()
    running = start_wait(server, 600)
    started = time.monotonic()
    assert_error(call(server.server_address, timeout_ms=100), 504, "canvas_core_timeout")
    assert time.monotonic() - started < 0.5
    first = result(running.result(timeout=3))
    assert first["count"] == 1
    assert result(call(server.server_address)) == {"pid": first["pid"], "count": 2}


def test_body_read_uses_request_budget(start_server, monkeypatch):
    server = start_server()
    reading_body = threading.Event()
    handler = server.RequestHandlerClass
    parse_request = handler.parse_request

    def observed_parse_request(self):
        parsed = parse_request(self)
        reading_body.set()
        return parsed

    monkeypatch.setattr(handler, "parse_request", observed_parse_request)
    before = result(call(server.server_address))
    reading_body.clear()
    body = json.dumps(call_body(timeout_ms=100)).encode()
    connection = HTTPConnection(*server.server_address, timeout=5)
    try:
        connection.putrequest("POST", "/v1/call")
        connection.putheader("Content-Length", str(len(body)))
        connection.endheaders()
        assert reading_body.wait(3)
        time.sleep(0.25)
        connection.send(body)
        with connection.getresponse() as response:
            assert_error((response.status, json.load(response)), 504, "canvas_core_timeout")
    finally:
        connection.close()
    assert result(call(server.server_address)) == {"pid": before["pid"], "count": 2}


def test_stalled_body_releases_admission(start_server):
    server = start_server(MAX_QUEUED=0)
    server.read_timeout_seconds = 0.3
    address = server.server_address
    before = result(call(address))

    with socket.create_connection(address, timeout=1) as stalled:
        started = time.monotonic()
        stalled.sendall(
            b"POST /v1/call HTTP/1.1\r\nHost: localhost\r\nContent-Length: 100\r\n\r\n"
        )
        time.sleep(0.6)
        assert result(call(address, client_timeout=1)) == {"pid": before["pid"], "count": 2}
        try:
            assert stalled.recv(1) == b""
        except ConnectionResetError:
            pass
        assert time.monotonic() - started < 2


def test_execution_timeout(address):
    before = result(call(address))
    assert_error(call(address, "sleep", timeout_ms=200), 504, "canvas_core_timeout")
    after = result(call(address))
    assert after["pid"] != before["pid"]
    assert after["count"] == 1


@pytest.mark.parametrize("default_timeout_ms", [1, 600000])
def test_request_timeout_ms_is_the_only_execution_budget(start_server, default_timeout_ms):
    address = start_server(DEFAULT_TIMEOUT_MS=default_timeout_ms).server_address
    assert result(call(address, "wait", {"ms": 300}, timeout_ms=2000))["count"] == 1
    assert_error(
        call(address, "wait", {"ms": 300}, timeout_ms=100), 504, "canvas_core_timeout"
    )


def test_busy_by_count_does_not_reach_node(start_server, start_wait):
    server = start_server(MAX_QUEUED=0)
    running = start_wait(server, 500)
    assert_error(call(server.server_address), 429, "canvas_core_busy", request_id=None)
    first = result(running.result(timeout=3))
    assert first["count"] == 1
    wait_for_idle(server.server_address)
    assert result(call(server.server_address)) == {"pid": first["pid"], "count": 2}


def test_busy_by_bytes_does_not_reach_node(start_server, start_wait):
    server = start_server(MAX_PENDING_BYTES=300)
    before = result(call(server.server_address))
    wait_for_idle(server.server_address)
    assert_error(
        call(server.server_address, payload={"text": "x" * 300}),
        429,
        "canvas_core_busy",
        request_id=None,
    )
    running = start_wait(server, 500)
    assert_error(
        call(server.server_address),
        429,
        "canvas_core_busy",
        request_id=None,
    )
    assert result(running.result(timeout=3)) == {"pid": before["pid"], "count": 2}
    wait_for_idle(server.server_address)
    assert result(call(server.server_address)) == {"pid": before["pid"], "count": 3}


def test_busy_by_count_returns_json_for_large_body(start_server, start_wait):
    server = start_server(MAX_QUEUED=0)
    running = start_wait(server, 1500)
    assert_error(
        call(server.server_address, payload={"blob": "x" * 1_000_000}, client_timeout=10),
        429,
        "canvas_core_busy",
        request_id=None,
    )
    assert result(running.result(timeout=3))["count"] == 1


def test_busy_by_bytes_returns_json_for_large_body(start_server):
    server = start_server(MAX_PENDING_BYTES=300)
    assert_error(
        call(server.server_address, payload={"blob": "x" * 1_000_000}, client_timeout=10),
        429,
        "canvas_core_busy",
        request_id=None,
    )


def test_internal_error_returns_json_logs_traceback_and_releases_admission(
    start_server, monkeypatch, caplog
):
    server = start_server(MAX_QUEUED=0)
    error = RuntimeError("boom")

    def fail_call(op, payload, *, timeout_seconds):
        raise error

    with monkeypatch.context() as patch, caplog.at_level(logging.ERROR, logger=SERVICE):
        patch.setattr(server.pool, "call_value", fail_call)
        assert_error(call(server.server_address), 500, "internal_error")

    assert any(
        record.name == SERVICE
        and record.levelno == logging.ERROR
        and record.exc_info
        and record.exc_info[1] is error
        and record.exc_info[2] is not None
        for record in caplog.records
    )
    wait_for_idle(server.server_address)
    assert result(call(server.server_address))["count"] == 1


@pytest.mark.parametrize(
    "op,code", [("crash", "canvas_core_crashed"), ("garbage", "canvas_core_protocol")]
)
def test_worker_failure_is_not_retried(address, op, code):
    before = result(call(address))
    assert_error(call(address, op), 502, code)
    after = result(call(address))
    assert after["pid"] != before["pid"]
    assert after["count"] == 1


def test_healthz(address):
    assert request(address, "GET", "/healthz") == HEALTH_OK
    assert result(call(address))["count"] == 2


def test_healthz_uses_recent_call_while_worker_is_busy(start_server, start_wait):
    server = start_server()
    address = server.server_address
    before = result(call(address))
    running = start_wait(server, 1500)

    started = time.monotonic()
    assert request(address, "GET", "/healthz", timeout=2) == HEALTH_OK
    assert time.monotonic() - started < 0.5
    assert result(running.result(timeout=3)) == {"pid": before["pid"], "count": 2}


def test_healthz_times_out_while_busy_without_recent_call(start_server, start_wait):
    server = start_server()
    server.health_fresh_seconds = 0.2
    server.health_ping_timeout_seconds = 0.3
    running = start_wait(server, 2000)

    started = time.monotonic()
    status, _ = request(server.server_address, "GET", "/healthz", timeout=3)
    assert status == 503
    assert time.monotonic() - started < 1.0
    assert result(running.result(timeout=3))["count"] == 1


def test_livez_ok_while_all_slots_busy_and_healthz_fails(start_server, start_wait, monkeypatch):
    server = start_server()
    server.health_fresh_seconds = 0.2
    server.health_ping_timeout_seconds = 0.3
    address = server.server_address
    running = start_wait(server, 2000)
    status, _ = request(address, "GET", "/healthz", timeout=3)
    assert status == 503

    exchange = server.pool._exchange
    exchanges = 0

    def count_exchange(child, op, payload, timeout_seconds):
        nonlocal exchanges
        exchanges += 1
        return exchange(child, op, payload, timeout_seconds)

    monkeypatch.setattr(server.pool, "_exchange", count_exchange)
    for _ in range(5):
        started = time.monotonic()
        assert request(address, "GET", "/livez") == (200, {"ok": True})
        assert time.monotonic() - started < 0.5
    assert exchanges == 0
    assert result(running.result(timeout=3))["count"] == 1


def test_livez_ok_at_in_flight_limit(start_server, start_wait):
    server = start_server(SLOTS=1, MAX_QUEUED=0)
    address = server.server_address
    running = start_wait(server, 1500)
    assert_error(call(address), 429, "canvas_core_busy", request_id=None)
    assert request(address, "GET", "/livez") == (200, {"ok": True})
    assert result(running.result(timeout=3))["count"] == 1


def test_livez_ok_at_pending_bytes_limit(start_server):
    address = start_server(MAX_PENDING_BYTES=0).server_address
    assert_error(call(address), 429, "canvas_core_busy", request_id=None)
    assert request(address, "GET", "/livez") == (200, {"ok": True})


def test_healthz_pings_for_each_request_with_zero_freshness(start_server):
    server = start_server()
    server.health_fresh_seconds = 0
    address = server.server_address
    assert request(address, "GET", "/healthz") == HEALTH_OK
    assert request(address, "GET", "/healthz") == HEALTH_OK
    assert result(call(address))["count"] == 3


def test_healthz_shares_one_queued_ping_while_worker_is_busy(start_server, start_wait, monkeypatch):
    server = start_server()
    server.health_fresh_seconds = 0
    server.health_ping_timeout_seconds = 0.5
    address = server.server_address
    running = start_wait(server, 1500)
    pool_call = server.pool.call_value
    lock = threading.Lock()
    active_pings = peak_pings = 0

    def count_pings(op, payload, *, timeout_seconds):
        nonlocal active_pings, peak_pings
        if op != "ping":
            return pool_call(op, payload, timeout_seconds=timeout_seconds)
        with lock:
            active_pings += 1
            peak_pings = max(peak_pings, active_pings)
        try:
            return pool_call(op, payload, timeout_seconds=timeout_seconds)
        finally:
            with lock:
                active_pings -= 1

    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=5) as executor:
        patch.setattr(server.pool, "call_value", count_pings)
        started = time.monotonic()
        checks = [
            executor.submit(request, address, "GET", "/healthz", timeout=2.5) for _ in range(5)
        ]
        statuses = [check.result(timeout=3)[0] for check in checks]
        elapsed = time.monotonic() - started

    assert statuses == [503] * 5
    assert elapsed < 1.2
    assert peak_pings == 1
    first = result(running.result(timeout=3))
    assert result(call(address)) == {"pid": first["pid"], "count": first["count"] + 1}


def test_missing_bundle(start_server, monkeypatch, tmp_path):
    monkeypatch.setenv(f"{PREFIX}BUNDLE", str(tmp_path / "missing.mjs"))
    address = start_server().server_address
    assert_error(
        request(address, "GET", "/healthz"), 503, "canvas_core_unavailable", request_id=None
    )
    assert_error(call(address), 503, "canvas_core_unavailable")


def test_config_defaults(service_module):
    assert asdict(service_module.load_config({})) == {
        "host": "127.0.0.1",
        "port": 8790,
        "slots": 2,
        "max_queued": 32,
        "max_pending_bytes": 67108864,
        "shutdown_grace_ms": 20000,
    }


@pytest.mark.parametrize(
    "key,value",
    [
        ("PORT", "bad"),
        ("PORT", "-1"),
        ("PORT", "65536"),
        ("SLOTS", "0"),
        ("MAX_QUEUED", "-1"),
        ("MAX_PENDING_BYTES", "-1"),
        ("SHUTDOWN_GRACE_MS", "-1"),
    ],
)
def test_config_rejects_invalid_values(service_module, key, value):
    name = f"{PREFIX}{key}"
    with pytest.raises(ValueError, match=name):
        service_module.load_config({name: value})


@pytest.mark.parametrize("value", ["0", "bad", "15000"])
def test_config_ignores_retired_default_timeout(service_module, value):
    assert service_module.load_config({f"{PREFIX}DEFAULT_TIMEOUT_MS": value}) == (
        service_module.load_config({})
    )


def subprocess_env(**overrides):
    return {
        **{key: value for key, value in os.environ.items() if not key.startswith(PREFIX)},
        f"{PREFIX}HOST": "127.0.0.1",
        f"{PREFIX}PORT": "0",
        f"{PREFIX}SLOTS": "1",
        f"{PREFIX}BUNDLE": str(WORKER),
        **{f"{PREFIX}{key}": str(value) for key, value in overrides.items()},
    }


@contextmanager
def running_service(**overrides):
    with subprocess.Popen(
        [sys.executable, "-m", SERVICE],
        env=subprocess_env(**overrides),
        stderr=subprocess.PIPE,
        text=True,
    ) as process:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stderr, selectors.EVENT_READ)
                assert selector.select(8), "canvas-core did not log its listening address"
                line = process.stderr.readline()
            assert "canvas-core listening on 127.0.0.1:" in line, line
            address = ("127.0.0.1", int(line.rsplit(":", 1)[1]))
            yield process, address
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


def assert_worker_exited(pid):
    deadline = time.monotonic() + 4
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        assert time.monotonic() < deadline, f"Node worker {pid} survived server shutdown"
        time.sleep(0.02)


def test_module_process_shuts_down_node_children():
    with running_service() as (process, address):
        assert request(address, "GET", "/healthz") == HEALTH_OK
        ping = result(call(address))
        assert ping["count"] == 2
        process.terminate()
        assert process.wait(timeout=5) == 0
    assert_worker_exited(ping["pid"])


@pytest.mark.parametrize(
    "grace_ms,wait_ms", [(None, 1000), (200, 3000)], ids=["default-grace", "short-grace"]
)
def test_module_process_sigterm_handles_in_flight_call(grace_ms, wait_ms):
    overrides = {} if grace_ms is None else {"SHUTDOWN_GRACE_MS": grace_ms}
    with running_service(**overrides) as (process, address):
        ping = result(call(address))
        sent = threading.Event()
        body = json.dumps(call_body("wait", {"ms": wait_ms}))
        with ThreadPoolExecutor(max_workers=1) as executor:
            running = executor.submit(request, address, "POST", "/v1/call", body, sent=sent)
            assert sent.wait(3)
            time.sleep(0.3)
            process.terminate()
            assert process.wait(timeout=10) == 0
            assert_worker_exited(ping["pid"])
            response = running.result(timeout=1)

    if grace_ms is None:
        assert result(response) == {"pid": ping["pid"], "count": 2}
    else:
        assert_error(response, 503, "canvas_core_unavailable")


def test_module_process_sigterm_keeps_livez_for_accepted_connection():
    with running_service() as (process, address), ThreadPoolExecutor(max_workers=1) as executor:
        ping = result(call(address))
        sent = threading.Event()
        body = json.dumps(call_body("wait", {"ms": 1500}))
        running = executor.submit(request, address, "POST", "/v1/call", body, sent=sent)
        assert sent.wait(3)

        connection = HTTPConnection(*address, timeout=5)
        try:
            connection.connect()
            time.sleep(0.3)
            process.terminate()
            time.sleep(0.2)
            connection.request("GET", "/livez")
            with connection.getresponse() as response:
                assert (response.status, json.load(response)) == (200, {"ok": True})
        finally:
            connection.close()

        assert result(running.result(timeout=3)) == {"pid": ping["pid"], "count": 2}
        assert process.wait(timeout=5) == 0


def test_service_keeps_imports_light():
    script = """
import json
import os
import sys
import threading
from urllib.request import Request, urlopen

from novelvideo.freezone.canvas_core_service import build_server, load_config

server = build_server(load_config(os.environ))
thread = threading.Thread(target=server.serve_forever, daemon=True)
thread.start()
base_url = 'http://127.0.0.1:' + str(server.server_address[1])
try:
    with urlopen(base_url + '/healthz', timeout=5) as response:
        health = json.load(response)
    body = json.loads(sys.argv[1])
    assert health == {'ok': True, 'protocol_version': 1, 'bundle_sha256': body['bundle_sha256']}
    with urlopen(Request(base_url + '/v1/call', data=sys.argv[1].encode()), timeout=5) as response:
        ping = json.load(response)
        assert ping['ok'] is True and ping['result']['count'] == 2
finally:
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()
print(json.dumps(sorted(sys.modules)))
"""
    process = subprocess.run(
        [sys.executable, "-c", script, json.dumps(call_body())],
        env=subprocess_env(),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert process.returncode == 0, process.stderr
    modules = set(json.loads(process.stdout))
    forbidden = {
        "novelvideo.api",
        "novelvideo.chat",
        "novelvideo.agents",
        "novelvideo.workflows",
        "novelvideo.generators",
        "novelvideo.services",
        "novelvideo.storage",
        "novelvideo.models",
        "novelvideo.config",
        "novelvideo.task_jobs",
        "novelvideo.task_state",
        "novelvideo.model_gateway_runtime",
        "novelvideo.task_backend.runners",
        "novelvideo.task_backend.client",
        "novelvideo.task_backend.consumer",
        "novelvideo.task_backend.producer",
        "novelvideo.task_backend.run_core",
        "fastapi",
        "starlette",
        "uvicorn",
        "pydantic",
        "pydantic_ai",
        "celery",
        "kombu",
        "redis",
        "sqlalchemy",
        "openai",
        "anthropic",
        "httpx",
        "requests",
        "PIL",
        "numpy",
    }
    assert not {
        module
        for module in modules
        if any(module == prefix or module.startswith(prefix + ".") for prefix in forbidden)
    }
    assert {module for module in modules if module.startswith("novelvideo.task_backend.")} <= {
        "novelvideo.task_backend",
        "novelvideo.task_backend.cancel",
        "novelvideo.task_backend.subprocesses",
    }


METRIC_TYPES = {
    "canvas_core_slots": "gauge",
    "canvas_core_queue_limit": "gauge",
    "canvas_core_pending_request_bytes": "gauge",
    "canvas_core_pending_request_bytes_limit": "gauge",
    "canvas_core_calls_in_progress": "gauge",
    "canvas_core_calls_queued": "gauge",
    "canvas_core_calls_total": "counter",
    "canvas_core_queue_wait_seconds": "histogram",
    "canvas_core_execution_seconds": "histogram",
    "canvas_core_node_workers": "gauge",
    "canvas_core_node_worker_discards_total": "counter",
}
CALL_RESULTS = (
    "ok", "worker_error", "busy", "timeout", "crashed", "protocol", "unavailable",
    "version_mismatch", "invalid_request", "internal_error",
)
BUCKET_LIMITS = (
    "0.005", "0.01", "0.025", "0.05", "0.1", "0.25", "0.5", "1", "2.5", "5", "10",
    "15", "30", "60", "+Inf",
)


def get_metrics(address):
    connection = HTTPConnection(*address, timeout=5)
    try:
        connection.request("GET", "/metrics")
        with connection.getresponse() as response:
            body = response.read().decode("utf-8")
            return response.status, response.getheader("Content-Type"), body
    finally:
        connection.close()


def metric_value(samples, name, **labels):
    return samples[name, tuple(sorted(labels.items()))]


def metric_series(samples, name, label):
    return {
        dict(labels)[label]: value for (metric, labels), value in samples.items() if metric == name
    }


def parse_metrics(body):
    import re

    name_pattern = r"[a-zA-Z_:][a-zA-Z0-9_:]*"
    declaration = re.compile(rf"# (HELP|TYPE) ({name_pattern}) (.+)")
    sample = re.compile(rf"({name_pattern})(?:\{{(.*)\}})?[ \t]+(\S+)")
    label_pattern = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="([^"\\]*)"(?:,[ \t]*|$)')
    expected_labels = {
        "canvas_core_calls_total": {"result"},
        "canvas_core_execution_seconds": {"op"},
    }
    help_text, types, samples, histograms = {}, {}, {}, {}
    for line in body.splitlines():
        if not line:
            continue
        if match := declaration.fullmatch(line):
            directive, family, contents = match.groups()
            declarations = help_text if directive == "HELP" else types
            assert family not in declarations, line
            declarations[family] = contents
            continue

        match = sample.fullmatch(line)
        assert match, line
        name, raw_labels, raw_value = match.groups()
        raw_labels = raw_labels or ""
        matches = list(label_pattern.finditer(raw_labels))
        labels = dict(match.groups() for match in matches)
        assert "".join(match[0] for match in matches) == raw_labels, line
        assert len(labels) == len(matches), line
        key = name, tuple(sorted(labels.items()))
        assert key not in samples, line
        samples[key] = float(raw_value)

        family, suffix = name, ""
        if name not in types:
            family, _, suffix = name.rpartition("_")
            assert types.get(family) == "histogram", line
            assert suffix in {"bucket", "sum", "count"}, line
        else:
            assert types[family] in {"gauge", "counter"}, line
        assert family in help_text, line

        if suffix:
            limit = labels.pop("le") if suffix == "bucket" else None
            buckets = histograms.setdefault((family, tuple(sorted(labels.items()))), [])
            if limit is not None:
                buckets.append((limit, samples[key]))
        assert labels.keys() == expected_labels.get(family, set()), line

    assert help_text.keys() == types.keys()
    for (family, label_pairs), buckets in histograms.items():
        labels = dict(label_pairs)
        assert tuple(limit for limit, _ in buckets) == BUCKET_LIMITS
        counts = [count for _, count in buckets]
        assert counts == sorted(counts)
        assert counts[-1] == metric_value(samples, f"{family}_count", **labels)
        assert metric_value(samples, f"{family}_sum", **labels) >= 0
    return types, samples


def scrape_metrics(address):
    status, _, body = get_metrics(address)
    assert status == 200
    return parse_metrics(body)[1]


def wait_for_metric(address, name, expected):
    deadline = time.monotonic() + 5
    while True:
        samples = scrape_metrics(address)
        actual = metric_value(samples, name)
        if actual == expected:
            return samples
        assert time.monotonic() < deadline, f"{name} remained at {actual}, expected {expected}"
        time.sleep(0.02)


def wait_for_idle(address):
    wait_for_metric(address, "canvas_core_pending_request_bytes", 0)
    return wait_for_metric(address, "canvas_core_calls_in_progress", 0)


def test_metrics_format(start_server):
    address = start_server(SLOTS=2, MAX_QUEUED=3, MAX_PENDING_BYTES=4096).server_address
    assert_error(request(address, "POST", "/metrics"), 404, "not_found", request_id=None)

    status, content_type, body = get_metrics(address)
    assert status == 200
    assert content_type == "text/plain; version=0.0.4; charset=utf-8"
    types, samples = parse_metrics(body)
    assert types == METRIC_TYPES
    assert metric_series(samples, "canvas_core_calls_total", "result") == dict.fromkeys(
        CALL_RESULTS, 0
    )
    assert metric_value(samples, "canvas_core_slots") == 2
    assert metric_value(samples, "canvas_core_queue_limit") == 3
    assert metric_value(samples, "canvas_core_pending_request_bytes_limit") == 4096


def test_metrics_call_results_and_histograms(start_server, start_wait):
    server = start_server(SLOTS=1, MAX_QUEUED=0)
    address = server.server_address
    result(call(address))
    wait_for_idle(address)
    assert_error(call(address, "fail"), 200, "bad_input")
    wait_for_idle(address)
    running = start_wait(server, 1500)
    assert_error(call(address), 429, "canvas_core_busy", request_id=None)
    result(running.result(timeout=3))
    wait_for_idle(address)
    assert_error(call(address, "sleep", timeout_ms=300), 504, "canvas_core_timeout")
    wait_for_idle(address)
    assert_error(call(address, "crash"), 502, "canvas_core_crashed")
    wait_for_idle(address)
    assert_error(call(address, protocol_version=2), 409, "canvas_core_version_mismatch")
    wait_for_idle(address)
    body = call_body()
    del body["op"]
    assert_error(request(address, "POST", "/v1/call", json.dumps(body)), 400, "invalid_request")

    wait_for_idle(address)
    samples = scrape_metrics(address)
    expected = dict.fromkeys(CALL_RESULTS, 0)
    expected.update(
        ok=2, worker_error=1, busy=1, timeout=1, crashed=1, version_mismatch=1, invalid_request=1
    )
    assert metric_series(samples, "canvas_core_calls_total", "result") == expected
    assert metric_value(samples, "canvas_core_queue_wait_seconds_count") == 5
    counts = metric_series(samples, "canvas_core_execution_seconds_count", "op")
    assert counts == {"ping": 1, "other": 4}
    assert metric_value(samples, "canvas_core_execution_seconds_sum", op="other") >= 1.5
    bucket = "canvas_core_execution_seconds_bucket"
    assert metric_value(samples, bucket, op="other", le="1") < metric_value(
        samples, bucket, op="other", le="2.5"
    )


def test_metrics_gauges_during_and_after_calls(start_server, start_wait):
    server = start_server(SLOTS=1, MAX_QUEUED=2)
    address = server.server_address
    running = start_wait(server, 1500)
    with ThreadPoolExecutor(max_workers=1) as executor:
        queued = executor.submit(call, address, "wait", {"ms": 10})
        samples = wait_for_metric(address, "canvas_core_calls_queued", 1)
        assert metric_value(samples, "canvas_core_calls_in_progress") == 1
        assert metric_value(samples, "canvas_core_pending_request_bytes") > 0
        result(running.result(timeout=3))
        result(queued.result(timeout=3))

    samples = wait_for_metric(address, "canvas_core_pending_request_bytes", 0)
    assert metric_value(samples, "canvas_core_calls_in_progress") == 0
    assert metric_value(samples, "canvas_core_calls_queued") == 0
    assert metric_value(samples, "canvas_core_queue_wait_seconds_sum") > 0.5
    assert metric_value(samples, "canvas_core_queue_wait_seconds_count") == 2


def test_metrics_queue_timeout_has_no_execution_observation(start_server, start_wait):
    server = start_server(SLOTS=1, MAX_QUEUED=2)
    address = server.server_address
    running = start_wait(server, 1500)
    assert_error(call(address, timeout_ms=300), 504, "canvas_core_timeout")
    result(running.result(timeout=3))

    samples = scrape_metrics(address)
    assert metric_value(samples, "canvas_core_calls_total", result="timeout") == 1
    assert metric_value(samples, "canvas_core_queue_wait_seconds_count") == 2
    counts = metric_series(samples, "canvas_core_execution_seconds_count", "op")
    assert sum(counts.values()) == 1


def test_metrics_node_workers_and_discards(start_server):
    server = start_server(SLOTS=2)
    address = server.server_address
    workers = "canvas_core_node_workers"
    discards = "canvas_core_node_worker_discards_total"
    assert metric_value(scrape_metrics(address), workers) == 0

    server.pool.warm()
    samples = scrape_metrics(address)
    assert metric_value(samples, workers) == 2
    assert metric_value(samples, discards) == 0

    assert_error(call(address, "crash"), 502, "canvas_core_crashed")
    samples = scrape_metrics(address)
    assert metric_value(samples, workers) == 1
    assert metric_value(samples, discards) == 1

    server.pool.warm()
    samples = scrape_metrics(address)
    assert metric_value(samples, workers) == 2
    assert metric_value(samples, discards) == 1


def test_metrics_bypasses_full_pool(start_server, start_wait, monkeypatch):
    server = start_server(SLOTS=1, MAX_QUEUED=0)
    server.health_fresh_seconds = 0
    address = server.server_address
    running = start_wait(server, 2000)
    exchange = server.pool._exchange
    exchanges = 0

    def count_exchange(child, op, payload, timeout_seconds):
        nonlocal exchanges
        exchanges += 1
        return exchange(child, op, payload, timeout_seconds)

    monkeypatch.setattr(server.pool, "_exchange", count_exchange)
    for _ in range(5):
        started = time.monotonic()
        status, _, _ = get_metrics(address)
        assert status == 200
        assert time.monotonic() - started < 1
    assert exchanges == 0
    assert_error(call(address), 429, "canvas_core_busy", request_id=None)
    result(running.result(timeout=3))


def test_metrics_unknown_ops_have_bounded_cardinality(start_server):
    from novelvideo.freezone import agent_canvas_metrics

    address = start_server(MAX_QUEUED=1000).server_address

    def metric_sizes(samples):
        return (
            len(samples),
            sum(key.startswith("canvas_core.") for key in agent_canvas_metrics.metrics_snapshot()),
            sum(
                key.startswith("canvas_core.")
                for key in agent_canvas_metrics.observations_snapshot()
            ),
        )

    assert result(call(address, "unknown-first")) == {}
    before = metric_sizes(scrape_metrics(address))
    for index in range(1000):
        assert result(call(address, f"unknown-{index}")) == {}
    samples = scrape_metrics(address)
    assert metric_sizes(samples) == before
    assert metric_value(samples, "canvas_core_execution_seconds_count", op="other") == 1001


def test_metrics_excludes_health_pings(start_server):
    server = start_server()
    server.health_fresh_seconds = 0
    address = server.server_address
    for _ in range(3):
        assert request(address, "GET", "/healthz") == HEALTH_OK

    samples = scrape_metrics(address)
    assert metric_series(samples, "canvas_core_calls_total", "result") == dict.fromkeys(
        CALL_RESULTS, 0
    )
    assert metric_value(samples, "canvas_core_queue_wait_seconds_count") == 0
    counts = metric_series(samples, "canvas_core_execution_seconds_count", "op")
    assert all(count == 0 for count in counts.values())


def test_module_process_sigterm_with_active_metrics_scrapes():
    from http.client import HTTPException

    with running_service(SHUTDOWN_GRACE_MS=200) as (process, address):
        result(call(address))
        sent = threading.Event()
        stop = threading.Event()
        scraped = threading.Event()
        body = json.dumps(call_body("wait", {"ms": 3000}))

        def scrape_until_stopped():
            while not stop.is_set():
                try:
                    status, _, _ = get_metrics(address)
                except (OSError, HTTPException):
                    continue
                if status == 200:
                    scraped.set()

        with ThreadPoolExecutor(max_workers=2) as executor:
            running = executor.submit(request, address, "POST", "/v1/call", body, sent=sent)
            scraping = executor.submit(scrape_until_stopped)
            try:
                assert sent.wait(3)
                time.sleep(0.3)
                scraped_before_terminate = scraped.is_set()
                process.terminate()
                assert process.wait(timeout=4.2) == 0
            finally:
                stop.set()
            scraping.result(timeout=6)
            running.result(timeout=1)
        assert scraped_before_terminate, "no metrics scrape succeeded before SIGTERM"


def test_simultaneous_connections_are_all_accepted(start_server):
    from collections import Counter

    server = start_server(SLOTS=2, MAX_QUEUED=500)
    address = server.server_address
    callers = 200
    barrier = threading.Barrier(callers)
    body = json.dumps(call_body("ping", timeout_ms=10000))

    def ping(_):
        barrier.wait(timeout=3)
        connection = HTTPConnection(*address, timeout=10)
        try:
            connection.request("POST", "/v1/call", body)
            with connection.getresponse() as response:
                return response.status, json.load(response)["ok"]
        except OSError as exc:
            return type(exc).__name__
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=callers) as executor:
        outcomes = Counter(executor.map(ping, range(callers)))

    assert outcomes == {(200, True): callers}, outcomes
