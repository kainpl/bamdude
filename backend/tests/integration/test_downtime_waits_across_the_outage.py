"""The waits around BamDude's own outage (spec downtime-waits §2.5–2.7, §5.4, §5.8; 2026-12-11).

X2D, 2026-12-11: BamDude was down from 04:14 to 12:03, the print had ended in the night, and the
farm stood on its startup hold until 12:43. The plate was cleared at 12:30 and the journal showed
nothing: the hold stops the scheduler's pass, so no job was marked «plate not cleared», and the
printers with work stood for the hold itself under no reason at all.

- While the farm is held, a plate wait is read from the gate and the job, without the pass's mark.
- A plate wait of a print whose end BamDude did not see starts where the reconcile put the end.
- A printer that has work it could take stands for the hold: ``farm_startup_hold``, closed when a
  person releases the farm.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from backend.app.models.downtime import DowntimeWait
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer_queue import PrinterQueue
from backend.app.models.settings import Settings
from backend.app.services import downtime_triggers, downtime_waits, farm_startup_guard as guard_module
from backend.app.services.downtime_waits import FARM_HOLD, PLATE
from backend.app.services.printer_manager import printer_manager

pytestmark = [pytest.mark.integration]

T0 = datetime(2026, 12, 11, 10, 4)


@pytest.fixture
async def on(db_session):
    db_session.add(Settings(key="extended_maintenance_enabled", value="true"))
    await db_session.commit()
    return db_session


@pytest.fixture
def clock(monkeypatch):
    moment = {"now": T0}
    monkeypatch.setattr(downtime_triggers, "_now", lambda: moment["now"])
    return moment


@pytest.fixture
def farm(monkeypatch):
    """The farm's startup hold — on until the test lifts it."""
    state = {"held": True}
    monkeypatch.setattr(guard_module.farm_startup_guard, "allowed", lambda: not state["held"])
    return state


@pytest.fixture
def printers(monkeypatch):
    """Each printer's live state as BamDude sees it (``None`` — not connected) and its gate."""
    states: dict[int, str | None] = {}
    gates: set[int] = set()
    monkeypatch.setattr(printer_manager, "is_connected", lambda pid: states.get(pid) is not None)
    monkeypatch.setattr(
        printer_manager,
        "get_status",
        lambda pid: SimpleNamespace(state=states[pid], connected=True) if states.get(pid) else None,
    )
    monkeypatch.setattr(printer_manager, "is_awaiting_plate_clear", lambda pid: pid in gates)
    return SimpleNamespace(states=states, gates=gates)


async def _printer_with_work(
    db,
    printer_factory,
    archive_factory,
    printers,
    *,
    state="FINISH",
    gate=True,
    require_plate_clear=True,
    job=True,
    manual_start=False,
    scheduled_time=None,
    queue_paused=False,
):
    printer = await printer_factory(name="X2D")
    printer.require_plate_clear = require_plate_clear
    archive = await archive_factory(printer.id, print_name="Lamp", filename="lamp.gcode.3mf")
    if gate:
        printer.awaiting_plate_clear = True
        printer.awaiting_plate_clear_archive_id = archive.id
        printers.gates.add(printer.id)
    queue = PrinterQueue(id=printer.id, printer_id=printer.id, is_paused=queue_paused)
    db.add(queue)
    await db.flush()
    item = None
    if job:
        # Never marked: the hold stopped the pass before it judged the job.
        item = PrintQueueItem(
            queue_id=queue.id, status="pending", position=1, manual_start=manual_start, scheduled_time=scheduled_time
        )
        db.add(item)
    await db.commit()
    printers.states[printer.id] = state
    return printer, archive, item


async def _waits(db) -> list[DowntimeWait]:
    query = select(DowntimeWait).order_by(DowntimeWait.id).execution_options(populate_existing=True)
    return list((await db.execute(query)).scalars().all())


@pytest.fixture(autouse=True)
def _no_unseen_ends_left():
    downtime_waits.take_unseen_ends()
    yield
    downtime_waits.take_unseen_ends()


class TestThePlateWhileTheFarmIsHeld:
    @pytest.mark.asyncio
    async def test_a_held_plate_with_a_job_is_a_plate_wait_without_the_passs_mark(
        self, on, clock, farm, printers, printer_factory, archive_factory
    ):
        printer, archive, _ = await _printer_with_work(on, printer_factory, archive_factory, printers)

        await downtime_triggers.plate_pass()

        [wait] = await _waits(on)
        assert (wait.printer_id, wait.reason, wait.archive_id, wait.started_at) == (printer.id, PLATE, archive.id, T0)
        assert wait.start_approximate is False

    @pytest.mark.asyncio
    async def test_after_the_hold_the_plate_wait_follows_the_passs_mark_again(
        self, on, clock, farm, printers, printer_factory, archive_factory
    ):
        await _printer_with_work(on, printer_factory, archive_factory, printers)
        await downtime_triggers.plate_pass()

        farm["held"] = False
        clock["now"] = T0 + timedelta(minutes=10)
        await downtime_triggers.plate_pass()

        [wait] = await _waits(on)
        assert wait.ended_at == T0 + timedelta(minutes=10)

    @pytest.mark.asyncio
    async def test_clearing_the_plate_under_the_hold_turns_the_wait_to_the_hold(
        self, on, clock, farm, printers, printer_factory, archive_factory
    ):
        printer, _, _ = await _printer_with_work(on, printer_factory, archive_factory, printers)
        await downtime_triggers.plate_pass()

        printers.gates.discard(printer.id)
        clock["now"] = T0 + timedelta(minutes=26)
        await downtime_triggers.plate_released(printer.id)
        printers.states[printer.id] = "IDLE"
        clock["now"] = T0 + timedelta(minutes=27)
        await downtime_triggers.plate_pass()

        plate, hold = await _waits(on)
        assert (plate.reason, plate.ended_at) == (PLATE, T0 + timedelta(minutes=26))
        assert (hold.reason, hold.started_at, hold.ended_at) == (FARM_HOLD, T0 + timedelta(minutes=27), None)


class TestThePrintEndBamDudeDidNotSee:
    @pytest.mark.asyncio
    async def test_the_plate_wait_starts_where_the_reconcile_put_the_end(
        self, on, clock, farm, printers, printer_factory, archive_factory
    ):
        printer, archive, _ = await _printer_with_work(on, printer_factory, archive_factory, printers)
        ended = T0 - timedelta(hours=2, minutes=36)
        downtime_waits.note_unseen_end(printer.id, archive.id, ended)

        await downtime_triggers.plate_pass()

        [wait] = await _waits(on)
        assert (wait.reason, wait.started_at, wait.start_approximate) == (PLATE, ended, True)

    @pytest.mark.asyncio
    async def test_the_note_is_spent_on_the_first_pass(
        self, on, clock, farm, printers, printer_factory, archive_factory
    ):
        """No job waited when BamDude came back: a job added later waits from when it came."""
        printer, archive, _ = await _printer_with_work(on, printer_factory, archive_factory, printers, job=False)
        downtime_waits.note_unseen_end(printer.id, archive.id, T0 - timedelta(hours=3))
        await downtime_triggers.plate_pass()
        assert await _waits(on) == []

        on.add(PrintQueueItem(queue_id=printer.id, status="pending", position=1))
        await on.commit()
        clock["now"] = T0 + timedelta(minutes=15)
        await downtime_triggers.plate_pass()

        [wait] = await _waits(on)
        assert (wait.started_at, wait.start_approximate) == (T0 + timedelta(minutes=15), False)

    @pytest.mark.asyncio
    async def test_another_prints_end_is_not_this_plates(
        self, on, clock, farm, printers, printer_factory, archive_factory
    ):
        printer, archive, _ = await _printer_with_work(on, printer_factory, archive_factory, printers)
        other = await archive_factory(printer.id, print_name="Hinge", filename="hinge.gcode.3mf")
        downtime_waits.note_unseen_end(printer.id, other.id, T0 - timedelta(hours=1))

        await downtime_triggers.plate_pass()

        [wait] = await _waits(on)
        assert (wait.archive_id, wait.started_at, wait.start_approximate) == (archive.id, T0, False)

    @pytest.mark.asyncio
    async def test_an_end_after_the_first_observation_is_not_moved_back(
        self, on, clock, farm, printers, printer_factory, archive_factory
    ):
        """The reconcile's end is capped at its own moment; a later one would be no end BamDude missed."""
        printer, archive, _ = await _printer_with_work(on, printer_factory, archive_factory, printers)
        downtime_waits.note_unseen_end(printer.id, archive.id, T0 + timedelta(minutes=1))

        await downtime_triggers.plate_pass()

        [wait] = await _waits(on)
        assert (wait.started_at, wait.start_approximate) == (T0, False)


class TestTheFarmHold:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("state", ["IDLE", "FINISH", "FAILED"])
    async def test_a_printer_with_work_it_could_take_stands_for_the_hold(
        self, on, clock, farm, printers, printer_factory, archive_factory, state
    ):
        printer, _, _ = await _printer_with_work(
            on, printer_factory, archive_factory, printers, state=state, gate=False
        )

        await downtime_triggers.plate_pass()

        [wait] = await _waits(on)
        assert (wait.printer_id, wait.reason, wait.started_at, wait.ended_at) == (printer.id, FARM_HOLD, T0, None)

    @pytest.mark.asyncio
    async def test_a_gate_the_printer_does_not_wait_for_is_the_hold(
        self, on, clock, farm, printers, printer_factory, archive_factory
    ):
        """No plate to clear by the printer's own setting (an auto-eject order armed the gate)."""
        await _printer_with_work(on, printer_factory, archive_factory, printers, require_plate_clear=False)

        await downtime_triggers.plate_pass()

        [wait] = await _waits(on)
        assert wait.reason == FARM_HOLD

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "kwargs",
        [
            {"job": False},
            {"manual_start": True},
            {"scheduled_time": T0 + timedelta(hours=3)},
            {"queue_paused": True},
            {"state": "RUNNING"},
            {"state": "PAUSE"},
            {"state": None},
        ],
        ids=["no-job", "manual-start", "scheduled-later", "queue-paused", "printing", "paused", "offline"],
    )
    async def test_no_hold_wait_without_work_the_printer_could_take(
        self, on, clock, farm, printers, printer_factory, archive_factory, kwargs
    ):
        await _printer_with_work(on, printer_factory, archive_factory, printers, gate=False, **kwargs)

        await downtime_triggers.plate_pass()

        assert await _waits(on) == []

    @pytest.mark.asyncio
    async def test_a_released_farm_closes_its_hold_waits_at_once(
        self, on, clock, farm, printers, printer_factory, archive_factory
    ):
        await _printer_with_work(on, printer_factory, archive_factory, printers, gate=False)
        await downtime_triggers.plate_pass()

        farm["held"] = False
        clock["now"] = T0 + timedelta(minutes=39)
        await downtime_triggers.farm_released()

        [wait] = await _waits(on)
        assert (wait.reason, wait.ended_at, wait.end_approximate) == (FARM_HOLD, T0 + timedelta(minutes=39), False)

    @pytest.mark.asyncio
    async def test_a_pass_after_the_hold_closes_what_the_release_left(
        self, on, clock, farm, printers, printer_factory, archive_factory
    ):
        await _printer_with_work(on, printer_factory, archive_factory, printers, gate=False)
        await downtime_triggers.plate_pass()

        farm["held"] = False
        clock["now"] = T0 + timedelta(minutes=40)
        await downtime_triggers.plate_pass()

        [wait] = await _waits(on)
        assert wait.ended_at == T0 + timedelta(minutes=40)

    @pytest.mark.asyncio
    async def test_the_work_leaving_closes_the_hold_wait(
        self, on, clock, farm, printers, printer_factory, archive_factory
    ):
        _, _, item = await _printer_with_work(on, printer_factory, archive_factory, printers, gate=False)
        await downtime_triggers.plate_pass()

        await on.delete(item)
        await on.commit()
        clock["now"] = T0 + timedelta(minutes=12)
        await downtime_triggers.plate_pass()

        [wait] = await _waits(on)
        assert wait.ended_at == T0 + timedelta(minutes=12)

    @pytest.mark.asyncio
    async def test_a_pause_wait_keeps_the_printer(self, on, clock, farm, printers, printer_factory, archive_factory):
        """One open wait per printer: a pause the printer stood in before the hold's pass keeps it."""
        printer, _, _ = await _printer_with_work(on, printer_factory, archive_factory, printers, gate=False)
        await downtime_waits.open_wait(on, printer.id, reason="filament_runout", at=T0 - timedelta(minutes=1))
        await on.commit()

        await downtime_triggers.plate_pass()

        [wait] = await _waits(on)
        assert wait.reason == "filament_runout"

    @pytest.mark.asyncio
    async def test_switched_off_opens_none(self, db_session, clock, farm, printers, printer_factory, archive_factory):
        db_session.add(Settings(key="extended_maintenance_enabled", value="false"))
        await db_session.commit()
        await _printer_with_work(db_session, printer_factory, archive_factory, printers, gate=False)

        await downtime_triggers.plate_pass()

        assert await _waits(db_session) == []


class TestTheReconcileNotesTheEnd:
    """``print_reconciliation._reconcile_complete_archive`` notes the end it gave a print it closed unseen."""

    async def _close(self, db, printer_factory, archive_factory, monkeypatch, *, status, print_time, armed):
        from datetime import timezone

        from backend.app.services import print_reconciliation, usage_tracker

        printer = await printer_factory()
        queue = PrinterQueue(id=printer.id, printer_id=printer.id, status="printing")
        db.add(queue)
        await db.commit()
        started = datetime.now(timezone.utc) - timedelta(hours=12)
        archive = await archive_factory(
            printer_id=printer.id,
            queue_id=queue.id,
            status="printing",
            subtask_id="100",
            file_path="",
            started_at=started,
            print_time_seconds=print_time,
        )
        item = PrintQueueItem(queue_id=queue.id, archive_id=archive.id, status="printing", started_at=started)
        db.add(item)
        await db.flush()
        queue.current_item_id = item.id
        await db.commit()
        monkeypatch.setattr(usage_tracker, "on_print_complete", AsyncMock())
        monkeypatch.setattr("backend.app.services.library_usage.increment", AsyncMock())
        monkeypatch.setattr(printer_manager, "arm_awaiting_plate_clear", AsyncMock(return_value=armed))
        closed = await print_reconciliation._reconcile_complete_archive(db, archive, status=status, uncertain=False)
        assert closed == archive.id
        return printer, archive, started

    @pytest.mark.asyncio
    async def test_a_completed_print_with_an_estimate_notes_its_end(
        self, db_session, printer_factory, archive_factory, monkeypatch
    ):
        printer, archive, started = await self._close(
            db_session, printer_factory, archive_factory, monkeypatch, status="completed", print_time=38135, armed="t"
        )

        ended = (started + timedelta(seconds=38135)).replace(tzinfo=None)
        assert downtime_waits.take_unseen_ends() == {printer.id: (archive.id, ended)}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("status", "print_time", "armed"),
        [("failed", 38135, "t"), ("completed", None, "t"), ("completed", 38135, None)],
        ids=["failed-ends-unknown", "no-estimate", "gate-not-armed"],
    )
    async def test_no_note_without_a_known_end_and_an_armed_gate(
        self, db_session, printer_factory, archive_factory, monkeypatch, status, print_time, armed
    ):
        await self._close(
            db_session, printer_factory, archive_factory, monkeypatch, status=status, print_time=print_time, armed=armed
        )

        assert downtime_waits.take_unseen_ends() == {}
