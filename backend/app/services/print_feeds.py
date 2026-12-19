"""What a print fed from: its tray plan, its grams per slot and its nozzle plan (spec equipment-wear §5).

One reader of the plan, for the usage tracker and the print's wear rows alike. The tray plan is the
tracker's order of trust, its first three sources (:func:`slot_trays`): the print command's
mapping, the queue row's (whose concrete externals the command's ``-1`` lost), the printer's own
``mapping`` read at the completion. The grams per slot are the file's estimate of the plate -- or,
for a stopped print, what its file says it used up to where it stopped (``printed_weight``). The
nozzle plan is what our dispatch sent (``extra_data["nozzle_plan"]``).

The wear rows ask two shares of it, as fractions of the print's slot grams: what one AMS unit fed
(:func:`ams_unit_share`) and what one nozzle printed (:func:`nozzle_share`). Nothing known is
``None``, never 0 -- a print whose trays nothing names wore every AMS (the rule of the unknown unit).

What the completion reads is captured then; the sweep of missed ends reads only what the archive
stored (:func:`feeds_from_archive`). Never the printer's state at the moment of the write: by then it
may be printing the next job.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import select

from backend.app.utils.tray_ids import normalize_am_unit_id, unit_of_tray

logger = logging.getLogger(__name__)

#: ``extra_data`` key background dispatch writes the print's nozzle per slot under.
NOZZLE_PLAN_KEY = "nozzle_plan"

#: The queue row statuses a print's own mapping is read from (the tracker's).
_QUEUE_STATUSES = ("printing", "completed", "failed")

#: Physical nozzle ids of a rack's positions 1..6 (``bambu_mqtt.rack_position_to_nozzle_id``).
_RACK_POSITION_BASE = 15
_RACK_NOZZLE_IDS = range(16, 22)
#: Physical nozzle ids below this are an extruder (``N`` sits on extruder ``N``).
_EXTRUDER_IDS = range(0, 16)


@dataclass(frozen=True)
class PrintFeeds:
    """A print's tray per slot (index 0 = slot 1), grams per slot, nozzle per slot."""

    slot_trays: list[int] | None
    slot_grams: dict[int, float] | None
    nozzle_plan: dict[int, str] | None
    #: The printer's rack AMS numbers its trays from 28 (``tray_ids.unit_of_tray``).
    direct_rack: bool = False


NO_FEEDS = PrintFeeds(slot_trays=None, slot_grams=None, nozzle_plan=None)


# -- the tray plan ------------------------------------------------------------------------


def slot_trays_with_source(
    command: list[int] | None, queue: list[int] | None, live: list[int] | None
) -> tuple[list[int] | None, str | None]:
    """The tray plan and the name of its source, by the tracker's priorities 1-3.

    1. the print command's mapping; when it lost an external to ``-1``, the queue row names it back;
    2. the queue row's mapping;
    3. the printer's own ``mapping``, read at the completion.
    """
    if command:
        if queue and any(mapped == -1 for mapped in command if isinstance(mapped, int)):
            from backend.app.services.spoolman_tracking import unlose_external_markers

            merged = unlose_external_markers(command, queue)
            if merged is not command:
                return merged, "print_cmd+queue_external"
        return command, "print_cmd"
    if queue:
        return queue, "queue"
    if live:
        return live, "mqtt"
    return None, None


def slot_trays(command: list[int] | None, queue: list[int] | None, live: list[int] | None) -> list[int] | None:
    """The tray plan by the tracker's priorities 1-3 (:func:`slot_trays_with_source`)."""
    return slot_trays_with_source(command, queue, live)[0]


def live_slot_trays(live_raw: dict | None, printer_id: int, manager=None) -> list[int] | None:
    """The printer's ``mapping`` of a state captured at the completion, as global tray ids."""
    if not isinstance(live_raw, dict) or not live_raw.get("mapping"):
        return None
    from backend.app.services.usage_tracker import _decode_mqtt_mapping, _printer_layout

    return _decode_mqtt_mapping(live_raw.get("mapping"), _printer_layout(manager, printer_id))


def _mapping(raw) -> list[int] | None:
    """A stored mapping (JSON text or a list) as a list; None when unreadable or empty."""
    value = raw
    if isinstance(raw, str):
        try:
            value = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return None
    return value if isinstance(value, list) and value else None


# -- the nozzle plan ----------------------------------------------------------------------


def nozzle_plan_of_wire(wire) -> dict[int, str] | None:
    """``{slot: "extruder:<n>" | "rack:<position>"}`` of a physical ``nozzle_mapping``; None when it names none.

    The wire carries one physical nozzle id per filament slot: ``N`` below 16 is extruder ``N``,
    16..21 a rack position (16 = position 1), ``-1`` a slot the plate does not print.
    """
    values = _mapping(wire)
    if values is None:
        return None
    plan: dict[int, str] = {}
    for index, value in enumerate(values):
        if not isinstance(value, int) or isinstance(value, bool):
            continue
        if value in _RACK_NOZZLE_IDS:
            plan[index + 1] = f"rack:{value - _RACK_POSITION_BASE}"
        elif value in _EXTRUDER_IDS:
            plan[index + 1] = f"extruder:{value}"
    return plan or None


def stored_nozzle_plan(extra_data) -> dict[int, str] | None:
    """The nozzle plan dispatch kept on an archive; None when there is none or it is unreadable."""
    raw = extra_data.get(NOZZLE_PLAN_KEY) if isinstance(extra_data, dict) else None
    if not isinstance(raw, dict):
        return None
    plan: dict[int, str] = {}
    for slot, nozzle in raw.items():
        try:
            plan[int(slot)] = str(nozzle)
        except (TypeError, ValueError):
            continue
    return plan or None


# -- shares -------------------------------------------------------------------------------


def _share(
    slot_grams: dict[int, float] | None, belongs: Callable[[int], bool], plan_slots: list[int] | None = None
) -> float | None:
    """The fraction of the print's slot grams in the slots ``belongs`` names.

    A print of no grams at all (stopped before its first layer) shares by its slots, so the plan
    still names what it fed from; so does a plan known without grams per slot (a 3MF not analysed):
    ``plan_slots``, the slots the plan names. None only when neither is known.
    """
    if not slot_grams:
        if not plan_slots:
            return None
        return sum(1 for slot in plan_slots if belongs(slot)) / len(plan_slots)
    weights: dict[int, float] = {}
    for slot, grams in slot_grams.items():
        try:
            weights[int(slot)] = max(0.0, float(grams or 0.0))
        except (TypeError, ValueError):
            continue
    if not weights:
        return None
    total = sum(weights.values())
    if total <= 0:
        weights = dict.fromkeys(weights, 1.0)
        total = float(len(weights))
    return sum(weight for slot, weight in weights.items() if belongs(slot)) / total


def _tray_of(feeds: PrintFeeds, slot: int) -> int | None:
    trays = feeds.slot_trays or []
    index = slot - 1
    if 0 <= index < len(trays):
        tray = trays[index]
        if isinstance(tray, int) and not isinstance(tray, bool) and tray >= 0:
            return tray
    return None


def ams_unit_share(feeds: PrintFeeds, unit: int | None) -> float | None:
    """The fraction of the print's slot grams that unit ``unit`` fed; ``unit`` None -> every AMS slot.

    Without grams per slot, the share of the plan's slots. None when no tray plan is known. The
    A2L's unit matches as 6 or 16.
    """
    if not feeds.slot_trays:
        return None
    wanted = None if unit is None else normalize_am_unit_id(unit)

    def belongs(slot: int) -> bool:
        tray = _tray_of(feeds, slot)
        fed_by = None if tray is None else unit_of_tray(tray, direct_rack=feeds.direct_rack)
        if fed_by is None:
            return False
        return wanted is None or normalize_am_unit_id(fed_by) == wanted

    planned = [index + 1 for index in range(len(feeds.slot_trays)) if _tray_of(feeds, index + 1) is not None]
    return _share(feeds.slot_grams, belongs, planned)


def nozzle_share(feeds: PrintFeeds, nozzle: str) -> float | None:
    """The fraction of the print's slot grams the nozzle ``nozzle`` printed; None when no plan names one."""
    if not feeds.nozzle_plan:
        return None
    plan = feeds.nozzle_plan
    return _share(feeds.slot_grams, lambda slot: plan.get(slot) == nozzle, sorted(plan))


# -- reading them -------------------------------------------------------------------------


async def _queue_mapping(db, archive_id: int) -> list[int] | None:
    from backend.app.models.print_queue import PrintQueueItem

    item = (
        (
            await db.execute(
                select(PrintQueueItem.ams_mapping)
                .where(PrintQueueItem.archive_id == archive_id, PrintQueueItem.status.in_(_QUEUE_STATUSES))
                .order_by(PrintQueueItem.id)
            )
        )
        .scalars()
        .first()
    )
    return _mapping(item)


async def _direct_rack(db, printer_id: int | None) -> bool:
    if printer_id is None:
        return False
    from backend.app.models.printer import Printer
    from backend.app.utils.tray_ids import model_is_direct_rack

    model = await db.scalar(select(Printer.model).where(Printer.id == printer_id))
    return model_is_direct_rack(model)


def _grams_of(filament_usage) -> dict[int, float] | None:
    grams: dict[int, float] = {}
    for usage in filament_usage or []:
        if not isinstance(usage, dict):
            continue
        try:
            grams[int(usage.get("slot_id"))] = float(usage.get("used_g") or 0.0)
        except (TypeError, ValueError):
            continue
    return grams or None


async def feeds_at_completion(
    db,
    archive,
    *,
    command_mapping: list[int] | None,
    live_mapping: list[int] | None,
    stopped_slot_grams: dict[int, float] | None,
    printer_manager=None,
) -> PrintFeeds:
    """What a print that just ended fed from, by what the completion captured.

    The tray plan by the tracker's order; the grams per slot of a stopped print as its weight was
    settled, else the file's estimate through the print's one file analysis (the tracker's source).
    """
    queue = await _queue_mapping(db, archive.id)
    grams = dict(stopped_slot_grams) if stopped_slot_grams else None
    if grams is None and archive.file_path:
        from backend.app.core.config import settings as app_settings
        from backend.app.services.print_file_analysis import get_print_file_analysis

        if printer_manager is None:
            from backend.app.services.printer_manager import printer_manager as manager
        else:
            manager = printer_manager
        try:
            analysis = await get_print_file_analysis(
                manager,
                archive.printer_id,
                archive.id,
                app_settings.base_dir / archive.file_path,  # SEC-PATH-OK: server-owned column
                archive.plate_index,
                expected_identity=archive.recovery_identity,
            )
        except Exception as error:  # noqa: BLE001 - the rows then read no grams per slot
            logger.warning("Archive %s: no file analysis for its wear rows: %s", archive.id, error)
            analysis = None
        if analysis is not None:
            grams = _grams_of(analysis.filament_usage)
    return PrintFeeds(
        slot_trays=slot_trays(command_mapping, queue, live_mapping),
        slot_grams=grams,
        nozzle_plan=stored_nozzle_plan(archive.extra_data),
        direct_rack=await _direct_rack(db, archive.printer_id),
    )


async def feeds_from_archive(db, archive) -> PrintFeeds:
    """What a print fed from by what its archive stored alone: its queue row, its file, its nozzle plan."""
    grams = None
    if archive.file_path:
        from backend.app.core.config import settings as app_settings
        from backend.app.utils.threemf_tools import extract_filament_usage_from_3mf

        path = app_settings.base_dir / archive.file_path  # SEC-PATH-OK: server-owned column
        if path.is_file():
            try:
                grams = _grams_of(await asyncio.to_thread(extract_filament_usage_from_3mf, path, archive.plate_index))
            except Exception as error:  # noqa: BLE001 - the rows then read no grams per slot
                logger.warning("Archive %s: its file names no grams per slot: %s", archive.id, error)
    return PrintFeeds(
        slot_trays=slot_trays(None, await _queue_mapping(db, archive.id), None),
        slot_grams=grams,
        nozzle_plan=stored_nozzle_plan(archive.extra_data),
        direct_rack=await _direct_rack(db, archive.printer_id),
    )
