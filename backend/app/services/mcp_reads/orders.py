"""Orders for reports: the order card's own figures, one order in full, and their aggregate.

Every figure is the card's (``GET /projects/{id}`` → ``figures``): the same context loader, the same
``project_figures`` and ``procurement_totals`` — batched through ``order_metrics.batch_contexts``,
never re-derived here. An order's completion time is the journal's: the latest ``status_changed``
event to ``completed`` of an order that is completed now. An order completed before the journal
existed has none; a bounded period cannot place it, so it stays out and the coverage says
``completed_at_unknown``; without bounds it is listed with ``completed_at`` null and grouped under
the month ``completed_at_unknown``.

An order's contact and a dispatch's waybill are personal (spec mcp-reports, «Персональні дані»).
"""

from dataclasses import asdict
from datetime import UTC, datetime
from typing import Literal

from pydantic import Field, model_validator
from sqlalchemy import func, select

from backend.app.mcp_server.contracts import EmptyInput
from backend.app.models.customer import Customer, CustomerContact
from backend.app.models.project import Project, ProjectEvent
from backend.app.models.user import User
from backend.app.schemas.project import PROJECT_STAGES
from backend.app.services import order_metrics
from backend.app.services.entity_codes import code_for
from backend.app.services.farm_diagnostics import paging
from backend.app.services.farm_diagnostics.access import DiagnosticError
from backend.app.services.farm_diagnostics.contracts import PositiveId
from backend.app.services.mcp_reads import common

LIST_TOOL = "reports.orders"
AGGREGATE_TOOL = "reports.orders_aggregate"
#: Orders one aggregate page reads at most (``report_limits.orders_per_aggregate_page``).
ORDERS_PER_PAGE = 500
UNKNOWN_MONTH = "completed_at_unknown"
Status = Literal["active", "completed", "cancelled"]
Stage = Literal[PROJECT_STAGES]
Dimension = Literal["month", "customer", "status", "stage"]


class OrderSelection(common.ReportRange):
    status: list[Status] | None = Field(default=None, min_length=1, max_length=3)
    stage: list[Stage] | None = Field(default=None, min_length=1, max_length=3)
    customer_id: PositiveId | None = None
    #: Which moment the period bounds: the order's creation or its completion (the journal's).
    basis: Literal["created", "completed"] = "created"


class OrdersInput(common.RowsPage, OrderSelection):
    pass


class OrderIdInput(EmptyInput):
    order_id: PositiveId


class OrdersAggregateInput(common.GroupsPage, OrderSelection):
    group_by: list[Dimension] = Field(min_length=1, max_length=2)

    @model_validator(mode="after")
    def dimensions(self):
        if len(set(self.group_by)) != len(self.group_by):
            raise ValueError("invalid_group_by")
        return self


def completions():
    """Each order's latest move to ``completed``, from the journal."""
    to = ProjectEvent.payload["to"].as_string()
    return (
        select(ProjectEvent.project_id.label("project_id"), func.max(ProjectEvent.created_at).label("completed_at"))
        .where(ProjectEvent.kind == "status_changed", to == "completed")
        .group_by(ProjectEvent.project_id)
        .subquery()
    )


def bounded(args: OrderSelection) -> bool:
    return args.from_ is not None or args.to is not None


def conditions(args: OrderSelection, done, *, unknown_only: bool = False) -> list:
    out = []
    if args.status:
        out.append(Project.status.in_(args.status))
    if args.stage:
        out.append(Project.stage.in_(args.stage))
    if args.customer_id is not None:
        out.append(Project.customer_id == args.customer_id)
    if args.basis == "created":
        out += common.period(args, Project.created_at)
        return out
    out.append(Project.status == "completed")
    if unknown_only:
        out.append(done.c.completed_at.is_(None))
    elif bounded(args):
        out += common.period(args, done.c.completed_at)
    return out


def selection_filters(args: OrderSelection) -> dict:
    return {
        **common.range_filters(args),
        "status": sorted(args.status) if args.status else None,
        "stage": sorted(args.stage) if args.stage else None,
        "customer_id": args.customer_id,
        "basis": args.basis,
    }


async def unknown_completions(db, args: OrderSelection, done) -> int:
    """Completed orders a bounded completion period cannot place."""
    if args.basis != "completed" or not bounded(args):
        return 0
    return (
        await db.scalar(
            select(func.count(Project.id))
            .select_from(Project)
            .outerjoin(done, done.c.project_id == Project.id)
            .where(*conditions(args, done, unknown_only=True))
        )
        or 0
    )


async def card_figures(db, ids) -> dict[int, dict]:
    """The order card's ``figures`` for each id — the card's own arithmetic, batched."""
    out: dict[int, dict] = {}
    for ctx in await order_metrics.batch_contexts(db, sorted(ids)):
        line_figures, other = order_metrics.attribute(ctx)
        figures = order_metrics.project_figures(ctx, line_figures, other)
        procurement = order_metrics.procurement_figures(ctx)
        out[ctx.project.id] = {
            **asdict(figures),
            **order_metrics.procurement_totals(procurement, figures.total_cost, ctx.project.price),
        }
    return out


def completed_at(project, moment):
    return common.iso(moment) if project.status == "completed" else None


def order_row(project, customer, moment, figures, access) -> dict:
    return {
        "id": project.id,
        "code": code_for("order", project.id),
        "name": project.name,
        "status": project.status,
        "stage": project.stage,
        "priority": project.priority,
        "due_date": common.iso(project.due_date),
        "created_at": common.iso(project.created_at),
        "completed_at": completed_at(project, moment),
        "customer": common.customer_ref(customer, access),
        "price": project.price,
        "figures": figures,
    }


def withheld_notes(customers, access) -> set[str]:
    return {reason for customer in customers if (reason := common.customer_name_withheld(customer, access))}


def gaps(unknown: int) -> list[str]:
    return ["completed_at_unknown"] if unknown else []


def notes_and_hidden(withheld: set[str]) -> dict:
    return {"hidden": "personal_data_hidden" in withheld, "notes": withheld - {"personal_data_hidden"}}


async def list_orders(db, access, args: OrdersInput, request_id):
    started = datetime.now(UTC)
    filters = selection_filters(args)
    done = completions()
    if args.cursor:
        last, upper = paging.decode(args.cursor, access, LIST_TOOL, filters)
        position = [Project.id < last, Project.id <= upper]
    else:
        upper = await db.scalar(select(func.max(Project.id))) or 0
        position = [Project.id <= upper]
    records = (
        await db.execute(
            select(Project, Customer, done.c.completed_at)
            .outerjoin(Customer, Customer.id == Project.customer_id)
            .outerjoin(done, done.c.project_id == Project.id)
            .where(*conditions(args, done), *position)
            .order_by(Project.id.desc())
            .limit(args.limit + 1)
        )
    ).all()
    shown = records[: args.limit]
    figures = await card_figures(db, [project.id for project, _, _ in shown])
    rows = [order_row(project, customer, moment, figures[project.id], access) for project, customer, moment in shown]
    count = common.fit(rows)
    page = rows[:count]
    cursor = (
        paging.encode(access, LIST_TOOL, filters, last=page[-1]["id"], upper=upper) if len(records) > count else None
    )
    unknown = await unknown_completions(db, args, done)
    return common.result(
        request_id,
        started,
        {"orders": page},
        missing=gaps(unknown),
        cursor=cursor,
        **notes_and_hidden(withheld_notes([customer for _, customer, _ in shown[:count]], access)),
    )


async def get_order(db, access, args: OrderIdInput, request_id):
    started = datetime.now(UTC)
    ctx = await order_metrics.load_order_context(db, args.order_id)
    if ctx is None:
        raise DiagnosticError("not_found")
    project = ctx.project
    line_figures, other = order_metrics.attribute(ctx)
    figures = order_metrics.project_figures(ctx, line_figures, other)
    procurement = order_metrics.procurement_figures(ctx)
    customer = await db.get(Customer, project.customer_id) if project.customer_id else None
    contact = await db.get(CustomerContact, project.contact_id) if project.contact_id else None
    responsible = await db.get(User, project.responsible_id) if project.responsible_id else None
    done = completions()
    moment = await db.scalar(select(done.c.completed_at).where(done.c.project_id == project.id))
    withheld = withheld_notes([customer], access)
    sees_personal = common.personal(access)
    if contact is not None and not sees_personal:
        withheld.add("personal_data_hidden")
    events = []
    for event in await db.scalars(
        select(ProjectEvent)
        .where(ProjectEvent.project_id == project.id)
        .order_by(ProjectEvent.created_at, ProjectEvent.id)
    ):
        payload = dict(event.payload or {})
        # A waybill reaches the recipient: the dispatch note's personal field (recipient rule).
        if payload.get("waybill") is not None and not common.personal(access, recipient=True):
            payload["waybill"] = None
            withheld.add("personal_data_hidden")
        events.append(
            {
                "kind": event.kind,
                "created_at": common.iso(event.created_at),
                "user_name": event.user_name,
                "payload": payload,
            }
        )
    data = {
        **order_row(
            project,
            customer,
            moment,
            {**asdict(figures), **order_metrics.procurement_totals(procurement, figures.total_cost, project.price)},
            access,
        ),
        "description": project.description,
        "notes": project.notes,
        "tags": project.tags,
        "responsible": responsible.username if responsible else None,
        "contact": {
            "id": contact.id,
            "code": code_for("contact", contact.id),
            "name": contact.name,
            "role": contact.role,
            "phone": contact.phone,
            "email": contact.email,
        }
        if contact is not None and sees_personal
        else None,
        "lines": [_line(ctx, line, line_figures[line.id]) for line in ctx.lines],
        "procurement": [asdict(row) for row in procurement],
        "other_archive_ids": [archive.id for archive in other],
        "events": events,
    }
    return common.result(request_id, started, {"order": data}, **notes_and_hidden(withheld))


def _line(ctx, line, figs) -> dict:
    product = ctx.products_by_id.get(line.product_id)
    return {
        "id": line.id,
        "product_id": line.product_id,
        "product_name": product.name if product else None,
        "mode": figs.mode,
        "quantity": figs.quantity,
        "material": line.material,
        "color": line.color,
        "units_printed": figs.units_printed,
        "from_stock_units": figs.from_stock_units,
        "covered_units": figs.covered_units,
        "progress": figs.progress,
        "prints_in_progress": figs.prints_in_progress,
        "prints_queued": figs.prints_queued,
        "archive_ids": list(figs.archive_ids),
        "parts": [
            {
                "part_id": part.part_id,
                "name": part.name,
                "per_unit": part.per,
                "need": part.need,
                "usable": part.usable,
                "in_progress": part.in_progress,
                "remaining": part.remaining,
                "surplus": part.surplus,
            }
            for part in figs.parts
        ],
    }


METRICS = (
    "orders",
    "price",
    "total_cost",
    "margin",
    "orders_with_price",
    "procurement_cost",
    "procurement_partial_orders",
    "energy_estimated_orders",
    "energy_unavailable_orders",
)


def _add(target: dict, project, figures) -> None:
    target["orders"] += 1
    target["total_cost"] += figures["total_cost"]
    # A cancelled order is not revenue (``order_metrics``, the customers page's total price): its
    # price and margin stay out; what was spent on it stays in the cost.
    if project.price is not None and project.status != "cancelled":
        target["orders_with_price"] += 1
        target["price"] += project.price
        target["margin"] += figures["margin"]
    # A partial procurement sum is its known part; the partial count says how many are short.
    target["procurement_cost"] += figures["procurement_known_cost"]
    target["procurement_partial_orders"] += bool(figures["procurement_partial"])
    target["energy_estimated_orders"] += figures["energy_estimated"] > 0
    target["energy_unavailable_orders"] += figures["energy_unavailable"] > 0


def _rounded(metrics: dict) -> dict:
    return {name: round(value, 2) if isinstance(value, float) else int(value) for name, value in metrics.items()}


def _key(dims, project, moment, tz, basis):
    values = []
    for dim in dims:
        if dim == "month":
            when = project.created_at if basis == "created" else moment
            values.append(UNKNOWN_MONTH if when is None else when.replace(tzinfo=UTC).astimezone(tz).strftime("%Y-%m"))
        elif dim == "customer":
            values.append(project.customer_id)
        else:
            values.append(getattr(project, dim))
    return tuple(values)


def _fold(dims, records, figures, tz, basis):
    folded: dict[tuple, dict] = {}
    totals = dict.fromkeys(METRICS, 0)
    for project, _customer, moment in records:
        key = _key(dims, project, moment, tz, basis)
        _add(folded.setdefault(key, dict.fromkeys(METRICS, 0)), project, figures[project.id])
        _add(totals, project, figures[project.id])
    return folded, totals


async def aggregate_orders(db, access, args: OrdersAggregateInput, request_id):
    """Pages of orders, each folded whole: ``totals`` are the page's, and pages add up."""
    started = datetime.now(UTC)
    tz = common.zone(args)
    dims = list(args.group_by)
    filters = {**selection_filters(args), "group_by": dims}
    done = completions()
    if args.cursor:
        last, upper = paging.decode(args.cursor, access, AGGREGATE_TOOL, filters)
        position = [Project.id < last, Project.id <= upper]
    else:
        upper = await db.scalar(select(func.max(Project.id))) or 0
        position = [Project.id <= upper]
    # A page never yields more groups than it read orders, so the group limit bounds the orders too.
    per_page = min(ORDERS_PER_PAGE, args.limit)
    records = (
        await db.execute(
            select(Project, Customer, done.c.completed_at)
            .outerjoin(Customer, Customer.id == Project.customer_id)
            .outerjoin(done, done.c.project_id == Project.id)
            .where(*conditions(args, done), *position)
            .order_by(Project.id.desc())
            .limit(per_page + 1)
        )
    ).all()
    taken = records[:per_page]
    figures = await card_figures(db, [project.id for project, _, _ in taken])
    labels = {customer.id: customer for _, customer, _ in taken if customer is not None}
    while True:
        folded, totals = _fold(dims, taken, figures, tz, args.basis)
        groups = [
            {
                "key": dict(zip(dims, key, strict=True)),
                "labels": _labels(dims, key, labels, access),
                "metrics": _rounded(folded[key]),
            }
            for key in sorted(folded, key=common.sort_key)
        ]
        # The page is whole or it is smaller: a group cut by the byte budget would lose its orders.
        if common.fit(groups) == len(groups) or len(taken) == 1:
            break
        taken = taken[: max(1, len(taken) * 3 // 4)]
    more = len(taken) < len(records)
    cursor = paging.encode(access, AGGREGATE_TOOL, filters, last=taken[-1][0].id, upper=upper) if more else None
    unknown = await unknown_completions(db, args, done)
    # Only the orders the page kept: a customer of an order the budget dropped is on a later page.
    withheld = withheld_notes([customer for _, customer, _ in taken], access) if "customer" in dims else set()
    return common.result(
        request_id,
        started,
        {
            "timezone": common.zone_name(tz),
            "basis": args.basis,
            "group_by": dims,
            "groups": groups,
            "groups_total": len(groups),
            "orders_read": len(taken),
            "totals": _rounded(totals),
        },
        missing=[*gaps(unknown), *(["orders_truncated"] if more else [])],
        cursor=cursor,
        **notes_and_hidden(withheld),
    )


def _labels(dims, key, customers, access) -> dict:
    if "customer" not in dims:
        return {}
    customer = customers.get(key[dims.index("customer")])
    if customer is None or common.customer_name_withheld(customer, access):
        return {"customer": None}
    return {"customer": customer.name}
