"""Route mounting is independent for MCP and A2A, including shared downloads."""

import json
import os
import subprocess
import sys

import pytest


def test_agent_discovery_describes_external_scheduling():
    from wotbot.a2a.server import build_agent_card
    from wotbot.core.settings import Settings
    from wotbot.mcp.server import assistant_tools

    card = build_agent_card(Settings())
    for description in (card.description, assistant_tools()["ask_wotbot"].description):
        assert "external scheduler" in description
        assert "virtual Things" in description
        assert "create automations" not in description
        assert "automate Things" not in description


def test_tool_schemas_are_plain_objects():
    # Some clients, such as the AI agent of n8n, cannot call a tool whose
    # arguments are combined with anyOf, oneOf or allOf at the top.
    from wotbot.mcp.server import assistant_tools

    for name, tool in assistant_tools().items():
        assert tool.input_schema["type"] == "object", name
        assert not {"anyOf", "oneOf", "allOf"} & set(tool.input_schema), name


@pytest.mark.parametrize("a2a,mcp", [(False, False), (True, False), (False, True), (True, True)])
def test_independent_surface_flags(a2a, mcp):
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import json; from wotbot.api.main import app; print(json.dumps(sorted({r.path for r in app.routes if hasattr(r, 'path')})))",
        ],
        env={**os.environ, "A2A_ENABLED": str(a2a).lower(), "MCP_ENABLED": str(mcp).lower()},
        capture_output=True,
        text=True,
        check=True,
    )
    paths = json.loads(result.stdout.strip().splitlines()[-1])
    assert ("/.well-known/agent-card.json" in paths) == a2a
    assert ("/a2a/v1/message:send" in paths) == a2a
    assert ("/mcp/assistant" in paths) == mcp
    assert not {"/mcp/intents", "/mcp/raw"} & set(paths)
    assert ("/agent/artifacts/{artifact_id}" in paths) == (a2a or mcp)
    assert ("/a2a/artifacts/{artifact_id}" in paths) == (a2a or mcp)
