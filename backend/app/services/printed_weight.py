"""A print's weight in the archive is the print's own, never the inventory's (owner 2026-12-12).

A completed print keeps the slicer's estimate of its plate, written when its 3MF was attached. A
print that stopped -- failed, cancelled, aborted, stopped -- weighs what its own file says it put
through the nozzle up to where it stopped: each slot's estimate times that slot's progress along its
own G-code timeline at the observed layer (``threemf_tools.partial_slot_grams``, the measure both
inventory writers charge spools by), else times the print's progress. A print whose printer reported
its plate but neither a printed layer nor any progress stopped before its first layer -- heating,
levelling -- and weighs 0 g, with its file or without, whatever the loading took off a spool. A setup
attempt's end reports so (``bambu_mqtt._complete_setup_attempt``), and with it a print whose every
RUNNING frame this client missed (a reconnect, a lost delta): a known limit -- it weighs 0 g, adds no
grams to the counters, and Spoolman charges it nothing. Whether a spool was charged, by which inventory, or at all, changes nothing: the archive, the Stats page and the
maintenance counters read the same grams with the inventory on or off. Only a print without a file
figure (no 3MF, or one that names no weight) takes what the inventory measured
(``usage_tracker.actual_filament_grams``).

The live end writes it here, after the archive's status and before the booking, so both inventory
writers read the print's weight as it stands and price their charges against it. It also keeps how
far the print got (``PrintArchive.stopped_progress``): a 3MF that lands only after the end weighs the
print by that share of the plate (``late_file_weight``), never by the whole plate.

A stop nothing locates -- its end gave no progress, and no file of the print weighs it at the layer it
gave (there is none, or it cannot be read) -- keeps the weight it has, which is the plate's estimate
and not what it used, or takes the inventory's measure when it has no file figure: either way it adds
nothing to the printer's counters (``pass_over_print``).
"""

from __future__ import annotations

import logging

from sqlalchemy import select

from backend.app.models.archive import PrintArchive
from backend.app.utils.threemf_tools import partial_slot_grams
from backend.app.utils.tray_split import CompletionSnapshot, printed_bound

logger = logging.getLogger(__name__)

# The ends of a print that ran and did not complete.
STOPPED_STATUSES = frozenset({"failed", "cancelled", "aborted", "stopped"})


def stop_progress(snapshot: CompletionSnapshot) -> float | None:
    """How far a stopped print got, in percent; None when nothing says.

    The completion's own progress (``CompletionSnapshot.progress_percent``). A print whose printer
    reported its plate's layer count but neither a printed layer nor any progress stopped before its
    first layer: 0. Anything else is unknown, never 0: an end that carried no figures, or one with a
    layer but no progress, which only the file's G-code timeline places (``stopped_slot_grams``).
    """
    progress = snapshot.progress_percent
    if progress is not None:
        return progress
    if snapshot.total_layers and not (snapshot.layer_num or snapshot.captured_layer):
        return 0.0
    return None


def stopped_slot_grams(
    filament_usage: list[dict],
    layer_usage: dict[int, dict[int, float]] | None,
    snapshot: CompletionSnapshot,
) -> dict[int, float] | None:
    """What each slot of a stopped print used, in grams; None when nothing says where it stopped.

    The layer is the completion's own (``printed_bound``); a slot the G-code timeline says nothing
    about is sized by the print's progress. A layer with no progress is placed only by the timeline:
    when it places no slot (none read, or it cannot be read), nothing says where the print stopped. A slot listed twice (a multi-plate file whose plate is
    unknown) counts its first listing, as the inventory writers do.
    """
    bound = printed_bound(completed=False, snapshot=snapshot)
    progress = stop_progress(snapshot)
    if not bound.layer and progress is None:
        return None
    scale = max(0.0, min((progress or 0.0) / 100.0, 1.0))
    layer_grams: dict[int, float] = {}
    if bound.layer and layer_usage:
        try:
            layer_grams = partial_slot_grams(filament_usage, layer_usage, bound.layer)
        except Exception:
            logger.exception("Stopped print: the G-code timeline could not be read at layer %s", bound.layer)
            layer_grams = {}
    if progress is None and not layer_grams:
        return None
    grams: dict[int, float] = {}
    for usage in filament_usage:
        slot_id = usage.get("slot_id", 0)
        used_g = usage.get("used_g", 0) or 0
        if used_g <= 0 or slot_id in grams:
            continue
        grams[slot_id] = layer_grams[slot_id] if slot_id in layer_grams else used_g * scale
    return grams


async def settle_stopped_print(
    printer_manager,
    printer_id: int,
    archive_id: int | None,
    *,
    status: str | None,
    completion: CompletionSnapshot,
    expected_identity: str | None = None,
) -> dict[int, float] | None:
    """Write a stopped print's own weight to its archive; the slots' grams, or None when unchanged.

    A completed print leaves the archive as it is. An archive without its file keeps its weight but
    for a stop before its first layer (0 g) and keeps how far the print got for a late 3MF; a stop
    nothing locates keeps its weight and is passed over in the printer's counters. The cost recorded for the
    estimate scales with the weight; the inventory writers that run next replace it when the spools
    they charge carry prices. The share of the estimate is taken once: a second settle of the same
    end finds its progress kept and scales nothing again.
    """
    if archive_id is None or status not in STOPPED_STATUSES:
        return None

    from backend.app.core.config import settings as app_settings
    from backend.app.core.database import async_session
    from backend.app.services.print_file_analysis import get_print_file_analysis

    async with async_session() as db:
        row = (
            await db.execute(
                select(PrintArchive.file_path, PrintArchive.plate_index, PrintArchive.recovery_identity).where(
                    PrintArchive.id == archive_id
                )
            )
        ).one_or_none()
    if row is None:
        return None
    file_path, plate_index, identity = row
    if expected_identity is not None and identity != expected_identity:
        return None
    same_run = (
        PrintArchive.recovery_identity.is_(None) if identity is None else PrintArchive.recovery_identity == identity
    )
    progress = stop_progress(completion)
    if not file_path:
        # A file that lands later weighs the print by how far it got; one that stopped before its
        # first layer weighs 0 g with no file at all; one nothing locates adds nothing to the counters.
        async with async_session() as db:
            archive = (
                await db.execute(select(PrintArchive).where(PrintArchive.id == archive_id, same_run))
            ).scalar_one_or_none()
            if archive is not None:
                if progress is None:
                    await _pass_over(db, archive_id, printer_id)
                else:
                    archive.stopped_progress = progress
                    if progress == 0:
                        archive.filament_used_grams = 0.0
                await db.commit()
        if progress == 0:
            logger.info("Archive %s: stopped before its first layer; 0 g", archive_id)
        elif progress is None:
            logger.info("Archive %s: nothing locates where the print stopped, and no file weighs it", archive_id)
        else:
            logger.info("Archive %s: no file to weigh the stopped print by; the inventory's measure stands", archive_id)
        return None

    analysis = await get_print_file_analysis(
        printer_manager,
        printer_id,
        archive_id,
        app_settings.base_dir / file_path,  # SEC-PATH-OK: server-owned column (PrintArchive.file_path)
        plate_index,
        expected_identity=identity,
    )
    slots: dict[int, float] | None = None
    if analysis is not None and analysis.filament_usage:
        slots = stopped_slot_grams(analysis.filament_usage, analysis.layer_usage, completion)

    async with async_session() as db:
        archive = (
            await db.execute(select(PrintArchive).where(PrintArchive.id == archive_id, same_run))
        ).scalar_one_or_none()
        if archive is None:
            return None
        settled = archive.stopped_progress is not None
        if progress is not None:
            archive.stopped_progress = progress
        before = archive.filament_used_grams
        if slots is not None:
            grams = round(sum(slots.values()), 1)
        elif settled:
            # An earlier settle of this end took the share already.
            await db.commit()
            return None
        elif progress == 0:
            # It stopped before its first layer.
            grams = 0.0
        elif before and progress is not None:
            # The file's slots are unreadable: the print's progress of the whole estimate.
            grams = _share(before, progress)
        else:
            if progress is None:
                # The plate's estimate, or no figure at all: not what the print used.
                await _pass_over(db, archive_id, printer_id)
                logger.info("Archive %s: nothing locates where the print stopped; its weight stays", archive_id)
            else:
                logger.info("Archive %s: its file names no weight; the inventory's measure stands", archive_id)
            await db.commit()
            return None
        if grams == before:
            await db.commit()
            return slots
        if archive.cost is not None and before:
            archive.cost = round(archive.cost * grams / before, 2)
        archive.filament_used_grams = grams
        await db.commit()
    logger.info("Archive %s (%s): %s g -> %s g, the print's own weight", archive_id, status, before, grams)
    return slots


async def _pass_over(db, archive_id: int, printer_id: int) -> None:
    """A stop nothing locates adds nothing to its printer's counters, whatever weight it takes."""
    from backend.app.services import printer_counters

    await printer_counters.pass_over_print(db, archive_id, printer_id=printer_id)


def _share(grams: float, progress: float) -> float:
    return round(grams * max(0.0, min(progress / 100.0, 1.0)), 1)


def late_file_weight(
    *, status: str | None, stopped_progress: float | None, estimate: float | None, current: float | None
) -> float | None:
    """What a print weighs when its 3MF lands: the plate's estimate, or a stopped print's share of it.

    A print that stopped weighs the share of the estimate its end reached (``stopped_progress``);
    with that unknown, nothing locates where it stopped and the weight it has stays.
    """
    if status not in STOPPED_STATUSES:
        return estimate
    if not estimate or stopped_progress is None:
        return current
    return _share(estimate, stopped_progress)
