"""Stock for reports: the stock page's levels, its two ledgers, dispatch notes and write-off acts.

Finished positions are the stock page's own rows (``finished_stock_views.items_out``); free parts
are the parts ledger's balances (``part_stock``: counted parts, Σ delta). Every right is the screen's:

- the ledgers and levels are the stock's (``stock:read``); which order a movement served is the
  orders' to show (``orders:read``, WS-13 E13 O12);
- dispatch notes open to the stock, or in their order's or customer's context
  (``GET /stock-issues/``); the delivery method and note to whoever keeps the contacts or ships;
  the recipient, their phone, the delivery details and the waybill are personal on top of that
  (recipient rule, ``common.personal(access, recipient=True)``);
- write-off acts open to the stock, or in their order's context (``GET /stock-write-offs``).
"""

from datetime import UTC, datetime
from typing import Literal

from pydantic import Field, model_validator
from sqlalchemy import func, select

from backend.app.models.customer import Customer
from backend.app.models.finished_stock import StockItem, StockItemMovement
from backend.app.models.part_stock import ProductPartStockMovement
from backend.app.models.product import Product, ProductPart
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine
from backend.app.models.stock_issue import StockIssue, StockIssueLine
from backend.app.models.stock_write_off import StockWriteOff, StockWriteOffLine
from backend.app.models.user import User
from backend.app.services import finished_stock_views, part_stock
from backend.app.services.entity_codes import code_for
from backend.app.services.farm_diagnostics import paging
from backend.app.services.farm_diagnostics.access import DiagnosticError
from backend.app.services.farm_diagnostics.contracts import PositiveId
from backend.app.services.mcp_reads import common

STOCK_TOOL = "reports.stock"
MOVEMENTS_TOOL = "reports.stock_movements"
NOTES_TOOL = "reports.dispatch_notes"
WRITE_OFFS_TOOL = "reports.write_offs"
PHASES = ("finished", "parts")
PERSONAL_RECIPIENT = ("recipient_name", "recipient_phone", "delivery_details", "waybill")
RECIPIENT_SCREEN = ("delivery_method", "note")


class StockInput(common.RowsPage):
    kind: Literal["finished", "parts", "all"] = "all"
    product_id: PositiveId | None = None
    #: Finished positions whose free quantity is under their minimum (parts have no minimum).
    below_min: bool = False


class MovementsInput(common.RowsPage):
    kind: Literal["finished", "parts"]
    #: A finished position; on the parts ledger, the position a part movement assembled into.
    item_id: PositiveId | None = None
    part_id: PositiveId | None = None
    order_id: PositiveId | None = None
    #: The finished ledger's kind or the parts ledger's reason code.
    reason: str | None = Field(default=None, min_length=1, max_length=32)

    @model_validator(mode="after")
    def filters(self):
        if self.kind == "finished" and self.part_id is not None:
            raise ValueError("part_id_is_for_parts")
        return self


class DispatchNotesInput(common.RowsPage):
    customer_id: PositiveId | None = None
    order_id: PositiveId | None = None


class WriteOffsInput(common.RowsPage):
    order_id: PositiveId | None = None
    #: Words of the act's reason (its note), case ignored.
    reason: str | None = Field(default=None, min_length=1, max_length=200)


def _user_names():
    return User.username.label("user_name")


# ---------- levels ----------


async def list_stock(db, access, args: StockInput, request_id):
    started = datetime.now(UTC)
    filters = {"kind": args.kind, "product_id": args.product_id, "below_min": args.below_min}
    phase, last = "finished", 0
    if args.cursor:
        position = paging.decode_position(args.cursor, access, STOCK_TOOL, filters)
        phase, last = position.get("phase"), position.get("last")
        if phase not in PHASES or type(last) is not int or last < 0:
            raise DiagnosticError("invalid_cursor")
    wanted = [p for p in PHASES if args.kind in (p, "all") and not (p == "parts" and args.below_min)]
    candidates: list[dict] = []
    if "finished" in wanted and phase == "finished":
        candidates += await _finished(db, args, last, args.limit + 1)
    if "parts" in wanted and len(candidates) <= args.limit:
        after = last if phase == "parts" else 0
        candidates += await _parts(db, args, after, args.limit + 1 - len(candidates))
    shown = candidates[: args.limit]
    count = common.fit(shown)
    page = shown[:count]
    cursor = None
    if len(candidates) > count:
        tail = page[-1]
        at = ("finished", tail["id"]) if tail["kind"] == "finished" else ("parts", tail["part_id"])
        cursor = paging.encode_position(access, STOCK_TOOL, filters, {"phase": at[0], "last": at[1]})
    return common.result(request_id, started, {"stock": page}, cursor=cursor)


async def _finished(db, args: StockInput, last: int, limit: int) -> list[dict]:
    conditions = [finished_stock_views.BELOW_MIN if args.below_min else finished_stock_views.TRACKED]
    if args.product_id is not None:
        conditions.append(StockItem.product_id == args.product_id)
    items = list(
        await db.scalars(select(StockItem).where(*conditions, StockItem.id > last).order_by(StockItem.id).limit(limit))
    )
    return [
        {"kind": "finished", **row.model_dump(mode="json")} for row in await finished_stock_views.items_out(db, items)
    ]


async def _parts(db, args: StockInput, last: int, limit: int) -> list[dict]:
    """Free parts on the shelf: the ledger's balance of each counted part, where it is not zero."""
    balance = func.sum(ProductPartStockMovement.delta)
    conditions = [part_stock.counted_part_clause(), ProductPart.id > last]
    if args.product_id is not None:
        conditions.append(ProductPart.product_id == args.product_id)
    rows = await db.execute(
        select(ProductPart.id, ProductPart.name, Product.id, Product.name, balance)
        .join(Product, Product.id == ProductPart.product_id)
        .join(ProductPartStockMovement, ProductPartStockMovement.product_part_id == ProductPart.id)
        .where(*conditions)
        .group_by(ProductPart.id, ProductPart.name, Product.id, Product.name)
        .having(balance != 0)
        .order_by(ProductPart.id)
        .limit(limit)
    )
    return [
        {
            "kind": "part",
            "part_id": part_id,
            "name": name,
            "product": {"id": product_id, "name": product_name},
            "on_shelf": int(total),
        }
        for part_id, name, product_id, product_name, total in rows.all()
    ]


# ---------- ledgers ----------


def _order_ref(project_id, name, access):
    if project_id is None:
        return None
    if not access.permits("orders:read"):
        return "hidden"
    return {"id": project_id, "code": code_for("order", project_id), "name": name}


async def list_stock_movements(db, access, args: MovementsInput, request_id):
    started = datetime.now(UTC)
    if args.order_id is not None and not access.permits("orders:read"):
        raise DiagnosticError("forbidden")
    filters = {
        **common.range_filters(args),
        "kind": args.kind,
        "item_id": args.item_id,
        "part_id": args.part_id,
        "order_id": args.order_id,
        "reason": args.reason,
    }
    row = StockItemMovement if args.kind == "finished" else ProductPartStockMovement
    if args.cursor:
        last, upper = paging.decode(args.cursor, access, MOVEMENTS_TOOL, filters)
        position = [row.id < last, row.id <= upper]
    else:
        upper = await db.scalar(select(func.max(row.id))) or 0
        position = [row.id <= upper]
    reader = _finished_movements if args.kind == "finished" else _part_movements
    rows, reasons = await reader(db, access, args, [*common.period(args, row.created_at), *position], args.limit + 1)
    page, withheld = common.page(rows[: args.limit], reasons)
    cursor = (
        paging.encode(access, MOVEMENTS_TOOL, filters, last=page[-1]["id"], upper=upper)
        if len(rows) > len(page)
        else None
    )
    return common.result(
        request_id,
        started,
        {"kind": args.kind, "movements": page},
        cursor=cursor,
        hidden="personal_data_hidden" in withheld,
        notes=withheld - {"personal_data_hidden"},
    )


def _hide(ref, withheld: set) -> dict | None:
    if ref == "hidden":
        withheld.add("order_refs_hidden")
        return None
    return ref


async def _finished_movements(db, access, args, conditions, limit):
    move = StockItemMovement
    if args.item_id is not None:
        conditions.append(move.item_id == args.item_id)
    if args.order_id is not None:
        conditions.append(move.project_id == args.order_id)
    if args.reason is not None:
        conditions.append(move.kind == args.reason)
    records = (
        await db.execute(
            select(move, Product.id, Product.name, Project.name, Customer, _user_names())
            .join(StockItem, StockItem.id == move.item_id)
            .join(Product, Product.id == StockItem.product_id)
            .outerjoin(Project, Project.id == move.project_id)
            .outerjoin(Customer, Customer.id == move.customer_id)
            .outerjoin(User, User.id == move.created_by)
            .where(*conditions)
            .order_by(move.id.desc())
            .limit(limit)
        )
    ).all()
    rows, reasons = [], []
    for movement, product_id, product_name, order_name, customer, user_name in records:
        withheld: set[str] = set()
        reasons.append(withheld)
        if reason := common.customer_name_withheld(customer, access):
            withheld.add(reason)
        rows.append(
            {
                "id": movement.id,
                "kind": movement.kind,
                "item": {"id": movement.item_id, "code": code_for("stock_item", movement.item_id)},
                "product": {"id": product_id, "name": product_name},
                "delta_on_hand": movement.delta_on_hand,
                "delta_reserved": movement.delta_reserved,
                "order": _hide(_order_ref(movement.project_id, order_name, access), withheld),
                "customer": common.customer_ref(customer, access),
                "dispatch_note": code_for("dispatch_note", movement.stock_issue_id)
                if movement.stock_issue_id
                else None,
                "write_off": code_for("write_off", movement.write_off_id) if movement.write_off_id else None,
                "note": movement.note,
                "user_name": user_name,
                "created_at": common.iso(movement.created_at),
            }
        )
    return rows, reasons


async def _part_movements(db, access, args, conditions, limit):
    move = ProductPartStockMovement
    if args.item_id is not None:
        conditions.append(move.stock_item_id == args.item_id)
    if args.part_id is not None:
        conditions.append(move.product_part_id == args.part_id)
    if args.order_id is not None:
        conditions.append(ProjectLine.project_id == args.order_id)
    if args.reason is not None:
        conditions.append(move.reason == args.reason)
    records = (
        await db.execute(
            select(
                move, ProductPart.name, Product.id, Product.name, ProjectLine.project_id, Project.name, _user_names()
            )
            .join(ProductPart, ProductPart.id == move.product_part_id)
            .join(Product, Product.id == ProductPart.product_id)
            .outerjoin(ProjectLine, ProjectLine.id == move.project_line_id)
            .outerjoin(Project, Project.id == ProjectLine.project_id)
            .outerjoin(User, User.id == move.created_by)
            .where(*conditions)
            .order_by(move.id.desc())
            .limit(limit)
        )
    ).all()
    reasons = [set() for _ in records]
    rows = [
        {
            "id": movement.id,
            "part_id": movement.product_part_id,
            "part_name": part_name,
            "product": {"id": product_id, "name": product_name},
            "delta": movement.delta,
            "reason": movement.reason,
            "order": _hide(_order_ref(order_id, order_name, access), withheld),
            # A print is a printer's; a printer-scoped key does not follow it here.
            "archive_id": movement.archive_id if access.printer_ids is None else None,
            "item": {"id": movement.stock_item_id, "code": code_for("stock_item", movement.stock_item_id)}
            if movement.stock_item_id
            else None,
            "dispatch_note": code_for("dispatch_note", movement.stock_issue_id) if movement.stock_issue_id else None,
            "write_off": code_for("write_off", movement.write_off_id) if movement.write_off_id else None,
            "note": movement.note,
            "user_name": user_name,
            "created_at": common.iso(movement.created_at),
        }
        for (movement, part_name, product_id, product_name, order_id, order_name, user_name), withheld in zip(
            records, reasons, strict=True
        )
    ]
    return rows, reasons


# ---------- documents ----------


def _snapshot_order(project_id, code, name):
    if project_id is None and code is None:
        return None
    return {"id": project_id, "code": code, "name": name}


async def _document_lines(db, line_model, parent_column, ids) -> dict[int, list[dict]]:
    out: dict[int, list[dict]] = {doc_id: [] for doc_id in ids}
    if not ids:
        return out
    for line in await db.scalars(
        select(line_model).where(parent_column.in_(ids)).order_by(parent_column, line_model.position)
    ):
        out[getattr(line, parent_column.key)].append(
            {"product_name": line.product_name, "part_name": line.part_name, "sku": line.sku, "quantity": line.quantity}
        )
    return out


def _note_customer(issue, customer, access, withheld: set) -> dict | None:
    if customer is not None:
        if reason := common.customer_name_withheld(customer, access):
            withheld.add(reason)
        return common.customer_ref(customer, access)
    if not issue.customer_name:
        return None
    # The customer is gone; its name as it was may be a private person's.
    shown = access.permits("customers:read") and common.personal(access)
    if not shown:
        withheld.add("personal_data_hidden" if access.permits("customers:read") else "customer_names_hidden")
    return {"id": None, "code": None, "name": issue.customer_name if shown else None, "kind": None}


async def list_dispatch_notes(db, access, args: DispatchNotesInput, request_id):
    started = datetime.now(UTC)
    in_context = (
        access.permits("stock:read")
        or (args.order_id is not None and access.permits("orders:read"))
        or (args.customer_id is not None and access.permits("customers:read"))
    )
    if not in_context:
        raise DiagnosticError("forbidden")
    filters = {**common.range_filters(args), "customer_id": args.customer_id, "order_id": args.order_id}
    conditions = common.period(args, StockIssue.created_at)
    if args.customer_id is not None:
        conditions.append(StockIssue.customer_id == args.customer_id)
    if args.order_id is not None:
        conditions.append(StockIssue.project_id == args.order_id)
    if args.cursor:
        last, upper = paging.decode(args.cursor, access, NOTES_TOOL, filters)
        conditions += [StockIssue.id < last, StockIssue.id <= upper]
    else:
        upper = await db.scalar(select(func.max(StockIssue.id))) or 0
        conditions.append(StockIssue.id <= upper)
    records = (
        await db.execute(
            select(StockIssue, Customer)
            .outerjoin(Customer, Customer.id == StockIssue.customer_id)
            .where(*conditions)
            .order_by(StockIssue.id.desc())
            .limit(args.limit + 1)
        )
    ).all()
    shown = records[: args.limit]
    lines = await _document_lines(db, StockIssueLine, StockIssueLine.issue_id, [issue.id for issue, _ in shown])
    screen = access.permits("customers:read") or access.permits("stock:move")
    personal = common.personal(access, recipient=True)
    rows, reasons = [], []
    for issue, customer in shown:
        withheld: set[str] = set()
        reasons.append(withheld)
        row = {
            "id": issue.id,
            "code": code_for("dispatch_note", issue.id),
            "created_at": common.iso(issue.created_at),
            "customer": _note_customer(issue, customer, access, withheld),
            "order": _snapshot_order(issue.project_id, issue.order_code, issue.order_name),
            "units": issue.units,
            "lines": lines[issue.id],
            "created_by_name": issue.created_by_name,
        }
        for field in RECIPIENT_SCREEN:
            row[field] = getattr(issue, field) if screen else None
        for field in PERSONAL_RECIPIENT:
            value = getattr(issue, field)
            row[field] = value if personal else None
            if value is not None and not personal:
                withheld.add("personal_data_hidden")
        rows.append(row)
    page, withheld = common.page(rows, reasons)
    cursor = (
        paging.encode(access, NOTES_TOOL, filters, last=page[-1]["id"], upper=upper)
        if len(records) > len(page)
        else None
    )
    return common.result(
        request_id,
        started,
        {"dispatch_notes": page},
        cursor=cursor,
        hidden="personal_data_hidden" in withheld,
        notes=withheld - {"personal_data_hidden"},
    )


async def list_write_offs(db, access, args: WriteOffsInput, request_id):
    started = datetime.now(UTC)
    if not (access.permits("stock:read") or (args.order_id is not None and access.permits("orders:read"))):
        raise DiagnosticError("forbidden")
    words = args.reason.split() if args.reason else []
    filters = {**common.range_filters(args), "order_id": args.order_id, "reason": " ".join(words) or None}
    conditions = common.period(args, StockWriteOff.created_at)
    if args.order_id is not None:
        conditions.append(StockWriteOff.project_id == args.order_id)
    conditions += [StockWriteOff.note.icontains(word, autoescape=True) for word in words]
    if args.cursor:
        last, upper = paging.decode(args.cursor, access, WRITE_OFFS_TOOL, filters)
        conditions += [StockWriteOff.id < last, StockWriteOff.id <= upper]
    else:
        upper = await db.scalar(select(func.max(StockWriteOff.id))) or 0
        conditions.append(StockWriteOff.id <= upper)
    acts = list(
        await db.scalars(
            select(StockWriteOff).where(*conditions).order_by(StockWriteOff.id.desc()).limit(args.limit + 1)
        )
    )
    shown = acts[: args.limit]
    lines = await _document_lines(db, StockWriteOffLine, StockWriteOffLine.write_off_id, [act.id for act in shown])
    rows = [
        {
            "id": act.id,
            "code": code_for("write_off", act.id),
            "reason": act.note,
            "order": _snapshot_order(act.project_id, act.order_code, act.order_name),
            "units": act.units,
            "lines": lines[act.id],
            "created_by_name": act.created_by_name,
            "created_at": common.iso(act.created_at),
        }
        for act in shown
    ]
    count = common.fit(rows)
    page = rows[:count]
    cursor = (
        paging.encode(access, WRITE_OFFS_TOOL, filters, last=page[-1]["id"], upper=upper) if len(acts) > count else None
    )
    return common.result(request_id, started, {"write_offs": page}, cursor=cursor)
