"""The queue timeline's forecast: the router's future replayed on a farm that never waits.

The owner's optimistic forecast (2026-12-07): if every printer runs without a break — a plate
cleared the moment its print ends, the operator's hours ignored, a manual start pressed at
once — where and when does the work go, the auto-queue's unassigned jobs included? Drying,
preparation and the staggered start stay: they are the farm's rules, not idle time.

Nothing here decides where a job goes. The world is the rebalancer's
(``queue_rebalance._load_forecast``: the printers the router places on, every job it can see,
each with the printers that can print it, read by the shared resolver), read on the non-stop
snapshot (``farm_forecast.load_snapshot(nonstop=True)``), and the dealing is the router replayed
(``rebalance_replay.replay``: its order, SJF, its placement rank, the stagger windows). This
module only asks for the starts to be recorded and names what was not drawn. It reads, never
writes, and commands nothing.

The ``farm_forecast`` figures (the queue tile's «free at», order ETAs) deal the auto-queue
longest-first by model; this deals it as the router does. The two may differ — aligning them
is its own task (vault «Прогноз — узгодити ETA замовлення з моделлю хвоста перебалансування»).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.print_queue import PrintQueueItem
from backend.app.services.auto_queue_eligibility import busy_printer_ids
from backend.app.services.printer_occupancy import scheduled_for_later
from backend.app.services.queue_rebalance import (
    FarmView,
    _decide,
    _home_job,
    _lane,
    _load_forecast,
    _order_resources,
    _pass_context,
)
from backend.app.services.rebalance_replay import ReplayBudget, replay

#: The longest window the page shows (its 3-day range): nothing after it is replayed.
MAX_HORIZON_SECONDS = 3 * 24 * 3600


@dataclass(frozen=True)
class Bar:
    """One print on a printer's lane, in seconds from the forecast's now."""

    printer_id: int
    start: float
    print_start: float
    finish: float | None  # None: no estimate — the lane's future is unknown from ``start``
    queue_item_id: int | None = None
    auto_item_id: int | None = None
    running: bool = False
    exact: bool = True


@dataclass
class QueueTimeline:
    bars: list[Bar] = field(default_factory=list)
    #: Auto-queue jobs not drawn: id → (state, printer). ``later`` — it starts after the horizon;
    #: ``unknown`` — its start cannot be known (a lane before it has no estimate, or is held with no
    #: release); ``unplaced`` — no printer can print it now (model, colour, location, rights).
    auto_undrawn: dict[int, tuple[str, int | None]] = field(default_factory=dict)
    #: Queue rows not drawn: id → (``later`` / ``unknown`` / ``halted`` — its queue starts nothing,
    #: or its order may not use the printer — and the printer it waits on).
    rows_undrawn: dict[int, tuple[str, int]] = field(default_factory=dict)
    #: The farm was too large to replay within the pass's work budget: nothing is drawn.
    too_large: bool = False


async def _manual_start_printers(db: AsyncSession, now: datetime) -> set[int]:
    """Printers holding a due row that waits for a manual start: busy on the non-stop farm, where
    somebody presses it at once — the router would not place on them before it is done."""
    rows = (
        await db.execute(
            select(PrintQueueItem.queue_id, PrintQueueItem.scheduled_time).where(
                PrintQueueItem.status == "pending", PrintQueueItem.manual_start.is_(True)
            )
        )
    ).all()
    # ``PrinterQueue.id == printer_id`` (inv-printer-queue-id-equals-printer-id).
    return {queue_id for queue_id, scheduled in rows if not scheduled_for_later(scheduled, now)}


def _deal(farm: FarmView, horizon: float) -> QueueTimeline:
    machines = list(farm.machines.values())
    lanes = [_lane(machine) for machine in machines]
    jobs = [_home_job(item, machines, farm) for item in farm.tail]
    try:
        result = replay(
            lanes,
            jobs,
            sjf=farm.sjf,
            stagger=farm.stagger,
            operator_hours=None,
            budget=farm.budget,
            null_group_first=farm.null_group_first,
            order=farm.order,
            record=True,
            horizon=horizon,
        )
    except ReplayBudget:
        return QueueTimeline(too_large=True)

    out = QueueTimeline()
    drawn_jobs: set[int] = set()
    drawn_rows: set[int] = set()
    open_ended: set[int] = set()  # lanes whose future is unknown from some bar
    for span in result.spans:
        if span.start > horizon:
            continue
        out.bars.append(
            Bar(
                printer_id=span.printer_id,
                start=span.start,
                print_start=span.print_start,
                finish=span.finish,
                queue_item_id=span.ref,
                auto_item_id=span.job,
                running=span.started,
                exact=span.exact,
            )
        )
        if span.job is not None:
            drawn_jobs.add(span.job)
        if span.ref is not None:
            drawn_rows.add(span.ref)
        if span.finish is None:
            open_ended.add(span.printer_id)

    for job in jobs:
        if job.job_id in drawn_jobs:
            continue
        lane = result.lane_of.get(job.job_id)
        if job.job_id in result.unknown:
            state = "unknown"
        elif lane is None and not job.fits:
            state = "unplaced"
        else:
            state = "later"
        out.auto_undrawn[job.job_id] = (state, lane)

    for lane, machine in zip(lanes, machines, strict=True):
        for held in lane.held:
            if held.ref is None or held.ref in drawn_rows:
                continue
            if lane.stuck or held.blocked:
                state = "halted"
            elif lane.hold_unknown or machine.printer_id in open_ended:
                state = "unknown"
            else:
                state = "later"
            out.rows_undrawn[held.ref] = (state, machine.printer_id)
    return out


async def forecast(db: AsyncSession, now: datetime, *, horizon_seconds: float) -> QueueTimeline:
    """The non-stop farm's next ``horizon_seconds``: what starts where and when, and what is not drawn."""
    horizon = max(0.0, min(float(horizon_seconds), float(MAX_HORIZON_SECONDS)))
    busy = await busy_printer_ids(db, now) | await _manual_start_printers(db, now)
    ctx = await _pass_context(db, now, resources=await _order_resources(db), busy=busy, interlocked=None, cache=None)
    world = await _load_forecast(db, ctx, [], now, nonstop=True)
    return await _decide(_deal, world.farm, horizon)
