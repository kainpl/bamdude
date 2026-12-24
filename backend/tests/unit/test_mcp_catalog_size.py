"""The tool list stays small, and what it no longer says is in the guide.

Every client reads ``tools/list`` whole, the connector again before each call, and both ends refuse an
answer over 128 KiB. A tool therefore says in one line what it reads; how to use it is the skill's.
"""

import json

import pytest

from backend.app.mcp_server.registry import (
    GUIDE_PATH,
    INSTRUCTIONS,
    REPORTS_GUIDE_PATH,
    TOOLS,
    advertised,
    readers,
)
from backend.app.mcp_server.tools import reports

ALL = (*TOOLS, *readers())


def size(value) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def test_the_whole_catalog_leaves_room_for_new_tools():
    assert size([advertised(tool) for tool in ALL]) <= 48 * 1024


@pytest.mark.parametrize("tool", ALL, ids=lambda tool: tool.name)
def test_a_tool_is_one_line_and_a_lean_schema(tool):
    assert len(tool.description) <= 120
    assert size(advertised(tool)) <= 2048


def test_only_generated_titles_leave_a_schema():
    from pydantic import BaseModel, Field

    from backend.app.mcp_server.tools import Tool

    class Titled(BaseModel):
        title: str = Field(description="kept")
        limit: int = Field(ge=1, le=5)

    schema = advertised(Tool("x", "x", Titled))["input_schema"]
    assert schema["properties"] == {
        "title": {"type": "string", "description": "kept"},
        "limit": {"type": "integer", "minimum": 1, "maximum": 5},
    }
    assert schema["required"] == ["title", "limit"]
    assert "title" not in schema


def test_the_guides_name_every_tool():
    guide = GUIDE_PATH.read_text(encoding="utf-8")
    reports_map = REPORTS_GUIDE_PATH.read_text(encoding="utf-8")
    missing = [tool.name for tool in ALL if tool.name not in (reports_map if tool in reports.TOOLS else guide)]
    assert missing == []


def test_the_guide_describes_every_field_of_an_answer():
    """The list names only ``data``; the rest of the envelope is described in the guide."""
    from backend.app.services.farm_diagnostics.contracts import Evidence, Finding, NextStep, ReadResult

    guide = GUIDE_PATH.read_text(encoding="utf-8")
    fields = {name for model in (ReadResult, Evidence, Finding, NextStep) for name in model.model_fields}
    assert sorted(name for name in fields if f"`{name}`" not in guide) == []


def test_the_server_sends_an_assistant_to_the_guide_first():
    assert "bamdude_get_capabilities" in INSTRUCTIONS and "bamdude_get_usage_guide" in INSTRUCTIONS
    assert 'section="reports"' in INSTRUCTIONS
    assert len(INSTRUCTIONS) <= 600
