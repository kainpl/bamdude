"""One durable carrier reservation per dispatch, with an independent operation ID."""

from backend.app.migrations.helpers import json_column_type, table_exists

version = 346
name = "np_bookings"


async def upgrade(conn):
    if not await table_exists(conn, "np_bookings"):
        await conn.exec_driver_sql(f"""CREATE TABLE np_bookings (
            issue_id INTEGER PRIMARY KEY REFERENCES stock_issues(id) ON DELETE RESTRICT,
            operation VARCHAR(36) UNIQUE NOT NULL,
            owner VARCHAR(36) NOT NULL,
            requested_at TIMESTAMP NOT NULL,
            request_data {json_column_type()} NOT NULL,
            waybill VARCHAR(14) UNIQUE,
            carrier_ref VARCHAR(36) UNIQUE,
            places INTEGER NOT NULL
        )""")


async def replay(conn):
    await upgrade(conn)
