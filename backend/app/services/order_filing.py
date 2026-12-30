"""Filing a print under the order that needs it (spec pass 7, Decisions 1/2/4).

A print started anywhere other than the order page's plan block used to reach
the queue with an order id at best and never a LINE, and the plan block counts
only what is filed under a line — so "still needed: 5" stayed at 5 after four of
them had been queued (order 6, file W02453, 2026-09-04; repaired by hand in the
DB). Completed prints were already attributed implicitly, archive → plate →
product → line, so the asymmetry was on the queued side alone.

Three answers live here, and they are the same rule asked three ways:

* :func:`accepting_lines` — pure. Which lines of a set the plate COULD land on.
* :func:`line_for_plate` — pure. That set when it holds exactly one line, so a
  writer may stamp it with nobody watching; ``None`` for every other size.
* :func:`resolve_line_id` — what the three queue writers stamp on a row when the
  caller named an order and no line. :class:`LineFiler` is the same answer with
  its three reads hoisted, for the writer that asks it once per plate of a
  request.
* :func:`order_candidates` — what the dialogs offer, ranked, each candidate
  carrying how many prints of this plate its line still needs.

And one check every door that makes a NEW link of work to an order asks
(WS-13 E13 O21): :func:`resolve_link` — the order exists, the line belongs to it,
a line alone names its order, and the order is open. Rights are not asked here:
they are the route's (``_workshop_rights``), so a tick, a promotion or a scheduled
rebalance that carries an existing link is never re-checked (O11).

⚠️ **Nothing here asks about a printer.** Choosing the order a print belongs to
is a question about parts, exactly as planning is; routing is not dispatching.

⚠️ **This never overrides a line the caller named.** An explicit
``project_line_id`` is the operator's own answer and outranks anything derived
here — the writers call :func:`resolve_line_id` only where the line is absent.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.models.library import LibraryFile
from backend.app.models.product import Product, ProductPart, ProductPlate
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine
from backend.app.schemas.project import PROJECT_PRIORITIES, LineConfigurationOut
from backend.app.services.configuration_views import configuration_out, groups_by_product
from backend.app.services.line_composition import (
    Composition,
    LineConfig,
    composition,
    compositions_for_lines,
    default_options,
    load_line_configs,
)
from backend.app.services.order_metrics import line_accepts_materials
from backend.app.services.product_composition import (
    PlateRecipe,
    part_index,
    plate_key_counts,
    plate_materials,
    recipe_for,
)

#: An order in one of these takes no more work; every other status is open. The
#: two words are spelled here rather than derived from
#: ``schemas/project.PROJECT_STATUSES`` — that tuple is the VOCABULARY, and
#: "closed" is a judgement about each word in it that a fourth status would have
#: to be asked afresh. Keep the two in step by hand when the vocabulary grows.
CLOSED_STATUSES = ("completed", "cancelled")

#: A new link to a closed order — the machine code the dialogs react to (WS-13 E13 O21).
ORDER_CLOSED = {"error": "order_closed", "message": "This order is closed – nothing new is filed under it"}
#: New work under an order without the Workshop's filing right (``Fф``, WS-13 E13 O10).
FILING_FORBIDDEN = {
    "error": "filing_forbidden",
    "message": "Filing work under an order needs orders:update or orders:file_prints",
}
#: A print in the trash filed under an order (WS-13 E13 V08): it covers no order — the order's
#: figures and prints read live archives only — so filing it would only take its parts off the
#: free shelf. A restore comes first; nothing is restored behind the operator's back.
PRINT_IN_TRASH = {
    "error": "print_in_trash",
    "message": "This print is in the trash – restore it before filing it under an order",
}

#: A print every good piece of which an order, or a line of it, received or gave to free stock
#: before it was deleted (spec drukarmy-shipping, §6): they are finished goods, on the free shelf
#: or with a customer, and the print has nothing left for another order.
PRINT_USED = {
    "error": "print_used",
    "message": "Every part of this print is counted already: an order, or a line of it, that is gone now "
    "received them or gave them to free stock",
}


@dataclass
class OrderCandidate:
    """One (order, line) pair this plate could be filed under.

    ``outstanding_prints`` is how many prints of THIS plate the line still needs
    after everything already finished, running or queued — the plan engine's own
    ``outstanding_before``, read per plate. ``0`` means the line is satisfied; it
    is still offered, because printing ahead is legitimate, and it is simply
    ranked below the lines that need something.

    ⚠️ **The shared thing is the outstanding number, not a row.** The plan block
    shows the plates its greedy pick chose, so a plate the block never picked is
    offered here with a number the block displays nowhere — that is not a
    disagreement, it is a plate the block had no reason to name.

    ``priority`` is the RANK of ``Project.priority`` in ``PROJECT_PRIORITIES``
    (higher is more urgent), not the stored word — the wire wants something
    sortable and the word is already on the order elsewhere.

    ``line_material`` is the LINE's own material, and it is on the wire because
    an order may contribute SEVERAL candidates: when two lines both accept the
    plate the dialog offers both, and the material is the only thing that tells
    them apart on screen. ``None`` is an ordinary value — a line with no
    material takes every plate.

    ``line_mode`` and ``line_configuration`` are what tells two lines apart when
    the material cannot (WS-13 E13 H01): lines of one product in one material
    that differ by their kit — the shape an order line answers with, names only;
    the dialog composes the caption in the reader's language.
    """

    project_id: int
    project_name: str
    project_line_id: int
    product_id: int
    product_name: str
    outstanding_prints: int
    priority: int
    deadline: datetime | None
    created_at: datetime
    line_material: str | None = None
    line_mode: str = "product"
    line_configuration: LineConfigurationOut = field(default_factory=LineConfigurationOut)


def accepting_lines(lines: list[ProjectLine], product_id: int, materials: set[str]) -> list[ProjectLine]:
    """Every line of ``lines`` this plate could land on, in ``(sort_order, id)`` order.

    The lines of the order that carry ``product_id``, filtered by the material
    rule (:func:`order_metrics.line_accepts_materials` — the same rule
    attribution applies to a finished archive). This is the whole answer;
    :func:`line_for_plate` is this answer narrowed to the case where it is
    unambiguous, and the candidates endpoint offers the list as it stands.

    ⚠️ A plate with no materials at all (unsliced, or metadata without
    filaments) matches no CONSTRAINED line — "we do not know what this prints
    in" is not "it prints in anything". Same reading an archive with no
    ``filament_type`` gets.
    """
    return sorted(
        (line for line in lines if line.product_id == product_id and line_accepts_materials(line, materials)),
        key=lambda line: (line.sort_order, line.id),
    )


def line_for_plate(lines: list[ProjectLine], product_id: int, materials: set[str]) -> ProjectLine | None:
    """The one line of ``lines`` this plate lands on, or ``None``.

    :func:`accepting_lines`, resolved only when EXACTLY ONE line accepts.

    ⚠️ **Several survivors is never "take the first".** Two lines the plate
    cannot tell apart are two lines, and guessing between them files somebody's
    print against work nobody ordered — that is the whole reason this returns an
    optional rather than a best effort. It once made an exception for "the
    materials ruled at least one line out", which read as the plate speaking to
    this half of the order; it does not. A third, unrelated PLA line does not
    make two PETG lines distinguishable, and the exception turned exactly that
    into a silent pick (spec pass 7, Decision 4a — amended after the final
    review). What the dialog does with two accepting lines is offer BOTH
    (:func:`order_candidates`) and let the operator answer; what this answers is
    only what a writer may stamp with nobody watching.
    """
    accepting = accepting_lines(lines, product_id, materials)
    return accepting[0] if len(accepting) == 1 else None


def lines_counting_plate(
    lines: list[ProjectLine],
    parts_by_product: Mapping[int, Iterable[ProductPart]],
    plate_keys: Iterable[str],
    compositions: Mapping[int, Composition] | None = None,
) -> list[ProjectLine]:
    """The lines whose product COUNTS at least one part of this plate (spec
    2026-09-06, Decision 7) — or every line, when none does.

    Two ``adhoc_plate`` products of one file both hold every plate of it in
    ``product_plates``, so a print of plate 1 sees two candidate lines and, by
    the "several survivors is never a pick" rule, files under nothing. The
    product that measures plate 1's parts is the one the print is for; the
    other zeroes them. A catalogue plate whose parts are all zero narrows to
    nothing, and then today's answer stands.
    """
    keys = set(plate_keys)
    if not keys:
        return list(lines)

    def counts(line: ProjectLine) -> bool:
        # The LINE's composition (spec workshop-product-variants, rule 9): two
        # lines of one product with different options count different parts.
        # A caller without compositions gets the product's unconfigured kit.
        comp = (compositions or {}).get(line.id)
        if comp is None:
            comp = composition(list(parts_by_product.get(line.product_id, [])), "product", set(), {})
        idx = part_index([part for part, _per in comp])
        return any(key in idx for key in keys)

    narrowed = [line for line in lines if counts(line)]
    return narrowed or list(lines)


def _prints_for_plate(recipe: PlateRecipe, outstanding: dict[int, int]) -> int:
    """How many prints of this plate the line still needs.

    ``outstanding`` is a ``LinePlan.outstanding_before`` — per COUNTED part,
    already net of what is finished, running and queued, and carrying only
    non-zero entries. The plate covers a part ``ceil(outstanding / yield)``
    times over, and the line needs the worst of those: a plate yielding one
    shade and two arms against 4 shades / 8 arms is four prints, not twelve.

    A part the plate does not yield contributes nothing — this number is about
    THIS plate, and what it cannot make is another row's business (the plan
    calls it ``unsatisfiable``). A part the line does not count is absent from
    ``outstanding`` for the same reason ``line_yield`` drops it.

    ⚠️ What this shares with the plan block is the OUTSTANDING NUMBER, per
    plate — not a row of the block. The block lists the plates its greedy pick
    chose; asked about a plate it did not pick, this still answers, and the block
    shows nothing to compare that answer with.
    """
    per_part = [
        math.ceil(n / recipe.yield_by_part[pid]) for pid, n in outstanding.items() if recipe.yield_by_part.get(pid)
    ]
    return max(per_part, default=0)


def priority_rank(priority: str | None) -> int:
    """``PROJECT_PRIORITIES`` index — higher is more urgent.

    A word outside the vocabulary cannot claim precedence over one inside it, so
    it ranks with the lowest known priority rather than being mapped onto
    "normal", which would promote a typo above ``low``.
    """
    try:
        return PROJECT_PRIORITIES.index(priority or "")
    except ValueError:
        return 0


def _plates_by_product(plates: list[ProductPlate], plate_index: int) -> dict[int, ProductPlate]:
    """Per product, the plate this print lands on: the exact index, else the
    product's whole-file (``plate_index = 0``) plate, which claims every plate
    of its file. The same two-step attribution uses on an archive — and the
    reason a single-plate 3MF (one 0-row from the sync) ever meets a print
    carrying the slicer's index, 1."""
    whole_file = {plate.product_id: plate for plate in plates if plate.plate_index == 0}
    exact = {plate.product_id: plate for plate in plates if plate.plate_index == plate_index}
    return {**whole_file, **exact}


async def _plate_recipes_for_file(
    db: AsyncSession, file: LibraryFile, plate_index: int
) -> tuple[dict[int, PlateRecipe], dict[int, Product]]:
    """``product_id → recipe`` and ``product_id → product`` for every product
    holding this plate. One SELECT for the plates, one for the products; the
    file itself is already in hand, so the recipes are built without re-reading
    it (which is what ``recipes_for_products`` would do, for every OTHER plate
    of those products as well)."""
    plates = (await db.execute(select(ProductPlate).where(ProductPlate.library_file_id == file.id))).scalars().all()
    by_product = _plates_by_product(list(plates), plate_index)
    if not by_product:
        return {}, {}
    products = (
        (await db.execute(select(Product).options(selectinload(Product.parts)).where(Product.id.in_(by_product))))
        .scalars()
        .all()
    )
    recipes = {
        product.id: recipe_for(by_product[product.id], file.file_metadata, file.file_type, list(product.parts or []))
        for product in products
    }
    return recipes, {product.id: product for product in products}


async def order_candidates(db: AsyncSession, file: LibraryFile, plate_index: int) -> list[OrderCandidate]:
    """The active orders this plate could be filed under, best first.

    An order qualifies when it has a line whose PRODUCT holds this plate and
    whose material accepts it — :func:`accepting_lines`, per (order, product).
    **Every accepting line is its own candidate**, so an order with two lines it
    cannot tell apart contributes two entries rather than none: the writers
    refuse to GUESS between them (:func:`line_for_plate`), which is not a reason
    to hide from the operator the two answers they are free to give. What
    disambiguates them rides on the candidate — ``line_material``, and the
    product name where two lines are for two different products.

    ⚠️ ``file`` is passed in, already loaded, because the route that answers this
    has just read it to decide whether the caller may see it at all. Re-reading
    it here would be a second SELECT for a row in hand.

    Ranking, in order: lines that still need the plate first, then order
    priority (higher first), then deadline (earlier first, none last), then the
    older order, then the line's own ``(sort_order, id)`` — so an order's several
    candidates arrive in the order the operator sees its lines in.
    **The amount still needed does not rank** — sorting by it would starve either
    the big order or the nearly-finished one, depending on which way round it
    went.

    ⚠️ ``outstanding_prints`` comes from the PLAN — the plan block's own
    machinery, asked once for ALL candidate orders in one batch
    (``plan_for_orders``). Deriving the number here from the figures instead
    would be a second implementation of "outstanding", and what this endpoint
    owes the operator is the SAME outstanding number the block works from, asked
    about this plate. Asked about a plate the block's greedy pick never chose it
    still answers, and the block names no row to compare it with.

    ⚠️ Archived customers are not filtered because there is no such thing:
    ``customers`` has no archived flag, and ``projects.archived`` was retired by
    m158. Status is the whole of "is this order still open".
    """
    # Imported here, not at module scope: ``plan_engine`` imports
    # :func:`line_for_plate` from this module for its own implicit branch, and a
    # module-level import in both directions is a cycle. The engine is the lower
    # layer of the two, so this is the edge that gives.
    from backend.app.services.plan_engine import plan_for_orders

    index = plate_index or 0
    recipes, products = await _plate_recipes_for_file(db, file, index)
    if not recipes:
        return []
    materials = plate_materials(file.file_metadata, index)

    projects = (
        (
            await db.execute(
                select(Project)
                .options(selectinload(Project.lines))
                .where(
                    Project.status.notin_(CLOSED_STATUSES),
                    Project.id.in_(select(ProjectLine.project_id).where(ProjectLine.product_id.in_(recipes))),
                )
            )
        )
        .scalars()
        .all()
    )

    # (project, line, product id), before any plan is asked for: the plans cost
    # one batch for the whole set, and an order with nothing to file under must
    # not be in it.
    matched: list[tuple[Project, ProjectLine, int]] = []
    for project in projects:
        lines = sorted(project.lines, key=lambda line: (line.sort_order, line.id))
        # No de-duplication by line: ``accepting_lines`` filters on
        # ``line.product_id == product_id``, so a line belongs to exactly one
        # product and cannot come back twice across the ``recipes`` loop. A
        # ``seen`` set here read as a real risk being handled and was never
        # anything but dead weight.
        for product_id in recipes:
            matched.extend((project, line, product_id) for line in accepting_lines(lines, product_id, materials))
    if not matched:
        return []

    # Decision 7, the same narrowing the writers apply: a line whose product
    # zeroes every part of this plate is not offered, unless no line counts it.
    keys = plate_key_counts(file.file_metadata, index)[0].keys()
    candidate_lines = [line for _project, line, _pid in matched]
    parts_of = {pid: list(p.parts or []) for pid, p in products.items()}
    kept = {
        line.id
        for line in lines_counting_plate(
            candidate_lines, parts_of, keys, await compositions_for_lines(db, candidate_lines, parts_of)
        )
    }
    matched = [m for m in matched if m[1].id in kept]

    # What tells two lines of one product apart when the material cannot: each
    # line's configuration, named as an order line names it — three statements.
    matched_lines = [line for _project, line, _pid in matched]
    line_configs = await load_line_configs(db, [line.id for line in matched_lines])
    matched_products = {pid for _project, _line, pid in matched}
    variant_groups = await groups_by_product(db, matched_products)
    standards = await default_options(db, matched_products)
    configurations = {
        line.id: configuration_out(
            variant_groups.get(pid, []),
            parts_of.get(pid, []),
            line_configs.get(line.id, LineConfig()),
            standards.get(pid, {}),
            line.mode,
        )
        for _project, line, pid in matched
    }

    plans = await plan_for_orders(db, sorted({project.id for project, _line, _pid in matched}))
    outstanding_by_line: dict[int, dict[int, int]] = {
        lp.line_id: lp.outstanding_before for plan in plans.values() for lp in plan.lines
    }

    out = [
        OrderCandidate(
            project_id=project.id,
            project_name=project.name,
            project_line_id=line.id,
            product_id=product_id,
            product_name=products[product_id].name,
            outstanding_prints=_prints_for_plate(recipes[product_id], outstanding_by_line.get(line.id) or {}),
            priority=priority_rank(project.priority),
            deadline=project.due_date,
            created_at=project.created_at,
            line_material=line.material,
            line_mode=line.mode,
            line_configuration=configurations[line.id],
        )
        for project, line, product_id in matched
    ]
    line_order = {line.id: (line.sort_order, line.id) for _project, line, _pid in matched}

    out.sort(
        key=lambda c: (
            c.outstanding_prints == 0,  # needy first; satisfied lines follow in the same secondary order
            -c.priority,
            (c.deadline is None, c.deadline or datetime.min),
            c.created_at,
            c.project_id,
            line_order[c.project_line_id],
        )
    )
    return out


@dataclass(frozen=True)
class LineFiler:
    """One order's filing question, with everything it reads already loaded.

    The three rows :func:`resolve_line_id` needs — the order's lines, the library
    file, that file's product plates — depend on the ORDER and the FILE, never on
    the plate index. A writer that files one plate can happily load them per
    call; ``auto_queue_add`` fans out over the plates of a single request and
    would then repeat all three SELECTs per plate, so it builds this once and
    asks :meth:`for_plate` per plate instead.

    ⚠️ Frozen and read-only on purpose: it is a snapshot taken before a writer
    starts committing, and a commit may expire the instances it holds. Nothing
    here re-reads the session.
    """

    lines: list[ProjectLine]
    file: LibraryFile | None
    plates: list[ProductPlate]
    parts_by_product: dict[int, list[ProductPart]]
    compositions: dict[int, Composition] = field(default_factory=dict)

    def for_plate(self, plate_index: int | None) -> int | None:
        """The unambiguous line for this plate index, or ``None``.

        ⚠️ ``plate_index`` is the SLICER's plate index as the queue tables store
        it (``plate_id``), where ``0``/``None`` means the whole file — NOT a
        ``ProductPlate.id``.

        ⚠️ Ambiguity is not only "two lines of one product": two PRODUCTS of this
        order each resolving a line of their own is equally unanswerable, and
        both end here as ``None``.
        """
        if self.file is None or not self.lines:
            return None
        index = plate_index or 0
        materials = plate_materials(self.file.file_metadata, index)
        ordered = sorted(self.lines, key=lambda line: (line.sort_order, line.id))
        resolved: dict[int, ProjectLine] = {}
        for product_id in _plates_by_product(self.plates, index):
            line = line_for_plate(ordered, product_id, materials)
            if line is not None:
                resolved[line.id] = line
        if len(resolved) > 1:
            # Two PRODUCTS each resolved a line. Before guessing nothing, ask
            # which of them counts this plate's parts (Decision 7).
            keys = plate_key_counts(self.file.file_metadata, index)[0].keys()
            resolved = {
                line.id: line
                for line in lines_counting_plate(
                    list(resolved.values()), self.parts_by_product, keys, self.compositions
                )
            }
        return next(iter(resolved)) if len(resolved) == 1 else None


async def line_filer(
    db: AsyncSession, *, project_id: int, library_file_id: int | None, file: LibraryFile | None = None
) -> LineFiler:
    """Load what filing this file under this order needs, once.

    Every "nothing to file against" case — no file named, an order with no lines,
    a file that is gone — comes back as an EMPTY filer rather than an exception,
    so a caller in a per-plate loop has one shape to handle and
    :meth:`LineFiler.for_plate` answers ``None`` for all of them.

    ``file`` is the row for ``library_file_id`` when the caller already holds it
    — every writer validates the source before it files anything, so the SELECT
    below is usually a second read of a row in hand. It is used only when its id
    matches; a mismatch re-reads rather than filing against the wrong file.
    """
    if library_file_id is None:
        return LineFiler(lines=[], file=None, plates=[], parts_by_product={})
    lines = list((await db.execute(select(ProjectLine).where(ProjectLine.project_id == project_id))).scalars().all())
    if not lines:
        return LineFiler(lines=[], file=None, plates=[], parts_by_product={})
    if file is None or file.id != library_file_id:
        file = (await db.execute(select(LibraryFile).where(LibraryFile.id == library_file_id))).scalar_one_or_none()
    if file is None:
        return LineFiler(lines=lines, file=None, plates=[], parts_by_product={})
    plates = list(
        (
            await db.execute(
                select(ProductPlate).where(
                    ProductPlate.library_file_id == library_file_id,
                    ProductPlate.product_id.in_({line.product_id for line in lines}),
                )
            )
        )
        .scalars()
        .all()
    )
    parts_by_product: dict[int, list[ProductPart]] = {}
    for part in (
        await db.execute(select(ProductPart).where(ProductPart.product_id.in_({line.product_id for line in lines})))
    ).scalars():
        parts_by_product.setdefault(part.product_id, []).append(part)
    return LineFiler(
        lines=lines,
        file=file,
        plates=plates,
        parts_by_product=parts_by_product,
        compositions=await compositions_for_lines(db, lines, parts_by_product),
    )


async def resolve_link(
    db: AsyncSession, project_id: int | None, project_line_id: int | None
) -> tuple[int | None, int | None]:
    """``(order, line)`` a NEW link of work names — checked, or refused (WS-13 E13 O21).

    The order named must exist (404); a line named must be a line of it (404), and a
    line named alone names its order. The order must be open: nothing new is filed
    under a completed or cancelled order (409 ``order_closed``). Taking work OUT of a
    closed order is not a new link and is not asked here — that is C1's
    (``order_fulfilment.ensure_prints_can_leave``). ``(None, None)`` when nothing is named.
    """
    project = None
    if project_id is not None:
        project = await db.get(Project, project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="Project not found")
    if project_line_id is not None:
        line = await db.get(ProjectLine, project_line_id)
        if line is None or (project_id is not None and line.project_id != project_id):
            raise HTTPException(status_code=404, detail="Order line not found in this project")
        project_id = line.project_id
        project = project or await db.get(Project, project_id)
    if project is None:
        return None, None
    if project.status in CLOSED_STATUSES:
        raise HTTPException(status_code=409, detail=ORDER_CLOSED)
    return project_id, project_line_id


async def resolve_line_id(
    db: AsyncSession,
    *,
    project_id: int,
    library_file_id: int | None,
    plate_index: int | None,
    file: LibraryFile | None = None,
) -> int | None:
    """The unambiguous line of ``project_id`` for this plate, or ``None``.

    What the queue writers call when the caller named an order and no line, for
    ONE plate. ``None`` is an ordinary answer, not a failure: the row is written
    with ``project_line_id = NULL`` and the plan's implicit branch will make the
    same decision about it on every read.

    A caller filing several plates of the same file under the same order wants
    :func:`line_filer` instead — this is that, with the load per call. ``file``
    is passed straight through: see :func:`line_filer`.
    """
    filer = await line_filer(db, project_id=project_id, library_file_id=library_file_id, file=file)
    return filer.for_plate(plate_index)


__all__ = [
    "CLOSED_STATUSES",
    "FILING_FORBIDDEN",
    "LineFiler",
    "ORDER_CLOSED",
    "OrderCandidate",
    "accepting_lines",
    "line_filer",
    "line_for_plate",
    "lines_counting_plate",
    "order_candidates",
    "resolve_line_id",
    "resolve_link",
]
