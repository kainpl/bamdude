"""Wear cost of a print: the printer's depreciation, or its rate per hour, over the hours it ran.

This module is the ONE writer of the archive's wear columns -- ``wear_cost``, ``wear_printer_cost``,
``wear_stamped``, ``wear_rows_done``, ``wear_rate``, ``wear_runtime_start``, ``wear_hours``,
``wear_depreciation``, ``wear_depreciation_hours`` (``tests/unit/test_wear_cost_has_one_writer.py``
scans the tree). The figure is a fact of the run: it is stamped once, where the archive receives its
terminal status from a MEASURED end, and it is never recomputed -- a later rate change,
commissioning, revaluation or deletion of a valuation moves no stored figure, and there is no
backfill.

The stamp is a record before it is money (spec equipment-wear §5): with a measured start and a
counter noted it always marks ``wear_stamped`` and the counter's hours, even when the printer
charges nothing -- the accessories' and parts' rows read that record. The printer's money goes to
``wear_printer_cost`` and to ``wear_cost``, which is the print's TOTAL: the rows add theirs to it.

The hours are the printer's own counter (``printers.runtime_seconds``, RUNNING only -- pauses are
not wear): :func:`note_start` keeps it on the archive where the print starts, and the stamp charges
the counter's delta at the end (spec printer-depreciation, owner 2026-12-18). The hours are charged
by ``services/asset_valuations.charge``: at the rate of the printer's valuation in effect, split
at every valuation recorded during the print and where the life runs out, and the rest at the rate
WITHOUT depreciation (``printers.wear_cost_per_hour``, the rate of m246).

No figure is NULL, never 0: a print whose end was not measured (a reconciliation or cleanup close
with an estimated end, an operator's close of a stopped print, a terminal auto-repair), a print
whose start was not measured (missing, reconstructed for a print adopted mid-flight, or with no
counter noted) and a printer record that is gone leave every column empty; a counter that did not
move (no hours) and a printer with neither a valuation nor a rate (no money) leave the stamp record
with its money empty. The closers without a measured end simply
never call :func:`stamp_measured_end`.

One transition: a print already running when m317 was applied has no counter at its start; it is
marked ``LEGACY_START_KEY`` and charged once, the way it would have been before -- its wall time at
the rate without depreciation.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select

logger = logging.getLogger(__name__)

#: Decimals kept on a stored figure. A short print at a small rate is a fraction of a
#: cent; two decimals would round it to nothing before the order's total adds it up.
PRECISION = 3

#: ``extra_data`` key ``services/archive.py`` sets on a print adopted mid-flight whose
#: start was worked out from the printer's remaining time, not observed.
_RECONSTRUCTED_START = "started_at_reconstructed"

#: ``extra_data`` key m317 set on the archives that were printing at upgrade (no counter at start).
LEGACY_START_KEY = "wear_started_before_counter"

#: The archive's wear keys a Git backup carries and :func:`carry_restored` reads (a backup made
#: before m318 has no ``wear_printer_cost`` and no ``wear_stamped``).
RESTORED_KEYS = (
    "wear_stamped",
    "wear_cost",
    "wear_printer_cost",
    "wear_rate",
    "wear_hours",
    "wear_depreciation",
    "wear_depreciation_hours",
)


def _positive(value) -> float | None:
    """``value`` as a finite number above zero, else None (bool is not a number here)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def wear_for(duration_seconds, rate) -> float | None:
    """Wear of ``duration_seconds`` of printing at ``rate`` money per hour.

    None when the rate is empty or 0 (the feature is off for that printer) or the
    duration is unknown or not positive -- never a zero that would read as "no wear".
    """
    seconds = _positive(duration_seconds)
    per_hour = _positive(rate)
    if seconds is None or per_hour is None:
        return None
    return round(seconds / 3600.0 * per_hour, PRECISION)


def _utc(moment: datetime) -> datetime:
    """Stored timestamps are naive UTC; a fresh ``now`` is aware. Compare them as UTC."""
    return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment.astimezone(timezone.utc)


def _extra(archive) -> dict | None:
    """The archive's metadata as a dict; None when it is of another shape (nothing is trusted then)."""
    extra = getattr(archive, "extra_data", None)
    if extra is None:
        return {}
    return extra if isinstance(extra, dict) else None


def _start_measured(archive) -> bool:
    """Whether the archive's start was observed: present and not reconstructed for an adopted print."""
    extra = _extra(archive)
    return (
        isinstance(getattr(archive, "started_at", None), datetime)
        and extra is not None
        and not extra.get(_RECONSTRUCTED_START)
    )


def measured_seconds(archive, ended_at) -> float | None:
    """Wall time from the archive's MEASURED start to ``ended_at``; None when either is not measured.

    A start that is missing, or that was reconstructed for a print adopted mid-flight,
    is not a measurement, and neither is an end that does not lie after the start.
    """
    if not _start_measured(archive) or not isinstance(ended_at, datetime):
        return None
    return _positive((_utc(ended_at) - _utc(archive.started_at)).total_seconds())


async def note_start(db, archive, *, printer_id: int, observed: bool = False) -> None:
    """Keep the printer's hour counter on ``archive`` where its print starts.

    Called by the starts of a live print alone (``test_only_print_starts_note_the_counter``), right
    where they set ``started_at`` to now: the archive our dispatch creates as ``printing`` before
    the upload, and the moment the printer is seen running that archive (``observed``) -- which
    sets ``started_at`` again and so replaces the dispatch's note. Otherwise never over a counter
    already noted; never on an archive of another printer or a start reconstructed for an adopted
    print. No commit.
    """
    from backend.app.models.printer import Printer

    if archive.printer_id != printer_id or (archive.wear_runtime_start is not None and not observed):
        return
    if (_extra(archive) or {}).get(_RECONSTRUCTED_START):
        return
    runtime = await db.scalar(
        select(Printer.runtime_seconds).where(Printer.id == printer_id).execution_options(autoflush=False)
    )
    if isinstance(runtime, int) and not isinstance(runtime, bool) and runtime >= 0:
        archive.wear_runtime_start = runtime


async def stamp_measured_end(
    db,
    archive,
    *,
    printer_id: int,
    ended_at,
    record_holds: Callable[[], bool],
) -> float | None:
    """Stamp ``archive`` with its wear and how it was reached; return the figure written.

    Called by the two terminal writes of a live completion alone, inside the
    transaction that gives the archive its terminal status, with the end that
    transaction writes. ``printer_id`` is the completion's printer; an archive of
    another printer is left alone. The printer's counter and rate are one read and its
    valuations a second on ``db`` (no lock, no flush); ``record_holds`` -- the
    completion's own record-life check -- is asked after those reads and immediately
    before the write, with no await in between, so figures read off a printer row that
    replaced a deleted one (SQLite reuses the id) are never applied.

    Always records the measured end (``wear_stamped``, and the counter's hours when it moved);
    the money only when something charged it. Never commits and never stamps twice.
    """
    from backend.app.models.printer import Printer
    from backend.app.services import asset_valuations

    if archive.wear_stamped or archive.wear_cost is not None:
        return None
    if archive.printer_id is None or archive.printer_id != printer_id:
        return None
    if not _start_measured(archive):
        return None
    start = archive.wear_runtime_start
    legacy = start is None and bool((_extra(archive) or {}).get(LEGACY_START_KEY))
    if start is None and not legacy:
        return None
    if legacy and measured_seconds(archive, ended_at) is None:
        return None

    reading = (
        await db.execute(
            select(Printer.runtime_seconds, Printer.wear_cost_per_hour)
            .where(Printer.id == printer_id)
            .execution_options(autoflush=False)
        )
    ).one_or_none()
    if reading is None:
        return None
    if legacy:
        seconds = measured_seconds(archive, ended_at)
        rate = _positive(reading.wear_cost_per_hour)
        figure = wear_for(seconds, rate)
        if not record_holds():
            return None
        archive.wear_stamped = True
        if figure is None:
            return None
        archive.wear_cost = archive.wear_printer_cost = figure
        archive.wear_rate = rate
        # Wall time, not the counter's hours: `wear_hours` stays empty, as on every pre-counter print.
        return figure

    end = int(reading.runtime_seconds or 0)
    valuations = await asset_valuations.valuations(db, asset_valuations.Subject.printer(printer_id))
    charged = asset_valuations.charge(
        valuations,
        runtime_start=start,
        runtime_end=end,
        flat_rate=reading.wear_cost_per_hour,
    )
    if not record_holds():
        return None
    archive.wear_stamped = True
    if end > start:
        archive.wear_hours = round((end - start) / 3600.0, PRECISION)
    if charged is None:
        return None
    archive.wear_cost = archive.wear_printer_cost = charged.cost
    archive.wear_rate = charged.flat_rate
    archive.wear_hours = charged.hours
    archive.wear_depreciation = charged.depreciation
    archive.wear_depreciation_hours = charged.depreciation_hours
    return charged.cost


def _finite(value, *, minimum: float, strict: bool) -> float | None:
    """``value`` as a real number (not bool) at or above / strictly above ``minimum``, else None."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    number = float(value)
    if not math.isfinite(number) or number < minimum or (strict and number == minimum):
        return None
    return number


def _printer_bundle(rate, depreciation, figure: float) -> bool:
    """A printer part is whole: a rate > 0 or a depreciation part, the latter within the figure."""
    return (rate is not None or depreciation is not None) and (depreciation is None or depreciation <= figure)


def carry_restored(archive, bundle: dict) -> bool:
    """Write a backup's stored wear onto a restored ``archive``; True when it was written.

    For the Git metadata restore alone, at the place it restores that archive's own cost and
    energy facts and under the same identity checks. The values are one bundle taken as recorded
    -- nothing is recomputed from a duration or a current rate. Never over a local stamp record or
    a local total, and never commits.

    A backup made before m318 has no ``wear_printer_cost``: its ``wear_cost`` is the printer's
    figure and the total at once. A newer one carries the total and the printer part apart -- a
    total with no printer part (only rows charged) is whole, and so are hours alone. The bundle is
    refused whole when a figure is not a finite number >= 0, a printer part lacks its rate or
    depreciation part or exceeds the total, a rate given is not > 0, the depreciation part is
    negative or above the printer part, or an hours value is not a finite number >= 0. A bundle
    with no figure and no hours carries only its ``wear_stamped`` mark, when it is True.
    """
    if archive.wear_stamped or archive.wear_cost is not None:
        return False
    old = "wear_printer_cost" not in bundle

    def number(name: str, *, strict: bool = False):
        value = bundle.get(name)
        if value is None:
            return None, True
        parsed = _finite(value, minimum=0, strict=strict)
        return parsed, parsed is not None

    total, ok = number("wear_cost")
    if not ok:
        return False
    if old:
        if total is None:
            return False
        printer_part = total
    else:
        printer_part, ok = number("wear_printer_cost")
        if not ok or (printer_part is not None and (total is None or printer_part > total)):
            return False
    rate, ok = number("wear_rate", strict=True)
    if not ok:
        return False
    depreciation, ok = number("wear_depreciation")
    if not ok:
        return False
    if printer_part is None:
        if rate is not None or depreciation is not None:
            return False
    elif not _printer_bundle(rate, depreciation, printer_part):
        return False
    hours = {}
    for name in ("wear_hours", "wear_depreciation_hours"):
        hours[name], ok = number(name)
        if not ok:
            return False
    if total is None and hours["wear_hours"] is None:
        if bundle.get("wear_stamped") is True:
            archive.wear_stamped = True  # a measured end that charged nothing
            return True
        return False  # nothing recorded: no stamp to carry
    archive.wear_stamped = True
    archive.wear_cost = None if total is None else round(total, PRECISION)
    archive.wear_printer_cost = None if printer_part is None else round(printer_part, PRECISION)
    archive.wear_rate = rate
    archive.wear_hours = hours["wear_hours"]
    archive.wear_depreciation = None if depreciation is None else round(depreciation, PRECISION)
    archive.wear_depreciation_hours = hours["wear_depreciation_hours"]
    return True


# -- a Git backup's rows (spec equipment-wear §5, «Git-бекап і відновлення») ------------------

#: The bases a restored row may name.
_ROW_BASES = ("hours", "prints", "grams")


async def backup_rows(db, archive_ids: list[int]) -> dict[int, list[dict]]:
    """Each archive's wear rows as a Git backup carries them, oldest first. Reads only."""
    from sqlalchemy import select

    from backend.app.models.print_wear_row import PrintWearRow

    rows: dict[int, list[dict]] = {}
    if not archive_ids:
        return rows
    found = await db.execute(
        select(PrintWearRow).where(PrintWearRow.archive_id.in_(archive_ids)).order_by(PrintWearRow.id)
    )
    for row in found.scalars():
        rows.setdefault(row.archive_id, []).append(
            {
                "instance_id": row.instance_id,
                "subject_code": row.subject_code,
                "subject_name": row.subject_name,
                "subject_serial": row.subject_serial,
                "basis": row.basis,
                "units": row.units,
                "amount": row.amount,
                "rate": row.rate,
            }
        )
    return rows


def mark_history(archive) -> None:
    """An archive a Git restore brings back is history: its rows are whatever the backup carried,
    and the missed-end sweep never writes rows of its own over it."""
    archive.wear_rows_done = True


def _text(value, limit: int, *, required: bool) -> str | None | bool:
    """A restored row's text field: the string within ``limit``, None when allowed, else False."""
    if value is None:
        return False if required else None
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        return False
    return value


def _restored_row(entry) -> dict | None:
    """One backup row checked whole, or None: a row with a field out of shape is left out."""
    if not isinstance(entry, dict) or entry.get("basis") not in _ROW_BASES:
        return None
    code = _text(entry.get("subject_code"), 32, required=True)
    name = _text(entry.get("subject_name"), 255, required=True)
    serial = _text(entry.get("subject_serial"), 64, required=False)
    if code is False or name is False or serial is False:
        return None
    units = _finite(entry.get("units"), minimum=0, strict=False)
    if units is None:
        return None
    money = {}
    for key in ("amount", "rate"):
        value = entry.get(key)
        money[key] = None if value is None else _finite(value, minimum=0, strict=False)
        if value is not None and money[key] is None:
            return None
    instance_id = entry.get("instance_id")
    if instance_id is not None and (not isinstance(instance_id, int) or isinstance(instance_id, bool)):
        return None
    return {
        "instance_id": instance_id,
        "subject_code": code,
        "subject_name": name,
        "subject_serial": serial,
        "basis": entry["basis"],
        "units": units,
        "amount": money["amount"],
        "rate": money["rate"],
    }


async def carry_restored_rows(db, archive_id: int, entries) -> int:
    """Write a backup's wear rows onto ``archive_id`` as history; how many were written.

    Only where :func:`carry_restored` carried the archive's total, and never beside rows the
    archive has: the rows come back ``restored`` (no counter reads them), and name their instance
    only when it is still the same one -- its serial, or for a row without one its code on an
    instance without a serial; otherwise the row keeps its snapshot and names none. A row out of
    shape is left out. Never commits."""
    from sqlalchemy import select

    from backend.app.models.print_wear_row import PrintWearRow
    from backend.app.models.spare_parts_stock import SparePartInstance
    from backend.app.services.entity_codes import code_for

    if not isinstance(entries, list) or not entries:
        return 0
    if await db.scalar(select(PrintWearRow.id).where(PrintWearRow.archive_id == archive_id).limit(1)) is not None:
        return 0
    rows = [row for row in map(_restored_row, entries) if row is not None]
    named = {row["instance_id"] for row in rows if row["instance_id"] is not None}
    instances = {}
    if named:
        found = await db.execute(
            select(SparePartInstance.id, SparePartInstance.serial).where(SparePartInstance.id.in_(named))
        )
        instances = dict(found.all())
    for row in rows:
        instance_id = row["instance_id"]
        if instance_id is not None:
            same = instance_id in instances and (
                instances[instance_id] == row["subject_serial"]
                if row["subject_serial"] is not None
                else instances[instance_id] is None
                and code_for("spare_part_instance", instance_id) == row["subject_code"]
            )
            if not same:
                row["instance_id"] = None
        db.add(PrintWearRow(archive_id=archive_id, restored=True, **row))
    return len(rows)


# -- the accessories' and parts' rows (spec equipment-wear §5) ------------------------------


@dataclass(frozen=True)
class _Used:
    """One object a print used: its installation, its instance, item and group, and its share of the grams."""

    installation: object
    instance: object
    item: object
    group: object
    grams_share: float


def _use_share(share: float | None) -> float | None:
    """What a share says of use: None (nothing known) is the whole print; 0 is not used."""
    if share is None:
        return 1.0
    return share if share > 0 else None


async def _standing_installations(db, printer_id: int, started_at, carriers: list[int] | None = None) -> list:
    """The installations that stood at ``started_at`` on the printer (``carriers`` None) or in those
    accessories, with their instance, item and group; an installation a reversal closed never stood."""
    from sqlalchemy import or_

    from backend.app.models.spare_parts import SparePartGroup, SparePartItem
    from backend.app.models.spare_parts_stock import SparePartInstallation, SparePartInstance

    where = [
        SparePartInstallation.installed_at <= started_at,
        or_(SparePartInstallation.removed_at.is_(None), SparePartInstallation.removed_at > started_at),
        or_(SparePartInstallation.removal_code.is_(None), SparePartInstallation.removal_code != "reversed"),
    ]
    if carriers is None:
        where += [SparePartInstallation.printer_id == printer_id, SparePartInstallation.carrier_instance_id.is_(None)]
    else:
        if not carriers:
            return []
        where.append(SparePartInstallation.carrier_instance_id.in_(carriers))
    return (
        await db.execute(
            select(SparePartInstallation, SparePartInstance, SparePartItem, SparePartGroup)
            .join(SparePartInstance, SparePartInstance.id == SparePartInstallation.instance_id)
            .join(SparePartItem, SparePartItem.id == SparePartInstance.item_id)
            .join(SparePartGroup, SparePartGroup.id == SparePartItem.group_id)
            .where(*where)
            .order_by(SparePartInstallation.id)
            .execution_options(populate_existing=True)
        )
    ).all()


def _nozzle_use(installation, feeds) -> float | None:
    from backend.app.services.print_feeds import nozzle_share

    if not installation.nozzle:
        return 1.0
    return _use_share(nozzle_share(feeds, installation.nozzle))


async def _used_objects(db, archive, feeds) -> list[_Used]:
    """What the print used, by the rules of spec §5: an AMS whose unit the plan fed from (an unknown
    unit -- every AMS slot; no plan -- every AMS); another accessory every print; a part with a named
    nozzle the prints of that nozzle; any other part every print; a part in an accessory only when
    the accessory was used -- in an AMS, at its AMS's share of the grams."""
    from backend.app.services.print_feeds import ams_unit_share

    used: list[_Used] = []
    accessories: dict[int, float] = {}
    for installation, instance, item, group in await _standing_installations(
        db, archive.printer_id, archive.started_at
    ):
        if group.kind == "ams":
            share = _use_share(ams_unit_share(feeds, installation.ams_unit))
        elif group.kind == "accessory":
            share = 1.0
        else:
            share = _nozzle_use(installation, feeds)
        if share is None:
            continue
        if group.kind in ("ams", "accessory"):
            accessories[instance.id] = share if group.kind == "ams" else 1.0
        used.append(_Used(installation, instance, item, group, share))
    for installation, instance, item, group in await _standing_installations(
        db, archive.printer_id, archive.started_at, carriers=sorted(accessories)
    ):
        share = _nozzle_use(installation, feeds)
        if share is None:
            continue
        used.append(_Used(installation, instance, item, group, share * accessories[installation.carrier_instance_id]))
    return used


def _grams_weight(archive, with_grams: bool) -> float | None:
    """The print's own weight for its gram rows; None when it has none to give.

    Unknown at this moment, or a stop the printer's counters passed over (its weight is the plate's
    estimate, not what it used): no gram rows at all, never written later.
    """
    if not with_grams:
        return None
    grams = archive.filament_used_grams
    if grams is None or isinstance(grams, bool):
        return None
    if archive.printer_counted and archive.printer_counted_grams is None:
        return None
    return max(0.0, float(grams))


async def _money(db, instance, basis: str, units: float, usage: float) -> tuple[float | None, float | None, int | None]:
    """``(amount, rate, valuation_id)`` of ``units`` at the instance's valuation in effect.

    No valuation (in this basis) -> no money; an instance retired by now -> no money (its remainder
    went with it); fully depreciated -> a known 0; else ``units x rate``, at most the residual.
    """
    from backend.app.services import asset_valuations

    if instance.state == "retired":
        return None, None, None
    latest = await asset_valuations._latest(db, asset_valuations.Subject.instance(instance.id))
    if latest is None or latest.basis != basis:
        return None, None, None
    standing = asset_valuations.standing_at(latest, usage)
    if standing.fully_depreciated:
        return 0.0, standing.rate, latest.id
    amount = min(round(units * standing.rate, PRECISION), round(standing.residual_now, PRECISION))
    return amount, standing.rate, latest.id


async def _lock_rows(db, printer_id: int, instance_ids: list[int]) -> None:
    """The printer, then the instances ascending -- the stock's order -- before any counter is read."""
    from backend.app.core.database import take_write_lock
    from backend.app.models.printer import Printer
    from backend.app.models.spare_parts_stock import SparePartInstance

    await take_write_lock(db, Printer.__table__, printer_id)
    await db.execute(select(Printer.id).where(Printer.id == printer_id).with_for_update())
    for instance_id in sorted(instance_ids):
        await db.execute(select(SparePartInstance.id).where(SparePartInstance.id == instance_id).with_for_update())


async def _mark_rows_done(db, archive_id: int) -> bool:
    """Take the archive's rows mark; True when this call took it (a second writer takes nothing)."""
    from sqlalchemy import update

    from backend.app.models.archive import PrintArchive

    taken = await db.execute(
        update(PrintArchive)
        .where(PrintArchive.id == archive_id, PrintArchive.wear_rows_done.is_(False))
        .values(wear_rows_done=True)
        .execution_options(synchronize_session=False)
    )
    return taken.rowcount == 1


async def write_rows(
    db,
    archive_id: int,
    *,
    printer_id: int,
    feeds,
    record_holds: Callable[[], bool],
    with_grams: bool = True,
) -> int:
    """Write a print's wear rows for the accessories and parts it used; how many were written.

    Only for a print whose printer stamp recorded a measured end (``wear_stamped``) and whose rows
    are not written yet (``wear_rows_done``). With «Extended maintenance» off the mark is set with no
    rows. Locks the printer, then the used instances ascending, and only then reads their counters
    and valuations; adds the rows' money to ``wear_cost`` (the print's total); sets the mark in the
    same transaction. ``record_holds`` is asked after the reads, right before the writes. Flushes,
    never commits. ``with_grams`` False writes no gram rows (the sweep, for a print not completed).
    """
    from backend.app.models.archive import PrintArchive
    from backend.app.models.print_wear_row import PrintWearRow
    from backend.app.services import downtime_records
    from backend.app.services.asset_usage import usage_of
    from backend.app.services.entity_codes import code_for
    from backend.app.services.spare_parts_catalog import item_labels

    def load():
        return db.scalar(
            select(PrintArchive).where(PrintArchive.id == archive_id).execution_options(populate_existing=True)
        )

    archive = await load()
    if archive is None or archive.printer_id != printer_id or not archive.wear_stamped or archive.wear_rows_done:
        return 0
    if not await downtime_records.is_enabled(db):
        if record_holds():
            await _mark_rows_done(db, archive_id)
            await db.flush()
        return 0
    if not isinstance(archive.started_at, datetime):
        if record_holds():
            await _mark_rows_done(db, archive_id)
            await db.flush()
        return 0

    used = await _used_objects(db, archive, feeds)
    await _lock_rows(db, printer_id, [entry.instance.id for entry in used])
    archive = await load()
    if archive is None or archive.wear_rows_done:
        return 0
    used = await _used_objects(db, archive, feeds)
    counters = await usage_of(db, [entry.instance.id for entry in used])
    names = await item_labels(db, sorted({entry.item.id for entry in used}))
    weight = _grams_weight(archive, with_grams)

    rows: list[PrintWearRow] = []
    for entry in used:
        basis = entry.group.wear_basis
        if basis == "hours":
            units = archive.wear_hours
        elif basis == "prints":
            units = 1.0
        elif basis == "grams":
            units = None if weight is None else round(weight * entry.grams_share, PRECISION)
        else:
            continue  # a group without a basis keeps no counter
        if units is None:
            continue
        amount, rate, valuation_id = await _money(
            db, entry.instance, basis, float(units), counters.get(entry.instance.id, 0.0)
        )
        rows.append(
            PrintWearRow(
                archive_id=archive_id,
                instance_id=entry.instance.id,
                subject_code=code_for("spare_part_instance", entry.instance.id),
                subject_name=names.get(entry.item.id, (entry.group.name, ""))[0][:255],
                subject_serial=entry.instance.serial,
                basis=basis,
                units=float(units),
                amount=amount,
                rate=rate,
                valuation_id=valuation_id if amount is not None else None,
                restored=False,
            )
        )
    if not record_holds():
        return 0
    if not await _mark_rows_done(db, archive_id):
        return 0
    db.add_all(rows)
    money = [row.amount for row in rows if row.amount is not None]
    if money:
        archive.wear_cost = round((archive.wear_cost or 0.0) + sum(money), PRECISION)
    archive.wear_rows_done = True
    await db.flush()
    return len(rows)


async def write_missed_rows(printer_id: int, *, ended_before: datetime) -> int:
    """Write the rows of the printer's stamped prints whose rows were not written; how many prints.

    Runs when the printer connects (the reconcile's sweep), beside the counters' sweep, for prints
    that ended before this process started: no live end of this process can still be writing them.
    Each print in its own transaction, by what its archive stored alone (``feeds_from_archive``);
    gram rows only for a completed print. «Extended maintenance» is read now: off, the mark is set
    with no rows.
    """
    from backend.app.core.database import async_session
    from backend.app.models.archive import PrintArchive
    from backend.app.services import print_feeds

    async with async_session() as db:
        missed = (
            await db.execute(
                select(PrintArchive.id, PrintArchive.status)
                .where(
                    PrintArchive.printer_id == printer_id,
                    PrintArchive.wear_stamped.is_(True),
                    PrintArchive.wear_rows_done.is_(False),
                    PrintArchive.completed_at.is_not(None),
                    PrintArchive.completed_at < ended_before.replace(tzinfo=None),
                )
                .order_by(PrintArchive.id)
            )
        ).all()
    taken = 0
    for archive_id, status in missed:
        try:
            async with async_session() as db:
                archive = await db.get(PrintArchive, archive_id)
                if archive is None:
                    continue
                feeds = await print_feeds.feeds_from_archive(db, archive)
                written = await write_rows(
                    db,
                    archive_id,
                    printer_id=printer_id,
                    feeds=feeds,
                    record_holds=lambda: True,
                    with_grams=status == "completed",
                )
                await db.commit()
            taken += int(written > 0)
        except Exception:
            logger.exception("Printer %s wear rows: missed archive %s not written", printer_id, archive_id)
    if taken:
        logger.info("Printer %s wear rows: %d print(s) whose rows were not written taken in", printer_id, taken)
    return taken
