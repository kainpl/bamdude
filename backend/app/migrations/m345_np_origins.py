"""Personal shipping origins contain references, never carrier credentials."""

from backend.app.migrations.helpers import add_column, json_column_type

version = 345
name = "np_origins"


async def upgrade(conn):
    await add_column(conn, "users", f"np_origins {json_column_type()}")
    await add_column(conn, "users", "np_secret VARCHAR(1024)")


async def replay(conn):
    await upgrade(conn)
