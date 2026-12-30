"""Parcels of a DrukArmy take: what BamDude reports, and the photos of the batch (spec drukarmy-shipping).

- ``drukarmy_reports`` -- one row per dispatch note told to DrukArmy and per report made on its site. It is
  the take's, not the order's: what was sent is still sent when the order goes, and a report may still wait
  then. ``known`` holds the numbers of reports there that a person said are not this one; a report made on
  the site has none.
- ``drukarmy_photos`` -- the pictures in ``DATA_DIR/drukarmy-photos``: the order's, and a report's once it
  goes with one.
- ``drukarmy_takes.closing`` -- a take whose order is closed goes to DrukArmy's archive once. The takes of
  orders closed before this are ``left`` as their people left them.
- ``drukarmy_takes.counted`` -- the reports there when the order was made, by their numbers.

No address, phone or signed link is stored. SQLite runs no foreign key action: the doors that delete an
order, a dispatch note's order or an account clear the links through the tables' writers.
"""

from sqlalchemy import Integer, String, column, select, table, update

from backend.app.migrations.helpers import add_column, json_column_type, table_exists

version = 336
name = "drukarmy_shipping"

_takes = table("drukarmy_takes", column("project_id", Integer), column("closing", String))
_orders = table("projects", column("id", Integer), column("status", String))


def _tables(sqlite: bool) -> dict[str, str]:
    # AUTOINCREMENT: a reissued number would hand one parcel's photos to another.
    pk = "INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT" if sqlite else "SERIAL PRIMARY KEY"
    ts = "DATETIME" if sqlite else "TIMESTAMP"
    json = json_column_type()
    return {
        "drukarmy_reports": f"""
            id {pk},
            take_id INTEGER NOT NULL REFERENCES drukarmy_takes(id) ON DELETE CASCADE,
            issue_id INTEGER REFERENCES stock_issues(id) ON DELETE SET NULL,
            quantity INTEGER NOT NULL,
            method VARCHAR(32) NOT NULL,
            comment TEXT,
            created_by_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
            known {json},
            created_at {ts} NOT NULL,
            state VARCHAR(8) NOT NULL,
            sent_at {ts},
            sent_waybill VARCHAR(24),
            try_after {ts},
            reason VARCHAR(500),
            asks BIGINT,
            told {json},
            da_id BIGINT,
            da_code VARCHAR(64),
            da_waybill VARCHAR(255),
            da_quantity INTEGER,
            parcel VARCHAR(255),
            quality VARCHAR(32),
            accepted INTEGER,
            agreed_waybill VARCHAR(255),
            freeing VARCHAR(255),
            unshared VARCHAR(24),
            UNIQUE (issue_id),
            UNIQUE (da_id)
        """,
        "drukarmy_photos": f"""
            id {pk},
            project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
            report_id INTEGER REFERENCES drukarmy_reports(id) ON DELETE SET NULL,
            stored_name VARCHAR(64) NOT NULL,
            original_name VARCHAR(255),
            width INTEGER NOT NULL,
            height INTEGER NOT NULL,
            uploaded_by_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
            created_at {ts} NOT NULL,
            UNIQUE (stored_name)
        """,
    }


_INDEXES = (
    "CREATE INDEX IF NOT EXISTS ix_drukarmy_reports_take_id ON drukarmy_reports (take_id)",
    "CREATE INDEX IF NOT EXISTS ix_drukarmy_photos_project_id ON drukarmy_photos (project_id)",
    "CREATE INDEX IF NOT EXISTS ix_drukarmy_photos_report_id ON drukarmy_photos (report_id)",
)


async def upgrade(conn):
    for made, columns in _tables(conn.dialect.name == "sqlite").items():
        if not await table_exists(conn, made):
            await conn.exec_driver_sql(f"CREATE TABLE {made} ({columns})")
    for index in _INDEXES:
        await conn.exec_driver_sql(index)
    await add_column(conn, "drukarmy_takes", "closing VARCHAR(8)")
    await add_column(conn, "drukarmy_takes", f"counted {json_column_type()}")


async def seed(session_factory):
    closed = select(_orders.c.id).where(_orders.c.status.in_(("completed", "cancelled")))
    async with session_factory() as db:
        await db.execute(
            update(_takes).where(_takes.c.closing.is_(None), _takes.c.project_id.in_(closed)).values(closing="left")
        )
        await db.commit()


async def replay(conn):
    """Repeat-safe: tables, indexes and columns are made only when missing; the takes are not looked at
    again, for an order closed since is BamDude's to close."""
    await upgrade(conn)
