"""Accessories and parts carry their wear into the cost of every print (spec equipment-wear-depreciation).

The printer's depreciation of m317 becomes one model for a printer, an accessory and a part:

- ``asset_valuations`` replaces ``printer_valuations``. A row's subject is a printer or a stock
  instance (exactly one); its ``kind`` is a commission, a revaluation, an addition to the value (a
  part's price or a retired part's remainder that went to what it stood on) or a removal from it
  (the reversal of such an act). ``anchor`` is the subject's usage in its ``basis`` at the record --
  a printer's ``runtime_seconds / 3600``, an instance's counter in hours, prints or grams.
  ``services/asset_valuations.py`` is the table's one writer. m317's rows move here unchanged
  (``anchor = runtime_anchor / 3600``, ``worked`` = the hours a commission recorded) and
  ``printer_valuations`` goes: m317 itself stays frozen, so an install that ran it gets here.
- ``print_wear_rows`` -- what one print wore of one accessory or part: units in the subject's
  basis, the money charged, the rate. Written once by ``services/wear_cost.py``; a row a Git
  restore brings back is ``restored`` history and moves no counter.
- ``pending_carrier_prices`` -- a part's price that left the stock onto a carrier with no life left
  to spread it over: it waits there until the carrier is commissioned or revalued, is reversed with
  its install, or is discarded by a person.

New columns: a group's ``kind`` (part / accessory / ams) and ``wear_basis`` (hours / prints / grams, NULL =
no life); an item's ``life_units`` and ``depreciate_separately``; an instance's ``serial`` (unique
among the instances not retired), whether a printer ever reported it, whether its price went to a
carrier, its usage seed and the basis it belongs to, and the reminder level last announced; an
installation's carrier accessory, AMS unit, nozzle and whether this printer reported it; an act
line's routed money (``value_*``) and the counter at a retirement (``usage_at``); an archive's
``wear_stamped`` (the printer stamp recorded a measured end), ``wear_printer_cost`` (the printer's
part of ``wear_cost``, which becomes the print's total) and ``wear_rows_done`` (the rows' own
once-mark); a printer's reminder level.

The seed carries every stamped archive's figure into ``wear_printer_cost``, marks it stamped, and
marks the rows written on every finished print -- a print that ended before this version gets no
rows from the missed-end sweep. Nothing else changes for a farm that configures nothing.

Tables and columns are named here: an ORM model would bring today's columns into a step of the
chain where they may not exist.
"""

import logging

from backend.app.migrations.helpers import add_column, table_exists

logger = logging.getLogger(__name__)

version = 318
name = "equipment_wear"

#: ``services/printer_counters.FINISHED_STATUSES`` as it stood when this migration shipped.
FINISHED_STATUSES = ("completed", "failed", "cancelled", "aborted", "stopped")


async def upgrade(conn):
    sqlite = conn.dialect.name == "sqlite"
    pk = "INTEGER PRIMARY KEY" if sqlite else "SERIAL PRIMARY KEY"
    ts = "DATETIME" if sqlite else "TIMESTAMP"

    if not await table_exists(conn, "asset_valuations"):
        await conn.exec_driver_sql(
            f"""
            CREATE TABLE asset_valuations (
                id {pk},
                printer_id INTEGER REFERENCES printers(id) ON DELETE CASCADE,
                instance_id INTEGER REFERENCES spare_part_instances(id),
                kind VARCHAR(16) NOT NULL,
                recorded_at {ts} NOT NULL,
                basis VARCHAR(8) NOT NULL,
                anchor FLOAT NOT NULL,
                hours_at FLOAT,
                new_price FLOAT,
                full_life FLOAT,
                worked FLOAT,
                paid_price FLOAT,
                residual_value FLOAT NOT NULL,
                remaining_life FLOAT NOT NULL,
                amount FLOAT,
                act_line_id INTEGER REFERENCES spare_part_act_lines(id),
                note TEXT,
                created_by_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
                created_by_name VARCHAR(150),
                CONSTRAINT ck_asset_valuations_subject CHECK ((printer_id IS NULL) <> (instance_id IS NULL)),
                CONSTRAINT ck_asset_valuations_kind
                    CHECK (kind IN ('commission', 'revaluation', 'addition', 'removal')),
                CONSTRAINT ck_asset_valuations_basis CHECK (basis IN ('hours', 'prints', 'grams')),
                CONSTRAINT ck_asset_valuations_residual CHECK (residual_value >= 0),
                CONSTRAINT ck_asset_valuations_remaining CHECK (remaining_life >= 0)
            )
            """
        )
    if await table_exists(conn, "printer_valuations"):
        await conn.exec_driver_sql(
            """
            INSERT INTO asset_valuations (
                id, printer_id, instance_id, kind, recorded_at, basis, anchor, hours_at, new_price, full_life,
                worked, paid_price, residual_value, remaining_life, amount, act_line_id, note,
                created_by_user_id, created_by_name
            )
            SELECT id, printer_id, NULL, kind, recorded_at, 'hours', runtime_anchor / 3600.0, hours_at, new_price,
                full_life_hours, CASE WHEN kind = 'commission' THEN hours_at END, paid_price, residual_value,
                remaining_hours, NULL, NULL, note, created_by_user_id, created_by_name
            FROM printer_valuations
            WHERE id NOT IN (SELECT id FROM asset_valuations)
            """
        )
        await conn.exec_driver_sql("DROP TABLE printer_valuations")
        if not sqlite:
            # The copied ids are kept; the sequence continues after them.
            await conn.exec_driver_sql(
                "SELECT setval(pg_get_serial_sequence('asset_valuations', 'id'),"
                " COALESCE((SELECT MAX(id) FROM asset_valuations), 1))"
            )

    if not await table_exists(conn, "print_wear_rows"):
        await conn.exec_driver_sql(
            f"""
            CREATE TABLE print_wear_rows (
                id {pk},
                archive_id INTEGER NOT NULL REFERENCES print_archives(id) ON DELETE CASCADE,
                instance_id INTEGER REFERENCES spare_part_instances(id),
                subject_code VARCHAR(32) NOT NULL,
                subject_name VARCHAR(255) NOT NULL,
                subject_serial VARCHAR(64),
                basis VARCHAR(8) NOT NULL,
                units FLOAT NOT NULL,
                amount FLOAT,
                rate FLOAT,
                valuation_id INTEGER,
                restored BOOLEAN NOT NULL DEFAULT FALSE,
                created_at {ts} NOT NULL,
                CONSTRAINT uq_print_wear_rows_archive_instance UNIQUE (archive_id, instance_id),
                CONSTRAINT ck_print_wear_rows_basis CHECK (basis IN ('hours', 'prints', 'grams')),
                CONSTRAINT ck_print_wear_rows_units CHECK (units >= 0),
                CONSTRAINT ck_print_wear_rows_amount CHECK (amount IS NULL OR amount >= 0)
            )
            """
        )

    if not await table_exists(conn, "pending_carrier_prices"):
        await conn.exec_driver_sql(
            f"""
            CREATE TABLE pending_carrier_prices (
                id {pk},
                act_line_id INTEGER NOT NULL UNIQUE REFERENCES spare_part_act_lines(id),
                printer_id INTEGER REFERENCES printers(id) ON DELETE SET NULL,
                carrier_instance_id INTEGER REFERENCES spare_part_instances(id),
                amount FLOAT NOT NULL,
                state VARCHAR(10) NOT NULL,
                created_at {ts} NOT NULL,
                resolved_at {ts},
                resolved_by_name VARCHAR(150),
                CONSTRAINT ck_pending_carrier_prices_state
                    CHECK (state IN ('pending', 'added', 'discarded', 'reversed')),
                CONSTRAINT ck_pending_carrier_prices_amount CHECK (amount > 0)
            )
            """
        )

    for ddl in (
        "CREATE INDEX IF NOT EXISTS ix_asset_valuations_printer ON asset_valuations (printer_id, id)",
        "CREATE INDEX IF NOT EXISTS ix_asset_valuations_instance ON asset_valuations (instance_id, id)",
        "CREATE INDEX IF NOT EXISTS ix_print_wear_rows_archive_id ON print_wear_rows (archive_id)",
        "CREATE INDEX IF NOT EXISTS ix_print_wear_rows_instance_basis ON print_wear_rows (instance_id, basis)",
        "CREATE INDEX IF NOT EXISTS ix_pending_carrier_prices_printer ON pending_carrier_prices (printer_id)",
    ):
        await conn.exec_driver_sql(ddl)

    if await table_exists(conn, "spare_part_groups"):
        await add_column(conn, "spare_part_groups", "kind VARCHAR(16) NOT NULL DEFAULT 'part'")
        await add_column(conn, "spare_part_groups", "wear_basis VARCHAR(8)")
    if await table_exists(conn, "spare_part_items"):
        await add_column(conn, "spare_part_items", "life_units FLOAT")
        await add_column(conn, "spare_part_items", "depreciate_separately BOOLEAN NOT NULL DEFAULT FALSE")
    if await table_exists(conn, "spare_part_instances"):
        await add_column(conn, "spare_part_instances", "serial VARCHAR(64)")
        await add_column(conn, "spare_part_instances", "serial_reported BOOLEAN NOT NULL DEFAULT FALSE")
        await add_column(conn, "spare_part_instances", "price_to_carrier BOOLEAN NOT NULL DEFAULT FALSE")
        await add_column(conn, "spare_part_instances", "usage_seed FLOAT")
        await add_column(conn, "spare_part_instances", "usage_basis VARCHAR(8)")
        await add_column(conn, "spare_part_instances", "life_notice VARCHAR(8)")
        await conn.exec_driver_sql(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_spare_part_instances_serial ON spare_part_instances (serial)"
            " WHERE serial IS NOT NULL AND state <> 'retired'"
        )
    if await table_exists(conn, "spare_part_installations"):
        await add_column(
            conn,
            "spare_part_installations",
            "carrier_instance_id INTEGER REFERENCES spare_part_instances(id)",
        )
        await add_column(conn, "spare_part_installations", "ams_unit INTEGER")
        await add_column(conn, "spare_part_installations", "nozzle VARCHAR(16)")
        await add_column(conn, "spare_part_installations", "reported_here BOOLEAN NOT NULL DEFAULT FALSE")
        await conn.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_spare_part_installations_carrier"
            " ON spare_part_installations (carrier_instance_id)"
        )
    if await table_exists(conn, "spare_part_act_lines"):
        await add_column(conn, "spare_part_act_lines", "value_amount FLOAT")
        await add_column(conn, "spare_part_act_lines", "value_state VARCHAR(10)")
        await add_column(
            conn, "spare_part_act_lines", "value_printer_id INTEGER REFERENCES printers(id) ON DELETE SET NULL"
        )
        await add_column(conn, "spare_part_act_lines", "value_instance_id INTEGER REFERENCES spare_part_instances(id)")
        await add_column(conn, "spare_part_act_lines", "usage_at FLOAT")

    await add_column(conn, "print_archives", "wear_stamped BOOLEAN NOT NULL DEFAULT 0")
    await add_column(conn, "print_archives", "wear_printer_cost FLOAT")
    await add_column(conn, "print_archives", "wear_rows_done BOOLEAN NOT NULL DEFAULT 0")
    await add_column(conn, "printers", "life_notice VARCHAR(8)")


async def seed(session_factory):
    """The printer's figure moves into its own column; finished prints have their rows written."""
    from sqlalchemy import Boolean, Float, Integer, String, column, or_, table, update

    archives = table(
        "print_archives",
        column("id", Integer),
        column("status", String),
        column("wear_cost", Float),
        column("wear_hours", Float),
        column("wear_printer_cost", Float),
        column("wear_stamped", Boolean),
        column("wear_rows_done", Boolean),
    )
    async with session_factory() as db:
        await db.execute(
            update(archives)
            # Only a print no stamp of this version wrote: a later total may hold rows' money.
            .where(
                archives.c.wear_stamped.is_(False),
                archives.c.wear_cost.is_not(None),
                archives.c.wear_printer_cost.is_(None),
            )
            .values(wear_printer_cost=archives.c.wear_cost)
        )
        await db.execute(
            update(archives)
            .where(
                archives.c.wear_stamped.is_(False),
                or_(archives.c.wear_cost.is_not(None), archives.c.wear_hours.is_not(None)),
            )
            .values(wear_stamped=True)
        )
        done = await db.execute(
            update(archives)
            .where(archives.c.wear_rows_done.is_(False), archives.c.status.in_(FINISHED_STATUSES))
            .values(wear_rows_done=True)
        )
        await db.commit()
    logger.info("m318: rows marked written on %d finished print(s)", done.rowcount or 0)


async def replay(conn):
    """Repeat-safe: every table, column and index is created only when missing."""
    await upgrade(conn)
