import json
import os
import re
import signal
import stat
import subprocess
import sys
import time
from contextlib import contextmanager

import pytest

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

root = Path(sys.argv[1])
options = json.loads((root / "options").read_text())
options["codex_bin"] = Path(options["codex_bin"])
options["cwd"] = Path(options["cwd"])
options["config_overrides"] = tuple(options["config_overrides"])
plan = launcher.build_plan(options, listen=("127.0.0.1", 8791))

def probe():
    with (root / "probes").open("a") as output:
        print("probe", file=output)
    mode = (root / "probe-mode").read_text()
    if mode == "forbidden":
        raise AssertionError("forced drain probed active turns")
    if mode == "error":
        raise RuntimeError("probe unavailable")
    return mode == "busy"

sys.exit(launcher.serve(plan, has_active_turns=probe, poll_seconds=0.05, stop_grace_seconds=0.2))
"""


@pytest.fixture
def options(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVELVIDEO_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.delenv("DRAMACLAW_CODEX_APP_SERVER_TOKEN_FILE", raising=False)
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
    unresponsive = client.remote_control_dir() / "app-server.unresponsive"
    unresponsive.touch()
    launcher.prepare_runtime(plan)
    assert plan.codex_home.is_dir()
    assert plan.token_file.is_file()
    signature = client.remote_signature_path()
    assert signature.read_text() == plan.signature == digest(options)
    assert stat.S_IMODE(signature.stat().st_mode) == 0o600
    assert not client.remote_drain_path().exists()
    assert not unresponsive.exists()


def wait_for(predicate, proc):
    deadline = time.monotonic() + 3
    while not predicate():
        assert proc.poll() is None, "driver exited early"
        assert time.monotonic() < deadline, "driver timed out"
        time.sleep(0.01)


@contextmanager
def driver(root, options, *, term_code=3, probe="idle"):
    (root / "term-code").write_text(str(term_code))
    (root / "probe-mode").write_text(probe)
    (root / "options").write_text(json.dumps(options, default=str))
    proc = subprocess.Popen([sys.executable, "-c", DRIVER, str(root)], start_new_session=True)
    try:
        yield proc
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=2)


def wait_for_child(root, proc):
    starts = root / "starts"
    wait_for(lambda: starts.exists() and starts.read_text().endswith("\n"), proc)
    argv, home, pid = json.loads(starts.read_text())
    assert argv[0] == str(root / "fake-child")
    assert home == str(root / "codex-home")
    return pid


@pytest.mark.parametrize("code", [7, 0])
def test_child_exit_status(tmp_path, options, code):
    (tmp_path / "exit-code").write_text(str(code))
    with driver(tmp_path, options) as proc:
        assert proc.wait(timeout=3) == code


@pytest.mark.parametrize("ignore_term", [False, True])
def test_idle_drain_stops_child(tmp_path, options, ignore_term):
    if ignore_term:
        (tmp_path / "ignore").touch()
    with driver(tmp_path, options) as proc:
        pid = wait_for_child(tmp_path, proc)
        client.request_remote_drain()
        assert proc.wait(timeout=3) == 0
        assert (tmp_path / "sigterm").is_file()
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
        assert client.remote_drain_state() == "drain"


@pytest.mark.parametrize("mode", ["busy", "error"])
def test_drain_waits_until_probe_reports_idle(tmp_path, options, mode):
    with driver(tmp_path, options, probe=mode) as proc:
        pid = wait_for_child(tmp_path, proc)
        client.request_remote_drain()
        probes = tmp_path / "probes"
        wait_for(lambda: probes.exists() and len(probes.read_text().splitlines()) >= 3, proc)
        os.kill(pid, 0)
        assert not (tmp_path / "sigterm").exists()
        (tmp_path / "probe-mode").write_text("idle")
        assert proc.wait(timeout=3) == 0
        assert (tmp_path / "sigterm").is_file()


def test_forced_drain_skips_probe(tmp_path, options):
    with driver(tmp_path, options, probe="forbidden") as proc:
        wait_for_child(tmp_path, proc)
        client.request_remote_drain(force=True, reason="x")
        assert proc.wait(timeout=3) == 0
        assert not (tmp_path / "probes").exists()
        assert (tmp_path / "sigterm").is_file()
        assert client.remote_drain_state() == "force"


@pytest.mark.parametrize("code", [0, 5])
def test_sigterm_forwarded_with_child_status(tmp_path, options, code):
    with driver(tmp_path, options, term_code=code) as proc:
        wait_for_child(tmp_path, proc)
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=3) == code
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
    from novelvideo.chat import service

    monkeypatch.setenv("DRAMACLAW_CODEX_APP_SERVER_LISTEN", "0.0.0.0:9001")
    monkeypatch.setenv("DRAMACLAW_CODEX_APP_SERVER_URL", "")
    monkeypatch.setattr(launcher, "resolve_options", lambda: options)
    calls = []

    def serve(plan, *, has_active_turns):
        calls.append((plan, has_active_turns, os.environ["DRAMACLAW_CODEX_APP_SERVER_URL"]))
        return 5

    monkeypatch.setattr(launcher, "serve", serve)
    assert launcher.main([]) == 5
    plan = launcher.build_plan(options, listen=("0.0.0.0", 9001))
    assert calls == [(plan, service._has_active_codex_turns, "ws://127.0.0.1:9001")]
