"""«Extended maintenance»: the spare-parts stock (spec maintenance-downtime-and-spare-parts, stage Б).

The catalog of m287 gets a stock. Its tables:

- ``spare_part_acts`` — every change of the stock is an act (``SA-0042``): a receipt, an
  installation, a return of a used part, a retirement, a write-off for a repair, an issue, a
  loss, an inventory, a part installed before tracking, a reversal. An act is never edited or
  deleted: a mistake is a reversal act (``reverses_act_id``, unique — an act is reversed once).
  It keeps the name of its printer, so it outlives the printer; a downtime record's parts are
  the acts linked to it.
- ``spare_part_batches`` — what one receipt line brought in, at its unit price; FIFO takes the
  oldest by date, then id (``ix_spare_part_batches_fifo``).
- ``spare_part_instances`` — one unit of an installable item (``SI-0007``): new, installed, used
  or retired, with the hours it had before tracking; no batch means installed before tracking.
- ``spare_part_installations`` — an instance on a printer, from install to removal, with the
  printer's hours at both ends; at most one current per instance
  (``ix_spare_part_installations_one_current``); ``replaced_installation_id`` names the
  installation it took the place of, so a reversal of the install can put that one back.
- ``spare_part_act_lines`` — what an act moved: a signed quantity of new or used stock, and the
  signed change of the stock's value as ``amount``. Money is that signed amount, not a price
  copied around: a receipt adds its value, a write-off takes the batch's price out, a new
  instance's price leaves the stock once — when it is installed — and a used one carries none,
  so the stock's value and a repair's cost are sums of lines.
- ``spare_part_items`` + ``stock_new`` / ``stock_used`` / ``low_notified`` — the item's counters,
  recomputed from these rows by the stock's one writer, and whether its fall below the minimum
  was announced.
"""

from backend.app.migrations.helpers import add_column, table_exists

version = 288
name = "spare_parts_stock"


async def upgrade(conn):
    sqlite = conn.dialect.name == "sqlite"
    pk = "INTEGER PRIMARY KEY" if sqlite else "SERIAL PRIMARY KEY"
    ts = "DATETIME" if sqlite else "TIMESTAMP"
    real = "FLOAT"

    tables = (
        (
            "spare_part_acts",
            f"""
            id {pk},
            kind VARCHAR(16) NOT NULL,
            occurred_at {ts} NOT NULL,
            created_at {ts} NOT NULL,
            printer_id INTEGER REFERENCES printers(id) ON DELETE SET NULL,
            printer_name VARCHAR(255) NOT NULL DEFAULT '',
            downtime_record_id INTEGER REFERENCES downtime_records(id) ON DELETE SET NULL,
            reverses_act_id INTEGER UNIQUE REFERENCES spare_part_acts(id),
            supplier VARCHAR(200),
            recipient VARCHAR(200),
            note TEXT,
            created_by_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
            created_by_name VARCHAR(150)
            """,
        ),
        (
            "spare_part_batches",
            f"""
            id {pk},
            item_id INTEGER NOT NULL REFERENCES spare_part_items(id),
            act_id INTEGER NOT NULL REFERENCES spare_part_acts(id),
            received_at {ts} NOT NULL,
            quantity_received {real} NOT NULL,
            quantity_remaining {real} NOT NULL,
            unit_price {real} NOT NULL
            """,
        ),
        (
            "spare_part_instances",
            f"""
            id {pk},
            item_id INTEGER NOT NULL REFERENCES spare_part_items(id),
            batch_id INTEGER REFERENCES spare_part_batches(id),
            state VARCHAR(16) NOT NULL,
            label VARCHAR(64),
            shelf_location VARCHAR(64),
            prior_hours {real} NOT NULL DEFAULT 0,
            created_at {ts} NOT NULL
            """,
        ),
        (
            "spare_part_installations",
            f"""
            id {pk},
            instance_id INTEGER NOT NULL REFERENCES spare_part_instances(id),
            printer_id INTEGER REFERENCES printers(id) ON DELETE SET NULL,
            printer_name VARCHAR(255) NOT NULL DEFAULT '',
            place VARCHAR(120),
            installed_at {ts} NOT NULL,
            hours_at_install {real},
            install_act_id INTEGER NOT NULL REFERENCES spare_part_acts(id),
            downtime_record_id INTEGER REFERENCES downtime_records(id) ON DELETE SET NULL,
            removed_at {ts},
            hours_at_removal {real},
            removal_code VARCHAR(32),
            removal_reason VARCHAR(500),
            removal_act_id INTEGER REFERENCES spare_part_acts(id),
            replaced_installation_id INTEGER REFERENCES spare_part_installations(id)
            """,
        ),
        (
            "spare_part_act_lines",
            f"""
            id {pk},
            act_id INTEGER NOT NULL REFERENCES spare_part_acts(id),
            item_id INTEGER NOT NULL REFERENCES spare_part_items(id),
            batch_id INTEGER REFERENCES spare_part_batches(id),
            instance_id INTEGER REFERENCES spare_part_instances(id),
            condition VARCHAR(8),
            quantity {real} NOT NULL,
            amount {real}
            """,
        ),
    )
    for table_name, body in tables:
        if not await table_exists(conn, table_name):
            await conn.exec_driver_sql(f"CREATE TABLE {table_name} ({body})")

    for ddl in (
        "CREATE INDEX IF NOT EXISTS ix_spare_part_acts_printer_id ON spare_part_acts (printer_id)",
        "CREATE INDEX IF NOT EXISTS ix_spare_part_acts_downtime_record_id ON spare_part_acts (downtime_record_id)",
        "CREATE INDEX IF NOT EXISTS ix_spare_part_batches_fifo ON spare_part_batches (item_id, received_at, id)",
        "CREATE INDEX IF NOT EXISTS ix_spare_part_instances_item_id ON spare_part_instances (item_id)",
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_spare_part_installations_one_current"
        " ON spare_part_installations (instance_id) WHERE removed_at IS NULL",
        "CREATE INDEX IF NOT EXISTS ix_spare_part_installations_printer_id ON spare_part_installations (printer_id)",
        "CREATE INDEX IF NOT EXISTS ix_spare_part_act_lines_act_id ON spare_part_act_lines (act_id)",
        "CREATE INDEX IF NOT EXISTS ix_spare_part_act_lines_item_id ON spare_part_act_lines (item_id)",
    ):
        await conn.exec_driver_sql(ddl)

    # A database that ran this migration before the column was added to it (never released).
    await add_column(
        conn, "spare_part_installations", "replaced_installation_id INTEGER REFERENCES spare_part_installations(id)"
    )

    if await table_exists(conn, "spare_part_items"):
        await add_column(conn, "spare_part_items", f"stock_new {real} NOT NULL DEFAULT 0")
        await add_column(conn, "spare_part_items", "stock_used INTEGER NOT NULL DEFAULT 0")
        await add_column(conn, "spare_part_items", "low_notified BOOLEAN NOT NULL DEFAULT FALSE")


async def replay(conn):
    """Repeat-safe: every table, column and index is created only when missing."""
    await upgrade(conn)
