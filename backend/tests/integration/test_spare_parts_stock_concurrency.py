"""Two acts of the spare-parts stock at once, each in its own session on a file-backed SQLite
database — the farm's default backend.

SQLite's dialect emits no ``FOR UPDATE`` and pysqlite opens a transaction only at the first write,
so a writer that reads before it writes decides against a stock another connection is changing.
The stock's writer therefore takes SQLite's one write lock before its first read: of two people
taking the last unit, the second waits, reads what the first committed and is refused. The same
lock keeps a reversal's SAVEPOINT inside a real transaction, so a request that fails after it
leaves nothing behind.

Each test pauses the first writer just before it writes (``_act``), long enough that an unlocked
second writer would have read and planned against the same stock.
"""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.app.core.database import Base, configure_sqlite_connection, import_all_models
from backend.app.models.printer import Printer
from backend.app.models.spare_parts import SparePartGroup
from backend.app.models.spare_parts_stock import SparePartAct, SparePartBatch, SparePartInstance
from backend.app.services import spare_parts_catalog, spare_parts_stock
from backend.app.services.maintenance_reset import NOBODY
from backend.app.services.spare_parts_catalog import CatalogRefusal
from backend.app.services.spare_parts_stock import OutLine, ReceiptLine, StockRefusal

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

#: How long the first writer holds still before it writes.
_PAUSE = 0.6


@pytest.fixture
async def factory(tmp_path):
    import_all_models()
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'stock.db').as_posix()}")
    event.listen(engine.sync_engine, "connect", configure_sqlite_connection)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


class _Pause:
    """Once armed, the first act written waits ``_PAUSE`` before it is written; the rest go on."""

    def __init__(self) -> None:
        self.armed = False

    def arm(self) -> None:
        self.armed = True


@pytest.fixture
def paused(monkeypatch):
    original = spare_parts_stock._act
    pause = _Pause()

    async def waiting(db, kind, **kwargs):
        if pause.armed:
            pause.armed = False
            await asyncio.sleep(_PAUSE)
        return await original(db, kind, **kwargs)

    monkeypatch.setattr(spare_parts_stock, "_act", waiting)
    return pause


async def _item(db, *, installable: bool, name: str):
    group = await spare_parts_catalog.create_group(
        db, name=name, unit="pcs" if installable else "m", installable=installable, characteristics=[("Size", True)]
    )
    characteristic = (await spare_parts_catalog._characteristics(db, group.id))[0]
    item, _ = await spare_parts_catalog.find_or_create_item(
        db, group.id, manufacturer="Bambu", values={characteristic.id: "1"}
    )
    await db.commit()
    return item


async def _printer(db, name: str, serial: str) -> Printer:
    printer = Printer(name=name, serial_number=serial, ip_address="192.168.1.10", access_code="12345678", model="X1C")
    db.add(printer)
    await db.commit()
    return printer


async def _both(first, second):
    """Start ``first``, then ``second`` a moment later, each in its own session; their outcomes."""

    async def started_late():
        await asyncio.sleep(_PAUSE / 4)
        return await second()

    return await asyncio.gather(first(), started_late())


def _attempt(factory, write):
    async def run():
        async with factory() as db:
            try:
                await write(db)
                await db.commit()
                return "written"
            except (StockRefusal, CatalogRefusal) as refusal:
                await db.rollback()
                return f"{refusal.status} {refusal.code}"

    return run


async def _count(factory, kind: str) -> int:
    async with factory() as db:
        return int(await db.scalar(select(func.count()).select_from(SparePartAct).where(SparePartAct.kind == kind)))


async def test_two_write_offs_of_the_last_unit_the_second_is_refused(factory, paused):
    async with factory() as db:
        item = await _item(db, installable=False, name="PTFE")
        await spare_parts_stock.receive(db, [ReceiptLine(item.id, 1, 10.0)], performer=NOBODY)
        await db.commit()

    def take(db):
        return spare_parts_stock.write_off(db, "repair", [OutLine(item.id, quantity=1)], performer=NOBODY, note=None)

    paused.arm()
    outcomes = await _both(_attempt(factory, take), _attempt(factory, take))

    assert outcomes == ["written", "409 not_enough_stock"]
    assert await _count(factory, "repair") == 1
    async with factory() as db:
        assert await db.scalar(select(func.sum(SparePartBatch.quantity_remaining))) == 0


async def test_one_part_issued_twice_at_once_is_issued_once(factory, paused):
    async with factory() as db:
        item = await _item(db, installable=True, name="Hotend")
        await spare_parts_stock.receive(db, [ReceiptLine(item.id, 1, 450.0)], performer=NOBODY)
        await db.commit()
        instance_id = await db.scalar(select(SparePartInstance.id))

    def issue(db):
        return spare_parts_stock.write_off(
            db,
            "issue",
            [OutLine(item.id, instance_ids=(instance_id,))],
            performer=NOBODY,
            note="for the lab",
            recipient="Lab",
        )

    paused.arm()
    outcomes = await _both(_attempt(factory, issue), _attempt(factory, issue))

    assert outcomes[0] == "written"
    assert outcomes[1].startswith("409 ")
    assert await _count(factory, "issue") == 1


async def test_the_last_new_part_installed_twice_at_once_the_second_is_refused(factory, paused):
    async with factory() as db:
        item = await _item(db, installable=True, name="Hotend")
        await spare_parts_stock.receive(db, [ReceiptLine(item.id, 1, 450.0)], performer=NOBODY)
        a = await _printer(db, "A", "00M090000000001")
        b = await _printer(db, "B", "00M090000000002")
        await db.commit()

    def install_on(printer_id):
        def write(db):
            return spare_parts_stock.install(
                db,
                printer_id=printer_id,
                item_id=item.id,
                instance_id=None,
                place=None,
                downtime_record_id=None,
                performer=NOBODY,
            )

        return write

    paused.arm()
    outcomes = await _both(_attempt(factory, install_on(a.id)), _attempt(factory, install_on(b.id)))

    assert outcomes == ["written", "409 not_enough_stock"]
    assert await _count(factory, "install") == 1


async def test_a_group_does_not_change_kind_under_a_receipt_in_flight(factory, paused):
    async with factory() as db:
        item = await _item(db, installable=False, name="Grease")
        group_id = item.group_id

    def receive(db):
        return spare_parts_stock.receive(db, [ReceiptLine(item.id, 5, 1.0)], performer=NOBODY)

    async def flip(db):
        group = await db.get(SparePartGroup, group_id)
        await spare_parts_catalog.edit_group(db, group, installable=True)

    paused.arm()
    outcomes = await _both(_attempt(factory, receive), _attempt(factory, flip))

    assert outcomes == ["written", "409 group_has_stock"]
    async with factory() as db:
        assert (await db.get(SparePartGroup, group_id)).installable is False


async def test_a_reversal_that_fails_after_its_savepoint_leaves_nothing(factory):
    async with factory() as db:
        item = await _item(db, installable=False, name="Grease")
        receipt = (await spare_parts_stock.receive(db, [ReceiptLine(item.id, 5, 1.0)], performer=NOBODY)).acts[0]
        await db.commit()

    async with factory() as db:
        await spare_parts_stock.reverse(db, receipt.id, performer=NOBODY, note="typo")
        await db.rollback()  # the request failed after the reversal was planned and written

    assert await _count(factory, "reversal") == 0
    async with factory() as db:
        assert await db.scalar(select(func.sum(SparePartBatch.quantity_remaining))) == 5
        await spare_parts_stock.reverse(db, receipt.id, performer=NOBODY, note="typo")
        await db.commit()
    assert await _count(factory, "reversal") == 1
