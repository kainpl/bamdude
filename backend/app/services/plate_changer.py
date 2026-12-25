"""A swap printer's plate changer: how many plates it has left (upstream #3575, G02 N14).

The count's one writer. A printer in Swap mode with a plate capacity set spends one plate on every
plate change (owner, 2026-12-14: "any execution of change_table counts the plate as changed"):

* every send of our ``change_table`` macro -- the completion's, the reconcile's owed one, a person's
  run of it from the printer card -- counted once the command may leave, whatever its answer: a
  command that may have run may have taken a plate;
* every run whose file's own swap sequence cleared the plate (``swap_terminal.baked_clears``), the
  same change made by the file instead of our macro.

A printer outside Swap mode neither counts nor shows a count, whatever is stored. Once none is
left the printer takes no work: AutoQueue passes it over as it does a halted queue and never wakes
it, its own queue waits («Plate changer empty»), a direct print is refused at its door, and no dispatch starts on
it -- until a person
refills the changer, empties its bin and resets the count (:func:`refill`). A count that could not
be booked reads as empty until it is reset: a plate changer with no plate left can damage the
printer.

Upstream counts a completed print whose plate nobody confirms; here a plate change is the event,
and it is counted where it happens -- while the run still holds its queue row, so no queue pass can
dispatch on the old count (upstream's "count pending" mark has nothing to cover).
"""

from __future__ import annotations

import logging

from sqlalchemy import select, update

from backend.app.models.printer import Printer

logger = logging.getLogger(__name__)

#: The queue's wait, AutoQueue's refusal and the dispatch's deferral: one code.
EMPTY = "plate_changer_empty"
#: What spent a plate, for the log.
CAUSE_CHANGE_TABLE = "change_table"
CAUSE_BAKED = "baked_sequence"
CAUSE_MANUAL = "manual_change_table"

# Printers whose count could not be booked: they read as empty until a person resets the count.
_count_unknown: set[int] = set()


def counts(printer) -> bool:
    """Whether this printer counts plates: in Swap mode with a capacity set."""
    return bool(getattr(printer, "swap_mode_enabled", False)) and getattr(printer, "plate_capacity", None) is not None


def is_empty(printer) -> bool:
    """Whether this printer takes no work for want of a plate: it counts, and has none left or a count nobody
    knows. Reads the row's own columns -- no query."""
    return reads_empty(
        printer.id,
        getattr(printer, "swap_mode_enabled", False),
        getattr(printer, "plate_capacity", None),
        getattr(printer, "plates_remaining", None),
    )


def reads_empty(printer_id: int, swap_mode_enabled, plate_capacity, plates_remaining) -> bool:
    """:func:`is_empty` from the columns themselves, for a reader that selected them by name."""
    if not swap_mode_enabled or plate_capacity is None:
        return False
    return plates_remaining is None or plates_remaining <= 0 or printer_id in _count_unknown


def is_count_unknown(printer_id: int) -> bool:
    return printer_id in _count_unknown


def forget_printer(printer_id: int) -> None:
    _count_unknown.discard(printer_id)


async def empty_printer_ids(db, printer_ids=None) -> set[int]:
    """The printers (of ``printer_ids``, or all) that take no work for want of a plate."""
    query = select(Printer.id, Printer.swap_mode_enabled, Printer.plate_capacity, Printer.plates_remaining).where(
        Printer.swap_mode_enabled.is_(True), Printer.plate_capacity.is_not(None)
    )
    if printer_ids is not None:
        ids = list(printer_ids)
        if not ids:
            return set()
        query = query.where(Printer.id.in_(ids))
    return {row.id for row in (await db.execute(query)).all() if is_empty(row)}


async def refusal(db, printer_id: int) -> str | None:
    """:data:`EMPTY` when the printer takes no work for want of a plate, read fresh -- the dispatch's last word."""
    return EMPTY if await empty_printer_ids(db, [printer_id]) else None


def apply_edit(printer, update_data: dict) -> tuple[bool, int | None]:
    """Take a printer edit's capacity and count out of ``update_data`` and write them (upstream #3575's rules).

    Returns ``(reset, clamp_to)``: ``reset`` -- a person set the count (a new capacity or an explicit number of
    plates left), so an unknown count is trusted again; ``clamp_to`` -- the capacity the stored count must not
    exceed, clamped in SQL by :func:`clamp`, since a plate change finishing meanwhile may count down. Raises
    ``ValueError`` before writing anything when the plates left exceed the capacity. The display flag stays in
    ``update_data`` (an explicit null dropped: the column is NOT NULL).
    """
    if update_data.get("plate_changer_show_count", True) is None:
        update_data.pop("plate_changer_show_count")
    if "plate_capacity" not in update_data and "plates_remaining" not in update_data:
        return False, None
    before = printer.plate_capacity
    capacity = update_data.pop("plate_capacity", printer.plate_capacity)
    sent_remaining = update_data.pop("plates_remaining", None)
    clamp_to = None
    remaining = printer.plates_remaining
    if capacity is None:
        remaining = None
    elif sent_remaining is not None:
        if sent_remaining > capacity:
            raise ValueError("plates_remaining cannot exceed plate_capacity")
        remaining = sent_remaining
    elif printer.plate_capacity is None or printer.plates_remaining is None:
        # Just turned on: the changer starts full.
        remaining = capacity
    else:
        # An explicit null with a capacity set means "unchanged", never NULL.
        clamp_to = capacity
    # The edit dialog repeats the unchanged capacity on every save (a rename): that is no reset.
    reset = capacity != before or sent_remaining is not None
    printer.plate_capacity = capacity
    if clamp_to is None:
        printer.plates_remaining = remaining
    return reset, clamp_to


async def clamp(db, printer_id: int, capacity: int) -> None:
    """The stored count never above ``capacity``; flushes, the caller commits."""
    await db.execute(
        update(Printer)
        .where(Printer.id == printer_id, Printer.plates_remaining > capacity)
        .values(plates_remaining=capacity)
        .execution_options(synchronize_session=False)
    )


def after_reset(printer_id: int) -> None:
    """A person set the count (refill, a capacity or a number of plates left): trust the stored value again, and
    let the scheduler look at the job that waited for it now."""
    from backend.app.services.print_scheduler import scheduler

    _count_unknown.discard(printer_id)
    scheduler.wake()


def refill(printer) -> None:
    """The changer was refilled and its bin emptied: full again. The caller commits, then calls
    :func:`after_reset` and :func:`broadcast`."""
    printer.plates_remaining = printer.plate_capacity


async def broadcast(printer_id: int, remaining: int | None, capacity: int | None) -> None:
    from backend.app.core.websocket import ws_manager

    try:
        await ws_manager.send_printer_plates_changed(printer_id, remaining, capacity)
    except Exception:  # noqa: BLE001 -- the count is booked; a missed push is refreshed by the next read
        logger.warning("Plate changer count broadcast failed for printer %s", printer_id, exc_info=True)


async def spend_plate(printer_id: int, *, cause: str) -> None:
    """One plate of this printer's changer is gone (a plate change happened or may have).

    Nothing for a printer that does not count (no Swap mode, no capacity) or one already at zero. One atomic
    statement: two changes ending together cannot read the same count, and it never goes below zero. Never
    raises: a counting problem cannot break the completion. A count that cannot be booked reads as empty until
    a person resets it (:func:`_fail_closed`).
    """
    from backend.app.core.database import async_session

    try:
        async with async_session() as db:
            row = (
                await db.execute(
                    update(Printer)
                    .where(
                        Printer.id == printer_id,
                        Printer.swap_mode_enabled.is_(True),
                        Printer.plate_capacity.is_not(None),
                        Printer.plates_remaining > 0,
                    )
                    .values(plates_remaining=Printer.plates_remaining - 1)
                    .returning(Printer.name, Printer.plate_capacity, Printer.plates_remaining)
                    .execution_options(synchronize_session=False)
                )
            ).first()
            await db.commit()
    except Exception:  # noqa: BLE001 -- see the docstring
        logger.exception("Plate changer count not booked for printer %s (%s)", printer_id, cause)
        await _fail_closed(printer_id)
        return
    if row is None:
        return
    name, capacity, remaining = row
    logger.info("Printer %s: plate changer %s/%s after %s", printer_id, remaining, capacity, cause)
    await broadcast(printer_id, remaining, capacity)
    if remaining == 0:
        logger.info("Printer %s (%s) used its last plate (capacity %s)", printer_id, name, capacity)
        await _announce_empty(printer_id, name, capacity, count_unknown=False)


async def _announce_empty(printer_id: int, name: str, capacity: int, *, count_unknown: bool) -> None:
    from backend.app.core.database import async_session
    from backend.app.services.notification_service import notification_service

    try:
        async with async_session() as db:
            await notification_service.on_plate_changer_empty(
                printer_id, name, capacity, db, count_unknown=count_unknown
            )
    except Exception:  # noqa: BLE001 -- the count stands; a lost notice is logged
        logger.exception("Plate changer empty notification failed for printer %s", printer_id)


async def _fail_closed(printer_id: int) -> None:
    """The count could not be booked: the printer reads as empty until a person resets it -- in memory at once,
    and persisted as 0 when the database lets us, so it survives a restart."""
    from backend.app.core.database import async_session

    _count_unknown.add(printer_id)
    logger.error(
        "Printer %s: plate changer count could not be booked -- treated as empty until it is reset", printer_id
    )
    try:
        async with async_session() as db:
            await db.execute(
                update(Printer)
                .where(Printer.id == printer_id, Printer.plate_capacity.is_not(None))
                .values(plates_remaining=0)
                .execution_options(synchronize_session=False)
            )
            await db.commit()
    except Exception:  # noqa: BLE001 -- the memory mark holds it meanwhile
        logger.exception("Plate changer of printer %s could not be zeroed", printer_id)
    try:
        async with async_session() as db:
            row = (
                await db.execute(
                    select(Printer.name, Printer.plate_capacity, Printer.swap_mode_enabled).where(
                        Printer.id == printer_id
                    )
                )
            ).first()
    except Exception:  # noqa: BLE001
        logger.exception("Plate changer of printer %s could not be read for its notice", printer_id)
        return
    if row is None or row.plate_capacity is None or not row.swap_mode_enabled:
        return
    await broadcast(printer_id, 0, row.plate_capacity)
    # Not the "all plates used" text: nobody knows how many are left.
    await _announce_empty(printer_id, row.name, row.plate_capacity, count_unknown=True)
