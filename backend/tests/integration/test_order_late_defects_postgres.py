"""A defect found after the parts were received or given to stock, on PostgreSQL: the same cases, and two people
at once."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest
from sqlalchemy import event, select, update

from backend.app.core.database import _strip_tz_from_params
from backend.app.models.archive import PrintArchive
from backend.app.models.archive_part import PrintArchivePart
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer_queue import PrinterQueue
from backend.app.services import print_pieces
from backend.tests.integration.test_order_late_defects import *  # noqa: F401,F403
from backend.tests.integration.test_order_late_defects import Shop, _taken, shop  # noqa: F401
from backend.tests.integration.test_order_left_over_postgres import _together
from backend.tests.integration.test_plate_answers_defects import _finished_printer
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]


@pytest.fixture(autouse=True)
def _dates_as_production_sends_them(test_engine):  # noqa: F811
    """The trash stamps a date with a zone; the application's own engine takes the zone off."""
    event.listen(test_engine.sync_engine, "before_cursor_execute", _strip_tz_from_params, retval=True)


async def _on_the_plate(shop: Shop, printer_id: int, quantity: int, line_id: int) -> int:  # noqa: F811
    """A finished print of the order that still waits for the plate to be cleared."""
    archive_id = await shop.printed(quantity, line_id)
    ended = datetime.now(timezone.utc)
    await shop.db.execute(
        update(PrintArchive).where(PrintArchive.id == archive_id).values(printer_id=printer_id, completed_at=ended)
    )
    shop.db.add(PrinterQueue(id=printer_id, printer_id=printer_id, status="idle"))
    await shop.db.flush()
    shop.db.add(
        PrintQueueItem(
            queue_id=printer_id,
            archive_id=archive_id,
            library_file_id=shop.file_id,
            status="completed",
            completed_at=ended,
        )
    )
    await shop.db.commit()
    return archive_id


@pytest.mark.parametrize("answer", ["clear-plate", "repeat-print"])
async def test_a_plate_is_answered_while_its_print_is_received(
    shop: Shop,  # noqa: F811
    printer_factory,
    monkeypatch,
    answer: str,
):
    """The answer waits for the receipt, or it would say that nothing of the bad parts had been used."""
    printer_id = (await printer_factory()).id
    line = await shop.line(3)
    archive_id = await _on_the_plate(shop, printer_id, 3, line)
    row_id = await shop.db.scalar(select(PrintArchivePart.id))
    body = {"expected_archive_id": archive_id, "defects": {"parts": [{"id": row_id, "defective": 3}]}}
    told: list[int] = []

    async def answered():
        response = await shop.client.post(f"/api/v1/printers/{printer_id}/{answer}", json=body)
        told.append(response.json().get("defects_already_used"))
        return response

    received = {"lines": [{"line_id": line, "receive": 3}]}
    with _finished_printer():
        statuses = await _together(
            monkeypatch,
            print_pieces,
            "write_taken",
            lambda: shop.client.post(f"{shop.url}/fulfilment", json=received),
            answered,
        )
    assert statuses == [200, 200]
    assert told == [3]


@pytest.mark.parametrize("door", ["editor", "remove", "trash", "another order"])
async def test_a_print_leaves_while_somebody_holds_another(shop: Shop, test_engine, door: str):  # noqa: F811
    """It holds its own row by then: whoever holds the other one may wait for it, so it does not wait."""
    line = await shop.line(20)
    stays, gone = await shop.printed(8, line), await shop.printed(8, line)
    earlier = update(PrintArchive).where(PrintArchive.id == gone).values(completed_at=datetime(2026, 1, 1))
    await shop.db.execute(earlier)
    await shop.db.commit()
    await shop.fulfil(line, receive=8)
    assert await _taken(shop) == [0, 8]
    async with test_engine.connect() as somebody:
        await somebody.execute(select(PrintArchive.id).where(PrintArchive.id == stays).with_for_update())
        refused = await asyncio.wait_for(shop.leave(door, gone), 20)
    assert refused.status_code == 409
    assert await _taken(shop) == [0, 8]
    assert (await shop.leave(door, gone)).status_code == 200
    assert await _taken(shop) == [8, 0]


async def test_who_only_names_a_print_does_not_hold_it(shop: Shop, test_engine):  # noqa: F811
    """A row that refers to it – a spool's usage, a pause, a video – is being written at that moment."""
    line = await shop.line(20)
    gone, stays = await shop.printed(8, line), await shop.printed(8, line)
    await shop.fulfil(line, receive=8)
    async with test_engine.connect() as somebody:
        named = select(PrintArchive.id).where(PrintArchive.id == stays)
        await somebody.execute(named.with_for_update(read=True, key_share=True))
        left = await asyncio.wait_for(shop.leave("remove", gone), 20)
    assert (left.status_code, await _taken(shop)) == (200, [0, 8])
