"""Archive → order-line attribution and every order figure (spec §Fact attribution).

Archives supply print facts; explicit line recounts supply physical count
corrections without rewriting those facts. Queue tables are never yield here.
Everything is computed on read over one loaded ``OrderContext``; an order has
tens to hundreds of archives, which is nothing.

That last sentence is about ONE order. The list pages ask about many at once
(``batch_contexts`` → :func:`grouped_figures`), where "tens to hundreds of
archives" is multiplied by the page — which is why that loader is batched
rather than looped, why its ``IN`` lists are chunked, and why its parity with
:func:`load_order_context` is pinned by a test instead of by inspection.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import cached_property
from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.models.archive import PrintArchive
from backend.app.models.archive_part import PrintArchivePart
from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.product import Product, ProductPart, ProductPlate
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine, ProjectLinePartStock, ProjectProcurement
from backend.app.schemas.customer import CustomerListFigures
from backend.app.services import meter_watch
from backend.app.services.line_composition import (
    Composition,
    LineConfig,
    counted,
    default_options,
    extra_parts_for_line,
    has_shelf,
    load_line_configs,
    per_by_line,
    saved_composition,
)
from backend.app.services.order_queue import (
    RUNNING_STATUS,
    awaiting_auto_row_conditions,
    live_archive_conditions,
    queued_printer_row_conditions,
)
from backend.app.services.product_composition import part_index

if TYPE_CHECKING:  # the runtime import would close the circle part_stock already opens
    from backend.app.services.part_stock import LineStockReads

_DONE = "completed"
# The queue section lists by the same status (``services/order_queue``).
_RUNNING = RUNNING_STATUS

#: How many ids go into one ``IN (...)`` list. The same 500 the library scanner
#: batches in (m148) and the same ``selectin`` uses for its parent chunking, so
#: the batch loader's statement count is a multiple of one number and not two.
#: Public because ``part_stock`` chunks the reservation read it does FOR this
#: module's loaders — two constants both spelled 500 would drift the first time
#: somebody tuned one of them.
IN_CHUNK = 500


def archive_material_set(filament_type: str | None) -> set[str]:
    """``PrintArchive.filament_type`` is a joined string ("PLA, PETG")."""
    return {tok.strip().upper() for tok in (filament_type or "").split(",") if tok.strip()}


def index_plates(plates: Iterable[ProductPlate]) -> tuple[dict[tuple[int, int], list[int]], dict[int, list[int]]]:
    """``(file, plate) → product ids`` and ``file → product ids`` for the 0-rows.

    The two halves of :attr:`OrderContext.plate_product` /
    :attr:`OrderContext.whole_file_product`, built once so the per-order loader,
    the batch loader and ``part_stock``'s order-less credit cannot drift about
    what a plate belongs to. Ids come back sorted, which is what makes "the
    first product that counts this part" a stable answer rather than whatever
    the set iterated to.
    """
    exact: dict[tuple[int, int], set[int]] = defaultdict(set)
    whole_file: dict[int, set[int]] = defaultdict(set)
    for plate in plates:
        exact[(plate.library_file_id, plate.plate_index)].add(plate.product_id)
        if plate.plate_index == 0:
            whole_file[plate.library_file_id].add(plate.product_id)
    return (
        {key: sorted(pids) for key, pids in exact.items()},
        {file_id: sorted(pids) for file_id, pids in whole_file.items()},
    )


def products_for_print(
    plate_product: dict[tuple[int, int], list[int]],
    whole_file_product: dict[int, list[int]],
    *,
    library_file_id: int | None,
    plate_index: int | None,
) -> list[int]:
    """Which products a printed plate belongs to: exact plate first, then the
    whole-file wildcard.

    A product plate with ``plate_index = 0`` claims EVERY plate of that file,
    which is how a single-plate file (one 0-row from the sync) meets its prints,
    which carry the slicer's index, 1. Without the second lookup those two
    numbers never meet. **Not a union**: a file whose plate 2 belongs to one
    product and whose 0-row belongs to another answers with the plate's owner
    only, because the exact link is the more specific statement.
    """
    return plate_product.get((library_file_id, plate_index or 0)) or whole_file_product.get(library_file_id) or []


@dataclass
class PartFigures:
    """One counted part of one line.

    ``need`` is what is still to be PRINTED — the reservation lowers it
    (Decision 5). ``surplus`` is measured against the FULL quantity instead
    (Ruling 24): what the shelf lent this line is not surplus, it is a loan,
    and it comes back through a release. Counting it in both places is what let
    an operator bank the raised surplus and then release the reservation, ending
    with two more kits than the farm ever made.

    ``already_banked`` is Σ ``surplus_banked`` for this (line, part) and
    ``bankable`` the part of the surplus still to move — one computation, read
    by the button's gate and by the button itself (Ruling 30). A cancelled order
    wants nothing, so its surplus is everything it has left (:func:`left_over`).

    ``usable`` is what the prints made and handed over good, a piece found bad after
    it was used among it; ``kept`` is what of it the order still
    holds. What went to free stock lies on a shelf for whoever comes first, so it
    covers nothing here: every «is it covered, may it be received» asks ``kept``.
    """

    part_id: int
    name: str
    kind: str
    #: This LINE's count per unit (spec workshop-product-variants) — the
    #: product's standard unless the line's configuration changed it; for a
    #: ``parts`` line, the number of this part the line wants.
    per: int
    need: int = 0
    usable: int = 0
    count_adjustment: int = 0
    in_progress: int = 0
    remaining: int = 0
    surplus: int = 0
    already_banked: int = 0
    bankable: int = 0
    #: Has a stock balance (``line_composition.has_shelf``). A part the line
    #: brings in though the product does not count it has no shelf, so its
    #: surplus is shown but never bankable.
    shelf: bool = True
    #: A parts line's part written off under the order — made again (spec
    #: workshop-order-issue-followups, rule 47); 0 on a product line.
    written_off: int = 0
    allocated_qty: int = 0
    #: Stock parts consumed by mixed (printed + stock) receipts, not whole-kit assembly.
    stock_used_qty: int = 0
    extra_qty: int = 0
    extra_percent: float = 0
    extra_received_qty: int = 0
    extra_stock_received_qty: int = 0
    extra_written_off_qty: int = 0

    @property
    def kept(self) -> int:
        return max(0, self.usable - self.already_banked)


@dataclass
class LineFigures:
    """One order line's figures.

    ``from_stock_units`` is how many whole units the line took off the
    product's free stock (pass 8, Decision 4) — read from the ledger, never a
    column. It is the RAW ledger reading and is deliberately not capped at
    ``quantity``: the shelf gave up that many kits whatever the line was later
    edited to, and a capped twin would disagree with the product's balance. The
    arithmetic that cannot go negative floors itself instead (see
    :func:`_new_line_figures`).
    """

    line_id: int
    product_id: int
    quantity: int
    material: str | None
    #: ``product`` or ``parts`` (spec workshop-product-variants, rule 16): a
    #: parts line counts PARTS — ``quantity`` is the parts it wants.
    mode: str = "product"
    units_printed: int = 0
    #: Of them, what did not go to free stock — uncapped as well.
    units_kept: int = 0
    from_stock_units: int = 0
    #: The split of ``from_stock_units`` (spec workshop-add-to-order, rule 14): ready
    #: units the line took off the finished-goods shelf (the ``project_lines`` column)
    #: and kits off the free-parts one (the ledger reading).
    from_finished: int = 0
    from_kit_units: int = 0
    #: Units the line received onto the shelf (spec workshop-order-issue): receiving is
    #: the check, so they stay covered whatever defects are recorded on their prints later.
    received: int = 0
    #: Units of a product line written off under the order — made again (spec
    #: workshop-order-issue-followups, rule 47); 0 on a parts line (its parts carry theirs).
    written_off: int = 0
    #: Units this line has covered with printed kits and its allocated stock.
    #: Unlike both sources, it can never cover more than the line asks for.
    covered_units: int = 0
    progress: float = 0.0
    parts: list[PartFigures] = field(default_factory=list)
    archive_ids: list[int] = field(default_factory=list)
    # Live counters (spec 2026-09-06, Slice C): running archives attributed to
    # this line, and pending queue rows stamped with this line.
    prints_in_progress: int = 0
    prints_queued: int = 0
    assembled: int = 0


@dataclass
class ProcurementFigures:
    part_id: int
    name: str
    need: int
    acquired: int
    remaining: int
    #: WS-13 E1 PR1–PR3 — the part's own price and link, and the two costs off them:
    #: the plan's (the whole need) and what was bought (never past the need).
    unit_price: float | None = None
    sourcing_url: str | None = None
    planned_cost: float | None = None
    acquired_cost: float | None = None
    part_identity: str | None = None


@dataclass
class ProjectFigures:
    ordered: int = 0
    printed: int = 0
    #: Sum of every line's capped ``covered_units``.  This is deliberately not
    #: a cap applied after adding the order's raw sources: a surplus on one
    #: line must not hide a shortage on another.
    covered_units: int = 0
    complete: int = 0
    remaining: int = 0
    total_time_seconds: int = 0
    total_filament_grams: float = 0.0
    total_filament_cost: float = 0.0
    total_energy_cost: float = 0.0
    #: Prints whose energy is estimated from the power history (inside ``total_energy_cost``), and
    #: prints with no usable figure (outside it, never a zero) -- spec plug-meter-watchdog W11.
    energy_estimated: int = 0
    energy_unavailable: int = 0
    #: Wear charged to the order's prints (``print_archives.wear_cost``, stamped at each print's
    #: measured end). Inside ``total_cost``; a print with no figure adds nothing.
    total_wear_cost: float = 0.0
    total_cost: float = 0.0
    defective: int = 0
    margin: float | None = None
    progress: float = 0.0
    other_prints_count: int = 0
    all_printed: bool = False
    #: Σ of the lines' ``from_stock_units`` — units this order took off the
    #: shelf instead of printing (pass 8, Decision 5). ``printed`` stays prints
    #: only; ``remaining``, ``progress``, ``complete`` and ``all_printed``
    #: count these as done, because they are.
    from_stock_units: int = 0
    #: Σ over every line and part of ``PartFigures.bankable`` — what
    #: «Списати надлишок» would move if it were pressed now (Ruling 30). The
    #: button is enabled on exactly this, so the gate and the action cannot
    #: disagree: it gated on ``surplus`` before, which banking never lowers, and
    #: the button stayed lit for ever over a shelf nothing more was going onto.
    bankable_surplus: int = 0
    #: Archives in ``printing`` under this order, and pending rows of both queue
    #: tiers under it — rows on a line AND rows filed under the order alone.
    prints_in_progress: int = 0
    prints_queued: int = 0


@dataclass
class OrderContext:
    project: Project
    lines: list[ProjectLine]
    products_by_id: dict[int, Product]
    parts_by_product: dict[int, list[ProductPart]]
    # A plate names a SET of products, not one (spec §Data model, "A plate
    # linked to several products is normal"): a shared file sits in several
    # products, and one bed may carry two products' parts. While these indexes
    # held a single id, whichever product loaded last silently took every print.
    plate_product: dict[tuple[int, int], list[int]]  # (library_file_id, plate_index) → product ids
    archives: list[PrintArchive]  # not trashed, oldest first
    archive_parts_by_archive: dict[int, list[PrintArchivePart]]
    procurement_by_part: dict[int, int]  # product_part_id → quantity_acquired
    # ``plate_index = 0`` on a product plate means THE WHOLE FILE (spec §Data
    # model, Conventions): every plate of that file matches it. Kept as its own
    # index because the two sides of the join count plates differently — a
    # single-plate file gets a 0-row from ``wanted_plate_indices``, while its
    # archives carry the slicer's own index, which is 1. An exact tuple lookup
    # therefore misses nearly every single-plate print there is.
    whole_file_product: dict[int, list[int]] = field(default_factory=dict)  # library_file_id → product ids
    # ``line_id → kits reserved from the product's free stock`` (pass 8,
    # Decision 4). Loaded, not derived: the reservation lives in the stock
    # ledger and nowhere else, so a context built without it reads every line
    # as reserving nothing — which is exactly right for the tests that build
    # one by hand and for an order whose product has no stock.
    reserved_by_line: dict[int, int] = field(default_factory=dict)
    # ``(line_id, part_id) → Σ surplus_banked`` (Ruling 30). Comes off the SAME
    # grouped read as ``reserved_by_line`` — see ``part_stock.line_ledger_reads``
    # — because the movements table is pinned to one statement per response.
    # Empty means "nothing has been banked yet", which is what a hand-built
    # context should read.
    banked_by_line_part: dict[tuple[int, int], int] = field(default_factory=dict)
    # ``(line_id, part_id) → parts written off`` of the parts lines (spec
    # workshop-order-issue-followups, rule 47) — made again. Empty for a hand-built context.
    written_off_by_line_part: dict[tuple[int, int], int] = field(default_factory=dict)
    # ``(line_id, part_id) → parts received`` of the parts lines — each line's own
    # counter, off the same read as the write-offs (:func:`order_parts`).
    received_by_line_part: dict[tuple[int, int], int] = field(default_factory=dict)
    # ``line_id → pending queue rows on that line`` and the rows under the order
    # with no line, both tiers summed (an auto row already handed to a printer
    # item is counted through that item — ``queued_yield_by_line``'s rule).
    queued_by_line: dict[int, int] = field(default_factory=dict)
    # spec workshop-product-variants: each line's configuration and each
    # product's standard options — what :meth:`composition_of` reads. Empty is
    # "every line standard", which is what a hand-built context means.
    config_by_line: dict[int, LineConfig] = field(default_factory=dict)
    defaults_by_product: dict[int, dict[int, int]] = field(default_factory=dict)
    queued_unfiled: int = 0
    reserved_by_line_part: dict[tuple[int, int], int] = field(default_factory=dict)
    used_by_line_part: dict[tuple[int, int], int] = field(default_factory=dict)
    made_by_line_part: dict[tuple[int, int], int] = field(default_factory=dict)
    extra_received_by_line_part: dict[tuple[int, int], int] = field(default_factory=dict)

    def object_of(self, part_id: int) -> int:
        """One number for the parts that name one printed object: the prints of the order that two of its
        products count, each under a part of its own, are the same pieces. What the order has and what it
        used is summed by it, or a print moved from the line of one to the line of the other would be
        there twice. Only a print says so: a plate the two share does not, for a part of the same name
        may come to each from a file of its own."""
        return self._objects.get(part_id, part_id)

    def claiming(self, archive: PrintArchive) -> list[int]:
        """The products the print's plate belongs to (:func:`products_for_print`)."""
        return products_for_print(
            self.plate_product,
            self.whole_file_product,
            library_file_id=archive.library_file_id,
            plate_index=archive.plate_index,
        )

    def parts_named(self, archive: PrintArchive, name_key: str) -> list[int]:
        """The parts that object of the print answers for: of the products its plate belongs to, and of the
        line it is filed under."""
        home = [line.product_id for line in self.lines if line.id == archive.project_line_id]
        products = {*self.claiming(archive), *home}
        named = (self._part_indexes.get(product_id, {}).get(name_key) for product_id in products)
        return sorted(part.id for part in named if part is not None)

    def objects_of_rows(self) -> dict[int, int | None]:
        """``print_archive_parts.id → the object`` it answers for; None when no product of the order counts it."""
        return {
            row.id: next((self.object_of(part_id) for part_id in self.parts_named(archive, row.name_key)), None)
            for archive in self.archives
            for row in self.archive_parts_by_archive.get(archive.id, [])
        }

    @cached_property
    def _part_indexes(self) -> dict[int, dict[str, ProductPart]]:
        return {product_id: part_index(parts) for product_id, parts in self.parts_by_product.items()}

    @cached_property
    def _objects(self) -> dict[int, int]:
        named: dict[int, int] = {}

        def first(part_id: int) -> int:
            while (known := named.get(part_id, part_id)) != part_id:
                part_id = known
            return part_id

        for archive in self.archives if len(self.parts_by_product) > 1 else ():
            if archive.status != _DONE:
                continue
            for row in self.archive_parts_by_archive.get(archive.id, []):
                same = sorted({first(part_id) for part_id in self.parts_named(archive, row.name_key)})
                for other in same[1:]:
                    named[other] = same[0]
        return {part_id: first(part_id) for part_id in named}

    def took_of(self, archive_ids: Collection[int]) -> bool:
        """Is anything of these prints written down as received by the order or given away?"""
        rows = (row for archive_id in archive_ids for row in self.archive_parts_by_archive.get(archive_id, []))
        return any(row.taken for row in rows)

    def refiled(self, archive_ids: Collection[int], line_id: int | None) -> OrderContext:
        """The order as it would be with these prints under that line – None, under none."""
        moving = set(archive_ids)
        return replace(self, archives=[_FiledUnder(row, line_id) if row.id in moving else row for row in self.archives])

    def without_line(self, line_id: int) -> OrderContext:
        """The order as it would be with the line gone, its books with it and its prints under none. Of a product
        no other line has the order knows nothing then: neither its parts nor its plates."""
        left = self.refiled([row.id for row in self.archives if row.project_line_id == line_id], None)
        lines = [line for line in self.lines if line.id != line_id]
        products = {line.product_id for line in lines}
        books = ("banked_by_line_part", "received_by_line_part", "made_by_line_part")
        others = {
            name: {key: pieces for key, pieces in getattr(self, name).items() if key[0] != line_id} for name in books
        }
        return replace(
            left,
            lines=lines,
            products_by_id={key: product for key, product in self.products_by_id.items() if key in products},
            parts_by_product={key: parts for key, parts in self.parts_by_product.items() if key in products},
            plate_product=_claims_of(products, self.plate_product),
            whole_file_product=_claims_of(products, self.whole_file_product),
            **others,
        )


def _claims_of[Plate](products: Collection[int], claims: Mapping[Plate, list[int]]) -> dict[Plate, list[int]]:
    """Which plates these products have."""
    left = {plate: [key for key in theirs if key in products] for plate, theirs in claims.items()}
    return {plate: theirs for plate, theirs in left.items() if theirs}


class _FiledUnder:
    """A print as it would stand under another line. The row itself is not touched: a flush would write it."""

    def __init__(self, archive: PrintArchive, line_id: int | None):
        self._archive, self.project_line_id = archive, line_id

    def __getattr__(self, name: str):
        return getattr(self._archive, name)


def composition_of(ctx: OrderContext, line: ProjectLine) -> Composition:
    """The line's composition — through the one reader (spec workshop-product-variants, rule 8)."""
    return saved_composition(
        line,
        ctx.parts_by_product.get(line.product_id, []),
        ctx.config_by_line.get(line.id, LineConfig()),
        ctx.defaults_by_product.get(line.product_id, {}),
    )


async def _load_configs(
    db: AsyncSession, lines: Sequence[ProjectLine], products: Iterable[Product]
) -> tuple[dict[int, LineConfig], dict[int, dict[int, int]], dict[int, Composition]]:
    """Every line's configuration, every product's standard options and the
    resulting compositions — three statements for the whole batch."""
    configs = await load_line_configs(db, [line.id for line in lines])
    parts_by_product = {p.id: list(p.parts) for p in products}
    defaults = await default_options(db, list(parts_by_product))
    compositions = {
        line.id: saved_composition(
            line,
            parts_by_product.get(line.product_id, []),
            configs.get(line.id, LineConfig()),
            defaults.get(line.product_id, {}),
        )
        for line in lines
    }
    return configs, defaults, compositions


async def _load_reserved(
    db: AsyncSession, line_ids: Sequence[int], per_by_line_part: Mapping[int, Mapping[int, int]]
) -> LineStockReads:
    """:attr:`OrderContext.reserved_by_line` AND :attr:`OrderContext.banked_by_line_part`,
    in one query for every line given.

    ⚠️ Imported inside the function on purpose: ``part_stock`` imports THIS
    module for ``index_plates`` / ``products_for_print`` / ``row_quantity``, so
    a module-level import here would close the circle. By the time a loader
    runs, both modules are fully imported.

    Both loaders go through this one helper, so "the batch loader loads the
    reservation the same way" is structural rather than a promise — the same
    reason the archive-parts ordering is shared. It returns BOTH halves for the
    same reason: one statement over ``product_part_stock_movements`` per
    response, pinned by a spy on every list and detail endpoint that has one.
    """
    from backend.app.services.part_stock import line_ledger_reads

    return await line_ledger_reads(db, line_ids, per_by_line_part)


async def _load_part_counters(
    db: AsyncSession, lines: Sequence[ProjectLine]
) -> tuple[dict[tuple[int, int], int], dict[tuple[int, int], int]]:
    """``(written off, received)`` by ``(line_id, part_id)`` — one read. The write-offs are of the
    parts lines and of the lines with extras (spec workshop-order-issue-followups, rule 47), the
    receipts of the parts lines only: a product line's are its units, and its extras' come from
    :func:`_load_extra_receipts`. A reader: only ``part_stock`` writes them."""
    written_off: dict[tuple[int, int], int] = {}
    received: dict[tuple[int, int], int] = {}
    parts_lines = {line.id for line in lines if line.mode == "parts"}
    ids = sorted(parts_lines | {line.id for line in lines if line.extra_percentages})
    for start in range(0, len(ids), IN_CHUNK):
        rows = await db.execute(
            select(
                ProjectLinePartStock.line_id,
                ProjectLinePartStock.part_id,
                ProjectLinePartStock.written_off,
                ProjectLinePartStock.received,
            ).where(ProjectLinePartStock.line_id.in_(ids[start : start + IN_CHUNK]))
        )
        for line_id, part_id, off, got in rows.all():
            if off:
                written_off[(line_id, part_id)] = off
            if got and line_id in parts_lines:
                received[(line_id, part_id)] = got
    return written_off, received


async def _load_extra_receipts(db: AsyncSession, lines: Sequence[ProjectLine]) -> dict[tuple[int, int], int]:
    ids = [line.id for line in lines if line.mode == "product" and line.extra_percentages]
    out = {}
    for start in range(0, len(ids), IN_CHUNK):
        rows = await db.execute(
            select(ProjectLinePartStock.line_id, ProjectLinePartStock.part_id, ProjectLinePartStock.received).where(
                ProjectLinePartStock.line_id.in_(ids[start : start + IN_CHUNK])
            )
        )
        out.update({(lid, pid): qty for lid, pid, qty in rows.all()})
    return out


async def _load_queued(db: AsyncSession, project_ids: Sequence[int]) -> dict[int, dict[int | None, int]]:
    """``project_id → {line_id or None → pending rows}`` over both queue tiers,
    one statement per tier for every order asked about. The per-order loader
    and the batch loader both come through here, so a list row and the page it
    opens cannot disagree about what is waiting. The conditions are the order's
    queue section's too (``services/order_queue``), so the tile counts exactly
    the rows the section lists."""
    out: dict[int, dict[int | None, int]] = defaultdict(lambda: defaultdict(int))
    if not project_ids:
        return out
    for project_id, line_id, n in (
        await db.execute(
            select(PrintQueueItem.project_id, PrintQueueItem.project_line_id, func.count(PrintQueueItem.id))
            .where(PrintQueueItem.project_id.in_(project_ids), *queued_printer_row_conditions())
            .group_by(PrintQueueItem.project_id, PrintQueueItem.project_line_id)
        )
    ).all():
        out[project_id][line_id] += n
    for project_id, line_id, n in (
        await db.execute(
            select(AutoQueueItem.project_id, AutoQueueItem.project_line_id, func.count(AutoQueueItem.id))
            .where(AutoQueueItem.project_id.in_(project_ids), *awaiting_auto_row_conditions())
            .group_by(AutoQueueItem.project_id, AutoQueueItem.project_line_id)
        )
    ).all():
        out[project_id][line_id] += n
    return out


async def load_order_context(db: AsyncSession, project_id: int) -> OrderContext | None:
    project = (
        await db.execute(select(Project).options(selectinload(Project.lines)).where(Project.id == project_id))
    ).scalar_one_or_none()
    if project is None:
        return None
    lines = sorted(project.lines, key=lambda line: (line.sort_order, line.id))
    product_ids = {line.product_id for line in lines}
    products = (
        (
            await db.execute(
                select(Product)
                .options(selectinload(Product.parts), selectinload(Product.plates))
                .where(Product.id.in_(product_ids))
            )
        )
        .scalars()
        .all()
        if product_ids
        else []
    )
    plate_products, whole_file_products = index_plates(plate for product in products for plate in product.plates)
    archives = (
        (
            await db.execute(
                select(PrintArchive)
                .where(PrintArchive.project_id == project_id, *live_archive_conditions())
                .order_by(PrintArchive.created_at, PrintArchive.id)
            )
        )
        .scalars()
        .all()
    )
    parts_rows = (
        (
            await db.execute(
                select(PrintArchivePart)
                .where(PrintArchivePart.archive_id.in_([a.id for a in archives]))
                # ⚠️ ``hand_out`` deals these rows out one at a time, so their
                # order decides which line gets a part when two both count it.
                # An unordered SELECT leaves that to the backend — and the batch
                # loader below reads the same table with a different filter, so
                # "the two loaders agree" was a property of the plan, not of the
                # code. Ordering both by id makes the parity structural.
                .order_by(PrintArchivePart.id)
            )
        )
        .scalars()
        .all()
        if archives
        else []
    )
    by_archive: dict[int, list[PrintArchivePart]] = defaultdict(list)
    for row in parts_rows:
        by_archive[row.archive_id].append(row)
    procurement = {
        row.product_part_id: row.quantity_acquired
        for row in (
            await db.execute(select(ProjectProcurement).where(ProjectProcurement.project_id == project_id))
        ).scalars()
    }
    configs, defaults, compositions = await _load_configs(db, lines, products)
    reads = await _load_reserved(db, [line.id for line in lines], per_by_line(compositions))
    written_off, received = await _load_part_counters(db, lines)
    extra_received = await _load_extra_receipts(db, lines)
    queued = (await _load_queued(db, [project_id])).get(project_id, {})
    return OrderContext(
        project=project,
        lines=lines,
        products_by_id={p.id: p for p in products},
        parts_by_product={p.id: list(p.parts) for p in products},
        plate_product=plate_products,
        archives=list(archives),
        archive_parts_by_archive=dict(by_archive),
        procurement_by_part=procurement,
        whole_file_product=whole_file_products,
        reserved_by_line=reads.reserved_units,
        reserved_by_line_part=reads.reserved_by_part,
        used_by_line_part=reads.used_by_part,
        made_by_line_part=reads.made_by_part,
        extra_received_by_line_part=extra_received,
        banked_by_line_part=reads.banked_by_part,
        written_off_by_line_part=written_off,
        received_by_line_part=received,
        queued_by_line={lid: n for lid, n in queued.items() if lid is not None},
        queued_unfiled=queued.get(None, 0),
        config_by_line=configs,
        defaults_by_product=defaults,
    )


def _new_line_figures(
    line: ProjectLine,
    comp: Composition,
    from_stock_units: int = 0,
    banked: Mapping[tuple[int, int], int] | None = None,
    written_off_parts: Mapping[tuple[int, int], int] | None = None,
    reserved_parts: Mapping[tuple[int, int], int] | None = None,
    used_parts: Mapping[tuple[int, int], int] | None = None,
    extra_received: Mapping[tuple[int, int], int] | None = None,
    made_parts: Mapping[tuple[int, int], int] | None = None,
) -> LineFigures:
    """The line's parts, each with the number of them the ORDER still wants.

    ``need = (quantity − from_stock_units) × qty_per_unit`` (pass 8, Decision
    5): kits taken off the shelf are not printed twice, so every "still needed"
    figure downstream — ``remaining``, the plan's ``outstanding``, the greedy
    hand-out's ``_room`` — drops with the reservation.

    ⚠️ ``surplus`` deliberately does NOT rise with it (Ruling 24) — see
    :func:`_finish`. It is measured against the full quantity, because the kits
    the shelf lent this line go back to the shelf through a release and not
    through the banking button.

    ⚠️ The ``max(0, …)`` is not decoration: a line edited down to a quantity
    below what it has already reserved is an ordinary state, and a negative
    need would make ``remaining`` lie.
    """
    printed = counted(comp)
    extras = extra_parts_for_line(line, comp)
    if line.extra_percentages:
        from_stock_units = min(
            from_stock_units,
            max(
                0,
                line.quantity
                - (line.from_finished or 0)
                - (line.assembled or 0)
                - (line.received or 0)
                + (line.written_off or 0),
            ),
        )
    figs = LineFigures(
        line_id=line.id,
        product_id=line.product_id,
        # A parts line (quantity fixed at 1) orders the parts it lists — the
        # unit its figures are read in (spec workshop-product-variants, rule 16).
        quantity=sum(per for _part, per in printed) if line.mode == "parts" else line.quantity,
        material=line.material,
        mode=line.mode,
        # ``or 0``: a row built in memory has no server default until it is flushed.
        # RAW, like the kits reading it extends (Finding C1): the line reports what
        # the shelves gave up; coverage and the order's sum cap it by the quantity.
        # An assembled kit stopped being a reservation of parts but covers the same
        # unit (spec workshop-order-issue, rule 23): it stays a kit off the shelf.
        from_stock_units=from_stock_units + (line.from_finished or 0) + (line.assembled or 0),
        from_finished=line.from_finished or 0,
        from_kit_units=from_stock_units + (line.assembled or 0),
        received=(line.received or 0) if line.mode != "parts" else 0,
        written_off=(line.written_off or 0) if line.mode != "parts" else 0,
        assembled=line.assembled or 0,
    )
    # A written-off unit is made again (spec workshop-order-issue-followups, rule 47).
    to_print = max(0, line.quantity - figs.from_finished - figs.assembled) + figs.written_off
    has_part_reservation = any(lid == line.id for lid, _pid in (reserved_parts or {}))
    for part, per in printed:
        bonus = extras.get(part.id, 0)
        again = (written_off_parts or {}).get((line.id, part.id), 0) if line.mode == "parts" or bonus else 0
        allocated = (reserved_parts or {}).get(
            (line.id, part.id), 0 if has_part_reservation else per * from_stock_units
        )
        mixed_used = max(0, (used_parts or {}).get((line.id, part.id), 0) - per * (line.assembled or 0))
        received_extra = (extra_received or {}).get((line.id, part.id), 0)
        stock_extra = max(0, received_extra - (made_parts or {}).get((line.id, part.id), 0))
        figs.parts.append(
            PartFigures(
                part_id=part.id,
                name=part.name,
                kind=part.kind,
                per=per,
                need=max(0, per * to_print + bonus + again - allocated - mixed_used - stock_extra),
                allocated_qty=allocated,
                stock_used_qty=mixed_used,
                extra_qty=bonus,
                extra_percent=float((line.extra_percentages or {}).get(str(part.id), 0)),
                extra_received_qty=received_extra,
                extra_stock_received_qty=stock_extra,
                extra_written_off_qty=again if line.mode == "product" else 0,
                already_banked=(banked or {}).get((line.id, part.id), 0),
                shelf=has_shelf(part),
                written_off=again,
            )
        )
    return figs


def _whole_units(figs: LineFigures, count: Callable[[PartFigures], int]) -> int:
    # ``per == 0`` rows are parts the line's configuration dropped (see
    # ``attribute``): all surplus, never a unit.
    kit = [p for p in figs.parts if p.per > 0]
    if not kit:
        return 0
    if figs.mode == "parts":
        # A written-off part was printed and broke: it covers nothing (followups, rule 47).
        return sum(min(max(0, count(p) - p.written_off), p.per) for p in kit)
    return min(count(p) // p.per for p in kit)


def _own_received(figs: LineFigures, p: PartFigures) -> int:
    """The line's own prints of this part that it has received already."""
    return p.per * figs.received - p.stock_used_qty + p.extra_received_qty - p.extra_stock_received_qty


def _finish(figs: LineFigures) -> None:
    # ⚠️ ``surplus`` is measured against the FULL quantity and ``remaining``
    # against ``need`` — the one figure the reservation does not move (Ruling
    # 24). A kit off the shelf lowers what is left to print; it does not make a
    # print that covers it "extra", because that kit is a loan the release gives
    # back. While the two shared ``need``, banking the raised surplus and then
    # releasing the reservation put the same kits on the shelf twice: 9 kits, a
    # 5-unit line holding 2 and 7 prints, and the shelf ended at 13 of a farm's
    # 16 with 5 shipped.
    for p in figs.parts:
        # A received unit is covered even when its print's defects were recorded after the
        # receipt (final review M3): the plan never asks to print what is on the shelf.
        p.remaining = max(0, p.need - max(p.kept, _own_received(figs, p)))
        # A print that replaces a written-off unit is not surplus (followups, rule 47).
        wanted = (
            p.per + p.written_off
            if figs.mode == "parts"
            else p.per * (figs.quantity + figs.written_off) + p.extra_qty + p.extra_written_off_qty
        )
        p.surplus = max(0, p.usable - wanted)
        p.bankable = max(0, p.surplus - p.already_banked) if p.shelf else 0
    figs.units_printed = _whole_units(figs, lambda p: p.usable)
    figs.units_kept = _whole_units(figs, lambda p: p.kept)
    # Capped on the wire: ``progress`` is what a bar fills from, and a bar
    # cannot be 300% full. The excess is not lost — ``units_printed`` and each
    # part's ``surplus`` carry it uncapped, which is where the overprint is
    # meant to be read. Clamping at every consumer instead was the alternative,
    # and the frontend was the only one that remembered.
    #
    # ``+ from_stock_units`` (pass 8, Decision 5): a unit taken off the shelf is
    # a unit the order has, so a fully reserved line reads 100 % with nothing
    # printed. ``units_printed`` stays prints only — the two numbers are shown
    # side by side and must not be one number that quietly means both.
    kit = [p for p in figs.parts if p.per > 0]
    mixed_covered = min(
        (
            (max(p.kept, p.per * figs.received - p.stock_used_qty) + p.allocated_qty + p.stock_used_qty) // p.per
            for p in kit
        ),
        default=0,
    )
    reserved_kits = min((p.allocated_qty // p.per for p in kit), default=0)
    figs.covered_units = min(
        figs.quantity,
        max(
            0,
            max(mixed_covered, figs.received + reserved_kits) + figs.from_finished + figs.assembled - figs.written_off,
        )
        if figs.mode == "product"
        else max(0, figs.units_kept),
    )
    figs.progress = round(figs.covered_units / figs.quantity, 4) if figs.quantity else 0.0


def line_accepts_materials(line: ProjectLine, materials: set[str]) -> bool:
    """Does this line's material take a plate carrying ``materials``?

    A line with no material takes every plate; a line with one takes only plates
    that carry it. A plate whose materials are UNKNOWN (an empty set — an
    unsliced file, an archive with no filament type) therefore matches no
    constrained line: "we do not know" is not "it matches".

    ⚠️ **Public because it is the one material rule of the whole order half**,
    asked in three places that must agree: attribution (which line a finished
    archive belongs to), the plan engine (which plates a line may print) and
    ``order_filing.line_for_plate`` (which line a queued print is filed under).
    It used to exist as two private mirrors — ``_line_accepts`` here and
    ``plan_engine._material_ok`` — which is exactly one copy too many for a rule
    a fourth caller was about to need.
    """
    return line.material is None or line.material.strip().upper() in materials


def row_quantity(row: PrintArchivePart, status: str) -> int:
    """A completed row hands over what came out good and is not used yet (``PrintArchivePart.handed_over``);
    a running one its full count.

    Public because the order-less credit in ``part_stock`` asks the same
    question of the same rows: what a finished plate actually put on a shelf is
    what a finished plate would have put against a line.
    """
    if status == _DONE:
        return row.handed_over
    return row.quantity or 0


def _room(pf: PartFigures, status: str, wanted: int) -> int:
    """How many of this part the line still lacks up to ``wanted``, never below zero. A print in
    progress competes with what is already on other printers; a finished one
    does not."""
    taken = pf.usable if status == _DONE else pf.usable + pf.in_progress
    return max(0, wanted - taken)


def _award(pf: PartFigures, status: str, quantity: int) -> None:
    if status == _DONE:
        pf.usable += quantity
    else:
        pf.in_progress += quantity


@dataclass(frozen=True)
class PartAttribution:
    """Optional read evidence from the canonical allocation, before recounts.

    These are not durable stock allocations or QC receipts. Retaining the
    actual award avoids a second pass that redistributes only checked prints
    differently between lines and then reports invented quality totals.
    """

    archive_id: int
    line_id: int
    part_id: int
    quantity: int
    #: The print's own row of the object.
    row_id: int


def attribute(
    ctx: OrderContext,
    *,
    redistributable_to: set[int] | None = None,
    part_attributions: list[PartAttribution] | None = None,
    uncertain_parts: dict[int, set[tuple[int, int]]] | None = None,
) -> tuple[dict[int, LineFigures], list[PrintArchive]]:
    """Spec §Line resolution for an archive: the unit is the archive's PART ROW.

    One plate may carry parts of several products (two lids on one bed) and one
    file may sit in several products (a shared flask), so a single print can feed
    several lines — and did, wrongly, when it was handed out whole.

    If requested, also collect lines eligible for completed pooled part rows,
    irrespective of their current room. Recount guards use this same row-level
    decision: an explicit filing pins home rows, never the foreign rows.
    """
    figures = {
        line.id: _new_line_figures(
            line,
            composition_of(ctx, line),
            ctx.reserved_by_line.get(line.id, 0),
            ctx.banked_by_line_part,
            ctx.written_off_by_line_part,
            ctx.reserved_by_line_part,
            ctx.used_by_line_part,
            ctx.extra_received_by_line_part,
            ctx.made_by_line_part,
        )
        for line in ctx.lines
    }
    indexes = ctx._part_indexes
    by_part_id = {line_id: {pf.part_id: pf for pf in figs.parts} for line_id, figs in figures.items()}
    line_by_id = {line.id: line for line in ctx.lines}

    def award(archive: PrintArchive, row: PrintArchivePart, line: ProjectLine, pf: PartFigures, quantity: int) -> None:
        _award(pf, archive.status, quantity)
        if part_attributions is not None and quantity and archive.status == _DONE:
            part_attributions.append(PartAttribution(archive.id, line.id, pf.part_id, quantity, row.id))

    def counted(line: ProjectLine, name_key: str) -> PartFigures | None:
        """This line's figures for that object, or None when its product does not
        count it — an object the product never heard of, or one it zeroed."""
        part = indexes.get(line.product_id, {}).get(name_key)
        pf = None if part is None else by_part_id[line.id].get(part.id)
        return pf if pf is not None and pf.per > 0 else None

    def spare(line: ProjectLine, name_key: str) -> PartFigures | None:
        """A ``per = 0`` row for a part of the line's product the line's
        configuration left out — a straight tail on a line switched to angled
        (spec workshop-product-variants, rule 14). The parts are real and were
        made for this order, so they read as the line's surplus and can be
        banked; a part without a shelf (marked «не рахувати» — a calibration
        cube; spec workshop-order-issue-followups, rule 34) stays uncounted."""
        part = indexes.get(line.product_id, {}).get(name_key)
        if part is None or not has_shelf(part):
            return None
        pf = by_part_id[line.id].get(part.id)
        if pf is None:
            pf = PartFigures(
                part_id=part.id,
                name=part.name,
                kind=part.kind,
                per=0,
                already_banked=ctx.banked_by_line_part.get((line.id, part.id), 0),
            )
            figures[line.id].parts.append(pf)
            by_part_id[line.id][part.id] = pf
        return pf

    def candidates(archive: PrintArchive, exclude: ProjectLine | None = None) -> list[ProjectLine]:
        """The lines this print may feed, in ``sort_order``.

        The exact plate first, then the whole-file wildcard — see
        :func:`products_for_print`, which is that rule; without its second
        lookup every single-plate print lands in "other".
        """
        product_ids = products_for_print(
            ctx.plate_product,
            ctx.whole_file_product,
            library_file_id=archive.library_file_id,
            plate_index=archive.plate_index,
        )
        materials = archive_material_set(archive.filament_type)
        return [
            ln
            for ln in ctx.lines
            if ln.product_id in product_ids and ln is not exclude and line_accepts_materials(ln, materials)
        ]

    def note_gap(archive: PrintArchive, lines: list[ProjectLine], home: ProjectLine | None = None) -> None:
        """Optional read evidence: which parts absent rows could have fed.

        Use the same home/foreign routing as hand_out, without inventing rows,
        quantities or awards. Explicit home keys cannot spill to another line.
        """
        if uncertain_parts is None or archive.status != _DONE or ctx.archive_parts_by_archive.get(archive.id):
            return
        affected = uncertain_parts.setdefault(archive.id, set())
        for line in lines:
            for key, part in indexes.get(line.product_id, {}).items():
                pf = by_part_id[line.id].get(part.id)
                # A later archive can introduce a configured-out part as
                # surplus. Retain that shelf part's uncertainty even before
                # spare() has created its PartFigures row.
                if part.kind != "printed" or (pf is None and not has_shelf(part)):
                    continue
                if home is not None and line.id != home.id and counted(home, key) is not None:
                    continue
                affected.add((line.id, part.id))

    def hand_out(
        archive: PrintArchive,
        rows: list[PrintArchivePart],
        lines: list[ProjectLine],
        spares: list[ProjectLine] | None = None,
        *,
        pooled: bool = False,
    ) -> set[int]:
        """Deal every part row out over ``lines`` greedily; return the ids of the
        lines that got something.

        Each row goes first to the lines that received such parts or gave them to
        free stock, up to that many: those pieces are gone, and only a line's own
        prints can answer for them. Then to the first line that counts the part and
        still needs it, the remainder to the next, and whatever survives every need to
        the first line that counts the part at all — surplus is visible, never dropped.
        Both rounds are needed for the order's shortage to come out exact; which line
        shows it is not promised. A
        row no line counts goes, as surplus, to the first of ``spares`` (default:
        ``lines``) whose product has a shelf for it (``spare``); one no product
        counts at all is skipped, exactly like a ``qty_per_unit = 0`` part.
        """
        fed: set[int] = set()
        if archive.status not in (_DONE, _RUNNING):
            return fed  # neither usable nor in progress: a failed or cancelled print counts nowhere
        for row in rows:
            takers = [(ln, pf) for ln in lines if (pf := counted(ln, row.name_key)) is not None]
            if not takers:
                quantity = row_quantity(row, archive.status)
                for ln in lines if spares is None else spares:
                    pf = spare(ln, row.name_key)
                    if pf is not None:
                        if quantity:
                            award(archive, row, ln, pf, quantity)
                            fed.add(ln.id)
                            if pooled and archive.status == _DONE and redistributable_to is not None:
                                redistributable_to.add(ln.id)
                        break
                continue
            quantity = row_quantity(row, archive.status)
            if pooled and archive.status == _DONE and quantity and redistributable_to is not None:
                redistributable_to.update(line.id for line, _ in takers)
            gone = [(ln, pf, pf.already_banked + max(0, _own_received(figures[ln.id], pf))) for ln, pf in takers]
            for line, pf, wanted in [*gone, *((ln, pf, pf.need + pf.already_banked) for ln, pf in takers)]:
                give = min(quantity, _room(pf, archive.status, wanted))
                if not give:
                    continue
                award(archive, row, line, pf, give)
                quantity -= give
                fed.add(line.id)
                if not quantity:
                    break
            if quantity:
                award(archive, row, takers[0][0], takers[0][1], quantity)
                fed.add(takers[0][0].id)
        return fed

    def uncounted_home(rows: list[PrintArchivePart], lines: list[ProjectLine]) -> ProjectLine:
        """Which candidate lists an archive that credited nobody.

        ``hand_out`` feeds nothing when every row nets to zero (a plate scrapped
        in full) or when the print failed. The work is still the order's, so it
        is listed — and the ROWS say whose: the first candidate whose product
        counts any of the row keys. Listing the first candidate flat put a
        scrapped batch of lid_b against the product that has no lid_b on that
        bed, which reads as that line's failure.

        With nothing to read — a failed print that produced no rows at all, a
        plate of test pieces no product knows — the first candidate stands.
        """
        for line in lines:
            if any(counted(line, row.name_key) is not None for row in rows):
                return line
        return lines[0]

    def list_under(archive: PrintArchive, fed: set[int]) -> None:
        """``archive_ids`` in processing order, no duplicates. One archive may
        legitimately appear under several lines; time, grams and cost are summed
        per project, so nothing is double-counted by that."""
        for line_id, figs in figures.items():
            if line_id in fed:
                figs.archive_ids.append(archive.id)
                if archive.status == _RUNNING:
                    figs.prints_in_progress += 1

    other: list[PrintArchive] = []
    # Explicit filings first, oldest first within each group, so a hand-filed
    # print counts towards a line's need before the greedy pass deals out the
    # rest — otherwise one line absorbs every loose print while its sibling sits
    # empty.
    explicit = [a for a in ctx.archives if a.project_line_id in figures]
    implicit = [a for a in ctx.archives if a.project_line_id not in figures]
    for archive in explicit:
        home = line_by_id[archive.project_line_id]
        rows = ctx.archive_parts_by_archive.get(archive.id, [])
        home_rows = [row for row in rows if counted(home, row.name_key) is not None]
        foreign_rows = [row for row in rows if counted(home, row.name_key) is None]
        # With the home as the only taker the greedy pass fills its room and drops
        # the leftover on it as surplus — which IS "in full, need or no need": an
        # operator's filing is never second-guessed. Rows the home's product does
        # not count fall through to the other candidates rather than vanishing.
        others = candidates(archive, exclude=home)
        note_gap(archive, [home, *others], home)
        fed = hand_out(archive, home_rows, [home]) | hand_out(
            archive, foreign_rows, others, [home, *others], pooled=True
        )
        list_under(archive, fed | {home.id})
    for archive in implicit:
        lines = candidates(archive)
        # No filing or linked plate gives no basis to narrow the uncertainty.
        note_gap(archive, lines or ctx.lines)
        if not lines:
            other.append(archive)
            continue
        # Candidates but nothing counted — a failed print, a plate of test pieces:
        # the work still belongs to the order, so it is listed uncounted on the
        # candidate its rows point at instead of being reported as a stranger's.
        rows = ctx.archive_parts_by_archive.get(archive.id, [])
        list_under(archive, hand_out(archive, rows, lines, pooled=True) or {uncounted_home(rows, lines).id})
    for line_id, figs in figures.items():
        figs.prints_queued = ctx.queued_by_line.get(line_id, 0)
    from backend.app.services.order_recount import apply_figures

    apply_figures(ctx, figures)
    for figs in figures.values():
        _finish(figs)
    _settle_bankable(ctx, figures)
    return figures, other


def _balance_by_line_part(
    ctx: OrderContext, figures: Mapping[int, LineFigures]
) -> tuple[dict[tuple[int, int], int], dict[tuple[int, int], int]]:
    """``(kept, received)`` by ``(line_id, part_id)``: the good parts the line's prints made less
    what it gave to free stock – below zero for a line whose prints were moved away since – and
    what it received of its own prints (a product line – ``received × per`` and its extras; a
    parts line – its counter).

    Read off the context, not off the figures alone: a line gave away or received a part its
    configuration does not name any more all the same."""
    kept: dict[tuple[int, int], int] = defaultdict(int)
    received: dict[tuple[int, int], int] = defaultdict(int, ctx.received_by_line_part)
    parts_lines = {line.id for line in ctx.lines if line.mode == "parts"}
    for line in ctx.lines:
        for pf in figures[line.id].parts:
            kept[(line.id, pf.part_id)] += pf.usable
            if line.mode != "parts" and pf.per > 0:
                received[(line.id, pf.part_id)] += max(0, (line.received or 0) * pf.per - pf.stock_used_qty)
    for key, given in ctx.banked_by_line_part.items():
        kept[key] -= given
    for key, made in ctx.made_by_line_part.items():
        if key[0] not in parts_lines:
            received[key] += made
    return kept, received


def order_parts(ctx: OrderContext, figures: Mapping[int, LineFigures]) -> tuple[dict[int, int], dict[int, int]]:
    """``(kept, received)`` per object (``OrderContext.object_of``) over the WHOLE order: the good
    parts its prints made and did not give to free stock, and the parts its lines already received.

    Receiving is capped by the order's prints, not by a line's share of them (final
    review C2): ``attribute`` hands prints out by each line's remaining need, and that
    share moves when a quantity, a take or a deletion changes the needs — a line's own
    ``received`` stays where it was, so a per-line bound alone received one print twice."""
    kept: dict[int, int] = defaultdict(int)
    received: dict[int, int] = defaultdict(int)
    by_line_kept, by_line_received = _balance_by_line_part(ctx, figures)
    for (_line_id, part_id), n in by_line_kept.items():
        kept[ctx.object_of(part_id)] += n
    for (_line_id, part_id), n in by_line_received.items():
        received[ctx.object_of(part_id)] += n
    return kept, received


def shortage(ctx: OrderContext) -> dict[int, tuple[int, int]]:
    """How many parts of each object the order received and gave away beyond the good ones its prints made, and
    beyond all they made: so many could be counted once more."""
    awards: list[PartAttribution] = []
    kept, received = order_parts(ctx, attribute(ctx, part_attributions=awards)[0])
    hidden: dict[int, int] = defaultdict(int)
    for pieces in not_awarded(ctx, awards):
        for key in {ctx.object_of(part_id) for part_id in pieces.part_ids}:
            hidden[key] += pieces.left
    short = {key: received.get(key, 0) - kept.get(key, 0) for key in kept.keys() | received.keys()}
    return {key: (max(0, n), max(0, n - hidden[key])) for key, n in short.items()}


def shortage_of_parts(ctx: OrderContext) -> dict[int, tuple[int, int]]:
    """:func:`shortage` by the part: of two states of an order the objects are not the same."""
    short = shortage(ctx)
    parts = (part.id for parts in ctx.parts_by_product.values() for part in parts)
    return {part_id: short.get(ctx.object_of(part_id), (0, 0)) for part_id in parts}


def shortest_line(ctx: OrderContext, before: Mapping[int, tuple[int, int]]) -> ProjectLine:
    """Of an order that is short (:func:`shortage`): the line that received and gave away the most beyond what
    it has of the order's prints. Of the parts that were not so short ``before`` (:func:`shortage_of_parts`)
    first, then of any that is: a line whose print stands under another of its product has little of its own
    too, and lacks nothing."""
    now = shortage_of_parts(ctx)
    kept, received = _balance_by_line_part(ctx, attribute(ctx)[0])
    short: dict[int, list[int]] = defaultdict(lambda: [0, 0])
    for key in kept.keys() | received.keys():
        line_id, part_id = key
        beyond, then = now.get(part_id, (0, 0)), before.get(part_id, (0, 0))
        lacks = max(0, received.get(key, 0) - kept.get(key, 0))
        short[line_id][0] += lacks if beyond[0] > then[0] or beyond[1] > then[1] else 0
        short[line_id][1] += lacks if beyond[0] else 0
    return max(ctx.lines, key=lambda line: short[line.id])


def left_over(ctx: OrderContext, figures: Mapping[int, LineFigures]) -> dict[tuple[int, int], int]:
    """``(line_id, part_id) → pieces`` the order still has of its prints: good, not given to free
    stock, not received (spec drukarmy-shipping, §6). Over an object's lines they add up to
    ``max(0, kept − received)`` of :func:`order_parts`; only parts with a shelf, only what there is."""
    return _shared_out(ctx, figures, lambda _pf, has: has)


def gone_by_line_part(
    ctx: OrderContext, figures: Mapping[int, LineFigures] | None = None
) -> dict[tuple[int, int], int]:
    """What each line received of the order's prints and gave to free stock, by ``(line_id, part_id)``."""
    _kept, gone = _balance_by_line_part(ctx, attribute(ctx)[0] if figures is None else figures)
    for key, given in ctx.banked_by_line_part.items():
        gone[key] += given
    return dict(gone)


def prints_giving(
    ctx: OrderContext, wanted: Mapping[tuple[int, int], int], taken: Mapping[int, int] | None = None
) -> dict[int, int]:
    """``print_archive_parts.id → pieces``: of which prints so many of each ``(line_id, part_id)`` are taken
    now. A line's own prints before the order's others of that object; one of another product's plate, which is
    there by hand and may turn out a mistake, after the others; the one that ended first before the rest. And of a
    print no more than the order has not taken yet (``taken`` – by the rows' ids, where it is not what they say).
    What no print has – a person counted it in (``order_recount``) – is no print's."""
    awards: list[PartAttribution] = []
    attribute(ctx, part_attributions=awards)
    prints, products = {row.id: row for row in ctx.archives}, {line.id: line.product_id for line in ctx.lines}

    def comes(award: PartAttribution) -> tuple[bool, datetime, int]:
        archive = prints[award.archive_id]
        ended, theirs = (archive.completed_at or archive.created_at).replace(tzinfo=None), ctx.claiming(archive)
        return bool(theirs) and products[award.line_id] not in theirs, ended, archive.id

    awards.sort(key=comes)
    _taken, free = _known(ctx, _awarded(awards), taken)
    given: dict[int, int] = defaultdict(int)
    left = dict(wanted)
    for own in (True, False):
        for (line, part_id), wants in left.items():
            for some in free:
                if some.answers(ctx, line if own else None, part_id):
                    now = min(some.left, wants)
                    some.left -= now
                    wants -= now
                    given[some.row_id] += now
            left[(line, part_id)] = wants
    return {row_id: pieces for row_id, pieces in given.items() if pieces}


def taken_as(ctx: OrderContext, gone: Mapping[tuple[int, int], int]) -> dict[int, int]:
    """``print_archive_parts.id → the part`` it was taken as, of the prints no product of the order counts any more:
    the file was unlinked from the product since, or deleted. The row names the object all the same. Where several
    products have a part of that name, it is the one whose goods (``gone``) the other prints say the least of and
    could not have given. The prints that say something was taken of them choose first; a row is missing when no
    product has such a part now."""
    objects = ctx.objects_of_rows()
    rows = [
        row
        for archive in ctx.archives
        if archive.status == _DONE
        for row in ctx.archive_parts_by_archive.get(archive.id, [])
    ]
    lost = sorted((row for row in rows if objects[row.id] is None), key=lambda row: not row.taken)
    if not lost:
        return {}
    unsaid: dict[int | None, int] = defaultdict(int)
    free: dict[int | None, int] = defaultdict(int)
    for (_line_id, part_id), pieces in gone.items():
        unsaid[ctx.object_of(part_id)] += pieces
    for row in rows:
        unsaid[objects[row.id]] -= row.taken or 0
        free[objects[row.id]] += row.handed_over - (row.taken or 0)

    def fits(part_id: int) -> tuple[int, int]:
        key = ctx.object_of(part_id)
        return max(0, unsaid[key] - free[key]), unsaid[key]

    given: dict[int, int] = {}
    for row in lost:
        named = (index.get(row.name_key) for index in ctx._part_indexes.values())
        if parts := [part.id for part in named if part is not None]:
            given[row.id] = part_id = max(parts, key=fits)
            unsaid[ctx.object_of(part_id)] -= row.taken or min(row.handed_over, fits(part_id)[0])
    return given


def used_of_prints(ctx: OrderContext, line_id: int | None = None) -> dict[int, tuple[int, int]]:
    """``print_archive_parts.id → (pieces, of them written down as taken)`` the order received or gave to free
    stock; with ``line_id``, that line alone, before it is deleted.

    What the prints say was taken of them comes first. The rest was used before that was written down (m338),
    and is a reading of the books: a line used the good parts of its own prints, the oldest first, and what
    they do not cover came from the order's other prints. What no good part answers for was called defective
    after it was used, or came of a print no product counts any more (:func:`taken_as`): it is written all the
    same, or the parts would be there once more when the defect turns out a mistake or the file is linked again.

    A line that goes takes nothing the lines that stay need for theirs: a print filed under it may be the
    only one of another line's product."""
    awards: list[PartAttribution] = []
    figures, _other = attribute(ctx, part_attributions=awards)
    gone = gone_by_line_part(ctx, figures)
    age = {archive.id: position for position, archive in enumerate(ctx.archives)}
    awards.sort(key=lambda award: age[award.archive_id])
    given = taken_as(ctx, gone)
    hidden = [
        replace(some, part_ids={given[some.row_id]}) if some.row_id in given else some
        for some in not_awarded(ctx, awards)
    ]
    known, unknown = _known(ctx, _awarded(awards) + hidden)
    good, hidden = unknown[: len(awards)], unknown[len(awards) :]
    used: dict[int, list[int]] = defaultdict(lambda: [0, 0])
    later = ctx if line_id is None else ctx.without_line(line_id)
    then = later.objects_of_rows() | {row_id: later.object_of(part_id) for row_id, part_id in given.items()}
    # What a print answers for once the line is gone, beyond what the lines that stay need of it.
    spare: dict[int | None, int] = defaultdict(int)
    for some in known + unknown:
        spare[then[some.row_id]] += some.left
    for (line, part_id), wanted in gone.items():
        if line_id is not None and line != line_id:
            spare[later.object_of(part_id)] -= wanted

    def take(pieces: list[Pieces]) -> None:
        for own in (True, False):
            for (line, part_id), wanted in gone.items():
                goes = line_id in (None, line)
                for some in pieces:
                    if not some.answers(ctx, line if own else None, part_id):
                        continue
                    object_then = then[some.row_id]
                    if not goes and object_then != later.object_of(part_id):
                        continue
                    taken = max(0, min(some.left, wanted, spare[object_then] if goes else wanted))
                    some.left -= taken
                    wanted -= taken
                    if goes:
                        spare[object_then] -= taken
                        used[some.row_id][0] += taken
                        used[some.row_id][1] += taken if pieces is known else 0
                gone[(line, part_id)] = wanted

    for pieces in (known, good, hidden):
        if any(wanted > 0 for wanted in gone.values()):
            take(pieces)
    return {row_id: (pieces, taken) for row_id, (pieces, taken) in used.items() if pieces}


@dataclass
class Pieces:
    """Pieces of one object of one print: whose they are, which parts they answer for, how many are left."""

    row_id: int
    line_id: int | None
    part_ids: set[int]
    left: int

    def answers(self, ctx: OrderContext, line_id: int | None, part_id: int) -> bool:
        """Is it that part of that line's own; without a line – that object, whosever?"""
        if line_id is not None:
            return self.line_id == line_id and part_id in self.part_ids
        return ctx.object_of(part_id) in map(ctx.object_of, self.part_ids)


def _awarded(awards: Sequence[PartAttribution]) -> list[Pieces]:
    return [Pieces(award.row_id, award.line_id, {award.part_id}, award.quantity) for award in awards]


def _known(
    ctx: OrderContext, pieces: Sequence[Pieces], said: Mapping[int, int] | None = None
) -> tuple[list[Pieces], list[Pieces]]:
    """The pieces the prints say their order took, and the rest. ``said`` – by the rows' ids, in their place."""
    taken = {row.id: row.taken or 0 for rows in ctx.archive_parts_by_archive.values() for row in rows}
    taken |= said or {}
    known, rest = [], []
    for some in pieces:
        now = min(some.left, taken[some.row_id])
        taken[some.row_id] -= now
        known.append(replace(some, left=now))
        rest.append(replace(some, left=some.left - now))
    return known, rest


def not_awarded(ctx: OrderContext, awards: Sequence[PartAttribution]) -> list[Pieces]:
    """The pieces of the order's prints that no line was given and nobody used: the defective, and after
    them the good ones of a print no line counts any more."""
    given: dict[int, int] = defaultdict(int)
    for award in awards:
        given[award.row_id] += award.quantity
    defective, uncounted = [], []
    for archive in ctx.archives:
        for row in ctx.archive_parts_by_archive.get(archive.id, []) if archive.status == _DONE else ():
            left = (row.quantity or 0) - (row.used or 0) - given[row.id]
            parts = set(ctx.parts_named(archive, row.name_key))
            there = uncounted if row_quantity(row, _DONE) > given[row.id] else defective
            there.append(Pieces(row.id, archive.project_line_id, parts, left))
    return defective + uncounted


def _shared_out(
    ctx: OrderContext, figures: Mapping[int, LineFigures], offer: Callable[[PartFigures, int], int]
) -> dict[tuple[int, int], int]:
    """What each line offers of what it has, less what other lines of the order owe.

    A line owes when it received or gave away more than the prints it now has: they were filed to
    another line since, and that line offers parts that are gone. ``offer`` is asked with the
    line's figures and with what it has left."""
    kept, received = _balance_by_line_part(ctx, figures)
    owed: dict[int, int] = defaultdict(int)
    for key in kept.keys() | received.keys():
        owed[ctx.object_of(key[1])] += max(0, received.get(key, 0) - kept.get(key, 0))
    out: dict[tuple[int, int], int] = {}
    for line in ctx.lines:
        for pf in figures[line.id].parts:
            key = (line.id, pf.part_id)
            offered = offer(pf, max(0, kept.get(key, 0) - received.get(key, 0))) if pf.shelf else 0
            settled = min(offered, owed[ctx.object_of(pf.part_id)])
            owed[ctx.object_of(pf.part_id)] -= settled
            if offered > settled:
                out[key] = offered - settled
    return out


def _settle_bankable(ctx: OrderContext, figures: Mapping[int, LineFigures]) -> None:
    """What the surplus action may move. An order that is on keeps what its lines ordered; a
    cancelled one wants nothing, so everything it has left is its surplus."""
    cancelled = ctx.project.status == "cancelled"
    going = left_over(ctx, figures) if cancelled else _shared_out(ctx, figures, lambda pf, has: min(pf.bankable, has))
    for line in ctx.lines:
        for pf in figures[line.id].parts:
            pf.bankable = going.get((line.id, pf.part_id), 0)
            if cancelled:
                pf.surplus = pf.already_banked + pf.bankable


def procurement_figures(ctx: OrderContext) -> list[ProcurementFigures]:
    """Need per purchased part is Σ over the ORDER's lines — printed progress
    never enters it, which is why no line figures are taken here."""
    need_by_part: dict[str | int, int] = defaultdict(int)
    names: dict[str | int, ProductPart] = {}
    for line in ctx.lines:
        for part, per in composition_of(ctx, line):
            if part.kind == "purchased" and per > 0:
                key = part.composition_identity or part.id
                need_by_part[key] += per * line.quantity
                names.setdefault(key, part)
    out: list[ProcurementFigures] = []
    for key, need in need_by_part.items():
        part = names[key]
        acquired = ctx.procurement_by_part.get(part.id, 0) if part.id > 0 else 0
        price = part.unit_price
        out.append(
            ProcurementFigures(
                part_id=part.id,
                part_identity=part.composition_identity,
                name=part.name,
                need=need,
                acquired=acquired,
                remaining=max(0, need - acquired),
                unit_price=price,
                sourcing_url=part.sourcing_url,
                planned_cost=None if price is None else round(need * price, 2),
                # Nothing bought is a known zero, even for a part without a price.
                acquired_cost=0.0
                if acquired <= 0
                else None
                if price is None
                else round(min(acquired, need) * price, 2),
            )
        )
    return out


def procurement_totals(rows: list[ProcurementFigures], total_cost: float, price: float | None) -> dict:
    """WS-13 E1 PR4–PR7: what the order's purchases cost so far, beside the prints'
    ``total_cost`` — never inside it, so ``total_cost`` / ``margin`` keep their meaning.
    One unknown contribution makes the sum unknown; its known part and the flag say how
    much of it is known. No purchases at all is a known 0.00."""
    known = round(sum(row.acquired_cost or 0.0 for row in rows), 2)
    partial = any(row.acquired_cost is None for row in rows)
    cost = None if partial else known
    with_procurement = None if cost is None else round(total_cost + cost, 2)
    return {
        "procurement_cost": cost,
        "procurement_known_cost": known,
        "procurement_partial": partial,
        "cost_with_procurement": with_procurement,
        "margin_with_procurement": None
        if price is None or with_procurement is None
        else round(price - with_procurement, 2),
    }


def _units_complete(ctx: OrderContext, line_figures: Mapping[int, LineFigures]) -> int:
    """Units the order can hand over: printed (or off the shelf) AND with their
    purchased parts acquired. Each line is gated by its OWN configuration's
    purchased parts (spec workshop-product-variants), handed the acquired stock
    in line order; a parts line hands over what it covered."""
    left = dict(ctx.procurement_by_part)
    total = 0
    for line in ctx.lines:
        figs = line_figures.get(line.id)
        if figs is None:
            continue
        if figs.mode == "parts":
            total += figs.covered_units
            continue
        # Mixed kits (some reserved parts, the rest printed) are complete too.
        # Keep the existing uncapped whole-print overproduction reading, while
        # coverage contributes only units this line actually ordered.
        units = max(figs.covered_units, figs.units_kept + min(figs.from_stock_units, figs.quantity))
        purchased = [(p, per) for p, per in composition_of(ctx, line) if p.kind == "purchased" and per > 0]
        for part, per in purchased:
            units = min(units, left.get(part.id, 0) // per)
        for part, per in purchased:
            left[part.id] = left.get(part.id, 0) - units * per
        total += units
    return total


def project_figures(
    ctx: OrderContext, line_figures: dict[int, LineFigures], other: list[PrintArchive]
) -> ProjectFigures:
    pf = ProjectFigures()
    for figs in line_figures.values():
        pf.ordered += figs.quantity
        pf.printed += figs.units_printed
        pf.covered_units += figs.covered_units
        # Kits off the shelf are units the order HAS, so they enter ``complete``
        # (still gated by the purchased parts — a kit with no screws assembles
        # into nothing) and every "still needed" figure below. Only ``printed``
        # and ``ordered`` stay literal: the customer ordered that many and the
        # farm printed this many.
        #
        # ⚠️ CAPPED AT THE LINE before it is summed, unlike the per-line figure
        # which stays the raw ledger reading. A line ordering ONE while holding
        # five kits (the shelf was taken before the quantity was edited down)
        # would otherwise donate its four spare kits to a sibling line that has
        # nothing, and the order would report five units complete out of two
        # ordered. Per line the honest number matters; summed, only what THIS
        # line can use does.
        from_stock = min(figs.from_stock_units, figs.quantity)
        pf.from_stock_units += from_stock
        # NOT capped, and nothing like ``from_stock_units``: this is a count of
        # PARTS the button would move, summed exactly as ``bank_surplus`` writes
        # them (Ruling 30). The two must be the same arithmetic or the button
        # lights over an order it then reports "nothing to bank" for.
        pf.bankable_surplus += sum(p.bankable for p in figs.parts)
    pf.complete = _units_complete(ctx, line_figures)
    pf.remaining = pf.ordered - pf.covered_units
    for a in ctx.archives:
        pf.total_time_seconds += int(a.actual_time_seconds or a.print_time_seconds or 0)
        pf.total_filament_grams += float(a.filament_used_grams or 0)
        pf.total_filament_cost += float(a.cost or 0)
        pf.total_energy_cost += float(a.energy_cost or 0)
        energy_status = meter_watch.energy_wire_fields(a.extra_data, a.energy_kwh)["energy_status"]
        pf.energy_estimated += energy_status == "estimated"
        pf.energy_unavailable += energy_status == "unavailable"
        pf.total_wear_cost += float(a.wear_cost or 0)
        pf.defective += int(a.defective_count or 0)
    pf.total_filament_grams = round(pf.total_filament_grams, 2)
    pf.total_filament_cost = round(pf.total_filament_cost, 2)
    pf.total_energy_cost = round(pf.total_energy_cost, 2)
    pf.total_wear_cost = round(pf.total_wear_cost, 2)
    pf.total_cost = round(pf.total_filament_cost + pf.total_energy_cost + pf.total_wear_cost, 2)
    pf.margin = round(ctx.project.price - pf.total_cost, 2) if ctx.project.price is not None else None
    pf.prints_in_progress = sum(1 for a in ctx.archives if a.status == _RUNNING)
    pf.prints_queued = sum(ctx.queued_by_line.values()) + ctx.queued_unfiled
    # Capped for the same reason a line's is (see ``_finish``): ``printed`` and
    # ``ordered`` sit beside it uncapped, so an overprinted order still reads
    # "5 of 3" while its bar stays full rather than overflowing its track.
    pf.progress = round(pf.covered_units / pf.ordered, 4) if pf.ordered else 0.0
    pf.other_prints_count = len(other)
    # ⚠️ ``all_printed`` is what the close-the-order banner reads, so a line
    # covered entirely from stock must satisfy it — otherwise an order that
    # needs no further print never suggests closing.
    pf.all_printed = bool(line_figures) and all(
        f.covered_units >= f.quantity and not any(p.extra_qty and p.remaining for p in f.parts)
        for f in line_figures.values()
    )
    return pf


# ---------- the same figures, for many orders at once ----------


@dataclass(slots=True)
class GroupedLineFigures:
    """One order line's units, as ``attribute`` counts them.

    ``usable_units`` is ``LineFigures.units_printed`` — the number of whole units
    the line's parts support, and deliberately NOT capped: an overprinted line
    reports 3 against an ordered 2, which is what the product page and the order
    page both show. ``need`` is the line's own quantity, so a caller that wants
    the capped number takes ``min`` of the two and every caller that does not
    keeps the honest one.

    ⚠️ No ``project_id`` here and no pre-capped ``printed_units``: both were
    carried for a reader that never appeared, and the order id is already on the
    :class:`GroupedOrderFigures` the line hangs off. A figure nobody reads is a
    figure nobody notices going wrong.
    """

    line_id: int
    product_id: int
    need: int
    usable_units: int
    #: Kits this line took off the product's free stock (pass 8, Decision 5).
    #: Beside ``usable_units``, never inside it: one is prints, the other is
    #: the shelf, and the caller that wants "done" adds them.
    from_stock_units: int = 0
    #: ``product`` or ``parts`` — a parts line's numbers are parts, not units.
    mode: str = "product"
    #: ``LineFigures.covered_units``: prints and the shelf together, issued ones too, never above ``need``.
    covered_units: int = 0


@dataclass(slots=True)
class GroupedOrderFigures:
    """The order-level half. ``total_cost`` lives HERE and not on the line: an
    archive may legitimately be listed under several lines (a shared plate), so
    the cost is summed once per order over its archives — putting it on the line
    would double-count it the moment anybody added the lines up."""

    project_id: int
    ordered: int
    printed: int
    covered_units: int
    remaining: int
    progress: float
    total_cost: float
    #: The order's kits off the shelf, ALREADY CAPPED per line — literally
    #: ``ProjectFigures.from_stock_units``, copied rather than re-summed here.
    #: The cap (``min(from_stock_units, quantity)`` before the sum) is a rule
    #: with a reason, spelled out in :func:`project_figures`; a caller adding
    #: the lines up itself would be the second place it lives, and the first
    #: one to forget it.
    from_stock_units: int = 0
    #: ``ProjectFigures.bankable_surplus``, copied for the same reason
    #: ``from_stock_units`` is: the parts «Списати надлишок» would still move
    #: (Ruling 30), computed once in :func:`project_figures` and never re-summed
    #: by a second reader.
    bankable_surplus: int = 0
    prints_in_progress: int = 0
    prints_queued: int = 0
    #: ``ProjectFigures.all_printed``, copied like ``from_stock_units``: the
    #: close-the-order banner's verdict, which the orders tile «fully covered»
    #: counts (spec workshop-lists, rule 2) — never re-derived by a reader.
    all_printed: bool = False
    lines: list[GroupedLineFigures] = field(default_factory=list)


async def batch_contexts(db: AsyncSession, project_ids: Sequence[int]) -> list[OrderContext]:
    """Every :class:`OrderContext` in ``project_ids``, in a fixed number of queries.

    The per-order loader is right for one order and wrong once per row of a
    list — five statements per order plus every archive of it, which is how the
    orders list, the customer page and every product endpoint each ran an N+1.

    This is the SAME loader, batched: identical filters, identical ordering,
    identical indexes, so the contexts it returns are the ones
    :func:`load_order_context` would have returned one at a time — and a test
    asserts exactly that. The arithmetic afterwards is untouched; nothing here
    re-derives a figure in SQL, because a second implementation of the
    attribution rules is a second answer waiting to disagree with the first.

    "Fixed" is NINE statements — projects, their lines, products, their parts,
    their plates, archives, archive parts, procurement, stock reservations — up
    to three chunkings: ``selectin``'s own 500-parent split on each of the
    three eager loads, the 500-id slicing of the archive-parts ``IN`` below,
    and the reservation reader's own. So it is fixed in the number of ORDERS
    and not quite constant in the size of the farm; nothing here degrades to
    per-order.

    Public since pass 8: ``plan_engine`` has imported it since pass 7 (the
    candidates endpoint plans a page of orders at once), and a leading
    underscore on a name two modules already share only tells the next reader
    something untrue.
    """
    if not project_ids:
        return []
    projects = (
        (await db.execute(select(Project).options(selectinload(Project.lines)).where(Project.id.in_(project_ids))))
        .scalars()
        .all()
    )
    lines_by_project = {p.id: sorted(p.lines, key=lambda line: (line.sort_order, line.id)) for p in projects}
    product_ids = {line.product_id for lines in lines_by_project.values() for line in lines}
    products = (
        (
            await db.execute(
                select(Product)
                .options(selectinload(Product.parts), selectinload(Product.plates))
                .where(Product.id.in_(product_ids))
            )
        )
        .scalars()
        .all()
        if product_ids
        else []
    )
    products_by_id = {p.id: p for p in products}
    archives_by_project: dict[int, list[PrintArchive]] = defaultdict(list)
    for archive in (
        (
            await db.execute(
                select(PrintArchive)
                .where(PrintArchive.project_id.in_(project_ids), *live_archive_conditions())
                .order_by(PrintArchive.project_id, PrintArchive.created_at, PrintArchive.id)
            )
        )
        .scalars()
        .all()
    ):
        archives_by_project[archive.project_id].append(archive)
    archive_ids = [a.id for archives in archives_by_project.values() for a in archives]
    parts_by_archive: dict[int, list[PrintArchivePart]] = defaultdict(list)
    # ⚠️ Chunked, and it is the only list here that is. The three project-keyed
    # ``IN``s above grow with the NUMBER OF ORDERS the caller asked about —
    # unpaginated today (``list_projects`` answers every matching order), but
    # bounded by a farm's order count. This one multiplies that by the prints
    # each order carries: a few hundred orders of a few hundred prints each puts
    # tens of thousands of bound parameters into one statement, and SQLite
    # refuses past 32766 of them (``too many SQL variables``); PostgreSQL accepts
    # it and plans it badly. Slicing costs one extra statement per 500 archives
    # and bounds the worst case instead.
    for start in range(0, len(archive_ids), IN_CHUNK):
        for row in (
            (
                await db.execute(
                    select(PrintArchivePart)
                    .where(PrintArchivePart.archive_id.in_(archive_ids[start : start + IN_CHUNK]))
                    # The per-order loader's ordering, for the reason stated
                    # there: ``hand_out`` reads these in sequence. Each slice is
                    # ordered and the rows are bucketed per archive below, so the
                    # concatenation of the slices cannot disturb a single
                    # archive's own sequence.
                    .order_by(PrintArchivePart.id)
                )
            )
            .scalars()
            .all()
        ):
            parts_by_archive[row.archive_id].append(row)
    procurement_by_project: dict[int, dict[int, int]] = defaultdict(dict)
    for row in (
        await db.execute(select(ProjectProcurement).where(ProjectProcurement.project_id.in_(project_ids)))
    ).scalars():
        procurement_by_project[row.project_id][row.product_part_id] = row.quantity_acquired
    # One ledger read for every line of every order asked about — the same
    # helper the per-order loader uses, so the two cannot drift about what a
    # line has taken off the shelf or already banked onto it.
    all_lines = [line for lines in lines_by_project.values() for line in lines]
    configs, defaults, compositions = await _load_configs(db, all_lines, products)
    reads = await _load_reserved(db, [line.id for line in all_lines], per_by_line(compositions))
    reserved = reads.reserved_units
    written_off_all, received_all = await _load_part_counters(db, all_lines)
    extra_received_all = await _load_extra_receipts(db, all_lines)
    # Same helper the per-order loader uses, so a list row and the page it opens
    # cannot disagree about what is waiting in either queue tier.
    queued_all = await _load_queued(db, list(project_ids))

    out: list[OrderContext] = []
    for project in projects:
        lines = lines_by_project[project.id]
        queued = queued_all.get(project.id, {})
        # Built from THIS order's products only, exactly as the per-order loader
        # does. A shared index over every order's products would answer the same
        # (``candidates`` filters on the order's own lines) but it would be a
        # different object than the one parity is claimed against.
        own_products = [products_by_id[pid] for pid in {line.product_id for line in lines} if pid in products_by_id]
        plate_products, whole_file_products = index_plates(
            plate for product in own_products for plate in product.plates
        )
        archives = archives_by_project.get(project.id, [])
        line_ids = {line.id for line in lines}
        out.append(
            OrderContext(
                project=project,
                lines=lines,
                products_by_id={p.id: p for p in own_products},
                parts_by_product={p.id: list(p.parts) for p in own_products},
                plate_product=plate_products,
                archives=list(archives),
                archive_parts_by_archive={a.id: parts_by_archive[a.id] for a in archives if a.id in parts_by_archive},
                procurement_by_part=procurement_by_project.get(project.id, {}),
                whole_file_product=whole_file_products,
                reserved_by_line={line.id: reserved[line.id] for line in lines if line.id in reserved},
                reserved_by_line_part={key: net for key, net in reads.reserved_by_part.items() if key[0] in line_ids},
                used_by_line_part={key: net for key, net in reads.used_by_part.items() if key[0] in line_ids},
                made_by_line_part={key: net for key, net in reads.made_by_part.items() if key[0] in line_ids},
                extra_received_by_line_part={key: net for key, net in extra_received_all.items() if key[0] in line_ids},
                banked_by_line_part={key: net for key, net in reads.banked_by_part.items() if key[0] in line_ids},
                written_off_by_line_part={key: n for key, n in written_off_all.items() if key[0] in line_ids},
                received_by_line_part={key: n for key, n in received_all.items() if key[0] in line_ids},
                queued_by_line={lid: n for lid, n in queued.items() if lid is not None},
                queued_unfiled=queued.get(None, 0),
                config_by_line={line.id: configs[line.id] for line in lines},
                defaults_by_product={p.id: defaults.get(p.id, {}) for p in own_products},
            )
        )
    return out


async def grouped_figures(
    db: AsyncSession, *, project_ids: Sequence[int] | None = None, product_ids: Sequence[int] | None = None
) -> list[GroupedOrderFigures]:
    """The order figures for many orders in one round of queries.

    Ask by order (the orders list, the customer page) or by product (the product
    page, which knows a product and not the orders it sits in — ``product_ids``
    resolves them through ``project_lines``, and finds cancelled orders too:
    "how many were ever printed" counts every status).

    Cost of an empty ask is nothing; asking for neither is a programming error,
    not "everything", because a silent full-table sweep is what this function
    exists to stop.
    """
    if project_ids is None and product_ids is None:
        raise ValueError("grouped_figures needs project_ids or product_ids")
    ids = set(project_ids or ())
    if product_ids:
        ids |= set(
            (await db.execute(select(ProjectLine.project_id).where(ProjectLine.product_id.in_(product_ids)).distinct()))
            .scalars()
            .all()
        )
    out: list[GroupedOrderFigures] = []
    for ctx in await batch_contexts(db, sorted(ids)):
        line_figures, other = attribute(ctx)
        pf = project_figures(ctx, line_figures, other)
        out.append(
            GroupedOrderFigures(
                project_id=ctx.project.id,
                ordered=pf.ordered,
                printed=pf.printed,
                covered_units=pf.covered_units,
                remaining=pf.remaining,
                progress=pf.progress,
                total_cost=pf.total_cost,
                from_stock_units=pf.from_stock_units,
                bankable_surplus=pf.bankable_surplus,
                prints_in_progress=pf.prints_in_progress,
                prints_queued=pf.prints_queued,
                all_printed=pf.all_printed,
                lines=[
                    GroupedLineFigures(
                        line_id=figs.line_id,
                        product_id=figs.product_id,
                        need=figs.quantity,
                        usable_units=figs.units_printed,
                        from_stock_units=figs.from_stock_units,
                        mode=figs.mode,
                        covered_units=figs.covered_units,
                    )
                    for figs in (line_figures[line.id] for line in ctx.lines)
                ],
            )
        )
    return out


def units_delivered(figures: Iterable[GroupedOrderFigures], product_id: int) -> int:
    """How many units of ``product_id`` the given orders have printed, all statuses.

    ``usable_units`` is NOT capped at the line's ``need`` — a surplus is awarded
    to the first taker and stays on its line, so an order that printed 3 of an
    ordered 2 reports 3 here, exactly as the order page reports it. Capping only
    this side would make the product page and the order page disagree about the
    same prints, which is the one thing this helper exists to prevent.

    (The uncapped reading is also the one :class:`GroupedLineFigures` documents.
    This docstring used to claim the opposite — that ``need`` was "already
    inside" the number — which is what a reader would have believed while
    watching a product page under-report every overprinted order.)
    """
    # A parts line counts parts, not units of the product.
    return sum(
        line.usable_units
        for order in figures
        for line in order.lines
        if line.product_id == product_id and line.mode == "product"
    )


async def customer_figures(db: AsyncSession, customer_id: int) -> dict:
    rows = (
        await db.execute(select(Project.id, Project.status, Project.price).where(Project.customer_id == customer_id))
    ).all()
    out = {
        "projects": len(rows),
        "active": 0,
        "completed": 0,
        "cancelled": 0,
        "ordered": 0,
        "printed": 0,
        "covered_units": 0,
        "total_cost": 0.0,
        "total_price": 0.0,
    }
    live: set[int] = set()
    for project_id, status, price in rows:
        # A status this build has never heard of is counted under its own key
        # rather than dropped — the same rule the list endpoint follows.
        out[status] = out.get(status, 0) + 1
        # A cancelled order is not revenue, and «covered of ordered» must not be
        # dragged down by an order the customer no longer wants (spec
        # workshop-lists, rule 6). Status and price come off this one snapshot,
        # so an order cannot be counted under its status and then go unpriced.
        if status != "cancelled":
            live.add(project_id)
            out["total_price"] += float(price or 0)
    for order in await grouped_figures(db, project_ids=[project_id for project_id, _s, _p in rows]):
        # The cost counts EVERY order: the print was paid for either way.
        out["total_cost"] += order.total_cost
        if order.project_id in live:
            out["ordered"] += order.ordered
            out["printed"] += order.printed
            out["covered_units"] += order.covered_units
    out["total_cost"] = round(out["total_cost"], 2)
    out["total_price"] = round(out["total_price"], 2)
    return out


def empty_light_figures() -> CustomerListFigures:
    """A customer with no orders at all: zeros, never a missing key."""
    return CustomerListFigures(projects=0, active=0, completed=0, cancelled=0, total_price=0.0)


async def light_figures_by_customer(db: AsyncSession) -> dict[int, CustomerListFigures]:
    """Figures for the LIST endpoint, in one grouped query.

    ``customer_figures`` loads a full ``OrderContext`` per PROJECT — several
    queries plus every archive row — which is right for one customer and wrong
    once per row of a list. Everything the list actually shows is counts and a
    price sum, and one GROUP BY answers that for the whole table.

    The archive-derived keys (``ordered`` / ``printed`` / ``total_cost``) are
    deliberately ABSENT rather than zero: an absent key cannot be mistaken for a
    measured zero, and the detail endpoint is where the frontend asks for them.
    Unknown statuses are counted under their own key, as ``customer_figures``
    does, so a status added later shows up instead of vanishing.
    """
    rows = await db.execute(
        select(
            Project.customer_id,
            Project.status,
            func.count(Project.id),
            func.coalesce(func.sum(Project.price), 0.0),
        )
        .where(Project.customer_id.is_not(None))
        .group_by(Project.customer_id, Project.status)
    )
    out: dict[int, dict] = {}
    for customer_id, status, count, price_sum in rows:
        figures = out.get(customer_id)
        if figures is None:
            # Not ``setdefault``: its default is evaluated on EVERY row, so a
            # customer with six statuses built (and threw away) five models.
            figures = out[customer_id] = empty_light_figures().model_dump()
        figures["projects"] += count
        figures[status] = figures.get(status, 0) + count
        # A cancelled order is not revenue (spec workshop-lists, rule 6).
        if status != "cancelled":
            figures["total_price"] += float(price_sum or 0)
    for figures in out.values():
        figures["total_price"] = round(figures["total_price"], 2)
    return {customer_id: CustomerListFigures.model_validate(figures) for customer_id, figures in out.items()}


__all__ = [
    "IN_CHUNK",
    "GroupedLineFigures",
    "GroupedOrderFigures",
    "LineFigures",
    "OrderContext",
    "PartFigures",
    "ProcurementFigures",
    "ProjectFigures",
    "archive_material_set",
    "attribute",
    "batch_contexts",
    "customer_figures",
    "empty_light_figures",
    "light_figures_by_customer",
    "grouped_figures",
    "line_accepts_materials",
    "load_order_context",
    "procurement_figures",
    "project_figures",
    "units_delivered",
]
