"""One confirmed sender expense per dispatch. Null is unknown."""

from backend.app.migrations.helpers import add_column, json_column_type

version = 349
name = "parcel_costs"


async def upgrade(conn):
    await add_column(conn, "np_bookings", f"tracking {json_column_type()}")
    await add_column(conn, "np_bookings", "sender_kopecks INTEGER")


async def replay(conn):
    await upgrade(conn)
