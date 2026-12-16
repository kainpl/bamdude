"""m314 adds «Send goes to the library» to virtual printers, off for every one that exists (#153)."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from backend.app.migrations import m314_vp_send_to_library as migration
from backend.app.models.virtual_printer import VirtualPrinter


async def test_an_existing_virtual_printer_keeps_queueing_every_upload(test_engine):
    sessions = async_sessionmaker(test_engine, expire_on_commit=False)
    async with sessions() as db:
        db.add(VirtualPrinter(name="Old", mode="auto_queue", serial_suffix="391800009"))
        await db.commit()
    async with test_engine.begin() as conn:
        await conn.execute(text("ALTER TABLE virtual_printers DROP COLUMN send_to_library"))
    async with test_engine.begin() as conn:
        await migration.upgrade(conn)
        await migration.upgrade(conn)  # a rerun adds nothing
        value = (await conn.execute(text("SELECT send_to_library FROM virtual_printers WHERE name = 'Old'"))).scalar()

    assert not value


async def test_a_virtual_printer_made_now_takes_it_on(test_engine):
    sessions = async_sessionmaker(test_engine, expire_on_commit=False)
    async with sessions() as db:
        vp = VirtualPrinter(name="New", mode="print_queue", serial_suffix="391800010")
        db.add(vp)
        await db.commit()
        assert vp.send_to_library is True
