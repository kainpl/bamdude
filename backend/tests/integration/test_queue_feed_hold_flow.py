"""The queue's own waits, end to end: a printer still naming its AMS slots, an AMS 3P slot nobody loaded.

``filament_routing.queue_hold`` decides them (unit tests beside it); here are the doors that ask it -- the
printer queue's preflight, the AutoQueue's choice -- and the one that does not: a person's direct print.
"""

from __future__ import annotations

import time
from contextlib import AsyncExitStack, asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import select

from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.library import LibraryFile
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer_queue import PrinterQueue
from backend.app.services.auto_queue_scheduler import AutoQueueScheduler
from backend.app.services.background_dispatch import BackgroundDispatchService, PrintDispatchJob
from backend.app.services.bambu_mqtt import BambuMQTTClient
from backend.app.services.filament_policy_write import prepare_routing
from backend.app.services.filament_preflight import preflight_item
from backend.app.services.filament_routing import RoutingDeferred
from backend.app.services.print_scheduler import PrintScheduler
from backend.app.services.printer_feed_snapshot import FEED_SETTLE_SECONDS
from backend.app.services.printer_manager import printer_manager
from backend.tests.fixtures.filament_routing_cases import write_routing_3mf
from backend.tests.unit.services.test_queue_feed_hold import BLANK, feed, frame, spool
from backend.tests.unit.test_h3c_p3c_dispatch import P3C_CALIBRATED
from backend.tests.unit.test_h3c_p3c_telemetry import P3C_FRAME

pytestmark = pytest.mark.integration


async def a_printer(db, printer_factory, monkeypatch, model, payload):
    printer = await printer_factory(model=model)
    queue = PrinterQueue(id=printer.id, printer_id=printer.id, auto_distribute_eligible=True)
    db.add(queue)
    await db.commit()
    client = BambuMQTTClient("127.0.0.1", f"SYNTHETIC{printer.id}", "00000000", model=model)
    client._client = MagicMock()
    client.state.connected = True
    client.state.state = "IDLE"
    client._process_message({"print": payload})
    monkeypatch.setitem(printer_manager._clients, printer.id, client)
    monkeypatch.setitem(printer_manager._models, printer.id, model)
    return printer, client


async def a_p3c(db, printer_factory, monkeypatch):
    printer, client = await a_printer(db, printer_factory, monkeypatch, "P3C", P3C_FRAME)
    client.state.nozzle_rack = [{"id": 16 + a, "addr_id": a, "type": "HS00", "diameter": "0.4"} for a in range(7)]
    client.state.rack_holder_info2 = P3C_CALIBRATED
    return printer, client


async def a_file(db, tmp_path, model, color="#FF0000"):
    path = write_routing_3mf(
        tmp_path / f"{model}.gcode.3mf", {1: [{"id": 1, "type": "PLA", "color": color, "used_g": "1"}]}, model=model
    )
    source = LibraryFile(filename=path.name, file_path=str(path), file_size=path.stat().st_size, file_type="gcode")
    db.add(source)
    await db.commit()
    return source


async def a_row(db, printer, source, **options):
    routing, plate = await prepare_routing(
        db, printer_id=printer.id, library_file_id=source.id, options=options, filament_scope=None
    )
    item = PrintQueueItem(
        queue_id=printer.id, library_file_id=source.id, plate_id=plate, filament_routing=routing, position=1
    )
    db.add(item)
    await db.commit()
    return item


async def test_a_queued_job_waits_while_the_ams_names_its_slots(db_session, tmp_path, printer_factory, monkeypatch):
    printer, client = await a_printer(
        db_session, printer_factory, monkeypatch, "P2S", frame(spool("PETG"), BLANK, BLANK, BLANK, bits="3")
    )
    item = await a_row(db_session, printer, await a_file(db_session, tmp_path, "N7"))

    with pytest.raises(RoutingDeferred, match="feed_state_unavailable"):
        await preflight_item(db_session, item, printer.id)

    # The slot names its filament a few seconds later.
    client._process_message({"print": frame(spool("PETG"), spool(), BLANK, BLANK, bits="3")})
    guard = await preflight_item(db_session, item, printer.id)
    assert guard.plan.mapping == [1]


async def test_a_slot_nobody_set_up_is_judged_after_a_minute(db_session, tmp_path, printer_factory, monkeypatch):
    printer, client = await a_printer(
        db_session, printer_factory, monkeypatch, "P2S", frame(spool("PETG"), BLANK, BLANK, BLANK, bits="3")
    )
    item = await a_row(db_session, printer, await a_file(db_session, tmp_path, "N7"))
    client.state.feed_telemetry.started = time.monotonic() - FEED_SETTLE_SECONDS - 1

    with pytest.raises(RoutingDeferred, match="material_mismatch"):
        await preflight_item(db_session, item, printer.id)


async def test_a_direct_print_is_judged_at_once(db_session, tmp_path, printer_factory, monkeypatch):
    printer, _client = await a_printer(
        db_session, printer_factory, monkeypatch, "P2S", frame(spool("PETG"), BLANK, BLANK, BLANK, bits="3")
    )
    item = await a_row(db_session, printer, await a_file(db_session, tmp_path, "N7"))

    with pytest.raises(RoutingDeferred, match="material_mismatch"):
        await preflight_item(db_session, item, printer.id, queued=False)


async def test_a_queued_job_waits_for_its_ams_3p_slot_and_a_direct_print_does_not(
    db_session, tmp_path, printer_factory, monkeypatch
):
    printer, client = await a_p3c(db_session, printer_factory, monkeypatch)
    source = await a_file(db_session, tmp_path, "N11", color="#FFFFFF")
    item = await a_row(db_session, printer, source, ams_mapping=[40], manual_mapping=True)

    with pytest.raises(RoutingDeferred, match="rack_slot_not_loaded") as refused:
        await preflight_item(db_session, item, printer.id)
    assert refused.value.params["rack_slots"] == "AMS-3P 4"
    assert (await preflight_item(db_session, item, printer.id, queued=False)).plan.mapping == [40]

    # What the row and the «To do» list say.
    scheduler = PrintScheduler()
    what, _stock = await scheduler._filament_wait_text(
        db_session, item, printer.id, refused.value.reason, refused.value.params, None
    )
    assert "AMS-3P 4" in what and "PrintTool: 4" in what and "{" not in what
    ((filament,),) = [scheduler._todo_draft[item.id]]
    assert (filament.type, filament.color, filament.slots) == ("PLA (GFL99)", "#FFFFFF", "AMS-3P 4")

    feed(client, 3, 40)
    assert (await preflight_item(db_session, item, printer.id)).plan.mapping == [40]


@pytest.fixture
def router(db_session, monkeypatch):
    @asynccontextmanager
    async def session():
        yield db_session

    monkeypatch.setattr("backend.app.services.auto_queue_scheduler.async_session", session)
    monkeypatch.setattr(
        "backend.app.services.notification_service.notification_service.on_queue_job_waiting", AsyncMock()
    )
    return AutoQueueScheduler()


async def test_the_autoqueue_takes_the_p3c_whose_slot_is_loaded(
    db_session, tmp_path, printer_factory, monkeypatch, router
):
    first, _first_client = await a_p3c(db_session, printer_factory, monkeypatch)
    second, second_client = await a_p3c(db_session, printer_factory, monkeypatch)
    source = await a_file(db_session, tmp_path, "N11", color="#FFFFFF")
    job = AutoQueueItem(library_file_id=source.id, plate_id=1, target_model="P3C", status="pending", position=1)
    db_session.add(job)
    await db_session.commit()

    await router.tick()
    assert (await db_session.execute(select(PrintQueueItem))).scalar_one_or_none() is None
    assert "AMS-3P" in job.waiting_reason and "PrintTool" in job.waiting_reason
    assert {hold.printer_id for hold in router.todo_holds(job)} == {first.id, second.id}

    feed(second_client, 3, 40)
    await router.tick()
    row = (await db_session.execute(select(PrintQueueItem))).scalar_one()
    assert row.queue_id == second.id


async def test_the_autoqueue_waits_for_a_printer_that_names_its_slots(
    db_session, tmp_path, printer_factory, monkeypatch, router
):
    printer, client = await a_printer(
        db_session, printer_factory, monkeypatch, "P2S", frame(spool("PETG"), BLANK, BLANK, BLANK, bits="3")
    )
    source = await a_file(db_session, tmp_path, "N7")
    job = AutoQueueItem(library_file_id=source.id, plate_id=1, target_model="P2S", status="pending", position=1)
    db_session.add(job)
    await db_session.commit()

    await router.tick()
    assert (await db_session.execute(select(PrintQueueItem))).scalar_one_or_none() is None
    assert "Waiting for current AMS" in job.waiting_reason
    assert router.todo_holds(job) == []  # nothing for a person to do yet

    client._process_message({"print": frame(spool("PETG"), spool(), BLANK, BLANK, bits="3")})
    await router.tick()
    assert (await db_session.execute(select(PrintQueueItem))).scalar_one().queue_id == printer.id


@pytest.mark.parametrize(("from_the_queue", "refused"), [(True, "rack_slot_not_loaded"), (False, None)])
async def test_the_dispatch_knows_whose_print_it_is(
    db_session, tmp_path, printer_factory, monkeypatch, from_the_queue, refused
):
    """A direct print holds a queue row like any other: only its job says a person is at the printer."""
    printer, _client = await a_p3c(db_session, printer_factory, monkeypatch)
    source = await a_file(db_session, tmp_path, "N11", color="#FFFFFF")
    item = await a_row(db_session, printer, source, ams_mapping=[40], manual_mapping=True)
    item.status = "printing"
    await db_session.commit()
    job = PrintDispatchJob(
        id=1,
        kind="print_library_file",
        source_id=source.id,
        source_name=source.filename,
        printer_id=printer.id,
        printer_name=printer.name,
        queue_item_id=item.id,
        awaited_by_scheduler=from_the_queue,
    )
    async with AsyncExitStack() as pins:
        if refused:
            with pytest.raises(RoutingDeferred, match=refused):
                await BackgroundDispatchService()._prepare_filament_routing(db_session, job, pins)
        else:
            await BackgroundDispatchService()._prepare_filament_routing(db_session, job, pins)
            assert job.options["ams_mapping"] == [40]
