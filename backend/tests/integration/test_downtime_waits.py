"""The downtime waits writer (``services/downtime_waits``, spec downtime-waits §5).

A wait opens only while the journal is on, the printer exists and has neither an open record nor
an open wait; it closes whatever the switch, and one shorter than a minute is deleted then.
Opening a record — or joining an open one — closes the printer's wait at that moment: every pause
is an incident or a wait, never both. The plate waits follow the set of printers a job waits for.
A deleted printer's wait closes and stays under its name; a deleted archive leaves its print name.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from backend.app.models.downtime import DowntimeWait
from backend.app.models.settings import Settings
from backend.app.services import content_delete_rows, downtime_records, downtime_waits
from backend.app.services.downtime_records import UNSET, Trigger
from backend.app.services.maintenance_reset import Performer

pytestmark = [pytest.mark.integration]

T0 = datetime(2026, 12, 10, 10, 0)


async def _switch(db, on: bool) -> None:
    row = await db.scalar(select(Settings).where(Settings.key == "extended_maintenance_enabled"))
    value = "true" if on else "false"
    if row is None:
        db.add(Settings(key="extended_maintenance_enabled", value=value))
    else:
        row.value = value
    await db.commit()


@pytest.fixture
async def on(db_session):
    await _switch(db_session, True)
    return db_session


async def _waits(db) -> list[DowntimeWait]:
    query = select(DowntimeWait).order_by(DowntimeWait.id).execution_options(populate_existing=True)
    return list((await db.execute(query)).scalars().all())


@pytest.mark.asyncio
async def test_open_and_close_a_wait(on, printer_factory, archive_factory):
    printer = await printer_factory(name="Mini 1")
    archive = await archive_factory(printer.id, print_name="Bracket", filename="bracket.gcode.3mf")

    wait = await downtime_waits.open_wait(
        on,
        printer.id,
        reason="filament_runout",
        at=T0,
        hms_code="07FF200000020001",
        hms_text="External filament has run out",
        archive_id=archive.id,
    )
    await on.commit()
    assert wait is not None
    closed = await downtime_waits.close_open(on, printer.id, at=T0 + timedelta(minutes=5), end_approximate=True)
    await on.commit()

    [kept] = await _waits(on)
    assert closed is not None and closed.id == kept.id
    assert (kept.printer_id, kept.printer_name, kept.reason) == (printer.id, "Mini 1", "filament_runout")
    assert (kept.hms_code, kept.hms_text) == ("07FF200000020001", "External filament has run out")
    assert (kept.archive_id, kept.print_name) == (archive.id, "Bracket")
    assert (kept.started_at, kept.ended_at) == (T0, T0 + timedelta(minutes=5))
    assert (kept.start_approximate, kept.end_approximate, kept.not_counted) == (False, True, False)


@pytest.mark.asyncio
async def test_a_wait_under_a_minute_is_deleted_at_close(on, printer_factory):
    short, long = await printer_factory(), await printer_factory()
    for printer in (short, long):
        await downtime_waits.open_wait(on, printer.id, reason="person_pause", at=T0)
    assert await downtime_waits.close_open(on, short.id, at=T0 + timedelta(seconds=59)) is None
    assert await downtime_waits.close_open(on, long.id, at=T0 + timedelta(seconds=60)) is not None
    await on.commit()

    [kept] = await _waits(on)
    assert kept.printer_id == long.id


@pytest.mark.asyncio
async def test_no_wait_while_a_record_is_open(on, printer_factory):
    printer = await printer_factory()
    await downtime_records.open_or_attach(on, printer.id, Trigger(kind="offline", at=T0))

    assert await downtime_waits.open_wait(on, printer.id, reason="door_open", at=T0 + timedelta(minutes=1)) is None
    assert await _waits(on) == []


@pytest.mark.asyncio
async def test_one_open_wait_per_printer(on, printer_factory):
    printer = await printer_factory()
    assert await downtime_waits.open_wait(on, printer.id, reason="door_open", at=T0) is not None
    assert await downtime_waits.open_wait(on, printer.id, reason="person_pause", at=T0) is None
    await on.commit()

    [wait] = await _waits(on)
    assert wait.reason == "door_open"


@pytest.mark.asyncio
async def test_an_unknown_reason_is_refused(on, printer_factory):
    printer = await printer_factory()
    with pytest.raises(ValueError):
        await downtime_waits.open_wait(on, printer.id, reason="printer_detection", at=T0)


@pytest.mark.asyncio
async def test_opening_a_record_closes_the_wait(on, printer_factory):
    by_trigger, by_person, backdated = await printer_factory(), await printer_factory(), await printer_factory()
    for printer in (by_trigger, by_person, backdated):
        await downtime_waits.open_wait(on, printer.id, reason="person_pause", at=T0)
    later = T0 + timedelta(minutes=5)

    record, _ = await downtime_records.open_or_attach(on, by_trigger.id, Trigger(kind="offline", at=later))
    performer = Performer(user_id=None, chat_id=None, name=None)
    await downtime_records.open_manual(
        on, by_person.id, started_at=later, ended_at=None, cause_id=None, description=None, performer=performer
    )
    await downtime_records.open_manual(
        on,
        backdated.id,
        started_at=T0 - timedelta(hours=2),
        ended_at=T0 - timedelta(hours=1),
        cause_id=None,
        description=None,
        performer=performer,
    )
    await on.commit()

    waits = {wait.printer_id: wait for wait in await _waits(on)}
    assert waits[by_trigger.id].ended_at == record.started_at == later
    assert waits[by_person.id].ended_at == later
    assert waits[backdated.id].ended_at is None


@pytest.mark.asyncio
async def test_off_opens_nothing_and_still_closes(db_session, printer_factory):
    await _switch(db_session, True)
    printer = await printer_factory()
    other = await printer_factory()
    await downtime_waits.open_wait(db_session, printer.id, reason="person_pause", at=T0)
    await db_session.commit()
    await _switch(db_session, False)

    assert await downtime_waits.open_wait(db_session, other.id, reason="person_pause", at=T0) is None
    assert await downtime_waits.close_open(db_session, printer.id, at=T0 + timedelta(minutes=3)) is not None
    await db_session.commit()

    [wait] = await _waits(db_session)
    assert wait.printer_id == printer.id and wait.ended_at == T0 + timedelta(minutes=3)


@pytest.mark.asyncio
async def test_close_open_closes_only_the_named_reasons(on, printer_factory):
    printer = await printer_factory()
    await downtime_waits.open_wait(on, printer.id, reason=downtime_waits.PLATE, at=T0)

    closed = await downtime_waits.close_open(
        on, printer.id, at=T0 + timedelta(minutes=5), reasons=downtime_waits.PAUSE_REASONS
    )
    await on.commit()

    assert closed is None
    [wait] = await _waits(on)
    assert wait.ended_at is None


@pytest.mark.asyncio
async def test_settle_plate_opens_and_closes(on, printer_factory, archive_factory):
    plate, paused = await printer_factory(), await printer_factory()
    archive = await archive_factory(plate.id)
    await downtime_waits.open_wait(on, paused.id, reason="person_pause", at=T0)

    await downtime_waits.settle_plate(on, {plate.id: archive.id}, at=T0 + timedelta(minutes=1))
    await on.commit()
    waits = {wait.printer_id: wait for wait in await _waits(on)}
    assert waits[plate.id].reason == downtime_waits.PLATE and waits[plate.id].archive_id == archive.id
    assert waits[plate.id].ended_at is None

    await downtime_waits.settle_plate(on, {}, at=T0 + timedelta(minutes=30))
    await on.commit()
    waits = {wait.printer_id: wait for wait in await _waits(on)}
    assert waits[plate.id].ended_at == T0 + timedelta(minutes=30)
    assert waits[paused.id].ended_at is None


@pytest.mark.asyncio
async def test_deleting_a_printer_closes_and_detaches_its_waits(on, async_client: AsyncClient, printer_factory):
    printer = await printer_factory(name="Retired")
    await downtime_waits.open_wait(on, printer.id, reason="door_open", at=T0)
    await on.commit()

    response = await async_client.delete(f"/api/v1/printers/{printer.id}")
    assert response.status_code == 200

    [kept] = await _waits(on)
    assert kept.printer_id is None and kept.printer_name == "Retired"
    assert kept.ended_at is not None


@pytest.mark.asyncio
async def test_deleting_an_archive_detaches_its_waits(on, printer_factory, archive_factory):
    printer = await printer_factory()
    archive = await archive_factory(printer.id, print_name="Hinge")
    await downtime_waits.open_wait(on, printer.id, reason="door_open", at=T0, archive_id=archive.id)
    await on.commit()

    await content_delete_rows.archive_rows(on, archive)
    await on.commit()

    [kept] = await _waits(on)
    assert kept.archive_id is None and kept.print_name == "Hinge"


@pytest.mark.asyncio
async def test_edit_not_counted_and_note(on, printer_factory):
    printer = await printer_factory()
    wait = await downtime_waits.open_wait(on, printer.id, reason="person_pause", at=T0)

    await downtime_waits.edit(on, wait, not_counted=True, note="a test pause")
    await downtime_waits.edit(on, wait, not_counted=UNSET, note=UNSET)
    await on.commit()
    [kept] = await _waits(on)
    assert (kept.not_counted, kept.note) == (True, "a test pause")

    await downtime_waits.edit(on, kept, not_counted=False, note=None)
    await on.commit()
    [kept] = await _waits(on)
    assert (kept.not_counted, kept.note) == (False, None)
