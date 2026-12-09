"""Shared home-node Codex App Server transport.

Codex threads remain project-scoped, but the Rust runtime is expensive enough
that it must not be spawned once per chat turn.  This module owns one local
App Server process per ``CODEX_HOME`` and gives each turn a lightweight
WebSocket connection over its private Unix socket.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import stat
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from enum import Enum, auto
from pathlib import Path
from typing import Callable, Iterator

from novelvideo.freezone.agent_canvas_metrics import count

logger = logging.getLogger(__name__)

_SERVER_REQUEST_REFUSALS = {
    "item/commandExecution/requestApproval": {"decision": "decline"},
    "item/fileChange/requestApproval": {"decision": "decline"},
    "item/permissions/requestApproval": {"permissions": {}, "scope": "turn"},
    "mcpServer/elicitation/request": {"action": "decline", "content": None, "_meta": None},
    "item/tool/requestUserInput": {"answers": {}},
    "item/tool/call": {
        "contentItems": [
            {"type": "inputText", "text": "DramaClaw does not run client-side dynamic tools."}
        ],
        "success": False,
    },
    "execCommandApproval": {
        "decision": {"denied": {"rejection": "DramaClaw does not use Codex approvals."}}
    },
    "applyPatchApproval": {
        "decision": {"denied": {"rejection": "DramaClaw does not use Codex approvals."}}
    },
}

_CONNECT_TIMEOUT_SECONDS = 10.0
# The first Intel launch under Rosetta may take over 20 seconds. Coordination
# locks also wait for that startup so another worker cannot fail halfway through it.
_START_TIMEOUT_SECONDS = 60.0
_MAX_MESSAGE_BYTES = 128 << 20
_NODE_ENV_ALLOWLIST = {
    "ALL_PROXY",
    "CODEX_HOME",
    "DRAMACLAW_CODEX_GATEWAY_BASE_URL",
    "HOME",
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "NO_PROXY",
    "PATH",
    "SSL_CERT_DIR",
    "SSL_CERT_FILE",
    "TMPDIR",
    "TZ",
    "SYSTEMROOT",
    "WINDIR",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "LOCALAPPDATA",
    "APPDATA",
}
_TURN_METADATA_NAMES = (
    "dramaclaw_gateway_api_key",
    "dramaclaw_control_context_capability",
)
_DEBUG_METADATA_RE = re.compile(
    r"responsesapi_client_metadata: Some\(\{.*?\}\)(?=, additional_context:)",
    re.DOTALL,
)
_JSON_METADATA_RE = re.compile(
    rf'("(?:{"|".join(_TURN_METADATA_NAMES)})"\s*:\s*")[^"]*(")'
)
_ESCAPED_JSON_METADATA_RE = re.compile(
    rf'(\\"(?:{"|".join(_TURN_METADATA_NAMES)})\\"\s*:\s*\\")[^"\\]*(\\")'
)


class CodexRuntimeError(RuntimeError):
    """The local App Server could not start or initialize its transport."""


class CodexAppServerNotRunning(CodexRuntimeError):
    """There is no accepting node socket to attach to."""


def _active_turn_probe() -> bool:
    return False


def set_active_turn_probe(fn: Callable[[], bool]) -> None:
    global _active_turn_probe
    _active_turn_probe = fn


def _node_busy(leases_dir: Path) -> bool:
    if _remove_stale_client_leases(leases_dir):
        return True
    try:
        return _active_turn_probe()
    except Exception:
        return True


def _connect_local_websocket(socket_path: Path, **options):
    from websockets.sync.client import unix_connect

    if os.name != "nt":
        return unix_connect(str(socket_path), **options)
    from novelvideo.chat.codex_app_server_windows import connect_unix_socket

    started = time.monotonic()
    stream = connect_unix_socket(socket_path, options["open_timeout"])
    try:
        # A preconnected socket avoids CPython's missing Windows AF_UNIX encoder.
        # unix_connect also suppresses TCP options and proxy discovery.
        options["open_timeout"] = max(
            0.0, options["open_timeout"] - (time.monotonic() - started)
        )
        return unix_connect(sock=stream, **options)
    except BaseException:
        stream.close()
        raise


def _refuse_server_request(method: str, params: dict | None) -> dict:
    """Refuse native authority and user input outside DramaClaw's MCP boundary."""
    listed = method in _SERVER_REQUEST_REFUSALS
    logger.warning(
        "codex_server_request_refused method=%s listed=%s",
        method,
        "true" if listed else "false",
    )
    name = method if listed else "unlisted"
    count(f"codex_server_request_refused.{name}")
    return _SERVER_REQUEST_REFUSALS.get(method, {})


def _control_dir() -> Path:
    """Return the short, private system root for node-local IPC files."""

    # macOS limits Unix-domain socket paths to roughly 104 bytes. CODEX_HOME is
    # intentionally below the configured state root and can easily exceed that.
    # These files are operating-system IPC state, not DramaClaw runtime data, so
    # keep them under a fixed short path instead of following TMPDIR/runtime.
    if os.name == "nt":
        from novelvideo.chat.codex_app_server_windows import private_control_root

        return private_control_root()
    uid = os.getuid()
    path = Path("/tmp") / f"claymore-{uid}"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    mode = path.lstat().st_mode
    if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
        raise RuntimeError(f"Unsafe Codex App Server control directory: {path}")
    path.chmod(0o700)
    return path


def _runtime_root() -> Path:
    configured = str(os.environ.get("NOVELVIDEO_RUNTIME_DIR", "") or "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    data_root = str(os.environ.get("NOVELVIDEO_DATA_ROOT", "") or "").strip()
    if data_root:
        return (Path(data_root).expanduser() / "runtime").resolve()
    return Path(__file__).resolve().parents[3] / "runtime"


def _control_paths(codex_home: Path) -> tuple[Path, Path, Path]:
    identity = hashlib.sha256(str(codex_home.resolve()).encode("utf-8")).hexdigest()[
        :16
    ]
    control_dir = _control_dir() / identity
    if os.name == "nt":
        from novelvideo.chat.codex_app_server_windows import prepare_private_directory

        prepare_private_directory(control_dir)
    else:
        control_dir.mkdir(mode=0o700, exist_ok=True)
    mode = control_dir.lstat().st_mode
    if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
        raise RuntimeError(f"Unsafe Codex App Server node directory: {control_dir}")
    if os.name != "nt":
        control_dir.chmod(0o700)
    return (
        control_dir / "app-server.sock",
        control_dir / "node-runtime.lock",
        control_dir / "app-server.signature",
    )


def _coordination_paths(codex_home: Path) -> tuple[Path, Path, Path]:
    """Return owner, drain, and active-lease paths shared by API workers."""

    socket_path, _lock_path, _signature_path = _control_paths(codex_home)
    control_dir = socket_path.parent
    leases_dir = control_dir / "active-clients"
    if os.name == "nt":
        from novelvideo.chat.codex_app_server_windows import prepare_private_directory

        prepare_private_directory(leases_dir)
    else:
        leases_dir.mkdir(mode=0o700, exist_ok=True)
        leases_dir.chmod(0o700)
    return (
        control_dir / "app-server.owner.json",
        control_dir / "app-server.drain",
        leases_dir,
    )


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        from novelvideo.chat.codex_app_server_windows import pid_alive

        return pid_alive(pid)
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _remove_stale_client_leases(leases_dir: Path) -> list[Path]:
    active: list[Path] = []
    for lease_path in leases_dir.glob("*.json"):
        try:
            payload = json.loads(lease_path.read_text(encoding="utf-8"))
            worker_pid = int(payload.get("workerPid", 0))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            worker_pid = 0
        if _pid_alive(worker_pid):
            active.append(lease_path)
            continue
        try:
            lease_path.unlink(missing_ok=True)
        except OSError:
            pass
    return active


def _app_server_log_path(codex_home: Path) -> Path:
    identity = hashlib.sha256(str(codex_home.resolve()).encode("utf-8")).hexdigest()[
        :16
    ]
    log_dir = _runtime_root() / "codex" / "logs"
    log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    log_dir.chmod(0o700)
    return log_dir / f"app-server-{identity}.log"


def _signature_digest(signature: tuple[object, ...]) -> str:
    payload = json.dumps(signature, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _node_process_env(env: dict[str, str]) -> dict[str, str]:
    # This process is shared by all projects on a home node. Use an allowlist:
    # provider-specific secrets are too numerous to safely enumerate, and one
    # ambient credential would silently become authority for every project.
    return {key: value for key, value in env.items() if key in _NODE_ENV_ALLOWLIST}


def _redact_legacy_log_body(body: str) -> str:
    redacted = _DEBUG_METADATA_RE.sub(
        'responsesapi_client_metadata: Some({"<redacted>": "<redacted>"})',
        body,
    )
    redacted = _JSON_METADATA_RE.sub(r"\1<redacted>\2", redacted)
    return _ESCAPED_JSON_METADATA_RE.sub(r"\1<redacted>\2", redacted)


def _sanitize_legacy_turn_metadata(codex_home: Path) -> int:
    """Remove credentials left by an older stock 0.147 runtime.

    The patched runtime prevents new writes. This one-time-per-process scan is
    still needed because CODEX_HOME is persistent and may predate the patch.
    ``secure_delete`` plus ``VACUUM`` removes superseded SQLite page contents;
    truncating WAL removes the second copy.
    """

    database = codex_home / "logs_2.sqlite"
    if not database.is_file():
        return 0
    connection = sqlite3.connect(database, timeout=10)
    changed = 0
    try:
        connection.execute("PRAGMA secure_delete=ON")
        table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='logs'"
        ).fetchone()
        if table is None:
            return 0
        columns = {str(row[1]) for row in connection.execute("PRAGMA table_info(logs)")}
        if "feedback_log_body" not in columns:
            return 0
        for row_id, body in connection.execute(
            "SELECT rowid, feedback_log_body FROM logs"
        ).fetchall():
            if not isinstance(body, str):
                continue
            redacted = _redact_legacy_log_body(body)
            if redacted == body:
                continue
            connection.execute(
                "UPDATE logs SET feedback_log_body=? WHERE rowid=?",
                (redacted, row_id),
            )
            changed += 1
        connection.commit()
        if changed:
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            connection.execute("VACUUM")
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        connection.close()
    return changed


class _SocketState(Enum):
    READY = auto()
    ABSENT = auto()
    UNRESPONSIVE = auto()


def _read_runtime_owner(owner_path: Path) -> tuple[int, str]:
    try:
        owner = json.loads(owner_path.read_text(encoding="utf-8"))
        return int(owner.get("pid", 0)), str(owner.get("signature", ""))
    except (OSError, AttributeError, ValueError, TypeError, OverflowError):
        return 0, ""


class _SharedCodexRuntime:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._process: subprocess.Popen[bytes] | None = None
        self._signature: tuple[object, ...] | None = None
        self._socket_path: Path | None = None
        self._signature_path: Path | None = None

    @staticmethod
    def _probe_socket(socket_path: Path) -> _SocketState:
        try:
            socket_path.stat()
            probe = _connect_local_websocket(
                socket_path,
                uri="ws://localhost/rpc",
                compression=None,
                open_timeout=0.2,
                close_timeout=0.2,
                max_size=_MAX_MESSAGE_BYTES,
            )
        except (FileNotFoundError, ConnectionRefusedError):
            return _SocketState.ABSENT
        except OSError as exc:
            if getattr(exc, "winerror", None) == 10061:  # WSAECONNREFUSED
                return _SocketState.ABSENT
            return _SocketState.UNRESPONSIVE
        except Exception:
            return _SocketState.UNRESPONSIVE
        probe.close()
        return _SocketState.READY

    def _owner_alive(self, socket_path: Path, owner_pid: int) -> bool:
        process = self._process
        if process is not None:
            if process.pid == owner_pid:
                return process.poll() is None
            if self._socket_path == socket_path and process.poll() is None:
                return True
        if not _pid_alive(owner_pid):
            return False
        if sys.platform == "linux":
            # A peer's exited child may remain a zombie until its worker reaps it.
            try:
                info = Path(f"/proc/{owner_pid}/stat").read_text(encoding="utf-8", errors="replace")
                return not info.rpartition(")")[2].startswith((" Z ", " X "))
            except OSError:
                pass
        return True

    def ensure(
        self,
        *,
        codex_bin: Path,
        codex_home: Path,
        env: dict[str, str],
        config_overrides: tuple[str, ...],
    ) -> Path:
        from portalocker import Lock

        socket_path, lock_path, signature_path = _control_paths(codex_home)
        owner_path, drain_path, leases_dir = _coordination_paths(codex_home)
        signature = (
            str(codex_bin),
            str(codex_home),
            config_overrides,
            env.get("DRAMACLAW_CODEX_GATEWAY_BASE_URL", ""),
        )
        signature_digest = _signature_digest(signature)
        with self._lock:
            with Lock(str(lock_path), mode="a", timeout=_START_TIMEOUT_SECONDS):
                if drain_path.exists():
                    if _node_busy(leases_dir):
                        raise RuntimeError(
                            "Codex App Server is applying new Agent configuration; retry shortly"
                        )
                    if not self._stop_node_runtime_locked(
                        socket_path=socket_path,
                        signature_path=signature_path,
                        owner_path=owner_path,
                    ):
                        raise RuntimeError(
                            "Codex App Server requires an API restart to apply the new "
                            "Agent configuration"
                        )
                    drain_path.unlink(missing_ok=True)

                # A peer worker may have stopped this worker's child and already
                # replaced it while this Python worker stayed alive. Discard the
                # exited child's process-local identity before inspecting the
                # shared socket; the replacement is identified by node state.
                if self._process is not None and self._process.poll() is not None:
                    self._process = None
                    self._signature = None
                    self._socket_path = None
                    self._signature_path = None
                socket_state = self._probe_socket(socket_path)
                owner_pid, _ = _read_runtime_owner(owner_path)
                if socket_state is _SocketState.READY:
                    existing_digest = ""
                    try:
                        existing_digest = signature_path.read_text(
                            encoding="ascii"
                        ).strip()
                    except OSError:
                        pass
                    local_owns_runtime = (
                        self._process is not None
                        and self._process.poll() is None
                        and self._process.pid == owner_pid
                    )
                    if (
                        local_owns_runtime
                        and self._signature is not None
                        and self._signature != signature
                    ) or (existing_digest and existing_digest != signature_digest):
                        raise RuntimeError(
                            "Codex App Server is already running with different node-level "
                            "gateway configuration; restart the API before using the new configuration"
                        )
                    return socket_path

                # Codex can keep listening behind this symlink during a failed
                # handshake. Preserve the rendezvous until both checks say it is stale.
                if socket_state is not _SocketState.ABSENT or self._owner_alive(
                    socket_path, owner_pid
                ):
                    raise RuntimeError("Codex App Server is temporarily unavailable; retry shortly")

                try:
                    socket_path.unlink(missing_ok=True)
                    signature_path.unlink(missing_ok=True)
                    owner_path.unlink(missing_ok=True)
                except OSError as exc:
                    raise RuntimeError(
                        f"Cannot clear stale Codex App Server control state: {exc}"
                    ) from exc

                codex_home.mkdir(parents=True, exist_ok=True)
                _sanitize_legacy_turn_metadata(codex_home)
                command = [str(codex_bin)]
                for override in config_overrides:
                    command.extend(("--config", override))
                command.extend(("app-server", "--listen", f"unix://{socket_path}"))
                # Project identity belongs to a thread's MCP process, never to the
                # shared node runtime. Keeping it here would make the first project
                # to start Codex become ambient authority for every later project.
                process_env = _node_process_env(env)
                process_env["CODEX_HOME"] = str(codex_home)
                log_path = _app_server_log_path(codex_home)
                log_path.touch(mode=0o600, exist_ok=True)
                log_path.chmod(0o600)
                with log_path.open("ab") as log_file:
                    self._process = subprocess.Popen(
                        command,
                        cwd=codex_home,
                        env=process_env,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=log_file,
                    )
                self._signature = signature
                self._socket_path = socket_path
                self._signature_path = signature_path
                owner_path.write_text(
                    json.dumps(
                        {
                            "pid": self._process.pid,
                            "signature": signature_digest,
                        },
                        separators=(",", ":"),
                    ),
                    encoding="utf-8",
                )
                owner_path.chmod(0o600)

                deadline = time.monotonic() + _START_TIMEOUT_SECONDS
                while time.monotonic() < deadline:
                    if self._probe_socket(socket_path) is _SocketState.READY:
                        signature_path.write_text(signature_digest, encoding="ascii")
                        return socket_path
                    if self._process.poll() is not None:
                        self._process = None
                        self._signature = None
                        self._socket_path = None
                        self._signature_path = None
                        owner_path.unlink(missing_ok=True)
                        detail = ""
                        try:
                            detail = log_path.read_text(
                                encoding="utf-8", errors="replace"
                            )[-2000:].strip()
                        except OSError:
                            pass
                        raise RuntimeError(
                            detail
                            or "Codex App Server exited before its socket was ready"
                        )
                    time.sleep(0.05)

                self.stop()
                raise RuntimeError("Timed out waiting for the shared Codex App Server")

    def acquire(
        self,
        *,
        codex_bin: Path,
        codex_home: Path,
        env: dict[str, str],
        config_overrides: tuple[str, ...],
    ) -> tuple[Path, Path]:
        """Lease the node runtime without crossing a cross-worker drain."""
        from portalocker import Lock

        with self._lock:
            _socket_path, lock_path, _signature_path = _control_paths(codex_home)
            _owner_path, drain_path, leases_dir = _coordination_paths(codex_home)
            with Lock(str(lock_path), mode="a", timeout=_START_TIMEOUT_SECONDS):
                _remove_stale_client_leases(leases_dir)
                if drain_path.exists():
                    raise RuntimeError(
                        "Codex App Server is applying new Agent configuration; retry shortly"
                    )
                lease_path = leases_dir / f"{os.getpid()}-{uuid.uuid4().hex}.json"
                lease_path.write_text(
                    json.dumps(
                        {
                            "workerPid": os.getpid(),
                            "threadId": threading.get_ident(),
                        },
                        separators=(",", ":"),
                    ),
                    encoding="utf-8",
                )
                lease_path.chmod(0o600)
            try:
                socket_path = self.ensure(
                    codex_bin=codex_bin,
                    codex_home=codex_home,
                    env=env,
                    config_overrides=config_overrides,
                )
            except Exception:
                self.release(codex_home, lease_path)
                raise
            else:
                return socket_path, lease_path

    def release(self, codex_home: Path, lease_path: Path | None = None) -> None:
        """Release a cross-worker lease and finish a pending node drain."""
        from portalocker import Lock

        with self._lock:
            socket_path, lock_path, signature_path = _control_paths(codex_home)
            owner_path, drain_path, leases_dir = _coordination_paths(codex_home)
            with Lock(str(lock_path), mode="a", timeout=_START_TIMEOUT_SECONDS):
                if lease_path is not None:
                    lease_path.unlink(missing_ok=True)
                if drain_path.exists() and not _node_busy(leases_dir):
                    if self._stop_node_runtime_locked(
                        socket_path=socket_path,
                        signature_path=signature_path,
                        owner_path=owner_path,
                    ):
                        drain_path.unlink(missing_ok=True)

    def request_restart(self, codex_home: Path) -> str:
        """Drain and stop the shared node runtime across API workers."""
        from portalocker import Lock

        with self._lock:
            socket_path, lock_path, signature_path = _control_paths(codex_home)
            owner_path, drain_path, leases_dir = _coordination_paths(codex_home)
            with Lock(str(lock_path), mode="a", timeout=_START_TIMEOUT_SECONDS):
                drain_path.touch(mode=0o600, exist_ok=True)
                drain_path.chmod(0o600)
                if _node_busy(leases_dir):
                    return "draining"
                if self._stop_node_runtime_locked(
                    socket_path=socket_path,
                    signature_path=signature_path,
                    owner_path=owner_path,
                ):
                    drain_path.unlink(missing_ok=True)
                    return "stopped"
                return "restart_required"

    def _stop_node_runtime_locked(
        self,
        *,
        socket_path: Path,
        signature_path: Path,
        owner_path: Path,
    ) -> bool:
        """Stop the recorded App Server owner while holding the node lock."""
        socket_state = self._probe_socket(socket_path)
        owner_pid, owner_signature = _read_runtime_owner(owner_path)
        if socket_state is _SocketState.ABSENT:
            if self._owner_alive(socket_path, owner_pid):
                return False
            for path in (socket_path, signature_path, owner_path):
                path.unlink(missing_ok=True)
            return True
        if socket_state is not _SocketState.READY:
            return False

        try:
            current_signature = signature_path.read_text(encoding="ascii").strip()
        except OSError:
            current_signature = ""
        if (
            owner_pid <= 0
            or not owner_signature
            or owner_signature != current_signature
        ):
            return False

        local_process = self._process
        if local_process is not None and local_process.pid == owner_pid:
            local_process.terminate()
        else:
            try:
                os.kill(owner_pid, 15)
            except ProcessLookupError:
                pass
            except PermissionError:
                return False

        def stopped() -> bool:
            return (
                not self._owner_alive(socket_path, owner_pid)
                and self._probe_socket(socket_path) is _SocketState.ABSENT
            )

        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and not stopped():
            time.sleep(0.05)
        if not stopped() and self._probe_socket(socket_path) is _SocketState.READY:
            try:
                if local_process is not None and local_process.pid == owner_pid:
                    local_process.kill()
                else:
                    os.kill(owner_pid, 9)
            except ProcessLookupError:
                pass
            except PermissionError:
                return False
            deadline = time.monotonic() + 1
            while time.monotonic() < deadline and not stopped():
                time.sleep(0.05)
        if not stopped():
            return False

        if local_process is not None and local_process.pid == owner_pid:
            self._process = None
            self._signature = None
            self._socket_path = None
            self._signature_path = None
        for path in (socket_path, signature_path, owner_path):
            path.unlink(missing_ok=True)
        return True

    def stop(self) -> None:
        with self._lock:
            process = self._process
            self._process = None
            self._signature = None
            socket_path = self._socket_path
            signature_path = self._signature_path
            self._socket_path = None
            self._signature_path = None
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=1)
        owner_path = (
            socket_path.parent / "app-server.owner.json"
            if socket_path is not None
            else None
        )
        for path in (socket_path, signature_path, owner_path):
            if path is not None:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass


_RUNTIME = _SharedCodexRuntime()


def stop_shared_codex_runtime() -> None:
    """Drop the node runtime when turn-secret cleanup cannot be proven."""

    _RUNTIME.stop()


def _resolve_codex_home(codex_home: Path | None) -> Path:
    if codex_home is None:
        from novelvideo import config as app_config

        configured = os.environ.get("DRAMACLAW_CODEX_HOME", "").strip()
        codex_home = (
            Path(configured).expanduser()
            if configured
            else Path(app_config.STATE_DIR) / ".codex-app-server"
        )
    return codex_home


def restart_shared_codex_runtime_when_idle(codex_home: Path | None = None) -> str:
    """Apply new node-level configuration without interrupting active turns."""
    return _RUNTIME.request_restart(_resolve_codex_home(codex_home))


def complete_pending_drain(codex_home: Path | None = None) -> None:
    """Stop a drained node once its leases and running turns are gone."""
    _RUNTIME.release(_resolve_codex_home(codex_home))


def _resolve_codex_bin(config) -> Path:
    if not config.codex_bin:
        raise RuntimeError(
            "CODEX_BIN must point to the DramaClaw-patched Codex runtime"
        )
    path = Path(config.codex_bin)
    if not path.exists():
        raise RuntimeError(f"Codex binary not found: {path}")
    return path


class _UnixSocketCodexClient:
    """Build the SDK client lazily so importing chat does not require Codex."""

    @staticmethod
    def create(config, socket_path: Path):
        from openai_codex.client import CodexClient as SdkCodexClient
        from openai_codex.errors import CodexError, TransportClosedError
        from websockets.exceptions import ConnectionClosed

        class Client(SdkCodexClient):
            def __init__(self) -> None:
                # The upstream SDK defaults to accepting native command/file
                # approvals. Always override it, even though current threads
                # also run with approval_mode=deny_all and a read-only sandbox.
                super().__init__(
                    config=config, approval_handler=_refuse_server_request
                )
                self._socket_path = socket_path
                self._websocket = None

            def start(self) -> None:
                if self._websocket is not None:
                    return
                self._websocket = _connect_local_websocket(
                    self._socket_path,
                    uri="ws://localhost/rpc",
                    compression=None,
                    max_size=_MAX_MESSAGE_BYTES,
                    open_timeout=_CONNECT_TIMEOUT_SECONDS,
                )
                self._reader_thread = threading.Thread(
                    target=self._reader_loop,
                    daemon=True,
                )
                self._reader_thread.start()

            def close(self) -> None:
                websocket = self._websocket
                self._websocket = None
                if websocket is not None:
                    websocket.close()
                reader = self._reader_thread
                if (
                    reader is not None
                    and reader.is_alive()
                    and reader is not threading.current_thread()
                ):
                    reader.join(timeout=0.5)

            def _write_message(self, payload) -> None:
                websocket = self._websocket
                if websocket is None:
                    raise TransportClosedError(
                        "Codex App Server connection is not running"
                    )
                with self._lock:
                    try:
                        websocket.send(json.dumps(payload))
                    except ConnectionClosed as exc:
                        raise TransportClosedError(
                            "Codex App Server connection closed"
                        ) from exc

            def _read_message(self):
                websocket = self._websocket
                if websocket is None:
                    raise TransportClosedError(
                        "Codex App Server connection is not running"
                    )
                try:
                    raw = websocket.recv()
                except ConnectionClosed as exc:
                    raise TransportClosedError(
                        "Codex App Server connection closed"
                    ) from exc
                if not isinstance(raw, str):
                    raise CodexError("Codex App Server sent a non-text WebSocket frame")
                try:
                    message = json.loads(raw)
                except json.JSONDecodeError as exc:
                    raise CodexError("Codex App Server sent invalid JSON-RPC") from exc
                if not isinstance(message, dict):
                    raise CodexError(
                        "Codex App Server sent an invalid JSON-RPC payload"
                    )
                return message

        return Client()


@contextmanager
def attach_shared_codex(config_or_codex_home) -> Iterator[object]:
    """Attach to a running node without leasing it or waiting for its drain."""
    from openai_codex import Codex, CodexConfig
    from openai_codex._initialize_metadata import validate_initialize_metadata

    if isinstance(config_or_codex_home, (str, Path)):
        codex_home = Path(config_or_codex_home)
        config = CodexConfig(env={"CODEX_HOME": str(codex_home)})
    else:
        config = config_or_codex_home
        home_raw = str((config.env or {}).get("CODEX_HOME", "") or "").strip()
        codex_home = _resolve_codex_home(Path(home_raw).expanduser() if home_raw else None)
    socket_path, _lock_path, _signature_path = _control_paths(codex_home)
    if _SharedCodexRuntime._probe_socket(socket_path) is not _SocketState.READY:
        raise CodexAppServerNotRunning("Codex app-server is not running")
    client = _UnixSocketCodexClient.create(config, socket_path)
    try:
        client.start()
        codex = object.__new__(Codex)
        codex._client = client
        codex._init = validate_initialize_metadata(client.initialize())
        yield codex
    finally:
        client.close()


@contextmanager
def shared_codex(config) -> Iterator[object]:
    """Open a lightweight client connection to the home-node App Server."""

    from openai_codex import Codex
    from openai_codex._initialize_metadata import validate_initialize_metadata

    env = dict(config.env or {})
    codex_home_raw = str(env.get("CODEX_HOME", "") or "").strip()
    if not codex_home_raw:
        raise RuntimeError("Shared Codex App Server requires CODEX_HOME")
    codex_home = Path(codex_home_raw)
    if not codex_home.is_absolute():
        raise RuntimeError("Shared Codex App Server requires an absolute CODEX_HOME")
    try:
        socket_path, lease_path = _RUNTIME.acquire(
            codex_bin=_resolve_codex_bin(config),
            codex_home=codex_home,
            env=env,
            config_overrides=tuple(config.config_overrides),
        )
    except Exception as exc:
        raise CodexRuntimeError(str(exc)) from exc
    client = None
    try:
        client = _UnixSocketCodexClient.create(config, socket_path)
        codex = object.__new__(Codex)
        codex._client = client
        try:
            client.start()
            codex._init = validate_initialize_metadata(client.initialize())
        except Exception as exc:
            raise CodexRuntimeError(str(exc)) from exc
        yield codex
    finally:
        try:
            if client is not None:
                client.close()
        finally:
            _RUNTIME.release(codex_home, lease_path)
