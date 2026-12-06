"""A client that names a printer by its immutable identity is never served, nor obeyed by, a printer that took its id.

OrcaBamDude sends ``X-BamDude-Printer-Identity`` (the printer's ``connector_identity``) with every request about a
printer it chose: its camera, and what the slicer's Device tab asks of it (light, temperatures, pause, K profiles…).
A printer number is not handed out again (m262), but a restored older copy and a number past 2³¹ − 1 are outside
that guarantee; a command meant for a deleted printer must not reach the one that took its number. The header is
optional: without it nothing is checked, and a person's browser never sends it.
"""

from fastapi import HTTPException, Request
from sqlalchemy import select

PRINTER_IDENTITY_HEADER = "X-BamDude-Printer-Identity"


def printer_gone() -> HTTPException:
    from backend.app.services.connector_submissions import PRINTER_GONE

    return HTTPException(status_code=404, detail={"error": "printer_not_found", "message": PRINTER_GONE})


def check_loaded_printer(request: Request, printer) -> None:
    """For a route that has loaded the printer already."""
    identity = request.headers.get(PRINTER_IDENTITY_HEADER)
    if identity is not None and identity != printer.connector_identity:
        raise printer_gone()


async def printer_identity_matches(request: Request) -> None:
    """A router's dependency: the path's ``printer_id`` must be the printer the header names, when it names one.

    Reads the one column in a session of its own, closed before the route runs (no request transaction).
    """
    identity = request.headers.get(PRINTER_IDENTITY_HEADER)
    raw_id = request.path_params.get("printer_id")
    if identity is None or raw_id is None:
        return
    try:
        printer_id = int(raw_id)
    except (TypeError, ValueError):
        return  # the route's own validation answers a malformed id
    from backend.app.core import database
    from backend.app.models.printer import Printer

    async with database.async_session() as db:
        stored = await db.scalar(select(Printer.connector_identity).where(Printer.id == printer_id))
    if stored is None or stored != identity:
        raise printer_gone()
