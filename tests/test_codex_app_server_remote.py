import json
import os
import socket
import stat
from contextlib import contextmanager
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace

import portalocker
import pytest
from openai_codex import Codex, CodexConfig
from websockets.sync.server import serve

from novelvideo.chat import codex_app_server as server

URL = "DRAMACLAW_CODEX_APP_SERVER_URL"
TOKEN = "DRAMACLAW_CODEX_APP_SERVER_TOKEN_FILE"
DRAIN = "Codex App Server is applying new Agent configuration; retry shortly"
UNREACHABLE = (
    "Codex App Server service is unreachable. It runs as a separate service that the API does "
    "not start; the service operator must start or restore it, then retry."
)


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    monkeypatch.delenv(URL, raising=False)
    monkeypatch.delenv(TOKEN, raising=False)
    monkeypatch.setenv("NOVELVIDEO_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(server, "_control_dir", lambda: tmp_path)


@pytest.fixture
def config(tmp_path):
    binary = tmp_path / "codex"
    binary.touch()
    return CodexConfig(
        codex_bin=str(binary),
        env={"CODEX_HOME": str(tmp_path / "home"), "DRAMACLAW_CODEX_GATEWAY_BASE_URL": "http://gw"},
        config_overrides=("a=1",),
    )


@pytest.fixture
def local_args(config):
    return dict(
        codex_bin=Path(config.codex_bin),
        codex_home=Path(config.env["CODEX_HOME"]),
        config_overrides=("a=1", "b=2"),
        env={"LANG": "C", "UNRELATED": "excluded"},
    )


def test_local_spawn_contract(monkeypatch, local_args):
    runtime = server._SharedCodexRuntime()
    states = iter([server._SocketState.ABSENT, server._SocketState.READY])
    monkeypatch.setattr(runtime, "_probe_socket", lambda *a, **kw: next(states))
    calls = []

    def spawn(argv, *, cwd, env, **kwargs):
        calls.append((argv, cwd, env))
        return SimpleNamespace(pid=os.getpid(), poll=lambda: None)

    monkeypatch.setattr(server.subprocess, "Popen", spawn)
    path = runtime.ensure(**local_args)
    home = local_args["codex_home"]
    argv = [
        str(local_args["codex_bin"]),
        "--config",
        "a=1",
        "--config",
        "b=2",
        "app-server",
        "--listen",
        f"unix://{path}",
    ]
    assert calls == [(argv, home, {"LANG": "C", "CODEX_HOME": str(home)})]
    assert sorted(p.name for p in path.parent.iterdir()) == [
        "active-clients",
        "app-server.owner.json",
        "app-server.signature",
        "node-runtime.lock",
    ]


def test_local_acquire_drain_message(monkeypatch, local_args):
    _, drain, _ = server._coordination_paths(local_args["codex_home"])
    drain.touch()
    monkeypatch.setattr(server, "_active_turn_probe", lambda: True)
    with pytest.raises(RuntimeError) as caught:
        server._SharedCodexRuntime().acquire(**local_args)
    assert str(caught.value) == DRAIN


def test_local_signature_message(monkeypatch, local_args):
    runtime = server._SharedCodexRuntime()
    _, _, signature = server._control_paths(local_args["codex_home"])
    signature.write_text("previous")
    monkeypatch.setattr(runtime, "_probe_socket", lambda path: server._SocketState.READY)
    with pytest.raises(RuntimeError) as caught:
        runtime.ensure(**local_args)
    assert str(caught.value) == (
        "Codex App Server is already running with different node-level gateway configuration; "
        "restart the API before using the new configuration"
    )


def test_local_attach_absent_message(config):
    with (
        pytest.raises(server.CodexAppServerNotRunning) as caught,
        server.attach_shared_codex(config),
    ):
        pytest.fail("attached to an absent server")
    assert str(caught.value) == "Codex app-server is not running"


def test_whitespace_selects_local(monkeypatch):
    monkeypatch.setenv(URL, " \t ")
    assert server.remote_app_server_url() == ""


@pytest.fixture
def token(tmp_path, monkeypatch):
    path = tmp_path / "runtime" / "codex" / "control" / "ws-token"
    path.parent.mkdir(parents=True)
    path.write_text("fixture-one")
    monkeypatch.setenv(URL, "ws://127.0.0.1:1")
    return path


@pytest.fixture
def endpoint(monkeypatch, token):
    @contextmanager
    def start(status=None, suffix="", methods=None):
        requests = []

        def handshake(connection, request):
            requests.append(request)
            if status:
                return connection.respond(status, "refused")

        def handle(connection):
            for frame in connection:
                message = json.loads(frame)
                if methods is not None:
                    methods.append(message.get("method"))
                if message.get("method") == "initialize":
                    result = {
                        "userAgent": "codex-app-server/0.149.0",
                        "serverInfo": {"name": "codex-app-server", "version": "0.149.0"},
                    }
                    connection.send(json.dumps({"id": message["id"], "result": result}))

        with serve(handle, "127.0.0.1", 0, process_request=handshake) as ws:
            port = ws.socket.getsockname()[1]
            monkeypatch.setenv(URL, f"ws://127.0.0.1:{port}{suffix}")
            thread = Thread(target=ws.serve_forever, daemon=True)
            thread.start()
            try:
                yield requests
            finally:
                ws.shutdown()
                thread.join(timeout=2)

    return start


def connect(config, opener=server.shared_codex):
    with opener(config) as codex:
        assert isinstance(codex, Codex)


@pytest.mark.parametrize("suffix", ["", "/"])
def test_remote_handshake(endpoint, config, suffix):
    with endpoint(suffix=suffix) as requests:
        connect(config)
    (request,) = requests
    assert request.path == "/rpc"
    assert request.headers["Authorization"] == "Bearer fixture-one"
    assert "Origin" not in request.headers
    assert "Sec-WebSocket-Extensions" not in request.headers


def test_token_rotation(endpoint, config, token):
    with endpoint() as requests:
        connect(config)
        token.write_text("fixture-two")
        connect(config)
    assert [r.headers["Authorization"] for r in requests] == [
        "Bearer fixture-one",
        "Bearer fixture-two",
    ]


def test_token_location(monkeypatch, tmp_path):
    assert server.remote_token_file() == tmp_path / "runtime" / "codex" / "control" / "ws-token"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv(TOKEN, "~/custom")
    assert server.remote_token_file() == tmp_path / "custom"


def test_remote_never_uses_local_coordination(monkeypatch, endpoint, config, token):
    def forbidden(*args, **kwargs):
        raise AssertionError("local coordination touched in remote mode")

    with endpoint() as requests:
        for obj, name in [
            (server.subprocess, "Popen"),
            (portalocker, "Lock"),
            (os, "kill"),
            (server, "_control_dir"),
            (server, "_control_paths"),
            (server, "_coordination_paths"),
            (server, "_pid_alive"),
        ]:
            monkeypatch.setattr(obj, name, forbidden)
        connect(config)
        connect(config, server.attach_shared_codex)
        server.restart_shared_codex_runtime_when_idle()
        server.complete_pending_drain()
        server.stop_shared_codex_runtime()
    assert len(requests) == 2
    assert not list(token.parent.glob("*.lock"))
    assert not list(token.parent.glob("*.owner.json"))
    assert not (token.parent / "active-clients").exists()


@pytest.fixture
def closed_endpoint(monkeypatch, token):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = f"ws://127.0.0.1:{sock.getsockname()[1]}"
    monkeypatch.setenv(URL, url)
    return url


def test_forced_drain_reports_unreachable(closed_endpoint, config):
    server.request_remote_drain(force=True)
    with pytest.raises(server.CodexAppServerUnreachable) as caught:
        connect(config)
    assert str(caught.value) == UNREACHABLE


@pytest.mark.parametrize("opener", [server.shared_codex, server.attach_shared_codex])
def test_refusal_is_not_running(monkeypatch, config, closed_endpoint, opener, caplog):
    monkeypatch.setattr(server, "_UNRESPONSIVE_TIMEOUT_SECONDS", 0)
    with pytest.raises(server.CodexAppServerUnreachable) as caught:
        connect(config, opener)
    assert caplog.messages == [
        f"Codex App Server service connect failed (ConnectionRefusedError) at {closed_endpoint}"
    ]
    assert str(caught.value) == UNREACHABLE
    assert isinstance(caught.value, server.CodexAppServerNotRunning)
    assert isinstance(caught.value, server.CodexRuntimeError)
    assert server.remote_drain_state() == "none"


@pytest.mark.parametrize(
    ("status", "error", "message"),
    [
        (
            401,
            "CodexAppServerTokenRejected",
            "Codex App Server service rejected the connection token (HTTP 401). The service was "
            "probably restarted with a new token, or the API and the service read different token "
            "files; the service operator must make both sides use the same token file.",
        ),
        (
            403,
            "CodexAppServerOriginRejected",
            "Codex App Server service refused the connection (HTTP 403). It rejects requests that "
            "carry an Origin header; the service operator must remove whatever adds that header "
            "between the API and the service.",
        ),
    ],
)
def test_handshake_rejection(endpoint, config, status, error, message):
    with endpoint(status), pytest.raises(getattr(server, error)) as caught:
        connect(config)
    assert str(caught.value) == message
    assert not isinstance(caught.value, server.CodexAppServerNotRunning)


def test_missing_token(endpoint, config, token):
    token.unlink()
    with endpoint() as requests, pytest.raises(server.CodexAppServerTokenUnavailable) as caught:
        connect(config)
    assert str(caught.value) == (
        "Codex App Server connection token file cannot be read. The Codex App Server service "
        "creates it in the shared runtime directory; the service operator must start the service "
        "and share that directory with the API."
    )
    assert requests == []


def digest(config):
    return server.node_signature_digest(
        codex_bin=Path(config.codex_bin),
        codex_home=Path(config.env["CODEX_HOME"]),
        config_overrides=config.config_overrides,
        gateway_base_url="http://gw",
    )


def test_digest_matches_local_format(config):
    assert digest(config) == server._signature_digest(
        (
            str(config.codex_bin),
            config.env["CODEX_HOME"],
            ("a=1",),
            "http://gw",
        )
    )


@pytest.mark.parametrize("matching", [True, False], ids=["matching", "missing"])
def test_compatible_signature_connects(endpoint, config, token, matching):
    if matching:
        (token.parent / "app-server.signature").write_text(digest(config))
    with endpoint() as requests:
        connect(config)
    assert len(requests) == 1


def test_unreadable_signature_connects(endpoint, config, token):
    (token.parent / "app-server.signature").mkdir()
    with endpoint():
        connect(config)
    assert server.remote_drain_state() == "none"


def test_signature_mismatch_requests_drain(endpoint, config, token):
    (token.parent / "app-server.signature").write_text("previous")
    with endpoint() as requests, pytest.raises(server.CodexAppServerRestarting) as caught:
        connect(config)
    assert str(caught.value) == (
        "Codex App Server service is still running with the previous Agent configuration; "
        "a restart has been requested. Retry shortly. If this persists, the service operator "
        "must align the service configuration with the API."
    )
    assert (token.parent / "app-server.drain").is_file()
    assert requests == []


@pytest.mark.parametrize(
    ("marker", "message"),
    [
        ("", DRAIN),
        ('{"force": true}', "Codex App Server service is restarting; retry shortly"),
    ],
)
def test_drain_refuses_new_clients_but_allows_attach(endpoint, config, token, marker, message):
    (token.parent / "app-server.drain").write_text(marker)
    methods = []
    with endpoint(methods=methods) as requests:
        with pytest.raises(server.CodexAppServerRestarting) as caught:
            connect(config)
        assert str(caught.value) == message
        probes = 1 if marker else 0
        assert len(requests) == probes
        assert methods == []
        connect(config, server.attach_shared_codex)
        assert len(requests) == probes + 1
    assert methods.count("initialize") == 1


def test_remote_restart_then_stop(token):
    marker = token.parent / "app-server.drain"
    assert server.restart_shared_codex_runtime_when_idle() == "draining"
    assert stat.S_IMODE(marker.stat().st_mode) == 0o600
    assert server.remote_drain_state() == "drain"
    server.stop_shared_codex_runtime()
    assert server.remote_drain_state() == "force"
    previous = marker.read_bytes()
    server.request_remote_drain()
    assert marker.read_bytes() == previous
    assert server.remote_drain_state() == "force"


def time_out_connection(monkeypatch, config):
    monkeypatch.setattr(server, "_CONNECT_TIMEOUT_SECONDS", 0.2)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(2)
        finished = Event()

        def hold_connection():
            conn, _ = listener.accept()
            with conn:
                finished.wait(2)

        monkeypatch.setenv(URL, f"ws://127.0.0.1:{listener.getsockname()[1]}")
        thread = Thread(target=hold_connection, daemon=True)
        thread.start()
        try:
            with pytest.raises(server.CodexAppServerUnreachable) as caught:
                connect(config)
        finally:
            finished.set()
            thread.join(timeout=3)
    assert str(caught.value) == UNREACHABLE


@pytest.mark.parametrize("expected", ["none", "force"])
def test_silent_listener_timeout(monkeypatch, config, token, expected):
    if expected == "force":
        monkeypatch.setattr(server, "_UNRESPONSIVE_TIMEOUT_SECONDS", 0)
    time_out_connection(monkeypatch, config)
    assert (token.parent / "app-server.unresponsive").is_file()
    assert server.remote_drain_state() == expected


def test_success_clears_unresponsive_marker(monkeypatch, config, endpoint, token):
    with monkeypatch.context() as timeout_env:
        time_out_connection(timeout_env, config)
    marker = token.parent / "app-server.unresponsive"
    assert marker.is_file()
    with endpoint():
        connect(config)
    assert not marker.exists()


@pytest.mark.parametrize("url", ["http://x:1", "ws://"])
def test_invalid_url(monkeypatch, config, token, url):
    monkeypatch.setenv(URL, url)
    with pytest.raises(server.CodexRuntimeError) as caught:
        connect(config)
    assert str(caught.value) == "DRAMACLAW_CODEX_APP_SERVER_URL must look like ws://<host>:<port>"
