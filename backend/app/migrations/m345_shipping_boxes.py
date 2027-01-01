"""Optional packing snapshots and per-operator reusable box sizes. No backfill."""

from backend.app.migrations.helpers import add_column, json_column_type

version = 345
name = "shipping_boxes"


async def upgrade(conn):
    await add_column(conn, "stock_issues", f"packing {json_column_type()}")
    await add_column(conn, "users", f"shipping_boxes {json_column_type()}")


async def replay(conn):
    await upgrade(conn)
