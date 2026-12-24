"""Explicit implemented tools, never placeholders for future readers.

``description`` is one short line that lets an assistant pick the tool. How to use it – rights, fields,
traps – belongs to the skill's references, which the usage guide serves (``test_mcp_catalog_size.py``).
"""

from dataclasses import dataclass

from pydantic import BaseModel


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_model: type[BaseModel]
