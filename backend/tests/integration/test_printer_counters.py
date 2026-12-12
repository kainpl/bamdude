"""A printer's print and filament counters, and the maintenance tasks counted from them (N47).

Upstream Bambuddy #3086 counts in its print log; ours count when a print's filament is booked
to its archive (owner 2026-12-12), in one writer: ``services/printer_counters.py``. A completed
archive entry adds a print, every finished print its grams, and the archive's mark makes a second
end of the same print count nothing.
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

import backend.app.models.printer_location  # noqa: F401 -- resolves Printer's rel
from backend.app.models.archive import PrintArchive
from backend.app.models.maintenance import MaintenanceType, PrinterMaintenance
from backend.app.models.printer import Printer
from backend.app.models.settings import Settings
from backend.app.services import downtime_records, printer_counters
from backend.app.services.downtime_records import Trigger
from backend.app.services.maintenance_reset import NOBODY, record_reset

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

T0 = datetime(2026, 12, 1, 10, 0)
T1 = datetime(2026, 12, 1, 11, 30)


async def _printer(db, printer_id: int) -> Printer:
    return await db.scalar(select(Printer).where(Printer.id == printer_id).execution_options(populate_existing=True))


async def _archive(db, archive_id: int) -> PrintArchive:
    return await db.scalar(
        select(PrintArchive).where(PrintArchive.id == archive_id).execution_options(populate_existing=True)
    )


async def _count(db, archive) -> bool:
    counted = await printer_counters.count_finished_print(db, archive.id, printer_id=archive.printer_id)
    await db.commit()
    return counted


# ---------------------------------------------------------------- the writer


async def test_a_completed_print_adds_one_print_and_its_grams_once(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    archive = await archive_factory(printer.id, status="completed", filament_used_grams=52.5)

    assert await _count(db_session, archive) is True
    assert await _count(db_session, archive) is False  # a repeated end of the same print

    counted = await _printer(db_session, printer.id)
    assert (counted.print_count, counted.filament_grams_total) == (1, pytest.approx(52.5))
    assert (await _archive(db_session, archive.id)).printer_counted is True


@pytest.mark.parametrize("status", ["failed", "cancelled", "aborted", "stopped"])
async def test_a_print_that_did_not_complete_adds_its_grams_and_no_print(
    db_session, printer_factory, archive_factory, status
):
    printer = await printer_factory()
    archive = await archive_factory(printer.id, status=status, filament_used_grams=12.5)

    assert await _count(db_session, archive) is True

    counted = await _printer(db_session, printer.id)
    assert (counted.print_count, counted.filament_grams_total) == (0, pytest.approx(12.5))


async def test_a_calibration_print_adds_its_grams_and_no_print(db_session, printer_factory, archive_factory):
    """A calibration print is no archive entry for a person (``archive_listing``); its filament still
    went through the nozzle."""
    printer = await printer_factory()
    archive = await archive_factory(printer.id, status="completed", filament_used_grams=3.0, is_calibration=True)

    assert await _count(db_session, archive) is True

    counted = await _printer(db_session, printer.id)
    assert (counted.print_count, counted.filament_grams_total) == (0, pytest.approx(3.0))


async def test_a_print_without_grams_adds_a_print_and_no_grams(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    archive = await archive_factory(printer.id, status="completed", filament_used_grams=None)

    assert await _count(db_session, archive) is True

    counted = await _printer(db_session, printer.id)
    assert (counted.print_count, counted.filament_grams_total) == (1, 0.0)


async def test_a_print_still_running_counts_nothing(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    archive = await archive_factory(printer.id, status="printing")

    assert await _count(db_session, archive) is False

    counted = await _printer(db_session, printer.id)
    assert (counted.print_count, counted.filament_grams_total) == (0, 0.0)
    assert (await _archive(db_session, archive.id)).printer_counted is False


async def test_another_printers_archive_counts_nothing(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    other = await printer_factory()
    archive = await archive_factory(other.id, status="completed")

    assert await printer_counters.count_finished_print(db_session, archive.id, printer_id=printer.id) is False
    await db_session.commit()

    assert (await _printer(db_session, printer.id)).print_count == 0
    assert (await _archive(db_session, archive.id)).printer_counted is False


async def test_deleting_the_archive_takes_nothing_back(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    archive = await archive_factory(printer.id, status="completed", filament_used_grams=20.0)
    await _count(db_session, archive)

    await db_session.delete(await _archive(db_session, archive.id))
    await db_session.commit()

    counted = await _printer(db_session, printer.id)
    assert (counted.print_count, counted.filament_grams_total) == (1, pytest.approx(20.0))


# ---------------------------------------------------------------- the reconcile


async def _orphan(db, printer_id: int) -> PrintArchive:
    archive = PrintArchive(
        printer_id=printer_id,
        filename="job.gcode.3mf",
        print_name="Overnight_Job",
        file_path="x/job.gcode.3mf",
        file_size=1,
        status="printing",
        filament_used_grams=40.0,
        started_at=datetime.now(timezone.utc),
    )
    db.add(archive)
    await db.commit()
    await db.refresh(archive)
    return archive


async def test_a_print_the_reconcile_closes_completed_is_counted(db_session, printer_factory):
    from backend.app.services.print_reconciliation import _reconcile_complete_archive

    printer = await printer_factory()
    archive = await _orphan(db_session, printer.id)

    with patch("backend.app.services.usage_tracker.on_print_complete", new_callable=AsyncMock):
        await _reconcile_complete_archive(db_session, archive, status="completed", uncertain=False)
    await db_session.commit()

    counted = await _printer(db_session, printer.id)
    assert (counted.print_count, counted.filament_grams_total) == (1, pytest.approx(40.0))
    assert (await _archive(db_session, archive.id)).printer_counted is True


async def test_a_print_the_reconcile_closes_failed_adds_nothing(db_session, printer_factory):
    """Nobody measured it: the slicer's estimate is the whole print's filament."""
    from backend.app.services.print_reconciliation import _reconcile_complete_archive

    printer = await printer_factory()
    archive = await _orphan(db_session, printer.id)

    with patch("backend.app.services.usage_tracker.on_print_complete", new_callable=AsyncMock):
        await _reconcile_complete_archive(db_session, archive, status="failed", uncertain=True)
    await db_session.commit()

    counted = await _printer(db_session, printer.id)
    assert (counted.print_count, counted.filament_grams_total) == (0, 0.0)


@pytest.mark.parametrize("where", ["after_its_flush", "in_the_printers_update"])
async def test_a_failing_count_never_stops_the_reconcile(db_session, printer_factory, where):
    """Review r1 F1: the writer touches no ORM instance, so a count rolled back to its savepoint
    expires nothing the close reads next; the print is taken in by the missed-print sweep."""
    from backend.app.services.print_reconciliation import _reconcile_complete_archive

    printer = await printer_factory()
    archive = await _orphan(db_session, printer.id)
    printer_id, archive_id = printer.id, archive.id

    with pytest.MonkeyPatch.context() as failing:
        if where == "after_its_flush":

            def boom(*args, **kwargs):
                raise RuntimeError("counter failed")

            failing.setattr(printer_counters.logger, "info", boom)
        else:
            real_execute = db_session.execute

            async def failing_execute(statement, *args, **kwargs):
                if getattr(getattr(statement, "table", None), "name", None) == "printers":
                    raise RuntimeError("printers update failed")
                return await real_execute(statement, *args, **kwargs)

            failing.setattr(db_session, "execute", failing_execute)

        with patch("backend.app.services.usage_tracker.on_print_complete", new_callable=AsyncMock):
            outcome = await _reconcile_complete_archive(db_session, archive, status="completed", uncertain=False)
        await db_session.commit()

    assert outcome == archive_id
    closed = await _archive(db_session, archive_id)
    assert (closed.status, closed.printer_counted) == ("completed", False)
    assert closed.extra_data.get("recovered_by_startup_sweep") is True
    counted = await _printer(db_session, printer_id)
    assert (counted.print_count, counted.filament_grams_total) == (0, 0.0)

    taken = await printer_counters.count_missed_prints(printer_id, ended_before=datetime.now(timezone.utc))
    assert taken == 1
    counted = await _printer(db_session, printer_id)
    assert (counted.print_count, counted.filament_grams_total) == (1, pytest.approx(40.0))


# ---------------------------------------------------------------- a print whose end was not handled

EARLIER = datetime(2026, 12, 10, 8, 0)
STARTED = datetime(2026, 12, 12, 9, 0, tzinfo=timezone.utc)
LATER = datetime(2026, 12, 12, 10, 0)


async def test_a_completed_print_left_uncounted_is_counted_at_the_next_connect(
    db_session, printer_factory, archive_factory
):
    """Review r1 F2: the process stopped between the archive's status and the count."""
    printer = await printer_factory()
    archive = await archive_factory(printer.id, status="completed", filament_used_grams=33.0, completed_at=EARLIER)

    assert await printer_counters.count_missed_prints(printer.id, ended_before=STARTED) == 1
    assert await printer_counters.count_missed_prints(printer.id, ended_before=STARTED) == 0

    counted = await _printer(db_session, printer.id)
    assert (counted.print_count, counted.filament_grams_total) == (1, pytest.approx(33.0))
    marked = await _archive(db_session, archive.id)
    assert (marked.printer_counted, marked.printer_counted_grams) == (True, pytest.approx(33.0))


async def test_a_stop_left_uncounted_is_passed_over(db_session, printer_factory, archive_factory):
    """Nothing says whether its weight was settled: it adds nothing, and is not looked at again."""
    printer = await printer_factory()
    archive = await archive_factory(printer.id, status="failed", filament_used_grams=300.0, completed_at=EARLIER)

    assert await printer_counters.count_missed_prints(printer.id, ended_before=STARTED) == 1

    counted = await _printer(db_session, printer.id)
    assert (counted.print_count, counted.filament_grams_total) == (0, 0.0)
    marked = await _archive(db_session, archive.id)
    assert (marked.printer_counted, marked.printer_counted_grams) == (True, None)


async def test_a_print_this_process_ended_is_left_to_its_live_end(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    after = await archive_factory(printer.id, status="completed", completed_at=LATER)
    unknown = await archive_factory(printer.id, status="completed", completed_at=None)
    running = await archive_factory(printer.id, status="printing", completed_at=EARLIER)

    assert await printer_counters.count_missed_prints(printer.id, ended_before=STARTED) == 0
    for archive in (after, unknown, running):
        assert (await _archive(db_session, archive.id)).printer_counted is False


async def test_m294_marks_every_finished_archive_as_before_the_counters(
    db_session, test_engine, printer_factory, archive_factory
):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from backend.app.migrations import m294_printer_print_counters as m294

    printer = await printer_factory()
    finished = [
        await archive_factory(printer.id, status=status, completed_at=EARLIER)
        for status in ("completed", "failed", "cancelled")
    ]
    running = await archive_factory(printer.id, status="printing")

    await m294.seed(async_sessionmaker(test_engine, expire_on_commit=False))

    for archive in finished:
        marked = await _archive(db_session, archive.id)
        assert (marked.printer_counted, marked.printer_counted_grams) == (True, None)
    assert (await _archive(db_session, running.id)).printer_counted is False
    # Nothing predating the counters is counted later.
    assert await printer_counters.count_missed_prints(printer.id, ended_before=STARTED) == 0
    counted = await _printer(db_session, printer.id)
    assert (counted.print_count, counted.filament_grams_total) == (0, 0.0)


# ---------------------------------------------------------------- a counted print's weight changes


async def _counted(db, printer_id: int, grams: float) -> PrintArchive:
    archive = PrintArchive(
        printer_id=printer_id,
        filename="job.gcode.3mf",
        print_name="Job",
        file_path="",
        file_size=0,
        status="completed",
        filament_used_grams=grams,
    )
    db.add(archive)
    await db.commit()
    await printer_counters.count_finished_print(db, archive.id, printer_id=printer_id)
    await db.commit()
    return archive


async def test_a_counted_print_whose_weight_changes_moves_its_printer_by_the_difference(db_session, printer_factory):
    """Review r1 F3: counted at 0 g for want of its 3MF, the file lands with 120 g."""
    printer = await printer_factory(filament_grams_total=500.0)
    archive = await _counted(db_session, printer.id, 0.0)

    await printer_counters.follow_weight(db_session, archive.id, 120.0)
    await db_session.commit()
    counted = await _printer(db_session, printer.id)
    assert (counted.print_count, counted.filament_grams_total) == (1, pytest.approx(620.0))

    await printer_counters.follow_weight(db_session, archive.id, 100.0)  # a person corrects it
    await db_session.commit()
    assert (await _printer(db_session, printer.id)).filament_grams_total == pytest.approx(600.0)
    assert (await _archive(db_session, archive.id)).printer_counted_grams == pytest.approx(100.0)


async def test_the_total_never_goes_below_zero(db_session, printer_factory):
    printer = await printer_factory()
    archive = await _counted(db_session, printer.id, 80.0)
    printer_row = await _printer(db_session, printer.id)
    printer_row.filament_grams_total = 30.0  # older than this print's 80 g, say
    await db_session.commit()

    await printer_counters.follow_weight(db_session, archive.id, 0.0)
    await db_session.commit()

    assert (await _printer(db_session, printer.id)).filament_grams_total == 0.0


async def test_a_print_that_added_nothing_follows_nothing(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    uncounted = await archive_factory(printer.id, status="completed", filament_used_grams=10.0)
    passed = await archive_factory(printer.id, status="failed", filament_used_grams=10.0)
    await printer_counters.pass_over_print(db_session, passed.id, printer_id=printer.id)
    await db_session.commit()

    for archive in (uncounted, passed):
        await printer_counters.follow_weight(db_session, archive.id, 90.0)
    await db_session.commit()

    assert (await _printer(db_session, printer.id)).filament_grams_total == 0.0


async def test_a_person_correcting_a_counted_prints_weight_moves_the_counter(async_client, db_session, printer_factory):
    printer = await printer_factory()
    archive = await _counted(db_session, printer.id, 50.0)

    response = await async_client.patch(f"/api/v1/archives/{archive.id}", json={"filament_used_grams": 65.5})
    assert response.status_code == 200, response.text

    assert (await _printer(db_session, printer.id)).filament_grams_total == pytest.approx(65.5)


# ---------------------------------------------------------------- a Git metadata restore (review r2 F1)


def _git_entry(printer: Printer, identity: str, grams: float) -> dict:
    return {
        "id": 91,
        "filename": "history.gcode.3mf",
        "started_at": "2026-10-01T12:00:00",
        "completed_at": "2026-10-01T13:00:00",
        "status": "completed",
        "recovery_identity": identity,
        "printer_id": printer.id,
        "printer_serial": printer.serial_number,
        "filament_used_grams": grams,
    }


async def _git_restore(db, entries: list[dict]) -> None:
    from backend.app.schemas.git_backup import RestoreCategory
    from backend.app.services.git_restore import ARCHIVES_PATH, GitRestoreService

    with patch("backend.app.services.git_restore.printer_manager", Mock()):
        await GitRestoreService()._apply(
            db, {ARCHIVES_PATH: {"archives": entries}}, [RestoreCategory.ARCHIVES], True, results=None
        )
    await db.commit()


async def test_a_print_a_git_restore_brings_back_is_history(db_session, printer_factory):
    """Its end is long over: neither the restore nor a later connect's sweep counts it."""
    printer = await printer_factory()

    await _git_restore(db_session, [_git_entry(printer, str(uuid4()), 250.0)])

    restored = await db_session.scalar(
        select(PrintArchive).where(PrintArchive.printer_id == printer.id).execution_options(populate_existing=True)
    )
    assert (restored.status, restored.filament_used_grams) == ("completed", 250.0)
    assert restored.printer_counted is True
    assert restored.printer_counted_grams is None
    taken = await printer_counters.count_missed_prints(printer.id, ended_before=datetime.now(timezone.utc))
    assert taken == 0
    counted = await _printer(db_session, printer.id)
    assert (counted.print_count, counted.filament_grams_total) == (0, 0.0)


async def test_a_git_restore_overwriting_a_counted_prints_weight_moves_the_counter(db_session, printer_factory):
    printer = await printer_factory()
    identity = str(uuid4())
    archive = PrintArchive(
        printer_id=printer.id,
        filename="history.gcode.3mf",
        print_name="History",
        file_path="",
        file_size=0,
        status="completed",
        started_at=datetime(2026, 10, 1, 12),
        completed_at=datetime(2026, 10, 1, 13),
        filament_used_grams=100.0,
        recovery_identity=identity,
    )
    db_session.add(archive)
    await db_session.commit()
    assert await _count(db_session, archive)

    await _git_restore(db_session, [_git_entry(printer, identity, 60.0)])

    assert (await _archive(db_session, archive.id)).filament_used_grams == pytest.approx(60.0)
    counted = await _printer(db_session, printer.id)
    assert (counted.print_count, counted.filament_grams_total) == (1, pytest.approx(60.0))


# ---------------------------------------------------------------- the reset


async def _task(db, printer_id: int, *, interval_type: str = "prints", interval: float = 10.0) -> PrinterMaintenance:
    kind = MaintenanceType(
        name=f"Task {interval_type}",
        is_system=False,
        default_interval_hours=interval,
        interval_type=interval_type,
        printer_models='["*"]',
    )
    db.add(kind)
    await db.commit()
    item = PrinterMaintenance(printer_id=printer_id, maintenance_type_id=kind.id)
    db.add(item)
    await db.commit()
    return await db.scalar(
        select(PrinterMaintenance)
        .where(PrinterMaintenance.id == item.id)
        .options(selectinload(PrinterMaintenance.maintenance_type))
        .execution_options(populate_existing=True)
    )


async def test_a_reset_takes_the_printers_counters_now(db_session, printer_factory):
    printer = await printer_factory(print_count=7, filament_grams_total=812.5)
    item = await _task(db_session, printer.id)

    history = await record_reset(db_session, item, performer=NOBODY)
    await db_session.commit()

    assert history.id is not None
    assert (item.last_performed_prints, item.last_performed_grams) == (7, pytest.approx(812.5))


async def test_a_reset_dated_before_the_last_never_moves_the_counters_back(db_session, printer_factory):
    printer = await printer_factory(print_count=7, filament_grams_total=800.0)
    item = await _task(db_session, printer.id)
    await record_reset(db_session, item, performer=NOBODY)
    await db_session.commit()

    await record_reset(db_session, item, performer=NOBODY, prints=2, grams=100.0, at=datetime(2020, 1, 1))
    await db_session.commit()

    assert (item.last_performed_prints, item.last_performed_grams) == (7, pytest.approx(800.0))


# ---------------------------------------------------------------- the downtime record


async def _extended_maintenance_on(db) -> None:
    db.add(Settings(key="extended_maintenance_enabled", value="true"))
    await db.commit()


async def test_a_task_done_in_a_closed_record_resets_to_the_counters_at_its_end(db_session, printer_factory):
    await _extended_maintenance_on(db_session)
    printer = await printer_factory(print_count=3, filament_grams_total=300.0)
    item = await _task(db_session, printer.id)
    record, _ = await downtime_records.open_or_attach(db_session, printer.id, Trigger(kind="offline", at=T0))
    printer.print_count, printer.filament_grams_total = 5, 450.0
    await downtime_records.close_open(db_session, printer.id, at=T1)
    printer.print_count, printer.filament_grams_total = 9, 900.0
    await db_session.commit()

    assert (record.prints_at_end, record.grams_at_end) == (5, pytest.approx(450.0))

    await downtime_records.complete_tasks(db_session, record, [item.id], performer=NOBODY)
    await db_session.commit()

    assert (item.last_performed_prints, item.last_performed_grams) == (5, pytest.approx(450.0))


async def test_a_record_closed_without_a_snapshot_resets_to_zero(db_session, printer_factory):
    """A record closed before the upgrade has no counters at its end: they stood at 0 then, and a task
    done in it forgives none of the prints since (review r1 F7)."""
    await _extended_maintenance_on(db_session)
    printer = await printer_factory(print_count=3, filament_grams_total=300.0)
    item = await _task(db_session, printer.id)
    record, _ = await downtime_records.open_or_attach(db_session, printer.id, Trigger(kind="offline", at=T0))
    await downtime_records.close_open(db_session, printer.id, at=T1)
    record.prints_at_end, record.grams_at_end = None, None
    printer.print_count, printer.filament_grams_total = 9, 900.0
    await db_session.commit()

    await downtime_records.complete_tasks(db_session, record, [item.id], performer=NOBODY)
    await db_session.commit()

    assert (item.last_performed_prints, item.last_performed_grams) == (0, 0.0)


# ---------------------------------------------------------------- the status


async def _status(async_client, printer_id: int, type_id: int) -> dict:
    response = await async_client.get(f"/api/v1/maintenance/printers/{printer_id}")
    assert response.status_code == 200, response.text
    return next(s for s in response.json()["maintenance_items"] if s["maintenance_type_id"] == type_id)


async def _custom_type(async_client, interval_type: str, interval: float) -> int:
    response = await async_client.post(
        "/api/v1/maintenance/types",
        json={
            "name": f"Every {interval:g} {interval_type}",
            "default_interval_hours": interval,
            "interval_type": interval_type,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["id"]


async def test_a_task_counted_in_prints_counts_from_its_assignment(async_client, db_session, printer_factory):
    printer = await printer_factory(print_count=5)
    type_id = await _custom_type(async_client, "prints", 10)
    response = await async_client.post(f"/api/v1/maintenance/printers/{printer.id}/assign/{type_id}")
    assert response.status_code == 200, response.text

    status = await _status(async_client, printer.id, type_id)
    assert (status["count_since_maintenance"], status["count_until_due"]) == (0, 10)
    assert (status["is_warning"], status["is_due"]) == (False, False)

    await db_session.execute(Printer.__table__.update().where(Printer.id == printer.id).values(print_count=14))
    await db_session.commit()
    status = await _status(async_client, printer.id, type_id)
    assert (status["count_since_maintenance"], status["count_until_due"]) == (9, 1)
    assert (status["is_warning"], status["is_due"]) == (True, False)  # within 10 % of the interval

    await db_session.execute(Printer.__table__.update().where(Printer.id == printer.id).values(print_count=15))
    await db_session.commit()
    status = await _status(async_client, printer.id, type_id)
    assert (status["count_until_due"], status["is_due"]) == (0, True)
    assert status["days_until_due"] is None


async def test_a_task_counted_in_grams_and_its_reset(async_client, db_session, printer_factory):
    printer = await printer_factory(filament_grams_total=200.0)
    type_id = await _custom_type(async_client, "grams", 1000)
    item = (await async_client.post(f"/api/v1/maintenance/printers/{printer.id}/assign/{type_id}")).json()

    await db_session.execute(
        Printer.__table__.update().where(Printer.id == printer.id).values(filament_grams_total=700.0)
    )
    await db_session.commit()
    status = await _status(async_client, printer.id, type_id)
    assert (status["count_since_maintenance"], status["count_until_due"]) == (
        pytest.approx(500.0),
        pytest.approx(500.0),
    )

    response = await async_client.post(f"/api/v1/maintenance/items/{item['id']}/perform", json={"notes": "nozzle"})
    assert response.status_code == 200, response.text
    assert (response.json()["count_since_maintenance"], response.json()["count_until_due"]) == (0, 1000)
    status = await _status(async_client, printer.id, type_id)
    assert (status["count_since_maintenance"], status["count_until_due"]) == (0, 1000)


async def test_a_task_counted_in_hours_has_no_count(async_client, printer_factory):
    printer = await printer_factory()
    type_id = await _custom_type(async_client, "hours", 100)
    await async_client.post(f"/api/v1/maintenance/printers/{printer.id}/assign/{type_id}")

    status = await _status(async_client, printer.id, type_id)
    assert (status["count_since_maintenance"], status["count_until_due"]) == (None, None)


async def test_a_system_task_made_on_a_read_starts_at_zero(async_client, db_session, printer_factory):
    """As its virtual default reads: the summary and the details show one number."""
    printer = await printer_factory(print_count=7, filament_grams_total=500.0)

    response = await async_client.get(f"/api/v1/maintenance/printers/{printer.id}")
    assert response.status_code == 200, response.text

    rows = (
        await db_session.execute(
            select(PrinterMaintenance.last_performed_prints, PrinterMaintenance.last_performed_grams).where(
                PrinterMaintenance.printer_id == printer.id
            )
        )
    ).all()
    assert rows and all(tuple(row) == (0, 0.0) for row in rows)


@pytest.mark.parametrize("interval_type", ["prints", "grams"])
async def test_the_interval_types_are_accepted(async_client, printer_factory, interval_type):
    printer = await printer_factory()
    type_id = await _custom_type(async_client, "hours", 100)
    item = (await async_client.post(f"/api/v1/maintenance/printers/{printer.id}/assign/{type_id}")).json()

    response = await async_client.patch(
        f"/api/v1/maintenance/items/{item['id']}", json={"custom_interval_type": interval_type}
    )
    assert response.status_code == 200, response.text
    response = await async_client.patch(f"/api/v1/maintenance/types/{type_id}", json={"interval_type": interval_type})
    assert response.status_code == 200, response.text


async def test_an_unknown_interval_type_is_refused(async_client, printer_factory):
    response = await async_client.post(
        "/api/v1/maintenance/types", json={"name": "Weekly", "default_interval_hours": 1, "interval_type": "weeks"}
    )
    assert response.status_code == 422
