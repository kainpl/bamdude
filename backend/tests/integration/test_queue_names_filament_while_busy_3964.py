"""«Loaded filament first»: a job names the filament it waits for while its printer still prints (upstream #3964).

The person who brings a spool can bring it before the printer is free. Only the words and the «To do» list change:
nothing starts, nothing is written to the job but its waiting reason, and other holds keep their own words.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from backend.app.models.print_queue import PrintQueueItem
from backend.app.services import print_scheduler as print_pass
from backend.app.services.filament_routing import RoutingDeferred
from backend.app.services.queue_todo import ShortTray
from backend.tests.integration.queue_test_database import test_engine  # noqa: F401
from backend.tests.integration.test_auto_queue_scheduler import _finished_status, _idle_status, _patch_printer_manager
from backend.tests.integration.test_queue_loaded_filament_first_pass_3587 import (  # noqa: F401
    GUARD,
    LOADED,
    SHORT,
    _preflight_by_row,
    _row,
    _setting,
    _two_rows,
    dispatcher,
    notices,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

NEEDS_PETG = RoutingDeferred("material_mismatch", params={"slot": 1, "wanted": "PETG", "loaded": "PLA"})


async def _printing(db, printer_factory, **rows):
    """A printer that prints a job of its queue, two jobs behind it."""
    printer, head, behind = await _two_rows(db, printer_factory, **rows)
    running = PrintQueueItem(queue_id=printer.id, position=0, status="printing")
    db.add(running)
    await db.flush()
    from backend.app.models.printer_queue import PrinterQueue

    queue = await db.get(PrinterQueue, printer.id)
    queue.status, queue.current_item_id = "printing", running.id
    await db.commit()
    return printer, head, behind


async def _pass(dispatcher, printer, monkeypatch, preflight, *, shortfalls=None, status=None, awaiting=False):  # noqa: F811
    from backend.app.services import filament_deficit

    start = AsyncMock(return_value=True)
    monkeypatch.setattr(dispatcher, "_start_print", start)
    monkeypatch.setattr(print_pass, "preflight_item", preflight)

    async def shortfalls_for(db, item, printer_id, mapping, *, cache=None):
        return shortfalls(item) if shortfalls else ([], [])

    monkeypatch.setattr(filament_deficit, "shortfalls_for", shortfalls_for)
    running = _idle_status(["PLA"])
    running.state = "RUNNING"
    elig, sched = _patch_printer_manager(
        {printer.id}, {printer.id: status or running}, awaiting_ids={printer.id} if awaiting else None
    )
    with elig, sched:
        await dispatcher.check_queue()
    start.assert_not_awaited()


async def test_the_next_job_names_its_missing_filament(
    db_session,
    printer_factory,
    dispatcher,
    monkeypatch,
    notices,  # noqa: F811
):
    printer, head, behind = await _printing(db_session, printer_factory)
    await _setting(db_session, "queue_loaded_filament_first", "true")

    await _pass(dispatcher, printer, monkeypatch, _preflight_by_row(head.id, NEEDS_PETG))

    row = await _row(db_session, head.id)
    assert row.waiting_reason_code == "filament_wait"
    assert "PETG" in row.waiting_reason and row.waiting_reason.endswith(" · priority in 48 h")
    ((filament,),) = [hold.filaments for hold in dispatcher.todo_holds(row)]
    assert filament.type == "PETG"
    # The job behind it has what it needs: it waits for the printer alone.
    assert (await _row(db_session, behind.id)).waiting_reason is None


async def test_a_short_spool_is_named_with_its_tray(
    db_session,
    printer_factory,
    dispatcher,
    monkeypatch,
    notices,  # noqa: F811
):
    printer, head, _behind = await _printing(db_session, printer_factory)
    await _setting(db_session, "queue_loaded_filament_first", "true")

    await _pass(
        dispatcher,
        printer,
        monkeypatch,
        _preflight_by_row(head.id, GUARD),
        shortfalls=lambda item: (SHORT, LOADED) if item.id == head.id else ([], []),
    )

    row = await _row(db_session, head.id)
    assert row.waiting_reason_code == "filament_short"
    ((filament,),) = [hold.filaments for hold in dispatcher.todo_holds(row)]
    assert filament.short and filament.short_trays == (ShortTray("A2", 12.0),)


async def test_print_anyway_names_no_short_spool(
    db_session,
    printer_factory,
    dispatcher,
    monkeypatch,
    notices,  # noqa: F811
):
    printer, head, _behind = await _printing(db_session, printer_factory, head_skip=True)
    await _setting(db_session, "queue_loaded_filament_first", "true")

    await _pass(
        dispatcher, printer, monkeypatch, _preflight_by_row(head.id, GUARD), shortfalls=lambda item: (SHORT, LOADED)
    )

    assert (await _row(db_session, head.id)).waiting_reason is None


async def test_off_a_busy_printer_says_nothing(
    db_session,
    printer_factory,
    dispatcher,
    monkeypatch,
    notices,  # noqa: F811
):
    printer, head, _behind = await _printing(db_session, printer_factory)
    preflight = AsyncMock(side_effect=NEEDS_PETG)

    await _pass(dispatcher, printer, monkeypatch, preflight)

    assert (await _row(db_session, head.id)).waiting_reason is None
    preflight.assert_not_awaited()


async def test_the_words_go_once_the_spool_is_there(
    db_session,
    printer_factory,
    dispatcher,
    monkeypatch,
    notices,  # noqa: F811
):
    printer, head, _behind = await _printing(db_session, printer_factory)
    await _setting(db_session, "queue_loaded_filament_first", "true")
    await _pass(dispatcher, printer, monkeypatch, _preflight_by_row(head.id, NEEDS_PETG))
    assert dispatcher._filament_passed_over == {head.id}

    await _pass(dispatcher, printer, monkeypatch, _preflight_by_row(head.id, GUARD))

    row = await _row(db_session, head.id)
    assert (row.waiting_reason_code, row.waiting_reason) == (None, None)
    # First in line again: the claim no longer leaves it out.
    assert dispatcher._filament_passed_over == set()


@pytest.mark.parametrize("reason", ["feed_state_unavailable", "printer_offline", "source_slow"])
async def test_a_question_nothing_answers_now_leaves_the_words(
    db_session,
    printer_factory,
    dispatcher,
    monkeypatch,
    notices,
    reason,  # noqa: F811
):
    printer, head, _behind = await _printing(db_session, printer_factory)
    await _setting(db_session, "queue_loaded_filament_first", "true")
    await _pass(dispatcher, printer, monkeypatch, _preflight_by_row(head.id, NEEDS_PETG))
    said = (await _row(db_session, head.id)).waiting_reason

    await _pass(dispatcher, printer, monkeypatch, _preflight_by_row(head.id, RoutingDeferred(reason)))

    row = await _row(db_session, head.id)
    assert (row.waiting_reason_code, row.waiting_reason, row.status) == ("filament_wait", said, "pending")


async def test_a_print_started_outside_the_queue_counts_as_busy_too(
    db_session,
    printer_factory,
    dispatcher,
    monkeypatch,
    notices,  # noqa: F811
):
    printer, head, _behind = await _two_rows(db_session, printer_factory)
    await _setting(db_session, "queue_loaded_filament_first", "true")
    written: list = []
    real = dispatcher._wait

    async def recorded(db, item, code, message):
        written.append((item.id, code))
        return await real(db, item, code, message)

    monkeypatch.setattr(dispatcher, "_wait", recorded)
    for _ in range(2):
        await _pass(dispatcher, printer, monkeypatch, _preflight_by_row(head.id, NEEDS_PETG))

    assert (await _row(db_session, head.id)).waiting_reason_code == "filament_wait"
    # The words are not cleared and written again in every pass.
    assert [code for item_id, code in written if item_id == head.id] == ["filament_wait", "filament_wait"]


async def test_an_uncleared_plate_keeps_its_words_and_the_list_names_both(
    db_session,
    printer_factory,
    dispatcher,
    monkeypatch,
    notices,  # noqa: F811
):
    printer, head, _behind = await _two_rows(db_session, printer_factory)
    await _setting(db_session, "queue_loaded_filament_first", "true")

    await _pass(
        dispatcher,
        printer,
        monkeypatch,
        _preflight_by_row(head.id, NEEDS_PETG),
        status=_finished_status(["PLA"]),
        awaiting=True,
    )

    row = await _row(db_session, head.id)
    assert (row.waiting_reason_code, row.waiting_reason) == ("plate_not_cleared", "Plate not cleared")
    ((filament,),) = [hold.filaments for hold in dispatcher.todo_holds(row)]
    assert filament.type == "PETG"
    # The plate holds the whole queue: no row behind it is next because of the filament.
    assert dispatcher._filament_passed_over == set()
    notices.assert_not_awaited()


async def test_the_wait_is_announced_once_across_the_running_print(
    db_session,
    printer_factory,
    dispatcher,
    monkeypatch,
    notices,  # noqa: F811
):
    printer, head, _behind = await _printing(db_session, printer_factory)
    await _setting(db_session, "queue_loaded_filament_first", "true")
    await _setting(db_session, "queue_max_wait_hours", "None")
    preflight = _preflight_by_row(head.id, NEEDS_PETG)

    await _pass(dispatcher, printer, monkeypatch, preflight)
    await _pass(dispatcher, printer, monkeypatch, preflight)

    notices.assert_awaited_once()
