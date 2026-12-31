"""What of an order can be printed as one project, and what is there already (spec drukarmy-prepare §1–§2, §5).

Read whole for the order's page: the «PrintArmy» block and the plan draw this one answer. The kit is the line's
(``line_composition``), what is still to be made is the plan's (``plan_engine.lacking``), the plates are the plan's
recipes; ``print_groups`` has the rules. A part's model is the file its DrukArmy take was made of, found by its
number, or else a file linked to the product that is called as the part is.

A ready 3MF of DrukArmy's that somebody has read (``drukarmy_catalog.Ready``) makes its parts as a project assembled
here does: it is there, and waits to be sliced. It is one, however many people have loaded it.

⚠️ A library file's name and number reach only who may see it: the rest learn that there is one, and whose.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.drukarmy import DrukArmyProductFile, DrukArmyTake
from backend.app.models.library import LibraryFile
from backend.app.models.product import ProductPart, ProductPlate, product_files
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
from backend.app.services import drukarmy_catalog, drukarmy_files, drukarmy_takes
from backend.app.services.assembly import job as assembly_job
from backend.app.services.configuration_views import groups_by_product
from backend.app.services.drukarmy_files import CopyState
from backend.app.services.drukarmy_lists import version_key
from backend.app.services.entity_codes import code_for
from backend.app.services.model_age import models_since, replaced_at
from backend.app.services.order_metrics import (
    OrderContext,
    PartFigures,
    archive_material_set,
    attribute,
    line_accepts_materials,
    load_order_context,
)
from backend.app.services.part_names import canonicalize, name_key
from backend.app.services.part_print_params import typed
from backend.app.services.plan_engine import Candidate, counted_parts_by_line, lacking, queued_yield_by_line
from backend.app.services.preview_artifacts import disk
from backend.app.services.preview_protocol import STEP_PRINT_INPUT_BYTES
from backend.app.services.print_groups import Plate, Said, asks, differences, first_choice, params_of, share, worst
from backend.app.services.product_composition import (
    PlateRecipe,
    is_assembled,
    one_name,
    part_called,
    plate_key_counts,
    recipes_for_products,
)

MODEL_FORMATS = (*assembly_job.MESH_FORMATS, *assembly_job.CAD_FORMATS)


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


@dataclass(frozen=True)
class _Makes:
    """A file that makes parts: a sliced plate, one of a project assembled here, or a ready 3MF whole."""

    file: LibraryFile
    sliced: bool
    parts: Mapping[int, int]  # part → copies
    materials: set[str]
    #: Copies of the objects called so.
    called: Callable[[Collection[str]], int]
    #: Its materials are the project's settings only: another one is picked when it is sliced.
    any_material: bool = False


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
    #: product → what makes its parts.
    makes: dict[int, list[_Makes]]
    #: The ready 3MFs among those files.
    ready: set[int]
    #: Plate's file → since when the models in it are what they are. One deleted during the read is not here.
    since: dict[int, datetime]
    #: Model, or ready 3MF → when it got the version it has now, of those that had another.
    replaced: dict[int, datetime]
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
    sets = await drukarmy_catalog.ready_of(db, products)
    copies = await drukarmy_files.everybodys(db, [*{*rows, *(one.row.id for by in sets.values() for one in by)}])
    versions = {int(number): said["at"] for number, said in (take.contents or {}).items()} if take is not None else {}
    ready = {
        product_id: [
            makes
            for one in by
            if (makes := _of_ready(one, copies[one.row.id], versions.get(one.row.id), recipes[product_id], reader))
        ]
        for product_id, by in sets.items()
    }
    linked = await _linked_models(db, ctx, products)
    models = {file.id: file for parts in linked.values() for files in parts.values() for file in files}
    models |= {copy.file.id: copy.file for by in copies.values() for copy in by.values() if copy.file is not None}
    plates = {file.id: file for rows in recipes.values() for _plate, file, _recipe in rows}
    ready_files = {makes.file.id for by in ready.values() for makes in by}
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
        # What is sliced of a project the slicer saved joins no product by itself: here nothing waits for that.
        makes={
            product_id: [
                *(
                    _of_plate(plate, file, recipe)
                    for plate, file, recipe in recipes[product_id]
                    if recipe.sliced or is_assembled(file.file_metadata)
                ),
                *ready.get(product_id, ()),
            ]
            for product_id in products
        },
        ready=ready_files,
        since=await _since(db, plates),
        replaced=await replaced_at(db, {*models, *ready_files}),
        cad=has_cad and await disk(assembly_job.cad_installed),
    )


def _of_plate(plate: ProductPlate, file: LibraryFile, recipe: PlateRecipe) -> _Makes:
    def called(names: Collection[str]) -> int:
        counts = plate_key_counts(file.file_metadata, plate.plate_index)[0]
        return sum(counts[name] for name in names)

    # What nobody sliced says its materials for the whole file – or says none, and then nothing refuses it.
    materials = recipe.materials or (set() if recipe.sliced else _materials_of(file))
    return _Makes(file, recipe.sliced, recipe.yield_by_part, materials, called, not recipe.sliced and not materials)


def _of_ready(
    ready: drukarmy_catalog.Ready,
    copies: Mapping[int | None, CopyState],
    version: str | None,
    recipes: Iterable[Candidate],
    reader: Reader,
) -> _Makes | None:
    """A ready 3MF as the copy of it that is in the product makes it. Of several people's it is one of ``version``,
    the order's own, else the newest. Its plates are read by what stands on them, never by their names, which say of
    ten clips one. None – nobody has it here as DrukArmy sent it, or it is sliced already."""
    sliced: dict[int, bool] = {}
    for _plate, file, recipe in recipes:
        sliced[file.id] = sliced.get(file.id, False) or recipe.sliced
    here: dict[str, list[LibraryFile]] = defaultdict(list)
    for copy in copies.values():
        if copy.file is None or copy.updated_at is None or sliced.get(copy.file.id, True):
            continue
        if ready.makes(at := version_key(copy.updated_at)):
            here[at].append(copy.file)
    if not here:
        return None
    at = version if version in here else max(here)
    makes = ready.makes(at)
    parts: dict[int, int] = defaultdict(int)
    for key, count in makes.items():
        if (part_id := ready.parts.get(key)) is not None:
            parts[part_id] += count
    seen = [file for file in here[at] if reader.sees(file)]
    file = first_choice(seen or here[at], reader.user_id)
    return _Makes(
        file,
        False,
        parts,
        _materials_of(file),
        lambda names: sum(count for key, count in makes.items() if one_name({key}, names)),
        any_material=True,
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


async def _since(db: AsyncSession, plates: Mapping[int, LibraryFile]) -> dict[int, datetime]:
    """Since when each file is what it is now; a plate is as old as the project it was sliced from."""
    sources = {file.id: source for file in plates.values() if isinstance(source := _source_of(file), int)}
    found = await models_since(db, {*plates, *sources.values()})
    return {
        file_id: min(at, found.get(sources.get(file_id, file_id), at))
        for file_id, at in found.items()
        if file_id in plates
    }


def _source_of(file: LibraryFile) -> int | None:
    return (file.file_metadata or {}).get("sliced_from_library_file_id")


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
        # Of what stands only in a ready 3MF there is nothing to assemble a project of, and nothing is missing.
        made = any(makes.parts.get(part.id) for makes in order.makes[line.product_id] if makes.file.id in order.ready)
        return [_Entry(figures, left, part.print_params)] if made else []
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
    # Files of one part that ask different things are printed apart, each as it asks, until a person says
    # how the part is printed.
    apart = not typed(part.print_params) and len({asks(row.params, with_materials=True) for row, _ in theirs}) > 1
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
    for makes in order.makes[line.product_id]:
        file, materials = makes.file, makes.materials
        at = order.since.get(file.id)
        if at is None:
            continue
        counts: dict[int, int] = {}
        for entry in entries:
            part_id = entry.figures.part_id
            made = makes.parts.get(part_id, 0) if entry.keys is None else makes.called(entry.keys)
            if made > 0:
                counts[part_id] = made
        if not counts:
            continue
        accepted = line_accepts_materials(line, materials)
        if not (accepted or makes.any_material):
            for part_id in counts:
                refused[part_id] |= materials
            continue
        state: GroupState = "sliced" if makes.sliced else "assembled"
        for part_id in counts:
            if states.get(part_id) != "sliced":
                states[part_id] = state
        # A ready 3MF is DrukArmy's own: it is of no model here, and what is sliced of it is of that file.
        if file.id in order.ready:
            made_of = []
        elif (source := _source_of(file)) in order.ready:
            made_of = [source]
        else:
            made_of = [model.id for entry in entries if entry.figures.part_id in counts for model in entry.models]
        said = differences(
            Plate(layer=_layer_of(file), materials=frozenset(materials), made_at=at),
            params,
            line.material,
            [order.replaced[model_id] for model_id in made_of if model_id in order.replaced],
        )
        if materials and not accepted:
            said["materials"] = sorted(materials)
        found = plates.setdefault((file.id, makes.sliced), _plate_of(order, file, state))
        order_of[file.id, makes.sliced] = (makes.sliced, at, file.id)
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
