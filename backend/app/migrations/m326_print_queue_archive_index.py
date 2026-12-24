"""An index on ``print_queue.archive_id`` (upstream audit v1.4.1 N12).

The archive export names the queue job each archive was printed by, one look-up per row. Without an index that
reads the whole queue history for every archive: minutes on a farm with tens of thousands of prints.
"""

version = 326
name = "print_queue_archive_index"


async def upgrade(conn):
    await conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_print_queue_archive ON print_queue (archive_id)")


async def replay(conn):
    """Repeat-safe: created only when missing."""
    await upgrade(conn)
