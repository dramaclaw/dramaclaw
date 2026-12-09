# SPDX-License-Identifier: Elastic-2.0
# Copyright (c) 2026 ClaymoreLab
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import hashlib
from http.client import HTTPConnection
import json
import logging
import os
from pathlib import Path
import selectors
import subprocess
import sys
import threading
import time

import pytest

from canvas_core_requirements import requires_node

WORKER = Path(__file__).resolve().parent / "fixtures/canvas_core_fake_worker.mjs"
WORKER_HASH = hashlib.sha256(WORKER.read_bytes()).hexdigest()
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


def request(address, method, path, body=None, headers=None):
    connection = HTTPConnection(*address, timeout=5)
    try:
        connection.request(method, path, body, headers or {})
        with connection.getresponse() as response:
            return response.status, json.load(response)
    finally:
        connection.close()


def call(address, op="ping", payload=None, **fields):
    return request(address, "POST", "/v1/call", json.dumps(call_body(op, payload, **fields)))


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
    [("GET", "/unknown"), ("GET", "/v1/call"), ("POST", "/healthz"), ("UNRECOGNIZED", "/v1/call")],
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


def test_execution_timeout(address):
    before = result(call(address))
    assert_error(call(address, "sleep", timeout_ms=200), 504, "canvas_core_timeout")
    after = result(call(address))
    assert after["pid"] != before["pid"]
    assert after["count"] == 1


def test_busy_by_count_does_not_reach_node(start_server, start_wait):
    server = start_server(MAX_QUEUED=0)
    running = start_wait(server, 500)
    assert_error(call(server.server_address), 429, "canvas_core_busy", request_id=None)
    first = result(running.result(timeout=3))
    assert first["count"] == 1
    assert result(call(server.server_address)) == {"pid": first["pid"], "count": 2}


def test_busy_by_bytes_does_not_reach_node(start_server, start_wait):
    server = start_server(MAX_PENDING_BYTES=300)
    before = result(call(server.server_address))
    assert_error(
        call(server.server_address, payload={"text": "x" * 300}),
        429,
        "canvas_core_busy",
        request_id=None,
    )
    running = start_wait(server, 500)
    body_length = len(json.dumps(call_body()).encode())
    assert_error(
        request(
            server.server_address, "POST", "/v1/call", headers={"Content-Length": str(body_length)}
        ),
        429,
        "canvas_core_busy",
        request_id=None,
    )
    assert result(running.result(timeout=3)) == {"pid": before["pid"], "count": 2}
    assert result(call(server.server_address)) == {"pid": before["pid"], "count": 3}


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
    assert request(address, "GET", "/healthz") == (
        200,
        {"ok": True, "protocol_version": 1, "bundle_sha256": WORKER_HASH},
    )
    assert result(call(address))["count"] == 2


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
        "default_timeout_ms": 15000,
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
        ("DEFAULT_TIMEOUT_MS", "0"),
    ],
)
def test_config_rejects_invalid_values(service_module, key, value):
    name = f"{PREFIX}{key}"
    with pytest.raises(ValueError, match=name):
        service_module.load_config({name: value})


def subprocess_env():
    return {
        **{key: value for key, value in os.environ.items() if not key.startswith(PREFIX)},
        f"{PREFIX}HOST": "127.0.0.1",
        f"{PREFIX}PORT": "0",
        f"{PREFIX}SLOTS": "1",
        f"{PREFIX}BUNDLE": str(WORKER),
    }


def test_module_process_shuts_down_node_children():
    with subprocess.Popen(
        [sys.executable, "-m", SERVICE],
        env=subprocess_env(),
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
            assert request(address, "GET", "/healthz") == (
                200,
                {"ok": True, "protocol_version": 1, "bundle_sha256": WORKER_HASH},
            )
            ping = result(call(address))
            assert ping["count"] == 2
            pids = {ping["pid"]}
            process.terminate()
            assert process.wait(timeout=5) == 0
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()

    deadline = time.monotonic() + 4
    for pid in pids:
        while True:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            assert time.monotonic() < deadline, f"Node worker {pid} survived server shutdown"
            time.sleep(0.02)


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
