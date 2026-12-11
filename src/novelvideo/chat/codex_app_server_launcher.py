"""Run the Codex App Server as a separate foreground service.

DRAMACLAW_CODEX_APP_SERVER_LISTEN selects the IP and port to bind.
DRAMACLAW_CODEX_APP_SERVER_TOKEN_FILE selects the shared connection token file.
The launcher sets DRAMACLAW_CODEX_APP_SERVER_URL for its own active-turn checks.

A drain waits for active turns to finish. A forced drain stops the child immediately.
The supervisor restarts the service after either drain. The replacement publishes its
configuration signature before clearing the drain marker and accepting connections.
"""

import ipaddress
import json
import logging
import os
import re
import secrets
import signal
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from novelvideo.chat import codex_app_server as server

logger = logging.getLogger(__name__)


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
    try:
        if path.read_bytes().strip():
            return path
    except FileNotFoundError:
        pass
    _write_private_file(path, secrets.token_urlsafe(32))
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
    (control / "app-server.unresponsive").unlink(missing_ok=True)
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


def serve(
    plan: LaunchPlan, *, has_active_turns: Callable[[], bool],
    poll_seconds: float = 2.0, stop_grace_seconds: float = 10.0,
) -> int:
    prepare_runtime(plan)
    child = subprocess.Popen(
        plan.command, cwd=plan.codex_home, env=plan.env, stdin=subprocess.DEVNULL,
    )

    def forward(signum, frame):
        child.send_signal(signum)

    previous = {}
    waiting = False
    try:
        for sig in (signal.SIGTERM, signal.SIGINT):
            previous[sig] = signal.signal(sig, forward)
        while True:
            try:
                code = child.wait(timeout=poll_seconds)
                return code if code >= 0 else 128 - code
            except subprocess.TimeoutExpired:
                pass
            state = server.remote_drain_state()
            if state == "none":
                waiting = False
                continue
            if state == "force":
                logger.warning("Stopping Codex App Server for forced drain: %s", _force_reason())
            else:
                try:
                    busy = has_active_turns()
                except Exception:
                    busy = True
                if busy:
                    if not waiting:
                        logger.info("Codex App Server is waiting for active turns to finish")
                        waiting = True
                    continue
            _stop_child(child, stop_grace_seconds)
            return 0
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO)
    try:
        listen = parse_listen(os.environ.get("DRAMACLAW_CODEX_APP_SERVER_LISTEN"))
        plan = build_plan(resolve_options(), listen=listen)
        os.environ["DRAMACLAW_CODEX_APP_SERVER_URL"] = loopback_url(listen)
        from novelvideo.chat import service

        return serve(plan, has_active_turns=service._has_active_codex_turns)
    except LauncherConfigError as exc:
        logger.error("%s", exc)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
