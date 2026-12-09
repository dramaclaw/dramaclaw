# SPDX-License-Identifier: Elastic-2.0
# Copyright (c) 2026 ClaymoreLab
"""Contracts for the optional HTTP-backed canvas core."""

import asyncio
from contextlib import ExitStack, closing, contextmanager, suppress
from dataclasses import dataclass
import errno
import hashlib
from http.client import BadStatusLine, HTTPConnection, parse_headers
from http.server import BaseHTTPRequestHandler, HTTPServer
from importlib import import_module
import json
import logging
import re
import socket
from socketserver import BaseRequestHandler, TCPServer
import struct
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from canvas_core_requirements import (
    CANVAS_CORE_BUNDLE,
    requires_canvas_core_bundle,
    requires_node,
)
from novelvideo.freezone import canvas_core_pool
from novelvideo.freezone.canvas_core_pool import CanvasCoreError, CanvasCorePool
from test_canvas_core_service import (
    WORKER,
    call as service_call,
    request as service_request,
    result as service_result,
    running_service,
    subprocess_env,
)
from test_canvas_core_service import start_wait as start_wait

URL_ENV = "DRAMACLAW_CANVAS_CORE_URL"
BUNDLE_ENV = "DRAMACLAW_CANVAS_CORE_BUNDLE"
APP_LOGGER = "novelvideo.api.app"
LOOPBACK = "127.0.0.1"
HEALTH_OK = {"ok": True, "protocol_version": 1, "bundle_sha256": ""}
EMPTY_LABEL_URL = "http://example..invalid:8790"
LONG_LABEL_URL = f"http://{'x' * 64}.invalid:8790"


def _url(address):
    host, port = address
    return f"http://{host}:{port}"


@contextmanager
def _serve(server):
    """Count TCP accepts and bound each wait, including shutdown after an assertion."""
    with server:
        server.timeout = 0.05
        server.socket.settimeout(5)
        ports = []
        get_request = server.get_request

        def record_accept():
            connection, address = get_request()
            connection.settimeout(5)
            ports.append(address[1])
            return connection, address

        server.get_request = record_accept
        stopped = threading.Event()

        def run():
            while not stopped.is_set():
                server.handle_request()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        try:
            yield ports
        finally:
            stopped.set()
            thread.join(timeout=6)
            assert not thread.is_alive(), "test server did not stop"


@pytest.fixture
def real_service(monkeypatch):
    from novelvideo.freezone import canvas_core_service

    monkeypatch.setenv(BUNDLE_ENV, str(WORKER))
    with ExitStack() as servers:

        def start(**overrides):
            config = canvas_core_service.load_config({
                f"DRAMACLAW_CANVAS_CORE_{key}": str(value)
                for key, value in {"HOST": LOOPBACK, "PORT": 0, "SLOTS": 1, **overrides}.items()
            })
            server = canvas_core_service.build_server(config)
            return server, servers.enter_context(_serve(server))

        yield start


@dataclass
class RecordedRequest:
    method: str
    path: str
    body: dict | None
    port: int


@pytest.fixture
def http_stub():
    with ExitStack() as servers:

        def start(reply, *, status=200):
            requests = []

            class Handler(BaseHTTPRequestHandler):
                def respond(self):
                    length = int(self.headers.get("Content-Length", 0))
                    body = json.loads(self.rfile.read(length)) if length else None
                    request = RecordedRequest(self.command, self.path, body, self.client_address[1])
                    requests.append(request)
                    response = reply(request) if callable(reply) else reply
                    if isinstance(response, dict):
                        if body is not None:
                            response = {"id": body["id"], **response}
                        response = json.dumps(response).encode()
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(response)))
                    self.end_headers()
                    self.wfile.write(response)

                do_GET = do_POST = respond

                def log_message(self, format, *args):
                    pass

            server = HTTPServer((LOOPBACK, 0), Handler)
            ports = servers.enter_context(_serve(server))
            return _url(server.server_address), requests, ports

        yield start


@pytest.fixture
def tcp_stub():
    with ExitStack() as servers:

        def start(handle):
            class Handler(BaseRequestHandler):
                def handle(self):
                    handle(self.request)

            server = TCPServer((LOOPBACK, 0), Handler)
            ports = servers.enter_context(_serve(server))
            return _url(server.server_address), ports

        yield start


@pytest.fixture
def raw_stub(tcp_stub):
    def start(*, reset=False, response=None):
        bodies = []

        def handle(connection):
            if reset:
                connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                connection.close()
                return
            with connection.makefile("rb") as stream:
                stream.readline()
                headers = parse_headers(stream)
                bodies.append(json.loads(stream.read(int(headers["Content-Length"]))))
                if response is not None:
                    connection.sendall(response)
                else:
                    # Keep the connection open until the caller times out and closes it.
                    stream.read(1)

        url, ports = tcp_stub(handle)
        return url, bodies, ports

    return start


@pytest.fixture
def closed_url():
    with socket.socket() as listener:
        listener.settimeout(5)
        listener.bind((LOOPBACK, 0))
        listener.listen()
        address = listener.getsockname()
    return _url(address)


@pytest.fixture
def isolated_pool(monkeypatch):
    monkeypatch.setattr(canvas_core_pool, "_pool", None)
    try:
        yield
    finally:
        if canvas_core_pool._pool is not None:
            canvas_core_pool._pool.close()


@pytest.fixture
def client_module():
    from novelvideo.freezone import canvas_core_client

    return canvas_core_client


@pytest.fixture
def make_client(client_module):
    with ExitStack() as clients:

        def make(base_url, **kwargs):
            client = client_module.CanvasCoreClient(base_url, **kwargs)
            clients.callback(client.close)
            return client

        yield make


def _assert_no_address(message, url):
    address = urlsplit(url)
    for part in (url, address.netloc, address.hostname, str(address.port)):
        assert part not in message


def _assert_client_error(error, code, url, reason):
    assert error.code == code
    message = str(error)
    _assert_no_address(message, url)
    assert "canvas-core service" in message.lower()
    assert re.search(reason, message, re.IGNORECASE), message
    assert re.search(
        r"\bnot\b[^.!?]*\brequest\b|\brequest\b[^.!?]*\bnot\b", message, re.IGNORECASE
    ), message
    assert re.search(r"\b(check|verify|inspect)\b", message, re.IGNORECASE), message
    assert re.search(
        r"\b(ask|contact|operator|admin\w*|maintainer|operates|support)\b",
        message,
        re.IGNORECASE,
    ), message


def _remote_failure_record(caplog, client_module):
    records = [record for record in caplog.records if record.name == client_module.__name__]
    assert len(records) == 1
    return records[0]


# A. Pool selection.


@pytest.mark.parametrize("value", [None, "", " \t "], ids=["unset", "empty", "whitespace"])
def test_local_pool_selected_without_url(isolated_pool, monkeypatch, value):
    if value is None:
        monkeypatch.delenv(URL_ENV, raising=False)
    else:
        monkeypatch.setenv(URL_ENV, value)

    assert type(canvas_core_pool.get_canvas_core_pool()) is CanvasCorePool


def test_remote_pool_reused_replaced_and_switched(
    isolated_pool, monkeypatch, http_stub, client_module
):
    first_url, requests, ports = http_stub({"ok": True, "result": {}})
    next_url, _, _ = http_stub({"ok": True, "result": {}})
    monkeypatch.setenv(URL_ENV, f"{first_url}/")
    with closing(canvas_core_pool.get_canvas_core_pool()) as first:
        assert isinstance(first, client_module.CanvasCoreClient)
        assert first.base_url == first_url
        assert first.call_timeout_seconds == 15
        assert canvas_core_pool.get_canvas_core_pool() is first

    with pytest.raises(CanvasCoreError) as exc:
        first.call("ping", {})
    assert exc.value.code == "canvas_core_unavailable"
    _assert_no_address(str(exc.value), first_url)
    assert requests == ports == []

    with closing(canvas_core_pool.get_canvas_core_pool()) as replacement:
        assert isinstance(replacement, client_module.CanvasCoreClient)
        assert replacement is not first
        assert replacement.base_url == first_url
        monkeypatch.setenv(URL_ENV, next_url)
        with closing(canvas_core_pool.get_canvas_core_pool()) as changed:
            assert isinstance(changed, client_module.CanvasCoreClient)
            assert changed is not replacement
            assert changed.base_url == next_url
            monkeypatch.delenv(URL_ENV)
            assert type(canvas_core_pool.get_canvas_core_pool()) is CanvasCorePool


@pytest.mark.parametrize(
    "value,reason",
    [
        pytest.param("ftp://127.0.0.1:1", r"scheme|http", id="scheme"),
        pytest.param("http://", r"host", id="missing-host"),
        pytest.param("127.0.0.1:8790", r"scheme|http", id="missing-scheme"),
        pytest.param("http://127.0.0.1:99999", r"port", id="port"),
        pytest.param("http://user:pw@127.0.0.1:1", r"user|credential|auth", id="userinfo"),
        pytest.param("http://127.0.0.1:1/x", r"path", id="path"),
        pytest.param("http://127.0.0.1:1/?a=1", r"query", id="query"),
        pytest.param("http://127.0.0.1:1/#a", r"fragment", id="fragment"),
    ],
)
def test_invalid_remote_url_fails_every_access(
    isolated_pool, monkeypatch, client_module, value, reason
):
    monkeypatch.setenv(URL_ENV, value)

    messages = []
    for _ in range(2):
        with pytest.raises(client_module.CanvasCoreServiceError) as exc:
            canvas_core_pool.get_canvas_core_pool()
        assert exc.value.code == "canvas_core_unavailable"
        messages.append(str(exc.value))

    messages.append(canvas_core_pool.canvas_core_unavailable_reason())
    for message in messages:
        assert isinstance(message, str)
        assert URL_ENV in message
        assert value not in message
        assert re.search(reason, message, re.IGNORECASE)
        if "@" in value:
            assert "user:pw" not in message
            assert "pw@" not in message


@pytest.mark.parametrize("url", [EMPTY_LABEL_URL, LONG_LABEL_URL], ids=["empty", "too-long"])
def test_idna_invalid_host_is_rejected(client_module, isolated_pool, monkeypatch, url):
    with pytest.raises(ValueError, match=r"(?i)host") as exc:
        client_module.normalize_base_url(url)
    _assert_no_address(str(exc.value), url)

    monkeypatch.setenv(URL_ENV, url)
    reason = canvas_core_pool.canvas_core_unavailable_reason()
    assert isinstance(reason, str)
    assert URL_ENV in reason
    assert "host" in reason.lower()
    _assert_no_address(reason, url)
    with pytest.raises(client_module.CanvasCoreServiceError) as error:
        canvas_core_pool.get_canvas_core_pool()
    assert error.value.code == "canvas_core_unavailable"
    assert str(error.value) == reason
    assert canvas_core_pool._pool is None


@pytest.mark.parametrize("host", ["localhost", LOOPBACK, "[::1]", "a.b", "example.invalid."])
def test_normalize_preserves_valid_hosts(client_module, host):
    assert client_module.normalize_base_url(f"http://{host}/") == f"http://{host}:80"


@pytest.mark.parametrize(
    "method,args",
    [
        pytest.param("call", ("ping", {}), id="call"),
        pytest.param("call_value", ("ping", {}), id="call-value"),
        pytest.param("warm", (), id="warm"),
    ],
)
def test_closed_client_raises_service_error(make_client, client_module, method, args):
    url = "http://example.invalid:8790"
    client = make_client(url)
    client.close()

    with pytest.raises(client_module.CanvasCoreServiceError) as exc:
        getattr(client, method)(*args)

    assert exc.value.code == "canvas_core_unavailable"
    assert "closed" in str(exc.value).lower()
    _assert_no_address(str(exc.value), url)


def test_unavailable_reason_depends_on_selected_mode(monkeypatch, tmp_path, closed_url):
    monkeypatch.setattr(canvas_core_pool.shutil, "which", lambda _: None)
    monkeypatch.setenv(BUNDLE_ENV, str(tmp_path / "missing.mjs"))
    monkeypatch.setenv(URL_ENV, closed_url)
    assert canvas_core_pool.canvas_core_unavailable_reason() is None

    monkeypatch.setenv(URL_ENV, "http://")
    reason = canvas_core_pool.canvas_core_unavailable_reason()
    assert isinstance(reason, str)
    assert URL_ENV in reason

    monkeypatch.delenv(URL_ENV)
    assert canvas_core_pool.canvas_core_unavailable_reason() == "Node.js was not found on PATH."


# B. Existing callers.


@requires_node
@pytest.mark.parametrize(
    "module,attribute",
    [
        pytest.param(
            "novelvideo.api.freezone_confirmation_price",
            "canvas_core_pool.get_canvas_core_pool",
            id="confirmation-price",
        ),
        pytest.param(
            "novelvideo.api.freezone_server_workflow_host",
            "get_canvas_core_pool",
            id="workflow-host",
        ),
        pytest.param(
            "novelvideo.api.freezone_server_workflow_start",
            "get_canvas_core_pool",
            id="workflow-start",
        ),
        pytest.param("novelvideo.freezone.agent_canvas", "get_canvas_core_pool", id="agent-canvas"),
        pytest.param(
            "novelvideo.freezone.canvas_creation", "get_canvas_core_pool", id="canvas-creation"
        ),
        pytest.param(
            "novelvideo.freezone.canvas_core_pool", "get_canvas_core_pool", id="api-startup-import"
        ),
    ],
)
def test_existing_pool_reference_uses_remote_worker(
    isolated_pool, monkeypatch, client_module, real_service, module, attribute
):
    server, ports = real_service()
    monkeypatch.setenv(URL_ENV, _url(server.server_address))
    service_ping = service_result(service_call(server.server_address))

    if module == "novelvideo.freezone.agent_canvas":
        # Match the API's import order so its routes can initialize agent_canvas.
        import_module("novelvideo.api")
    get_pool = import_module(module)
    for name in attribute.split("."):
        get_pool = getattr(get_pool, name)

    client = get_pool()
    assert isinstance(client, client_module.CanvasCoreClient)
    assert client.call("ping", {}) == {"pid": service_ping["pid"], "count": 2}
    assert client.call_value("null_result", {}) is None
    assert client.call_value("bool_result", {}) is True
    assert len(ports) == 4


@requires_node
async def test_describe_project_canvases_uses_remote_worker(
    isolated_pool, monkeypatch, real_service, tmp_path
):
    from novelvideo.freezone import canvas_creation

    server, ports = real_service()
    monkeypatch.setenv(URL_ENV, _url(server.server_address))

    async with asyncio.timeout(10):
        described = await canvas_creation.describe_project_canvases(
            tmp_path, username="alice", chat_canvas_id=None, locale="en"
        )

    assert described == {}
    assert len(ports) == 1


# C. Common local and remote behavior.


@pytest.fixture(params=["local", "remote"])
def worker(request, real_service):
    if request.param == "remote":
        make_client = request.getfixturevalue("make_client")
        server, _ = real_service()
        yield make_client(_url(server.server_address))
    else:
        with closing(CanvasCorePool(WORKER, size=1)) as pool:
            yield pool


@requires_node
def test_worker_error_and_result_semantics(worker):
    with pytest.raises(CanvasCoreError) as exc:
        worker.call("fail", {})
    assert isinstance(exc.value, canvas_core_pool._WorkerError)
    assert exc.value.code == "bad_input"
    assert str(exc.value) == "bad input"
    assert exc.value.details == {}
    assert type(worker.call("ping", {})["count"]) is int

    details = {"unavailable_actions": [{"index": 1}]}
    with pytest.raises(CanvasCoreError) as exc:
        worker.call("invalid_request_details", {"details": details})
    assert isinstance(exc.value, canvas_core_pool._WorkerError)
    assert exc.value.code == "invalid_request"
    assert str(exc.value) == "invalid request"
    assert exc.value.details == details
    assert type(worker.call("ping", {})["count"]) is int

    assert worker.call_value("null_result", {}) is None
    with pytest.raises(CanvasCoreError) as exc:
        worker.call("null_result", {})
    assert exc.value.code == "canvas_core_protocol"
    assert type(worker.call("ping", {})["count"]) is int

    with pytest.raises(ValueError):
        worker.call("ping", {}, timeout_seconds=0)


# D. HTTP requests and service errors.


@pytest.mark.parametrize(
    "status,code",
    [
        (429, "canvas_core_busy"),
        (504, "canvas_core_timeout"),
        (409, "canvas_core_version_mismatch"),
        (502, "canvas_core_crashed"),
        (502, "canvas_core_protocol"),
        (503, "canvas_core_unavailable"),
        (500, "internal_error"),
    ],
)
def test_non_200_service_error_preserves_code_and_details(
    http_stub, make_client, client_module, status, code
):
    url, requests, ports = http_stub(
        {"ok": False, "error": {"code": code, "message": "service said so", "details": {"k": 1}}},
        status=status,
    )

    with pytest.raises(CanvasCoreError) as exc:
        make_client(url).call("ping", {})

    assert exc.value.code == code
    assert exc.value.details == {"k": 1}
    message = str(exc.value)
    assert "service said so" in message
    assert "canvas-core service" in message
    _assert_no_address(message, url)
    assert type(exc.value) is client_module.CanvasCoreServiceError
    assert len(requests) == len(ports) == 1


def test_http_400_invalid_request_is_protocol_error(http_stub, make_client, client_module):
    url, requests, ports = http_stub(
        {
            "ok": False,
            "error": {
                "code": "invalid_request",
                "message": "payload must be an object",
                "details": {"k": 1},
            },
        },
        status=400,
    )

    with pytest.raises(CanvasCoreError) as exc:
        make_client(url).call("ping", {})

    _assert_client_error(exc.value, "canvas_core_protocol", url, "payload must be an object")
    assert exc.value.details == {"k": 1}
    assert type(exc.value) is client_module.CanvasCoreServiceError
    assert len(requests) == len(ports) == 1


def test_real_service_rejected_envelope_is_protocol_error(real_service, make_client):
    server, ports = real_service()
    url = _url(server.server_address)

    with pytest.raises(CanvasCoreError) as exc:
        # The client serializes the list and the service rejects it before dispatch.
        make_client(url).call("ping", [])

    _assert_client_error(exc.value, "canvas_core_protocol", url, "Missing or invalid request field")
    assert len(ports) == 1


@requires_node
def test_http_200_invalid_request_preserves_worker_error(real_service, make_client, client_module):
    server, ports = real_service()
    client = make_client(_url(server.server_address))
    details = {"k": 1}

    with pytest.raises(CanvasCoreError) as exc:
        client.call("invalid_request_details", {"details": details})

    assert exc.value.code == "invalid_request"
    assert str(exc.value) == "invalid request"
    assert exc.value.details == details
    assert isinstance(exc.value, canvas_core_pool._WorkerError)
    assert isinstance(exc.value, client_module.CanvasCoreServiceError)
    assert len(ports) == 1


def test_http_200_business_error_preserves_message_with_service_address(http_stub, make_client):
    def reply(_request):
        return {"ok": False, "error": {"code": "invalid_request", "message": message}}

    url, _, _ = http_stub(reply)
    address = urlsplit(url)
    message = f"node {address.port} on {address.hostname} is invalid"

    with pytest.raises(canvas_core_pool._WorkerError) as exc:
        make_client(url).call("ping", {})

    assert str(exc.value) == message


@pytest.mark.parametrize(
    "status,code",
    [
        pytest.param(None, "canvas_core_unavailable", id="refused"),
        pytest.param(503, "canvas_core_unavailable", id="service-error"),
        pytest.param(200, "invalid_request", id="business-error"),
        pytest.param(429, "canvas_core_busy", id="busy"),
        pytest.param(400, "canvas_core_protocol", id="invalid-envelope"),
        pytest.param(None, "canvas_core_timeout", id="read-timeout"),
    ],
)
def test_failed_remote_call_logs_once_at_local_pool_level(
    status, code, closed_url, http_stub, raw_stub, make_client, client_module, caplog, monkeypatch
):
    url = closed_url
    reply_code = "invalid_request" if status == 400 else code
    if status is not None:
        url, _, _ = http_stub(
            {"ok": False, "error": {"code": reply_code, "message": "service said so"}},
            status=status,
        )
    elif code == "canvas_core_timeout":
        url, _, _ = raw_stub()
        monkeypatch.setattr(client_module, "RESPONSE_GRACE_SECONDS", 0.2)
    client = make_client(url)
    call = client.call_value if status == 200 else client.call
    kwargs = {"timeout_seconds": 0.2} if code == "canvas_core_timeout" else {}

    with caplog.at_level(logging.DEBUG, logger=""):
        with pytest.raises(CanvasCoreError) as exc:
            call("ping", {}, **kwargs)

    assert exc.value.code == code
    remote_record = _remote_failure_record(caplog, client_module)
    message = remote_record.getMessage()
    assert "op=ping" in message
    assert f"code={code}" in message
    assert f"address={url}" in message
    assert str(exc.value) in message
    _assert_no_address(str(exc.value), url)

    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger=canvas_core_pool.__name__):
        canvas_core_pool._log_failure("ping", exc.value)
    [local_record] = caplog.records
    assert remote_record.levelno == local_record.levelno


def test_request_shape_and_bundle_hash(http_stub, make_client, monkeypatch, tmp_path):
    url, requests, ports = http_stub({"ok": True, "result": {}})
    monkeypatch.setenv(BUNDLE_ENV, str(WORKER))
    client = make_client(url)
    assert client.call("plan", {"a": 1}, timeout_seconds=0.3) == {}
    assert client.call("plan", {"a": 1}) == {}

    monkeypatch.setenv(BUNDLE_ENV, str(tmp_path / "missing.mjs"))
    assert make_client(url).call("plan", {"a": 1}) == {}

    assert len(requests) == len(ports) == 3
    ids = []
    for request, timeout_ms, bundle_hash in zip(
        requests,
        [300, 15000, 15000],
        [hashlib.sha256(WORKER.read_bytes()).hexdigest()] * 2 + [""],
        strict=True,
    ):
        assert (request.method, request.path) == ("POST", "/v1/call")
        assert request.body == {
            "id": request.body["id"],
            "op": "plan",
            "payload": {"a": 1},
            "timeout_ms": timeout_ms,
            "protocol_version": 1,
            "bundle_sha256": bundle_hash,
        }
        assert type(request.body["timeout_ms"]) is int
        assert type(request.body["protocol_version"]) is int
        assert isinstance(request.body["id"], str) and request.body["id"]
        ids.append(request.body["id"])
    assert len(set(ids)) == 3


def test_client_metrics_normalize_unknown_ops(http_stub, make_client):
    from novelvideo.freezone import agent_canvas_metrics

    url, _, _ = http_stub({"ok": True, "result": {}})
    client = make_client(url)

    def snapshots():
        return [
            {key: value for key, value in snapshot.items() if key.startswith("canvas_core.")}
            for snapshot in (
                agent_canvas_metrics.metrics_snapshot(),
                agent_canvas_metrics.observations_snapshot(),
            )
        ]

    before = snapshots()
    assert client.call("unknown-first", {}) == {}
    keys_after_first_call = [snapshot.keys() for snapshot in snapshots()]
    for index in range(1000):
        assert client.call(f"unknown-{index}", {}) == {}

    after = snapshots()
    assert [snapshot.keys() for snapshot in after] == keys_after_first_call
    for previous, current in zip(before, after, strict=True):
        assert not any(
            "unknown-" in key and value != previous.get(key) for key, value in current.items()
        )


@requires_node
@pytest.mark.parametrize(
    "scenario,op,timeout,code",
    [
        ("busy", "ping", 2, "canvas_core_busy"),
        ("sleeping", "sleep", 0.3, "canvas_core_timeout"),
        ("crashing", "crash", 2, "canvas_core_crashed"),
        ("missing-bundle", "ping", 2, "canvas_core_unavailable"),
    ],
    ids=["busy", "execution-timeout", "crash", "missing-bundle"],
)
def test_real_service_errors_are_returned_once(
    real_service,
    make_client,
    client_module,
    start_wait,
    monkeypatch,
    tmp_path,
    scenario,
    op,
    timeout,
    code,
):
    if scenario == "missing-bundle":
        monkeypatch.setenv(BUNDLE_ENV, str(tmp_path / "missing.mjs"))
    server, ports = real_service(**({"MAX_QUEUED": 0} if scenario == "busy" else {}))
    client = make_client(_url(server.server_address))
    if scenario == "busy":
        waiting = start_wait(server, 1500)
    elif scenario == "sleeping":
        assert client.call("ping", {})["count"] == 1

    worker_calls = []
    if scenario == "crashing":
        exchange = server.pool._exchange

        def record_exchange(child, op, payload, timeout_seconds):
            worker_calls.append(op)
            return exchange(child, op, payload, timeout_seconds)

        monkeypatch.setattr(server.pool, "_exchange", record_exchange)

    before = len(ports)
    with pytest.raises(CanvasCoreError) as exc:
        client.call(op, {}, timeout_seconds=timeout)

    # Admission rejects busy requests before decoding the body, so that 429 has a null id.
    assert exc.value.code == code
    assert type(exc.value) is client_module.CanvasCoreServiceError
    assert len(ports) == before + 1
    if scenario == "busy":
        assert service_result(waiting.result(timeout=5))["count"] == 1
    if scenario == "crashing":
        assert worker_calls == ["crash"]


# E. Transport and protocol failures.


def test_refused_connection_is_unavailable(closed_url, make_client, client_module):
    with pytest.raises(CanvasCoreError) as exc:
        make_client(closed_url).call("ping", {}, timeout_seconds=1)

    _assert_client_error(
        exc.value,
        "canvas_core_unavailable",
        closed_url,
        r"ConnectionRefusedError",
    )
    assert type(exc.value) is client_module.CanvasCoreServiceError


def test_reset_connection_is_unavailable(raw_stub, make_client):
    url, _, ports = raw_stub(reset=True)

    with pytest.raises(CanvasCoreError) as exc:
        make_client(url).call("ping", {}, timeout_seconds=1)

    _assert_client_error(exc.value, "canvas_core_unavailable", url, r"connection failed")
    assert len(ports) == 1


@pytest.mark.parametrize(
    "method,args",
    [pytest.param("call", ("ping", {}), id="call"), pytest.param("warm", (), id="warm")],
)
def test_dns_unicode_error_is_unavailable(make_client, client_module, monkeypatch, method, args):
    url = "http://example.invalid:8790"
    client = make_client(url)
    cause = UnicodeError("cannot encode example.invalid")

    def fail_resolution(*args, **kwargs):
        raise cause

    monkeypatch.setattr(client_module.socket, "getaddrinfo", fail_resolution)

    with pytest.raises(client_module.CanvasCoreServiceError) as exc:
        getattr(client, method)(*args)

    assert exc.value.__cause__ is cause
    _assert_client_error(exc.value, "canvas_core_unavailable", url, r"UnicodeError")


def test_connection_error_text_is_logged_without_exposing_it(
    make_client, client_module, monkeypatch, caplog
):
    url = "http://example.invalid:8790"
    marker = "example.invalid certificate mismatch"
    cause = OSError(marker)

    def fail_connection(*args, **kwargs):
        raise cause

    monkeypatch.setattr(client_module, "_connect", fail_connection)
    with caplog.at_level(logging.DEBUG, logger=client_module.__name__):
        with pytest.raises(client_module.CanvasCoreServiceError) as exc:
            make_client(url).call("ping", {})

    assert exc.value.__cause__ is cause
    assert marker not in str(exc.value)
    _assert_client_error(exc.value, "canvas_core_unavailable", url, r"\bOSError\b")
    assert marker in _remote_failure_record(caplog, client_module).getMessage()


def test_bad_status_line_is_logged_without_exposing_it(
    raw_stub, make_client, client_module, caplog
):
    marker = "garbage-status-line"
    url, bodies, ports = raw_stub(response=f"{marker}\r\n\r\n".encode())

    with caplog.at_level(logging.DEBUG, logger=client_module.__name__):
        with pytest.raises(client_module.CanvasCoreServiceError) as exc:
            make_client(url).call("ping", {}, timeout_seconds=1)

    assert isinstance(exc.value.__cause__, BadStatusLine)
    assert marker in str(exc.value.__cause__)
    assert len(bodies) == len(ports) == 1
    assert marker not in str(exc.value)
    _assert_client_error(exc.value, "canvas_core_protocol", url, r"BadStatusLine")
    assert marker in _remote_failure_record(caplog, client_module).getMessage()


def test_silent_connection_times_out_after_grace(raw_stub, make_client, client_module, monkeypatch):
    url, bodies, ports = raw_stub(reset=False)
    client = make_client(url)
    monkeypatch.setattr(client_module, "RESPONSE_GRACE_SECONDS", 0.2)

    started = time.monotonic()
    with pytest.raises(CanvasCoreError) as exc:
        client.call("ping", {}, timeout_seconds=0.2)
    elapsed = time.monotonic() - started

    _assert_client_error(exc.value, "canvas_core_timeout", url, "did not respond")
    assert 0.35 <= elapsed < 5
    assert len(ports) == len(bodies) == 1
    assert bodies[0]["op"] == "ping"
    assert isinstance(exc.value.__cause__, TimeoutError)
    assert str(exc.value.__cause__) not in str(exc.value)
    assert "(TimeoutError)" in str(exc.value)


@pytest.mark.parametrize(
    "status,body",
    [
        pytest.param(200, b"not json", id="not-json"),
        pytest.param(200, b"[]", id="not-an-object"),
        pytest.param(200, {"ok": True}, id="missing-result"),
        pytest.param(200, {"id": "different", "ok": True, "result": {}}, id="wrong-id"),
        pytest.param(
            429,
            {
                "id": "different",
                "ok": False,
                "error": {"code": "canvas_core_busy", "message": "busy", "details": {}},
            },
            id="wrong-id-on-error",
        ),
        pytest.param(200, {"ok": 1, "result": {}}, id="non-boolean-ok"),
        pytest.param(502, b"<html>Bad Gateway</html>", id="html"),
        pytest.param(503, {"ok": True, "result": {}}, id="success-with-error-status"),
        pytest.param(
            200, {"ok": False, "error": {"message": "oops", "details": {}}}, id="missing-code"
        ),
        pytest.param(
            200, {"ok": False, "error": {"code": "oops", "message": 1, "details": {}}},
            id="non-string-message",
        ),
        pytest.param(
            200, {"ok": False, "error": {"code": "oops", "message": "oops", "details": []}},
            id="non-object-details",
        ),
    ],
)
def test_malformed_response_is_protocol_error(http_stub, make_client, client_module, status, body):
    url, requests, ports = http_stub(body, status=status)

    with pytest.raises(CanvasCoreError) as exc:
        make_client(url).call("ping", {}, timeout_seconds=1)

    _assert_client_error(
        exc.value, "canvas_core_protocol", url, r"json|response|protocol|status|mismatch"
    )
    assert type(exc.value) is client_module.CanvasCoreServiceError
    assert len(requests) == len(ports) == 1


# F. Connection lifetime and queue budgets.


@pytest.mark.parametrize(
    "failed_phase,cause,reply,code",
    [
        pytest.param("body", BrokenPipeError("broken pipe"), "busy", "canvas_core_busy", id="body"),
        pytest.param(
            "headers", ConnectionResetError("reset"), "busy", "canvas_core_busy", id="headers"
        ),
        pytest.param(
            "body", OSError(errno.EPROTOTYPE, "send failed"), "busy", "canvas_core_busy",
            id="other-send-oserror",
        ),
        pytest.param(
            "body", BrokenPipeError("broken pipe"), "empty", "canvas_core_unavailable",
            id="no-response",
        ),
        pytest.param(
            "body", BrokenPipeError("broken pipe"), "truncated", "canvas_core_unavailable",
            id="incomplete-response",
        ),
        pytest.param(
            "body", TimeoutError("send timed out"), "busy", "canvas_core_unavailable",
            id="send-timeout",
        ),
        pytest.param(
            "body", BrokenPipeError("broken pipe"), "past-deadline", "canvas_core_unavailable",
            id="expired-deadline",
        ),
    ],
)
def test_send_failure_handles_early_response_without_resending(
    tcp_stub, make_client, client_module, monkeypatch, failed_phase, cause, reply, code
):
    budget = 0.5
    body = b'{"id":null,"ok":false,"error":{"code":"canvas_core_busy","message":"Try again"}}'
    response = (
        b"HTTP/1.1 429 Too Many Requests\r\n"
        + f"Content-Length: {len(body)}\r\n\r\n".encode()
        + body
    )
    response_ready = threading.Event()
    complete = reply in {"busy", "past-deadline"}
    now = time.monotonic()
    if reply == "past-deadline":
        monkeypatch.setattr(client_module, "time", SimpleNamespace(monotonic=lambda: now))

    def handle(connection):
        with connection.makefile("rb") as stream:
            stream.readline()
            parse_headers(stream)
            if reply != "empty":
                connection.sendall(response if complete else response[:-1])
            if not complete:
                connection.shutdown(socket.SHUT_WR)
            response_ready.set()
            if complete:
                # The Content-Length makes the reply complete while the connection is still open.
                with suppress(ConnectionResetError):
                    stream.read(1)

    url, ports = tcp_stub(handle)
    original_send = HTTPConnection.send
    send_attempts = []

    def fail_send(connection, data):
        nonlocal now
        phase = "headers" if data.startswith(b"POST ") else "body"
        send_attempts.append(phase)
        if phase == "headers":
            original_send(connection, data)
        if phase == failed_phase:
            assert response_ready.wait(1), "stub did not finish responding to the request headers"
            if reply == "past-deadline":
                now += budget + client_module.RESPONSE_GRACE_SECONDS + 1
            raise cause

    monkeypatch.setattr(HTTPConnection, "send", fail_send)
    client = make_client(url)
    started = time.monotonic()
    with pytest.raises(client_module.CanvasCoreServiceError) as exc:
        client.call("ping", {}, timeout_seconds=budget)
    elapsed = time.monotonic() - started

    assert len(ports) == 1
    assert send_attempts == (["headers", "body"] if failed_phase == "body" else ["headers"])
    assert elapsed < 1.5
    assert exc.value.code == code
    _assert_no_address(str(exc.value), url)
    if code == "canvas_core_busy":
        assert "Try again" in str(exc.value)
    else:
        assert exc.value.__cause__ is cause


@requires_node
def test_calls_use_distinct_tcp_connections(real_service, make_client):
    server, ports = real_service()
    client = make_client(_url(server.server_address))

    first = client.call("ping", {})
    second = client.call("ping", {})

    assert first["count"] == 1
    assert second == {"pid": first["pid"], "count": 2}
    assert len(ports) == len(set(ports)) == 2


@requires_node
def test_service_queue_timeout_arrives_before_socket_deadline(
    real_service, make_client, client_module, start_wait
):
    server, ports = real_service()
    client = make_client(_url(server.server_address))
    waiting = start_wait(server, 1500)
    assert len(ports) == 1

    started = time.monotonic()
    with pytest.raises(CanvasCoreError) as exc:
        client.call("ping", {}, timeout_seconds=0.3)
    elapsed = time.monotonic() - started

    assert exc.value.code == "canvas_core_timeout"
    assert "did not respond" not in str(exc.value)
    assert client_module.RESPONSE_GRACE_SECONDS == 2
    assert elapsed < 0.3 + client_module.RESPONSE_GRACE_SECONDS
    assert len(ports) == 2
    wait_result = service_result(waiting.result(timeout=5))
    assert wait_result["count"] == 1
    assert client.call("ping", {}) == {"pid": wait_result["pid"], "count": 2}
    assert len(ports) == 3


@requires_node
def test_caller_process_never_spawns_or_falls_back(real_service, closed_url):
    server, ports = real_service()
    script = """
import json
import os
import subprocess
import sys

from novelvideo.freezone.canvas_core_pool import CanvasCoreError, get_canvas_core_pool

popen = subprocess.Popen
spawns = []

def record_popen(*args, **kwargs):
    spawns.append(1)
    return popen(*args, **kwargs)

subprocess.Popen = record_popen

def outcome(pool, op):
    try:
        return pool.call(op, {}, timeout_seconds=2)
    except CanvasCoreError as exc:
        return {"error": exc.code}

first = get_canvas_core_pool()
try:
    results = [outcome(first, "ping"), outcome(first, "fail")]
    os.environ["DRAMACLAW_CANVAS_CORE_URL"] = sys.argv[1]
    second = get_canvas_core_pool()
    try:
        results.append(outcome(second, "ping"))
    finally:
        second.close()
finally:
    first.close()
print(json.dumps({"spawns": len(spawns), "results": results}))
"""
    completed = subprocess.run(
        [sys.executable, "-c", script, closed_url],
        env=subprocess_env(URL=_url(server.server_address)),
        capture_output=True,
        text=True,
        timeout=15,
    )

    assert completed.returncode == 0, completed.stderr
    observed = json.loads(completed.stdout)
    assert observed["spawns"] == 0
    ping, business_error, unavailable = observed["results"]
    assert type(ping["pid"]) is int and ping["pid"] > 0
    assert ping["count"] == 1
    assert business_error == {"error": "bad_input"}
    assert unavailable == {"error": "canvas_core_unavailable"}
    assert len(ports) == 2


# G. Service isolation from the client setting.


@requires_node
def test_service_ignores_remote_url(real_service, monkeypatch, closed_url):
    monkeypatch.setenv(URL_ENV, closed_url)
    server, ports = real_service()

    assert type(server.pool) is CanvasCorePool
    assert service_result(service_call(server.server_address))["count"] == 1
    assert len(ports) == 1

    with running_service(URL=closed_url) as (_, address):
        assert service_request(address, "GET", "/healthz") == (
            200,
            {
                "ok": True,
                "protocol_version": 1,
                "bundle_sha256": hashlib.sha256(WORKER.read_bytes()).hexdigest(),
            },
        )
        assert service_result(service_call(address))["count"] == 2


# H. API startup and shutdown.


def test_warm_version_mismatch_has_no_address_or_log(http_stub, make_client, client_module, caplog):
    url, _, _ = http_stub({**HEALTH_OK, "protocol_version": HEALTH_OK["protocol_version"] + 1})
    client = make_client(url)

    with caplog.at_level(logging.DEBUG, logger=""):
        with pytest.raises(CanvasCoreError) as exc:
            client.warm()

    assert caplog.records == []
    _assert_client_error(exc.value, "canvas_core_version_mismatch", url, r"protocol version")
    assert type(exc.value) is client_module.CanvasCoreServiceError


@pytest.fixture
def api_startup(isolated_pool, monkeypatch, caplog):
    from novelvideo.api import workflow_reads
    from novelvideo.chat.director_auto import coordinator
    from novelvideo.piko import backend
    from novelvideo.ports import registry
    from novelvideo.shared import runtime_env

    app_module = import_module(APP_LOGGER)
    spawns = []

    async def async_noop(**kwargs):
        pass

    def record_popen(*args, **kwargs):
        spawns.append(args)
        raise OSError("unexpected local worker launch")

    def make(url, executor):
        monkeypatch.setenv(URL_ENV, url)
        monkeypatch.setenv(BUNDLE_ENV, str(WORKER))
        monkeypatch.setenv("DRAMACLAW_AGENT_CANVAS_EXECUTOR", executor)
        monkeypatch.delenv("DRAMACLAW_CANVAS_PATCH_PUSH", raising=False)
        monkeypatch.setattr(registry, "ensure_bootstrap", lambda: None)
        lifecycle = SimpleNamespace(on_startup=async_noop, on_shutdown=async_noop)
        monkeypatch.setattr(registry, "get_port", lambda name: {"lifecycle": lifecycle}[name])
        monkeypatch.setattr(coordinator, "resume", async_noop)
        monkeypatch.setattr(coordinator, "shutdown", async_noop)
        monkeypatch.setattr(workflow_reads, "shutdown_workflow_reads", async_noop)
        monkeypatch.setattr(backend, "world_hub", SimpleNamespace(close=async_noop))
        monkeypatch.setattr(app_module, "_start_codex_turn_sweeper", lambda app: None)
        monkeypatch.setattr(app_module, "_start_server_workflow_sweeper", lambda app: None)
        # Any accidental local warm-up reaches the Popen spy, even on a machine without Node.
        monkeypatch.setattr(canvas_core_pool, "shutil", SimpleNamespace(which=lambda _: "node"))
        application = app_module.create_app()
        monkeypatch.setattr(runtime_env, "is_ce_effective", lambda: False)
        monkeypatch.setattr(subprocess, "Popen", record_popen)
        caplog.set_level(logging.WARNING, logger=APP_LOGGER)
        return application, spawns

    return make


def _canvas_startup_warnings(caplog):
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == APP_LOGGER
        and record.levelno == logging.WARNING
        and re.search(r"canvas[ _-]core", record.getMessage(), re.IGNORECASE)
    ]


async def test_api_starts_and_warns_once_when_service_is_unreachable(
    api_startup, closed_url, caplog
):
    app, spawns = api_startup(closed_url, "server")

    async with asyncio.timeout(12):
        async with app.router.lifespan_context(app):
            await app.state.canvas_core_warm_task

    warnings = _canvas_startup_warnings(caplog)
    assert len(warnings) == 1
    assert f"address={closed_url}" in warnings[0]
    assert "code=canvas_core_unavailable" in warnings[0]
    assert re.search(r"connect|refused|unreachable|unavailable", warnings[0], re.IGNORECASE)
    assert spawns == []


async def test_api_remote_warm_warning_includes_connection_cause(
    api_startup, client_module, monkeypatch, caplog
):
    marker = "certificate mismatch for example.invalid"
    url = "http://example.invalid:8790"
    app, spawns = api_startup(url, "browser")

    def fail_connection(*args, **kwargs):
        raise OSError(marker)

    monkeypatch.setattr(client_module, "_connect", fail_connection)
    async with asyncio.timeout(1):
        async with app.router.lifespan_context(app):
            await app.state.canvas_core_warm_task

    [warning] = _canvas_startup_warnings(caplog)
    assert f"address={url}" in warning
    assert "code=canvas_core_unavailable" in warning
    assert "OSError" in warning
    assert marker in warning
    assert spawns == []


async def test_api_probes_health_in_background_with_browser_executor(
    api_startup, http_stub, caplog
):
    received = threading.Event()
    respond = threading.Event()

    def healthy(request):
        received.set()
        assert respond.wait(5), "startup did not complete while the health probe was pending"
        return HEALTH_OK

    url, requests, ports = http_stub(healthy)
    app, spawns = api_startup(url, "browser")

    async with asyncio.timeout(12):
        async with app.router.lifespan_context(app):
            try:
                assert await asyncio.to_thread(received.wait, 3), "health probe was not sent"
                task = app.state.canvas_core_warm_task
                assert not task.done()
            finally:
                respond.set()
            await task

    assert [(record.method, record.path, record.body) for record in requests] == [
        ("GET", "/healthz", None)
    ]
    assert ports == [requests[0].port]
    assert _canvas_startup_warnings(caplog) == []
    assert spawns == []


@pytest.mark.parametrize(
    "url,logged_url",
    [
        pytest.param("http://", "http://", id="missing-host"),
        pytest.param("http://user:pw@127.0.0.1:1", "http://***@127.0.0.1:1", id="userinfo"),
        pytest.param(EMPTY_LABEL_URL, EMPTY_LABEL_URL, id="empty-label"),
        pytest.param(LONG_LABEL_URL, LONG_LABEL_URL, id="long-label"),
    ],
)
async def test_api_invalid_url_warns_once_without_failing_startup(
    api_startup, caplog, url, logged_url
):
    app, spawns = api_startup(url, "server")

    async with asyncio.timeout(12):
        async with app.router.lifespan_context(app):
            assert getattr(app.state, "canvas_core_warm_task", None) is None

    warnings = _canvas_startup_warnings(caplog)
    assert len(warnings) == 1
    assert URL_ENV in warnings[0]
    assert logged_url in warnings[0]
    if "@" in url:
        assert "pw" not in warnings[0]
    assert spawns == []


# I. Canvas creation with the packaged worker.


@requires_canvas_core_bundle
async def test_create_and_describe_canvas_through_real_service(
    isolated_pool, monkeypatch, tmp_path
):
    from novelvideo.freezone import canvas_creation, canvas_store

    def unexpected_popen(*args, **kwargs):
        pytest.fail("canvas creation attempted to launch a caller-side subprocess")

    with running_service(BUNDLE=CANVAS_CORE_BUNDLE) as (_, address), monkeypatch.context() as patch:
        patch.setenv(URL_ENV, _url(address))
        patch.setenv(BUNDLE_ENV, str(CANVAS_CORE_BUNDLE))
        patch.setattr(canvas_core_pool.subprocess, "Popen", unexpected_popen)

        async with asyncio.timeout(20):
            created = await canvas_creation.create_user_canvas(
                tmp_path,
                project_id="proj",
                name="New plan",
                request_id="request-1",
                creator_username="alice",
                locale="en",
                origin=None,
                prepare_payload=lambda payload, existing: payload,
            )
            assert created.status == "created"
            assert created.canvas_id
            saved = canvas_store.read_canvas(tmp_path, created.canvas_id)
            assert saved is not None
            assert saved["metadata"]["display_name"] == "New plan"

            described = await canvas_creation.describe_project_canvases(
                tmp_path, username="alice", chat_canvas_id=None, locale="en"
            )

    assert [row["canvasId"] for row in described["canvases"]] == [created.canvas_id]
