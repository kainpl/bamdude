"""Two products become one: reads both, says beforehand what changes, and does it.

Spec workshop-product-merge. *The first* stays, *the second* goes. What becomes of what is worked out by
``product_merge_plan``, which knows no database; here both products are read for it (:func:`sides`), its
answer is told in names (:func:`preview`), and a merge is the calls of each table's own writer – this module
writes no row by itself.

A preview is a promise about what a person saw: its ``revision`` covers the answers and everything of both
products the plan is made of – with the choices and the saved kits of their lines and positions – and not
what moves by itself while people work: ordered quantities, balances, reservations, prints.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Iterable, Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from html import escape
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.core.permissions import Permission
from backend.app.i18n.api_errors import refusal_language, translate_sentence
from backend.app.models.drukarmy import DrukArmyProduct, DrukArmyProductFile, DrukArmyTake, DrukArmyVariant
from backend.app.models.finished_stock import StockItem
from backend.app.models.library import LibraryFile
from backend.app.models.order_working_plan import OrderWorkingPlan
from backend.app.models.part_stock import ProductPartStockMovement
from backend.app.models.product import Product, ProductOrigin, ProductPart, ProductPlate
from backend.app.models.product_variant import ProductVariantGroup
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine
from backend.app.models.user import User
from backend.app.schemas.product_merge import (
    MergeAnswers,
    MergeCardOut,
    MergeChoiceOut,
    MergeDifferenceOut,
    MergeFilesOut,
    MergeGroupOut,
    MergeOptionOut,
    MergeOrderAskOut,
    MergeOrderOut,
    MergePairOut,
    MergePartOut,
    MergePartStockOut,
    MergePreview,
    MergeProblemOut,
    MergeProductOut,
    MergeRefusalOut,
    MergeSkuOut,
    MergeStockOut,
    MergeTakenOut,
    MergeWhereOut,
)
from backend.app.services import (
    drukarmy_catalog,
    drukarmy_sync,
    drukarmy_takes,
    finished_stock,
    line_config,
    order_journal,
    order_procurement,
    order_recount,
    order_working_plan,
    part_images,
    part_stock,
    print_pieces,
    product_delete,
    product_skus,
    product_sync,
    product_variants,
    stock_issues,
    stock_write_offs,
)
from backend.app.services.drukarmy_catalog import trait_names
from backend.app.services.entity_codes import code_for
from backend.app.services.line_composition import LineConfig, load_item_configs, load_line_configs
from backend.app.services.product_composition import (
    merge_parts,
    part_index,
    plate_key_counts,
    recipe_for,
    sliced_part_ids,
)
from backend.app.services.product_files import (
    carry_attachments,
    effective_cover,
    forget_attachments,
    missing_files,
    next_sort_order,
    sorted_attachments,
)
from backend.app.services.product_gate import ProductBusy, lock_product_merge, product_gate
from backend.app.services.product_merge_plan import (
    CodeView,
    GroupView,
    MergeMap,
    MergePlan,
    PartView,
    Refusal,
    Side,
    plan,
)

if TYPE_CHECKING:
    from backend.app.api.routes._workshop_rights import WorkshopView

logger = logging.getLogger(__name__)

#: Why two products cannot become one whatever a person answers (``product_merge_plan.Refusal`` and the
#: orders' own reason). The preview says them in the reader's language.
PRODUCT_MERGE_MESSAGES = {
    "itself": "A product cannot be merged into itself",
    "first_not_catalogue": "The product that stays has to be of the catalogue. Swap the two: a product made from a "
    "file can only be the one that goes.",
    "not_counted": "These parts are marked as not counted in the product that stays, but in the other one they are "
    "ordered or in stock: {}. Take the mark off first.",
    "names_of_two": "These parts share names, so they cannot be told apart: {}. Put their names in order first.",
    "recounted": "{} has both products and a recount correction in one of them. Reverse the correction first.",
    "recounted_somewhere": "An order has both products and a recount correction in one of them. Reverse the "
    "correction first.",
}
#: The card's fields the first takes from the second when its own are empty, by the name a person is told.
CARD_FIELDS = {
    "description": "description",
    "designer": "designer",
    "license": "license",
    "source_url": "source_url",
    "design_id": "design_id",
    "version": "version",
    "category": "category_id",
}
_CLOCKS = ("created_at", "updated_at")
#: What a part of both takes from the second's when its own says nothing. A price of 0 says something.
_PART_FIELDS = ("print_params", "unit_price", "sourcing_url", "remarks")


class MergeRefused(Exception):
    """A merge that does not begin; the route answers it as it is."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


@dataclass(frozen=True)
class Plate:
    row: ProductPlate
    file: LibraryFile | None  # None – in the trash
    keys: Mapping[str, int]  # an object's name → how many there are on it


@dataclass(frozen=True)
class Reading:
    """A product as it stands: what the plan is made of (``side``) and what is told or moved beside it."""

    side: Side
    product: Product
    lines: Sequence[ProjectLine]
    line_configs: Mapping[int, LineConfig]
    items: Sequence[StockItem]
    item_configs: Mapping[int, LineConfig]
    balances: Mapping[int, int]
    ledger: frozenset[int]  # its parts that have ever moved in stock
    plates: Sequence[Plate]
    facts: Mapping[str, Any]  # its half of the revision
    # Of the one that goes, for these cannot go along: names of its files, and parts by their photo.
    missing: Collection[str] = ()
    without_photo: Collection[int] = ()

    @property
    def orders(self) -> set[int]:
        return {line.project_id for line in self.lines}

    @property
    def rights(self) -> list[Permission]:
        """What a merge of it into another product asks beside the products' own rights."""
        asked = [Permission.ORDERS_UPDATE] if self.lines else []
        return [*asked, Permission.STOCK_MOVE] if self.items or self.ledger else asked


async def sides(db: AsyncSession, first_id: int, second_id: int) -> tuple[Reading, Reading]:
    """Both products as the database has them now."""
    first, second = await _read(db, first_id), await _read(db, second_id)
    # A file of either may slice a part of the other: they will be files of one product.
    plates = [plate for plate in (*first.plates, *second.plates) if plate.file is not None]
    return _with_sliced(first, plates), await _with_missing(_with_sliced(second, plates))


async def _whole(db: AsyncSession, product_id: int) -> Product:
    """The product with everything that is its own, as the database has it now."""
    product = await db.scalar(
        select(Product)
        .options(
            selectinload(Product.parts),
            selectinload(Product.plates),
            selectinload(Product.library_files),
            selectinload(Product.library_folders),
            selectinload(Product.variant_groups).selectinload(ProductVariantGroup.options),
            selectinload(Product.skus),
        )
        .where(Product.id == product_id)
        .execution_options(populate_existing=True)
    )
    if product is None:
        raise MergeRefused(404, "product_not_found", "Product not found")
    return product


async def _read(db: AsyncSession, product_id: int) -> Reading:
    product = await _whole(db, product_id)
    lines = await _rows(db, ProjectLine, ProjectLine.product_id == product_id)
    items = await _rows(db, StockItem, StockItem.product_id == product_id)
    codes = await _rows(db, DrukArmyProduct, DrukArmyProduct.product_id == product_id)
    ours = [code.id for code in codes]
    variants = await _rows(db, DrukArmyVariant, DrukArmyVariant.da_product_id.in_(ours))
    code_files = await _rows(db, DrukArmyProductFile, DrukArmyProductFile.da_product_id.in_(ours))
    skus = (await product_skus.load(db, [product_id]))[product_id]
    line_configs = await load_line_configs(db, [line.id for line in lines])
    item_configs = await load_item_configs(db, [item.id for item in items])
    balances = await part_stock.balances(db, product_id)
    parts = sorted(product.parts, key=lambda part: (part.sort_order or 0, part.id))
    moves = select(ProductPartStockMovement.product_part_id).where(
        ProductPartStockMovement.product_part_id.in_([part.id for part in parts])
    )
    ledger = frozenset(await db.scalars(moves.distinct()))
    files = {file.id: file for file in product.library_files if file.deleted_at is None}

    wanted = {
        part for config in (*line_configs.values(), *item_configs.values()) for part, n in config.counts.items() if n
    }
    for kit in (*map(_saved_kit, lines), *(item.composition_parts for item in items)):
        wanted |= {row["identity"] or row["id"] for row in kit or () if row["qty"] > 0}

    return Reading(
        side=Side(
            id=product.id,
            name=product.name,
            catalogue=product.origin == ProductOrigin.CATALOG.value,
            groups=tuple(
                GroupView(
                    id=group.id,
                    name=group.name,
                    options=tuple((option.id, option.name) for option in group.options),
                    default=group.default_option_id,
                    strict=bool(group.requires_part),
                    theirs=_traits(group.id, codes, variants),
                )
                for group in product.variant_groups
            ),
            parts=tuple(
                PartView(
                    id=part.id,
                    name=part.name,
                    name_key=part.name_key,
                    kind=part.kind,
                    qty_per_unit=part.qty_per_unit,
                    bound=part.bound,
                    own_counts=part.own_counts,
                    aliases=tuple(part.aliases or ()),
                    sort_order=part.sort_order or 0,
                    ignored=bool(part.ignored),
                    extra_percent=part.extra_percent or 0,
                    in_use=part.id in ledger or not wanted.isdisjoint({part.id, part.composition_identity}),
                )
                for part in parts
            ),
            skus=tuple(skus),
            codes=tuple(CodeView(c.id, c.code, c.group_id, frozenset(c.sku_options or ())) for c in codes),
        ),
        product=product,
        lines=lines,
        line_configs=line_configs,
        items=items,
        item_configs=item_configs,
        balances=balances,
        ledger=ledger,
        plates=[
            Plate(plate, files.get(plate.library_file_id), _keys(files.get(plate.library_file_id), plate))
            for plate in sorted(product.plates, key=lambda plate: plate.id)
        ],
        facts={
            "product": _columns(product),
            "groups": [[_columns(group), list(map(_columns, group.options))] for group in product.variant_groups],
            "parts": [
                [_columns(part), sorted((link.option_id, link.qty or 0) for link in part.option_links)]
                for part in parts
            ],
            "skus": sorted((sku.id, sku.sku, sorted(sku.options)) for sku in skus),
            "files": [
                (file.id, file.file_hash, file.file_size, file.deleted_at is None)
                for file in sorted(product.library_files, key=lambda file: file.id)
            ],
            "folders": sorted(folder.id for folder in product.library_folders),
            "plates": sorted((plate.id, plate.library_file_id, plate.plate_index) for plate in product.plates),
            "codes": [
                *map(_columns, codes),
                *map(_columns, variants),
                [(file.id, file.part_id) for file in code_files],
            ],
            "lines": [
                (line.id, line.project_id, line.mode, _chosen(line_configs[line.id]), line.extra_percentages)
                + (_saved_kit(line), line.composition_revisions and line.composition_revisions[-1]["configuration"])
                for line in lines
            ],
            "items": [
                (item.id, item.variant_key, _chosen(item_configs[item.id]), item.composition_parts) for item in items
            ],
        },
    )


async def _rows(db: AsyncSession, model: Any, which: Any) -> list[Any]:
    found = select(model).where(which).order_by(model.id).execution_options(populate_existing=True)
    return list(await db.scalars(found))


def _saved_kit(line: ProjectLine) -> list[dict] | None:
    return line.composition_revisions[-1]["parts"] if line.composition_revisions else None


def _columns(row: Any) -> dict[str, Any]:
    """A row as it stands in the database, without its clocks."""
    return {column.key: getattr(row, column.key) for column in row.__table__.columns if column.key not in _CLOCKS}


def _chosen(config: LineConfig) -> list[list[tuple[int, int]]]:
    return [sorted(config.choices.items()), sorted(config.counts.items())]


def _traits(group: int, codes: Iterable[DrukArmyProduct], variants: Iterable[DrukArmyVariant]) -> tuple[str, ...]:
    """What DrukArmy calls a group that stands for the variants of a code of its own."""
    own = {code.id for code in codes if code.group_id == group}
    named = [
        variant.options for variant in variants if variant.da_product_id in own and len(variant.options or ()) == 1
    ]
    return tuple(sorted(set().union(*(trait_names(options[0]["name"]) for options in named))))


def _keys(file: LibraryFile | None, plate: ProductPlate) -> Mapping[str, int]:
    return plate_key_counts(file.file_metadata, plate.plate_index)[0] if file is not None else {}


def _with_sliced(reading: Reading, plates: Iterable[Plate]) -> Reading:
    parts = reading.product.parts
    sliced = sliced_part_ids(
        (plate.row, plate.file, recipe_for(plate.row, plate.file.file_metadata, plate.file.file_type, parts))
        for plate in plates
    )
    side = replace(reading.side, parts=tuple(replace(part, sliced=part.id in sliced) for part in reading.side.parts))
    return replace(reading, side=side, facts={**reading.facts, "sliced": sorted(sliced)})


async def _with_missing(reading: Reading) -> Reading:
    """A disk that went away since the preview is news: what is on it would go with the product, unsaid."""
    missing = sorted(await missing_files(reading.product))
    without = sorted(await part_images.without_photo(reading.product.parts))
    return replace(reading, missing=missing, without_photo=without, facts={**reading.facts, "gone": [missing, without]})


def revision(first: Reading, second: Reading, answers: MergeAnswers) -> str:
    """Names what a preview was made of (the module's docstring says what is left out)."""

    def plain(value: Any) -> str:
        return value.isoformat() if isinstance(value, datetime) else str(value)

    said = [answers.model_dump(mode="json"), first.facts, second.facts]
    return hashlib.sha256(json.dumps(said, sort_keys=True, default=plain).encode()).hexdigest()


# --- what an order and a plan of it are asked -----------------------------------------------------


def _changed_plates(first: Reading, second: Reading, m: MergeMap) -> set[int]:
    """The second's plates a working plan asks to look at again: the first has the same one, or an object on
    it is now another part."""
    there = {(plate.row.library_file_id, plate.row.plate_index) for plate in first.plates}
    ours, theirs = part_index(first.product.parts), part_index(second.product.parts)

    def same(key: str) -> bool:
        part = theirs.get(key)
        return m.parts.get(part.id, part.id) == part.id if part is not None else key not in ours

    return {
        plate.row.id
        for plate in second.plates
        if (plate.row.library_file_id, plate.row.plate_index) in there or not all(map(same, plate.keys))
    }


def _recounted(first: Reading, second: Reading) -> list[int]:
    """Orders with both products and a recount correction of one: their lines would share the prints anew."""
    corrected = {
        line.project_id for line in (*first.lines, *second.lines) if any((line.part_count_adjustments or {}).values())
    }
    return sorted(first.orders & second.orders & corrected) if first is not second else []


# --- the preview ----------------------------------------------------------------------------------


class _Names:
    """What groups and options are called: of one product, or – with the plan – of the first after it."""

    def __init__(self, groups: Iterable[GroupView], done: MergePlan | None = None) -> None:
        self.groups = {group.id: group.name for group in groups}
        self.options = {option: (group.id, name) for group in groups for option, name in group.options}
        if done is not None:
            self.groups |= {group.id: group.name for group in done.groups}
            self.options |= {option.id: (option.group_id, option.name) for option in done.options}
        self.order = {group: at for at, group in enumerate(self.groups)}

    def of(self, options: Iterable[int]) -> list[MergeChoiceOut]:
        known = [self.options[option] for option in options if option in self.options]
        known.sort(key=lambda one: self.order[one[0]])
        return [MergeChoiceOut(group=self.groups[group], option=name) for group, name in known]


async def preview(
    db: AsyncSession,
    first_id: int,
    second_id: int,
    answers: MergeAnswers,
    view: WorkshopView,
    may: Callable[[Permission], Awaitable[bool]],
) -> MergePreview:
    """``may`` – whether the reader has a right."""
    first, second = await sides(db, first_id, second_id)
    done = plan(first.side, second.side, answers)
    before, after = _Names(second.side.groups), _Names(first.side.groups, done)
    m = done.map
    standard = {group.id: group.default for group in second.side.groups if group.default is not None}

    def told(config: LineConfig) -> tuple[list[MergeChoiceOut], list[MergeChoiceOut] | None]:
        was = before.of({**standard, **config.choices}.values())
        return was, None if m is None else after.of(m.choices(config.choices).values())

    lang = refusal_language()
    refusals = [
        MergeRefusalOut(code=code, message=translate_sentence(sentence, lang))
        for code, sentence in _refusals(first, second, done, view)
    ]
    needs = [right.value for right in second.rights if not await may(right)]
    orders, takes = await _orders_out(db, first, second, m, told) if view.orders else (None, None)
    return MergePreview(
        first=_product_out(first),
        second=_product_out(second),
        answers=done.answers,
        because=done.because,
        asked=done.asked,
        forced=done.forced,
        problems=[MergeProblemOut(code=problem.code, field=problem.field) for problem in done.problems],
        refusals=refusals,
        orders_count=len(second.orders),
        orders=orders,
        takes=takes,
        stock_count=len(second.items),
        stock=[_stock_out(item, *told(second.item_configs[item.id])) for item in second.items] if view.stock else None,
        parts_stock=_parts_stock_out(first, second, m) if view.stock else None,
        skus=[
            MergeSkuOut(
                sku=move.sku,
                before=before.of(sku.options),
                after=None if move.options is None else after.of(move.options),
                reason=move.reason,
            )
            for move in done.skus
            for sku in second.side.skus
            if sku.id == move.id
        ],
        reads_as=_reads_as(first, second, done),
        files=_files_out(first, second),
        card=_card_out(first.product, second),
        pairs=_pairs_out(first, second, m),
        differences=_differences_out(first, second, done, after),
        needs=needs,
        can_merge=not (done.problems or refusals or needs),
        revision=revision(first, second, answers),
    )


def _product_out(reading: Reading) -> MergeProductOut:
    side = reading.side
    return MergeProductOut(
        id=side.id,
        code=code_for("product", side.id),
        name=side.name,
        status=reading.product.status,
        catalogue=side.catalogue,
        groups=[
            MergeGroupOut(
                id=group.id, name=group.name, options=[MergeOptionOut(id=o, name=name) for o, name in group.options]
            )
            for group in side.groups
            if group.options
        ],
        parts=[
            MergePartOut(id=p.id, name=p.name, kind=p.kind, qty_per_unit=p.qty_per_unit, ignored=p.ignored)
            for p in side.parts
        ],
    )


async def _orders_out(
    db: AsyncSession, first: Reading, second: Reading, m: MergeMap | None, told: Callable
) -> tuple[list[MergeOrderOut], list[MergeOrderAskOut]]:
    """The second's lines; and the orders without one whose take would count the first's."""
    asks = {
        one.row.project_id: MergeTakenOut(taken=one.ask.theirs, ordered=one.ours, lines=one.lines)
        for one in await drukarmy_sync.of_both(db, first.side.id, second.side.id)
        if one.ask is not None
    }
    told_of = second.orders | asks.keys()
    names = dict((await db.execute(select(Project.id, Project.name).where(Project.id.in_(told_of)))).tuples().all())
    changed = _changed_plates(first, second, m) if m is not None else set()
    lines = {line.id for line in second.lines}
    plans = select(OrderWorkingPlan.id, OrderWorkingPlan.entries).where(OrderWorkingPlan.id.in_(second.orders))
    review = {
        order
        for order, entries in (await db.execute(plans)).tuples()
        if any(entry["line_id"] in lines and entry["plate_id"] in changed for entry in entries or ())
    }
    out = []
    for line in second.lines:
        was, will = told(second.line_configs[line.id]) if line.mode == "product" else ([], None if m is None else [])
        out.append(
            MergeOrderOut(
                project_id=line.project_id,
                code=code_for("order", line.project_id),
                name=names[line.project_id],
                line_id=line.id,
                mode=line.mode,
                quantity=line.quantity,
                before=was,
                after=will,
                plan_review=line.project_id in review,
                asks_taken=asks.get(line.project_id),
            )
        )
    takes = [
        MergeOrderAskOut(project_id=order, code=code_for("order", order), name=names[order], asks_taken=asks[order])
        for order in sorted(asks.keys() - second.orders)
    ]
    return out, takes


def _stock_out(item: StockItem, was: list[MergeChoiceOut], will: list[MergeChoiceOut] | None) -> MergeStockOut:
    return MergeStockOut(id=item.id, code=code_for("stock_item", item.id), on_hand=item.on_hand, before=was, after=will)


def _parts_stock_out(first: Reading, second: Reading, m: MergeMap | None) -> list[MergePartStockOut]:
    names = {part.id: part.name for part in first.side.parts}
    return [
        MergePartStockOut(part_id=ours, name=names[ours], first=first.balances.get(ours, 0), second=balance)
        for theirs, ours in (m.parts.items() if m is not None else ())
        if ours in names and (balance := second.balances.get(theirs, 0))
    ]


def _reads_as(first: Reading, second: Reading, done: MergePlan) -> str | None:
    own = product_skus.base(first.side.skus)
    loses = product_skus.base(second.side.skus) is None or any(move.options is None for move in done.skus)
    return own if done.map is not None and loses else None


def _files_out(first: Reading, second: Reading) -> MergeFilesOut:
    ours, theirs = ({file.id for file in one.product.library_files} for one in (first, second))
    folders = [{folder.id for folder in one.product.library_folders} for one in (first, second)]
    return MergeFilesOut(added=len(theirs - ours), shared=len(theirs & ours), folders=len(folders[1] - folders[0]))


def _card_out(first: Product, goes: Reading) -> MergeCardOut:
    second = goes.product
    said = [
        (name, getattr(first, field) or None, getattr(second, field) or None) for name, field in CARD_FIELDS.items()
    ]
    kept = {entry["filename"] for entry in sorted_attachments(second)}.difference(goes.missing)
    cover = (effective_cover(first), effective_cover(second))
    filled = [name for name, ours, theirs in said if theirs and not ours]
    dropped = [name for name, ours, theirs in said if theirs and ours and theirs != ours]
    if cover[1] and cover[1] not in goes.missing:
        if not cover[0]:
            filled.append("cover")
        elif cover[1] not in kept:
            dropped.append("cover")
    return MergeCardOut(
        filled=filled,
        dropped=dropped,
        notes_added=bool(second.notes),
        attachments=len(kept),
        missing=len(goes.missing) + len(goes.without_photo),
    )


def _pairs_out(first: Reading, second: Reading, m: MergeMap | None) -> list[MergePairOut]:
    if m is None:
        return []
    ours = {part.id: part for part in first.product.parts}
    pairs = [(ours[m.parts[part.id]], part) for part in second.product.parts if m.parts[part.id] != part.id]
    told = [(part, *_of_the_other(part, theirs, second.without_photo)) for part, theirs in pairs]
    return [
        MergePairOut(part_id=part.id, part=part.name, filled=filled, dropped=dropped)
        for part, filled, dropped in told
        if filled or dropped
    ]


def _of_the_other(
    ours: ProductPart, theirs: ProductPart, without_photo: Collection[int]
) -> tuple[list[str], list[str]]:
    """What the part of both takes of the second's, and what of it goes for good."""
    said = {name: (_said(getattr(ours, name)), _said(getattr(theirs, name))) for name in _PART_FIELDS}
    said["picture"] = (_picture(ours), None if theirs.id in without_photo else _picture(theirs))
    filled = [name for name, (own, other) in said.items() if _is_said(other) and not _is_said(own)]
    dropped = [name for name, (own, other) in said.items() if _is_said(other) and _is_said(own) and other != own]
    return filled, dropped


def _is_said(value: Any) -> bool:
    return value not in (None, "", {})


def _said(value: Any) -> Any:
    """Print parameters are the same wherever they were read, and a file may have had none."""
    if not isinstance(value, dict):
        return value
    return {name: one for name, one in value.items() if name != "source" and _is_said(one)}


def _picture(part: ProductPart) -> tuple | None:
    """What a person chose for it to show."""
    if part.image_source == "auto":
        return None
    return part.image_photo, part.image_file_id, part.image_plate_index, part.image_identify_id


def _differences_out(first: Reading, second: Reading, done: MergePlan, names: _Names) -> list[MergeDifferenceOut]:
    parts = {part.id: part.name for part in (*first.side.parts, *second.side.parts)}
    return [
        MergeDifferenceOut(
            kind=one.kind,
            part_id=one.part_id,
            part=parts.get(one.part_id),
            group=names.groups.get(one.group_id),
            option=names.options[one.option_id][1] if one.option_id is not None else None,
            where=[
                MergeWhereOut(group=names.groups[group], options=[names.options[option][1] for option in options])
                for group, options in one.where
            ],
            was=one.was,
            will=one.will,
            reason=one.reason,
        )
        for one in done.differences
    ]


def _refusals(first: Reading, second: Reading, done: MergePlan, view: WorkshopView) -> list[tuple[str, str]]:
    """Why the two cannot become one whatever is answered: codes with their sentences, in English."""
    parts = {part.id: part.name for part in (*first.side.parts, *second.side.parts)}

    def said(refusal: Refusal) -> str:
        about = refusal.first if refusal.code == "not_counted" else (*refusal.first, *refusal.second)
        return PRODUCT_MERGE_MESSAGES[refusal.code].format(", ".join(f"“{parts[part]}”" for part in about))

    found = [(refusal.code, said(refusal)) for refusal in done.refusals]
    recounted = _recounted(first, second)
    if view.orders:
        found += [("recounted", PRODUCT_MERGE_MESSAGES["recounted"].format(code_for("order", o))) for o in recounted]
    elif recounted:
        found.append(("recounted", PRODUCT_MERGE_MESSAGES["recounted_somewhere"]))
    return found


# --- the merge -------------------------------------------------------------------------------------

#: Seconds a merge waits for a DrukArmy take that is being read or written to.
_TAKES_WAIT = 10.0


async def merge(
    db: AsyncSession,
    first_id: int,
    second_id: int,
    answers: MergeAnswers,
    seen: str,
    *,
    actor: User | None,
    view: WorkshopView,
    ask: Callable[[Permission], Awaitable[None]],
) -> Product:
    """The second product becomes the first: one transaction, committed here.

    ``seen`` – the ``revision`` of the preview the person confirmed; ``ask`` raises when they lack a right the
    merge needs beside the products' own.

    The takes whose number the merge changes are held until it is in the database: a number the sync has
    decided to send by the lines as they were would be the agreed one after it. They are known only by reading,
    and that comes before the gate, so they are asked for again behind it."""

    async def takes() -> list[int]:
        return [one.row.da_id for one in await drukarmy_sync.of_both(db, first_id, second_id)]

    held = await takes()
    await db.commit()  # nobody waits for a transaction that waits for PrintArmy
    async with _held(held):
        await product_gate(db, [first_id, second_id])
        _ensure_same(await takes() == held)
        others = await drukarmy_sync.of_a_third(db, first_id, second_id)
        await lock_product_merge(db, first_id, second_id)
        first, second = await sides(db, first_id, second_id)
        done = plan(first.side, second.side, answers)
        await _ensure_may_begin(db, first, second, done, answers, seen, view, ask)
        kept = await _merge(db, first, second, done, actor)
        await drukarmy_takes.forget_agreed(db, held)
        for take, product in others.items():
            await drukarmy_takes.tie(db, take, product)
        await db.commit()
    return kept


def _ensure_same(same: bool) -> None:
    if not same:
        raise MergeRefused(409, "merge_changed", "The products have changed since. Look at the merge again.")


@asynccontextmanager
async def _held(takes: Sequence[int]) -> AsyncIterator[None]:
    """Nobody reads or writes these takes at DrukArmy meanwhile. Ascending, as two merges would meet."""
    async with AsyncExitStack() as held:
        try:
            async with asyncio.timeout(_TAKES_WAIT):
                for take in takes:
                    await held.enter_async_context(drukarmy_takes.lock(take))
        except TimeoutError as e:
            raise ProductBusy(DrukArmyTake.__tablename__) from e
        yield


async def _ensure_may_begin(
    db: AsyncSession,
    first: Reading,
    second: Reading,
    done: MergePlan,
    answers: MergeAnswers,
    seen: str,
    view: WorkshopView,
    ask: Callable[[Permission], Awaitable[None]],
) -> None:
    """Everything a merge is refused for, asked behind its locks and before its first write. A product that is
    not as it was seen comes first: what is missing or in the way now is then news to the person."""
    _ensure_same(revision(first, second, answers) == seen)
    for _, sentence in _refusals(first, second, done, view):
        raise MergeRefused(409, "merge_refused", sentence)
    if done.problems:
        raise MergeRefused(422, "merge_incomplete", "Not everything about the merge is answered. Look at it again.")
    for right in second.rights:
        await ask(right)
    await order_working_plan.ensure_idle(db, second.orders)


async def _merge(db: AsyncSession, first: Reading, second: Reading, done: MergePlan, actor: User | None) -> Product:
    """Each table is written by its own writer, in the order their references need: the variants and the parts,
    what stands on them, and the second product last, read again so that nothing which moved goes with it."""
    kept, gone, parts = first.product, second.product, list(second.product.parts)
    has_cover = effective_cover(kept) is not None

    for product in (kept, gone):
        await line_config.capture(db, product.id)
    done = done.numbered(await product_variants.absorb(db, done))
    m = done.map
    pictures = await _merge_parts(db, kept, second, done)
    await product_skus.absorb(db, m, done.skus)
    twins = await product_sync.absorb(db, m)
    await drukarmy_catalog.absorb(db, m, done.codes)

    # Orders and stock. The first's lines take their option of a new group before the second's come.
    for group in done.groups:
        await line_config.add_group_to_lines(db, await db.get(ProductVariantGroup, group.id))
    await line_config.absorb(db, m, parts)
    await finished_stock.absorb(db, gone.id, kept.id)
    for theirs, ours in m.parts.items():
        await part_stock.repoint(db, from_part_id=theirs, to_part_id=ours)
    await order_recount.repoint_parts(db, [line.id for line in second.lines], m.parts)
    await print_pieces.repoint_product(db, gone.id, kept.id)
    await order_procurement.repoint(db, m.parts)
    await order_working_plan.repoint_plates(db, second.orders, twins)
    await stock_issues.move_product(db, gone.id, kept.id)
    await stock_write_offs.move_product(db, gone.id, kept.id)
    said = {"from": gone.name, "from_code": code_for("product", gone.id), "to": kept.name}
    for order in sorted(second.orders):
        await order_journal.record(db, order, "product_merged", said, actor=actor)

    try:
        await part_images.carry_photos(db, pictures, gone.id, kept.id)
        await _merge_card(db, kept, gone, has_cover)
    except OSError as e:  # the originals go with the second, so this would be their end
        logger.error("A file of product %s could not be copied to %s: %s", gone.id, kept.id, e)
        raise MergeRefused(
            500, "merge_files", "A picture or a document could not be copied, so nothing was merged. Try again."
        ) from e
    await db.flush()

    left = await _whole(db, gone.id)
    pairs = {theirs for theirs, ours in m.parts.items() if theirs != ours}
    if {part.id for part in left.parts} != pairs or {plate.id for plate in left.plates} != set(twins):
        raise RuntimeError(f"product {gone.id} still has what should have moved to {kept.id}")
    await forget_attachments(db, left.id)
    await product_delete.delete_product(db, left)
    return await _whole(db, kept.id)


async def _merge_parts(
    db: AsyncSession, kept: Product, second: Reading, done: MergePlan
) -> list[tuple[ProductPart, ProductPart]]:
    """The parts of both become the first's, with the kits of the plan. Answers the second's parts with those
    that have their pictures now."""
    ours = {part.id: part for part in kept.parts}
    after = max((part.sort_order or 0 for part in kept.parts), default=-1)
    moved, pictures = [], []
    for part in sorted(second.product.parts, key=lambda part: (part.sort_order or 0, part.id)):
        if (into := done.map.parts[part.id]) == part.id:
            after += 1
            part.product_id, part.sort_order = kept.id, after
            moved.append(part)
            pictures.append((part, part))
            continue
        filled, _ = _of_the_other(ours[into], part, second.without_photo)
        if part.kind == "printed":  # a purchased part has no names of objects
            merge_parts(ours[into], part)
        for name in filled:
            if name == "picture":
                pictures.append((part, ours[into]))
            else:
                setattr(ours[into], name, getattr(part, name))
    parts = ours | {part.id: part for part in moved}
    for one in done.parts:
        parts[one.part_id].qty_per_unit = one.qty_per_unit
    await product_variants.write_bindings(db, parts, done.parts)
    return pictures


async def _merge_card(db: AsyncSession, kept: Product, gone: Product, has_cover: bool) -> None:
    for field in (*CARD_FIELDS.values(), "version_notice"):
        if not getattr(kept, field):
            setattr(kept, field, getattr(gone, field) or getattr(kept, field))
    if gone.notes:
        kept.notes = f"{kept.notes or ''}<p><strong>{escape(gone.name)}</strong></p>{gone.notes}"
    # A cover the first will not show is not copied; a picture of the gallery is, with the gallery.
    entries = sorted_attachments(gone)
    pictures = {entry["filename"] for entry in entries}
    cover = None if has_cover and gone.cover_image_filename not in pictures else gone.cover_image_filename
    rows, cover = await carry_attachments(db, gone.id, kept.id, entries, cover, moving=True)
    for row in rows:
        kept.attachments = [*(kept.attachments or []), {**row, "sort_order": next_sort_order(kept, row["category"])}]
    if not has_cover:
        kept.cover_image_filename = cover
