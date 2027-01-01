"""Explicit print plans. Only saved server-generated stickers and flattened carrier pages qualify."""

from io import BytesIO
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas
from sqlalchemy import select

from backend.app.models.drukarmy import DrukArmyReport
from backend.app.models.stock_issue import NpBooking, ParcelDocument, StockIssue
from backend.app.services import label_gate, label_picture, np_markings, parcel_documents

SIZES = {"101": (101, 101), "A4": (210, 297), "A3": (297, 420)}


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["drukarmy", "nova_poshta"]
    per_place: bool = True
    copies: int = Field(default=1, ge=1, le=10)
    sheet: Literal["101", "A4", "A3"] = "101"
    landscape: bool = False
    grid: bool = True
    destination: str = Field(default="PDF", min_length=1, max_length=64)

    @model_validator(mode="after")
    def every_marking(self):
        if self.kind == "nova_poshta" and not self.per_place:
            raise ValueError("Every box has a different carrier marking")
        return self

    def size(self):
        wh = SIZES[self.sheet]
        return wh[::-1] if self.landscape else wh


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=60)
    rules: list[Rule] = Field(max_length=10)


class Preferences(BaseModel):
    profiles: list[Profile] = Field(max_length=20)

    @model_validator(mode="after")
    def unique(self):
        if len({p.name.casefold() for p in self.profiles}) != len(self.profiles):
            raise ValueError("Choose distinct profile names")
        return self


class PrintRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rule: Rule
    waybill: str = Field(pattern=r"^[0-9]{14}$")
    place: int | None = Field(None, ge=1, le=1000)


async def batch(db, user, issue_id, body):
    note = await db.get(StockIssue, issue_id)
    if not note or note.waybill != body.waybill:
        raise HTTPException(409, "Refresh the dispatch note.")
    rule = body.rule
    booking = await db.get(NpBooking, issue_id)
    places = booking.places if booking else sum(g["count"] for g in (note.packing or {}).get("groups", [])) or 1
    if body.place and body.place > places:
        raise HTTPException(422, "Unknown place.")
    count = places if rule.per_place and not body.place else 1
    if count * rule.copies > 100:
        raise HTTPException(422, "Select fewer copies or a single place.")
    stmt = select(ParcelDocument).where(
        ParcelDocument.issue_id == issue_id,
        ParcelDocument.waybill == body.waybill,
        ParcelDocument.invalidated_at.is_(None),
    )
    if rule.kind == np_markings.KIND:
        row = await np_markings.confirmed(db, user, issue_id)
        stmt = np_markings.current(row).where(ParcelDocument.place > 0)
        if body.place:
            stmt = stmt.where(ParcelDocument.place == body.place)
    else:
        report = await db.scalar(
            select(DrukArmyReport).where(
                DrukArmyReport.issue_id == issue_id,
                DrukArmyReport.state == "there",
                DrukArmyReport.da_waybill == body.waybill,
            )
        )
        if not report:
            raise HTTPException(409, "A confirmed PrintArmy sticker is required.")
        stmt = stmt.where(ParcelDocument.kind == parcel_documents.STICKER, ParcelDocument.place == 0)
    rows = (
        await db.execute(
            stmt.with_only_columns(ParcelDocument.place, ParcelDocument.content).order_by(ParcelDocument.place)
        )
    ).all()
    expected = ([body.place] if body.place else list(range(1, places + 1))) if rule.kind == np_markings.KIND else [0]
    if [r.place for r in rows] != expected:
        raise HTTPException(409, "Save all required documents first.")
    return [r.content for r in rows] * (count if rule.kind == parcel_documents.STICKER else 1)


def sheet(rule: Rule, docs: list[bytes]):
    width, height = rule.size()
    cols, rows = (max(1, int((v - 8) // 100)) if rule.grid else 1 for v in (width, height))
    # Keep labels square, in physical units. Never stretch a barcode to fill A4.
    side = 101 if rule.sheet == "101" else 100
    out = BytesIO()
    pdf = Canvas(out, pagesize=(width * mm, height * mm), invariant=1)
    number = 0
    previous = None
    for doc in docs:
        if doc is not previous:
            image = ImageReader(label_picture.parcel_image(doc, 300))
            previous = doc
        for _ in range(rule.copies):
            cell = number % (cols * rows)
            if number and not cell:
                pdf.showPage()
            x = (width - cols * side) / 2 + (cell % cols) * side
            y = height - (height - rows * side) / 2 - (1 + cell // cols) * side
            pdf.drawImage(image, x * mm, y * mm, side * mm, side * mm, preserveAspectRatio=True, anchor="c")
            number += 1
    pdf.save()
    return out.getvalue()


async def export(db, user, issue_id, body):
    docs = await batch(db, user, issue_id, body)
    return await label_gate.draw(sheet, body.rule, docs)
