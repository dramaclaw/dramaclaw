from pathlib import Path

import pytest

from novelvideo import config
from novelvideo.chat import backend_sdk
from novelvideo.chat import service as chat_service


@pytest.fixture
def data(tmp_path, monkeypatch):
    root = (tmp_path / "data").resolve()
    for key in (
        "DRAMACLAW_API_URL",
        "NOVELVIDEO_API_URL",
        "NOVELVIDEO_API_PORT",
        "NOVELVIDEO_API_HOST",
        "SUPERTALE_API_URL",
        "PYTHONPATH",
        "DRAMACLAW_CODEX_HOME",
        "DRAMACLAW_CANVAS_COMMAND_RESULT_TIMEOUT_SECONDS",
        "DRAMACLAW_CLARIFICATION_RESULT_TIMEOUT_SECONDS",
        "SUPERTALE_OPENFILM_STUDIO_ENABLED",
        "PYTHON_DOTENV_DISABLED",
        "DRAMACLAW_SKILLS_DIR",
        "DRAMACLAW_CANVAS_COMMAND_BRIDGE_DIR",
        "DRAMACLAW_AGENT_TOKEN_FILE",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("NOVELVIDEO_OUTPUT_DIR", str(root / "output"))
    monkeypatch.setenv("NOVELVIDEO_STATE_DIR", str(root / "state"))
    monkeypatch.setenv("NOVELVIDEO_RUNTIME_DIR", str(root / "runtime"))
    monkeypatch.setenv("DRAMACLAW_ROOT", "/opt/app")
    monkeypatch.setattr(config, "OUTPUT_DIR", str(root / "output"))
    monkeypatch.setattr(
        chat_service,
        "_codex_turn_gateway_credentials",
        lambda authorization=None: ("k", "http://gateway.example/v1"),
    )
    return root


def _tool_envs(data):
    env = chat_service._build_codex_env(
        "u", "p", "t",
        agent_profile="freezone:main",
        tool_mode="freezone_canvas",
        canvas_id="canvas-a",
        turn_id="turn-1",
        project_state_dir=data / "output" / "u" / "p" / "state",
        agent_token_file=data / "runtime" / "codex" / "turn_tokens" / "turn.token",
    )
    servers = chat_service._dramaclaw_mcp_servers("freezone_canvas")
    config = backend_sdk._codex_thread_config(
        chat_service._codex_mcp_config_overrides(servers), env
    )
    return {
        name: config[f"mcp_servers.{name}.env"]
        for name in ("dramaclaw", "dramaclaw_interactive_story", "dramaclaw_workflows")
    }


def _expected_envs(data, api_url):
    token_file = f"{data}/runtime/codex/turn_tokens/turn.token"
    skills_dir = (
        f"{data}/output/u/p/state/agents/codex/workspaces/"
        "freezone-main-5b54a2a5e0e5/.agents/skills"
    )
    return {
        "dramaclaw": {
            "DRAMACLAW_AGENT_PROFILE": "freezone:main",
            "DRAMACLAW_AGENT_TOKEN_FILE": token_file,
            "DRAMACLAW_API_URL": api_url,
            "DRAMACLAW_CANVAS_COMMAND_BRIDGE_DIR": (
                f"{data}/output/u/p/state/agents/hermes/freezone/tmp/"
                "supertale_canvas_command_bridge/freezone_main"
            ),
            "DRAMACLAW_CANVAS_ID": "canvas-a",
            "DRAMACLAW_CHAT_SURFACE": "freezone",
            "DRAMACLAW_EXTERNAL_MCP": "1",
            "DRAMACLAW_PROJECT_ID": "p",
            "DRAMACLAW_ROOT": "/opt/app",
            "DRAMACLAW_SKILLS_DIR": skills_dir,
            "DRAMACLAW_TOOL_MODE": "freezone_canvas",
            "DRAMACLAW_TURN_ID": "turn-1",
            "DRAMACLAW_USERNAME": "u",
            "NOVELVIDEO_OUTPUT_DIR": f"{data}/output",
        },
        "dramaclaw_interactive_story": {
            "DRAMACLAW_AGENT_TOKEN_FILE": token_file,
            "DRAMACLAW_API_URL": api_url,
            "DRAMACLAW_CANVAS_ID": "canvas-a",
            "DRAMACLAW_PROJECT_ID": "p",
            "DRAMACLAW_SKILLS_DIR": skills_dir,
        },
        "dramaclaw_workflows": {
            "DRAMACLAW_USERNAME": "u",
            "NOVELVIDEO_OUTPUT_DIR": f"{data}/output",
        },
    }


def test_tool_env_is_unchanged_without_split_configuration(data):
    assert _tool_envs(data) == _expected_envs(data, "http://127.0.0.1:8780")


def test_tool_env_uses_configured_api_address_and_shared_paths_only(data, monkeypatch):
    monkeypatch.setenv("DRAMACLAW_API_URL", "http://api.example.internal:8780/")
    monkeypatch.setenv("NOVELVIDEO_API_HOST", "0.0.0.0")
    monkeypatch.setenv("NOVELVIDEO_API_PORT", "8780")

    envs = _tool_envs(data)
    assert envs == _expected_envs(data, "http://api.example.internal:8780")

    path_keys = set()
    for env in envs.values():
        for key, value in env.items():
            assert "127.0.0.1" not in value and "localhost" not in value
            path = Path(value)
            if key != "DRAMACLAW_ROOT" and path.is_absolute():
                assert path.is_relative_to(data)
                path_keys.add(key)
    assert path_keys == {
        "DRAMACLAW_AGENT_TOKEN_FILE",
        "DRAMACLAW_CANVAS_COMMAND_BRIDGE_DIR",
        "DRAMACLAW_SKILLS_DIR",
        "NOVELVIDEO_OUTPUT_DIR",
    }
