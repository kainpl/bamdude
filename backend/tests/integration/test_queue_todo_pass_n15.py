"""The printer queue's pass records what a row waits for in filament, for the «To do» list (G02 N15).

The record sits beside the words the pass writes and is read only while the row still carries them.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from backend.app.services.filament_routing import RoutingDeferred
from backend.app.services.queue_todo import FilamentHold, ShortTray
from backend.tests.integration.queue_test_database import test_engine  # noqa: F401
from backend.tests.integration.test_auto_queue_scheduler import (  # noqa: F401
    _idle_status,
    _make_printer_with_queue,
    _patch_printer_manager,
    routing_item,
    scheduler,
)
from backend.tests.integration.test_queue_loaded_filament_first_pass_3587 import (  # noqa: F401
    GUARD,
    LOADED,
    SHORT,
    _pass,
    _preflight_by_row,
    _row,
    _setting,
    _two_rows,
    dispatcher,
    notices,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


async def test_a_missing_filament_is_recorded_beside_its_wait(
    db_session, printer_factory, dispatcher, monkeypatch, notices
):
    printer, head, _behind = await _two_rows(db_session, printer_factory)
    # A strict channel's colour as ``channel_colour`` gives it; the catalogue may name it, the swatch keeps the hex.
    params = {"slot": 1, "wanted": "PETG", "colour": "#0000FF", "colour_hex": "0000ff", "colour_variant": ""}
    deferral = RoutingDeferred("material_mismatch", params=params)

    await _pass(dispatcher, printer, monkeypatch, _preflight_by_row(head.id, deferral))

    row = await _row(db_session, head.id)
    assert row.waiting_reason_code == "filament_unavailable"
    (hold,) = dispatcher.todo_holds(row)
    assert hold.printer_id == printer.id
    ((filament_type, colour),) = [(f.type, f.color) for f in hold.filaments]
    assert (filament_type, colour) == ("PETG", "#0000FF")

    # The row's words change outside the pass: the record no longer stands.
    row.waiting_reason = "Something else"
    assert dispatcher.todo_holds(row) == []


async def test_a_short_spool_is_recorded_with_its_tray(db_session, printer_factory, dispatcher, monkeypatch, notices):
    printer, head, _behind = await _two_rows(db_session, printer_factory)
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
    assert (filament.type, filament.short, filament.required_grams) == ("PLA", True, 40.0)
    assert filament.short_trays == (ShortTray("A2", 12.0),)


async def test_a_refusal_no_spool_answers_records_nothing(
    db_session, printer_factory, dispatcher, monkeypatch, notices
):
    printer, head, _behind = await _two_rows(db_session, printer_factory)
    deferral = RoutingDeferred("filament_not_allowed", params={"slot": 1, "wanted": "PETG"})

    await _pass(dispatcher, printer, monkeypatch, _preflight_by_row(head.id, deferral))

    row = await _row(db_session, head.id)
    assert row.waiting_reason_code == "filament_unavailable"
    assert dispatcher.todo_holds(row) == []


async def test_an_autoqueue_tick_records_each_refusing_printer_s_filament(
    db_session, printer_factory, scheduler, routing_item, monkeypatch
):
    monkeypatch.setattr(
        "backend.app.services.notification_service.notification_service.on_queue_job_waiting", AsyncMock()
    )
    printer, _ = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI")
    item = routing_item(target_model="A1MINI", status="pending", position=1, force_color_match=True)
    db_session.add(item)
    await db_session.commit()

    # Loaded: red PLA only; the job wants its own colour.
    one, two = _patch_printer_manager({printer.id}, {printer.id: _idle_status(["PLA"], ["FF0000FF"])})
    with one, two:
        await scheduler.tick()

    assert item.status == "pending"
    (hold,) = scheduler.todo_holds(item)
    assert hold.printer_id == printer.id
    ((filament_type, colour),) = [(f.type, f.color) for f in hold.filaments]
    assert filament_type == "PLA" and colour.startswith("#") and colour != "#FF0000"

    # An edit of the job since the tick judged it: nothing until the next tick.
    item.manual_start = not item.manual_start
    assert scheduler.todo_holds(item) == []


async def test_a_row_that_leaves_the_queue_loses_its_record(
    db_session, printer_factory, dispatcher, monkeypatch, notices
):
    printer, head, _behind = await _two_rows(db_session, printer_factory)
    deferral = RoutingDeferred("material_mismatch", params={"slot": 1, "wanted": "PETG"})
    await _pass(dispatcher, printer, monkeypatch, _preflight_by_row(head.id, deferral))
    assert dispatcher.todo_holds(await _row(db_session, head.id)) == [
        FilamentHold(printer.id, dispatcher._todo_holds[head.id][2])
    ]

    row = await _row(db_session, head.id)
    row.status = "cancelled"
    await db_session.commit()
    await _pass(dispatcher, printer, monkeypatch, _preflight_by_row(head.id, deferral))

    assert head.id not in dispatcher._todo_holds
