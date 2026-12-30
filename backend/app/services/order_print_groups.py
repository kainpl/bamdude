"""What of an order can be printed as one project, and what is there already (spec drukarmy-prepare §1–§2, §5).

Read whole for the order's page: the «PrintArmy» block and the plan draw this one answer. The kit is the line's
(``line_composition``), what is still to be made is the plan's (``plan_engine.lacking``), the plates are the plan's
recipes; ``print_groups`` has the rules. A part's model is the file its DrukArmy take was made of, found by its
number, or else a file linked to the product that is called as the part is.

⚠️ A library file's name and number reach only who may see it: the rest learn that there is one, and whose.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.drukarmy import DrukArmyProductFile, DrukArmyTake
from backend.app.models.library import LibraryFile
from backend.app.models.library_file_version import LibraryFileVersion
from backend.app.models.product import ProductPart, product_files
from backend.app.models.project_line import ProjectLine
from backend.app.models.user import User
from backend.app.schemas.print_groups import (
    FileProblem,
    GroupState,
    LinePrintGroups,
    OrderPrintGroups,
    PrintGroup,
    PrintGroupFile,
    PrintGroupPart,
    PrintGroupPlate,
)
from backend.app.services import drukarmy_files, drukarmy_takes
from backend.app.services.assembly import job as assembly_job
from backend.app.services.configuration_views import groups_by_product
from backend.app.services.drukarmy_files import CopyState
from backend.app.services.entity_codes import code_for
from backend.app.services.order_metrics import (
    IN_CHUNK,
    OrderContext,
    PartFigures,
    archive_material_set,
    attribute,
    line_accepts_materials,
    load_order_context,
)
from backend.app.services.part_names import canonicalize, name_key
from backend.app.services.plan_engine import Candidate, counted_parts_by_line, lacking, queued_yield_by_line
from backend.app.services.preview_artifacts import disk
from backend.app.services.preview_protocol import STEP_PRINT_INPUT_BYTES
from backend.app.services.print_groups import Plate, Said, asks, differences, first_choice, params_of, share, worst
from backend.app.services.product_composition import part_called, plate_key_counts, recipes_for_products

MODEL_FORMATS = (*assembly_job.MESH_FORMATS, *assembly_job.CAD_FORMATS)
#: A project assembled here says since when its models are what they are (``assembly.job``).
MODELS_AT_KEY = "models_at"


@dataclass(frozen=True)
class Reader:
    """Who asks: which library files they may see, and whether all of them."""

    user_id: int | None
    sees: Callable[[LibraryFile], bool]
    sees_all: bool


@dataclass
class _Entry:
    """A part of a group: the files of it that belong there."""

    figures: PartFigures
    left: int
    said: Said
    files: list[PrintGroupFile] = field(default_factory=list)
    others: list[str] = field(default_factory=list)
    #: What the objects of these files are called; None – every object of the part.
    keys: set[str] | None = None
    #: The library files, for their versions.
    models: list[LibraryFile] = field(default_factory=list)


@dataclass
class _Order:
    """Everything read, before anything is decided."""

    ctx: OrderContext
    reader: Reader
    recipes: dict[int, list[Candidate]]
    take: DrukArmyTake | None
    taker: str | None
    theirs: list[tuple[DrukArmyProductFile, int]]
    copies: dict[int, dict[int, CopyState]]
    #: product → its linked models by the part they are called as.
    linked: dict[int, dict[int, list[LibraryFile]]]
    #: Since when a file is what it is, by its number; of the projects plates were sliced from as well.
    since: dict[int, datetime]
    cad: bool

    def problem(self, file: LibraryFile) -> FileProblem | None:
        if assembly_job.suffix(file.filename) not in assembly_job.CAD_FORMATS:
            return None
        if (file.file_size or 0) > STEP_PRINT_INPUT_BYTES:
            return "too_large"
        return None if self.cad else "no_step"

    def choice(self, files: Iterable[LibraryFile]) -> LibraryFile | None:
        """The one of these copies of a model this reader assembles."""
        seen = [file for file in files if self.reader.sees(file)]
        return first_choice([file for file in seen if self.problem(file) is None] or seen, self.reader.user_id)

    def of(self, file: LibraryFile, count: int, **more) -> PrintGroupFile:
        return PrintGroupFile(
            library_file_id=file.id,
            name=file.filename,
            count=count,
            size=file.file_size,
            problem=self.problem(file),
            **more,
        )


async def print_groups(db: AsyncSession, project_id: int, reader: Reader) -> OrderPrintGroups | None:
    """The groups of every line of the order; None – no such order."""
    ctx = await load_order_context(db, project_id)
    if ctx is None:
        return None
    figures = attribute(ctx)[0]
    order = await _read(db, ctx, reader)
    queued = await queued_yield_by_line(db, order.recipes, ctx.lines, counted_parts_by_line({project_id: figures}))
    options = await groups_by_product(db, ctx.products_by_id)
    return OrderPrintGroups(
        order_code=code_for("order", project_id),
        active=ctx.project.status == "active",
        lines=[
            _line(
                order,
                line,
                [pf for pf in figures[line.id].parts if pf.per > 0],
                queued.get(line.id, {}),
                _variant(ctx, line, options.get(line.product_id, ())),
            )
            for line in ctx.lines
        ],
    )


async def _read(db: AsyncSession, ctx: OrderContext, reader: Reader) -> _Order:
    products = list(ctx.products_by_id)
    recipes = await recipes_for_products(db, ctx.products_by_id.values())
    take = await drukarmy_takes.of_order(db, ctx.project.id)
    units = dict(take.files or ()) if take is not None else {}
    rows = {
        row.id: row for row in await db.scalars(select(DrukArmyProductFile).where(DrukArmyProductFile.id.in_(units)))
    }
    theirs = [(rows[file_id], count) for file_id, count in units.items() if file_id in rows]
    copies = await drukarmy_files.everybodys(db, list(rows))
    linked = await _linked_models(db, ctx, products)
    models = {file.id: file for parts in linked.values() for files in parts.values() for file in files}
    models |= {copy.file.id: copy.file for by in copies.values() for copy in by.values() if copy.file is not None}
    plates = {file.id: file for rows in recipes.values() for _plate, file, _recipe in rows}
    has_cad = any(assembly_job.suffix(file.filename) in assembly_job.CAD_FORMATS for file in models.values())
    return _Order(
        ctx=ctx,
        reader=reader,
        recipes=recipes,
        take=take,
        taker=await db.scalar(select(User.username).where(User.id == take.user_id)) if take is not None else None,
        theirs=theirs,
        copies=copies,
        linked=linked,
        since=await _since(db, models | plates, plates.values()),
        cad=has_cad and await disk(assembly_job.cad_installed),
    )


async def _linked_models(
    db: AsyncSession, ctx: OrderContext, product_ids: Sequence[int]
) -> dict[int, dict[int, list[LibraryFile]]]:
    out: dict[int, dict[int, list[LibraryFile]]] = {pid: defaultdict(list) for pid in product_ids}
    rows = await db.execute(
        select(product_files.c.product_id, LibraryFile)
        .join(LibraryFile, LibraryFile.id == product_files.c.library_file_id)
        .where(
            product_files.c.product_id.in_(product_ids),
            LibraryFile.deleted_at.is_(None),
            or_(*(func.lower(LibraryFile.filename).like(f"%.{ending}") for ending in MODEL_FORMATS)),
        )
        .order_by(LibraryFile.id)
    )
    for product_id, file in rows:
        part = part_called(ctx.parts_by_product[product_id], {_key(file.filename)})
        if part is not None:
            out[product_id][part.id].append(file)
    return out


def _key(name: str) -> str:
    """What an object made of the file is recognised by on a plate."""
    return name_key(canonicalize(name))


async def _since(
    db: AsyncSession, files: Mapping[int, LibraryFile], plates: Iterable[LibraryFile]
) -> dict[int, datetime]:
    """Since when each file is what it is now. A plate is as old as the project it was sliced from, and a project
    laid out again as the models of the first one."""
    sources = {file.id: source for file in plates if isinstance(source := _source_of(file), int)}
    ids = sorted({*files, *sources.values()})
    found: dict[int, datetime] = {}
    for start in range(0, len(ids), IN_CHUNK):
        rows = await db.execute(
            select(LibraryFile.id, LibraryFile.created_at, LibraryFile.file_metadata, LibraryFileVersion.created_at)
            .outerjoin(LibraryFileVersion, LibraryFileVersion.library_file_id == LibraryFile.id)
            .where(LibraryFile.id.in_(ids[start : start + IN_CHUNK]))
        )
        for file_id, created_at, meta, version_at in rows:
            found[file_id] = _models_at(meta) or version_at or created_at
    return {
        file_id: min(at, found.get(sources.get(file_id, file_id), at))
        for file_id, at in found.items()
        if file_id in files
    }


def _source_of(file: LibraryFile) -> int | None:
    return (file.file_metadata or {}).get("sliced_from_library_file_id")


def _models_at(meta: dict | None) -> datetime | None:
    try:
        return datetime.fromisoformat((meta or {})[MODELS_AT_KEY])
    except (KeyError, TypeError, ValueError):
        return None


def _variant(ctx: OrderContext, line: ProjectLine, groups: Sequence) -> str | None:
    if line.mode == "parts":
        return None
    config = ctx.config_by_line.get(line.id)
    chosen = {**ctx.defaults_by_product.get(line.product_id, {}), **(config.choices if config is not None else {})}
    names = [option.name for group in groups for option in group.options if option.id == chosen.get(group.id)]
    return ", ".join(names) or None


def _line(
    order: _Order, line: ProjectLine, kit: list[PartFigures], queued: Mapping[int, int], variant: str | None
) -> LinePrintGroups:
    parts = {part.id: part for part in order.ctx.parts_by_product.get(line.product_id, ())}
    asked: dict[tuple, list[_Entry]] = {}
    no_model: list[int] = []
    for figures in kit:
        entries = _entries(order, line, parts[figures.part_id], figures, lacking(figures, queued))
        if not entries:
            no_model.append(figures.part_id)
        for entry in entries:
            asked.setdefault(asks(entry.said, with_materials=line.material is None), []).append(entry)
    product = order.ctx.products_by_id[line.product_id]
    groups = [_group(order, line, number, key, entries) for number, (key, entries) in enumerate(asked.items(), start=1)]
    hidden = any(file.problem == "hidden" for group in groups for part in group.parts for file in part.files)
    mine = order.take is None or order.take.line_id != line.id or order.take.user_id == order.reader.user_id
    return LinePrintGroups(
        line_id=line.id,
        product_id=product.id,
        product_name=product.name,
        variant=variant,
        mode=line.mode,
        material=line.material,
        files_with=order.taker if hidden and not mine else None,
        groups=groups,
        no_model=no_model,
    )


def _entries(order: _Order, line: ProjectLine, part: ProductPart, figures: PartFigures, left: int) -> list[_Entry]:
    """The part with its files, once for every set of parameters they ask."""
    wanted = (left or figures.per) if line.mode == "parts" else figures.per
    theirs = [
        (row, count)
        for row, count in order.theirs
        if order.take.line_id == line.id
        and row.part_id == part.id
        and assembly_job.suffix(row.library_name) in MODEL_FORMATS
    ]
    linked = order.linked.get(line.product_id, {}).get(part.id, [])
    if theirs:
        entries = _of_the_take(order, theirs, part, figures, left, wanted)
        lost = all(file.problem == "not_loaded" for entry in entries for file in entry.files)
        if not lost or order.choice(linked) is None:
            return entries
    if not linked:
        return []
    entry = _Entry(figures, left, part.print_params)
    chosen = order.choice(linked)
    if chosen is None:
        entry.files.append(PrintGroupFile(count=wanted, problem="hidden"))
    else:
        entry.files.append(order.of(chosen, wanted))
        entry.models.append(chosen)
    return [entry]


def _of_the_take(
    order: _Order,
    theirs: list[tuple[DrukArmyProductFile, int]],
    part: ProductPart,
    figures: PartFigures,
    left: int,
    wanted: int,
) -> list[_Entry]:
    # Files of one part that ask different things are printed apart, each as it asks.
    apart = len({asks(row.params, with_materials=True) for row, _count in theirs}) > 1
    entries: dict[tuple, _Entry] = {}
    for (row, _count), count in zip(theirs, share(wanted, [count for _row, count in theirs]), strict=True):
        said = row.params if apart or part.print_params is None else part.print_params
        file, model = _their_file(order, row, count)
        if asks(row.params, with_materials=True) != asks(said, with_materials=True):
            file.asked = params_of([row.params])[0]
        key = asks(said, with_materials=True)
        entry = entries.setdefault(key, _Entry(figures, left, said, keys=set() if apart else None))
        if entry.keys is not None:
            entry.keys |= {_key(name) for name in (row.library_name, model and model.filename) if name}
        if count == 0:
            entry.others += [file.name] if file.name else []
            continue
        entry.files.append(file)
        if model is not None:
            entry.models.append(model)
    return [entry for entry in entries.values() if entry.files]


def _their_file(order: _Order, row: DrukArmyProductFile, count: int) -> tuple[PrintGroupFile, LibraryFile | None]:
    copies = order.copies.get(row.id, {})
    chosen = order.choice(copy.file for copy in copies.values() if copy.file is not None)
    if chosen is not None:
        newer = any(copy.newer for copy in copies.values() if copy.file is chosen)
        return order.of(chosen, count, drukarmy_file=row.id, newer=newer), chosen
    copy = copies.get(order.take.user_id)
    if copy is not None and copy.file is not None:
        return PrintGroupFile(drukarmy_file=row.id, count=count, problem="hidden"), None
    problem = "loading" if copy is not None and copy.state in ("waiting", "loading") else "not_loaded"
    knows = order.reader.sees_all or order.reader.user_id == order.take.user_id
    name = row.library_name if knows else None
    return PrintGroupFile(drukarmy_file=row.id, name=name, count=count, problem=problem), None


def _group(order: _Order, line: ProjectLine, number: int, key: tuple, entries: list[_Entry]) -> PrintGroup:
    params, infill_unread = params_of([entry.said for entry in entries])
    states: dict[int, GroupState] = {}
    refused: dict[int, set[str]] = defaultdict(set)
    plates: dict[tuple[int, bool], PrintGroupPlate] = {}
    order_of: dict[tuple[int, bool], tuple] = {}
    for plate, file, recipe in order.recipes.get(line.product_id, ()):
        keys = None
        counts: dict[int, int] = {}
        for entry in entries:
            if entry.keys is None:
                made = recipe.yield_by_part.get(entry.figures.part_id, 0)
            else:
                keys = keys if keys is not None else plate_key_counts(file.file_metadata, plate.plate_index)[0]
                made = sum(keys[name] for name in entry.keys)
            if made > 0:
                counts[entry.figures.part_id] = made
        if not counts:
            continue
        # What nobody sliced says its materials for the whole file – or says none, and then nothing refuses it.
        materials = recipe.materials or (set() if recipe.sliced else _materials_of(file))
        if not (line_accepts_materials(line, materials) or (not recipe.sliced and not materials)):
            for part_id in counts:
                refused[part_id] |= materials
            continue
        state: GroupState = "sliced" if recipe.sliced else "assembled"
        for part_id in counts:
            if states.get(part_id) != "sliced":
                states[part_id] = state
        at = order.since[file.id]
        said = differences(
            Plate(layer=_layer_of(file), materials=frozenset(materials), made_at=at),
            params,
            line.material,
            [order.since[m.id] for entry in entries if entry.figures.part_id in counts for m in entry.models],
        )
        found = plates.setdefault((file.id, recipe.sliced), _plate_of(order, file, state))
        order_of[file.id, recipe.sliced] = (recipe.sliced, at, file.id)
        found.counts = {pid: found.counts.get(pid, 0) + counts.get(pid, 0) for pid in {*found.counts, *counts}}
        found.layer = said.get("layer", found.layer)
        found.materials = sorted({*found.materials, *said.get("materials", ())})
        found.outdated = found.outdated or said.get("outdated", False)
    parts = [
        PrintGroupPart(
            part_id=entry.figures.part_id,
            name=entry.figures.name,
            per=entry.figures.per,
            left=entry.left,
            state=(state := states.get(entry.figures.part_id, "no_plate")),
            wrong_material=sorted(refused[entry.figures.part_id]) if state == "no_plate" else [],
            files=entry.files,
            others=entry.others,
        )
        for entry in entries
    ]
    return PrintGroup(
        key=sha256(repr(key).encode()).hexdigest()[:12],
        number=number,
        params=params,
        infill_unread=infill_unread,
        state=worst(part.state for part in parts),
        parts=parts,
        plates=[plates[at] for at in sorted(plates, key=order_of.__getitem__, reverse=True)],
    )


def _plate_of(order: _Order, file: LibraryFile, state) -> PrintGroupPlate:
    if not order.reader.sees(file):
        return PrintGroupPlate(hidden=True, state=state, counts={})
    return PrintGroupPlate(library_file_id=file.id, name=file.filename, state=state, counts={})


def _materials_of(file: LibraryFile) -> set[str]:
    said = (file.file_metadata or {}).get("filament_type")
    return archive_material_set(said) if isinstance(said, str) else set()


def _layer_of(file: LibraryFile) -> float | None:
    said = (file.file_metadata or {}).get("layer_height")
    return float(said) if isinstance(said, (int, float)) and not isinstance(said, bool) else None
