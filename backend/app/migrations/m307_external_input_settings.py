"""A person's name and link for each external spool input of a printer (upstream #3874).

``external_input_settings`` holds one row per (printer, input) that has a name or a link:
the input's stored index ``(255, ext_index)``, 0..8 (``utils/tray_ids``) – never the global
tray id. The name (≤ 50) replaces "External" / Ext-L / Ext-R / Ext-n on the card, the print
dialog's mapping, the slicing spool picker and the QR assignment; the link (≤ 500, http(s)
only, checked by the schema) opens the input's own page from the slot's menu.

A printer-owned table: ``printer_id`` NOT NULL with ``ON DELETE CASCADE``, and the printer
delete removes the rows explicitly (``PRINTER_CASCADE_MODELS``) – SQLite keeps FK actions off.
Nothing to seed.
"""

from backend.app.migrations.helpers import table_exists

version = 307
name = "external_input_settings"


async def upgrade(conn):
    sqlite = conn.dialect.name == "sqlite"
    pk = "INTEGER PRIMARY KEY AUTOINCREMENT" if sqlite else "SERIAL PRIMARY KEY"
    ts = "DATETIME DEFAULT CURRENT_TIMESTAMP" if sqlite else "TIMESTAMP DEFAULT CURRENT_TIMESTAMP"
    if not await table_exists(conn, "external_input_settings"):
        await conn.exec_driver_sql(
            f"""
            CREATE TABLE external_input_settings (
                id {pk},
                printer_id INTEGER NOT NULL REFERENCES printers(id) ON DELETE CASCADE,
                ext_index INTEGER NOT NULL,
                name VARCHAR(50),
                link VARCHAR(500),
                created_at {ts} NOT NULL,
                updated_at {ts} NOT NULL,
                CONSTRAINT uq_external_input_setting UNIQUE (printer_id, ext_index)
            )
            """
        )
    # Outside the guard: a fresh install has it from ``create_all`` (``index=True``), a table
    # that somehow lacks it still gets it.
    await conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_external_input_settings_printer_id ON external_input_settings (printer_id)"
    )


async def replay(conn):
    """Repeat-safe: the table and its index are created only when missing."""
    await upgrade(conn)
