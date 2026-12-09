"""A maintenance task is reset in one place: ``services/maintenance_reset.record_reset``.

The web route, the Telegram bot and (from the extended maintenance) a downtime record all
write the history row and move the task's counter through it. It flushes; the caller commits.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from backend.app.models.maintenance import MaintenanceHistory, MaintenanceType, PrinterMaintenance
from backend.app.models.telegram_chat import TelegramChat
from backend.app.models.user import User
from backend.app.services.maintenance_reset import NOBODY, Performer, record_reset

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


async def _item(db, printer_id: int, name: str = "Clean Nozzle") -> PrinterMaintenance:
    kind = MaintenanceType(name=name, is_system=True, default_interval_hours=100.0, printer_models='["*"]')
    db.add(kind)
    await db.commit()
    item = PrinterMaintenance(printer_id=printer_id, maintenance_type_id=kind.id)
    db.add(item)
    await db.commit()
    result = await db.execute(
        select(PrinterMaintenance)
        .where(PrinterMaintenance.id == item.id)
        .options(selectinload(PrinterMaintenance.maintenance_type))
    )
    return result.scalar_one()


async def _history(db) -> list[MaintenanceHistory]:
    return list((await db.execute(select(MaintenanceHistory).order_by(MaintenanceHistory.id))).scalars().all())


async def test_a_reset_writes_history_and_moves_the_counter(db_session, printer_factory):
    printer = await printer_factory(name="Farm-1")
    item = await _item(db_session, printer.id)
    user = User(username="ivan")
    db_session.add(user)
    await db_session.commit()

    row = await record_reset(db_session, item, performer=Performer.of_user(user), notes="greased", hours=123.5)
    await db_session.commit()

    [stored] = await _history(db_session)
    assert stored.id == row.id
    assert stored.printer_id == printer.id
    assert stored.printer_name == "Farm-1"
    assert stored.maintenance_type_name == "Clean Nozzle"
    assert stored.hours_at_maintenance == 123.5
    assert stored.notes == "greased"
    assert stored.performed_by_user_id == user.id
    assert stored.performed_by_name == "ivan"
    assert stored.performed_at is not None
    assert item.last_performed_hours == 123.5
    assert item.last_performed_at is not None


async def test_a_reset_without_hours_reads_the_printer(db_session, printer_factory):
    printer = await printer_factory(runtime_seconds=7200, print_hours_offset=1.0)
    item = await _item(db_session, printer.id)

    row = await record_reset(db_session, item, performer=NOBODY)
    await db_session.commit()

    assert row.hours_at_maintenance == pytest.approx(3.0)
    assert item.last_performed_hours == pytest.approx(3.0)
    assert row.performed_by_user_id is None
    assert row.performed_by_name is None


async def test_a_reset_only_flushes(db_session, printer_factory):
    printer = await printer_factory()
    item = await _item(db_session, printer.id)

    await record_reset(db_session, item, performer=NOBODY, hours=5.0)
    await db_session.rollback()

    assert await _history(db_session) == []


async def test_a_chat_reset_names_the_chat_or_its_user(db_session, printer_factory):
    user = User(username="olena")
    db_session.add(user)
    await db_session.commit()
    chat = TelegramChat(chat_id=4242, label="Farm chat", user_id=user.id)

    by_label = Performer.of_chat(chat, None)
    by_user = Performer.of_chat(chat, "olena")
    assert by_label == Performer(user_id=user.id, chat_id=chat.id, name="Farm chat")
    assert by_user.name == "olena"
    assert Performer.of_chat(None, None) == NOBODY

    printer = await printer_factory()
    item = await _item(db_session, printer.id)
    row = await record_reset(db_session, item, performer=by_user, hours=1.0)
    await db_session.commit()
    assert row.performed_by_user_id == user.id
    assert row.performed_by_name == "olena"


async def test_a_reset_names_the_downtime_it_was_done_in(db_session, printer_factory):
    from datetime import datetime

    from backend.app.models.downtime import DowntimeRecord

    printer = await printer_factory(name="Farm-2")
    item = await _item(db_session, printer.id)
    record = DowntimeRecord(
        printer_id=printer.id, printer_name="Farm-2", started_at=datetime(2026, 12, 1, 10, 0), opened_by="person"
    )
    db_session.add(record)
    await db_session.commit()

    row = await record_reset(db_session, item, performer=NOBODY, hours=10.0, downtime_record_id=record.id)
    plain = await record_reset(db_session, item, performer=NOBODY, hours=11.0)
    await db_session.commit()

    assert row.downtime_record_id == record.id
    assert plain.downtime_record_id is None
