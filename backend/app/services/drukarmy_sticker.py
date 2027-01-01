"""A PrintArmy parcel sticker. One dispatch note, one sticker, however many boxes.

Use the recipient as issued. Only the product code and the report's display time
need a read of the take. Do not save a fresh address or advance any report.
"""

from datetime import timezone
from io import BytesIO
from typing import Never
from zoneinfo import ZoneInfo

from reportlab.lib.units import mm
from reportlab.lib.utils import simpleSplit
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.canvas import Canvas
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.drukarmy import DrukArmyReport, DrukArmyTake
from backend.app.models.stock_issue import StockIssue
from backend.app.services import (
    drukarmy,
    drukarmy_connection,
    drukarmy_reading,
    drukarmy_shipping,
    drukarmy_sync,
    label_gate,
)
from backend.app.services.drukarmy_connection import _refusal
from backend.app.services.label_barcode import QUIET_ZONE_MODULES, modules_for
from backend.app.services.label_renderer import _FONT_BOLD, _FONT_REGULAR


def _refuse_conflict() -> Never:
    raise _refusal(409, "drukarmy_sticker_conflict", "Check the report and waybill against the dispatch note.")


async def sticker(db: AsyncSession, report_id: int, *, dpi: int) -> bytes:
    row = await db.get(DrukArmyReport, report_id)
    if row is None or row.issue_id is None:
        raise _refusal(404, "drukarmy_sticker_missing", "No dispatch note for this report.")
    take = await db.get(DrukArmyTake, row.take_id)
    note = await db.get(StockIssue, row.issue_id)
    waybill = drukarmy_shipping.key(note.waybill if note else None, "np")
    if (
        take is None
        or take.da_id is None
        or take.project_id is None
        or note is None
        or note.project_id != take.project_id
        or row.state != "there"
        or row.method != "np"
        or row.da_id is None
        or waybill != drukarmy_shipping.key(row.da_waybill, "np")
        or not waybill.isascii()
        or not waybill.isdigit()
        or len(waybill) != 14
    ):
        _refuse_conflict()
    if not (note.recipient_name and note.recipient_phone and note.delivery_details):
        raise _refusal(409, "drukarmy_sticker_address", "The dispatch note needs a recipient, phone and address.")
    if await drukarmy_sync.held(db):
        raise _refusal(409, "drukarmy_sync_held", "PrintArmy synchronisation is held after a restore.")
    user = await drukarmy_sync.taker(db, take)
    if user is None:
        raise drukarmy_sync.disconnected()
    number = take.da_id

    async def read(token: str) -> drukarmy_reading.TakeFacts:
        return drukarmy_reading.take_facts(await drukarmy.take_by_id(token, number))

    _, facts = await drukarmy_connection.ask(db, user, read)
    parcel = next((p for p in facts.parcels or () if p.number == row.da_id), None)
    if (
        facts.take_id != number
        or facts.request_id != take.request_id
        or parcel is None
        or parcel.method != "np"
        or drukarmy_shipping.key(parcel.waybill, "np") != waybill
        or parcel.created_at is None
    ):
        _refuse_conflict()
    # A later quality assessment may change quantity_sent. The note's batch stays the same.
    when = parcel.created_at.replace(tzinfo=timezone.utc).astimezone(ZoneInfo("Europe/Kyiv"))
    return await label_gate.draw(
        render_sticker,
        take.request_id,
        facts.code,
        row.quantity,
        when.strftime("%H:%M %d.%m.%y"),
        note.recipient_name,
        note.recipient_phone,
        note.delivery_details,
        waybill,
        dpi,
    )


def render_sticker(
    request_id: int, code: str, quantity: int, when: str, name: str, phone: str, address: str, waybill: str, dpi: int
) -> bytes:
    """101 mm square. Centre bars on a whole-dot grid at the selected resolution."""
    size = 101 * mm
    width = size - 10 * mm
    out = BytesIO()
    pdf = Canvas(out, pagesize=(size, size), invariant=1)
    pdf.setTitle("PrintArmy")
    if _FONT_BOLD == "Helvetica-Bold":
        raise _refusal(503, "drukarmy_sticker_font", "The sticker needs the bundled Cyrillic font.")

    def line(value: str, y: float, points: float, font: str = _FONT_BOLD) -> None:
        pdf.setFont(font, points)
        pdf.drawCentredString(size / 2, y, value)

    def clean(value: str) -> str:
        return " ".join(value.split())

    for points in range(20, 10, -1):
        headings = (f"Пластик {request_id}", f"{clean(code)} {quantity}шт")
        if all(stringWidth(value, _FONT_BOLD, points) <= width for value in headings):
            line(headings[0], 90 * mm, points)
            line(headings[1], 82 * mm, points)
            break
    else:
        raise _refusal(422, "drukarmy_sticker_size", "The product code does not fit the sticker.")
    line(when, 76 * mm, 11, _FONT_REGULAR)
    for points in range(14, 8, -1):
        lines = simpleSplit(f"{clean(name)} {clean(phone)}", _FONT_BOLD, points, width)
        lines += simpleSplit(clean(address), _FONT_BOLD, points, width)
        step = points * 1.19
        if len(lines) * step <= 33 * mm and all(stringWidth(s, _FONT_BOLD, points) <= width for s in lines):
            for index, value in enumerate(lines):
                line(value, 55 * mm + ((len(lines) - 1) / 2 - index) * step, points)
            break
    else:
        raise _refusal(422, "drukarmy_sticker_size", "The recipient details do not fit the sticker.")

    bars = modules_for(waybill)
    dot = 72 / dpi
    module = int(width / dot / (len(bars) + 2 * QUIET_ZONE_MODULES)) * dot
    left = round((size - len(bars) * module) / (2 * dot)) * dot
    for index, bit in enumerate(bars):
        if bit == "1":
            pdf.rect(left + index * module, 13 * mm, module, 21 * mm, fill=1, stroke=0)
    line(waybill, 5 * mm, 16, _FONT_REGULAR)
    pdf.save()
    return out.getvalue()
