"""Write-off acts (spec workshop-write-offs-and-manual-issue, part A).

Stock that leaves for good — broken, scrapped, given away for parts — is written off as a
movement of its own kind («Списано»), not as a stocktake, so the journal can answer "how
much did we lose" apart from miscounts (owner, 2026-12-04). Every write-off is a document:
the act ``WO-<id>``, numbered from its id like a dispatch note, printed from a snapshot.

- ``stock_write_offs`` — the act: the reason (``note``, required), the order it belongs to
  when written off under one (``project_id`` + the snapshot of its code and name), the
  performer, the organisation's details as they were (``supplier``), the units in total.
  AUTOINCREMENT on SQLite: a code is never reissued.
- ``stock_write_off_lines`` — the act's lines, as named when it was written (product, SKU,
  configuration, part, quantity), like ``stock_issue_lines``.
- ``write_off_id`` on ``stock_item_movements`` and ``product_part_stock_movements`` — the act
  a movement belongs to, as ``stock_issue_id`` names an issue.

No data is written: earlier write-offs under an order stay without an act.
"""

from backend.app.migrations.helpers import add_column, table_exists

version = 280
name = "stock_write_offs"


async def upgrade(conn):
    sqlite = conn.dialect.name == "sqlite"
    pk = "INTEGER PRIMARY KEY AUTOINCREMENT" if sqlite else "SERIAL PRIMARY KEY"
    line_pk = "INTEGER PRIMARY KEY" if sqlite else "SERIAL PRIMARY KEY"
    ts = "DATETIME" if sqlite else "TIMESTAMP"
    json_type = "TEXT" if sqlite else "JSON"

    if not await table_exists(conn, "stock_write_offs"):
        await conn.exec_driver_sql(
            f"""
            CREATE TABLE stock_write_offs (
                id {pk},
                note TEXT NOT NULL,
                project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
                order_code VARCHAR(32),
                order_name VARCHAR(255),
                created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
                created_by_name VARCHAR(255),
                created_at {ts} NOT NULL,
                supplier {json_type},
                units INTEGER NOT NULL DEFAULT 0
            )
            """
        )
    await conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_stock_write_offs_project_id ON stock_write_offs (project_id)"
    )
    await conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_stock_write_offs_created_at ON stock_write_offs (created_at)"
    )
    if not await table_exists(conn, "stock_write_off_lines"):
        await conn.exec_driver_sql(
            f"""
            CREATE TABLE stock_write_off_lines (
                id {line_pk},
                write_off_id INTEGER NOT NULL REFERENCES stock_write_offs(id) ON DELETE CASCADE,
                position INTEGER NOT NULL,
                product_id INTEGER REFERENCES products(id) ON DELETE SET NULL,
                product_name VARCHAR(255) NOT NULL,
                sku VARCHAR(64),
                configuration {json_type} NOT NULL,
                part_name VARCHAR(512),
                quantity INTEGER NOT NULL,
                CONSTRAINT ck_stock_write_off_lines_quantity CHECK (quantity > 0)
            )
            """
        )
    await conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_stock_write_off_lines_act_position"
        " ON stock_write_off_lines (write_off_id, position)"
    )
    await conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_stock_write_off_lines_product_id ON stock_write_off_lines (product_id)"
    )
    for table in ("stock_item_movements", "product_part_stock_movements"):
        if await table_exists(conn, table):
            await add_column(conn, table, "write_off_id INTEGER REFERENCES stock_write_offs(id) ON DELETE SET NULL")
            await conn.exec_driver_sql(f"CREATE INDEX IF NOT EXISTS ix_{table}_write_off_id ON {table} (write_off_id)")


async def replay(conn):
    """Repeat-safe: every table, column and index is created only when missing."""
    await upgrade(conn)
