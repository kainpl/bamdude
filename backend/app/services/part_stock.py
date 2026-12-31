"""The only writer of ``product_part_stock_movements`` (pass 8, Decisions 1, 7).

Four callers write stock: the order page's «Списати надлишок» button, the
completion handler for a print filed under no order, the order-line dialog's
reservation, and a hand correction on the product page. All four come through
:func:`move`, because all four have to answer the same three questions — is
the reason one the readers understand, may this movement take the balance
below zero, and what actually moved — and a caller that answers them for
itself will answer at least one of them differently.

**Counted parts.** A balance is kept only for a part the product actually
counts: ``kind == "printed"`` and not marked «не рахувати» (``ignored`` — spec
workshop-order-issue-followups, rule 34). A purchased part is procurement, not
stock; a marked part is the product's own "present on the plate, not a part of
me". A zero in the kit is NOT that any more: such a part is out of the kit — it
has a balance and makes no kit. :func:`is_counted` delegates to
``line_composition.has_shelf``, the one definition the figures ask too.

**Transactions belong to the caller.** :func:`move` adds and FLUSHES, it never
commits. Editing a reservation is "release + reserve in one transaction"
(Decision 4) and banking a surplus is one movement per part (Decision 2) — a
commit inside ``move`` would tear both into halves that can each survive
alone. The flush is what makes the new row visible to the balance query that
the next ``move`` in the same transaction runs.

**Never below zero.** The ledger refuses a movement that would make a part's
balance negative — there is no such thing as owing yourself parts. The one
concession is Decision 4's stale dialog: a ``reserved_for_order`` for more
than is there reserves what is there and says so, because the operator asked
for a reservation and the honest answer is a smaller one, not an error page.

**Nothing is not a movement.** A delta of zero — asked for as zero, or clamped
to it because there was nothing left to reserve — writes no row and returns
``None``. A ledger of no-ops is a ledger nobody reads to the end, and Decision
6 puts this table in front of the operator.

**An archive's credit and its reversal are one pair, kept together.**
:func:`credit_unfiled_print` and :func:`reverse_unfiled_print` live here rather
than in the completion handler or the archive route because the two only make
sense read against each other: the first is idempotent on "this PART's share of
this archive is already on the shelf", the second on "the sum of everything
naming it is already zero". Split across two modules, one of them would
eventually be changed without the other and a print filed after the fact would
count twice — which is the exact bug Decision 3 exists to prevent.

**The writer also follows a part that stops existing.** ``product_part_id`` is
ON DELETE CASCADE, which PostgreSQL honours and SQLite does not (this codebase
never sets ``PRAGMA foreign_keys = ON``), so :func:`delete_for_part` and
:func:`repoint` exist for the routes that delete and merge parts. Left to the
FK, a deleted part's movements would survive on SQLite and count towards a part
nothing can name any more.
"""

import logging
from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field

from sqlalchemy import and_, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.database import take_write_lock
from backend.app.core.lock_ledger import PART, before_lock, ledger
from backend.app.models.archive import PrintArchive
from backend.app.models.part_stock import ProductPartStockMovement
from backend.app.models.product import Product, ProductPart, ProductPlate
from backend.app.models.project_line import ProjectLine, ProjectLinePartStock
from backend.app.services.archive_parts import load_rows
from backend.app.services.line_composition import (
    Composition,
    LineConfig,
    counted,
    default_options,
    extra_parts_for_line,
    has_shelf,
    load_line_configs,
    saved_composition,
)
from backend.app.services.order_metrics import IN_CHUNK, index_plates, products_for_print, row_quantity
from backend.app.services.product_composition import part_index

logger = logging.getLogger(__name__)

#: The two reasons that make up a line's reservation. Read as ONE sum: a
#: release is not the deletion of a reservation but a movement of its own, so
#: "what is still reserved" is ``−Σ(both)`` and never "the last row wins".
_RESERVATION_REASONS = ("reserved_for_order", "reserved_parts_for_order", "reservation_released")

#: Why the BACKEND wrote a movement — a closed set of tokens, never a sentence
#: (Ruling 17). The product page renders each of these in the operator's own
#: language, and an English sentence baked into the row is untranslatable
#: forever: it is written once and read for the life of the ledger. The only
#: free-text note is the operator's own ``manual`` adjustment, which is their
#: sentence and not ours.
#:
#: ⚠️ Closed. A new backend-written note is a new constant here AND a new
#: string in both locale files — a test pins that every ``NOTE_*`` constant in
#: this module is a member and that every member has a constant, so an
#: unlisted token cannot reach the table.
NOTE_ORDER_CANCELLED = "order_cancelled"
NOTE_LINE_DELETED = "line_deleted"
NOTE_PROJECT_DELETED = "project_deleted"
NOTE_RESERVATION_REWRITTEN = "reservation_rewritten"
NOTE_FILED_UNDER_ORDER = "filed_under_order"
NOTE_UNFILED_FROM_ORDER = "unfiled_from_order"
NOTE_COUNTED_BY_OPERATOR = "counted_by_operator"
# Defects recorded after the print was credited: the shelf is brought back to
# ``printed − defective`` by a ``manual`` movement carrying the archive's id.
NOTE_DEFECTS_RECORDED = "defects_recorded"
# Parts taken off the shelf into a finished-goods position (spec workshop-finished-goods, rule 10).
NOTE_ASSEMBLED = "assembled"
# Kits a completed order never assembled go back on the shelf (spec workshop-order-issue, rule 12).
NOTE_ORDER_COMPLETED = "order_completed"
# The print's status was changed by hand: leaving ``completed`` takes its credit off the shelf, entering it
# puts the credit on (:func:`follow_status_change`).
NOTE_STATUS_EDITED = "status_edited"

NOTE_TOKENS = (
    NOTE_ORDER_CANCELLED,
    NOTE_LINE_DELETED,
    NOTE_PROJECT_DELETED,
    NOTE_RESERVATION_REWRITTEN,
    NOTE_FILED_UNDER_ORDER,
    NOTE_UNFILED_FROM_ORDER,
    NOTE_COUNTED_BY_OPERATOR,
    NOTE_DEFECTS_RECORDED,
    NOTE_ASSEMBLED,
    NOTE_ORDER_COMPLETED,
    NOTE_STATUS_EDITED,
)

#: The one archive status a print may be credited from. Spelled here rather
#: than imported from ``order_metrics._DONE`` because that name is private;
#: the two are pinned together by ``credit_unfiled_print``'s tests.
_COMPLETED = "completed"

#: The closed set of reasons a movement may carry. Order is the reading order
#: of the spec, not a priority.
REASONS = (
    "surplus_banked",
    "unfiled_print",
    "reserved_for_order",
    "reserved_parts_for_order",
    "reservation_released",
    "manual",
    "assembled",
    # spec workshop-order-issue, rule 6 — order-bound parts, in zero-sum pairs so
    # the free balance never counts what belongs to an order.
    "made_for_order",
    "held_for_order",
    "hold_released",
    "issued_for_order",
    # spec workshop-order-issue-followups, rule 45 — broken while held, paired with hold_released.
    "written_off_for_order",
    # spec workshop-write-offs-and-manual-issue — free parts written off under an act, and
    # loose parts handed to a customer under a manual issue.
    "written_off",
    "issued",
)

#: Which way a reason is allowed to point. Banking a surplus, counting an
#: unfiled print and releasing a reservation all put parts IN; a reservation
#: takes them OUT. Only a hand correction may go either way, because only the
#: operator knows which way a miscount went. A reason pointing the wrong way is
#: a caller that has confused two operations, not stock that has moved — hence
#: ``ValueError`` and not :class:`PartStockError`.
_REQUIRED_SIGN = {
    "surplus_banked": 1,
    "unfiled_print": 1,
    "reservation_released": 1,
    "reserved_for_order": -1,
    "reserved_parts_for_order": -1,
    "assembled": -1,  # into a finished-goods position
    "made_for_order": 1,  # a parts line's printed parts onto the shelf — paired with held_for_order
    "held_for_order": -1,  # …and held off the free balance for that order
    "hold_released": 1,  # the hold lifted — paired with issued_for_order, or alone on cancel
    "issued_for_order": -1,  # handed to the customer under an issue
    "written_off_for_order": -1,  # broken while held — paired with hold_released
    "written_off": -1,  # free parts written off under an act
    "issued": -1,  # free parts handed over under a manual issue
    "manual": 0,  # either
}


class PartStockError(Exception):
    """A movement the ledger refuses. The route maps it to 409."""


def counted_part_clause():
    """SQL twin of :func:`is_counted` — for a query that filters products by it."""
    return and_(ProductPart.kind == "printed", ProductPart.ignored.is_(False))


def is_counted(part: ProductPart) -> bool:
    """Does this part have a stock balance at all.

    Printed, and not marked «не рахувати» (rule 34) — ``line_composition.has_shelf``,
    the one definition the figures ask too.
    """
    return has_shelf(part)


async def balances(db: AsyncSession, product_id: int) -> dict[int, int]:
    """``part_id → Σ delta`` for every COUNTED part of the product.

    Every counted part is in the answer, including the ones with no movement
    at all (0) — the caller asking for a product's stock wants a complete map,
    and a missing key is the shape that turns into a ``KeyError`` or a wrong
    "no stock" somewhere downstream. A purchased part, or one marked «не
    рахувати», is absent: it has no balance to have.
    """
    rows = await db.execute(
        select(ProductPart.id, func.coalesce(func.sum(ProductPartStockMovement.delta), 0))
        .outerjoin(ProductPartStockMovement, ProductPartStockMovement.product_part_id == ProductPart.id)
        .where(ProductPart.product_id == product_id, counted_part_clause())
        .group_by(ProductPart.id)
    )
    return {part_id: int(total or 0) for part_id, total in rows.all()}


async def balances_for_products(db: AsyncSession, product_ids: Sequence[int]) -> dict[int, dict[int, int]]:
    """:func:`balances` for MANY products at once — ``product_id → {part_id: Σ}``.

    ⚠️ **One statement for the whole page.** The products list shows every
    product's ``kits_available``, and calling :func:`balances` per row would put
    an N+1 over the ledger behind the catalog — the pass-6 discipline that
    ``_plates_count`` and the order loaders already follow. Chunked by
    ``order_metrics.IN_CHUNK`` for the same reason every other ``IN (...)`` list
    here is, so a farm with thousands of products does not build one enormous
    statement; a page of products is one chunk and therefore one statement, and
    ``test_the_products_list_reads_the_stock_ledger_once`` pins that.

    Same filter as :func:`balances` — counted parts only, and every one of them
    present with a 0 where nothing moved. A product whose parts are all
    purchased is ABSENT from the answer rather than mapped to an empty dict:
    the caller reads ``.get(product_id, {})`` and :func:`kits_available` says 0
    to an empty map anyway.
    """
    if not product_ids:
        return {}
    per_product: dict[int, dict[int, int]] = {}
    for start in range(0, len(product_ids), IN_CHUNK):
        rows = await db.execute(
            select(
                ProductPart.product_id,
                ProductPart.id,
                func.coalesce(func.sum(ProductPartStockMovement.delta), 0),
            )
            .outerjoin(ProductPartStockMovement, ProductPartStockMovement.product_part_id == ProductPart.id)
            .where(
                ProductPart.product_id.in_(product_ids[start : start + IN_CHUNK]),
                counted_part_clause(),
            )
            .group_by(ProductPart.product_id, ProductPart.id)
        )
        for product_id, part_id, total in rows.all():
            per_product.setdefault(product_id, {})[part_id] = int(total or 0)
    return per_product


def kits_of(part_balances: Mapping[int, int], comp: Composition) -> int:
    """Whole kits of THIS composition the free stock can make (spec
    workshop-product-variants, rules 8–9): ``min`` over its counted parts of
    ``floor(balance / per)``. A composition with no counted part makes none."""
    kit = counted(comp)
    if not kit:
        return 0
    return max(0, min(part_balances.get(p.id, 0) // per for p, per in kit))


async def line_composition_of(db: AsyncSession, line: ProjectLine) -> Composition:
    """One line's composition, read fresh — the single-line door to the one reader.

    ``populate_existing`` for the same reason :func:`counted_parts_of` has it: a
    route that edited a part earlier in this transaction must not be answered
    from the identity map's pre-edit copy.
    """
    parts = (
        (
            await db.execute(
                select(ProductPart)
                .where(ProductPart.product_id == line.product_id)
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    config = (await load_line_configs(db, [line.id])).get(line.id, LineConfig())
    defaults = (await default_options(db, [line.product_id])).get(line.product_id, {})
    return saved_composition(line, parts, config, defaults)


def lock_part_stmt(part_id: int):
    """The SELECT that takes the row lock every write rides behind.

    Two operators pressing «Зі складу» on the last three kits at the same
    moment both read a balance of 3 and both reserve it; the ledger then holds
    −6 against a stock of 3, and neither clamp fired because neither
    transaction could see the other. Locking the PART row (not the movements —
    a lock on rows that do not exist yet stops nothing) serialises the
    read-decide-write for that part.

    PostgreSQL emits ``FOR UPDATE`` and the second transaction waits.
    **SQLite's dialect emits nothing at all**, and a read taken before the
    first write runs outside any transaction — so on SQLite the lock is
    :func:`lock_part`'s ``take_write_lock``, taken BEFORE this SELECT. (This
    docstring once said SQLite's single write lock made it unnecessary; two
    hand corrections of one part both passed the balance check that way —
    final review of WS-09.) Take it through :func:`lock_part`, never alone.

    ``populate_existing`` because the identity map would otherwise hand back a
    part loaded earlier in the same transaction, ``kind`` and ``ignored``
    as they were then — and those two ARE :func:`is_counted`, the question this
    SELECT is taken for. A route that edits a part and then moves stock on it
    would decide against the pre-edit row.
    """
    return (
        select(ProductPart).where(ProductPart.id == part_id).with_for_update().execution_options(populate_existing=True)
    )


async def lock_part(db: AsyncSession, part_id: int) -> ProductPart | None:
    """The part row, locked and read fresh: SQLite's write lock first
    (``take_write_lock``), then :func:`lock_part_stmt`."""
    before_lock(db, "product_parts", part_id, PART)  # the order monitor (WS-13 E1 BL2)
    await take_write_lock(db, ProductPart.__table__, part_id)
    part = (await db.execute(lock_part_stmt(part_id))).scalar_one_or_none()
    ledger(db).note("product_parts", part_id, PART)
    return part


async def lock_parts(db: AsyncSession, parts: Sequence[ProductPart]) -> None:
    """Take :func:`lock_part_stmt` on every one of ``parts``, lowest id first.

    Every caller that DECIDES something across several parts — how many kits a
    line may reserve, how much of a surplus is still unbanked, whether an
    archive's parts are already standing on the shelf — has to hold the lock
    before it reads, or two transactions each decide against a shelf the other
    is about to empty. ``move`` locks the one part it writes, which is too late
    for a decision taken over all of them at once.

    Id order is the whole safety of it: two of these loops can never take the
    same two locks in opposite orders, so they queue instead of deadlocking.
    Sorted here rather than trusted from the caller, because the callers get
    their parts from three different queries.

    On SQLite the first :func:`lock_part` takes the database's write lock, which
    serialises the rest of the transaction.
    """
    for part in sorted(parts, key=lambda part: part.id):
        await lock_part(db, part.id)


async def _balance_of(db: AsyncSession, part_id: int) -> int:
    total = await db.scalar(
        select(func.coalesce(func.sum(ProductPartStockMovement.delta), 0)).where(
            ProductPartStockMovement.product_part_id == part_id
        )
    )
    return int(total or 0)


async def balance_of(db: AsyncSession, part_id: int) -> int:
    """The part's free balance — the sum of its movements. Callers deciding against it hold
    :func:`lock_part` first (spec workshop-write-offs-and-manual-issue, item 13)."""
    return await _balance_of(db, part_id)


async def move(
    db: AsyncSession,
    *,
    part_id: int,
    delta: int,
    reason: str,
    project_line_id: int | None = None,
    archive_id: int | None = None,
    note: str | None = None,
    created_by: int | None = None,
    stock_item_id: int | None = None,
    stock_issue_id: int | None = None,
    write_off_id: int | None = None,
) -> ProductPartStockMovement | None:
    """Write one movement and return it, or ``None`` when nothing moved.

    The returned row is the record of what actually moved, which is not always
    what was asked for: a ``reserved_for_order`` whose dialog default went
    stale between rendering and pressing OK reserves ``min(requested,
    available)`` rather than pushing the balance negative, and the caller reads
    ``-movement.delta`` to learn what it got. Every other reason carries a
    positive delta by construction, so one that would go below zero is a bug in
    the caller and is refused loudly.

    ``None`` means the movement was nothing: a delta of zero was asked for, or
    a reservation clamped to zero because the stock had already gone. Nothing
    is written in either case — a caller that needs to know whether it got a
    row must check, and one reading ``-movement.delta`` for what it reserved
    reads ``0`` out of a ``None``.

    Flushes; does **not** commit. ⚠️ ``part_id`` is NOT scoped to a product
    here — the service is handed a part, not a product and a part, so a route
    taking both from the URL must check that the part belongs to the product
    before calling, exactly as ``routes/products.py::_part`` already does.

    Raises ``ValueError`` for an argument no reader could make sense of (an
    unknown reason, a wrong sign for that reason, a part that does not exist or
    is not counted) and :class:`PartStockError` for a movement the ledger
    refuses (a balance below zero).
    """
    if reason not in REASONS:
        raise ValueError(f"unknown stock movement reason {reason!r}; expected one of {REASONS}")
    # The lock is taken before the balance is read and held to the caller's
    # commit, so a concurrent reservation cannot decide against the same stock.
    part = await lock_part(db, part_id)
    if part is None:
        # SQLite does not enforce the FK, so without this the row would be
        # written and then be invisible to every reader, which joins the part.
        raise ValueError(f"no product part {part_id}")
    if not is_counted(part):
        # Only a counted part HAS a balance (``balances`` filters on exactly
        # this), so a movement against a purchased part or one the product
        # zeroed is a row nothing would ever read back.
        raise ValueError(f"part {part_id} is not a counted printed part; it has no stock")

    balance = await _balance_of(db, part_id)
    if balance + delta < 0:
        if reason not in ("reserved_for_order", "reserved_parts_for_order"):
            raise PartStockError(
                f"movement {delta:+d} ({reason}) would take part {part_id} to {balance + delta}; "
                "stock never goes below 0"
            )
        # Decision 4's stale default: reserve what is there, say so in the row.
        logger.info("part_stock: clamping reservation of %d on part %s to the %d available", -delta, part_id, balance)
        delta = -balance

    if delta == 0:
        return None

    required = _REQUIRED_SIGN[reason]
    if required and (delta > 0) != (required > 0):
        raise ValueError(f"{reason} moves stock {'in' if required > 0 else 'out'}; got a delta of {delta:+d}")

    movement = ProductPartStockMovement(
        product_part_id=part_id,
        delta=delta,
        reason=reason,
        project_line_id=project_line_id,
        archive_id=archive_id,
        note=note,
        created_by=created_by,
        stock_item_id=stock_item_id,
        stock_issue_id=stock_issue_id,
        write_off_id=write_off_id,
    )
    db.add(movement)
    await db.flush()
    return movement


async def write_off(
    db: AsyncSession, part_id: int, qty: int, *, note: str, created_by: int | None, write_off_id: int
) -> ProductPartStockMovement:
    """Free parts written off for good under the act ``write_off_id`` (spec
    workshop-write-offs-and-manual-issue, item 9). More than the shelf holds is refused."""
    if qty < 1:
        raise ValueError("a write-off takes at least one part")
    if not (note or "").strip():
        raise PartStockError("A write-off needs a note")
    movement = await move(
        db,
        part_id=part_id,
        delta=-qty,
        reason="written_off",
        note=note.strip(),
        created_by=created_by,
        write_off_id=write_off_id,
    )
    assert movement is not None  # qty >= 1 and a refusal raises
    return movement


async def issue(
    db: AsyncSession, part_id: int, qty: int, *, created_by: int | None, stock_issue_id: int
) -> ProductPartStockMovement:
    """Free parts handed to a customer under a manual issue (spec item 10). The customer
    lives on the issue — the part ledger has no customer column."""
    if qty < 1:
        raise ValueError("an issue hands over at least one part")
    movement = await move(
        db, part_id=part_id, delta=-qty, reason="issued", created_by=created_by, stock_issue_id=stock_issue_id
    )
    assert movement is not None
    return movement


async def movements(db: AsyncSession, product_id: int, *, limit: int = 200) -> list[ProductPartStockMovement]:
    """The product's movements, newest first.

    Deliberately NOT filtered to counted parts, unlike :func:`balances`: a
    movement written before a part was zeroed or turned purchased still
    happened, and a history that hides it is not a history. ``id`` breaks the
    tie because ``created_at`` is a second-resolution server default and a
    banking run writes several rows inside one.
    """
    rows = await db.execute(
        select(ProductPartStockMovement)
        .join(ProductPart, ProductPart.id == ProductPartStockMovement.product_part_id)
        .where(ProductPart.product_id == product_id)
        .order_by(ProductPartStockMovement.created_at.desc(), ProductPartStockMovement.id.desc())
        .limit(limit)
    )
    return list(rows.scalars().all())


async def movements_across(
    db: AsyncSession,
    *,
    product_id: int | None = None,
    part_id: int | None = None,
    reason: str | None = None,
    before_id: int | None = None,
    limit: int = 50,
) -> list[tuple[ProductPartStockMovement, str, int, str]]:
    """The farm's ledger, newest first, keyset-paged: ``(movement, part name,
    product id, product name)`` per row.

    ⚠️ **Paged on ``id``, not on ``created_at``.** ``created_at`` is a
    second-resolution server default and a banking run writes several rows
    inside one second, so a cursor on it would skip or repeat rows at every
    page edge. ``id`` is monotonic on both dialects, and rows are written in
    time order, so ``ORDER BY id DESC`` is the same order :func:`movements`
    shows the product page — stated here rather than assumed.

    Like :func:`movements`, deliberately NOT filtered to counted parts: a row
    written before a part was zeroed still happened. A filter naming a product
    or part that does not exist yields an empty page — a journal filter is not
    a lookup, and a 404 would be the wrong answer to "show me nothing".
    """
    stmt = (
        select(ProductPartStockMovement, ProductPart.name, Product.id, Product.name)
        .join(ProductPart, ProductPart.id == ProductPartStockMovement.product_part_id)
        .join(Product, Product.id == ProductPart.product_id)
        .order_by(ProductPartStockMovement.id.desc())
        .limit(limit)
    )
    if product_id is not None:
        stmt = stmt.where(Product.id == product_id)
    if part_id is not None:
        stmt = stmt.where(ProductPart.id == part_id)
    if reason is not None:
        stmt = stmt.where(ProductPartStockMovement.reason == reason)
    if before_id is not None:
        stmt = stmt.where(ProductPartStockMovement.id < before_id)
    rows = await db.execute(stmt)
    return [(movement, part_name, prod_id, prod_name) for movement, part_name, prod_id, prod_name in rows.all()]


async def counted_parts_of(db: AsyncSession, product_ids: Sequence[int]) -> list[ProductPart]:
    """The counted parts of these products, lowest id first.

    Id order is what a reservation is written in — and what its locks are taken
    in, so two transactions touching the same products can never take them the
    other way round and deadlock.

    ``populate_existing`` because ``kind`` and ``ignored`` ARE
    :func:`is_counted`: a route that edited a part earlier in the same
    transaction must not have this question answered from the identity map's
    pre-edit copy.

    Public because the banking route locks a whole ORDER's products before it
    decides anything (finding M5), and it has no business spelling
    :func:`is_counted` a second time to do it.
    """
    if not product_ids:
        return []
    rows = (
        (
            await db.execute(
                select(ProductPart)
                .where(ProductPart.product_id.in_(product_ids))
                .order_by(ProductPart.id)
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    return [part for part in rows if is_counted(part)]


async def _counted_parts(db: AsyncSession, product_id: int) -> list[ProductPart]:
    """:func:`counted_parts_of` for the one-product callers."""
    return await counted_parts_of(db, [product_id])


async def _reserved_net_by_part(db: AsyncSession, line_id: int) -> list[tuple[int, int]]:
    """``(part_id, units still reserved)`` for one line, from the ledger.

    ``−Σ delta`` over the line's ``reserved_for_order`` and
    ``reservation_released`` rows: a reservation of 3 that was released reads
    zero, and one released twice by a bug reads zero rather than negative
    (the ``> 0`` filter). Parts with nothing outstanding are absent.
    """
    rows = (
        await db.execute(
            select(
                ProductPartStockMovement.product_part_id,
                func.coalesce(func.sum(ProductPartStockMovement.delta), 0),
            )
            .where(
                ProductPartStockMovement.project_line_id == line_id,
                ProductPartStockMovement.reason.in_(_RESERVATION_REASONS),
            )
            .group_by(ProductPartStockMovement.product_part_id)
            .order_by(ProductPartStockMovement.product_part_id)
        )
    ).all()
    return [(part_id, -int(net or 0)) for part_id, net in rows if int(net or 0) < 0]


async def release_for_line(db: AsyncSession, line: ProjectLine, *, note: str) -> None:
    """Put a line's reservation back on the shelf (Decision 4).

    What is released is what the LEDGER says is still reserved — ``Σ reserved
    − Σ released`` per part — never ``quantity × qty_per_unit`` recomputed from
    the line. The line's quantity may have changed since, the reservation may
    have been clamped when it was taken, and a part may have been merged into
    another; only the ledger knows what actually came off the shelf, and
    releasing a recomputed number is how a ledger starts inventing stock.

    Nothing reserved writes nothing: pressing cancel on an order whose lines
    never reserved leaves no trail of zeroes (Decision 6 puts this table in
    front of the operator).

    ``note`` is required and not defaulted because the product page shows it,
    and "why did these parts come back" is the only question that history
    answers. It is a token from :data:`NOTE_TOKENS`, never a sentence — the
    page renders it in the operator's language (Ruling 17).

    A part that has since stopped counting is skipped and logged: it has no
    balance to return to, and :func:`move` would refuse it as a caller error.
    Its stock stays out until the part is a counted part again — which is the
    same thing the reversal of an unfiled print does for the same reason.

    Flushes through :func:`move`; the caller commits.
    """
    outstanding = await _reserved_net_by_part(db, line.id)
    if not outstanding:
        return
    parts = {
        part.id: part
        for part in (
            await db.execute(
                select(ProductPart)
                .where(ProductPart.id.in_([pid for pid, _n in outstanding]))
                # ``populate_existing`` for the same reason ``lock_part_stmt``
                # carries it: ``kind`` and ``ignored`` ARE :func:`is_counted`,
                # and a route that edited a part earlier in this transaction
                # would otherwise be answered from the identity map with the
                # pre-edit row.
                .execution_options(populate_existing=True)
            )
        ).scalars()
    }
    for part_id, units in outstanding:
        part = parts.get(part_id)
        if part is None or not is_counted(part):
            logger.info(
                "part_stock: part %s no longer holds stock; line %s's reservation of %d is not released",
                part_id,
                line.id,
                units,
            )
            continue
        await move(
            db,
            part_id=part_id,
            delta=units,
            reason="reservation_released",
            project_line_id=line.id,
            note=note,
        )


async def reserved_parts_for_line(db: AsyncSession, line: ProjectLine) -> dict[int, int]:
    """Actual live per-part reservations, including incomplete kits."""
    return dict(await _reserved_net_by_part(db, line.id))


@dataclass
class AddedPartsReservation:
    kits: int
    before: dict[int, int]
    after: dict[int, int]


async def plan_added_parts_reservation(
    db: AsyncSession,
    line: ProjectLine,
    old_comp: Composition,
    new_comp: Composition,
    held: dict[int, int],
    kits: int,
    *,
    lock: bool,
) -> AddedPartsReservation:
    """Review whole kits against added requirements and carry forward loose allocations."""
    old_per = {part.id: per for part, per in counted(old_comp)}
    kit = counted(new_comp)
    if line.mode != "product" or not kits or old_per == {part.id: per for part, per in kit}:
        return AddedPartsReservation(kits, held, held)
    if lock:
        await lock_parts(db, [part for part, _ in kit])
    shelf = await balances(db, line.product_id)
    available = {
        part.id: shelf.get(part.id, 0) + min(held.get(part.id, 0), kits * old_per.get(part.id, 0)) for part, _ in kit
    }
    keep = min(kits, line.quantity, kits_of(available, kit))
    target = dict(held)
    for part, per in kit:
        pid = part.id
        from_kits = min(held.get(pid, 0), kits * old_per.get(pid, 0))
        target[pid] = held.get(pid, 0) - from_kits + keep * per
    return AddedPartsReservation(keep, held, {pid: qty for pid, qty in target.items() if qty})


async def apply_added_parts_reservation(
    db: AsyncSession, line: ProjectLine, plan: AddedPartsReservation, *, created_by: int | None
) -> None:
    """Apply only the reviewed differences under the planning locks."""
    for pid in sorted(plan.before.keys() | plan.after.keys()):
        delta = plan.before.get(pid, 0) - plan.after.get(pid, 0)
        if delta == 0:
            continue
        movement = await move(
            db,
            part_id=pid,
            delta=delta,
            reason="reservation_released" if delta > 0 else "reserved_for_order",
            project_line_id=line.id,
            note=NOTE_RESERVATION_REWRITTEN if delta > 0 else None,
            created_by=created_by,
        )
        if movement is None or movement.delta != delta:
            raise PartStockError("Part stock changed. Review the current values and confirm again")


async def fit_reservation_for_line(db: AsyncSession, line: ProjectLine, units: int) -> None:
    """Release only the parts above a reduced line's remaining kit capacity.

    This never takes stock and keeps a partial reservation partial, unlike a
    rewrite in whole-kit units. The caller already holds the product/line locks.
    """
    kit = counted(await line_composition_of(db, line))
    await lock_parts(db, [part for part, _per in kit])
    held = await reserved_parts_for_line(db, line)
    extras = extra_parts_for_line(line, kit)
    counters = (await line_part_stock(db, [line.id])).get(line.id, {}) if line.extra_percentages else {}
    for part, per in kit:
        row = counters.get(part.id)
        extra_room = max(0, extras.get(part.id, 0) - (row.received - row.written_off if row else 0))
        release = max(0, held.get(part.id, 0) - max(0, units) * per - extra_room)
        if release:
            await move(
                db,
                part_id=part.id,
                delta=release,
                reason="reservation_released",
                project_line_id=line.id,
                note=NOTE_RESERVATION_REWRITTEN,
            )


async def reserve_for_line(
    db: AsyncSession,
    line: ProjectLine,
    units: int,
    *,
    comp: Composition | None = None,
    created_by: int | None = None,
) -> int:
    """Take ``units`` whole kits off the product's shelf for this line (Decision 4).

    **Release first, then decide.** The product's balance already has THIS
    line's own reservation subtracted from it, so computing
    :func:`kits_available` before the release would make an edit from 3 to 3 a
    reservation of 0 — the line would be bidding against itself. Rewriting is
    release + reserve inside the caller's one transaction, which is why
    :func:`move` never commits.

    **The answer may be smaller than the question**, for two reasons:

    * Ruling 1 — the line dialog renders a default and the operator presses OK
      some minutes later, by which time another order may have taken the shelf.
      Asking for 5 of 3 reserves 3 and returns 3: the response tells the dialog
      what it got, and no balance ever goes negative.
    * Ruling 16 — a reservation never exceeds ``line.quantity``. Holding kits a
      line cannot use is stock withheld from every other order for nothing, and
      it made the order-level ``complete`` count a spare kit of a one-unit line
      as if a ten-unit sibling could assemble it.

    So ``take = min(units, line.quantity, kits_available(...))``.

    Returns the kits actually reserved, read back from the movements written
    rather than from the number asked for — the same discipline the banking
    button follows, so the day a rule is added to :func:`move` the caller
    follows the shelf instead of its own request.

    A product with no counted part reserves nothing and says 0: there is no kit
    to be short of, exactly as :func:`kits_available` answers.

    Flushes through :func:`move`; the caller commits.
    """
    if units < 0:
        raise ValueError(f"cannot reserve {units} units for line {line.id}; a reservation is never negative")
    await release_for_line(db, line, note=NOTE_RESERVATION_REWRITTEN)
    # The LINE's kit (spec workshop-product-variants, rule 13): its chosen
    # options and changed counts. A parts line takes nothing off the shelf.
    if line.mode == "parts":
        return 0
    kit = sorted(counted(comp if comp is not None else await line_composition_of(db, line)), key=lambda e: e[0].id)
    parts = [part for part, _per in kit]
    if not parts or units == 0:
        return 0
    # ⚠️ Lock every counted part BEFORE the balances are read (finding I1).
    # ``move`` locks the one part it is about to write, but the KIT DECISION is
    # made across all of them at once and one part at a time is too late: two
    # transactions would each read the same shelf, each decide three kits are
    # free, and the clamp in ``move`` would fire per part on a decision already
    # taken. Locking here means the second transaction waits for the first to
    # commit and then reads the true balances.
    await lock_parts(db, parts)
    # After the release, so the shelf includes what this line was holding.
    take = min(units, line.quantity, kits_of(await balances(db, line.product_id), kit))
    if take <= 0:
        return 0
    reserved = take
    for part, per in kit:
        movement = await move(
            db,
            part_id=part.id,
            delta=-take * per,
            reason="reserved_for_order",
            project_line_id=line.id,
            created_by=created_by,
        )
        # ⚠️ No ``archive_id`` on a reservation, ever: ``reverse_unfiled_print``
        # negates EVERY row carrying an archive id, and a reservation caught in
        # that sum would be handed back as stock the print never made.
        reserved = min(reserved, 0 if movement is None else -movement.delta // per)
    return reserved


@dataclass(slots=True)
class LineStockReads:
    """Everything the order figures need out of the ledger, from ONE read.

    ``reserved_units`` is ``line_id → kits still held off the shelf``;
    ``banked_by_part`` is ``(line_id, part_id) → Σ surplus_banked``, the number
    the banking button subtracts from a line's surplus so a second press moves
    only what has appeared since (Ruling 30).

    The two travel together because they come out of one grouped statement over
    ``product_part_stock_movements``, and they must keep doing so: the order
    page, the orders list, the products list and the plan candidates each hold a
    spy pinning that table to a single read per response (the pass-6 batch
    discipline). Two "obviously independent" helpers here would be two reads.
    """

    reserved_units: dict[int, int]
    banked_by_part: dict[tuple[int, int], int]
    reserved_by_part: dict[tuple[int, int], int] = field(default_factory=dict)
    used_by_part: dict[tuple[int, int], int] = field(default_factory=dict)
    made_by_part: dict[tuple[int, int], int] = field(default_factory=dict)


async def line_ledger_reads(
    db: AsyncSession, line_ids: Sequence[int], per_by_line: Mapping[int, Mapping[int, int]]
) -> LineStockReads:
    """The reservation AND the banked surplus of many lines, in ONE query.

    The reservation has no column on ``project_lines`` (Decision 4): it IS the
    ledger, so every reader derives it the same way — ``−Σ delta`` over the
    line's reservation rows, divided by that part's ``qty_per_unit``, and the
    scarcest part wins because a kit is the unit the operator reserves in. The
    banked half is read the same way and for the same reason: the route that
    banks used to run a private ``SELECT`` for it, which is a second answer to
    "what has this line already put on the shelf" and one the button could not
    see (Ruling 30 — it gated on a surplus that banking never lowered).

    ⚠️ **One query for every line of the page**, because both order loaders
    call this for a whole batch of orders (the pass-6 discipline). A per-line
    variant would put an N+1 under the orders list, the customer page and every
    product endpoint at once. ``GROUP BY (line, part, reason)`` and the split in
    Python rather than CASE-sums, because "this part has no reservation row at
    all" and "its reservation nets to zero" are different facts and only the
    first must be kept out of the ``min`` below.

    Only lines that actually hold something appear in ``reserved_units`` — a
    caller reads ``.get(line_id, 0)``. ``per_by_line`` is ``line_id → {part_id → per}``
    over each line's OWN composition (spec workshop-product-variants — two lines
    of one product may count different parts, or the same part differently); a
    part missing from a line's map is skipped rather than guessed at, and a line
    left with no readable part reads 0.
    """
    if not line_ids:
        return LineStockReads(reserved_units={}, banked_by_part={})
    reserved_net: dict[tuple[int, int], int] = defaultdict(int)
    banked: dict[tuple[int, int], int] = defaultdict(int)
    used: dict[tuple[int, int], int] = defaultdict(int)
    loose_lines: set[int] = set()
    made: dict[tuple[int, int], int] = defaultdict(int)
    for start in range(0, len(line_ids), IN_CHUNK):
        rows = (
            await db.execute(
                select(
                    ProductPartStockMovement.project_line_id,
                    ProductPartStockMovement.product_part_id,
                    ProductPartStockMovement.reason,
                    func.coalesce(func.sum(ProductPartStockMovement.delta), 0),
                )
                .where(
                    ProductPartStockMovement.project_line_id.in_(line_ids[start : start + IN_CHUNK]),
                    ProductPartStockMovement.reason.in_(
                        (*_RESERVATION_REASONS, "surplus_banked", "assembled", "made_for_order")
                    ),
                )
                .group_by(
                    ProductPartStockMovement.project_line_id,
                    ProductPartStockMovement.product_part_id,
                    ProductPartStockMovement.reason,
                )
            )
        ).all()
        for line_id, part_id, reason, net in rows:
            if reason == "reserved_parts_for_order":
                loose_lines.add(line_id)
            if reason == "surplus_banked":
                banked[(line_id, part_id)] += int(net or 0)
            elif reason == "assembled":
                used[(line_id, part_id)] -= int(net or 0)
            elif reason == "made_for_order":
                made[(line_id, part_id)] += int(net or 0)
            else:
                reserved_net[(line_id, part_id)] += int(net or 0)
    # Loose-part allocations require every part of the CURRENT kit. Legacy
    # complete-kit reservations retain their historical reader: a part added
    # later with only a bank row must not zero an existing kit (Ruling 30).
    per_line = {
        line_id: [
            max(0, -reserved_net.get((line_id, part_id), 0)) // qty
            for part_id, qty in per.items()
            if qty > 0 and (line_id in loose_lines or (line_id, part_id) in reserved_net)
        ]
        for line_id, per in per_by_line.items()
    }
    return LineStockReads(
        reserved_units={line_id: kits for line_id, taken in per_line.items() if taken and (kits := min(taken)) > 0},
        banked_by_part={key: net for key, net in banked.items() if net > 0},
        reserved_by_part={key: -net for key, net in reserved_net.items() if net < 0},
        used_by_part={key: net for key, net in used.items() if net > 0},
        made_by_part={key: net for key, net in made.items() if net > 0},
    )


async def add_parts_for_line(
    db: AsyncSession, line: ProjectLine, counts: Mapping[int, int], *, created_by: int | None
) -> dict[int, int]:
    """Add individual free parts to an order's existing reservation, without release.

    The stock-offer door bounds these by the fresh plan under the product/order/
    position/line/part locks. Each existing ledger writer still clamps a stale
    shelf. These are real allocations, never subtraction from an unreserved shelf.
    """
    kit = {part.id: part for part, _per in counted(await line_composition_of(db, line))}
    if line.mode != "product" or set(counts) - kit.keys() or any(n < 0 for n in counts.values()):
        raise PartStockError("Only counted product parts can be reserved for a product line")
    await lock_parts(db, [kit[pid] for pid in sorted(counts)])
    got = {}
    for pid, qty in sorted(counts.items()):
        if qty <= 0:
            continue
        row = await move(
            db,
            part_id=pid,
            delta=-qty,
            reason="reserved_parts_for_order",
            project_line_id=line.id,
            created_by=created_by,
        )
        if row is not None:
            got[pid] = -row.delta
    return got


async def consume_partial_reservation(
    db: AsyncSession, line: ProjectLine, units: int, *, stock_item_id: int, created_by: int | None
) -> None:
    """Use reserved loose parts when printed parts complete the missing kit.

    Whole reserved kits remain available to the existing assembly door. A receipt
    consumes only the extra parts beyond those kits, through the very same release
    + assembled zero-sum pair. No free balance changes a second time.
    """
    kit = counted(await line_composition_of(db, line))
    await lock_parts(db, [part for part, _per in kit])
    held = dict(await _reserved_net_by_part(db, line.id))
    kits = min((held.get(part.id, 0) // per for part, per in kit), default=0)
    if line.extra_percentages:
        kits = min(
            kits,
            max(
                0,
                line.quantity
                - (line.from_finished or 0)
                - (line.assembled or 0)
                - (line.received or 0)
                + (line.written_off or 0),
            ),
        )
    for part, per in kit:
        take = min(units * per, max(0, held.get(part.id, 0) - kits * per))
        if take:
            common = {"project_line_id": line.id, "created_by": created_by, "stock_item_id": stock_item_id}
            await move(db, part_id=part.id, delta=take, reason="reservation_released", **common)
            await move(db, part_id=part.id, delta=-take, reason="assembled", **common)


async def reserved_units_by_line(
    db: AsyncSession, line_ids: Sequence[int], per_by_line: Mapping[int, Mapping[int, int]]
) -> dict[int, int]:
    """The reservation half of :func:`line_ledger_reads`, for callers that ask
    nothing about banking."""
    return (await line_ledger_reads(db, line_ids, per_by_line)).reserved_units


async def reserved_units_for_line(db: AsyncSession, line: ProjectLine) -> int:
    """How many kits ONE line is currently holding off the shelf.

    A thin wrapper over :func:`reserved_units_by_line` and nothing else, so
    "kits held" has exactly one derivation. The route that lowers a line's
    quantity has to ask this question, and a private ``SELECT`` there would be
    a second answer to it — which would disagree the first time a part was
    merged or a release was half-written.
    """
    kit = counted(await line_composition_of(db, line))
    if not kit:
        return 0
    held = await reserved_units_by_line(db, [line.id], {line.id: {part.id: per for part, per in kit}})
    return held.get(line.id, 0)


# ---------- order-bound doors (spec workshop-order-issue, rules 6, 7, 9) ----------
#
# What belongs to an order never reaches the free balance: every door writes a
# ZERO-SUM pair, so the balance other orders reserve against stays what it was.
# Assembling the line's reserved kits turns the reservation into a write-off
# (``reservation_released`` + ``assembled``); a parts line's printed parts go on
# the shelf held for the order (``made_for_order`` + ``held_for_order``) and
# leave it to the customer (``hold_released`` + ``issued_for_order``); cancel or
# delete lifts the hold alone (``hold_released`` — the parts become free). A
# parts line's counters live in ``project_line_part_stock``, which only this
# module writes (``tests/unit/test_line_part_stock_has_one_writer.py``).


def part_held(row: ProjectLinePartStock) -> int:
    """What a parts line still holds of one part on the shelf (spec rule 7; followups, rule 44)."""
    return row.received - row.issued - row.returned - row.written_off


async def reserved_for_part(db: AsyncSession, part_id: int) -> int:
    """Parts of this part held in kits reserved for order lines — the net of the reservation
    reasons, one read (spec workshop-order-issue-followups, rule 34: such a part is not «не
    рахувати»; the free balance alone reads zero while every one of them is reserved)."""
    total = await db.scalar(
        select(func.coalesce(func.sum(ProductPartStockMovement.delta), 0)).where(
            ProductPartStockMovement.product_part_id == part_id,
            ProductPartStockMovement.reason.in_(_RESERVATION_REASONS),
        )
    )
    return max(0, -int(total or 0))


async def held_for_orders(db: AsyncSession, product_id: int) -> dict[int, int]:
    """``part_id → parts its orders' parts lines hold on the shelf`` (spec
    workshop-order-issue-followups, rule 49) — neither free nor a kit reservation; one read."""
    held = (
        ProjectLinePartStock.received
        - ProjectLinePartStock.issued
        - ProjectLinePartStock.returned
        - ProjectLinePartStock.written_off
    )
    rows = await db.execute(
        select(ProjectLinePartStock.part_id, func.sum(held))
        .join(ProductPart, ProductPart.id == ProjectLinePartStock.part_id)
        .where(ProductPart.product_id == product_id)
        .group_by(ProjectLinePartStock.part_id)
    )
    return {part_id: int(total) for part_id, total in rows.all() if (total or 0) > 0}


async def line_part_stock(db: AsyncSession, line_ids: Sequence[int]) -> dict[int, dict[int, ProjectLinePartStock]]:
    """``line_id → {part_id → counters}`` for many parts lines — one statement."""
    ids = sorted(set(line_ids))
    if not ids:
        return {}
    out: dict[int, dict[int, ProjectLinePartStock]] = defaultdict(dict)
    for start in range(0, len(ids), IN_CHUNK):
        rows = await db.execute(
            select(ProjectLinePartStock)
            .where(ProjectLinePartStock.line_id.in_(ids[start : start + IN_CHUNK]))
            .execution_options(populate_existing=True)
        )
        for row in rows.scalars():
            out[row.line_id][row.part_id] = row
    return dict(out)


async def _counter(db: AsyncSession, line_id: int, part_id: int) -> ProjectLinePartStock:
    row = await db.get(ProjectLinePartStock, (line_id, part_id))
    if row is None:
        row = ProjectLinePartStock(line_id=line_id, part_id=part_id)
        db.add(row)
        await db.flush()
    return row


async def _locked_parts(db: AsyncSession, part_ids: Sequence[int]) -> list[ProductPart]:
    parts = sorted(
        (await db.execute(select(ProductPart).where(ProductPart.id.in_(sorted(set(part_ids)))))).scalars().all(),
        key=lambda p: p.id,
    )
    await lock_parts(db, parts)
    return parts


async def convert_reserved_kits(
    db: AsyncSession, line: ProjectLine, kits: int, *, stock_item_id: int, created_by: int | None
) -> None:
    """``kits`` of the line's reserved kits assembled into finished units (spec rule 6):
    the reservation becomes a write-off — the free balance does not move twice.
    Called only by ``finished_stock.assemble_for_line``, which grows the position."""
    if kits <= 0:
        return
    kit = sorted(counted(await line_composition_of(db, line)), key=lambda e: e[0].id)
    await lock_parts(db, [part for part, _per in kit])
    live = await reserved_units_for_line(db, line)
    if kits > live:
        raise PartStockError(f"Only {live} reserved kits to assemble")
    for part, per in kit:
        common = {"project_line_id": line.id, "created_by": created_by, "stock_item_id": stock_item_id}
        await move(db, part_id=part.id, delta=kits * per, reason="reservation_released", **common)
        await move(db, part_id=part.id, delta=-kits * per, reason="assembled", **common)


async def receive_parts_for_line(
    db: AsyncSession,
    line: ProjectLine,
    counts: Mapping[int, int],
    *,
    created_by: int | None,
    stock_counts: Mapping[int, int] | None = None,
) -> None:
    """A parts line's printed parts put on the shelf under its order (spec rule 6)."""
    wanted = {pid: n for pid, n in counts.items() if n > 0}
    if not wanted:
        return
    parts = await _locked_parts(db, list(wanted))
    allocated = await reserved_parts_for_line(db, line) if any((stock_counts or {}).values()) else {}
    for part in parts:
        n = wanted[part.id]
        common = {"project_line_id": line.id, "created_by": created_by}
        stock = (stock_counts or {}).get(part.id, 0)
        if not 0 <= stock <= n or stock > allocated.get(part.id, 0):
            raise PartStockError("The reserved parts changed before receipt")
        if stock:
            await move(db, part_id=part.id, delta=stock, reason="reservation_released", **common)
        if n > stock:
            await move(db, part_id=part.id, delta=n - stock, reason="made_for_order", **common)
        await move(db, part_id=part.id, delta=-n, reason="held_for_order", **common)
        row = await _counter(db, line.id, part.id)
        row.received += n
    await db.flush()


async def issue_parts_for_line(
    db: AsyncSession,
    line: ProjectLine,
    counts: Mapping[int, int],
    *,
    stock_issue_id: int,
    created_by: int | None,
) -> None:
    """A parts line's parts handed to the customer under an issue — no more than it holds."""
    wanted = {pid: n for pid, n in counts.items() if n > 0}
    if not wanted:
        return
    parts = await _locked_parts(db, list(wanted))
    rows = (await line_part_stock(db, [line.id])).get(line.id, {})
    for part in parts:
        held = part_held(rows[part.id]) if part.id in rows else 0
        if wanted[part.id] > held:
            raise PartStockError(f"Only {held} of {part.name} on the shelf for this order")
    for part in parts:
        n = wanted[part.id]
        common = {"project_line_id": line.id, "created_by": created_by, "stock_issue_id": stock_issue_id}
        await move(db, part_id=part.id, delta=n, reason="hold_released", **common)
        await move(db, part_id=part.id, delta=-n, reason="issued_for_order", **common)
        rows[part.id].issued += n
    await db.flush()


async def write_off_parts_for_line(
    db: AsyncSession,
    line: ProjectLine,
    counts: Mapping[int, int],
    *,
    note: str,
    created_by: int | None,
    write_off_id: int | None = None,
) -> None:
    """A parts line's held parts written off (spec workshop-order-issue-followups, rule 45) —
    a zero-sum pair, as an issue: the free balance never saw them. The write-off row names
    the act ``write_off_id``; its pair, the hold's release, does not (spec
    workshop-write-offs-and-manual-issue, item 14)."""
    wanted = {pid: n for pid, n in counts.items() if n > 0}
    if not wanted:
        return
    parts = await _locked_parts(db, list(wanted))
    rows = (await line_part_stock(db, [line.id])).get(line.id, {})
    for part in parts:
        held = part_held(rows[part.id]) if part.id in rows else 0
        if wanted[part.id] > held:
            raise PartStockError(f"Only {held} of {part.name} on the shelf for this order")
    for part in parts:
        n = wanted[part.id]
        common = {"project_line_id": line.id, "created_by": created_by, "note": note}
        await move(db, part_id=part.id, delta=n, reason="hold_released", **common)
        await move(db, part_id=part.id, delta=-n, reason="written_off_for_order", write_off_id=write_off_id, **common)
        rows[part.id].written_off += n
    await db.flush()


async def return_parts_for_line(db: AsyncSession, line: ProjectLine, *, created_by: int | None) -> dict[int, int]:
    """Cancel or delete: what a parts line still holds becomes free stock (spec rule 14).
    Returns ``part_id → parts given back``."""
    rows = (await line_part_stock(db, [line.id])).get(line.id, {})
    holding = {pid: part_held(row) for pid, row in rows.items() if part_held(row) > 0}
    if not holding:
        return {}
    await _locked_parts(db, list(holding))
    rows = (await line_part_stock(db, [line.id])).get(line.id, {})  # fresh, under the locks
    back: dict[int, int] = {}
    for part_id in sorted(rows):
        held = part_held(rows[part_id])
        if held <= 0:
            continue
        await move(
            db, part_id=part_id, delta=held, reason="hold_released", project_line_id=line.id, created_by=created_by
        )
        rows[part_id].returned += held
        back[part_id] = held
    await db.flush()
    return back


def kit_reservation_room(line: ProjectLine, kit: Composition, held: Mapping[int, int]) -> int:
    """Base kits still reservable; additional parts never enlarge the kit count."""
    covered = (
        (line.from_finished or 0)
        + (line.assembled or 0)
        + (line.received or 0)
        - (line.returned or 0)
        - (line.written_off or 0)
    )
    return min((max(0, (line.quantity - covered) * per - held.get(part.id, 0)) // per for part, per in kit), default=0)


async def add_kits_for_line(db: AsyncSession, line: ProjectLine, kits: int, *, created_by: int | None) -> int:
    """«Взяти зі складу» (spec rule 17): MORE kits for the line — never a release first,
    never past the line's quantity, never more than the shelf makes. Returns the kits taken."""
    if kits <= 0 or line.mode == "parts":
        return 0
    kit = sorted(counted(await line_composition_of(db, line)), key=lambda e: e[0].id)
    if not kit:
        return 0
    await lock_parts(db, [part for part, _per in kit])
    held = await reserved_parts_for_line(db, line)
    # Whole-kit history is add-only, but existing loose reservations also spend
    # this line's room. Do not reserve its already-covered component twice.
    room = kit_reservation_room(line, kit, held)
    take = min(kits, room, kits_of(await balances(db, line.product_id), kit))
    if take <= 0:
        return 0
    taken = take
    for part, per in kit:
        movement = await move(
            db,
            part_id=part.id,
            delta=-take * per,
            reason="reserved_for_order",
            project_line_id=line.id,
            created_by=created_by,
        )
        taken = min(taken, 0 if movement is None else -movement.delta // per)
    return taken


async def detach_line(db: AsyncSession, line_id: int) -> int:
    """Cut a deleted order line out of the ledger, keeping its history.

    ``project_line_id`` is ON DELETE SET NULL and PostgreSQL would do this
    itself; SQLite would not (this codebase never sets ``PRAGMA foreign_keys =
    ON``), and the rows it left would name a line id that no longer exists —
    counted as "already banked" against whatever line inherits that rowid on a
    fresh install, and offered as a dead link from the product's history.

    Called AFTER :func:`release_for_line`, never instead of it: detaching first
    would hide the reservation from the release query and leave the stock off
    the shelf forever. What survives is the ``surplus_banked`` and released
    rows with no line — the parts are on the shelf regardless of what happened
    to the paperwork.
    """
    result = await db.execute(
        update(ProductPartStockMovement)
        .where(ProductPartStockMovement.project_line_id == line_id)
        .values(project_line_id=None)
    )
    # A parts line's counters are the line's own and go with it (the CASCADE is
    # PostgreSQL's); the movements above keep the history.
    await db.execute(delete(ProjectLinePartStock).where(ProjectLinePartStock.line_id == line_id))
    return result.rowcount or 0


async def delete_for_part(db: AsyncSession, part_id: int) -> int:
    """Drop a part's whole ledger. Returns how many rows went.

    For the route that deletes a part. The FK is ON DELETE CASCADE and
    PostgreSQL would do this by itself; SQLite would not, and the rows it left
    would belong to a part id that no longer names anything — invisible to
    every reader (all of which join ``product_parts``) and impossible to
    correct. The route calls this beside its existing ``ProjectProcurement``
    cleanup, for exactly the same reason.
    """
    result = await db.execute(
        delete(ProductPartStockMovement).where(ProductPartStockMovement.product_part_id == part_id)
    )
    await db.execute(delete(ProjectLinePartStock).where(ProjectLinePartStock.part_id == part_id))
    return result.rowcount or 0


async def delete_for_parts(db: AsyncSession, part_ids: Sequence[int]) -> int:
    """:func:`delete_for_part` for a whole product's parts at once.

    The product-delete route drops every part in one go and would otherwise
    loop this table once per part. Same reason as its single sibling: the FK
    cascade is PostgreSQL's, and on SQLite a fresh install REUSES rowids — the
    orphaned ledger would not merely linger, it would eventually attach itself
    to whatever part inherited the id.
    """
    if not part_ids:
        return 0
    result = await db.execute(
        delete(ProductPartStockMovement).where(ProductPartStockMovement.product_part_id.in_(part_ids))
    )
    await db.execute(delete(ProjectLinePartStock).where(ProjectLinePartStock.part_id.in_(part_ids)))
    return result.rowcount or 0


async def detach_archive(db: AsyncSession, archive_id: int) -> int:
    """Cut an archive out of the ledger without touching the stock it made.

    For the hard-delete path. ``archive_id`` is ON DELETE SET NULL — the parts
    are on the shelf whatever happened to the print history (spec §Invariants
    touched: "deleting an archive does not delete its movements") — and that
    clause fires on PostgreSQL only. On SQLite the movements would keep an id
    that names nothing: a dead link in the product's history table, and worse,
    an idempotency key that could be reused by the next archive to take that
    rowid, which would silently suppress ITS credit.
    """
    result = await db.execute(
        update(ProductPartStockMovement)
        .where(ProductPartStockMovement.archive_id == archive_id)
        .values(archive_id=None)
    )
    return result.rowcount or 0


async def detach_archives(db: AsyncSession, archive_ids: Sequence[int]) -> int:
    """:func:`detach_archive` for a whole batch of archives at once.

    For the BULK hard-delete paths, which never go through
    ``ArchiveService.delete_archive`` and so never reach its single-archive
    detach — deleting a user with ``delete_items`` is one Core ``DELETE`` over
    every archive they created (finding I2). Left attached, those movements keep
    an ``archive_id`` naming a row that no longer exists, and on SQLite the next
    archive to inherit that rowid finds its own credit already "standing" and is
    silently never counted into stock.

    Chunked like every other ``IN (...)`` list here: a user who has been running
    a farm for two years can own tens of thousands of prints, and SQLite refuses
    past 32766 bound parameters.
    """
    if not archive_ids:
        return 0
    detached = 0
    for start in range(0, len(archive_ids), IN_CHUNK):
        result = await db.execute(
            update(ProductPartStockMovement)
            .where(ProductPartStockMovement.archive_id.in_(archive_ids[start : start + IN_CHUNK]))
            .values(archive_id=None)
        )
        detached += result.rowcount or 0
    return detached


async def unfiled_credit_net(db: AsyncSession, archive_id: int) -> int:
    """How much free stock this archive is currently holding on the shelf.

    ``Σ delta`` over EVERY movement carrying this ``archive_id`` — the credit,
    its reversal when the print was filed under an order, the re-credit when it
    was un-filed again, and the correction :func:`adjust_unfiled_print` writes
    when defects were recorded after the credit. That sum, not the existence of
    a row, is what "already counted" means: an archive that was credited and
    then filed has rows but holds nothing, and crediting it again after
    un-filing is right.

    One function, two readers (the writer's own idempotency check and the
    archive route's 409) — a second copy of the query is a second answer to
    "is this print already on the shelf", and they would disagree the first
    time somebody un-filed a print.
    """
    return int(
        await db.scalar(
            select(func.coalesce(func.sum(ProductPartStockMovement.delta), 0)).where(
                ProductPartStockMovement.archive_id == archive_id
            )
        )
        or 0
    )


async def _net_by_part(db: AsyncSession, archive_id: int) -> dict[int, int]:
    """``part_id → Σ delta`` of everything carrying this ``archive_id``.

    :func:`unfiled_credit_net` split by part — the same sum, asked per part
    because that is the grain both idempotency questions are decided at
    (Ruling 28): which parts of this print are still standing on the shelf, and
    which of them a reversal has anything to take back.

    ⚠️ This counts EVERY row carrying the id, whatever its reason. Three writers
    set that column and no others: ``unfiled_print`` (the credit), the
    ``manual`` reversal of :func:`reverse_unfiled_print`, and the ``manual``
    late-defects correction of :func:`adjust_unfiled_print` — which is exactly
    why the correction may be written as ``manual`` without touching either
    reader, both of which were revisited for it. Do not set it on movements of
    another reason without revisiting both again.
    """
    rows = (
        await db.execute(
            select(
                ProductPartStockMovement.product_part_id,
                func.coalesce(func.sum(ProductPartStockMovement.delta), 0),
            )
            .where(ProductPartStockMovement.archive_id == archive_id)
            .group_by(ProductPartStockMovement.product_part_id)
            .order_by(ProductPartStockMovement.product_part_id)
        )
    ).all()
    return {part_id: int(net or 0) for part_id, net in rows}


async def _wanted_by_part(db: AsyncSession, archive: PrintArchive) -> tuple[dict[int, int], list[ProductPart]]:
    """``product_part_id → printed − defective`` for this archive's rows — what the shelf should hold for it.
    Less the pieces an order that is gone used of it (``PrintArchivePart.used``): they are counted already.

    The mapping is order attribution's own, borrowed rather than restated:
    :func:`order_metrics.products_for_print` for plate → product,
    ``product_composition.part_index`` for object name → part,
    :func:`order_metrics.row_quantity` for what a finished row handed over. A
    row no product counts is skipped — the same silence a ``qty_per_unit = 0``
    part gets from attribution, because it is the same statement: the product
    does not measure this object.

    One function, two writers: the credit at completion and the correction
    after defects were recorded late both read it, so the two cannot disagree
    about what a plate put on the shelf. Returns the map and the product parts
    it resolved through, which the callers lock before deciding.
    """
    rows = await load_rows(db, archive.id)
    owners, parts = await _owners(db, archive, [row.name_key for row in rows])
    wanted: dict[int, int] = defaultdict(int)
    for row in rows:
        if row.name_key in owners:
            wanted[owners[row.name_key].id] += row_quantity(row, archive.status)
    return dict(wanted), parts


async def _owners(
    db: AsyncSession, archive: PrintArchive, name_keys: Collection[str]
) -> tuple[dict[str, ProductPart], list[ProductPart]]:
    """The product part each of the print's objects goes onto the shelf as – one no product counts is
    left out – and every part of the products it was looked for in. While pieces of the print lie on the shelf, the
    shelf says whose its objects are before the plates do – the file may have been taken out of that product since,
    or given to another: an object is the part's it went to, though none of it lies there for the moment."""
    if not name_keys:
        return {}, []
    plates = (
        (await db.execute(select(ProductPlate).where(ProductPlate.library_file_id == archive.library_file_id)))
        .scalars()
        .all()
    )
    plate_product, whole_file_product = index_plates(plates)
    product_ids = products_for_print(
        plate_product,
        whole_file_product,
        library_file_id=archive.library_file_id,
        plate_index=archive.plate_index,
    )
    net = await _net_by_part(db, archive.id)
    moved: dict[int, int] = {}  # the parts it went to → their product
    if any(pieces > 0 for pieces in net.values()):
        whose = select(ProductPart.id, ProductPart.product_id).where(ProductPart.id.in_(net))
        moved = dict((await db.execute(whose)).tuples().all())
        lying = {product_id for part_id, product_id in moved.items() if net[part_id] > 0}
        # An object that went nowhere yet is the plates' to say, as it was when the others went – and first the
        # product's the plate has left since.
        product_ids = [*sorted(lying.difference(product_ids)), *product_ids]
    if not product_ids:
        logger.debug("part_stock: archive %s prints a plate no product claims; nothing to credit", archive.id)
        return {}, []

    searched = {*product_ids, *moved.values()}
    parts = (await db.execute(select(ProductPart).where(ProductPart.product_id.in_(searched)))).scalars().all()
    by_product: dict[int, list[ProductPart]] = defaultdict(list)
    for part in parts:
        by_product[part.product_id].append(part)
    # ``product_ids`` comes back sorted from ``index_plates``, so a shared file
    # whose object key sits in two products always credits the same one of them
    # — the spec's "a shared file's rows go to the product that owns each part
    # key", made deterministic. Crediting both would double physical parts that
    # only exist once.
    indexes = {product_id: part_index(by_product.get(product_id, [])) for product_id in searched}

    owners: dict[str, ProductPart] = {}
    for name_key in name_keys:
        named = {
            product_id: part
            for product_id, index in indexes.items()
            if (part := index.get(name_key)) and is_counted(part)
        }
        went = [part for part in named.values() if part.id in moved]
        went.sort(key=lambda part: (net[part.id] <= 0, part.product_id))
        by_plate = [named[product_id] for product_id in product_ids if product_id in named]
        if owner := next(iter([*went, *by_plate]), None):
            owners[name_key] = owner
        else:
            logger.debug("part_stock: archive %s object %r resolves to no counted part", archive.id, name_key)
    return owners, list(parts)


async def unfiled_pieces(db: AsyncSession, archive: PrintArchive) -> dict[int, int]:
    """What the shelf should hold of a print that belongs to no order, part → pieces; empty when it is not one."""
    if archive.project_id is not None or archive.status != _COMPLETED or archive.library_file_id is None:
        return {}
    return (await _wanted_by_part(db, archive))[0]


async def gives_when_unfiled(db: AsyncSession, archive: PrintArchive, name_keys: Collection[str]) -> bool:
    """Would one of these objects of the print go onto the shelf if the print belonged to no order?"""
    if archive.status != _COMPLETED or archive.library_file_id is None:
        return False
    return bool((await _owners(db, archive, name_keys))[0])


async def credit_unfiled_print(
    db: AsyncSession, archive: PrintArchive, *, created_by: int | None = None, note: str | None = None
) -> list[ProductPartStockMovement]:
    """Put a print that belongs to no order onto the shelf (Decision 3).

    One movement per product part, ``printed − defective`` summed over the
    archive's rows that resolve to it. The mapping is order attribution's own,
    borrowed rather than restated: :func:`order_metrics.products_for_print` for
    plate → product, ``product_composition.part_index`` for object name → part,
    :func:`order_metrics.row_quantity` for what a finished row handed over. A
    row no product counts is skipped — the same silence a ``qty_per_unit = 0``
    part gets from attribution, because it is the same statement: the product
    does not measure this object.

    **Idempotent PER PART, by that part's net for this archive** (Ruling 28),
    not by a row existing and not by the archive's total. A second completion
    event for the same print (an MQTT replay, a reconnect flap) finds stock
    already standing on every part and writes nothing — and a print that was
    credited, FILED under an order (net back to zero) and then un-filed again is
    credited afresh, which is the whole point of Ruling 11. That check is why
    ``archive_id`` carries an index of its own.

    ⚠️ Per part and not per archive because a reversal can be PARTIAL:
    :func:`reverse_unfiled_print` writes back every part whose stock is still
    there and refuses the ones already spent, so the archive's total stays above
    zero while some of its parts hold nothing. Read whole, that total said "all
    of it is already on the shelf" and the un-filing credited nothing at all —
    the reversed parts stayed lost. Read per part, each one answers for itself.

    Silent (an empty list, not an exception) for a print this does not apply
    to: one filed under an order, one that did not finish, one whose file no
    product claims. The caller is the completion handler, where a raise would
    be noise about a print that is simply not stock.

    ``created_by`` is the operator who asked, when one did — the archive page's
    "count this into stock". The completion handler passes nothing: it writes
    with no user (Decision 7). ``note`` says WHICH of the three ways this print
    reached the shelf, as a token from :data:`NOTE_TOKENS` (Ruling 17): the
    completion handler passes none (an ordinary credit needs no explanation),
    un-filing passes ``NOTE_UNFILED_FROM_ORDER`` and the archive page's manual
    action ``NOTE_COUNTED_BY_OPERATOR``.

    Flushes through :func:`move`; the caller commits.
    """
    if archive.project_id is not None or archive.status != _COMPLETED or archive.library_file_id is None:
        return []

    wanted, parts = await _wanted_by_part(db, archive)
    if not wanted:
        return []

    # ⚠️ Lock, THEN read the nets, then decide (finding M5). The parts this
    # print is about to credit are known only here — after its rows have been
    # resolved through the product index — so this is the first moment the lock
    # can be taken, and it has to be taken before the read or two completion
    # handlers for the same archive would each find nothing standing and each
    # write a credit.
    #
    # ⚠️ Still assumes completion events for ONE archive are handled
    # sequentially (one process, one handler) on SQLite, where the lock is a
    # no-op. A partial unique index is NOT the alternative: this writes one row
    # per PART per archive, and an un-file/re-credit cycle adds another set on
    # top — there is no column combination that is unique here.
    await lock_parts(db, [part for part in parts if part.id in wanted])
    standing = await _net_by_part(db, archive.id)

    written: list[ProductPartStockMovement] = []
    for part_id, quantity in wanted.items():
        if standing.get(part_id, 0) > 0:
            # This part's share of the print is already on the shelf.
            continue
        movement = await move(
            db,
            part_id=part_id,
            delta=quantity,
            reason="unfiled_print",
            archive_id=archive.id,
            note=note,
            created_by=created_by,
        )
        if movement is not None:
            written.append(movement)
    return written


async def credit_if_unfiled(
    db: AsyncSession, archive: PrintArchive, *, created_by: int | None = None, note: str | None = None
) -> list[ProductPartStockMovement]:
    """:func:`credit_unfiled_print` that can never fail its caller.

    The two doors a print can arrive at without anybody asking for stock — the
    completion hook and the late 3MF attach (Ruling 27) — have exactly the same
    rule: the print happened, and the bookkeeping is a consequence of it, never
    a condition on it. So everything the ledger might object to is caught and
    logged here, in ONE place, rather than in two hooks that would each decide
    what "best effort" means.

    Flushes through :func:`move`; the caller commits. A caller that WANTS the
    refusal — the operator's own «Порахувати в залишок», which answers 409 —
    calls :func:`credit_unfiled_print` directly.

    ⚠️ **The credit runs inside a SAVEPOINT**, and that is what makes "can never
    fail its caller" true rather than merely intended. Catching the exception is
    only half of it: a failure that reached the DATABASE — a constraint, a
    serialisation failure, a lock — rolls the session's transaction back with
    it, so the caller's own writes are gone by the time this returns its polite
    empty list. The late 3MF attach is the case that matters: it has already
    copied the file and updated the row, and losing all of that over optional
    bookkeeping is exactly the trade this wrapper exists to refuse. The
    savepoint gives the ledger its own scope to fail in; the swallow then lets
    the caller carry on with everything it wrote before.
    """
    try:
        async with db.begin_nested():
            return await credit_unfiled_print(db, archive, created_by=created_by, note=note)
    except Exception as e:  # noqa: BLE001 — a print must never fail on its own bookkeeping
        logger.warning("part_stock: free-stock credit failed for archive %s: %s", archive.id, e, exc_info=True)
        return []


async def reverse_unfiled_print(
    db: AsyncSession, archive: PrintArchive, note: str, *, created_by: int | None = None
) -> list[ProductPartStockMovement]:
    """Take back what an archive put on the shelf, once (Decision 3).

    Filing a print under an order after the fact means the order's own figures
    now count those parts; leaving the free-stock credit standing would count
    them twice. The reversal is a ``manual`` movement with the negated balance
    and the same ``archive_id``, so the product's history reads as a pair
    rather than as a number that changed by itself.

    ``note`` is a token from :data:`NOTE_TOKENS` (Ruling 17):
    ``NOTE_FILED_UNDER_ORDER`` for a filing, ``NOTE_STATUS_EDITED`` when the
    print was taken out of ``completed`` by hand (:func:`follow_status_change`).

    **Idempotent by arithmetic, not by a flag**: the sum of everything carrying
    this ``archive_id`` is what gets negated, so a second filing finds zero and
    writes nothing — and a partly-corrected ledger is finished off rather than
    reversed twice.

    A part that has since stopped counting (turned purchased, zeroed) is
    skipped: it has no balance to take back, and ``move`` would refuse it as a
    caller error.

    **Every part is attempted.** One part's stock having been spent says
    nothing about the others, and stopping at the first refusal would leave the
    rest of the plate double-counted for no reason. The reversals that worked
    are written (flushed — the caller commits them), and one
    :class:`PartStockError` naming the refused part ids is raised at the end.
    Both callers log that and file the archive anyway; the operator corrects
    the named parts by hand from the product page.
    """
    # ⚠️ This negates EVERY row carrying this ``archive_id``, whatever its
    # reason — see :func:`_net_by_part`, which is that sum and is also what the
    # credit reads to decide a part is already standing.
    outstanding = {part_id: net for part_id, net in (await _net_by_part(db, archive.id)).items() if net > 0}
    if not outstanding:
        return []
    parts = {
        part.id: part
        for part in (await db.execute(select(ProductPart).where(ProductPart.id.in_(outstanding)))).scalars()
    }

    written: list[ProductPartStockMovement] = []
    refused: list[int] = []
    for part_id, net in outstanding.items():
        part = parts.get(part_id)
        if part is None or not is_counted(part):
            logger.info("part_stock: part %s no longer holds stock; archive %s not reversed on it", part_id, archive.id)
            continue
        try:
            movement = await move(
                db,
                part_id=part_id,
                delta=-net,
                reason="manual",
                archive_id=archive.id,
                note=note,
                created_by=created_by,
            )
        except PartStockError:
            refused.append(part_id)
            continue
        if movement is not None:
            written.append(movement)
    if refused:
        raise PartStockError(
            f"archive {archive.id}: part(s) {', '.join(str(p) for p in refused)} had already spent the stock this "
            f"print put on the shelf; {len(written)} of {len(written) + len(refused)} reversal(s) were written"
        )
    return written


@dataclass
class AdjustResult:
    """What a late-defects correction did: the movements it wrote, and the
    product part ids whose correction the ledger refused (their stock was
    already spent — the operator corrects those by hand)."""

    written: list[ProductPartStockMovement] = field(default_factory=list)
    refused: list[int] = field(default_factory=list)


async def adjust_unfiled_print(
    db: AsyncSession,
    archive: PrintArchive,
    *,
    note: str,
    created_by: int | None = None,
    before: Mapping[int, int] | None = None,
) -> AdjustResult:
    """Bring what an archive holds on the shelf back to ``printed − defective`` (spec 2026-09-11 §3.1).

    The credit at completion read the rows as they were then; defects recorded
    the next morning left the shelf holding parts that are in the bin. For every
    product part this archive is STANDING on (``_net_by_part > 0``) the
    difference ``wanted − standing`` is written as a ``manual`` movement with
    the archive's id, in either direction — one more bad lid takes one lid
    off, a correction downwards puts it back.

    Silent (an empty result) for a print this does not apply to: filed under an
    order (its figures count the defects live), not finished, no library file —
    the same three conditions the credit checks. A part with nothing standing
    is never touched: it was never credited (a pre-pass-8 print, or one whose
    credit was reversed by filing), and inventing a credit here would be a
    second door onto the shelf. Except where nothing standing was right: of a
    print that is on the shelf, a part that gave nothing ``before``
    (:func:`unfiled_pieces` ahead of the write) – every piece of it was called
    bad, and that was a mistake. No other door would add it, the print being
    counted already.

    **Never raises for a refusal.** A part whose stock was already spent is
    returned in ``refused`` after every other part was corrected — the callers
    keep the defects (the archive is the print history and must say what came
    out bad) and log the names; the shelf is corrected by hand. Flushes through
    :func:`move`; the caller commits.
    """
    result = AdjustResult()
    if archive.project_id is not None or archive.status != _COMPLETED or archive.library_file_id is None:
        return result
    wanted, _parts = await _wanted_by_part(db, archive)
    if not wanted:
        # Unresolvable, not zero: no part rows, or a plate no product claims any
        # more and nothing of the print on the shelf to say whose it was. The
        # credit refuses to write in this state and so does the correction — a
        # print we cannot judge is not a print that produced nothing.
        return result
    credited = {part_id: net for part_id, net in (await _net_by_part(db, archive.id)).items() if net > 0}
    if not credited:
        return result
    found = {part_id for part_id, was in (before or {}).items() if was == 0 and wanted.get(part_id, 0) > 0}
    ids = credited.keys() | found
    parts = {part.id: part for part in (await db.execute(select(ProductPart).where(ProductPart.id.in_(ids)))).scalars()}
    await lock_parts(db, list(parts.values()))
    # Re-read under the lock: the decision is "standing vs wanted", and a
    # concurrent reversal between the first read and the lock would make it wrong.
    standing = dict.fromkeys(sorted(found), 0) | await _net_by_part(db, archive.id)
    for part_id, net in standing.items():
        if net <= 0 and part_id not in found:
            continue
        part = parts.get(part_id)
        if part is None:
            # ``parts`` was built from the PRE-lock balances, ``standing`` is the
            # post-lock re-read: a part that appeared in between (a concurrent
            # credit landing inside the locking window) is simply outside the set
            # this call locked and decided about. Not "uncounted" — unlocked.
            logger.info(
                "part_stock: part %s came onto archive %s's shelf inside the locking window and is outside this "
                "correction's lock set; it will be corrected by the next defects write",
                part_id,
                archive.id,
            )
            continue
        if not is_counted(part):
            # A genuinely different case: the part's own ``kind`` /
            # ``ignored`` changed after the credit, so the product no longer
            # keeps a balance for it at all.
            logger.info(
                "part_stock: part %s is no longer a counted part (kind=%s, ignored=%s); archive %s not corrected on it",
                part_id,
                part.kind,
                part.ignored,
                archive.id,
            )
            continue
        delta = wanted.get(part_id, 0) - net
        if delta == 0:
            continue
        try:
            movement = await move(
                db,
                part_id=part_id,
                delta=delta,
                reason="manual",
                archive_id=archive.id,
                note=note,
                created_by=created_by,
            )
        except PartStockError:
            result.refused.append(part_id)
            continue
        if movement is not None:
            result.written.append(movement)
    return result


async def follow_status_change(
    db: AsyncSession, archive: PrintArchive, *, status_before: str, created_by: int | None = None
) -> AdjustResult:
    """Make the shelf follow a status set by hand — ``archive.status`` already holds the new value.

    The credit of an order-less print belongs to ``completed`` alone
    (:func:`credit_unfiled_print`), so an edit that crosses that line moves it:

    * **leaving ``completed``** takes back whatever this archive still holds on
      the shelf (:func:`reverse_unfiled_print` — every row carrying its id, so a
      late-defects correction is taken back with the credit);
    * **entering ``completed``** credits it as the completion hook would
      (:func:`credit_unfiled_print`: order-less, a library file, ``printed −
      defective`` per part, nothing for a part already standing).

    Any other edit — between two failure statuses, or the same status sent
    again — writes nothing, and both halves are idempotent by the archive's net,
    so the same edit twice moves the shelf once.

    **Never raises for a refusal**, as :func:`adjust_unfiled_print` does not: a
    part whose stock was already spent is returned in ``refused`` after every
    other part was taken back. The archive is the print history and must be
    allowed to say what the print became; the shelf is corrected by hand.
    Flushes through :func:`move`; the caller commits.
    """
    result = AdjustResult()
    status_now = archive.status
    if (status_before == _COMPLETED) == (status_now == _COMPLETED):
        return result
    if status_now == _COMPLETED:
        result.written = await credit_unfiled_print(db, archive, created_by=created_by, note=NOTE_STATUS_EDITED)
        return result
    standing = {part_id for part_id, net in (await _net_by_part(db, archive.id)).items() if net > 0}
    if not standing:
        return result
    try:
        result.written = await reverse_unfiled_print(db, archive, NOTE_STATUS_EDITED, created_by=created_by)
    except PartStockError:
        # ``reverse_unfiled_print`` wrote what it could before it raised: the parts
        # still standing afterwards are the ones the ledger refused.
        result.refused = sorted(
            part_id for part_id, net in (await _net_by_part(db, archive.id)).items() if net > 0 and part_id in standing
        )
    return result


async def _repoint_line_counters(db: AsyncSession, from_part_id: int, to_part_id: int) -> None:
    """A merged part's parts-line counters follow it: added to the target's row of the
    same line, or moved onto the target where the line had none."""
    rows = (
        (await db.execute(select(ProjectLinePartStock).where(ProjectLinePartStock.part_id == from_part_id)))
        .scalars()
        .all()
    )
    for row in rows:
        target = await db.get(ProjectLinePartStock, (row.line_id, to_part_id))
        if target is None:
            # Zeros spelled out: the column defaults apply only at the INSERT (final review I1).
            target = ProjectLinePartStock(
                line_id=row.line_id, part_id=to_part_id, received=0, issued=0, returned=0, written_off=0
            )
            db.add(target)
        target.received += row.received
        target.issued += row.issued
        target.returned += row.returned
        target.written_off += row.written_off
        await db.delete(row)
    await db.flush()


async def repoint(db: AsyncSession, *, from_part_id: int, to_part_id: int) -> int:
    """Move one part's movements onto another. Returns how many rows moved.

    For the route that MERGES two parts: the source row goes away and the stock
    it holds is real stock sitting on a shelf, so — unlike the procurement
    counts, which are deliberately dropped — it follows the part it was merged
    into. The target's balance is then the sum of both ledgers, which is what
    the shelf actually holds.

    Raises ``ValueError`` if there is something to move and the target cannot
    hold it (gone, or not a counted part). A merge with no stock behind it is
    always allowed: two purchased parts merging is an ordinary edit, and
    refusing it because neither has a balance would break it for nothing.
    """
    if from_part_id == to_part_id:
        return 0
    await _repoint_line_counters(db, from_part_id, to_part_id)
    moving = await db.scalar(
        select(func.count())
        .select_from(ProductPartStockMovement)
        .where(ProductPartStockMovement.product_part_id == from_part_id)
    )
    if not moving:
        return 0
    target = await db.get(ProductPart, to_part_id)
    if target is None or not is_counted(target):
        raise ValueError(
            f"part {to_part_id} cannot hold stock, so part {from_part_id}'s {moving} movement(s) have nowhere to go"
        )
    result = await db.execute(
        update(ProductPartStockMovement)
        .where(ProductPartStockMovement.product_part_id == from_part_id)
        .values(product_part_id=to_part_id)
    )
    return result.rowcount or 0


async def detach_user(db: AsyncSession, user_id: int) -> None:
    """A deleted user leaves the rows, not a dangling id (SQLite runs no FK actions)."""
    await db.execute(
        update(ProductPartStockMovement).where(ProductPartStockMovement.created_by == user_id).values(created_by=None)
    )
