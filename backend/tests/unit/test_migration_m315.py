"""m315 adds the removal a queued job's author asked for (N07), empty for every job that exists."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from backend.app.migrations import m315_queue_library_cleanup as migration
from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer_queue import PrinterQueue


async def test_an_existing_job_removes_nothing(test_engine, printer_factory):
    printer = await printer_factory(name="P")
    sessions = async_sessionmaker(test_engine, expire_on_commit=False)
    async with sessions() as db:
        db.add(PrinterQueue(id=printer.id, printer_id=printer.id))
        db.add(PrintQueueItem(queue_id=printer.id, position=1, status="pending"))
        db.add(AutoQueueItem(position=1, status="pending"))
        await db.commit()
    async with test_engine.begin() as conn:
        for table in ("print_queue", "auto_queue_items"):
            await conn.execute(text(f"ALTER TABLE {table} DROP COLUMN cleanup_library_identity"))
    async with test_engine.begin() as conn:
        await migration.upgrade(conn)
        await migration.upgrade(conn)  # a rerun adds nothing
        values = [
            (await conn.execute(text(f"SELECT cleanup_library_identity FROM {table}"))).scalars().all()
            for table in ("print_queue", "auto_queue_items")
        ]

    assert values == [[None], [None]]
