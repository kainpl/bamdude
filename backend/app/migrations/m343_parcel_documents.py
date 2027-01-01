"""Frozen parcel documents live with their dispatch note. Existing notes need no backfill."""

from backend.app.migrations.helpers import table_exists

# m342 belongs to the concurrent daily digest change.
version = 343
name = "parcel_documents"


async def upgrade(conn):
    if not await table_exists(conn, "parcel_documents"):
        sqlite = conn.dialect.name == "sqlite"
        pk = "INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT" if sqlite else "SERIAL PRIMARY KEY"
        binary = "BLOB" if sqlite else "BYTEA"
        await conn.exec_driver_sql(f"""
            CREATE TABLE parcel_documents (
                id {pk},
                issue_id INTEGER NOT NULL REFERENCES stock_issues(id) ON DELETE CASCADE,
                kind VARCHAR(32) NOT NULL,
                place INTEGER NOT NULL,
                version INTEGER NOT NULL,
                waybill VARCHAR(24) NOT NULL,
                created_at TIMESTAMP NOT NULL,
                invalidated_at TIMESTAMP,
                content {binary} NOT NULL,
                UNIQUE(issue_id, kind, place, version)
            )
        """)


async def replay(conn):
    await upgrade(conn)
