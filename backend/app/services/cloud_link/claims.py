"""Which printers this farm has open from afar, for the portal to count by their serials.

A number typed on the printer's card proves nothing: a person can type any. It counts once the printer has
answered under it – the printer publishes only on the topic of its own serial, so one report on a connection
made with this number is the proof. It is kept (``cloud_link_printers.proven_serial``): after a start the list
is whole at once, with no printer on the line yet, or the portal would read it as «all of them taken off».

⚠️ The list is the only thing of this farm that carries a serial, and only inside a ``printer_claims`` frame.
Nothing here logs one.
"""

from __future__ import annotations

from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.cloud_link import CloudLinkPrinter
from backend.app.models.printer import Printer
from backend.app.services.cloud_link.schemas import PrinterClaim
from backend.app.services.cloud_link.store import mark_proven


class Connections(Protocol):
    def get_client(self, printer_id: int) -> Any | None: ...


async def collect(session: AsyncSession, manager: Connections) -> list[PrinterClaim]:
    """Printers a person opened that have answered under the number they have now.

    One switched off or in maintenance stays on the list, and keeps its place; an archived one is off it.
    """
    opened = (
        await session.execute(
            select(Printer.id, Printer.name, Printer.serial_number, CloudLinkPrinter.proven_serial)
            .join(CloudLinkPrinter, CloudLinkPrinter.printer_id == Printer.id)
            .where(Printer.archived.is_(False))
            .order_by(Printer.id)
        )
    ).all()
    proven = {row.id for row in opened if row.proven_serial == row.serial_number}
    answering = {
        row.id: row.serial_number
        for row in opened
        if row.id not in proven and _answers_under(manager.get_client(row.id), row.serial_number)
    }
    if answering:
        await mark_proven(session, answering)
    return [
        PrinterClaim(id=str(row.id), serial=row.serial_number, name=row.name)
        for row in opened
        if row.id in proven or row.id in answering
    ]


async def slot_words(session: AsyncSession) -> dict[int, str]:
    """Beside each opened printer: the portal's word for its place, or why there is none yet.

    ``unproven`` – not told to the portal, it has not answered under its number; ``waiting`` – the portal has not
    answered about it.
    """
    rows = await session.execute(
        select(Printer.id, Printer.serial_number, CloudLinkPrinter.proven_serial, CloudLinkPrinter.slot)
        .join(CloudLinkPrinter, CloudLinkPrinter.printer_id == Printer.id)
        .where(Printer.archived.is_(False))
    )
    return {row.id: "unproven" if row.proven_serial != row.serial_number else row.slot or "waiting" for row in rows}


def _answers_under(client: Any | None, serial: str) -> bool:
    return (
        client is not None
        and client.serial_number == serial
        and client.state.connected
        and client.report_messages_since_connect > 0
    )
