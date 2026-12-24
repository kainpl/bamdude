"""The tool list as a client receives it: every tool, small, and the way to the guide."""

import jsonschema

from backend.app.mcp_server.registry import INSTRUCTIONS, tool_names
from backend.app.mcp_server.tools import reports
from backend.tests.integration.test_mcp_base_transport import live_app, runtime  # noqa: F401
from backend.tests.integration.test_mcp_camera_snapshot import make_key, rpc


async def test_a_key_with_every_opt_in_gets_the_whole_list_small(async_client, runtime):  # noqa: F811
    created = await make_key(
        async_client,
        can_read_mcp_logs=True,
        can_read_mcp_personal=True,
        can_manage_projects=True,
        can_manage_inventory=True,
    )
    async with live_app() as url:
        listed = await rpc(url, created["key"], "tools/list")
        hello = await rpc(
            url,
            created["key"],
            "initialize",
            {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}},
        )
        tools = {tool["name"]: tool for tool in listed["tools"]}
        for name in ("bamdude_get_capabilities", "bamdude_get_farm_overview", "bamdude_list_prints"):
            answer = await rpc(url, created["key"], "tools/call", {"name": name, "arguments": {}})
            assert not answer.get("isError"), answer
            # What a client checks an answer by.
            jsonschema.validate(answer["structuredContent"], tools[name]["outputSchema"])
    assert set(tools) == tool_names()
    assert all(tool["annotations"]["readOnlyHint"] is True for tool in tools.values())
    assert hello["instructions"] == INSTRUCTIONS
    assert len(reports.TOOLS) > 10
