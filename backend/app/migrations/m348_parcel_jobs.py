"""A nullable idempotency key for each page submitted to the desktop."""

from backend.app.migrations.helpers import add_column

version = 348
name = "parcel_jobs"


async def upgrade(conn):
    await add_column(conn, "label_jobs", "parcel_token VARCHAR(48)")
    await conn.exec_driver_sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_label_jobs_parcel_token ON label_jobs (parcel_token)"
    )


async def replay(conn):
    await upgrade(conn)
