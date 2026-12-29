"""The one edit of an order's line (spec drukarmy-progress): a person's, through the order's page, and BamDude's own.

Whoever makes it, the locks, the refusals, the reservations and the journal are the same. BamDude itself (``creds``
is ``None``) changes the quantity and nothing else, and only while the line is what it decided on.
"""

from __future__ import annotations

from collections.abc import Collection
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.api.routes._workshop_rights import ensure
from backend.app.core.auth import RequestCredentials, require_permission
from backend.app.core.permissions import Permission
from backend.app.models.product import Product
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine
from backend.app.models.user import User
from backend.app.schemas.project import ProjectLineUpdate
from backend.app.services import finished_stock, order_journal, part_stock, plate_fit, stock_offers
from backend.app.services.line_composition import extra_parts_for_line
from backend.app.services.order_fulfilment import ORDER_CHANGED
from backend.app.services.order_recount import ensure_attribution_can_change
from backend.app.services.product_gate import product_gate


class LineChanged(Exception):
    """The line is not as the caller saw it, or its order is not active any more."""


PARTS_LINE_NO_STOCK = "A parts line takes nothing from the shelf"
LINE_MOVED = "This line's stock has moved; take more from stock instead"

PLATE_FIT_QUEUE_GATE = require_permission(Permission.QUEUE_DELETE_ALL, Permission.QUEUE_READ)


async def get_project(db: AsyncSession, project_id: int, *, fresh: bool = False) -> Project:
    """``fresh`` — re-read behind a lock (WS-13 E1 BL2), not from the identity map."""
    statement = (
        select(Project)
        .options(selectinload(Project.lines), selectinload(Project.customer))
        .where(Project.id == project_id)
    )
    if fresh:
        statement = statement.execution_options(populate_existing=True)
    project = (await db.execute(statement)).scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


async def get_line(db: AsyncSession, project_id: int, line_id: int, *, fresh: bool = False) -> ProjectLine:
    """``fresh`` — re-read behind a lock (WS-13 E1 BL2), not from the identity map."""
    line = await db.get(ProjectLine, line_id, populate_existing=fresh)
    if line is None or line.project_id != project_id:
        raise HTTPException(status_code=404, detail="Order line not found")
    return line


async def get_line_behind(db: AsyncSession, project_id: int, line_id: int, gated: Collection[int]) -> ProjectLine:
    """The line as it stands behind the gates of these products. A merge of two products gives a line another
    one: whoever waited for it holds the gate of the product that is gone, and has to begin again."""
    line = await get_line(db, project_id, line_id, fresh=True)
    if line.product_id not in gated:
        raise HTTPException(status_code=409, detail=ORDER_CHANGED)
    return line


async def _reserve(db: AsyncSession, line: ProjectLine, units: int, user: User | None) -> None:
    """Rewrite a line's free-stock reservation (pass 8, Decision 4).

    ⚠️ Never commits — the reservation and the line edit that asked for it are
    ONE transaction, closed by ``get_db`` after the response is built. That is
    also why the route's ``_response`` reads the reservation back out of the ledger rather
    than being handed the return value: the number on the wire is then the same
    number every other reader will see.

    A refusal is a 409 like the rest of the stock surface. In practice a
    reservation cannot be refused — ``move`` clamps it to what is on the shelf
    instead (Ruling 1) — but the writer decides that, not its caller.
    """
    try:
        await part_stock.reserve_for_line(db, line, units, created_by=user.id if user else None)
    except part_stock.PartStockError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e


def fit_error(error: plate_fit.FitError) -> HTTPException:
    return HTTPException(
        status_code=error.status,
        detail={
            "error": "plate_fit_" + error.code,
            "message": "The whole-plate quantity proposal is unavailable or has changed",
        },
    )


async def edit_line(
    db: AsyncSession,
    project_id: int,
    line_id: int,
    data: ProjectLineUpdate,
    *,
    actor: User | None,
    creds: RequestCredentials | None,
    source: str | None = None,
    expected: int | None = None,
) -> None:
    """Change a line; flushes, the caller commits. A refusal is an ``HTTPException``, word for word the door's.

    ``source`` goes into the journal entry. ``expected`` is the quantity the caller decided on: it is asked again
    under the locks, with the order's status, and a line that moved raises :class:`LineChanged`.
    """
    if creds is None and data.model_fields_set != {"quantity"}:
        raise ValueError(f"only the quantity of a line changes without a person, not {sorted(data.model_fields_set)}")

    async def current(gated: Collection[int] | None = None) -> ProjectLine:
        try:
            if gated is None:
                return await get_line(db, project_id, line_id)
            return await get_line_behind(db, project_id, line_id, gated)
        except HTTPException:
            if expected is None:
                raise
            raise LineChanged from None

    line = await current()
    attribution_fields = {"quantity", "material", "from_finished", "from_stock_units"}
    if data.model_fields_set & attribution_fields:
        # Same product gate as recount/intake, before stock positions or lines.
        # Plate-fit visits every product: acquire its whole set together.
        product_ids = [line.product_id]
        if data.plate_fit is not None:
            product_ids = list(
                await db.scalars(select(ProjectLine.product_id).where(ProjectLine.project_id == project_id))
            )
        await product_gate(db, product_ids)
        line = await current(product_ids)
        await ensure_attribution_can_change(db, project_id, [line.product_id])
    if data.plate_fit is not None:
        await ensure(creds, Permission.ORDERS_READ)
        await ensure(creds, Permission.PRODUCTS_READ)
        await ensure(creds, Permission.STOCK_READ)
        # The shared-stock offer visits all lines. Acquire their canonical
        # position -> line -> part locks together before the ordinary edit.
        project = await get_project(db, project_id)
        await finished_stock.lock_lines_with_parts(db, project.lines)
    if line.mode == "parts":
        # Rules 15–16: one set of parts, never kits.
        if "quantity" in data.model_fields_set and data.quantity != 1:
            raise HTTPException(status_code=422, detail="A parts line always has quantity 1")
        if data.from_stock_units or data.from_finished:
            raise HTTPException(status_code=422, detail=PARTS_LINE_NO_STOCK)
    if line.mode != "parts" and data.model_fields_set & {"quantity", "from_finished", "from_stock_units"}:
        # The line's positions, then the line, before a field of it is written (WS-13 E1
        # BL6): the write would take the line first, and the issue dialog takes them the
        # other way round.
        try:
            await finished_stock.lock_line(db, line)
        except finished_stock.FinishedStockError as e:
            raise HTTPException(status_code=e.status, detail=str(e)) from e
    if expected is not None:
        status = await db.scalar(select(Project.status).where(Project.id == project_id))
        if line.quantity != expected or status != "active":
            raise LineChanged
    fit_snapshot = None
    fit_selection = None
    if data.plate_fit is not None:
        if data.plate_fit.replace_pending:
            await creds.check(PLATE_FIT_QUEUE_GATE)
        if data.quantity is None or data.model_fields_set - {"quantity", "plate_fit"}:
            raise fit_error(plate_fit.FitError("invalid_plan", 422))
        try:
            fit_snapshot = await plate_fit.load(
                db,
                project_id,
                line_id,
                data.plate_fit.plate_ids,
                replace_pending=data.plate_fit.replace_pending,
                lock_pending=data.plate_fit.replace_pending,
            )
            fit_selection = await plate_fit.disk(lambda: plate_fit.confirm(fit_snapshot, data.quantity, data.plate_fit))
            if fit_selection.from_finished or fit_selection.from_kits or fit_selection.stock_parts:
                await ensure(creds, Permission.STOCK_MOVE)
        except plate_fit.FitError as e:
            raise fit_error(e) from e
    if line.mode != "parts" and finished_stock.moved(line):
        # After the first movement the ready units are only added to — through «take from
        # stock» — the kits only come DOWN (spec workshop-order-issue-followups, rule 42: back
        # onto the shelf, the prints already made take their place), and the quantity stays
        # above what went out and what is held.
        if "from_finished" in data.model_fields_set:
            raise HTTPException(status_code=409, detail=LINE_MOVED)
        if "from_stock_units" in data.model_fields_set:
            live = await part_stock.reserved_units_for_line(db, line)
            if data.from_stock_units is None or data.from_stock_units > live:
                raise HTTPException(status_code=409, detail=LINE_MOVED)
        if "quantity" in data.model_fields_set:
            await finished_stock.lock_line(db, line)
            floor = (line.issued or 0) + finished_stock.held_units(line)
            if data.quantity is not None and data.quantity < floor:
                raise HTTPException(
                    status_code=409,
                    detail=f"The quantity cannot go below what is issued and held for this order ({floor})",
                )
    if line.extra_percentages and data.quantity is not None:
        # A smaller BOM must still contain every extra part already issued or held.
        comp = await part_stock.line_composition_of(db, line)
        proposed = SimpleNamespace(mode=line.mode, quantity=data.quantity, extra_percentages=line.extra_percentages)
        wanted = extra_parts_for_line(proposed, comp)
        counters = (await part_stock.line_part_stock(db, [line.id])).get(line.id, {})
        if any(wanted.get(pid, 0) < row.issued + part_stock.part_held(row) for pid, row in counters.items()):
            raise HTTPException(status_code=409, detail="Additional parts already issued or held cannot be removed")
    wants_finished = data.from_finished is not None
    if wants_finished:
        # Ready units are taken only by an ACTIVE order (spec workshop-add-to-order,
        # rule 7): a completed one already shipped what it held, and a reservation
        # made now would hang on the shelf for ever. Unlike the kits (Ruling 33) —
        # correcting them on a completed order puts parts back where they are.
        status = await db.scalar(select(Project.status).where(Project.id == project_id))
        if status != "active":
            raise HTTPException(status_code=409, detail="Only an active order takes finished goods from stock")
    # Read before the write: the journal says what changed, not what was sent.
    tracked = ("quantity", "material", "color", "note")
    before = {field_name: getattr(line, field_name) for field_name in tracked}
    stock_before = await part_stock.reserved_units_for_line(db, line)
    finished_before = await finished_stock.held_for_line(db, line.id)
    # Taking MORE off a shelf moves stock; giving back is the edit's own consequence
    # (WS-13 E13 O23). Asked here — under the line's locks, before the first write (O22).
    takes_more = (wants_finished and data.from_finished > (line.from_finished or 0)) or (
        data.from_stock_units is not None and data.from_stock_units > stock_before
    )
    if takes_more:
        await ensure(creds, Permission.STOCK_MOVE)
    for field_name in data.model_fields_set - {"from_stock_units", "from_finished", "plate_fit"}:
        setattr(line, field_name, getattr(data, field_name))
    try:
        if wants_finished:
            # Ready units first (rule 6); the kits below are fitted into what is left.
            # The number is the line's total, issued units included (rule 1).
            await finished_stock.reserve_for_line(db, line, min(data.from_finished, line.quantity), actor=actor)
        elif line.from_finished > line.quantity and await finished_stock.held_for_line(db, line.id):
            # The quantity came down under the ready units the line still holds: they
            # are fitted too, whether or not a kits number came with it (final review
            # I3). Only downwards — a quantity going up does not help itself to more.
            await finished_stock.reserve_for_line(db, line, line.quantity, actor=actor)
    except finished_stock.FinishedStockError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e
    if data.from_stock_units is not None:
        # ⚠️ The fourth reservation door, and the one that is deliberately NOT
        # gated on :func:`_consumed_its_stock` (Ruling 33). Cancelling, deleting
        # a line and deleting the order all withhold the release from a
        # completed order because none of them says anything about the kits —
        # they dispose of paperwork, and the parts shipped. Typing a new number
        # into this field DOES say something about them: it is the operator
        # correcting what the order took off the shelf, and refusing it on a
        # completed order would leave a mistake with no door to fix it through.
        #
        # Rewritten, never adjusted by a difference: ``reserve_for_line``
        # releases what this line holds and takes the new number off the shelf
        # again, in this same transaction. Editing 3 → 3 must therefore still
        # end at 3, which is why the release comes first — the product's
        # balance already has this line's own kits subtracted from it.
        # Fitted under the line's ready units — held and issued alike (rule 6).
        await _reserve(db, line, min(data.from_stock_units, max(0, line.quantity - line.from_finished)), actor)
    else:
        # Ruling 16, now over both shelves (spec workshop-add-to-order, rule 6): what
        # the line takes never exceeds its quantity. The quantity came down, or the
        # ready units grew, past it: the KITS go back first — the ready units were
        # fitted above. Only ever downwards.
        kits = await part_stock.reserved_units_for_line(db, line)
        # What the shelf already gave the line, assembled and received included, less what was
        # written off (it is needed again — spec workshop-order-issue-followups, rule 47): the
        # same room both «take from stock» doors fill (final review I1).
        fitted = max(0, line.quantity - finished_stock.covered_units(line))
        if line.extra_percentages and data.model_fields_set & {"quantity", "from_finished"}:
            await part_stock.fit_reservation_for_line(db, line, fitted)
        elif kits > fitted:
            await _reserve(db, line, fitted, actor)
        elif data.model_fields_set & {"quantity", "from_finished"}:
            await part_stock.fit_reservation_for_line(db, line, fitted)
    if fit_snapshot is not None:
        # The ordinary writer may fit reservations down. Accept only if its
        # actual result still has exactly the reviewed whole-plate solution.
        try:
            await plate_fit.remove_reviewed_pending(db, fit_snapshot)
        except plate_fit.FitError as e:
            raise fit_error(e) from e
        if fit_selection.from_finished or fit_selection.from_kits or fit_selection.stock_parts:
            try:
                taken = await stock_offers.take(
                    db,
                    project,
                    {line_id: (fit_selection.from_finished, fit_selection.from_kits, fit_selection.stock_parts)},
                    actor=actor,
                )
                if len(taken) != 1 or (taken[0].got_finished, taken[0].got_kits, taken[0].got_parts) != (
                    fit_selection.from_finished,
                    fit_selection.from_kits,
                    fit_selection.stock_parts,
                ):
                    raise plate_fit.FitError("stale")
            except (stock_offers.StockOfferError, finished_stock.FinishedStockError, part_stock.PartStockError) as e:
                raise fit_error(plate_fit.FitError("stale")) from e
            except plate_fit.FitError as e:
                raise fit_error(e) from e
        await db.flush()
        try:
            after_fit = await plate_fit.load(db, project_id, line_id, data.plate_fit.plate_ids)
            runs = {r.plate_id: r.count for r in data.plate_fit.runs}
            if plate_fit.option(after_fit, line.quantity, [runs.get(p.id, 0) for p in after_fit.plates]) is None:
                raise plate_fit.FitError("stale")
        except plate_fit.FitError as e:
            raise fit_error(e) from e
    changes = {name: [before[name], getattr(line, name)] for name in tracked if getattr(line, name) != before[name]}
    stock_after = await part_stock.reserved_units_for_line(db, line)
    if stock_after != stock_before:
        changes["from_stock"] = [stock_before, stock_after]
    finished_after = await finished_stock.held_for_line(db, line.id)
    if finished_after != finished_before:
        changes["from_finished"] = [finished_before, finished_after]
    if changes:
        product = await db.get(Product, line.product_id)
        await order_journal.record(
            db,
            project_id,
            "line_changed",
            {
                "line_id": line.id,
                "product": product.name if product else None,
                "changes": changes,
                **({"source": source} if source else {}),
            },
            actor=actor,
        )
    if fit_snapshot is not None and fit_snapshot.removable:
        product = await db.get(Product, line.product_id)
        await order_journal.record(
            db,
            project_id,
            "line_rebalanced",
            {
                "line_id": line.id,
                "product": product.name if product else None,
                "removed_auto_ids": [item.id for item in fit_snapshot.removable],
            },
            actor=actor,
        )
