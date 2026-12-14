# SPDX-License-Identifier: Elastic-2.0
# Copyright (c) 2026 ClaymoreLab
import pytest
from jsonschema import Draft202012Validator

from novelvideo.chat import dramaclaw_mcp
from test_freezone_plugin_upload_address import load_host as load_host
from test_freezone_plugin import _restore_tools_registry_modules as _restore_tools_registry_modules

TOOL = "freezone_get_canvas_link"
CANVAS = "canvas_v1_1qq0ehj"
URL = f"https://example.test/projects/proj/freezone?canvas={CANVAS}"


@pytest.mark.parametrize("case", ["explicit", "bound", "missing", "no_origin", "forbidden", "unbound"])
async def test_external_canvas_link(load_host, monkeypatch, case):
    host = load_host()
    schema = host.tools[TOOL]
    assert set(schema.inputSchema["properties"]) == {"project_id", "canvas_id"}
    assert schema.inputSchema["additionalProperties"] is False
    rows = [{"canvas_id": "other", "display_name": "Other", "canvas_url": "https://wrong.test"}]
    if case != "missing":
        rows.append({"canvas_id": CANVAS, "display_name": "Plan"})
        if case != "no_origin":
            rows[-1]["canvas_url"] = URL
    calls = []

    def request(method, path, **kwargs):
        calls.append((method, path))
        assert (method, path) == ("GET", "/api/v1/projects/proj/freezone/canvases:agent-view")
        if case == "forbidden":
            return {"ok": False, "status_code": 403, "error": "Forbidden"}
        return {"ok": True, "data": {"canvases": rows}}

    monkeypatch.setattr(host.plugin, "_request", request)
    monkeypatch.setattr(host.plugin, "_default_canvas_id", lambda: CANVAS if case == "bound" else "")
    args = {} if case in {"bound", "unbound"} else {"project_id": "proj", "canvas_id": CANVAS}
    result = await dramaclaw_mcp.call_tool(TOOL, args, tool_index=host.index)
    data = result.structuredContent
    Draft202012Validator(schema.outputSchema).validate(data)
    assert len(calls) == (0 if case == "unbound" else 1)
    if case in {"explicit", "bound"}:
        assert data["ok"] and data["canvas_url"] == URL
        assert (data["project_id"], data["canvas_id"], data["display_name"]) == ("proj", CANVAS, "Plan")
    else:
        assert data["ok"] is False and "canvas_url" not in data
        assert data["code"] == {"unbound": "canvas_id_required", "forbidden": "forbidden",
                                "no_origin": "canvas_link_unavailable", "missing": "not_found"}[case]
        if case == "no_origin":
            assert (data["display_name"], data["canvas_id"]) == ("Plan", CANVAS)
