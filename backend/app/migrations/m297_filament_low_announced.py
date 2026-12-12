"""The low-filament announcements of Spoolman-bound slots survive a restart (upstream e928e7a9b, #3877).

``printers.filament_low_announced`` -- ``{global tray id: tray identity}`` of the slots whose spool has
already been announced low (``services/filament_low.py``). That memory lived only in the process, so
every restart announced each slot that was still low once more, on every printer, when its first AMS
frame arrived. A spool bound to BamDude's own inventory already kept its memory (``spools.low_stock_notified``,
m117). Kept with the printer record as ``hms_notified_faults`` is (m256): it goes with the printer.
NULL is a printer from before the column, or one with nothing announced.
"""

from sqlalchemy import text

from backend.app.migrations.helpers import add_column

version = 297
name = "filament_low_announced"


async def upgrade(conn):
    if conn.dialect.name == "postgresql":
        await conn.execute(text("ALTER TABLE printers ADD COLUMN IF NOT EXISTS filament_low_announced JSON"))
    else:
        await add_column(conn, "printers", "filament_low_announced TEXT")
