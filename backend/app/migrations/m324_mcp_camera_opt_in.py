"""The MCP camera opt-in, denied on every existing API key (upstream #3986, audit v1.4.1 N09).

A camera frame shows the room around the printer and goes to the assistant's provider, so
reading one over MCP is its own choice on the key, as personal data is (m283), on top of the
camera right of the key's owner. Fresh and upgraded databases default the flag to false; there
is no permission or group seed.
"""

from backend.app.migrations.helpers import add_column

version = 324
name = "mcp_camera_opt_in"


async def upgrade(conn):
    await add_column(conn, "api_keys", "can_read_mcp_camera BOOLEAN NOT NULL DEFAULT 0")
