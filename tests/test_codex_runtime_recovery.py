import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from novelvideo.chat import codex_app_server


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
    assert not list(node.leases.iterdir())
    recovered = True
    socket_path, lease_path = runtime.acquire(**node.options)
    try:
        assert socket_path == node.socket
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
