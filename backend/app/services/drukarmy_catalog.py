"""DrukArmy's product as a product of the Workshop (spec drukarmy-orders, §3).

The one writer of ``drukarmy_products``, ``drukarmy_variants`` and ``drukarmy_files``.

:func:`build` makes the product a take is printed from, or brings the known one up to date. What
DrukArmy asks for is one kit, and it always comes out whole: what cannot stand in the product goes
into the line's counts (``Built.part_counts``). A person's change is theirs. BamDude knows one by
comparing the product with what DrukArmy said last (``DrukArmyProductFile.counts`` and ``params``):
a value that is not that one was changed here and is not written over.

- A list for a variant is that variant's composition. The first list without one is the product's;
  whether a later one is the whole product nobody says, so it only ever changes the line.
- A part made by such a later list stands in the product with 0. While nobody edited the part
  (``auto``) that zero is ours, and the first variant with the file replaces it.
- A file is known by the moment it was made, and by its name when several share it.

The links to the Workshop go by number, and SQLite may hand a number out again: whatever deletes a
product, a part, an option or a group clears them here first (``detach_*``).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from itertools import chain, count
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.db_dialect import insert_ignoring_conflicts
from backend.app.models.drukarmy import DrukArmyProduct, DrukArmyProductFile, DrukArmyVariant
from backend.app.models.product import Product, ProductPart, ProductSku, sku_key
from backend.app.models.product_variant import ProductVariantGroup, ProductVariantOption, variant_key
from backend.app.services import line_config, part_images, product_skus, product_variants
from backend.app.services.drukarmy_reading import SpecFile, TakeFacts, in_language, set_key, variant_name
from backend.app.services.line_composition import composition, default_options, standard_per
from backend.app.services.part_names import canonicalize, name_key
from backend.app.services.product_composition import part_index
from backend.app.services.product_gate import lock_configurations, product_gate
from backend.app.utils.filename import MAX_FILENAME_BYTES, safe_path_component

_GROUP = {"uk": ("Варіант", "Варіант ДрукАрмії"), "en": ("Variant", "PrintArmy variant")}
_NO_VARIANT = {"uk": "Без варіанта", "en": "No variant"}
_OPTION_LENGTH = 128
_NAME_LENGTH = 255


@dataclass(frozen=True)
class Built:
    """A take's product, and what the order's line needs of it."""

    product: Product
    da_product: DrukArmyProduct
    da_variant: DrukArmyVariant | None
    created: bool
    choices: dict[int, int]
    part_counts: dict[int, int]  # only what differs from the product's standard
    files: list[tuple[DrukArmyProductFile, SpecFile]]
    notes: list[dict[str, Any]]


async def build(db: AsyncSession, facts: TakeFacts, files: Sequence[SpecFile] | None, lang: str) -> Built:
    """The product, variant and parts of a take. Flushes, never commits; names are stored in ``lang``.

    ``files`` None – DrukArmy does not show the list any more: the product stands as it is.

    The caller's transaction has read nothing yet. ``ProductBusy`` – somebody is changing the
    product's orders or stock this moment, and the whole transaction is to be tried again.
    """
    return await _Build(db, facts, lang).run(files)


class _Build:
    def __init__(self, db: AsyncSession, facts: TakeFacts, lang: str) -> None:
        self.db, self.facts, self.lang = db, facts, lang if lang in _GROUP else "en"
        self.key = set_key(facts.options)  # "" – the request names no variant
        self.variant = self.key and (variant_name(facts.options, self.lang) or facts.variant_sku or "?")
        self.group: ProductVariantGroup | None = None
        self.option: int | None = None
        self.loose: set[int] = set()  # parts that could not be bound to «no variant»
        self.wanted: dict[int, int] = {}  # part → how many the take needs for a unit
        self.notes: list[dict[str, Any]] = []

    async def run(self, files: Sequence[SpecFile] | None) -> Built:
        db = self.db
        self.da = await _claim(db, self.facts.code)
        created = await self._open_product()
        self.parts = {part.id: part for part in await _parts(db, self.product.id)}
        self.rows = list(
            await db.scalars(
                select(DrukArmyProductFile)
                .where(DrukArmyProductFile.da_product_id == self.da.id)
                .order_by(DrukArmyProductFile.id)
                .execution_options(populate_existing=True)
            )
        )
        self.ours = {row.part_id for row in self.rows} & self.parts.keys()
        da_variant = await self._choose()
        listed = await self._listed(files or ())
        if files is None:
            self.notes.append({"code": "files_closed"})
        else:
            await self._take_parts(listed)
            self._leave_out({row.id for row, _ in listed})
        for part_id in self.loose - self.wanted.keys():
            self.wanted[part_id] = 0
        await db.flush()
        part_images.mark_changed(db, [self.product.id])
        choices = {self.group.id: self.option} if self.group else {}
        return Built(
            self.product,
            self.da,
            da_variant if self.key else None,
            created,
            choices,
            await self._for_the_line(choices),
            listed,
            self.notes,
        )

    # --- the product and its variant -------------------------------------------------

    async def _open_product(self) -> bool:
        db, facts = self.db, self.facts
        product = await db.get(Product, self.da.product_id, populate_existing=True) if self.da.product_id else None
        if product is not None:
            self.product = product
            await lock_configurations(db, product.id)
            return False
        self.product = product = Product(
            name=(in_language(facts.name, self.lang) or facts.code)[:_NAME_LENGTH],
            description=in_language(facts.description, self.lang),
            status="draft",
        )
        db.add(product)
        await db.flush()
        self.da.product_id, self.da.group_id = product.id, None
        await db.flush()
        await self._name_sku(facts.code, lambda: product_skus.set_base(db, product, facts.code))
        await db.refresh(product, ["sku"])
        return True

    async def _name_sku(self, sku: str, write: Callable) -> None:
        """A SKU somebody has already is left out; the take does not depend on it."""
        try:
            async with self.db.begin_nested():
                await write()
        except product_skus.SkuError:
            self.notes.append({"code": "sku_taken", "theirs": sku})

    async def _choose(self) -> DrukArmyVariant | None:
        """The option the line takes; no group – nothing to choose."""
        db, product = self.db, self.product
        groups = await product_variants.groups(db, product.id)
        self.group = next((group for group in groups if group.id == self.da.group_id), None)
        if self.group is None and not self.key:
            return None
        row = await self._variant_row(self.key)
        name = self.variant or _NO_VARIANT[self.lang]
        if self.group is None:
            await self._open_group(groups, name)
            option = self.group.options[-1]
        else:
            option = next((option for option in self.group.options if option.id == row.option_id), None)
            if option is not None:
                self.option = option.id
                return row
            name = _option_name(name, self.group.options)
            await product_variants.add_option(db, product.id, self.group.id, name)
            groups = await product_variants.groups(db, product.id)
            self.group = next(group for group in groups if group.id == self.da.group_id)
            option = next(option for option in self.group.options if option.name == name)
        self.option = row.option_id = option.id
        await db.flush()
        sku = self.key and self.facts.variant_sku
        if sku and len(sku) <= ProductSku.sku.type.length and sku_key(sku) != sku_key(self.facts.code):
            await self._name_sku(sku, lambda: product_skus.create(db, product.id, sku, [option.id]))
        return row

    async def _variant_row(self, key: str) -> DrukArmyVariant:
        """``key`` "" – the option that stands for no variant."""
        row = await self.db.scalar(
            select(DrukArmyVariant)
            .where(DrukArmyVariant.da_product_id == self.da.id, DrukArmyVariant.set_key == key)
            .execution_options(populate_existing=True)
        )
        if row is None:
            options = [option.model_dump() for option in self.facts.options] if key else None
            row = DrukArmyVariant(da_product_id=self.da.id, set_key=key, options=options)
            self.db.add(row)
            await self.db.flush()
        return row

    async def _open_group(self, groups: Sequence[ProductVariantGroup], name: str) -> None:
        """The product's first variant. The parts it had until now are what stands for no variant: an
        unbound part would be in every one. A part a person added stays as it is."""
        taken = {variant_key(group.name) for group in groups}
        options = [name]
        if self.ours:
            options = [_NO_VARIANT[self.lang], _apart(name, name, _is_free({variant_key(_NO_VARIANT[self.lang])}))]
        self.group = await product_variants.create_group(
            self.db, self.product.id, _apart(*_GROUP[self.lang], _is_free(taken)), options
        )
        self.da.group_id = self.group.id
        await self.db.flush()
        if not self.ours:
            return
        none = await self._variant_row("")
        none.option_id = self.group.options[0].id
        await self.db.flush()
        for part in [self.parts[part_id] for part_id in sorted(self.ours)]:
            if not _is_our_zero(part) and not await self._bind(part, {*_options(part), none.option_id}):
                self.loose.add(part.id)

    # --- its files ----------------------------------------------------------------------

    async def _listed(self, files: Sequence[SpecFile]) -> list[tuple[DrukArmyProductFile, SpecFile]]:
        """Each file with its row, a new one where DrukArmy has a new file."""
        known = any(self.key in (row.counts or {}) for row in self.rows)
        names = {(file.created_at, file.da_name) for file in files}
        taken = {*part_index(self.parts.values()), *(_key(row.library_name) for row in self.rows)}
        found = []
        for file in files:
            row = self._row_of(file, files, names)
            if row is None:
                name = self._library_name(file.da_name, taken)
                taken.add(_key(name))
                row = DrukArmyProductFile(da_product_id=self.da.id, da_created_at=file.created_at, library_name=name)
                self.db.add(row)
                self.rows.append(row)
            row.da_name, row.printable = file.da_name, file.printable
            if not file.printable:
                self._note("file_not_printable", row)
            elif known and self.key not in (row.counts or {}):
                self._note("file_new", row)
            if file.url is None:
                self._note("file_withheld", row)
            found.append((row, file))
        await self.db.flush()
        return found

    def _row_of(
        self, file: SpecFile, files: Sequence[SpecFile], names: set[tuple[Any, str]]
    ) -> DrukArmyProductFile | None:
        made = [row for row in self.rows if row.da_created_at == file.created_at]
        same = next((row for row in made if row.da_name == file.da_name), None)
        if same is not None:
            return same
        # Renamed there? Then it is the one file of that moment nobody else in the list answers to.
        known = {row.da_name for row in made}
        left = [row for row in made if (row.da_created_at, row.da_name) not in names]
        new = [other for other in files if other.created_at == file.created_at and other.da_name not in known]
        if len(left) != 1 or len(new) != 1:
            return None
        row = left[0]
        size = ((row.params or {}).get("source") or {}).get("raw", {}).get("stl_file_byte_size")
        return row if self.key in (row.counts or {}) or (size is not None and size == file.size) else None

    def _library_name(self, name: str, taken: set[str]) -> str:
        """DrukArmy's name, unless another file or part of the product answers to it: then what is
        printed for one would be counted for the other."""
        stem, dot, ending = name.rpartition(".")
        if not dot:
            stem, ending = name, ""
        tail = f".{safe_path_component(ending, fallback='bin', max_bytes=16)}" if dot else ""
        lead = f"{self.variant.replace(': ', ' – ')} – {stem}" if self.variant else stem
        return _apart(
            stem,
            lead,
            lambda made: _key(made) not in taken,
            lambda text, number: (
                safe_path_component(
                    text, fallback="file", max_bytes=MAX_FILENAME_BYTES - len(f"{number}{tail}".encode())
                )
                + f"{number}{tail}"
            ),
        )

    async def _take_parts(self, listed: list[tuple[DrukArmyProductFile, SpecFile]]) -> None:
        """Every printable file's part, its count and its print parameters."""
        asked: dict[int, int] = defaultdict(int)  # one file may be listed twice
        for row, file in listed:
            asked[row.id] += file.qty
        first = not self.ours
        by_key = part_index(self.parts.values())
        files_of: dict[int, list[DrukArmyProductFile]] = defaultdict(list)
        made: set[int] = set()
        for row, file in listed:
            if file.printable:
                # A part deleted here and made again by hand under the file's name is the file's part.
                part = self.parts.get(row.part_id) or by_key.get(_key(row.library_name))
                if part is None:
                    part = await self._make_part(row, file, asked[row.id] if self.key or first else 0)
                    made.add(part.id)
                else:
                    self._take_params(part, row, file)
                row.part_id = part.id
                if row not in files_of[part.id]:
                    files_of[part.id].append(row)
            row.params = file.params
        for part_id, rows in files_of.items():
            part, total = self.parts[part_id], min(sum(asked[row.id] for row in rows), line_config.MAX_COUNT)
            if part.ignored:  # a person said it is no part of the product, and no line may want it
                self._note("count_kept", rows[0], ours=0, theirs=total)
                continue
            self.wanted[part_id] = total
            if self.key and part_id not in made:
                said = [
                    row.counts[self.key]
                    for row in self.rows
                    if row.part_id == part_id and self.key in (row.counts or {})
                ]
                await self._take_count(part, total, sum(said) if said else None, rows[0])
        for row, _ in listed:
            row.counts = {**(row.counts or {}), self.key: asked[row.id]}

    async def _make_part(self, row: DrukArmyProductFile, file: SpecFile, qty: int) -> ProductPart:
        name = in_language(file.title, self.lang) or row.library_name.rpartition(".")[0] or row.library_name
        key = _key(row.library_name)
        part = ProductPart(
            product_id=self.product.id,
            kind="printed",
            name=_apart(
                name,
                f"{self.variant} – {name}" if self.variant else name,
                _is_free({variant_key(other.name) for other in self.parts.values()}),
                lambda text, number: f"{text[: _NAME_LENGTH - len(number)]}{number}",
            ),
            name_key=key,
            qty_per_unit=min(qty, line_config.MAX_COUNT),
            aliases=[key],
            auto=True,
            sort_order=max((other.sort_order for other in self.parts.values()), default=-1) + 1,
            option_links=[],
            print_params=file.params,
        )
        if self.option is not None and qty:
            await product_variants.set_part_options(self.db, part, [self.option])
        self.db.add(part)
        await self.db.flush()
        self.parts[part.id] = part
        return part

    async def _take_count(self, part: ProductPart, total: int, last: int | None, row: DrukArmyProductFile) -> None:
        """A part the product already has, in this variant's list. ``last`` – what the list said the
        last time; None – this variant did not have it."""
        bound = part.bound.get(self.group.id, frozenset())  # none – a person put it in every variant
        joins = last is None and bound and self.option not in bound
        if _is_our_zero(part):
            await self._write(part, {*_options(part), self.option}, {}, general=total)
        elif standard_per(part) and (joins or (self.option in bound and self._stands(part) == last)):
            own = {option: qty for option, qty in part.own_counts.items() if option != self.option}
            if total != standard_per(part) and not self._counts_elsewhere(part):
                own[self.option] = total
            await self._write(part, {*_options(part), self.option}, own)
        if self._stands(part) != total:
            self._note("count_kept", row, ours=self._stands(part), theirs=total)

    def _stands(self, part: ProductPart) -> int:
        """How many of the part a unit of this variant takes by the product."""
        bound = part.bound.get(self.group.id)
        return standard_per(part, {self.option}) if bound is None or self.option in bound else 0

    def _counts_elsewhere(self, part: ProductPart) -> bool:
        """Its own counts live in a group of the person's: one part cannot have them in two."""
        ours = {option.id for option in self.group.options}
        return any(option not in ours for option in part.own_counts)

    async def _write(
        self, part: ProductPart, options: set[int], own: dict[int, int], general: int | None = None
    ) -> None:
        """The part's binding and counts in the product, unless it may not be changed now."""
        ticked = _options(part)
        moved = general is not None or any(
            part.own_counts.get(option) != own.get(option) for option in ticked & options
        )
        if moved:
            try:
                await line_config.ensure_no_extra_snapshot(self.db, self.product.id, [part.id])
            except line_config.LineConfigError:
                return
        if await self._bind(part, options, own) and general is not None:
            part.qty_per_unit = general
            await self.db.flush()

    async def _bind(self, part: ProductPart, options: set[int], own: dict[int, int] | None = None) -> bool:
        try:
            await product_variants.set_part_options(self.db, part, sorted(options), own)
        except (product_variants.VariantError, line_config.LineConfigError):
            return False
        await self.db.flush()
        return True

    def _take_params(self, part: ProductPart, row: DrukArmyProductFile, file: SpecFile) -> None:
        """The print parameters, until a person changes them."""
        ours, last, theirs = _said(part.print_params), _said(row.params), _said(file.params)
        if part.print_params is None or ours in (last, theirs):
            part.print_params = file.params
        elif theirs != last:
            differ = sorted(name for name in ours.keys() | theirs.keys() if ours.get(name) != theirs.get(name))
            self._note(
                "params_kept",
                row,
                ours={name: ours.get(name) for name in differ},
                theirs={name: theirs.get(name) for name in differ},
            )

    def _leave_out(self, listed: set[int]) -> None:
        """What this list had before and has no more: none in the line, the product keeps it."""
        for row in self.rows:
            if row.id in listed or row.part_id not in self.parts or self.key not in (row.counts or {}):
                continue
            self.wanted.setdefault(row.part_id, 0)
            self._note("file_left", row)

    async def _for_the_line(self, choices: dict[int, int]) -> dict[int, int]:
        """The counts the product does not give by itself for these choices."""
        defaults = (await default_options(self.db, [self.product.id]))[self.product.id]
        chosen = set({**defaults, **choices}.values())
        standard = {part.id: per for part, per in composition(list(self.parts.values()), "product", chosen, {})}
        return {part_id: qty for part_id, qty in sorted(self.wanted.items()) if standard.get(part_id, 0) != qty}

    def _note(self, code: str, row: DrukArmyProductFile, **more: Any) -> None:
        self.notes.append({"code": code, "file": row.library_name, **more})


async def _claim(db: AsyncSession, code: str) -> DrukArmyProduct:
    """The code's row, made if need be, for this transaction alone: two people taking one product meet
    here. The product's gate comes first, as it does for whoever deletes the product."""
    await db.execute(insert_ignoring_conflicts(db, DrukArmyProduct.__table__, [{"code": code}], ["code"]))
    product_id = await db.scalar(select(DrukArmyProduct.product_id).where(DrukArmyProduct.code == code))
    if product_id is not None:
        await product_gate(db, [product_id])
    row = await db.scalar(
        select(DrukArmyProduct)
        .where(DrukArmyProduct.code == code)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row.product_id is not None:
        await product_gate(db, [row.product_id])
    return row


async def _parts(db: AsyncSession, product_id: int) -> Iterable[ProductPart]:
    return await db.scalars(
        select(ProductPart)
        .where(ProductPart.product_id == product_id)
        .order_by(ProductPart.sort_order, ProductPart.id)
        .execution_options(populate_existing=True)
    )


def _key(library_name: str) -> str:
    """What a print of the file is recognised by on a plate."""
    return name_key(canonicalize(library_name))


def _options(part: ProductPart) -> set[int]:
    return {link.option_id for link in part.option_links}


def _is_our_zero(part: ProductPart) -> bool:
    return bool(part.auto) and standard_per(part) == 0


def _said(params: dict[str, Any] | None) -> dict[str, Any]:
    """The parameters without where they came from: DrukArmy's row changes with every edit there."""
    return {name: value for name, value in (params or {}).items() if name != "source"}


def _is_free(taken: set[str]) -> Callable[[str], bool]:
    return lambda name: variant_key(name) not in taken


def _short(text: str, number: str) -> str:
    return f"{text[: _OPTION_LENGTH - len(number)]}{number}"


def _apart(
    name: str, otherwise: str, is_free: Callable[[str], bool], fitted: Callable[[str, str], str] = _short
) -> str:
    """``name``, else ``otherwise``, else that with a number, whichever is free first."""
    tries = chain(((name, ""), (otherwise, "")), ((otherwise, f" {number}") for number in count(2)))
    return next(made for text, number in tries if is_free(made := fitted(text, number)))


def _option_name(name: str, options: Iterable[ProductVariantOption]) -> str:
    return _apart(name, name, _is_free({variant_key(option.name) for option in options}))


# --- What is deleted here ------------------------------------------------------------


async def detach_product(db: AsyncSession, product_id: int) -> None:
    """A product about to go, with its parts, groups and options: taken again, it is made anew."""
    parts = select(ProductPart.id).where(ProductPart.product_id == product_id)
    options = (
        select(ProductVariantOption.id)
        .join(ProductVariantGroup, ProductVariantGroup.id == ProductVariantOption.group_id)
        .where(ProductVariantGroup.product_id == product_id)
    )
    await db.execute(update(DrukArmyProductFile).where(DrukArmyProductFile.part_id.in_(parts)).values(part_id=None))
    await db.execute(update(DrukArmyVariant).where(DrukArmyVariant.option_id.in_(options)).values(option_id=None))
    await db.execute(
        update(DrukArmyProduct).where(DrukArmyProduct.product_id == product_id).values(product_id=None, group_id=None)
    )


async def detach_part(db: AsyncSession, part_id: int) -> None:
    await db.execute(update(DrukArmyProductFile).where(DrukArmyProductFile.part_id == part_id).values(part_id=None))


async def repoint_part(db: AsyncSession, from_id: int, to_id: int) -> None:
    """The person says the two parts are one: the files of the merged one are the target's."""
    await db.execute(update(DrukArmyProductFile).where(DrukArmyProductFile.part_id == from_id).values(part_id=to_id))


async def detach_options(db: AsyncSession, option_ids: Iterable[int]) -> None:
    ids = sorted(set(option_ids))
    if ids:
        await db.execute(update(DrukArmyVariant).where(DrukArmyVariant.option_id.in_(ids)).values(option_id=None))


async def detach_group(db: AsyncSession, group_id: int) -> None:
    """A group about to go; its options go with it."""
    options = await db.scalars(select(ProductVariantOption.id).where(ProductVariantOption.group_id == group_id))
    await detach_options(db, options)
    await db.execute(update(DrukArmyProduct).where(DrukArmyProduct.group_id == group_id).values(group_id=None))
