"""Shared home-node Codex App Server transport.

Codex threads remain project-scoped, but the Rust runtime is expensive enough
that it must not be spawned once per chat turn.  This module owns one local
App Server process per ``CODEX_HOME`` and gives each turn a lightweight
WebSocket connection over its private Unix socket.
Remote mode connects to a separate service using a shared token file.
The service handles restarts requested through its shared control directory.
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
from contextlib import contextmanager, suppress
from enum import Enum, auto
from functools import partial
from pathlib import Path
from typing import Callable, Iterator, NamedTuple
from urllib.parse import urlsplit

from novelvideo.freezone.agent_canvas_metrics import count

logger = logging.getLogger(__name__)

_REMOTE_URL_ENV = "DRAMACLAW_CODEX_APP_SERVER_URL"
_REMOTE_TOKEN_FILE_ENV = "DRAMACLAW_CODEX_APP_SERVER_TOKEN_FILE"
# WebSocket debug traces include the Authorization header.
_remote_transport_logger = logging.Logger(__name__ + ".transport")
_remote_transport_logger.disabled = True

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
_UNRESPONSIVE_TIMEOUT_SECONDS = 30.0
_UNRESPONSIVE_MAX_GAP_SECONDS = 120.0
_PROBE_OPEN_TIMEOUT_SECONDS = 2.0
_PROBE_CLOSE_TIMEOUT_SECONDS = 0.2
_PROBE_WARNING_INTERVAL_SECONDS = 30.0
_probe_warning_lock = threading.Lock()
_last_probe_warning: float | None = None
_MAX_MESSAGE_BYTES = 128 << 20
_NODE_LOCK_NAME = "node-runtime.lock"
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


class CodexAppServerUnavailable(CodexRuntimeError):
    """The separate service could not be asked."""


class CodexAppServerUnreachable(CodexAppServerUnavailable):
    pass


class CodexAppServerTokenRejected(CodexAppServerUnavailable):
    pass


class CodexAppServerTokenUnavailable(CodexAppServerUnavailable):
    pass


class CodexAppServerOriginRejected(CodexAppServerUnavailable):
    pass


class CodexAppServerRestarting(CodexRuntimeError):
    pass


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


def remote_app_server_url() -> str:
    return os.environ.get(_REMOTE_URL_ENV, "").strip()


def remote_control_dir() -> Path:
    return _runtime_root() / "codex" / "control"


def _open_remote_admission_lock():
    control = remote_control_dir()
    control.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Keep this inode for the lifetime of the shared volume. Closing the file
    # (including on process death) releases the lock across PID namespaces.
    return (control / "remote-admission.lock").open("a+b")


def remote_clients_active() -> bool:
    import portalocker

    with _open_remote_admission_lock() as lock:
        try:
            portalocker.lock(lock, portalocker.LOCK_EX | portalocker.LOCK_NB)
        except portalocker.exceptions.AlreadyLocked:
            return True
    return False


def remote_token_file() -> Path:
    path = os.environ.get(_REMOTE_TOKEN_FILE_ENV, "").strip()
    return Path(path).expanduser() if path else remote_control_dir() / "ws-token"


def remote_signature_path() -> Path:
    return remote_control_dir() / "app-server.signature"


def remote_drain_path() -> Path:
    return remote_control_dir() / "app-server.drain"


def request_remote_drain(*, force: bool = False, reason: str = "") -> None:
    path = remote_drain_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if force:
        from novelvideo.utils.state_index_files import write_json_atomic

        write_json_atomic(path, {"force": True, "reason": reason})
    else:
        with suppress(FileExistsError):
            path.touch(mode=0o600, exist_ok=False)


def remote_drain_state() -> str:
    try:
        marker = json.loads(remote_drain_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return "none"
    except (OSError, ValueError):
        return "drain"
    return "force" if isinstance(marker, dict) and marker.get("force") is True else "drain"


def node_signature_digest(*, codex_bin, codex_home, config_overrides, gateway_base_url) -> str:
    return _signature_digest(
        (str(codex_bin), str(codex_home), tuple(config_overrides), gateway_base_url)
    )


def _check_remote_drain(url: str) -> None:
    state = remote_drain_state()
    if state == "force":
        _connect_remote_websocket(url).close()
        raise CodexAppServerRestarting("Codex App Server service is restarting; retry shortly")
    if state == "drain":
        _connect_remote_websocket(url).close()
        raise CodexAppServerRestarting(
            "Codex App Server is applying new Agent configuration; retry shortly"
        )


def _check_remote_configuration(config, codex_home, url) -> None:
    _check_remote_drain(url)
    codex_bin = _resolve_codex_bin(config)
    try:
        signature = remote_signature_path().read_text(encoding="ascii", errors="replace").strip()
    except OSError:
        return
    if signature and signature != node_signature_digest(
        codex_bin=codex_bin, codex_home=codex_home, config_overrides=config.config_overrides,
        gateway_base_url=config.env.get("DRAMACLAW_CODEX_GATEWAY_BASE_URL", ""),
    ):
        request_remote_drain()
        raise CodexAppServerRestarting(
            "Codex App Server service is still running with the previous Agent configuration; "
            "a restart has been requested. Retry shortly. If this persists, the service operator "
            "must align the service configuration with the API."
        )


def _connect_remote_websocket(url: str):
    from websockets.exceptions import InvalidStatus
    from websockets.sync.client import connect

    try:
        authority = re.fullmatch(r"ws://(?:\[[^\]]+\]|[^:/@?#\s]+):[0-9]+/?", url)
        if not authority or not urlsplit(url).port:
            raise ValueError
    except ValueError:
        raise CodexRuntimeError(f"{_REMOTE_URL_ENV} must look like ws://<host>:<port>") from None

    try:
        token = remote_token_file().read_text(encoding="ascii").strip()
        if not token or any(not 33 <= ord(char) <= 126 for char in token):
            raise ValueError
    except (OSError, ValueError):
        raise CodexAppServerTokenUnavailable(
            "Codex App Server connection token file cannot be read. The Codex App Server service "
            "creates it in the shared runtime directory; the service operator must start the "
            "service and share that directory with the API."
        ) from None

    try:
        return connect(
            url.rstrip("/") + "/rpc", additional_headers={"Authorization": f"Bearer {token}"},
            proxy=None, compression=None, max_size=_MAX_MESSAGE_BYTES,
            open_timeout=_CONNECT_TIMEOUT_SECONDS, logger=_remote_transport_logger,
        )
    except InvalidStatus as exc:
        status = exc.response.status_code
        if status == 401:
            raise CodexAppServerTokenRejected(
                "Codex App Server service rejected the connection token (HTTP 401). The service "
                "was probably restarted with a new token, or the API and the service read "
                "different token files; the service operator must make both sides use the same "
                "token file."
            ) from None
        if status == 403:
            raise CodexAppServerOriginRejected(
                "Codex App Server service refused the connection (HTTP 403). It rejects requests "
                "that carry an Origin header; the service operator must remove whatever adds that "
                "header between the API and the service."
            ) from None
        raise CodexRuntimeError(
            f"Codex App Server service refused the connection (HTTP {status}); "
            "the service operator must check the service."
        ) from None
    except OSError as exc:
        logger.warning(
            "Codex App Server service connect failed (%s) at %s", type(exc).__name__, url
        )
        raise CodexAppServerUnreachable(
            "Codex App Server service is unreachable. It runs as a separate service that the API "
            "does not start; the service operator must start or restore it, then retry."
        ) from None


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
        control_dir / _NODE_LOCK_NAME,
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


def _process_start_identity(pid: int) -> tuple[str | None, bool]:
    """Return the process start identity and whether it has exited but still has a PID."""
    if sys.platform == "linux":
        try:
            info = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
            fields = info.rpartition(")")[2].split()
            # The first field after comm is field 3 (state). Starttime is field 22.
            return fields[19], fields[0] in {"Z", "X"}
        except (OSError, IndexError):
            pass
    elif sys.platform == "darwin":
        import ctypes
        import struct

        try:
            proc_pidinfo = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidinfo
            proc_pidinfo.argtypes = [
                ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int
            ]
            proc_pidinfo.restype = ctypes.c_int
            # PROC_PIDTBSDINFO (3) returns struct proc_bsdinfo, ending in two
            # uint64_t fields for the start time (seconds and microseconds).
            info = ctypes.create_string_buffer(136)
            if proc_pidinfo(pid, 3, 0, info, len(info)) == len(info):
                seconds, microseconds = struct.unpack_from("=QQ", info, len(info) - 16)
                return f"{seconds}.{microseconds:06d}", False

            # libproc omits zombies, but KERN_PROC_PID still returns their kinfo_proc.
            sysctl = ctypes.CDLL("/usr/lib/libSystem.B.dylib").sysctl
            sysctl.argtypes = [
                ctypes.POINTER(ctypes.c_int), ctypes.c_uint, ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_size_t), ctypes.c_void_p, ctypes.c_size_t,
            ]
            sysctl.restype = ctypes.c_int
            mib = (ctypes.c_int * 4)(1, 14, 1, pid)  # CTL_KERN, KERN_PROC, KERN_PROC_PID
            info = ctypes.create_string_buffer(648)  # 64-bit struct kinfo_proc
            size = ctypes.c_size_t(len(info))
            if sysctl(mib, len(mib), info, ctypes.byref(size), None, 0) == 0 and size.value == len(info):
                status, = struct.unpack_from("B", info, 36)  # kp_proc.p_stat
                reported_pid, = struct.unpack_from("=i", info, 40)  # kp_proc.p_pid
                uid, = struct.unpack_from("=I", info, 420)  # kp_eproc.e_ucred.cr_uid
                return None, status == 5 and reported_pid == pid and uid == os.geteuid()  # SZOMB
        except (OSError, AttributeError):
            pass
    elif os.name == "nt":
        from novelvideo.chat.codex_app_server_windows import pywintypes, win32api, win32process

        try:
            handle = win32api.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
            try:
                created = win32process.GetProcessTimes(handle)["CreationTime"]
                return created.isoformat(), False
            finally:
                handle.Close()
        except pywintypes.error:
            pass
    return None, False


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


class _OwnerState(Enum):
    GONE = auto()
    UNVERIFIED = auto()
    VERIFIED = auto()


class _RuntimeOwner(NamedTuple):
    pid: int = 0
    signature: str = ""
    process_start: str | None = None


def _read_runtime_owner(owner_path: Path) -> _RuntimeOwner:
    try:
        owner = json.loads(owner_path.read_text(encoding="utf-8"))
        start = owner.get("processStart")
        return _RuntimeOwner(
            int(owner.get("pid", 0)),
            str(owner.get("signature", "")),
            start if isinstance(start, str) and start else None,
        )
    except (OSError, AttributeError, ValueError, TypeError, OverflowError):
        return _RuntimeOwner()


def _backfill_ready_owner_locked(owner_path: Path, owner: _RuntimeOwner) -> _RuntimeOwner:
    """Record the start identity for a live legacy owner after a READY probe."""
    if owner.process_start is not None or not _pid_alive(owner.pid):
        return owner
    identity, exited = _process_start_identity(owner.pid)
    if not identity or exited:
        return owner

    from novelvideo.utils.state_index_files import write_json_atomic

    try:
        record = json.loads(owner_path.read_text(encoding="utf-8"))
        if not isinstance(record, dict) or "processStart" in record:
            return owner
        record["processStart"] = identity
        write_json_atomic(owner_path, record)
        owner_path.chmod(0o600)
    except (OSError, ValueError):
        logger.warning("Could not backfill Codex App Server owner identity at %s", owner_path)
        return owner
    return owner._replace(process_start=identity)


def _unresponsive_since(socket_path: Path, now: float) -> float:
    path = socket_path.with_suffix(".unresponsive")
    since = now
    try:
        start, last_failed = map(float, path.read_text(encoding="ascii").split())
        if 0 <= start <= last_failed <= now and now - last_failed <= _UNRESPONSIVE_MAX_GAP_SECONDS:
            since = start
    except (OSError, ValueError):
        pass
    path.write_text(f"{since} {now}", encoding="ascii")
    return since


def _clear_runtime_control(socket_path: Path, signature_path: Path, owner_path: Path) -> None:
    for path in (socket_path, signature_path, owner_path, socket_path.with_suffix(".unresponsive")):
        path.unlink(missing_ok=True)


def _warn_unresponsive_probe(socket_path: Path, exc: Exception) -> None:
    global _last_probe_warning
    with _probe_warning_lock:
        now = time.monotonic()
        if (
            _last_probe_warning is not None
            and now - _last_probe_warning < _PROBE_WARNING_INTERVAL_SECONDS
        ):
            return
        _last_probe_warning = now
    logger.warning(
        "Codex App Server probe failed (%s) at %s", type(exc).__name__, socket_path
    )


class _SharedCodexRuntime:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._process: subprocess.Popen[bytes] | None = None
        self._signature: tuple[object, ...] | None = None
        self._socket_path: Path | None = None
        self._signature_path: Path | None = None

    @staticmethod
    def _probe_socket(socket_path: Path, *, deadline: float | None = None) -> _SocketState:
        try:
            socket_path.stat()
            open_timeout = _PROBE_OPEN_TIMEOUT_SECONDS
            close_timeout = _PROBE_CLOSE_TIMEOUT_SECONDS
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Startup probe deadline elapsed")
                # Keep the handshake and its close within the same startup budget.
                close_timeout = min(close_timeout, remaining / 2)
                open_timeout = min(open_timeout, remaining - close_timeout)
            probe = _connect_local_websocket(
                socket_path,
                uri="ws://localhost/rpc",
                compression=None,
                open_timeout=open_timeout,
                close_timeout=close_timeout,
                max_size=_MAX_MESSAGE_BYTES,
            )
        except (FileNotFoundError, ConnectionRefusedError):
            return _SocketState.ABSENT
        except Exception as exc:
            if getattr(exc, "winerror", None) == 10061:  # WSAECONNREFUSED
                return _SocketState.ABSENT
            _warn_unresponsive_probe(socket_path, exc)
            return _SocketState.UNRESPONSIVE
        probe.close()
        socket_path.with_suffix(".unresponsive").unlink(missing_ok=True)
        return _SocketState.READY

    def _forget_process(self) -> None:
        self._process = None
        self._signature = None
        self._socket_path = None
        self._signature_path = None

    def _local_process(self, socket_path: Path) -> subprocess.Popen[bytes] | None:
        return self._process if self._socket_path == socket_path else None

    def _owner_state(self, socket_path: Path, owner: _RuntimeOwner) -> _OwnerState:
        process = self._local_process(socket_path)
        if process is not None:
            if process.poll() is None:
                return _OwnerState.VERIFIED
            if process.pid == owner.pid:
                return _OwnerState.GONE
        if not _pid_alive(owner.pid):
            return _OwnerState.GONE
        identity, exited = _process_start_identity(owner.pid)
        if exited:
            return _OwnerState.GONE
        if owner.process_start is None or identity is None:
            return _OwnerState.UNVERIFIED
        return _OwnerState.VERIFIED if owner.process_start == identity else _OwnerState.GONE

    def _signal_owner(self, socket_path: Path, owner: _RuntimeOwner, signal: int) -> bool:
        try:
            process = self._local_process(socket_path)
            if process is not None and process.poll() is None:
                if signal == 15:
                    process.terminate()
                else:
                    process.kill()
            else:
                state = self._owner_state(socket_path, owner)
                if state is not _OwnerState.VERIFIED:
                    return state is _OwnerState.GONE
                os.kill(owner.pid, signal)
        except ProcessLookupError:
            pass
        except PermissionError:
            return False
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
                    self._forget_process()
                socket_state = self._probe_socket(socket_path)
                owner = _read_runtime_owner(owner_path)
                if socket_state is _SocketState.READY:
                    owner = _backfill_ready_owner_locked(owner_path, owner)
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
                        and self._process.pid == owner.pid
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

                # A failed handshake alone cannot establish that the rendezvous is stale.
                owner_state = self._owner_state(socket_path, owner)
                if (
                    socket_state is not _SocketState.ABSENT
                    or owner_state is not _OwnerState.GONE
                ):
                    retry_reason = self._recover_unresponsive_runtime_locked(
                        socket_path, owner, owner_state
                    )
                    if retry_reason is not None:
                        raise RuntimeError(retry_reason)

                try:
                    _clear_runtime_control(socket_path, signature_path, owner_path)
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
                            "processStart": _process_start_identity(self._process.pid)[0],
                        },
                        separators=(",", ":"),
                    ),
                    encoding="utf-8",
                )
                owner_path.chmod(0o600)

                deadline = time.monotonic() + _START_TIMEOUT_SECONDS
                while time.monotonic() < deadline:
                    if self._probe_socket(socket_path, deadline=deadline) is _SocketState.READY:
                        signature_path.write_text(signature_digest, encoding="ascii")
                        return socket_path
                    if self._process.poll() is not None:
                        self._forget_process()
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
                    time.sleep(max(0.0, min(0.05, deadline - time.monotonic())))

                self._stop_local_runtime_locked(socket_path, signature_path)
                raise RuntimeError("Timed out waiting for the shared Codex App Server")

    def _recover_unresponsive_runtime_locked(
        self, socket_path: Path, owner: _RuntimeOwner, owner_state: _OwnerState
    ) -> str | None:
        """Return the retry reason, or None after confirming termination."""
        now = time.time()
        since = _unresponsive_since(socket_path, now)
        retry = "Codex App Server is temporarily unavailable; retry shortly."
        if owner_state is not _OwnerState.VERIFIED:
            return f"{retry} Automatic replacement requires a verified owner."
        if now - since < _UNRESPONSIVE_TIMEOUT_SECONDS:
            return (
                f"{retry} Failed retries no more than {_UNRESPONSIVE_MAX_GAP_SECONDS:g} seconds "
                f"apart can trigger replacement after {_UNRESPONSIVE_TIMEOUT_SECONDS:g} seconds."
            )
        if not self._terminate_owner_locked(socket_path, owner):
            return f"{retry} Could not confirm that the previous instance stopped."
        return None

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
        process = self._local_process(socket_path)
        if process is not None and process.poll() is not None:
            self._forget_process()
        socket_state = self._probe_socket(socket_path)
        owner = _read_runtime_owner(owner_path)
        if socket_state is not _SocketState.READY:
            owner_state = self._owner_state(socket_path, owner)
            if socket_state is _SocketState.UNRESPONSIVE:
                if self._recover_unresponsive_runtime_locked(socket_path, owner, owner_state) is not None:
                    return False
            elif owner_state is not _OwnerState.GONE:
                return False
            _clear_runtime_control(socket_path, signature_path, owner_path)
            return True

        owner = _backfill_ready_owner_locked(owner_path, owner)
        try:
            current_signature = signature_path.read_text(encoding="ascii").strip()
        except OSError:
            current_signature = ""
        if (
            owner.pid <= 0
            or not owner.signature
            or owner.signature != current_signature
            or self._owner_state(socket_path, owner) is not _OwnerState.VERIFIED
        ):
            return False

        if not self._terminate_owner_locked(socket_path, owner):
            return False
        _clear_runtime_control(socket_path, signature_path, owner_path)
        return True

    def _terminate_owner_locked(self, socket_path: Path, owner: _RuntimeOwner) -> bool:
        for signal, wait_seconds in ((15, 3), (9, 1)):
            if not self._signal_owner(socket_path, owner, signal):
                return False
            deadline = time.monotonic() + wait_seconds
            while self._owner_state(socket_path, owner) is not _OwnerState.GONE:
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.05)
            else:
                if self._probe_socket(socket_path) is not _SocketState.ABSENT:
                    return False
                if self._local_process(socket_path) is not None:
                    self._forget_process()
                return True
        return False

    def _stop_local_runtime_locked(self, socket_path: Path, signature_path: Path) -> None:
        process = self._local_process(socket_path)
        self._forget_process()
        if process is None or process.poll() is not None:
            # Another worker may already have replaced the exited child.
            return
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=1)
        try:
            _clear_runtime_control(
                socket_path, signature_path, socket_path.with_name("app-server.owner.json")
            )
        except OSError:
            pass

    def stop(self) -> None:
        from portalocker import Lock

        with self._lock:
            socket_path = self._socket_path
            signature_path = self._signature_path
            if socket_path is not None and signature_path is not None:
                lock_path = socket_path.with_name(_NODE_LOCK_NAME)
                with Lock(str(lock_path), mode="a", timeout=_START_TIMEOUT_SECONDS):
                    self._stop_local_runtime_locked(socket_path, signature_path)


_RUNTIME = _SharedCodexRuntime()


def stop_shared_codex_runtime() -> None:
    """Drop the node runtime when turn-secret cleanup cannot be proven."""

    if remote_app_server_url():
        request_remote_drain(force=True, reason="turn-secret cleanup could not be verified")
        logger.warning("Forced Codex App Server restart requested after uncertain secret cleanup")
        return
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
    if remote_app_server_url():
        request_remote_drain()
        return "draining"
    return _RUNTIME.request_restart(_resolve_codex_home(codex_home))


def complete_pending_drain(codex_home: Path | None = None) -> None:
    """Stop a drained node once its leases and running turns are gone."""
    if remote_app_server_url():
        return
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
    def create(config, socket_path: Path | None = None, *, connect: Callable | None = None):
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
                self._websocket = connect() if connect is not None else _connect_local_websocket(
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
def _remote_codex(config, url: str, codex_home: Path, *, check_configuration: bool):
    from openai_codex import Codex
    from openai_codex._initialize_metadata import validate_initialize_metadata

    client = None
    try:
        try:
            if check_configuration:
                _check_remote_configuration(config, codex_home, url)
            client = _UnixSocketCodexClient.create(
                config, connect=partial(_connect_remote_websocket, url)
            )
            client.start()
            codex = object.__new__(Codex)
            codex._client = client
            codex._init = validate_initialize_metadata(client.initialize())
        except CodexRuntimeError:
            raise
        except Exception as exc:
            if check_configuration:
                raise CodexRuntimeError(str(exc)) from exc
            raise
        yield codex
    finally:
        if client is not None:
            client.close()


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
    url = remote_app_server_url()
    if url:
        with _remote_codex(config, url, codex_home, check_configuration=False) as codex:
            yield codex
        return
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
    url = remote_app_server_url()
    if url:
        import portalocker

        # Requests already barred by a drain should not keep it busy. Recheck
        # the marker under the lease before admitting a client.
        _check_remote_drain(url)
        with _open_remote_admission_lock() as lock:
            portalocker.lock(lock, portalocker.LOCK_SH)
            with _remote_codex(config, url, codex_home, check_configuration=True) as codex:
                yield codex
        return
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
