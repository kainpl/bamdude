"""What an order label says, read once for every door that prints one (G04 · N30, upstream #3655).

An order label goes on the bag or box an order's finished parts leave in: the order's code and
name, its customer and due date, how many parts are in this bag and a line about it (typed when
printing, never stored), the order's counts, the day its last print ended, and a QR back to it.

⚠️ **It prints what the order page shows the person printing it, no more.** The page shows the
customer's name and the part counts to whoever may read orders (``order_metrics``, unnarrowed –
the same figures the page prints); the prints are narrowed by the caller's printers and by which
archives they may read (N62 D5), so the last print's day is read the same way. A print the person
could not see on the order's prints tab does not date their label.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, tzinfo
from typing import Protocol

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.models.archive import PrintArchive
from backend.app.models.label_template import LabelTemplate
from backend.app.models.project import Project
from backend.app.services import archive_listing, order_metrics
from backend.app.services.entity_codes import code_for
from backend.app.services.label_context import order_context
from backend.app.services.label_gate import checked_design, checked_subject, design_of
from backend.app.services.label_seed import ORDER_TEMPLATE
from backend.app.services.label_template import LabelTemplateSpec


class OrderLabelItem(Protocol):
    """One order to label, as a request names it."""

    project_id: int
    quantity: int | None
    note: str | None


@dataclass(frozen=True)
class ArchiveReach:
    """Which of an order's prints the caller may see.

    ``printers`` – the printer scope (``None`` = every printer); ``owner_id`` – only this
    person's prints (archives:read_own); ``sees_none`` – no archive right at all.
    """

    printers: frozenset[int] | None = None
    owner_id: int | None = None
    sees_none: bool = False


async def resolve_order_design(db: AsyncSession, template_id: int | None) -> LabelTemplateSpec:
    """The design an order label is drawn with.

    Named: that row, refused when it is a spool's. Not named: the seeded order design as this
    installation draws it, else – deleted, or turned into a spool design – the one BamDude
    ships (the rule of every seeded design: deleting it puts the shipped one back).
    """
    if template_id is not None:
        row = await db.get(LabelTemplate, template_id)
        if row is None:
            raise HTTPException(404, f"Label template {template_id} not found")
        return checked_subject(design_of(row), "order")
    row = (
        await db.execute(
            select(LabelTemplate).where(
                LabelTemplate.builtin_key == ORDER_TEMPLATE["builtin_key"], LabelTemplate.subject == "order"
            )
        )
    ).scalar_one_or_none()
    if row is not None:
        return design_of(row)
    return checked_design({key: value for key, value in ORDER_TEMPLATE.items() if key != "builtin_key"})


async def _last_print_days(
    db: AsyncSession, project_ids: Sequence[int], reach: ArchiveReach, tz: tzinfo
) -> dict[int, str]:
    """Each order's last completed print, as the caller's day – among the prints they may see."""
    if reach.sees_none or not project_ids:
        return {}
    query = (
        select(PrintArchive.project_id, func.max(PrintArchive.completed_at))
        .where(
            PrintArchive.project_id.in_(project_ids),
            PrintArchive.deleted_at.is_(None),
            PrintArchive.status == "completed",
            PrintArchive.completed_at.is_not(None),
            archive_listing.listed_archive_clause(),
        )
        .group_by(PrintArchive.project_id)
    )
    if reach.printers is not None:
        query = query.where(PrintArchive.printer_id.in_(reach.printers))
    if reach.owner_id is not None:
        query = query.where(PrintArchive.created_by_id == reach.owner_id)
    days: dict[int, str] = {}
    for project_id, ended in (await db.execute(query)).all():
        if ended is not None:
            # Stored as naive UTC; the label prints the day it was where the printing person is.
            days[project_id] = ended.replace(tzinfo=UTC).astimezone(tz).strftime("%Y-%m-%d")
    return days


async def order_label_contexts(
    db: AsyncSession,
    items: Sequence[OrderLabelItem],
    *,
    reach: ArchiveReach,
    tz: tzinfo,
    deeplink_base: str,
) -> list[dict[str, str]]:
    """One context per item, in the order asked; an order that is not there is a 404 for all."""
    ids = sorted({item.project_id for item in items})
    projects = {
        project.id: project
        for project in (
            await db.execute(select(Project).options(selectinload(Project.customer)).where(Project.id.in_(ids)))
        )
        .scalars()
        .all()
    }
    missing = [project_id for project_id in ids if project_id not in projects]
    if missing:
        raise HTTPException(404, f"Order(s) not found: {missing}")

    figures = {row.project_id: row for row in await order_metrics.grouped_figures(db, project_ids=ids)}
    last_days = await _last_print_days(db, ids, reach, tz)

    contexts: list[dict[str, str]] = []
    for item in items:
        project = projects[item.project_id]
        figure = figures.get(project.id)
        contexts.append(
            order_context(
                order_id=project.id,
                code=code_for("order", project.id),
                name=project.name,
                customer=project.customer.name if project.customer else None,
                color=project.color,
                due_date=project.due_date,
                quantity=item.quantity,
                note=item.note,
                parts_printed=figure.printed if figure else None,
                parts_ordered=figure.ordered if figure else None,
                last_print_day=last_days.get(project.id, ""),
                deeplink_base=deeplink_base,
            )
        )
    return contexts


__all__ = ["ArchiveReach", "OrderLabelItem", "order_label_contexts", "resolve_order_design"]
