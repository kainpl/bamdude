"""A file sliced for one printer model goes to a printer of another only when that printer accepts it.

Every door that puts a captured file on a named printer asks here, with the model that file was
sliced for (upstream #2578, #3843): a printer runs whatever G-code it is sent, and another model's
G-code drives the toolhead where this one has no room. The queue's add, edit, bulk move and batch
edit, «Print now», «Reprint», a print of several copies, a project plan's enqueue, the bot and the
virtual printer all ask (``test_print_doors_ask_the_model.py`` keeps the list); the dispatch
preflight asks again at dispatch (``filament_routing.feed_preconditions``), which is what holds a
row that names such a printer from before. Rules that judge a model rather than a captured file
on a printer are their own: the AutoQueue's target model, the order plans' printer choice and the
version wizard (by the new version's library record).

The verdict is ``model_compatibility``'s — Bambu Studio's directed ``compatible_machine`` — against
the printer's effective model, so an upgrade kit counts. A file that names no model passes, and so
does one whose verdict is unknown: the preflight decides those with the printer's own report.
"""

from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.printer import Printer
from backend.app.services.printer_manager import printer_manager
from backend.app.utils.model_compatibility import model_compatibility


def check(file_model: str | None, printer_id: int, printer_model: str | None) -> None:
    """Refuse 400 when the printer cannot run the file."""
    if not file_model:
        return
    target = printer_manager.effective_model_for(printer_id, printer_model)
    if model_compatibility(file_model, target) == "incompatible":
        raise HTTPException(
            400, f"File was sliced for {file_model} and cannot be dispatched to a {printer_model or target} printer"
        )


async def ensure(db: AsyncSession, printer_id: int | None, file_model: str | None) -> None:
    """Refuse 400 when the printer cannot run the file; the printer's model is read here.

    ``printer_id`` None is a job for any printer of a model, which its own door asks.
    """
    if printer_id is None or not file_model:
        return
    check(file_model, printer_id, await db.scalar(select(Printer.model).where(Printer.id == printer_id)))
