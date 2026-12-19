"""Accessories with a serial follow the printers' module reports (spec equipment-wear §2).

A report is the answer to a ``get_version`` BamDude asked in the printer's current connection
(``bambu_mqtt.ModuleReport``): asked at every connect and every :data:`REQUEST_INTERVAL_SECONDS`
by the task :func:`start` runs. :func:`on_report` keeps each printer's latest report in this
process and hands the stock writer (``spare_parts_stock.report_apply``) the serials another
printer's current report names too -- those move nothing, and both printers carry the «conflict»
mark until one report stops naming it -- a serial newly contested asks the other printer for a
fresh report at once (:func:`_ask_again`), so a move between printers is settled by the next answer
rather than the next interval. An accessory standing here goes back to stock only when two
reports in a row do not name it (an answer may come before a unit is up: an incomplete one changes
nothing). A disconnect forgets the printer's report (:func:`forget`): no report, nothing changes. Reports are applied one at a time, so two printers' answers never
judge a serial against each other's half-applied state.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from backend.app.utils.accessory_serial import normalise_serial

logger = logging.getLogger(__name__)

#: How often a connected printer is asked for its modules after its connect's own request.
REQUEST_INTERVAL_SECONDS = 600


@dataclass(frozen=True)
class AccessoryMarks:
    """A printer's marks from its current report: serials another printer's report names too, and
    serials no live instance has (retired or never received) -- «unaccounted accessory»."""

    conflicts: list[str]
    unaccounted: list[str]


#: Each printer's latest report in this process: the serials it named.
_named: dict[int, frozenset[str]] = {}
_unaccounted: dict[int, tuple[str, ...]] = {}
#: The serials standing on each printer that its latest report did not name.
_absent: dict[int, frozenset[str]] = {}
#: The serials each printer's latest report shared with another printer's.
_contested: dict[int, frozenset[str]] = {}
_apply_lock = asyncio.Lock()
_task: asyncio.Task | None = None


def _ask_again(printer_id: int, serials: frozenset[str]) -> None:
    """Ask every other printer whose report names one of ``serials`` for a fresh report."""
    from backend.app.services.printer_manager import printer_manager

    for other, named in list(_named.items()):
        if other == printer_id or not named & serials:
            continue
        client = printer_manager.get_client(other)
        if client is not None:
            try:
                client.request_version()
            except Exception as e:  # noqa: BLE001 -- the interval asks again
                logger.debug("Printer %s module request not sent: %s", other, e)


def _named_elsewhere(printer_id: int) -> frozenset[str]:
    others: set[str] = set()
    for other, serials in _named.items():
        if other != printer_id:
            others |= serials
    return frozenset(others)


async def on_report(printer_id: int, report, life) -> None:
    """Apply ``printer_id``'s module report, its session's record ``life`` proved before the writes."""
    from backend.app.core.database import async_session
    from backend.app.services import life_reminders, spare_parts_stock
    from backend.app.services.printer_manager import printer_manager

    serials = frozenset(serial for module in report.modules if (serial := normalise_serial(module.serial)))
    async with _apply_lock:
        _named[printer_id] = serials
        contested = serials & _named_elsewhere(printer_id)
        # Only a newly contested serial asks: two printers that keep naming it ask each other once.
        newly = contested - _contested.get(printer_id, frozenset())
        _contested[printer_id] = contested
        if newly:
            _ask_again(printer_id, newly)
        try:
            async with async_session() as db:
                outcome = await spare_parts_stock.report_apply(
                    db,
                    printer_id=printer_id,
                    report=report,
                    contested=contested,
                    absent_before=_absent.get(printer_id, frozenset()),
                    record_holds=lambda: printer_manager.life_holds(printer_id, life),
                )
                waiting = spare_parts_stock.needs_action_noted(db)
                await db.commit()
            await life_reminders.announce_needs_action(waiting)
        except Exception as e:  # noqa: BLE001 -- the next report applies again
            logger.warning("Printer %s module report not applied: %s", printer_id, e)
            return
        if outcome.applied:
            _unaccounted[printer_id] = outcome.unaccounted
            _absent[printer_id] = outcome.absent
        else:
            # Switched off, or the record is gone: this report marks nothing and contests nothing.
            forget(printer_id)


def forget(printer_id: int) -> None:
    """The printer has no current report (disconnected, deleted): its serials contest nothing."""
    _named.pop(printer_id, None)
    _unaccounted.pop(printer_id, None)
    _absent.pop(printer_id, None)
    _contested.pop(printer_id, None)


def marks(printer_id: int) -> AccessoryMarks:
    serials = _named.get(printer_id, frozenset())
    return AccessoryMarks(
        conflicts=sorted(serials & _named_elsewhere(printer_id)),
        unaccounted=list(_unaccounted.get(printer_id, ())),
    )


async def _ask_every_printer() -> None:
    from backend.app.services.printer_manager import printer_manager

    while True:
        await asyncio.sleep(REQUEST_INTERVAL_SECONDS)
        for printer_id in list(printer_manager._clients):
            client = printer_manager.get_client(printer_id)
            if client is not None:
                try:
                    client.request_version()
                except Exception as e:  # noqa: BLE001 -- one printer's failure asks the rest anyway
                    logger.debug("Printer %s module request not sent: %s", printer_id, e)


def start() -> None:
    """The periodic request; cancelled by :func:`stop` at shutdown."""
    global _task
    if _task is None or _task.done():
        _task = asyncio.get_running_loop().create_task(_ask_every_printer(), name="accessory-reports")


async def stop() -> None:
    global _task
    task, _task = _task, None
    if task is not None and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
