import json
import os
import select
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from types import SimpleNamespace

import pytest

from novelvideo.chat import codex_app_server


@pytest.mark.skipif(
    sys.platform not in {"linux", "darwin"} and os.name != "nt",
    reason="no process start identity implementation on this platform",
)
def test_current_process_start_identity_is_stable():
    pid = os.getpid()
    identity, exited = codex_app_server._process_start_identity(pid)
    assert isinstance(identity, str) and identity
    assert exited is False
    assert codex_app_server._process_start_identity(pid) == (identity, False)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS process status")
def test_peer_recognizes_unreaped_macos_owner(tmp_path):
    runtime = codex_app_server._SharedCodexRuntime()
    socket_path = tmp_path / "app-server.sock"
    with subprocess.Popen(["/bin/cat"], stdin=subprocess.PIPE) as child, closing(select.kqueue()) as queue:
        watch = select.kevent(
            child.pid, filter=select.KQ_FILTER_PROC, flags=select.KQ_EV_ADD, fflags=select.KQ_NOTE_EXIT
        )
        queue.control([watch], 0)
        identity, exited = codex_app_server._process_start_identity(child.pid)
        assert identity and not exited
        assert codex_app_server._process_start_identity(child.pid) == (identity, False)
        owner = codex_app_server._RuntimeOwner(pid=child.pid, process_start=identity)
        assert runtime._owner_state(socket_path, owner) is codex_app_server._OwnerState.VERIFIED

        # Wait for the exit notification without reaping the child.
        child.stdin.close()
        events = queue.control(None, 1, 5)
        assert events and events[0].fflags & select.KQ_NOTE_EXIT
        os.kill(child.pid, 0)
        assert codex_app_server._process_start_identity(child.pid) == (None, True)
        assert runtime._owner_state(socket_path, owner) is codex_app_server._OwnerState.GONE


@pytest.fixture
def node(monkeypatch, tmp_path):
    control_dir = tmp_path / "ipc"
    control_dir.mkdir()
    monkeypatch.setattr(codex_app_server, "_control_dir", lambda: control_dir)
    monkeypatch.setenv("NOVELVIDEO_RUNTIME_DIR", str(tmp_path / "runtime"))
    home = tmp_path / "codex-home"
    socket_path, _, signature_path = codex_app_server._control_paths(home)
    owner_path, drain_path, leases_dir = codex_app_server._coordination_paths(home)
    return SimpleNamespace(
        home=home,
        socket=socket_path,
        signature=signature_path,
        owner=owner_path,
        unresponsive=socket_path.with_suffix(".unresponsive"),
        drain=drain_path,
        leases=leases_dir,
        options={
            "codex_bin": tmp_path / "codex",
            "codex_home": home,
            "env": {},
            "config_overrides": (),
        },
    )


@pytest.mark.skipif(os.name == "nt", reason="Codex uses a Unix symlink here")
@pytest.mark.parametrize("recorded_owner", [True, False], ids=["owner", "no-owner"])
def test_handshake_timeout_preserves_running_app_server(monkeypatch, node, recorded_owner):
    actual_socket = node.socket.with_name("actual.sock")
    actual_socket.touch()
    node.socket.symlink_to(actual_socket)
    signature = codex_app_server._signature_digest(
        (str(node.options["codex_bin"]), str(node.home), (), "")
    )
    node.signature.write_text(signature, encoding="ascii")
    if recorded_owner:
        node.owner.write_text(
            json.dumps({"pid": os.getpid(), "signature": signature}), encoding="utf-8"
        )
    recovered = False

    def connect(path, **options):
        assert path == node.socket
        if not recovered:
            raise TimeoutError("timed out during handshake")
        return SimpleNamespace(close=lambda: None)

    def unexpected_start(*args, **kwargs):
        pytest.fail("a WebSocket timeout must not start a new App Server")

    monkeypatch.setattr(codex_app_server, "_connect_local_websocket", connect)
    monkeypatch.setattr(codex_app_server.subprocess, "Popen", unexpected_start)
    runtime = codex_app_server._SharedCodexRuntime()
    with pytest.raises(RuntimeError, match="retry shortly"):
        runtime.acquire(**node.options)

    assert node.socket.readlink() == actual_socket
    assert node.signature.read_text(encoding="ascii") == signature
    assert node.owner.exists() == recorded_owner
    assert node.unresponsive.is_file()
    assert not list(node.leases.iterdir())
    recovered = True
    socket_path, lease_path = runtime.acquire(**node.options)
    try:
        assert socket_path == node.socket
        assert not node.unresponsive.exists()
    finally:
        runtime.release(node.home, lease_path)


@pytest.mark.parametrize("socket_exists", [True, False], ids=["handshake-timeout", "no-socket"])
def test_drain_preserves_control_files_until_live_owner_exits(monkeypatch, node, socket_exists):
    if socket_exists:
        node.socket.touch()
    owner_pid = 12001
    node.owner.write_text(json.dumps({"pid": owner_pid, "signature": "old"}), encoding="utf-8")
    node.signature.write_text("old", encoding="ascii")
    alive = True

    def connect(*args, **kwargs):
        if alive:
            raise TimeoutError("timed out during handshake")
        raise ConnectionRefusedError()

    monkeypatch.setattr(codex_app_server, "_connect_local_websocket", connect)
    monkeypatch.setattr(codex_app_server, "_pid_alive", lambda pid: alive and pid == owner_pid)
    monkeypatch.setattr(codex_app_server, "_active_turn_probe", lambda: False)
    runtime = codex_app_server._SharedCodexRuntime()

    assert runtime.request_restart(node.home) == "restart_required"
    assert node.socket.exists() == socket_exists
    assert node.owner.exists()
    assert node.signature.exists()
    assert node.drain.exists()

    alive = False
    runtime.release(node.home)
    assert not any(path.exists() for path in (node.socket, node.owner, node.signature, node.drain))


@pytest.mark.parametrize("scenario", ["idle", "unverified", "leased", "lingering-socket"])
def test_config_switch_drains_hung_runtime(monkeypatch, node, scenario):
    old_pid, new_pid = 12001, 12002
    owner = {"pid": old_pid, "processStart": "original", "signature": "old"}
    node.owner.write_text(json.dumps(owner), encoding="utf-8")
    node.signature.write_text("old", encoding="ascii")
    node.socket.touch()
    now = 100.0
    signals = []
    commands = []

    def connect(*args, **kwargs):
        if commands:
            return SimpleNamespace(close=lambda: None)
        if signals and scenario != "lingering-socket":
            raise ConnectionRefusedError()
        raise TimeoutError("timed out during handshake")

    def start(command, **kwargs):
        commands.append(command)
        node.socket.touch()
        return SimpleNamespace(pid=new_pid, poll=lambda: None)

    monkeypatch.setattr(codex_app_server.time, "time", lambda: now)
    monkeypatch.setattr(codex_app_server, "_active_turn_probe", lambda: False)
    monkeypatch.setattr(codex_app_server, "_pid_alive", lambda pid: pid == old_pid and not signals)
    identity = None if scenario == "unverified" else "original"
    monkeypatch.setattr(codex_app_server, "_process_start_identity", lambda pid: (identity, False))
    monkeypatch.setattr(codex_app_server, "_connect_local_websocket", connect)
    monkeypatch.setattr(codex_app_server.os, "kill", lambda pid, sig: signals.append((pid, sig)))
    monkeypatch.setattr(codex_app_server.subprocess, "Popen", start)

    runtime = codex_app_server._SharedCodexRuntime()
    assert runtime.request_restart(node.home) == "restart_required"
    assert not signals
    assert node.drain.exists() and node.socket.exists()
    assert json.loads(node.owner.read_text()) == owner
    assert node.signature.read_text() == "old"

    if scenario == "leased":
        (node.leases / "active.json").write_text(json.dumps({"workerPid": old_pid}))
    peer = codex_app_server._SharedCodexRuntime()
    now += 30
    peer.release(node.home)  # The sweeper retries a pending drain through release().
    if scenario in {"unverified", "leased"}:
        assert not signals
        assert node.drain.exists()
        return
    assert signals == [(old_pid, 15)]
    if scenario == "lingering-socket":
        now += 30
        peer.release(node.home)
        assert signals == [(old_pid, 15)]
        assert all(path.exists() for path in (node.socket, node.owner, node.signature, node.drain))
        return

    assert not any(path.exists() for path in (node.socket, node.owner, node.signature, node.unresponsive, node.drain))
    override = 'model_providers.gateway.base_url="https://new.example/v1"'
    options = {**node.options, "config_overrides": (override,)}
    assert peer.ensure(**options) == node.socket
    assert len(commands) == 1 and commands[0][1:3] == ["--config", override]
    assert node.signature.read_text() == codex_app_server._signature_digest(
        (str(options["codex_bin"]), str(node.home), (override,), "")
    )


def test_dead_owner_replaced_only_once_by_concurrent_workers(monkeypatch, node):
    old_pid, new_pid = 12001, 12002
    node.socket.touch()
    node.signature.write_text("old", encoding="ascii")
    node.owner.write_text(json.dumps({"pid": old_pid, "signature": "old"}), encoding="utf-8")
    starts = []
    workers_ready = threading.Barrier(2)

    def connect(path, **options):
        if not starts:
            raise ConnectionRefusedError()
        return SimpleNamespace(close=lambda: None)

    def start(*args, **kwargs):
        assert not node.socket.exists()
        assert not node.owner.exists()
        assert not node.signature.exists()
        starts.append(new_pid)
        node.socket.touch()
        return SimpleNamespace(pid=new_pid, poll=lambda: None)

    monkeypatch.setattr(codex_app_server, "_connect_local_websocket", connect)
    monkeypatch.setattr(codex_app_server, "_pid_alive", lambda pid: pid == new_pid)
    monkeypatch.setattr(codex_app_server.subprocess, "Popen", start)

    def ensure():
        runtime = codex_app_server._SharedCodexRuntime()
        workers_ready.wait(timeout=5)
        return runtime.ensure(**node.options)

    with ThreadPoolExecutor(max_workers=2) as workers:
        first, second = workers.submit(ensure), workers.submit(ensure)
        assert first.result(timeout=10) == second.result(timeout=10) == node.socket
    assert starts == [new_pid]
    assert json.loads(node.owner.read_text(encoding="utf-8"))["pid"] == new_pid


def test_missing_socket_with_reused_owner_pid_starts_under_node_lock(monkeypatch, node):
    from portalocker import Lock
    from portalocker.exceptions import AlreadyLocked

    _, lock_path, _ = codex_app_server._control_paths(node.home)
    node.owner.write_text(
        json.dumps({"pid": os.getpid(), "signature": "old", "processStart": "reused"}),
        encoding="utf-8",
    )
    node.signature.write_text("old", encoding="ascii")

    def start(*args, **kwargs):
        with pytest.raises(AlreadyLocked):
            with Lock(str(lock_path), mode="a", timeout=0, fail_when_locked=True):
                pytest.fail("replacement started outside the node lock")
        assert not node.owner.exists()
        assert not node.signature.exists()
        node.socket.touch()
        return SimpleNamespace(pid=os.getpid(), poll=lambda: None)

    real_kill = os.kill

    def kill(pid, signal_number):
        assert signal_number == 0, "a reused pid must never be signalled"
        return real_kill(pid, signal_number)

    monkeypatch.setattr(codex_app_server.os, "kill", kill)
    monkeypatch.setattr(codex_app_server.subprocess, "Popen", start)
    monkeypatch.setattr(
        codex_app_server, "_connect_local_websocket", lambda *a, **kw: SimpleNamespace(close=lambda: None)
    )
    assert codex_app_server._SharedCodexRuntime().ensure(**node.options) == node.socket
    owner = json.loads(node.owner.read_text(encoding="utf-8"))
    assert owner["pid"] == os.getpid()
    assert owner["processStart"] and owner["processStart"] != "reused"


def test_ensure_backfills_ready_legacy_owner(monkeypatch, node):
    owner_pid = os.getpid()
    signature = codex_app_server._signature_digest(
        (str(node.options["codex_bin"]), str(node.home), (), "")
    )
    owner = {"pid": owner_pid, "signature": signature, "extra": "preserved"}
    node.owner.write_text(json.dumps(owner), encoding="utf-8")
    node.owner.chmod(0o600)
    node.signature.write_text(signature, encoding="ascii")
    node.socket.touch()
    monkeypatch.setattr(codex_app_server, "_process_start_identity", lambda pid: ("recorded", False))
    monkeypatch.setattr(
        codex_app_server, "_connect_local_websocket", lambda *a, **kw: SimpleNamespace(close=lambda: None)
    )

    assert codex_app_server._SharedCodexRuntime().ensure(**node.options) == node.socket
    assert json.loads(node.owner.read_text(encoding="utf-8")) == {**owner, "processStart": "recorded"}
    if os.name != "nt":
        assert node.owner.stat().st_mode & 0o777 == 0o600


def test_drain_stops_ready_legacy_owner(monkeypatch, node):
    owner_pid = 12001
    owner = {"pid": owner_pid, "signature": "old"}
    node.owner.write_text(json.dumps(owner), encoding="utf-8")
    node.signature.write_text("old", encoding="ascii")
    node.socket.touch()
    signals = []

    def connect(*args, **kwargs):
        if signals:
            raise ConnectionRefusedError()
        return SimpleNamespace(close=lambda: None)

    def kill(pid, signal_number):
        assert json.loads(node.owner.read_text(encoding="utf-8")) == {
            **owner, "processStart": "recorded"
        }
        signals.append((pid, signal_number))

    monkeypatch.setattr(codex_app_server, "_pid_alive", lambda pid: pid == owner_pid and not signals)
    monkeypatch.setattr(codex_app_server, "_process_start_identity", lambda pid: ("recorded", False))
    monkeypatch.setattr(codex_app_server, "_active_turn_probe", lambda: False)
    monkeypatch.setattr(codex_app_server, "_connect_local_websocket", connect)
    monkeypatch.setattr(codex_app_server.os, "kill", kill)

    assert codex_app_server._SharedCodexRuntime().request_restart(node.home) == "stopped"
    assert signals == [(owner_pid, 15)]
    assert not any(path.exists() for path in (node.socket, node.owner, node.signature, node.drain))


@pytest.mark.parametrize(
    ("owner_fields", "identity", "socket_ready"),
    [
        pytest.param({}, "recorded", False, id="legacy"),
        pytest.param({"processStart": "reused"}, "recorded", True, id="reused"),
        pytest.param({}, None, True, id="unreadable"),
    ],
)
def test_drain_refuses_to_signal_unverified_foreign_pid(
    monkeypatch, node, owner_fields, identity, socket_ready
):
    owner_pid = os.getpid()
    owner = {"pid": owner_pid, "signature": "old", **owner_fields}
    node.owner.write_text(json.dumps(owner), encoding="utf-8")
    node.signature.write_text("old", encoding="ascii")
    node.socket.touch()
    real_kill = os.kill

    def kill(pid, signal_number):
        assert signal_number == 0, "an unverified pid must never be signalled"
        return real_kill(pid, signal_number)

    def connect(*args, **kwargs):
        if not socket_ready:
            raise TimeoutError("timed out during handshake")
        return SimpleNamespace(close=lambda: None)

    monkeypatch.setattr(codex_app_server.os, "kill", kill)
    monkeypatch.setattr(codex_app_server, "_active_turn_probe", lambda: False)
    monkeypatch.setattr(codex_app_server, "_connect_local_websocket", connect)
    monkeypatch.setattr(codex_app_server, "_process_start_identity", lambda pid: (identity, False))
    runtime = codex_app_server._SharedCodexRuntime()
    assert runtime.request_restart(node.home) == "restart_required"
    assert node.socket.exists()
    assert json.loads(node.owner.read_text(encoding="utf-8")) == owner


@pytest.mark.parametrize(
    ("observations", "identity", "expected_signals", "expected_start", "legacy_marker"),
    [
        pytest.param((0, 12, 24, 29), "recorded", [], 0, False, id="below-threshold"),
        pytest.param((0, 12, 9), "recorded", [], 9, False, id="clock-rollback"),
        pytest.param((0, 12, 24, 36), "recorded", [15, 9], None, False, id="hung"),
        pytest.param((0, 30), "recorded", [15, 9], None, False, id="exact-threshold"),
        pytest.param((0, 31), "recorded", [15, 9], None, False, id="manual-retry"),
        pytest.param((0, 120), "recorded", [15, 9], None, False, id="exact-max-gap"),
        pytest.param((0, 121), "recorded", [], 121, False, id="past-max-gap"),
        pytest.param((0, 3600), "recorded", [], 3600, False, id="hour-apart"),
        pytest.param((30,), "recorded", [], 30, True, id="legacy-marker"),
        pytest.param((0, 12, 24, 36), None, [], 0, False, id="unreadable"),
        pytest.param((0, 12, 24, 36), "reused", [], 0, False, id="reused"),
    ],
)
def test_hung_runtime_recovery_across_workers(
    monkeypatch, node, observations, identity, expected_signals, expected_start, legacy_marker
):
    old_pid, new_pid = 12001, 12002
    node.socket.touch()
    node.owner.write_text(
        json.dumps({"pid": old_pid, "signature": "old", "processStart": "recorded"}),
        encoding="utf-8",
    )
    node.signature.write_text("old", encoding="ascii")
    now = 100.0
    ticks = 0.0
    alive = True
    signals = []

    def sleep(seconds):
        nonlocal ticks
        ticks += seconds

    def connect(*args, **kwargs):
        if alive:
            raise TimeoutError("timed out during handshake")
        if not node.owner.exists():
            return SimpleNamespace(close=lambda: None)
        raise ConnectionRefusedError()

    def kill(pid, signal_number):
        nonlocal alive
        assert pid == old_pid
        signals.append(signal_number)
        if signal_number == 9:
            alive = False

    def start(*args, **kwargs):
        assert signals == expected_signals
        assert not alive
        assert not any(path.exists() for path in (node.socket, node.owner, node.signature, node.unresponsive))
        node.socket.touch()
        # The first startup probe runs after the new owner record is written.
        monkeypatch.setattr(
            codex_app_server, "_connect_local_websocket", lambda *a, **kw: SimpleNamespace(close=lambda: None)
        )
        return SimpleNamespace(pid=new_pid, poll=lambda: None)

    monkeypatch.setattr(
        codex_app_server, "time",
        SimpleNamespace(time=lambda: now, monotonic=lambda: ticks, sleep=sleep),
    )
    monkeypatch.setattr(codex_app_server, "_connect_local_websocket", connect)
    monkeypatch.setattr(codex_app_server, "_pid_alive", lambda pid: pid == old_pid and alive)
    monkeypatch.setattr(codex_app_server, "_process_start_identity", lambda pid: (identity, False))
    monkeypatch.setattr(codex_app_server.os, "kill", kill)
    monkeypatch.setattr(codex_app_server.subprocess, "Popen", start)

    if legacy_marker:
        node.unresponsive.write_text(str(now), encoding="ascii")

    for elapsed in observations[:-1]:
        now = 100.0 + elapsed
        with pytest.raises(RuntimeError, match="temporarily unavailable; retry shortly"):
            codex_app_server._SharedCodexRuntime().ensure(**node.options)
        assert not signals

    now = 100.0 + observations[-1]
    peer = codex_app_server._SharedCodexRuntime()
    if expected_signals:
        assert peer.ensure(**node.options) == node.socket
        assert json.loads(node.owner.read_text(encoding="utf-8"))["pid"] == new_pid
        assert not node.unresponsive.exists()
    else:
        with pytest.raises(RuntimeError, match="temporarily unavailable; retry shortly"):
            peer.ensure(**node.options)
        assert node.socket.exists()
        assert json.loads(node.owner.read_text(encoding="utf-8"))["pid"] == old_pid
        assert node.signature.read_text(encoding="ascii") == "old"
        assert tuple(map(float, node.unresponsive.read_text(encoding="ascii").split())) == (
            100.0 + expected_start, now
        )
    assert signals == expected_signals


def test_stop_after_peer_replacement_preserves_running_peer(node):
    runtime = codex_app_server._SharedCodexRuntime()
    runtime._process = SimpleNamespace(pid=12001, poll=lambda: 0)
    runtime._socket_path = node.socket
    runtime._signature_path = node.signature
    node.socket.touch()
    node.signature.write_text("peer", encoding="ascii")
    node.owner.write_text(json.dumps({"pid": 12002, "signature": "peer"}), encoding="utf-8")

    runtime.stop()

    assert all(path.exists() for path in (node.socket, node.signature, node.owner))


def test_probe_uses_two_second_handshake_and_returns_immediately_when_absent(monkeypatch, node):
    options = []

    def connect(path, **kwargs):
        options.append(kwargs)
        return SimpleNamespace(close=lambda: None)

    monkeypatch.setattr(codex_app_server, "_connect_local_websocket", connect)
    runtime = codex_app_server._SharedCodexRuntime()
    assert runtime._probe_socket(node.socket) is codex_app_server._SocketState.ABSENT
    assert not options
    node.socket.touch()
    assert runtime._probe_socket(node.socket) is codex_app_server._SocketState.READY
    assert options[0]["open_timeout"] == 2.0
    assert options[0]["close_timeout"] == 0.2


def test_startup_probe_respects_remaining_deadline(monkeypatch, node):
    now = 0.0
    probes = []

    def advance(seconds):
        nonlocal now
        now += seconds

    def connect(path, *, open_timeout, close_timeout, **kwargs):
        probes.append((open_timeout, close_timeout))
        advance(open_timeout)
        raise TimeoutError("timed out during handshake")

    def start(*args, **kwargs):
        node.socket.touch()
        return SimpleNamespace(
            pid=12002, poll=lambda: None, terminate=lambda: None, wait=lambda **kw: 0
        )

    monkeypatch.setattr(codex_app_server, "_START_TIMEOUT_SECONDS", 0.1)
    monkeypatch.setattr(
        codex_app_server, "time", SimpleNamespace(monotonic=lambda: now, sleep=advance)
    )
    monkeypatch.setattr(codex_app_server, "_connect_local_websocket", connect)
    monkeypatch.setattr(codex_app_server.subprocess, "Popen", start)

    with pytest.raises(RuntimeError, match="Timed out waiting"):
        codex_app_server._SharedCodexRuntime().ensure(**node.options)

    assert now == pytest.approx(0.1)
    assert 0 < sum(probes[0]) <= 0.1


def test_unresponsive_probe_logs_exception_and_rate_limits_across_runtimes(monkeypatch, node, caplog):
    now = 100.0

    def connect(path, **kwargs):
        raise TimeoutError("timed out during handshake")

    node.socket.touch()
    peer_socket = node.socket.with_name("peer.sock")
    peer_socket.touch()
    monkeypatch.setattr(codex_app_server, "_last_probe_warning", None, raising=False)
    monkeypatch.setattr(codex_app_server, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(codex_app_server, "_connect_local_websocket", connect)

    assert (
        codex_app_server._SharedCodexRuntime()._probe_socket(node.socket)
        is codex_app_server._SocketState.UNRESPONSIVE
    )
    now += 29
    assert (
        codex_app_server._SharedCodexRuntime()._probe_socket(peer_socket)
        is codex_app_server._SocketState.UNRESPONSIVE
    )
    warnings = [record for record in caplog.records if record.name == codex_app_server.__name__]
    assert len(warnings) == 1
    assert warnings[0].levelname == "WARNING"
    assert "TimeoutError" in warnings[0].message
    assert str(node.socket) in warnings[0].message

    now += 1
    codex_app_server._SharedCodexRuntime()._probe_socket(peer_socket)
    warnings = [record for record in caplog.records if record.name == codex_app_server.__name__]
    assert len(warnings) == 2
    assert str(peer_socket) in warnings[1].message
