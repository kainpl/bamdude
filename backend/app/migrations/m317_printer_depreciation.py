"""A printer is commissioned with a price and a service life, and a print's wear is its depreciation.

The wear rate per printing hour (m246) was the operator's own figure. ``printer_valuations`` records
a printer's commissioning -- the price of a new one, its full life in hours, the hours it had already
worked, optionally what was actually paid -- and every later revaluation, each with the residual
value and the hours of life left at that moment. The rate is the residual over the life left; the
residual now is read from the newest row and the printer's ``runtime_seconds`` (the row's
``runtime_anchor``), so a person's edit of the hours offset moves nothing. ``services/printer_depreciation.py``
is the table's only writer. ``printers.wear_cost_per_hour`` stays as it is and now reads as the rate
WITHOUT depreciation: before commissioning and after full depreciation.

A print's hours become the printer's counter between its start and its measured end (pauses are not
wear). The archive keeps the counter at the start (``wear_runtime_start``), the hours charged, and the
depreciation part beside the total. Nothing is backfilled: existing prints keep their figures.

The seed marks the archives that are ``printing`` at upgrade (``extra_data.wear_started_before_counter``):
they have no counter at their start, and they are charged once, at their end, the way they would
have been before -- wall time at the flat rate (owner's spec, 2026-12-18).

Tables and columns are named here: an ORM model would bring today's columns into a step of the chain
where they may not exist.
"""

import logging

from backend.app.migrations.helpers import add_column, table_exists

logger = logging.getLogger(__name__)

version = 317
name = "printer_depreciation"

#: ``services/wear_cost.LEGACY_START_KEY``, frozen here as it stood when this migration shipped.
LEGACY_START_KEY = "wear_started_before_counter"


async def upgrade(conn):
    sqlite = conn.dialect.name == "sqlite"
    pk = "INTEGER PRIMARY KEY" if sqlite else "SERIAL PRIMARY KEY"
    ts = "DATETIME" if sqlite else "TIMESTAMP"

    if not await table_exists(conn, "printer_valuations"):
        await conn.exec_driver_sql(
            f"""
            CREATE TABLE printer_valuations (
                id {pk},
                printer_id INTEGER NOT NULL REFERENCES printers(id) ON DELETE CASCADE,
                kind VARCHAR(16) NOT NULL,
                recorded_at {ts} NOT NULL,
                runtime_anchor INTEGER NOT NULL,
                hours_at FLOAT NOT NULL,
                new_price FLOAT,
                full_life_hours FLOAT,
                paid_price FLOAT,
                residual_value FLOAT NOT NULL,
                remaining_hours FLOAT NOT NULL,
                note TEXT,
                created_by_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
                created_by_name VARCHAR(150),
                CONSTRAINT ck_printer_valuations_kind CHECK (kind IN ('commission', 'revaluation')),
                CONSTRAINT ck_printer_valuations_residual CHECK (residual_value >= 0),
                CONSTRAINT ck_printer_valuations_remaining CHECK (remaining_hours >= 0)
            )
            """
        )
    await conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_printer_valuations_printer ON printer_valuations (printer_id, id)"
    )
    await add_column(conn, "print_archives", "wear_runtime_start INTEGER")
    await add_column(conn, "print_archives", "wear_hours FLOAT")
    await add_column(conn, "print_archives", "wear_depreciation FLOAT")
    await add_column(conn, "print_archives", "wear_depreciation_hours FLOAT")


async def seed(session_factory):
    """Mark every archive printing now; a row already marked is left alone."""
    from sqlalchemy import JSON, Integer, String, column, select, table, update

    archives = table(
        "print_archives",
        column("id", Integer),
        column("status", String),
        column("extra_data", JSON),
    )
    marked = 0
    async with session_factory() as db:
        rows = (
            await db.execute(select(archives.c.id, archives.c.extra_data).where(archives.c.status == "printing"))
        ).all()
        for archive_id, extra in rows:
            if extra is None:
                extra = {}
            # Metadata of another shape is never overwritten; that print simply gets no figure.
            if not isinstance(extra, dict) or extra.get(LEGACY_START_KEY):
                continue
            await db.execute(
                update(archives).where(archives.c.id == archive_id).values(extra_data={**extra, LEGACY_START_KEY: True})
            )
            marked += 1
        await db.commit()
    if marked:
        logger.info("m317: %d print(s) running at upgrade keep the wall-time wear rule", marked)
