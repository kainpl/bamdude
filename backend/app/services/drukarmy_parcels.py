"""What a page is told of the parcels of a take (spec drukarmy-shipping, §1, §3, §5, §10–§11): where each stands,
why it does not go, and what this reader may do about it. From what is kept: nothing is asked for or written.

A parcel is a dispatch note with units of the take's product, reported or not, or a report made on DrukArmy's site
that the order does not count. A take without a live order has only the reports that did not go: :func:`strip`.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.permissions import Permission
from backend.app.i18n.api_errors import refusal_language, translate_sentence
from backend.app.models.drukarmy import FINISHED_REPORTS, DrukArmyProduct, DrukArmyReport, DrukArmyTake
from backend.app.models.project import Project
from backend.app.models.stock_issue import StockIssue
from backend.app.models.user import User
from backend.app.schemas.drukarmy import (
    DrukArmyAskedReport,
    DrukArmyNoteRef,
    DrukArmyPhotoOut,
    DrukArmyShipment,
    DrukArmyShipping,
    DrukArmyUnorderedTake,
)
from backend.app.services import drukarmy_photos, drukarmy_reports, drukarmy_takes
from backend.app.services.drukarmy_connection import WAYBILL_TAKEN
from backend.app.services.drukarmy_shipping import key, waybill
from backend.app.services.entity_codes import code_for

_TAKE_PAGE = "https://app.drukarmy.org.ua/my-tasks/details/{}"
_WAYS = ("np", "datn")


def _ships(reader: User) -> bool:
    return reader.has_permission(Permission.ORDERS_UPDATE) and reader.has_permission(Permission.STOCK_MOVE)


async def of_order(
    db: AsyncSession, row: DrukArmyTake, reader: User, *, product_id: int | None, connected: bool
) -> dict[str, Any]:
    """The parcels of an order's take: the fields of ``DrukArmyOrder`` that are about them."""
    why_not = None if connected else "not_connected"
    if row.da_state in ("application", "rejected"):
        why_not = "not_accepted"
    order = await db.get(Project, row.project_id, populate_existing=True)
    # Under None – the free ones, videos among them; those of a test print are shown with it.
    photos: dict[int | None, list[DrukArmyPhotoOut]] = defaultdict(list)
    for photo in await drukarmy_photos.of_order(db, row.project_id):
        if photo.sample_id is None:
            photos[photo.report_id].append(photo)
    shipments, unreported = [], []
    notes = await _notes(db, row.project_id, product_id)
    asked = await _asked_about(db, [report for _, report, _ in notes if report is not None])
    held = await drukarmy_reports.waiting_for_waybill(db, (r for _, r, _ in notes if r))
    previous = await drukarmy_reports.previous_dispatches(db, row)
    for issue, report, units in notes:
        if issue.id in previous and (report is None or report.state == "dropped"):
            continue
        if report is None or report.state == "dropped":
            report = None
            unreported.append((issue, units))
        actions = _of_a_note(issue, report, reader, why_not=why_not)
        pictures = photos[report.id] if report is not None else []
        shipment = _shipment(report, issue, units, actions=actions, photos=pictures, asked=asked)
        shipment.waiting_for_waybill = issue.id in held
        shipments.append(shipment)
    elsewhere = {*asked, *(row.counted or ())}  # the question names it, or the order was made without it
    for report in await drukarmy_reports.of_take(db, row.da_id):
        if not drukarmy_reports.of_the_site(report) or report.da_id in elsewhere:
            continue
        may_be, actions = [], []
        if _ships(reader):
            may_be = [_named(issue) for issue, units in unreported if units == report.quantity]
            actions = (["issue"] if order.status == "active" else []) + (["note"] if may_be else [])
        shipments.append(_shipment(report, None, report.quantity, actions=actions, may_be=may_be))
    return {
        "take_url": _TAKE_PAGE.format(row.da_id) if row.user_id == reader.id else None,
        "shipments": shipments,
        "photos": photos[None],
        "shipping": await _shipping(db, row, reader, product_id, why_not) if _ships(reader) else None,
    }


async def _notes(
    db: AsyncSession, project_id: int, product_id: int | None
) -> Sequence[tuple[StockIssue, DrukArmyReport | None, int]]:
    """The dispatch notes of an order with something to report or a report, with how many units each has."""
    units = drukarmy_reports.units_in_note(product_id)
    rows = await db.execute(
        select(StockIssue, DrukArmyReport, units)
        .outerjoin(DrukArmyReport, DrukArmyReport.issue_id == StockIssue.id)
        .where(StockIssue.project_id == project_id, or_(units > 0, DrukArmyReport.state != "dropped"))
        .order_by(StockIssue.id)
        .execution_options(populate_existing=True)
    )
    return rows.tuples().all()


async def _asked_about(db: AsyncSession, reports: Iterable[DrukArmyReport]) -> dict[int, DrukArmyReport]:
    """The reports made on the site that a person is asked about, by their numbers there."""
    numbers = {report.asks for report in reports if report.asks is not None}
    rows = await db.scalars(select(DrukArmyReport).where(DrukArmyReport.da_id.in_(numbers)))
    return {row.da_id: row for row in rows}


def _named(issue: StockIssue) -> DrukArmyNoteRef:
    return DrukArmyNoteRef(issue_id=issue.id, issue_code=code_for("dispatch_note", issue.id))


def _shipment(
    report: DrukArmyReport | None,
    issue: StockIssue | None,
    units: int,
    *,
    actions: Sequence[str],
    photos: Sequence[DrukArmyPhotoOut] = (),
    may_be: Sequence[DrukArmyNoteRef] = (),
    asked: Mapping[int, DrukArmyReport] | None = None,
) -> DrukArmyShipment:
    """``report`` – None too when nobody is to report it; ``asked`` – what its question is about."""
    said: dict[str, Any] = {"quantity": units, "state": "none"}
    if report is not None:
        sent = report.da_quantity if report.da_quantity is not None else report.quantity
        rated = report.quality is not None and report.accepted is not None
        said = {
            "report_id": report.id,
            "quantity": report.quantity,
            "quantity_there": sent if sent != report.quantity else None,
            "code": report.da_code,
            "method": report.method,
            "comment": report.comment,
            "waybill_there": _other_waybill(report, issue),
            "parcel": report.parcel,
            "quality": report.quality,
            "rejected": max(0, sent - report.accepted) if rated else 0,
            "state": report.state,
            "reason": translate_sentence(report.reason, refusal_language()) if report.reason else None,
            "asks": _asks(report.asks, asked or {}),
        }
    if issue is not None:
        said |= {**_named(issue).model_dump(), "waybill": issue.waybill or None}
    return DrukArmyShipment(**said, photos=photos, may_be=may_be, actions=actions)


def _asks(number: int | None, asked: Mapping[int, DrukArmyReport]) -> DrukArmyAskedReport | None:
    if number is None:
        return None
    if (there := asked.get(number)) is None:
        return DrukArmyAskedReport(number=number)
    return DrukArmyAskedReport(number=number, code=there.da_code, waybill=there.da_waybill, made_at=there.created_at)


def _other_waybill(report: DrukArmyReport, issue: StockIssue | None) -> str | None:
    """The report's waybill, where it is not the note's and nothing is on its way there to make it so."""
    theirs, ours = report.da_waybill, issue.waybill if issue is not None else None
    if not key(theirs, report.method) or key(theirs, report.method) == key(ours, report.method):
        return None
    if issue is not None and report.state == "there":
        how = {"method": report.method, "code": report.da_code}
        how |= {"freeing": report.freeing, "unshared": report.unshared}
        if waybill(ours, theirs, report.agreed_waybill, **how) == "send":
            return None
    return theirs


def _of_a_note(issue: StockIssue, report: DrukArmyReport | None, reader: User, *, why_not: str | None) -> list[str]:
    """What this reader may do about a dispatch note and its report."""
    if report is not None and report.state not in FINISHED_REPORTS:
        return _of_going(report) if _ships(reader) else []
    actions = ["report"] if report is None and why_not is None and _ships(reader) else []
    unsettled = report is not None and (report.reason is not None or _other_waybill(report, issue) is not None)
    if reader.has_permission(Permission.STOCK_MOVE) and (not issue.waybill or unsettled):
        actions.append("waybill")
    return actions


def _of_going(report: DrukArmyReport) -> list[str]:
    if report.state == "asking":
        return ["answer", "change", "drop"]
    actions = ["change"]
    if report.reason is not None or report.state == "refused":  # else it goes by itself
        actions.append("retry")
    if report.reason == WAYBILL_TAKEN:
        actions.append("without_waybill")
    return [*actions, "drop"]


async def _shipping(
    db: AsyncSession, row: DrukArmyTake, reader: User, product_id: int | None, why_not: str | None
) -> DrukArmyShipping:
    last = await db.scalar(
        select(DrukArmyReport.method)
        .where(DrukArmyReport.created_by_id == reader.id, DrukArmyReport.method.in_(_WAYS))
        .order_by(DrukArmyReport.created_at.desc(), DrukArmyReport.id.desc())
        .limit(1)
    )
    return DrukArmyShipping(
        why_not=why_not,
        cancelled=row.da_state == "cancelled",
        method=last or "np",
        product_id=product_id,
        product_code=await _their_code(db, row, product_id),
    )


async def _their_code(db: AsyncSession, row: DrukArmyTake, product_id: int | None) -> str | None:
    made = row.da_product_id
    which = DrukArmyProduct.id == made if made is not None else DrukArmyProduct.product_id == product_id
    codes = list(await db.scalars(select(DrukArmyProduct.code).where(which)))
    return codes[0] if len(codes) == 1 else None


# --- Without an order --------------------------------------------------------------------------


async def strip(db: AsyncSession, user: User) -> list[DrukArmyUnorderedTake]:
    """This person's takes without a live order here: with something left to ship, or with a report that did not
    go yet – what became of such a parcel is seen nowhere else."""
    going: dict[int, list[DrukArmyShipment]] = defaultdict(list)
    left: dict[int, DrukArmyTake] = {}
    rows = await _going_nowhere(db, user)
    asked = await _asked_about(db, [report for _, report, _ in rows])
    for take, report, issue in rows:
        left[take.da_id] = take
        # Its photos went with the order, and what is said with it is changed on the order's own page.
        actions = [action for action in _of_going(report) if action != "change"] if _ships(user) else []
        going[take.da_id].append(_shipment(report, issue, report.quantity, actions=actions, asked=asked))
    takes = await drukarmy_takes.unordered(db, user, also=left)
    return [
        take.model_copy(update={"shipments": going[take.take_id], "can_order": False}) if take.take_id in left else take
        for take in takes
    ]


async def _going_nowhere(
    db: AsyncSession, user: User
) -> Collection[tuple[DrukArmyTake, DrukArmyReport, StockIssue | None]]:
    """The person's reports DrukArmy does not have, of the takes without a live order."""
    rows = await db.execute(
        select(DrukArmyTake, DrukArmyReport, StockIssue)
        .join(DrukArmyReport, DrukArmyReport.take_id == DrukArmyTake.id)
        .outerjoin(StockIssue, StockIssue.id == DrukArmyReport.issue_id)
        .outerjoin(Project, Project.id == DrukArmyTake.project_id)
        .where(
            DrukArmyTake.user_id == user.id,
            DrukArmyReport.state.not_in(FINISHED_REPORTS),
            or_(Project.id.is_(None), Project.status == "cancelled"),
        )
        .order_by(DrukArmyReport.id)
        .execution_options(populate_existing=True)
    )
    return rows.tuples().all()
