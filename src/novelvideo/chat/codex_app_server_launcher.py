"""Run the Codex App Server as a separate foreground service.

DRAMACLAW_CODEX_APP_SERVER_LISTEN selects the IP and port to bind.
DRAMACLAW_CODEX_APP_SERVER_TOKEN_FILE selects the shared connection token file.
The launcher sets DRAMACLAW_CODEX_APP_SERVER_URL for its own active-turn checks.

A drain waits for active turns to finish. A forced drain stops the child immediately.
The launcher restarts its child in-process after either drain, publishing the new
configuration signature before clearing the marker and starting the replacement.
"""

import ipaddress
import json
import logging
import os
import re
import secrets
import signal
import stat
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from novelvideo.chat import codex_app_server as server

logger = logging.getLogger(__name__)


# Allow turns admitted before the marker to register before confirming idle.
DRAIN_CONFIRM_SECONDS = 5.0
_TOKEN_WAIT_SECONDS = 2.0


class LauncherConfigError(RuntimeError):
    """The service operator must correct the launcher configuration."""


class LaunchPlan(NamedTuple):
    command: tuple[str, ...]
    env: dict[str, str]
    codex_home: Path
    token_file: Path
    signature: str


def parse_listen(value: str | None) -> tuple[str, int]:
    if not value:
        return "0.0.0.0", 8791
    match = re.fullmatch(r"(?:\[([^\]]+)\]|([^:\[\]]+)):([0-9]+)", value)
    if match:
        ipv6, ipv4, port_text = match.groups()
        try:
            address = ipaddress.ip_address(ipv6 or ipv4)
            port = int(port_text)
            if address.version == (6 if ipv6 else 4) and 1 <= port <= 65535:
                return str(address), port
        except ValueError:
            pass
    raise LauncherConfigError(
        "DRAMACLAW_CODEX_APP_SERVER_LISTEN must be <ip>:<port> with an IP literal "
        f"(Codex does not accept host names), got '{value}'"
    )


def _ws_url(host: str, port: int) -> str:
    return f"ws://[{host}]:{port}" if ":" in host else f"ws://{host}:{port}"


def loopback_url(listen: tuple[str, int]) -> str:
    host, port = listen
    return _ws_url({"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host), port)


def _write_private_file(path: Path, value: str) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        name = Path(temp.name)
        try:
            temp.write(value.encode("utf-8"))
            temp.close()
            os.replace(name, path)
        finally:
            name.unlink(missing_ok=True)


def ensure_token_file(path: Path) -> Path:
    path = path.resolve()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if stat.S_IMODE(path.stat().st_mode) != 0o600:
            try:
                os.chmod(path, 0o600)
            except OSError:
                raise LauncherConfigError(
                    "Codex App Server token file permissions cannot be restricted; the service "
                    "operator must make it readable by the service account only"
                ) from None
        deadline = time.monotonic() + _TOKEN_WAIT_SECONDS
        while not path.read_bytes().strip():
            if time.monotonic() >= deadline:
                raise LauncherConfigError(
                    "Codex App Server token file exists but is empty; the service operator "
                    "must remove it so a new token can be created"
                )
            time.sleep(0.02)
    else:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write(token)
    return path


def build_plan(options: dict, *, listen: tuple[str, int]) -> LaunchPlan:
    binary = options["codex_bin"]
    home = options["cwd"]
    overrides = options["config_overrides"]
    token = server.remote_token_file().resolve()
    command = [str(binary)]
    for override in overrides:
        command.extend(("--config", override))
    command.extend((
        "app-server", "--listen", _ws_url(*listen), "--ws-auth", "capability-token",
        "--ws-token-file", str(token),
    ))
    env = server._node_process_env(options["env"])
    env["CODEX_HOME"] = str(home)
    signature = server.node_signature_digest(
        codex_bin=binary, codex_home=home, config_overrides=overrides,
        gateway_base_url=options["env"].get("DRAMACLAW_CODEX_GATEWAY_BASE_URL", ""),
    )
    return LaunchPlan(tuple(command), env, home, token, signature)


def prepare_runtime(plan: LaunchPlan) -> None:
    plan.codex_home.mkdir(parents=True, exist_ok=True)
    control = server.remote_control_dir()
    control.mkdir(mode=0o700, parents=True, exist_ok=True)
    ensure_token_file(plan.token_file)
    _write_private_file(server.remote_signature_path(), plan.signature)
    server.remote_drain_path().unlink(missing_ok=True)
    server._sanitize_legacy_turn_metadata(plan.codex_home)


def resolve_options() -> dict:
    from novelvideo.chat import service

    options = service._codex_thread_runtime_options()
    if options is None:
        raise LauncherConfigError(
            "Codex App Server cannot start: CODEX_BIN and the model gateway URL must both "
            "be configured"
        )
    if not options["codex_bin"].is_file():
        raise LauncherConfigError(f"Codex binary not found: {options['codex_bin']}")
    return options


def _force_reason() -> str:
    try:
        marker = json.loads(server.remote_drain_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return marker.get("reason", "") if isinstance(marker, dict) else ""


def _stop_child(child: subprocess.Popen, grace: float) -> None:
    child.terminate()
    try:
        child.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()


def child_is_idle() -> bool:
    from novelvideo.chat import service

    if server.remote_clients_active():
        return False
    with server.attach_shared_codex(service._codex_node_home()) as codex:
        for path in service._state_root().glob("*/active_codex_turns.json"):
            entries = json.loads(path.read_text(encoding="utf-8"))
            for entry in entries.values():
                thread_id = entry["thread_id"]
                if not isinstance(thread_id, str) or not thread_id.strip():
                    raise ValueError("Invalid thread id")
                thread = codex._client.thread_read(thread_id, include_turns=False).thread
                if service._codex_thread_is_active(thread):
                    return False
    return True


def serve(
    make_plan: Callable[[], LaunchPlan], *, child_is_idle: Callable[[], bool] = child_is_idle,
    poll_seconds: float = 2.0, stop_grace_seconds: float = 10.0,
    drain_confirm_seconds: float = DRAIN_CONFIRM_SECONDS,
) -> int:
    child = None
    stop_signal = None

    def forward(signum, frame):
        nonlocal stop_signal
        stop_signal = signum
        if child is not None:
            child.send_signal(signum)

    previous = {}
    restarting = False
    try:
        for sig in (signal.SIGTERM, signal.SIGINT):
            previous[sig] = signal.signal(sig, forward)
        while stop_signal is None:
            plan = make_plan()
            if stop_signal is not None:
                break
            prepare_runtime(plan)
            log = server._app_server_log_path(plan.codex_home)
            log.touch(mode=0o600)
            log.chmod(0o600)
            with log.open("ab") as err:
                if stop_signal is not None:
                    break
                child = subprocess.Popen(
                    plan.command, cwd=plan.codex_home, env=plan.env, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=err,
                )
            if stop_signal is not None:
                child.send_signal(stop_signal)
            logger.info("Codex App Server %s (pid %d)", "restarted" if restarting else "started",
                        child.pid)
            idle_since = None
            waiting = warned = False
            while True:
                try:
                    code = child.wait(timeout=poll_seconds)
                    logger.info("Codex App Server exited with code %d", code)
                    return code if code >= 0 else 128 - code
                except subprocess.TimeoutExpired:
                    pass
                if stop_signal is not None:
                    continue
                state = server.remote_drain_state()
                if state == "none":
                    idle_since = None
                    waiting = warned = False
                    continue
                if state == "force":
                    logger.warning("Codex App Server stopping for forced drain: %s",
                                   _force_reason())
                else:
                    try:
                        idle = child_is_idle()
                    except Exception as exc:
                        idle = False
                        if not warned:
                            logger.warning("Codex App Server idle check failed: %s",
                                           type(exc).__name__)
                            warned = True
                    now = time.monotonic()
                    confirmed = (idle is True and idle_since is not None
                                 and now - idle_since >= drain_confirm_seconds)
                    if not confirmed:
                        if not waiting:
                            logger.info("Codex App Server is waiting for active turns to finish")
                            waiting = True
                        if idle is not True:
                            idle_since = None
                        elif idle_since is None:
                            idle_since = now
                        continue
                    logger.info("Codex App Server stopping for drain")
                if stop_signal is not None:
                    continue
                _stop_child(child, stop_grace_seconds)
                child = None
                restarting = True
                break
        return 0
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO)
    try:
        listen = parse_listen(os.environ.get("DRAMACLAW_CODEX_APP_SERVER_LISTEN"))
        os.environ["DRAMACLAW_CODEX_APP_SERVER_URL"] = loopback_url(listen)
        return serve(lambda: build_plan(resolve_options(), listen=listen))
    except LauncherConfigError as exc:
        logger.error("%s", exc)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
