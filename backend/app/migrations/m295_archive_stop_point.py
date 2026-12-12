"""How far a print that stopped got (the archive's weight is the print's own, owner 2026-12-12).

A failed or cancelled print weighs what it used up to where it stopped (``services/printed_weight.py``).
When its 3MF lands only after its end -- the download retried later -- nothing at that moment says
where it stopped any more. ``print_archives.stopped_progress`` keeps the end's progress, in percent,
so the late file weighs the print by it instead of writing the whole plate's estimate. NULL for a
print that did not stop, for one whose end carried no progress, and for every archive before.
"""

from backend.app.migrations.helpers import add_column, table_exists

version = 295
name = "archive_stop_point"


async def upgrade(conn):
    if await table_exists(conn, "print_archives"):
        await add_column(conn, "print_archives", "stopped_progress FLOAT")
