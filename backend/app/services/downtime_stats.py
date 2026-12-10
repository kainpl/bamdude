"""Downtime statistics — the one reader of the journal's figures («Extended maintenance», stage В).

For a period, by printer, by model or by cause, with the farm's total:

- a record counts unless it is dismissed as no downtime (``not_downtime``); it is planned when its
  cause is ``planned``, otherwise unplanned — a record without a cause is unplanned;
- records of one printer that overlap are one stretch, never counted twice (a backdated record
  beside the one the triggers opened): downtime is the time inside the period that any record of
  the printer covers, an open one up to now, and the planned part of it — what a planned record
  covers — is shown apart;
- a failure is a stretch of overlapping unplanned records of one printer that starts inside the
  period (records that start together are one stretch, a zero-length one too); MTTR is the mean
  full duration of the failures whose records are all closed;
- each row merges only its own records (by cause, two causes of one stretch each count it), and
  the total merges all records of each printer; by model, a deleted printer's records are a row of
  their own («Deleted printers»), apart from the live printers of no model;
- print hours are the Stats page's: ``statistics.aggregate``'s own filters and seconds, never a
  formula of this module's — for a scoped caller without the prints of no printer, as their
  failures are without a deleted printer's records;
- MTBF is print hours over failures — unknown (``None``) with no failures or no printing, never 0
  and never infinite; a cause has no print hours of its own, so its MTBF takes the total's;
- repair cost is ``spare_parts_stock.repair_costs`` of the acts dated in the period: it follows
  its act's printer, or its act's record and that record's cause; an act of no printer or no
  record adds to the total only.

The printer scope narrows the records (``where_strict``: a deleted printer's records only without
a scope), the prints (``base_filters``) and the acts (``act_scope_clause``). The total is the
server's own, never a sum of shown rows.
"""

from __future__ import annotations

from collections.abc import Hashable
from dataclasses import dataclass, field
from datetime import date, datetime, timezone, tzinfo
from typing import Literal

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core import printer_scope
from backend.app.core.timezones import day_bounds
from backend.app.i18n import t
from backend.app.models.archive import PrintArchive
from backend.app.models.downtime import DowntimeCause, DowntimeRecord
from backend.app.models.printer import Printer
from backend.app.services import spare_parts_stock
from backend.app.services.downtime_records import cause_label
from backend.app.services.statistics import aggregate
from backend.app.utils.printer_models import normalize_model_name

Grouping = Literal["printer", "model", "cause"]


@dataclass
class StatsRow:
    """One row of the statistics, or the farm's total. Hours are rounded to two decimals."""

    key: int | str | None
    label: str
    failures: int
    downtime_hours: float
    planned_hours: float
    mttr_hours: float | None
    print_hours: float | None
    mtbf_hours: float | None
    repair_cost: float | None


@dataclass
class _Tally:
    label: str = ""
    failures: int = 0
    downtime: float = 0.0
    planned: float = 0.0
    repairs: list[float] = field(default_factory=list)
    print_seconds: float = 0.0
    #: the print time is unknown — a deleted printer's records, or a cause
    print_unknown: bool = False
    cost: float = 0.0


def _naive(at: datetime) -> datetime:
    return at.astimezone(timezone.utc).replace(tzinfo=None) if at.tzinfo else at


def _hours(seconds: float) -> float:
    return round(seconds / 3600, 2) + 0.0


def _union_seconds(spans: list[tuple[datetime, datetime]]) -> float:
    """The time the spans cover together — an overlap counted once."""
    covered = 0.0
    reach: datetime | None = None
    for lo, hi in sorted(spans):
        if reach is not None and lo < reach:
            if hi > reach:
                covered += (hi - reach).total_seconds()
                reach = hi
            continue
        covered += (hi - lo).total_seconds()
        reach = hi
    return covered


def _failure_stretches(spans: list[tuple[datetime, datetime, bool]]) -> list[tuple[datetime, datetime, bool]]:
    """Overlapping unplanned records of one printer merged: ``(start, end, every record closed)``."""
    stretches: list[list] = []
    for began, finished, closed in sorted(spans, key=lambda span: (span[0], span[1])):
        if stretches and (began < stretches[-1][1] or began == stretches[-1][0]):
            last = stretches[-1]
            last[1] = max(last[1], finished)
            last[2] = last[2] and closed
        else:
            stretches.append([began, finished, closed])
    return [(began, finished, closed) for began, finished, closed in stretches]


def _row(key, tally: _Tally, *, with_cost: bool, print_seconds: float | None = None) -> StatsRow:
    seconds = None if tally.print_unknown else tally.print_seconds
    if print_seconds is not None:
        seconds = print_seconds
    mtbf = _hours(seconds / tally.failures) if tally.failures and seconds else None
    return StatsRow(
        key=key,
        label=tally.label,
        failures=tally.failures,
        downtime_hours=_hours(tally.downtime),
        planned_hours=_hours(tally.planned),
        mttr_hours=_hours(sum(tally.repairs) / len(tally.repairs)) if tally.repairs else None,
        print_hours=None if tally.print_unknown else _hours(tally.print_seconds),
        mtbf_hours=mtbf,
        repair_cost=round(tally.cost, 2) + 0.0 if with_cost else None,
    )


async def collect(
    db: AsyncSession,
    *,
    by: Grouping,
    tz: tzinfo,
    date_from: date | None,
    date_to: date | None,
    scope: printer_scope.Scope,
    with_cost: bool,
    lang: str,
) -> dict:
    """``{"rows": [StatsRow…], "total": StatsRow}`` for the period ``date_from``..``date_to`` (local
    dates in ``tz``; empty = all time, until now) — rows by downtime, longest first, then label."""
    if by not in ("printer", "model", "cause"):
        raise ValueError(f"Unknown grouping: {by}")
    start = _naive(day_bounds(date_from, tz)[0]) if date_from else None
    end = _naive(day_bounds(date_to, tz)[1]) if date_to else None
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    upper = min(end, now) if end is not None else now

    # The records that overlap the period.
    conditions = [DowntimeRecord.not_downtime.is_(False), DowntimeRecord.started_at < upper]
    if start is not None:
        conditions.append(or_(DowntimeRecord.ended_at.is_(None), DowntimeRecord.ended_at > start))
    strict = printer_scope.where_strict(scope, DowntimeRecord.printer_id)
    if strict is not None:
        conditions.append(strict)
    records = list((await db.execute(select(DowntimeRecord).where(*conditions))).scalars().all())
    causes = {cause.id: cause for cause in (await db.execute(select(DowntimeCause))).scalars().all()}

    # The print time, as the Stats page counts it.
    filters = aggregate.base_filters(tz, date_from, date_to, None, scope)
    printed = dict(
        (
            await db.execute(
                select(PrintArchive.printer_id, func.sum(aggregate.SECONDS))
                .where(*filters)
                .group_by(PrintArchive.printer_id)
            )
        ).all()
    )
    if strict is not None:
        printed.pop(None, None)  # no deleted printer's failures for this caller, so none of its prints
    total_print = float(sum(value or 0 for value in printed.values()))

    costs = await spare_parts_stock.repair_costs(db, since=start, until=end, scope=scope) if with_cost else []
    printer_ids = {r.printer_id for r in records} | {p for p in printed if p is not None}
    printer_ids |= {c.printer_id for c in costs}
    printer_ids.discard(None)
    printers = {
        printer.id: printer
        for printer in (
            (await db.execute(select(Printer).where(Printer.id.in_(sorted(printer_ids))))).scalars().all()
            if printer_ids
            else []
        )
    }

    def model_key(printer: Printer | None) -> str | None:
        if printer is None or not printer.model:
            return None
        return normalize_model_name(printer.model) or printer.model

    tallies: dict[Hashable, _Tally] = {}
    total = _Tally(label=t(lang, "downtime_stats", "total"))

    def tally_for(key: Hashable, label: str) -> _Tally:
        if key not in tallies:
            tallies[key] = _Tally(label=label, print_unknown=by == "cause")
        return tallies[key]

    def record_tally(record: DowntimeRecord) -> _Tally:
        printer = printers.get(record.printer_id) if record.printer_id is not None else None
        if by == "printer":
            if printer is None:
                found = tally_for(("deleted", record.printer_name), record.printer_name)
                found.print_unknown = True
                return found
            return tally_for(printer.id, printer.name)
        if by == "model":
            if printer is None:
                found = tally_for(("deleted",), t(lang, "downtime_stats", "deleted_printers"))
                found.print_unknown = True
                return found
            key = model_key(printer)
            return tally_for(key, key if key is not None else t(lang, "downtime_stats", "unknown_model"))
        cause = causes.get(record.cause_id) if record.cause_id is not None else None
        if cause is None:
            return tally_for(None, t(lang, "downtime_stats", "no_cause"))
        return tally_for(cause.id, cause_label(cause, lang))

    def add_records(target: _Tally, group: list[DowntimeRecord]) -> None:
        """One printer's records into ``target``: an overlap is one stretch, never counted twice."""
        inside: list[tuple[datetime, datetime]] = []
        planned_inside: list[tuple[datetime, datetime]] = []
        unplanned: list[tuple[datetime, datetime, bool]] = []
        for record in group:
            began = record.started_at
            finished = record.ended_at if record.ended_at is not None else now
            cause = causes.get(record.cause_id) if record.cause_id is not None else None
            planned = cause is not None and cause.planned
            lo, hi = max(began, start or began), min(finished, upper)
            if hi > lo:
                inside.append((lo, hi))
                if planned:
                    planned_inside.append((lo, hi))
            if not planned:
                unplanned.append((began, finished, record.ended_at is not None))
        target.downtime += _union_seconds(inside)
        target.planned += _union_seconds(planned_inside)
        for began, finished, closed in _failure_stretches(unplanned):
            if (start is None or began >= start) and (end is None or began < end):
                target.failures += 1
                if closed:
                    target.repairs.append(max(0.0, (finished - began).total_seconds()))

    # A printer is its number, a deleted one its name: the records an overlap is looked for in.
    by_row: dict[tuple[int, Hashable], tuple[_Tally, list[DowntimeRecord]]] = {}
    by_printer: dict[Hashable, list[DowntimeRecord]] = {}
    for record in records:
        tally = record_tally(record)
        printer_key: Hashable = record.printer_id if record.printer_id is not None else ("deleted", record.printer_name)
        by_row.setdefault((id(tally), printer_key), (tally, []))[1].append(record)
        by_printer.setdefault(printer_key, []).append(record)
    for tally, group in by_row.values():
        add_records(tally, group)
    for group in by_printer.values():
        add_records(total, group)

    # The print time of the printers' own rows and their models' (a cause has none of its own).
    if by != "cause":
        for printer_id, seconds in printed.items():
            printer = printers.get(printer_id) if printer_id is not None else None
            if printer is None:
                continue
            if by == "printer":
                target = tally_for(printer.id, printer.name)
            else:
                key = model_key(printer)
                target = tally_for(key, key if key is not None else t(lang, "downtime_stats", "unknown_model"))
            target.print_seconds += float(seconds or 0)

    # Repair cost: by the act's printer, or by the act's record and its cause.
    if costs:
        record_causes: dict[int, int | None] = {}
        if by == "cause":
            ids = sorted({c.downtime_record_id for c in costs if c.downtime_record_id is not None})
            if ids:
                record_causes = dict(
                    (
                        await db.execute(
                            select(DowntimeRecord.id, DowntimeRecord.cause_id).where(DowntimeRecord.id.in_(ids))
                        )
                    ).all()
                )
        for cost in costs:
            total.cost += cost.amount
            if by == "cause":
                if cost.downtime_record_id is None or cost.downtime_record_id not in record_causes:
                    continue
                cause = causes.get(record_causes[cost.downtime_record_id])
                if cause is None:
                    target = tally_for(None, t(lang, "downtime_stats", "no_cause"))
                else:
                    target = tally_for(cause.id, cause_label(cause, lang))
            else:
                printer = printers.get(cost.printer_id) if cost.printer_id is not None else None
                if printer is None:
                    continue
                if by == "printer":
                    target = tally_for(printer.id, printer.name)
                else:
                    key = model_key(printer)
                    target = tally_for(key, key if key is not None else t(lang, "downtime_stats", "unknown_model"))
            target.cost += cost.amount

    rows = []
    for key, tally in tallies.items():
        shown_key = None if isinstance(key, tuple) else key
        rows.append(_row(shown_key, tally, with_cost=with_cost, print_seconds=total_print if by == "cause" else None))
    rows.sort(key=lambda row: (-row.downtime_hours, row.label.casefold()))
    total.print_seconds = total_print
    return {"rows": rows, "total": _row(None, total, with_cost=with_cost)}
