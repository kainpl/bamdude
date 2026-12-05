"""The MCP personal-data opt-in, denied on every existing API key (spec mcp-reports).

Customer contacts, private customers' names and dispatch-note recipients reach an
assistant's provider only through a key that says so, on top of the owner's right to
see them on screen. Like the MCP and MCP-log opt-ins (m212), fresh and upgraded
databases default the flag to false; there is no permission or group seed.
"""

from backend.app.migrations.helpers import add_column

version = 283
name = "mcp_personal_opt_in"


async def upgrade(conn):
    await add_column(conn, "api_keys", "can_read_mcp_personal BOOLEAN NOT NULL DEFAULT 0")
