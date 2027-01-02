"""Private PDFs of a dispatch note. Only server renderers can write a version."""

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.drukarmy import DrukArmyReport
from backend.app.models.stock_issue import ParcelDocument, StockIssue
from backend.app.services import drukarmy_shipping, drukarmy_sticker
from backend.app.services.drukarmy_connection import _refusal

STICKER = "drukarmy"


async def _issue(db: AsyncSession, report_id: int) -> tuple[StockIssue, DrukArmyReport]:
    row = (
        await db.execute(
            select(StockIssue, DrukArmyReport)
            .join(DrukArmyReport, DrukArmyReport.issue_id == StockIssue.id)
            .where(DrukArmyReport.id == report_id)
            .execution_options(populate_existing=True)
        )
    ).first()
    if not row:
        raise _refusal(404, "parcel_document_missing", "No dispatch note for this report.")
    return row[0], row[1]


def current(doc: ParcelDocument, issue: StockIssue, report: DrukArmyReport) -> bool:
    return doc.invalidated_at is None and _matches(issue, report, doc.waybill)


def _matches(issue: StockIssue, report: DrukArmyReport, expected: str) -> bool:
    return (
        report.state == "there"
        and report.method == "np"
        and drukarmy_shipping.key(issue.waybill, "np") == expected == drukarmy_shipping.key(report.da_waybill, "np")
    )


async def versions(db: AsyncSession, report_id: int):
    issue, report = await _issue(db, report_id)
    docs = await db.scalars(
        select(ParcelDocument).where(ParcelDocument.issue_id == issue.id).order_by(ParcelDocument.id.desc())
    )
    return [
        {
            "id": doc.id,
            "kind": doc.kind,
            "place": doc.place or None,
            "version": doc.version,
            "created_at": doc.created_at,
            "current": current(doc, issue, report),
        }
        for doc in docs
    ]


async def read(db: AsyncSession, report_id: int, document_id: int) -> bytes:
    issue, _ = await _issue(db, report_id)
    content = await db.scalar(
        select(ParcelDocument.content).where(ParcelDocument.id == document_id, ParcelDocument.issue_id == issue.id)
    )
    if content is None:
        raise _refusal(404, "parcel_document_missing", "No such document for this report.")
    return content


async def save_sticker(db: AsyncSession, report_id: int, *, expected: str) -> int:
    issue, report = await _issue(db, report_id)
    expected = drukarmy_shipping.key(expected, "np")
    if not _matches(issue, report, expected):
        raise _refusal(409, "parcel_changed", "The waybill changed. Refresh the order.")
    issue_id = issue.id
    family = (ParcelDocument.issue_id == issue_id, ParcelDocument.kind == STICKER, ParcelDocument.place == 0)
    previous = await db.scalar(select(ParcelDocument).where(*family).order_by(ParcelDocument.version.desc()).limit(1))
    if previous and current(previous, issue, report):
        return previous.id
    # No row lock during the network read. Recheck both sides after it.
    pdf = await drukarmy_sticker.sticker(db, report_id, dpi=203)
    await db.scalar(select(StockIssue.id).where(StockIssue.id == issue_id).with_for_update())
    issue, report = await _issue(db, report_id)
    if issue.id != issue_id or not _matches(issue, report, expected):
        raise _refusal(409, "parcel_changed", "The waybill changed. Refresh the order.")
    latest = await db.scalar(select(ParcelDocument).where(*family).order_by(ParcelDocument.version.desc()).limit(1))
    if latest and current(latest, issue, report):
        return latest.id
    doc = ParcelDocument(
        issue_id=issue_id,
        kind=STICKER,
        place=0,
        version=latest.version + 1 if latest else 1,
        waybill=expected,
        content=pdf,
    )
    db.add(doc)
    try:
        await db.flush()
        number = doc.id
        await db.commit()
    except IntegrityError:
        await db.rollback()
        existing = await db.scalar(
            select(ParcelDocument).where(
                *family, ParcelDocument.waybill == expected, ParcelDocument.invalidated_at.is_(None)
            )
        )
        if existing:
            return existing.id
        raise
    return number
