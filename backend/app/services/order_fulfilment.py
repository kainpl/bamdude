"""An order's goods assembled, received and issued in batches — one function reads, one performs
(spec workshop-order-issue, rules 11, 12, 24).

:func:`state` is what the issue window shows and what :func:`apply` checks against: the same
arithmetic for the display and for the act. ``apply`` reads it again under the locks, refuses any
number above it with a sentence (409 — never clamped: an issue is physical units handed over) and
writes nothing then. A request that names the newest document its window saw is refused when
there is a newer one (:class:`DocumentSince`): a lost answer pressed again hands nothing over
twice. Otherwise, per line, assemble → receive → write off → issue, one :class:`StockIssue` for
the whole request, the journal, and — asked and allowed — the order closed. It writes through the
ledgers' own writers only (``finished_stock``, ``part_stock``, ``stock_issues``) and never commits.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field, replace

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.database import take_write_lock
from backend.app.core.lock_ledger import ORDER, before_lock, ledger
from backend.app.models.product import Product, ProductPart
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine, ProjectLinePartStock
from backend.app.models.stock_issue import StockIssue
from backend.app.models.stock_write_off import StockWriteOff
from backend.app.models.user import User
from backend.app.services import (
    finished_stock,
    order_journal,
    part_stock,
    print_pieces,
    stock_issues,
    stock_write_offs,
)
from backend.app.services.entity_codes import code_for
from backend.app.services.order_metrics import (
    LineFigures,
    OrderContext,
    PartFigures,
    attribute,
    gone_by_line_part,
    load_order_context,
    order_parts,
    shortage,
    shortage_of_parts,
    shortest_line,
)
from backend.app.services.product_gate import ProductBusy, product_gate
from backend.app.services.stock_issues import Recipient

# WS-13 E1 BL2: the set of products changed between the read and the gates.
ORDER_CHANGED = "The order changed while this was being saved – try again"


async def lock_order(db: AsyncSession, project_id: int) -> None:
    """The order row, ``FOR NO KEY UPDATE`` (spec WS-13 E1, BL0 class 3): before any
    stock position or line. A door that ends by changing the order — completing it,
    cancelling it — otherwise took the row by that late UPDATE, after the positions
    another door holds while it waits on the order: the same crosswise wait as a line
    before its position. ``NO KEY UPDATE`` is the mode an UPDATE of the row takes
    anyway, so the later UPDATE never upgrades it, and inserts that merely reference
    the order (journal, lines, issues) are not blocked by it."""
    held = ledger(db)
    if held.holds("projects", project_id):
        return
    before_lock(db, "projects", project_id, ORDER)  # the order monitor (WS-13 E1 BL2)
    await take_write_lock(db, Project.__table__, project_id)
    await db.execute(select(Project.id).where(Project.id == project_id).with_for_update(key_share=True))
    held.note("projects", project_id, ORDER)


async def lock_orders(db: AsyncSession, project_ids) -> None:
    """The orders a print leaves or joins, locked as receiving locks them (WS-13 E13 V04): the
    order row, ascending id, BEFORE C1 is read. Receiving takes the same row before it reads
    what the order's prints made, so an exit and a receipt never both pass on what they each
    read — whichever comes second reads the other's result. The class-3 lock of the protocol
    (products → projects → …): a door that holds it takes only higher classes after it."""
    for project_id in sorted({pid for pid in project_ids if pid is not None}):
        await lock_order(db, project_id)


class FulfilmentError(Exception):
    """A batch the order refuses; ``status`` is the HTTP answer."""

    def __init__(self, detail: str, status: int = 409) -> None:
        super().__init__(detail)
        self.status = status


@dataclass(frozen=True, slots=True)
class Documents:
    """The newest documents of an order, 0 for none: the numbers are never given out again."""

    issue_id: int
    write_off_id: int


async def documents(db: AsyncSession, project_id: int) -> Documents:
    newest = [
        await db.scalar(select(func.max(table.id)).where(table.project_id == project_id))
        for table in (StockIssue, StockWriteOff)
    ]
    return Documents(newest[0] or 0, newest[1] or 0)


class DocumentSince(FulfilmentError):
    """A document was made for the order after the window that sends this was opened."""

    def __init__(self, message: str, issue: StockIssue | None, write_off_id: int | None) -> None:
        super().__init__(message)
        self.issue = issue
        self.write_off_id = write_off_id


@dataclass(frozen=True, slots=True)
class PartState:
    part_id: int
    name: str
    wanted: int
    can_receive: int
    held: int
    issued: int
    #: Written off under the order (spec workshop-order-issue-followups, rule 44).
    written_off: int = 0
    stock_qty: int = 0


@dataclass(frozen=True, slots=True)
class LineState:
    line_id: int
    product_id: int
    product_name: str
    mode: str
    ordered: int
    from_finished: int
    #: The line's live kit reservation.
    kits_reserved: int
    can_assemble: int
    can_receive: int
    #: On the shelf under the order (spec rule 7).
    held: int
    issued: int
    #: Written off under the order — a parts line sums its parts' (followups, rule 44).
    written_off: int = 0
    #: A parts line's parts, each counted on its own; empty for a product line.
    parts: list[PartState] = field(default_factory=list)
    #: A product without printed components can be received on trust.
    bought_only: bool = False
    #: Printed beyond the line's quantity: so many more units could be received were it raised by them.
    over: int = 0

    @property
    def fully_issued(self) -> bool:
        if self.mode == "parts":
            return all(part.issued >= part.wanted for part in self.parts)
        return self.issued >= self.ordered and all(part.issued >= part.wanted for part in self.parts)

    @property
    def fully_stocked(self) -> bool:
        """Everything ordered is on the shelf for the order or issued (spec
        workshop-order-issue-followups, rule 36) — what an order without a customer closes on."""
        if self.mode == "parts":
            return all(part.issued + part.held >= part.wanted for part in self.parts)
        return self.issued + self.held >= self.ordered and all(
            part.issued + part.held >= part.wanted for part in self.parts
        )


@dataclass(frozen=True, slots=True)
class OrderState:
    lines: list[LineState]
    ordered: int
    issued: int
    held: int
    fully_issued: bool
    #: The order's totals of what a batch could do now — the banner's numbers, so no
    #: reader adds the rows up (a parts line counts its parts).
    can_assemble: int = 0
    can_receive: int = 0
    can_issue: int = 0
    #: No customer: the order closes into free stock once everything is received
    #: (spec workshop-order-issue-followups, rules 35–36).
    closes_to_stock: bool = False
    #: What completing asks — fully issued, or fully on the shelf when it closes to stock (rule 40).
    can_complete: bool = False


@dataclass(frozen=True, slots=True)
class DispatchProgress:
    ordered: int
    issued: int
    held: int
    available: int
    outstanding: int
    shortfall: int


def dispatch_progress(state: OrderState) -> DispatchProgress:
    """Count goods available for dispatch using the issue dialog's shared print budget."""
    outstanding = max(0, state.ordered - state.issued)
    # The dialog can receive purchases on trust. Only received ones are on hand.
    on_trust = sum(row.can_receive for row in state.lines if row.mode == "product" and row.bought_only)
    available = min(outstanding, max(0, state.can_issue - on_trust))
    return DispatchProgress(
        ordered=state.ordered,
        issued=state.issued,
        held=state.held,
        available=available,
        outstanding=outstanding,
        shortfall=outstanding - available,
    )


@dataclass(frozen=True, slots=True)
class LineRequest:
    line_id: int
    assemble: int = 0
    receive: int = 0
    issue: int = 0
    #: A parts line's numbers: ``part_id → (receive, issue)``.
    parts: dict[int, tuple[int, int]] = field(default_factory=dict)
    #: Units written off (spec workshop-order-issue-followups, rule 46).
    write_off: int = 0
    #: A parts line's write-offs: ``part_id → n``.
    parts_write_off: dict[int, int] = field(default_factory=dict)

    def numbers(self) -> list[int]:
        return [
            self.assemble,
            self.receive,
            self.write_off,
            self.issue,
            *(n for pair in self.parts.values() for n in pair),
            *self.parts_write_off.values(),
        ]


def _unreceived(ctx: OrderContext, line, pf: PartFigures, received: int) -> int:
    """The good parts the line's own prints made that no receipt or assembly took yet."""
    taken = max(0, received * pf.per - pf.stock_used_qty) + ctx.made_by_line_part.get((line.id, pf.part_id), 0)
    return max(0, pf.kept - taken)


def _over(ctx: OrderContext, line, figs: LineFigures, row: LineState, room: dict[int, int]) -> int:
    """``LineState.over``, out of the ``room`` every line of the order has left. What it names it takes from
    there, so that two lines do not name the same parts."""
    kit = [pf for pf in figs.parts if pf.per > 0]
    if row.can_receive < line.quantity - _covered(line, row.kits_reserved) - (line.received or 0) or not kit:
        return 0  # short of prints itself, or received on trust
    spares = {part.part_id: part.can_receive - part.stock_qty for part in row.parts}
    units, loose = [], {}
    for pf in kit:
        stock = max(0, pf.allocated_qty - row.kits_reserved * pf.per)
        used = max(0, row.can_receive * pf.per - stock)
        printed = _unreceived(ctx, line, pf, line.received or 0) - used - spares.get(pf.part_id, 0)
        loose[pf.part_id] = max(0, stock - row.can_receive * pf.per)
        units.append((min(max(0, printed), max(0, room[ctx.object_of(pf.part_id)])) + loose[pf.part_id]) // pf.per)
    for pf in kit:
        room[ctx.object_of(pf.part_id)] -= max(0, min(units) * pf.per - loose[pf.part_id])
    return min(units)


def _covered(line, kits: int) -> int:
    """The units the shelf and the kits already cover: no printed work to receive. A written-off one is to be
    made again (followups, rule 47)."""
    return (line.from_finished or 0) + kits + (line.assembled or 0) - (line.written_off or 0)


def _product_line(ctx: OrderContext, line, figs: LineFigures, name: str, room: dict[int, int], counters) -> LineState:
    kits = min(
        ctx.reserved_by_line.get(line.id, 0),
        max(
            0,
            line.quantity
            - (line.from_finished or 0)
            - (line.assembled or 0)
            - (line.received or 0)
            + (line.written_off or 0),
        ),
    )
    from_finished, assembled, received = line.from_finished or 0, line.assembled or 0, line.received or 0
    written_off = line.written_off or 0
    # What is received covers the printed units from before (defects recorded later can make
    # ``units_printed`` smaller than ``received`` — then there is simply nothing more).
    uncovered = line.quantity - _covered(line, kits)
    kit = [pf for pf in figs.parts if pf.per > 0]
    if kit:
        partial = {pf.part_id: max(0, pf.allocated_qty - kits * pf.per) for pf in kit}
        can_receive = max(0, uncovered - received)
        # Attribution admits only prints compatible with THIS line's material and
        # composition. The order-wide budget additionally prevents receiving the
        # same output again after attribution moves it to a sibling line.
        can_receive = min(
            can_receive,
            *(
                (
                    min(max(0, room[ctx.object_of(pf.part_id)]), _unreceived(ctx, line, pf, received))
                    + partial[pf.part_id]
                )
                // pf.per
                for pf in kit
            ),
        )
        for pf in kit:
            room[ctx.object_of(pf.part_id)] -= max(0, can_receive * pf.per - partial[pf.part_id])
    else:
        # Nothing to print (a kit of bought parts): its units are received as they come
        # (final review M4) — otherwise such an order could never be issued and closed.
        can_receive = max(0, uncovered - received)
    # A kit is assembled only into a unit the order still needs: past the quantity it
    # would leave finished units held for an order that closes (spec rule 12).
    covered = from_finished + assembled + received - written_off
    extras = []
    for pf in kit:
        if not pf.extra_qty:
            continue
        row = counters.get(pf.part_id)
        extra_received = row.received if row is not None else 0
        extra_written_off = row.written_off if row is not None else 0
        # The main receipt has first call on the loose allocation. The number
        # exposed for extras is what is left after that maximum receipt.
        stock = max(0, pf.allocated_qty - kits * pf.per - can_receive * pf.per)
        # Extras obey the same line eligibility and shared-output budget as the
        # main kit. Its maximum receipt has already claimed printed components.
        eligible = max(0, _unreceived(ctx, line, pf, received) - max(0, can_receive * pf.per - partial[pf.part_id]))
        extra_can_receive = min(
            max(0, pf.extra_qty + extra_written_off - extra_received),
            min(max(0, room[ctx.object_of(pf.part_id)]), eligible) + stock,
        )
        from_stock = min(extra_can_receive, stock)
        room[ctx.object_of(pf.part_id)] -= extra_can_receive - from_stock
        extras.append(
            PartState(
                part_id=pf.part_id,
                name=pf.name,
                wanted=pf.extra_qty,
                can_receive=extra_can_receive,
                held=part_stock.part_held(row) if row is not None else 0,
                issued=row.issued if row is not None else 0,
                written_off=extra_written_off,
                stock_qty=from_stock,
            )
        )
    return LineState(
        line_id=line.id,
        product_id=line.product_id,
        product_name=name,
        mode=line.mode,
        ordered=line.quantity,
        from_finished=from_finished,
        kits_reserved=kits,
        can_assemble=max(0, min(kits, line.quantity - covered)),
        can_receive=can_receive,
        held=finished_stock.held_units(line),
        issued=line.issued or 0,
        written_off=written_off,
        parts=extras,
        bought_only=not kit,
    )


def _parts_line(ctx: OrderContext, line, figs: LineFigures, name: str, room: dict[int, int], counters) -> LineState:
    parts = []
    # The parts with a shelf — the ones the parts ledger can hold for the order.
    for pf in figs.parts:
        if pf.per <= 0 or not pf.shelf:
            continue
        row = counters.get(pf.part_id)
        received = row.received if row is not None else 0
        written_off = row.written_off if row is not None else 0
        # A written-off part is to be made again (followups, rule 47).
        shared = ctx.object_of(pf.part_id)
        can_receive = min(max(0, min(pf.per + written_off, pf.kept) - received), max(0, room[shared]))
        room[shared] -= can_receive
        parts.append(
            PartState(
                part_id=pf.part_id,
                name=pf.name,
                wanted=pf.per,
                can_receive=can_receive,
                held=part_stock.part_held(row) if row is not None else 0,
                issued=row.issued if row is not None else 0,
                written_off=written_off,
            )
        )
    return LineState(
        line_id=line.id,
        product_id=line.product_id,
        product_name=name,
        mode=line.mode,
        ordered=sum(part.wanted for part in parts),
        from_finished=0,
        kits_reserved=0,
        can_assemble=0,
        can_receive=0,
        held=sum(part.held for part in parts),
        issued=sum(part.issued for part in parts),
        written_off=sum(part.written_off for part in parts),
        parts=parts,
    )


async def moved_line_ids(db: AsyncSession, lines: Sequence[ProjectLine]) -> set[int]:
    """The lines whose stock has moved (spec rule 13): a product line assembled, received
    or issued something; a parts line received or issued a part. One read for the parts lines."""
    moved = {line.id for line in lines if line.mode != "parts" and finished_stock.moved(line)}
    counters = await part_stock.line_part_stock(
        db, [line.id for line in lines if line.mode == "parts" or line.extra_percentages]
    )
    for line_id, rows in counters.items():
        if any(row.received + row.issued > 0 for row in rows.values()):
            moved.add(line_id)
    return moved


async def load_context(db: AsyncSession, project: Project) -> OrderContext:
    """The order's context, as ``state`` reads it — for a reader that also needs the
    context itself (the issue dialog's configuration captions, WS-13 E6 H04)."""
    ctx = await load_order_context(db, project.id)
    if ctx is None:
        raise FulfilmentError("Project not found", 404)
    return ctx


async def state(
    db: AsyncSession,
    project: Project,
    *,
    to_stock: bool | None = None,
    ctx: OrderContext | None = None,
    figures: dict[int, LineFigures] | None = None,
) -> OrderState:
    """What each line can assemble, receive and issue now — the order's context and the
    parts lines' counters read once each, whatever the order's size. ``to_stock`` overrides
    "has no customer" for a request that changes the customer as it completes (rule 35).

    ``ctx`` — a context the caller already read with ``load_context``, computed over as is;
    ``figures`` may reuse attribution from that same context. Writers pass neither
    and continue reading and attributing under their own locks."""
    if ctx is None:
        ctx = await load_context(db, project)
    if figures is None:
        figures, _other = attribute(ctx)
    counters = await part_stock.line_part_stock(
        db, [line.id for line in ctx.lines if line.mode == "parts" or line.extra_percentages]
    )
    return state_from_context(
        ctx, figures, counters, to_stock=project.customer_id is None if to_stock is None else to_stock
    )


def state_from_context(
    ctx: OrderContext,
    figures: dict[int, LineFigures],
    counters: dict[int, dict[int, ProjectLinePartStock]],
    *,
    to_stock: bool,
) -> OrderState:
    """Use the same snapshot for the order summary and the issue dialog."""
    kept, received = order_parts(ctx, figures)
    # What the order's prints hold beyond what its lines received — shared out in line order.
    room: dict[int, int] = defaultdict(int, {key: kept[key] - received[key] for key in set(kept) | set(received)})
    lines = []
    for line in ctx.lines:
        product = ctx.products_by_id.get(line.product_id)
        name = product.name if product is not None else ""
        if line.mode == "parts":
            lines.append(_parts_line(ctx, line, figures[line.id], name, room, counters.get(line.id, {})))
        else:
            lines.append(_product_line(ctx, line, figures[line.id], name, room, counters.get(line.id, {})))
    # Only what no line has a use for: after all of them.
    lines = [
        replace(row, over=_over(ctx, line, figures[line.id], row, room)) if row.mode == "product" else row
        for line, row in zip(ctx.lines, lines, strict=True)
    ]
    closes = to_stock
    fully_issued = all(row.fully_issued for row in lines)
    return OrderState(
        lines=lines,
        ordered=sum(row.ordered + (sum(p.wanted for p in row.parts) if row.mode == "product" else 0) for row in lines),
        issued=sum(row.issued + (sum(p.issued for p in row.parts) if row.mode == "product" else 0) for row in lines),
        held=sum(row.held + (sum(p.held for p in row.parts) if row.mode == "product" else 0) for row in lines),
        fully_issued=fully_issued,
        closes_to_stock=closes,
        can_complete=all(row.fully_stocked for row in lines) if closes else fully_issued,
        can_assemble=sum(row.can_assemble for row in lines),
        can_receive=sum(row.can_receive + sum(p.can_receive for p in row.parts) for row in lines),
        can_issue=sum(
            row.held
            + row.can_assemble
            + row.can_receive
            + sum(p.can_receive + (p.held if row.mode == "product" else 0) for p in row.parts)
            for row in lines
        ),
    )


async def let_prints_leave(db: AsyncSession, project_id: int, archive_ids: Sequence[int]) -> None:
    """Refuse taking prints out of an order when the order's remaining prints would no
    longer cover what its lines received and what it gave to free stock (final review C1;
    spec drukarmy-shipping, §6): those parts are on the shelf already — or with the customer —
    and un-filing would credit them to the free parts shelf a second time. A print beyond
    that may leave, and what the order took of it is the other prints' then (``print_pieces.pass_on``):
    the caller takes it out in this transaction. A defect takes nothing off this either: the pieces it hides
    may be the ones that were received (goods received before m338 do not say of which print), and would be there
    again if it turns out a mistake.

    Only what the leaving makes WORSE is refused: an order that is short already (a print
    left it before the free stock was asked about) lets an unrelated print go. One whose own pieces were taken
    does not go by that: the shortage may be the very goods it was filed away from."""
    ctx = await load_order_context(db, project_id)
    if ctx is None or not archive_ids:
        return
    from backend.app.services.order_recount import ensure_history_can_change

    await ensure_history_can_change(db, project_id, [a for a in ctx.archives if a.id in set(archive_ids)])
    leaving = set(archive_ids)

    def without(order: OrderContext) -> OrderContext:
        return replace(order, archives=[archive for archive in order.archives if archive.id not in leaving])

    worse = any(now > then for then, now in zip(_short(ctx), _short(without(ctx)), strict=True))
    if worse or not await _passed_on(db, ctx, leaving, without):
        raise FulfilmentError("These prints went onto the shelf for the order – they cannot leave it")


async def let_prints_move(db: AsyncSession, project_id: int, archive_ids: Sequence[int], line_id: int | None) -> None:
    """Refuse filing prints of an order under another of its lines (None – under none), when the goods
    received from them would be received there again. Filed by hand under a line of a product that does not
    have its plate, a print answers for that product's part only while it stands there. The other way about it
    may go: it answers for its own product's part wherever it is filed.

    The prints say how much of each was taken. Goods received before that was written down (m338) are asked about
    by all that was made, the defective pieces too: nothing tells a defect found after such a receipt, which takes
    nothing from it, from one found before, which these prints made up for. So of those, as many pieces as the
    order's own defects may be received once more – never more than were printed."""
    ctx = await load_order_context(db, project_id)
    if ctx is None:
        return

    def moved(order: OrderContext) -> OrderContext:
        return order.refiled(archive_ids, line_id)

    if _short(moved(ctx))[1] > _short(ctx)[1] or not await _passed_on(db, ctx, archive_ids, moved):
        raise FulfilmentError("Goods of their line were received from these prints – they cannot move to another line")


async def let_line_go(db: AsyncSession, project_id: int, line_id: int) -> None:
    """Before a line is removed. Its prints stay in the order, and what the line received of them or gave to free
    stock is written on them as used (``print_pieces.keep_used``): another line, or the next one of this product,
    has only the rest.

    Refused when the goods of another line would be left without the prints they came from: only the filing under
    this line said what these answer for, or that parts of two products are one. By the same two rules as
    :func:`let_prints_move`."""
    ctx = await load_order_context(db, project_id)
    if ctx is None:
        return
    # Before its goods are written on the prints: while they are there and in its books too, it is short by them.
    beyond, before = _short(ctx)[1], shortage_of_parts(ctx)
    await print_pieces.keep_used(db, project_id, line_id)
    ctx = await load_order_context(db, project_id)
    then = ctx.without_line(line_id)
    unfiled = [archive.id for archive in ctx.archives if archive.project_line_id == line_id]
    if _short(then)[1] <= beyond and await _passed_on(db, ctx, unfiled, lambda order: order.without_line(line_id)):
        return
    name = ctx.products_by_id[shortest_line(then, before).product_id].name
    raise FulfilmentError(
        f"The goods received for «{name}» would be left without their prints – "
        f"file those prints under a line of «{name}» first"
    )


async def _passed_on(
    db: AsyncSession, ctx: OrderContext, archive_ids: Collection[int], change: Callable[[OrderContext], OrderContext]
) -> bool:
    """What the order took of these prints is the others' from now on (``print_pieces.pass_on``); False – they do
    not have so many. Somebody holds one of the others: they are changing it, and may wait for these."""
    if not ctx.took_of([archive.id for archive in ctx.archives]):
        return True
    try:
        return await print_pieces.pass_on(db, ctx.project.id, archive_ids, change)
    except ProductBusy as busy:
        raise FulfilmentError(ORDER_CHANGED, 409) from busy


def _short(ctx: OrderContext) -> tuple[int, int]:
    """``order_metrics.shortage`` over all the order's objects: these are not the same in two states of an order –
    only the prints of now say which parts of two products are one."""
    short = shortage(ctx).values()
    return sum(good for good, _made in short), sum(made for _good, made in short)


def _check(row: LineState, request: LineRequest) -> None:
    """Refuse the first number above what ``row`` allows — the order is assemble, receive,
    issue, because what is issued may come from the first two of the same request."""
    name = row.product_name
    if row.mode == "parts" and (request.assemble or request.receive or request.issue or request.write_off):
        raise FulfilmentError(f"«{name}» is received and issued part by part", 422)
    if row.mode == "product" and not row.parts and (request.parts or request.parts_write_off):
        raise FulfilmentError(f"«{name}» is issued as whole units", 422)
    if row.parts or request.parts or request.parts_write_off:
        by_id = {part.part_id: part for part in row.parts}
        for part_id in sorted(set(request.parts) | set(request.parts_write_off)):
            part = by_id.get(part_id)
            if part is None:
                raise FulfilmentError(f"«{name}» does not count this part", 422)
            receive, issue = request.parts.get(part_id, (0, 0))
            write_off = request.parts_write_off.get(part_id, 0)
            if receive > part.can_receive:
                raise FulfilmentError(f"«{name}», {part.name}: only {part.can_receive} can be received")
            if write_off > part.held + receive:
                raise FulfilmentError(f"«{name}», {part.name}: only {part.held + receive} can be written off")
            if issue > part.held + receive - write_off:
                raise FulfilmentError(f"«{name}», {part.name}: only {part.held + receive - write_off} can be issued")
    if row.mode == "parts":
        return
    if request.assemble > row.can_assemble:
        raise FulfilmentError(f"«{name}»: only {row.can_assemble} can be assembled")
    if request.receive > row.can_receive:
        raise FulfilmentError(f"«{name}»: only {row.can_receive} can be received")
    on_shelf = row.held + request.assemble + request.receive
    if request.write_off > on_shelf:
        raise FulfilmentError(f"«{name}»: only {on_shelf} can be written off")
    if request.issue > on_shelf - request.write_off:
        raise FulfilmentError(f"«{name}»: only {on_shelf - request.write_off} can be issued")


def _issued_after(row: LineState, request: LineRequest | None) -> bool:
    """Would ``row`` be fully issued once ``request`` is done?"""
    if row.mode == "parts":
        asked = request.parts if request is not None else {}
        return all(part.issued + asked.get(part.part_id, (0, 0))[1] >= part.wanted for part in row.parts)
    asked = request.parts if request is not None else {}
    return row.issued + (request.issue if request is not None else 0) >= row.ordered and all(
        part.issued + asked.get(part.part_id, (0, 0))[1] >= part.wanted for part in row.parts
    )


def _stocked_after(row: LineState, request: LineRequest | None) -> bool:
    """Would everything ``row`` ordered be on the shelf or issued once ``request`` is done (rule 36)?"""
    if request is None:
        return row.fully_stocked
    if row.mode == "parts":
        return all(
            part.issued
            + part.held
            + request.parts.get(part.part_id, (0, 0))[0]
            - request.parts_write_off.get(part.part_id, 0)
            >= part.wanted
            for part in row.parts
        )
    return row.issued + row.held + request.assemble + request.receive - request.write_off >= row.ordered and all(
        part.issued
        + part.held
        + request.parts.get(part.part_id, (0, 0))[0]
        - request.parts_write_off.get(part.part_id, 0)
        >= part.wanted
        for part in row.parts
    )


async def close(
    db: AsyncSession, project: Project, lines: Sequence[ProjectLine], *, to_stock: bool, actor: User | None
) -> None:
    """What completing does to the order's stock (spec workshop-order-issue, rule 12;
    followups, rule 37): kits nobody assembled go back on the shelf; an order closing to stock
    also puts everything it holds into free stock — the cancel's own doors, with the status
    «completed». The caller sets the status and journals it."""
    # The gates and the order row before any position (WS-13 E1 BL0 / BL3) — already
    # held when the caller took them at its start (the PATCH door, the issue dialog),
    # and then no statement at all.
    await product_gate(db, {line.product_id for line in lines})
    await lock_order(db, project.id)
    from backend.app.services.order_plan_submission import fence

    ordered = sorted(lines, key=lambda line: line.id)
    # Positions, lines, parts — before the first line is handled (BL0).
    await finished_stock.lock_lines_with_parts(db, ordered)
    # Publication owns the line's FK KEY SHARE before its draft. Fencing
    # before the stock/line set would hold the draft while waiting on that
    # same publisher's line and create a PostgreSQL deadlock.
    await fence(db, project.id)
    if to_stock:
        # The PATCH door read the state before these locks (final review M4): a write-off or
        # a close that committed meanwhile may have taken what the check counted.
        if not (await state(db, project, to_stock=True)).can_complete:
            raise FulfilmentError("Receive everything the order needs before closing it to stock")
        product_ids = {line.product_id for line in ordered}
        names = dict((await db.execute(select(Product.id, Product.name).where(Product.id.in_(product_ids)))).all())
        created_by = actor.id if actor is not None else None
        for line in ordered:
            # Rule 37: ``returned += held`` for every line — one that only took ready units too,
            # or the completed order would lose its coverage and could be reactivated (M5).
            units = await finished_stock.give_back_for_line(db, line, actor=actor, keep_history=True)
            parts = await part_stock.return_parts_for_line(db, line, created_by=created_by)
            if units:
                payload = {"line_id": line.id, "product": names.get(line.product_id), "units": units}
                await order_journal.record(db, project.id, "goods_stocked", payload, actor=actor)
            if parts:
                part_names = dict(
                    (await db.execute(select(ProductPart.id, ProductPart.name).where(ProductPart.id.in_(parts)))).all()
                )
                payload = {
                    "line_id": line.id,
                    "product": names.get(line.product_id),
                    "parts": [[part_names.get(pid), n] for pid, n in sorted(parts.items())],
                }
                await order_journal.record(db, project.id, "goods_stocked", payload, actor=actor)
    for line in ordered:
        await part_stock.release_for_line(db, line, note=part_stock.NOTE_ORDER_COMPLETED)


async def stocked_line_ids(db: AsyncSession, lines: Sequence[ProjectLine]) -> set[int]:
    """Lines whose goods went back to free stock — a cancel or a close to stock (followups, rule 41)."""
    out = {line.id for line in lines if line.mode != "parts" and (line.returned or 0) > 0}
    counters = await part_stock.line_part_stock(
        db, [line.id for line in lines if line.mode == "parts" or line.extra_percentages]
    )
    out |= {line_id for line_id, rows in counters.items() if any(row.returned > 0 for row in rows.values())}
    return out


@dataclass(frozen=True)
class Fulfilled:
    """What one batch opened: its issue (one dispatch note) and its write-off act — each None
    when the batch issued or wrote off nothing."""

    issue: StockIssue | None
    write_off: StockWriteOff | None


async def apply(
    db: AsyncSession,
    project: Project,
    requests: Sequence[LineRequest],
    *,
    recipient: Recipient,
    waybill: str | None,
    note: str | None,
    complete: bool,
    actor: User | None,
    write_off_note: str | None = None,
    seen: Documents | None = None,
) -> Fulfilled:
    """Perform one batch in the caller's transaction; the issue and the act it opened. ``seen`` – the
    newest documents the caller knew of; None asks nothing."""
    if project.status != "active" and seen is None:
        raise FulfilmentError("Only an active order can be fulfilled")
    # Read, not the relationship: a caller may hold the order without its lines loaded.
    lines = {
        line.id: line
        for line in (await db.execute(select(ProjectLine).where(ProjectLine.project_id == project.id))).scalars()
    }
    asked: dict[int, LineRequest] = {}
    for request in requests:
        if request.line_id not in lines:
            raise FulfilmentError("Order line not found", 404)
        if request.line_id in asked:
            raise FulfilmentError("A line is named twice", 422)
        if any(n < 0 for n in request.numbers()):
            raise FulfilmentError("Quantity must be at least 0", 422)
        asked[request.line_id] = request
    if not complete and not any(n > 0 for request in asked.values() for n in request.numbers()):
        raise FulfilmentError("Nothing to do", 422)
    # A write-off says why (spec workshop-order-issue-followups, rule 46).
    writing_off = any(r.write_off or any(r.parts_write_off.values()) for r in asked.values())
    if writing_off and not (write_off_note or "").strip():
        raise FulfilmentError("A write-off needs a note", 422)

    # The products' gates (an assembly or a receipt may create a position — WS-13 E1
    # BL3), the order row, then positions in ascending id, then the lines — the order
    # every closing door takes (WS-10 M4; BL0) — and only then the numbers, read fresh
    # under the locks. The row before positions because completing ends in its UPDATE.
    await product_gate(db, {line.product_id for line in lines.values()})
    await lock_order(db, project.id)
    if seen is not None:
        # Before the status: the press that also completed the order reads about its note.
        newest = await documents(db, project.id)
        issued, written_off = newest.issue_id > seen.issue_id, newest.write_off_id > seen.write_off_id
        if issued or written_off:
            codes = [code_for("dispatch_note", newest.issue_id)] if issued else []
            codes += [code_for("write_off", newest.write_off_id)] if written_off else []
            raise DocumentSince(
                f"Made for this order after this window was opened: {', '.join(codes)}. Open it again to do more.",
                await db.get(StockIssue, newest.issue_id) if issued else None,
                newest.write_off_id if written_off else None,
            )
    behind = await db.execute(
        select(ProjectLine.id, ProjectLine.product_id).where(ProjectLine.project_id == project.id)
    )
    products = dict(behind.tuples().all())
    if lines.keys() - products.keys() or set(products.values()) - {line.product_id for line in lines.values()}:
        # A line left the order after the read above, or one of another product joined it (BL2).
        raise FulfilmentError(ORDER_CHANGED, 409)
    await finished_stock.lock_lines_with_parts(db, lines.values(), prints_of=project.id)
    # The order as it stands behind its lock (BL2, implementation review V03): the status —
    # a cancel that committed while this request waited has given the shelf back (final
    # review M1) — and the customer the issue is written to and the mode is judged by.
    seen_customer = project.customer_id
    await db.refresh(project, ["status", "customer_id", "contact_id"])
    if project.status != "active":
        raise FulfilmentError("Only an active order can be fulfilled")
    if project.customer_id != seen_customer:
        # The operator confirmed this batch for the customer the request read; an issue
        # silently written to another one — or a close to stock the order no longer asks
        # for — is refused whole: nothing moved, no document.
        raise FulfilmentError(ORDER_CHANGED, 409)
    ctx = await load_context(db, project)
    current = {row.line_id: row for row in (await state(db, project, ctx=ctx)).lines}
    before = gone_by_line_part(ctx)
    for line_id in sorted(asked):
        _check(current[line_id], asked[line_id])
    to_stock = project.customer_id is None
    if complete:
        done = _stocked_after if to_stock else _issued_after
        if not all(done(row, asked.get(row.line_id)) for row in current.values()):
            raise FulfilmentError(
                "Receive everything the order needs before closing it to stock"
                if to_stock
                else "Issue everything the order holds before completing it"
            )
    issuing = sum(request.issue + sum(i for _r, i in request.parts.values()) for request in asked.values())
    if issuing and project.customer_id is None:
        raise FulfilmentError("An issue names its customer – set the order's customer first")

    created_by = actor.id if actor is not None else None
    # One act for the batch's write-offs, its basis the order (spec
    # workshop-write-offs-and-manual-issue, item 14) — opened at the first one.
    act = None
    if writing_off:
        try:
            act = await stock_write_offs.create(db, note=write_off_note, actor=actor, project=project)
        except stock_write_offs.StockWriteOffError as e:
            raise FulfilmentError(str(e), e.status) from e
    for line_id in sorted(asked):
        line, request, name = lines[line_id], asked[line_id], current[line_id].product_name
        if request.assemble:
            await finished_stock.assemble_for_line(db, line, request.assemble, actor=actor)
            await order_journal.record(
                db,
                project.id,
                "kits_assembled",
                {"line_id": line_id, "product": name, "units": request.assemble},
                actor=actor,
            )
        if request.receive:
            await finished_stock.produce_for_line(db, line, request.receive, actor=actor)
            await order_journal.record(
                db,
                project.id,
                "goods_received",
                {"line_id": line_id, "product": name, "units": request.receive},
                actor=actor,
            )
        received = {pid: r for pid, (r, _i) in request.parts.items() if r > 0}
        if received:
            stock = {
                part.part_id: min(received.get(part.part_id, 0), part.stock_qty) for part in current[line_id].parts
            }
            await part_stock.receive_parts_for_line(db, line, received, created_by=created_by, stock_counts=stock)
            names = {part.part_id: part.name for part in current[line_id].parts}
            await order_journal.record(
                db,
                project.id,
                "goods_received",
                {
                    "line_id": line_id,
                    "product": name,
                    "parts": [[names[pid], n] for pid, n in sorted(received.items())],
                },
                actor=actor,
            )
        if request.write_off:
            await finished_stock.write_off_from_line(
                db, line, request.write_off, note=write_off_note, actor=actor, write_off_id=act.id
            )
            await order_journal.record(
                db,
                project.id,
                "goods_written_off",
                {
                    "line_id": line_id,
                    "product": name,
                    "units": request.write_off,
                    "note": write_off_note.strip(),
                    "write_off_id": act.id,
                    "write_off_code": code_for("write_off", act.id),
                },
                actor=actor,
            )
        written_off = {pid: n for pid, n in request.parts_write_off.items() if n > 0}
        if written_off:
            await part_stock.write_off_parts_for_line(
                db, line, written_off, note=write_off_note, created_by=created_by, write_off_id=act.id
            )
            names = {part.part_id: part.name for part in current[line_id].parts}
            await order_journal.record(
                db,
                project.id,
                "goods_written_off",
                {
                    "line_id": line_id,
                    "product": name,
                    "parts": [[names[pid], n] for pid, n in sorted(written_off.items())],
                    "note": write_off_note.strip(),
                    "write_off_id": act.id,
                    "write_off_code": code_for("write_off", act.id),
                },
                actor=actor,
            )
    if any(request.receive or any(r for r, _i in request.parts.values()) for request in asked.values()):
        await print_pieces.write_taken(db, project.id, before)
    if act is not None:
        try:
            await stock_write_offs.seal(db, act, actor=actor)
        except stock_write_offs.StockWriteOffError as e:
            raise FulfilmentError(str(e), e.status) from e

    issue = None
    if issuing:
        issue = await stock_issues.create(
            db,
            customer_id=project.customer_id,
            project_id=project.id,
            recipient=recipient,
            waybill=waybill,
            note=note,
            actor=actor,
        )
        for line_id in sorted(asked):
            line, request = lines[line_id], asked[line_id]
            if request.issue:
                await finished_stock.issue_from_line(db, line, request.issue, stock_issue=issue, actor=actor)
            given = {pid: i for pid, (_r, i) in request.parts.items() if i > 0}
            if given:
                await part_stock.issue_parts_for_line(db, line, given, stock_issue_id=issue.id, created_by=created_by)
        await stock_issues.seal(db, issue, actor=actor)
        await order_journal.record(
            db,
            project.id,
            "goods_issued",
            {"issue_id": issue.id, "units": issuing, "waybill": issue.waybill},
            actor=actor,
        )

    if complete:
        project.status = "completed"
        # Everything ordered went out — or, without a customer, onto free stock; kits nobody
        # assembled go back on the shelf (spec rule 12; followups, rule 37).
        await close(db, project, list(lines.values()), to_stock=to_stock, actor=actor)
        await order_journal.record(db, project.id, "status_changed", {"from": "active", "to": "completed"}, actor=actor)
    await db.flush()
    return Fulfilled(issue=issue, write_off=act)
