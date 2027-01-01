"""Personal, ordered printing preferences. No automatic printing on upgrade."""

from backend.app.migrations.helpers import add_column, json_column_type

version = 347
name = "parcel_profiles"


async def upgrade(conn):
    await add_column(conn, "users", f"parcel_profiles {json_column_type()}")


async def replay(conn):
    await upgrade(conn)
