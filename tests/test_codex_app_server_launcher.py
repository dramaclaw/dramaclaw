import json
import os
import re
import signal
import socket
import stat
import subprocess
import sys
import time
from contextlib import contextmanager

from threading import Thread

import pytest
from websockets.sync.server import serve as ws_serve

from novelvideo.chat import codex_app_server as client
from novelvideo.chat import codex_app_server_launcher as launcher


FAKE_CHILD = """
import json
import os
import signal
import sys
import time
from pathlib import Path

root = Path(__file__).parent

def terminate(*_):
    (root / "sigterm").touch()
    if not (root / "ignore").exists():
        sys.exit(int((root / "term-code").read_text()))

signal.signal(signal.SIGTERM, terminate)
print("child stdout", flush=True)
print("child stderr", file=sys.stderr, flush=True)
with (root / "starts").open("a") as output:
    print(json.dumps([sys.argv, os.getenv("CODEX_HOME"), os.getpid()]), file=output)
if (root / "exit-code").exists():
    sys.exit(int((root / "exit-code").read_text()))
while True:
    time.sleep(0.02)
"""

DRIVER = """
import json
import sys
from pathlib import Path
from novelvideo.chat import codex_app_server_launcher as launcher
from novelvideo.chat import service  # noqa: F401 - keep the probe's first import out of timed waits

root = Path(sys.argv[1])
import logging
import time

logging.basicConfig(level=logging.INFO)
launcher.server._CONNECT_TIMEOUT_SECONDS = 0.1

def make_plan():
    if (root / "block").exists():
        (root / "planning").touch()
        while not (root / "go").exists():
            time.sleep(0.01)
    options = json.loads((root / "options").read_text())
    options["codex_bin"] = Path(options["codex_bin"])
    options["cwd"] = Path(options["cwd"])
    return launcher.build_plan(options, listen=("127.0.0.1", 8791))

sys.exit(launcher.serve(make_plan, poll_seconds=float(sys.argv[2]), stop_grace_seconds=0.2,
                        drain_confirm_seconds=float(sys.argv[3])))
"""


@pytest.fixture
def options(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVELVIDEO_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.delenv("DRAMACLAW_CODEX_APP_SERVER_TOKEN_FILE", raising=False)
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("DRAMACLAW_CODEX_HOME", str(tmp_path / "codex-home"))
    binary = tmp_path / "fake-child"
    binary.write_text(f"#!{sys.executable}\n" + FAKE_CHILD)
    binary.chmod(0o700)
    return {
        "codex_bin": binary,
        "cwd": tmp_path / "codex-home",
        "env": {
            "PATH": os.defpath,
            "HOME": str(tmp_path),
            "SECRET_KEY": "excluded",
            "MODEL_API_KEY": "excluded",
            "DRAMACLAW_CODEX_GATEWAY_BASE_URL": "http://example.test",
        },
        "config_overrides": ("a=1", "b=2"),
    }


@pytest.mark.parametrize(("value", "expected"), [
    (None, ("0.0.0.0", 8791)), ("", ("0.0.0.0", 8791)),
    ("127.0.0.1:9001", ("127.0.0.1", 9001)), ("[::1]:9001", ("::1", 9001)),
])
def test_parse_listen(value, expected):
    assert launcher.parse_listen(value) == expected


@pytest.mark.parametrize("value", ["localhost:8791", "0.0.0.0", "1.2.3.4:0", "1.2.3.4:70000"])
def test_invalid_listen(value):
    with pytest.raises(launcher.LauncherConfigError) as error:
        launcher.parse_listen(value)
    assert str(error.value) == (
        "DRAMACLAW_CODEX_APP_SERVER_LISTEN must be <ip>:<port> with an IP literal "
        f"(Codex does not accept host names), got '{value}'"
    )


@pytest.mark.parametrize(("listen", "expected"), [
    (("0.0.0.0", 8791), "ws://127.0.0.1:8791"), (("::", 1), "ws://[::1]:1"),
    (("10.1.2.3", 5), "ws://10.1.2.3:5"),
])
def test_loopback_url(listen, expected):
    assert launcher.loopback_url(listen) == expected


def test_token_creation_and_reuse(tmp_path):
    path = tmp_path / "control" / "ws-token"
    assert launcher.ensure_token_file(path) == path
    original = path.read_bytes()
    assert bool(re.fullmatch(rb"[a-zA-Z0-9_-]{43,}", original.strip()))
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    launcher.ensure_token_file(path)
    assert bool(original == path.read_bytes())
    path.write_bytes(b"existing\n")
    launcher.ensure_token_file(path)
    assert bool(path.read_bytes() == b"existing\n")
    assert list(path.parent.iterdir()) == [path]


def digest(options):
    return client.node_signature_digest(
        codex_bin=options["codex_bin"], codex_home=options["cwd"],
        config_overrides=options["config_overrides"],
        gateway_base_url=options["env"]["DRAMACLAW_CODEX_GATEWAY_BASE_URL"],
    )


@pytest.mark.parametrize("override", [False, True])
def test_build_plan(options, tmp_path, monkeypatch, override):
    control = tmp_path / "runtime/codex/control"
    token = control / "ws-token"
    if override:
        token = tmp_path / "custom-token"
        monkeypatch.setenv("DRAMACLAW_CODEX_APP_SERVER_TOKEN_FILE", str(token))
    plan = launcher.build_plan(options, listen=("0.0.0.0", 8791))
    assert plan.command == (
        str(options["codex_bin"]), "--config", "a=1", "--config", "b=2", "app-server",
        "--listen", "ws://0.0.0.0:8791", "--ws-auth", "capability-token",
        "--ws-token-file", str(token),
    )
    assert plan.token_file == token
    assert plan.codex_home == options["cwd"]
    assert plan.env == {
        "PATH": os.defpath, "HOME": str(tmp_path), "CODEX_HOME": str(options["cwd"]),
        "DRAMACLAW_CODEX_GATEWAY_BASE_URL": "http://example.test",
    }
    assert plan.signature == digest(options)
    assert not control.exists()
    assert not token.exists()
    assert not options["cwd"].exists()


def test_prepare_runtime_publishes_client_signature_and_clears_markers(options):
    plan = launcher.build_plan(options, listen=("0.0.0.0", 8791))
    client.request_remote_drain(force=True, reason="unresponsive")
    launcher.prepare_runtime(plan)
    assert plan.codex_home.is_dir()
    assert plan.token_file.is_file()
    signature = client.remote_signature_path()
    assert signature.read_text() == plan.signature == digest(options)
    assert stat.S_IMODE(signature.stat().st_mode) == 0o600
    assert not client.remote_drain_path().exists()


def wait_for(predicate, proc):
    deadline = time.monotonic() + 30
    while not predicate():
        assert proc.poll() is None, "driver exited early"
        assert time.monotonic() < deadline, "driver timed out"
        time.sleep(0.01)


@contextmanager
def driver(root, options, *, term_code=3, confirm=0.2):
    (root / "term-code").write_text(str(term_code))
    launcher.ensure_token_file(client.remote_token_file())
    (root / "options").write_text(json.dumps(options, default=str))
    with (root / "stdout").open("w") as out, (root / "stderr").open("w") as err:
        proc = subprocess.Popen(
            [sys.executable, "-c", DRIVER, str(root), "0.05", str(confirm)],
            stdout=out, stderr=err, start_new_session=True,
        )
    try:
        yield proc
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=2)


def wait_for_child(root, proc, count=1):
    starts = root / "starts"
    wait_for(lambda: starts.exists() and starts.read_text().count("\n") >= count, proc)
    argv, home, pid = json.loads(starts.read_text().splitlines()[count - 1])
    assert argv[0] == str(root / "fake-child")
    assert home == str(root / "codex-home")
    return pid


@pytest.mark.parametrize("code", [7, 0])
def test_child_exit_status(tmp_path, options, code):
    (tmp_path / "exit-code").write_text(str(code))
    with driver(tmp_path, options) as proc:
        assert proc.wait(timeout=30) == code


@pytest.fixture
def endpoint(options, monkeypatch):
    state = {"active": False, "probes": 0}
    launcher.ensure_token_file(client.remote_token_file())

    def handle(connection):
        for frame in connection:
            message = json.loads(frame)
            if message["method"] == "initialize":
                state["probes"] += 1
                result = {"userAgent": "codex-app-server/0.162.0",
                          "serverInfo": {"name": "codex-app-server", "version": "0.162.0"}}
            elif message["method"] == "thread/read":
                status = {"type": "idle"}
                if state["active"]:
                    status = {"type": "active", "activeFlags": []}
                result = {"thread": {
                    "id": "th1", "sessionId": "th1", "cliVersion": "0.162.0",
                    "createdAt": 1, "updatedAt": 1, "cwd": "/", "ephemeral": False,
                    "modelProvider": "test", "preview": "", "source": "vscode",
                    "status": status, "turns": [],
                }}
            else:
                continue
            connection.send(json.dumps({"id": message["id"], "result": result}))

    with ws_serve(handle, "127.0.0.1", 0) as ws:
        set_endpoint(monkeypatch, ws.socket)
        thread = Thread(target=ws.serve_forever)
        thread.start()
        try:
            yield state
        finally:
            ws.shutdown()
            thread.join()


def set_endpoint(monkeypatch, sock):
    port = sock.getsockname()[1]
    monkeypatch.setenv("DRAMACLAW_CODEX_APP_SERVER_URL", f"ws://127.0.0.1:{port}")


def write_index(root, content):
    path = root / "state/user/active_codex_turns.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


def test_child_is_idle(tmp_path, endpoint, monkeypatch):
    assert launcher.child_is_idle() is True
    write_index(tmp_path, '{"turn":{"thread_id":"th1"}}')
    endpoint["active"] = True
    assert launcher.child_is_idle() is False
    endpoint["active"] = False
    assert launcher.child_is_idle() is True
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        set_endpoint(monkeypatch, sock)
    with pytest.raises(client.CodexAppServerUnreachable):
        launcher.child_is_idle()


@pytest.mark.parametrize("fault", ["closed", "silent", "invalid-json"])
def test_probe_error_keeps_child(tmp_path, options, endpoint, monkeypatch, fault):
    with socket.socket() as sock:
        if fault == "invalid-json":
            write_index(tmp_path, "{")
            error = "JSONDecodeError"
        else:
            sock.bind(("127.0.0.1", 0))
            set_endpoint(monkeypatch, sock)
            if fault == "silent":
                sock.listen()
                sock.settimeout(30)
            else:
                sock.close()
            error = "CodexAppServerUnreachable"
        with driver(tmp_path, options) as proc:
            pid = wait_for_child(tmp_path, proc)
            client.request_remote_drain()
            if fault == "silent":
                connection, _ = sock.accept()
                try:
                    wait_for(lambda: error in (tmp_path / "stderr").read_text(), proc)
                finally:
                    connection.close()
            wait_for(lambda: error in (tmp_path / "stderr").read_text(), proc)
            time.sleep(0.45)
            assert (tmp_path / "stderr").read_text().count(error) == 1
            assert proc.poll() is None
            os.kill(pid, 0)
            assert not (tmp_path / "sigterm").exists()


def test_late_registration_resets_confirmation(tmp_path, options, endpoint):
    with driver(tmp_path, options, confirm=1) as proc:
        pid = wait_for_child(tmp_path, proc)
        client.request_remote_drain()
        wait_for(lambda: endpoint["probes"] >= 2, proc)
        endpoint["active"] = True
        write_index(tmp_path, '{"turn":{"thread_id":"th1"}}')
        time.sleep(1.05)
        os.kill(pid, 0)
        assert not (tmp_path / "sigterm").exists()
        switched = time.monotonic()
        endpoint["active"] = False
        assert wait_for_child(tmp_path, proc, 2) != pid
        assert time.monotonic() - switched >= 1


@pytest.mark.parametrize("ignore_term", [False, True])
def test_idle_drain_reloads_plan(tmp_path, options, endpoint, ignore_term):
    assert launcher.DRAIN_CONFIRM_SECONDS == 5.0
    if ignore_term:
        (tmp_path / "ignore").touch()
    with driver(tmp_path, options, confirm=0.6) as proc:
        pid = wait_for_child(tmp_path, proc)
        options["config_overrides"] = ["updated=true"]
        (tmp_path / "options").write_text(json.dumps(options, default=str))
        marked = time.monotonic()
        client.request_remote_drain()
        assert wait_for_child(tmp_path, proc, 2) != pid
        assert time.monotonic() - marked >= 0.6
        argv = json.loads((tmp_path / "starts").read_text().splitlines()[1])[0]
        assert argv[1:4] == ["--config", "updated=true", "app-server"]
        assert (tmp_path / "sigterm").is_file()
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
        assert client.remote_signature_path().read_text() == digest(options)
        assert client.remote_drain_state() == "none"
        assert proc.poll() is None


def test_repeated_forced_drains_skip_probe(tmp_path, options, endpoint):
    with driver(tmp_path, options, confirm=30) as proc:
        wait_for_child(tmp_path, proc)
        for count in range(2, 5):
            client.request_remote_drain(force=True, reason="x")
            wait_for_child(tmp_path, proc, count)
        assert endpoint["probes"] == 0
        assert proc.poll() is None


def test_signal_during_planning(tmp_path, options):
    (tmp_path / "block").touch()
    with driver(tmp_path, options) as proc:
        wait_for(lambda: (tmp_path / "planning").exists(), proc)
        proc.terminate()
        (tmp_path / "go").touch()
        assert proc.wait(timeout=30) == 0
        assert not (tmp_path / "starts").exists()


def test_child_output_and_lifecycle(tmp_path, options, endpoint):
    with driver(tmp_path, options) as proc:
        first = wait_for_child(tmp_path, proc)
        (tmp_path / "exit-code").write_text("7")
        client.request_remote_drain(force=True, reason="x")
        assert proc.wait(timeout=30) == 7
    second = json.loads((tmp_path / "starts").read_text().splitlines()[1])[2]
    err = (tmp_path / "stderr").read_text()
    output = err + (tmp_path / "stdout").read_text()
    assert "child stdout" not in output
    assert "child stderr" not in output
    assert bool(client.remote_token_file().read_text() not in output)
    assert f"Codex App Server started (pid {first})" in err
    assert "Codex App Server stopping for forced drain: x" in err
    assert f"Codex App Server restarted (pid {second})" in err
    assert "Codex App Server exited with code 7" in err
    log, = (tmp_path / "runtime/codex/logs").glob("app-server-*.log")
    assert log.read_text().splitlines() == ["child stderr", "child stderr"]
    assert stat.S_IMODE(log.stat().st_mode) == 0o600
    assert stat.S_IMODE(log.parent.stat().st_mode) == 0o700


@pytest.mark.parametrize("code", [0, 5])
def test_sigterm_forwarded_with_child_status(tmp_path, options, code):
    with driver(tmp_path, options, term_code=code) as proc:
        wait_for_child(tmp_path, proc)
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=30) == code
        assert (tmp_path / "sigterm").is_file()


def test_resolve_options(options, monkeypatch):
    from novelvideo.chat import service

    monkeypatch.setattr(service, "_codex_thread_runtime_options", lambda: options)
    assert launcher.resolve_options() == options
    path = options["codex_bin"]
    path.unlink()
    with pytest.raises(launcher.LauncherConfigError) as error:
        launcher.resolve_options()
    assert str(error.value) == f"Codex binary not found: {path}"

    monkeypatch.setattr(service, "_codex_thread_runtime_options", lambda: None)
    with pytest.raises(launcher.LauncherConfigError) as error:
        launcher.resolve_options()
    assert str(error.value) == (
        "Codex App Server cannot start: CODEX_BIN and the model gateway URL must both be configured"
    )


def test_main_invalid_listen(monkeypatch):
    monkeypatch.setenv("DRAMACLAW_CODEX_APP_SERVER_LISTEN", "localhost:8791")
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected child"))
    assert launcher.main([]) == 2


def test_main_uses_loopback_and_service_probe(options, monkeypatch):
    monkeypatch.setenv("DRAMACLAW_CODEX_APP_SERVER_LISTEN", "0.0.0.0:9001")
    monkeypatch.setenv("DRAMACLAW_CODEX_APP_SERVER_URL", "")
    monkeypatch.setattr(launcher, "resolve_options", lambda: options)
    calls = []

    def serve(make_plan):
        calls.append((make_plan(), os.environ["DRAMACLAW_CODEX_APP_SERVER_URL"]))
        return 5

    monkeypatch.setattr(launcher, "serve", serve)
    assert launcher.main([]) == 5
    plan = launcher.build_plan(options, listen=("0.0.0.0", 9001))
    assert calls == [(plan, "ws://127.0.0.1:9001")]


def test_token_concurrent_creation(tmp_path, monkeypatch):
    path = tmp_path / "token"

    def generate(size):
        monkeypatch.setattr(launcher.secrets, "token_urlsafe", lambda size: "inner-token")
        assert launcher.ensure_token_file(path) == path
        return "outer-token"

    monkeypatch.setattr(launcher.secrets, "token_urlsafe", generate)
    assert launcher.ensure_token_file(path) == path
    assert bool(path.read_text() == "inner-token")


def test_token_restricts_permissions(tmp_path):
    path = tmp_path / "token"
    path.write_text("existing")
    path.chmod(0o644)
    assert launcher.ensure_token_file(path) == path
    assert bool(path.read_text() == "existing")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_empty_token_requires_removal(tmp_path, monkeypatch):
    path = tmp_path / "token"
    path.touch()
    monkeypatch.setattr(launcher, "_TOKEN_WAIT_SECONDS", 0.01)
    with pytest.raises(launcher.LauncherConfigError) as caught:
        launcher.ensure_token_file(path)
    assert str(caught.value) == (
        "Codex App Server token file exists but is empty; the service operator "
        "must remove it so a new token can be created"
    )


def test_resolve_options_reloads_gateway(options, monkeypatch):
    monkeypatch.setenv("CODEX_BIN", str(options["codex_bin"]))
    monkeypatch.setenv("ST_EDITION", "ee")
    signatures = []
    for url in ("http://first.test/v1", "http://second.test/v1"):
        monkeypatch.setenv("NEWAPI_BASE_URL", url)
        resolved = launcher.resolve_options()
        assert resolved["env"]["DRAMACLAW_CODEX_GATEWAY_BASE_URL"] == url
        signatures.append(launcher.build_plan(resolved, listen=("127.0.0.1", 8791)).signature)
    assert signatures[0] != signatures[1]
