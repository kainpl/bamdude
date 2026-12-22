"""The queue pass under a staggered start with loads: who asks, who holds room, whose number goes."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer import Printer
from backend.app.models.printer_queue import PrinterQueue
from backend.app.models.settings import Settings
from backend.app.services import print_scheduler as print_pass
from backend.app.services.filament_routing import RoutingDeferred
from backend.tests.integration.queue_test_database import test_engine  # noqa: F401
from backend.tests.integration.test_auto_queue_scheduler import (
    _finished_status,
    _idle_status,
    _make_printer_with_queue,
    _patch_printer_manager,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

LOADS = {"H2D": 4}


class Farm:
    """Printers whose queue pass is real, and whose start only takes its stagger place, as the real one does."""

    def __init__(self, db, scheduler, printer_factory, monkeypatch) -> None:
        self.db, self.scheduler, self.factory, self.monkeypatch = db, scheduler, printer_factory, monkeypatch
        self.printers: list[int] = []
        self.no_filament: set[int] = set()
        self.awaiting_plate: set[int] = set()
        self.refused: set[int] = set()
        self.started: list[int] = []

        async def start(_db, item, **_):
            if item.queue_id in self.refused:
                return False
            scheduler.stagger.prepare(item.queue_id, f"attempt-{item.id}", 300)
            self.started.append(item.queue_id)
            return True

        async def preflight(_db, item, _printer_id, *, cache=None, prefer_lowest=None):
            if item.id in self.no_filament:
                raise RoutingDeferred("material_mismatch")
            return SimpleNamespace(plan=SimpleNamespace(mapping=[1]))

        monkeypatch.setattr(scheduler, "_start_print", start)
        monkeypatch.setattr(print_pass, "preflight_item", preflight)

    async def limit(self, cap: int, loads: dict[str, int] | None = None, **settings: str) -> None:
        values = {
            "stagger_enabled": "true",
            "stagger_concurrent": str(cap),
            "stagger_model_loads": json.dumps(LOADS if loads is None else loads),
            **settings,
        }
        self.db.add_all([Settings(key=key, value=value) for key, value in values.items()])
        await self.db.commit()

    async def printer(self, model: str = "A1 Mini", jobs: int = 1) -> int:
        printer, _ = await _make_printer_with_queue(self.db, self.factory, model=model)
        self.printers.append(printer.id)
        for position in range(1, jobs + 1):
            await self.job(printer.id, position)
        return printer.id

    async def job(self, printer_id: int, position: int = 1, **fields) -> int:
        item = PrintQueueItem(queue_id=printer_id, position=position, **fields)
        self.db.add(item)
        await self.db.commit()
        return item.id

    async def run(self) -> list[int]:
        """One pass; the printers it started, in order."""
        self.started = []
        shown = {
            pid: _finished_status(["PLA"]) if pid in self.awaiting_plate else _idle_status(["PLA"])
            for pid in self.printers
        }
        for slot in self.scheduler.stagger.slots:  # it prints; its row stands for the next job
            shown[slot.printer_id].state = "RUNNING"
        elig, sched = _patch_printer_manager(set(self.printers), shown, self.awaiting_plate)
        with elig, sched:
            await self.scheduler.check_queue()
        return self.started

    def cool(self, printer_id: int) -> None:
        """Its bed is warm and its interval over."""
        gate = self.scheduler.stagger
        gate.slots = [s for s in gate.slots if s.printer_id != printer_id]

    @property
    def waiting(self) -> set[int]:
        return {printer_id for _door, printer_id in self.scheduler.stagger.numbers}

    async def reason(self, item_or_printer: int, *, item: bool = False) -> str | None:
        column = PrintQueueItem.id if item else PrintQueueItem.queue_id
        return await self.db.scalar(
            select(PrintQueueItem.waiting_reason).where(column == item_or_printer).order_by(PrintQueueItem.id).limit(1)
        )


@pytest.fixture
def farm(db_session, test_engine, printer_factory, monkeypatch):  # noqa: F811
    monkeypatch.setattr(print_pass, "async_session", async_sessionmaker(test_engine, expire_on_commit=False))
    monkeypatch.setattr(print_pass.ws_manager, "send_stagger_changed", AsyncMock())
    scheduler = print_pass.PrintScheduler()
    monkeypatch.setattr(scheduler, "_check_auto_drying", AsyncMock())
    return Farm(db_session, scheduler, printer_factory, monkeypatch)


async def test_a_heavy_printer_starts_under_a_stream_of_light_ones(farm):
    """Cap 6; the light printers' work never ends and stands before the heavy printer in every pass."""
    await farm.limit(6)
    light = [await farm.printer() for _ in range(8)]
    heavy = await farm.printer("H2D")

    heating = await farm.run()
    assert heating == light[:6]
    for _ in range(8):
        farm.cool(heating.pop(0))  # one bed at a time gets warm, and that printer has its next job waiting
        now = await farm.run()
        if heavy in now:
            break
        heating += now
    else:
        pytest.fail("the heavy printer starved")


async def test_with_loads_of_one_as_many_heat_at_once_as_before(farm):
    await farm.limit(3, {})
    printers = [await farm.printer() for _ in range(7)]
    assert await farm.run() == printers[:3]
    assert await farm.run() == []
    farm.cool(printers[0])
    farm.cool(printers[1])
    # The first two printers have work again, but the others have waited longer.
    assert await farm.run() == printers[3:5]


async def test_a_job_without_filament_takes_no_number_and_shows_its_true_reason(farm):
    await farm.limit(6)
    light = [await farm.printer() for _ in range(7)]
    heavy = await farm.printer("H2D", jobs=0)
    farm.no_filament.add(await farm.job(heavy))
    await farm.run()
    assert heavy not in farm.waiting
    assert "Staggered" not in (await farm.reason(heavy) or "Staggered")
    farm.cool(light[0])
    assert await farm.run() == [light[6]]  # nothing is kept for a printer that cannot start


@pytest.mark.parametrize("first", ["filament-passed-over", "manual-start"])
async def test_a_number_survives_a_neighbouring_row(farm, first):
    await farm.limit(1, {}, queue_loaded_filament_first="true")
    busy = await farm.printer()
    waits = await farm.printer(jobs=0)
    head = await farm.job(waits, 1, manual_start=first == "manual-start")
    if first == "filament-passed-over":
        farm.no_filament.add(head)
    behind = await farm.job(waits, 2)
    assert await farm.run() == [busy]
    number = dict(farm.scheduler.stagger.numbers)
    assert set(number) == {("queue", waits)}
    await farm.run()
    assert farm.scheduler.stagger.numbers == number
    assert await farm.reason(behind, item=True) == "Staggered start: waiting for room"


async def test_an_empty_queue_drops_every_number(farm, db_session):
    await farm.limit(4)
    light = await farm.printer()
    heavy = await farm.printer("H2D")
    await farm.run()
    assert farm.waiting == {heavy}
    await db_session.execute(delete(PrintQueueItem))
    await db_session.commit()
    await farm.run()
    assert farm.waiting == set()
    farm.cool(light)
    resolver = await farm.scheduler._load_stagger_resolver(db_session)
    assert not farm.scheduler.stagger.peek(heavy, resolver, 4)


async def test_switching_the_staggered_start_off_drops_every_number(farm, db_session):
    await farm.limit(1, {})
    first, second = await farm.printer(), await farm.printer()
    assert await farm.run() == [first]
    assert farm.waiting == {second}
    await db_session.execute(update(Settings).where(Settings.key == "stagger_enabled").values(value="false"))
    await db_session.commit()
    assert second in await farm.run()
    assert farm.waiting == set()


@pytest.mark.parametrize("held_by", ["pause", "plate"])
async def test_a_held_printer_gives_its_number_up_within_the_pass(farm, db_session, held_by):
    await farm.limit(1, {})
    first, second, third = [await farm.printer() for _ in range(3)]
    assert await farm.run() == [first]
    assert farm.waiting == {second, third}
    if held_by == "pause":
        await db_session.execute(update(PrinterQueue).where(PrinterQueue.id == second).values(is_paused=True))
    else:
        farm.awaiting_plate.add(second)
        await db_session.execute(update(Printer).where(Printer.id == second).values(require_plate_clear=True))
    await db_session.execute(delete(PrintQueueItem).where(PrintQueueItem.queue_id == first))
    await db_session.commit()
    farm.cool(first)
    assert await farm.run() == [third]  # the same pass, not the next one


async def test_a_start_that_was_refused_keeps_nothing(farm):
    await farm.limit(1, {})
    first, second = await farm.printer(), await farm.printer()
    farm.refused.add(first)
    assert await farm.run() == [second]
    assert first not in farm.waiting


@pytest.mark.parametrize("in_line", [False, True], ids=["manual-row-only", "queue-in-line"])
async def test_a_start_on_request_keeps_its_room_while_a_pass_runs(farm, db_session, monkeypatch, in_line):
    """The webhook was given room; until its start takes the place, a pass gives it to nobody else."""
    await farm.limit(1, {})
    asked = await farm.printer(jobs=0)
    item = await db_session.get(PrintQueueItem, await farm.job(asked, manual_start=True))
    other = await farm.printer()
    if in_line:
        farm.scheduler.stagger.numbers[("queue", asked)] = 0  # it has waited longest
    start = farm.scheduler._start_print

    async def slow_start(db, row, **kwargs):
        monkeypatch.setattr(farm.scheduler, "_start_print", start)
        assert await farm.run() == []  # the pass ends while this start still checks its printer and file
        return await start(db, row, **kwargs)

    monkeypatch.setattr(farm.scheduler, "_start_print", slow_start)
    assert await farm.scheduler.start_on_request(db_session, item) == (True, None)
    assert [s.printer_id for s in farm.scheduler.stagger.slots] == [asked]
    assert farm.waiting == {other}


async def test_two_requests_for_one_printer_do_not_drop_each_others_room(farm, db_session, monkeypatch):
    await farm.limit(1, {})
    asked = await farm.printer(jobs=0)
    item = await db_session.get(PrintQueueItem, await farm.job(asked, manual_start=True))
    other = await farm.printer()
    start = farm.scheduler._start_print

    async def refused(_db, _row, **_):
        return False

    async def slow_start(db, row, **kwargs):
        monkeypatch.setattr(farm.scheduler, "_start_print", refused)
        assert await farm.scheduler.start_on_request(db_session, item) == (False, None)
        monkeypatch.setattr(farm.scheduler, "_start_print", start)
        resolver = await farm.scheduler._load_stagger_resolver(db_session)
        assert farm.scheduler.stagger.peek(other, resolver, 1)
        return await start(db, row, **kwargs)

    monkeypatch.setattr(farm.scheduler, "_start_print", slow_start)
    assert await farm.scheduler.start_on_request(db_session, item) == (True, None)
    assert farm.waiting == set()


async def test_a_crashed_pass_keeps_the_numbers(farm, monkeypatch):
    await farm.limit(1, {})
    first, second = await farm.printer(), await farm.printer()
    assert await farm.run() == [first]
    monkeypatch.setattr(print_pass, "active_claim_printer_ids", AsyncMock(side_effect=RuntimeError("no database")))
    with pytest.raises(RuntimeError):
        await farm.run()
    assert farm.waiting == {second}


async def test_a_waiting_row_is_not_written_again_in_every_pass(farm, monkeypatch):
    await farm.limit(1, {})
    await farm.printer()
    await farm.printer()
    await farm.run()
    written = []
    real = print_pass.write_wait_reason

    async def write(db, item, code, message, **kwargs):
        if (item.waiting_reason_code, item.waiting_reason) != (code, message):
            written.append((item.id, code))
        return await real(db, item, code, message, **kwargs)

    monkeypatch.setattr(print_pass, "write_wait_reason", write)
    await farm.run()
    assert written == []
