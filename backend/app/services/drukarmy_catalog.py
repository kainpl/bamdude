"""DrukArmy's product as a product of the Workshop (spec drukarmy-orders, §3).

The one writer of ``drukarmy_products``, ``drukarmy_variants``, ``drukarmy_files`` and
``drukarmy_file_parts``.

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
- A ready 3MF is the parts on its plates (spec drukarmy-files, §2). Until somebody has loaded it nobody
  knows them, and a part for the whole file stands for it: a placeholder. :func:`open_up` puts the parts
  in its place, and a take that comes later makes them at once. A placeholder its person changed is a part
  of theirs, and the file stays that one part. The product is of the newest version somebody has loaded; an
  order may be of an older one (:meth:`Known.asked`).

DrukArmy's code may be a SKU here already: that product is the one that was taken, and the take goes into
it (``DrukArmyProduct.adopted``; a person may ask for a product of its own instead). The options the SKU
names are chosen, the variant goes into the person's group of that name, and a part under the file's name
is the file's part. What was there stays: only a variant BamDude adds itself is written like its own, and
a difference with one the person had (``DrukArmyVariant.adopted``) is the line's.

The links to the Workshop go by number, and SQLite may hand a number out again: whatever deletes a
product, a part, an option or a group clears them here first (``detach_*``).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from itertools import chain, count
from typing import Any, Literal

from sqlalchemy import delete, exists, null, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.db_dialect import insert_ignoring_conflicts
from backend.app.models.drukarmy import (
    DrukArmyFileCopy,
    DrukArmyFilePart,
    DrukArmyProduct,
    DrukArmyProductFile,
    DrukArmyTake,
    DrukArmyVariant,
)
from backend.app.models.library import LibraryFile
from backend.app.models.part_stock import ProductPartStockMovement
from backend.app.models.product import Product, ProductPart, ProductPlate, ProductSku, sku_key
from backend.app.models.product_variant import ProductVariantGroup, ProductVariantOption, bare_name, variant_key
from backend.app.schemas.drukarmy import DrukArmyOption, DrukArmyText
from backend.app.services import line_config, order_part_removal, part_images, product_skus, product_variants
from backend.app.services.drukarmy_lists import (
    Change,
    Listed,
    MadeAs,
    Was,
    counted,
    is_its_model,
    said_now,
    version_key,
)
from backend.app.services.drukarmy_reading import (
    SpecFile,
    TakeFacts,
    in_language,
    set_key,
    value_words,
    variant_name,
)
from backend.app.services.library_file_preparation import Held
from backend.app.services.line_composition import Composition, composition, default_options, standard_per
from backend.app.services.part_names import canonicalize, name_key
from backend.app.services.part_print_params import (
    Stored,
    last_said,
    own,
    typed,
    when_told,
    without_estimate,
)
from backend.app.services.product_composition import (
    KEY_MAX,
    known_by,
    part_called,
    part_index,
    plate_key_counts,
    without_ending,
)
from backend.app.services.product_gate import ProductBusy, lock_configurations, product_gate
from backend.app.services.product_merge_plan import CodeMove, MergeMap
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
    #: Of every ready 3MF: the version the order is made of, and as what (``DrukArmyTake.contents``).
    contents: dict[int, dict[str, str]]


async def build(
    db: AsyncSession,
    facts: TakeFacts,
    files: Sequence[SpecFile] | None,
    lang: str,
    *,
    separate_product: bool = False,
    user_id: int | None = None,
) -> Built:
    """The product, variant and parts of a take. Flushes, never commits; names are stored in ``lang``.

    ``files`` None – DrukArmy does not show the list any more: the product stands as it is.
    ``separate_product`` – a product of its own, though another has the SKU. Asked once: from then on
    the code is that product. ``user_id`` – who takes it: a ready 3MF is the version of their own copy.

    The caller's transaction has read nothing yet. ``ProductBusy`` – somebody is changing the
    product's orders or stock this moment, and the whole transaction is to be tried again.
    """
    return await _Build(db, facts, lang, separate_product, user_id).run(files)


@dataclass(frozen=True)
class KnownProduct:
    """The product a take of the code goes into. ``linked`` – by an earlier take, not only by its SKU."""

    id: int
    name: str
    linked: bool


async def for_link(db: AsyncSession, product_id: int, code: str) -> DrukArmyProduct | Literal["other"] | None:
    """A merged product keeps all its codes. No code is fine, only unrelated codes are not."""
    row = await db.scalar(
        select(DrukArmyProduct)
        .where(DrukArmyProduct.product_id == product_id)
        .order_by((DrukArmyProduct.code == code).desc())
        .limit(1)
    )
    return row if row is None or row.code == code else "other"


async def known_product(db: AsyncSession, code: str) -> KnownProduct | None:
    made = await db.scalar(select(DrukArmyProduct.product_id).where(DrukArmyProduct.code == code))
    found = await db.get(Product, made or await _with_sku(db, code) or 0)
    return KnownProduct(found.id, found.name, made is not None) if found else None


# --- What a ready 3MF holds -----------------------------------------------------------


@dataclass(frozen=True)
class OpenedUp:
    """What the parts of a ready 3MF became in the product, in place of the part that stood for it."""

    product_id: int
    #: That part, when it is still there: nobody has to print it any more. None – it became the only kind of object,
    #: or is gone.
    placeholder_id: int | None
    became: int | None = None
    parts: dict[str, int] = field(default_factory=dict)  # an object's key → its part
    #: A person made the placeholder their own, or deleted it: nothing was written.
    changed: bool = False
    notes: dict[str, list[dict[str, Any]]] = field(default_factory=dict)  # by the variant whose list they are of
    #: The options whose lists have the file no more (None – of the list that names no variant): other files answer for
    #: its parts there, or it only stays in the product as what has left does.
    left: set[int | None] = field(default_factory=set)


async def keep_contents(db: AsyncSession, file_id: int, version: str, held: list[Held] | None) -> None:
    """Remember what stands on the plates of a version; ``held`` None – it does not say. It is of the file, not of
    whose copy was read, and one version is read once."""
    known = select(DrukArmyProductFile).where(DrukArmyProductFile.id == file_id).with_for_update()
    row = await db.scalar(known.execution_options(populate_existing=True))
    if row is None or version in (row.contents or {}):
        return
    if held is None or any(len(one.key) > KEY_MAX for one in held):
        held = []
    row.contents = {**(row.contents or {}), version: [list(one) for one in held]}
    await db.flush()


async def open_up(db: AsyncSession, file_id: int, version: str) -> OpenedUp | None:
    """Put the parts of a ready 3MF, as ``version`` has them, where a part for the whole file stood. Flushes, never
    commits; the orders that hold that part are the caller's. Done before for another order, it says the same again;
    of a version older than the product's the parts are only made sure of.

    None – the product is gone, or that version says nothing. ``ProductBusy`` – as :func:`build`."""
    found = select(DrukArmyProductFile.da_product_id, DrukArmyProduct.product_id).join(
        DrukArmyProduct, DrukArmyProduct.id == DrukArmyProductFile.da_product_id
    )
    known = (await db.execute(found.where(DrukArmyProductFile.id == file_id))).first()
    if known is None or known.product_id is None:
        return None
    await product_gate(db, [known.product_id])
    da = await _own(db, known.da_product_id, known.product_id)
    return await _Opening(db, "en").run(da, file_id, version)


async def _own(db: AsyncSession, da_product_id: int, product_id: int) -> DrukArmyProduct:
    """A code's row for this transaction alone, whose product's gate it holds already."""
    mine = select(DrukArmyProduct).where(DrukArmyProduct.id == da_product_id).with_for_update()
    da = await db.scalar(mine.execution_options(populate_existing=True))
    if da is None or da.product_id != product_id:
        raise ProductBusy("products")
    await lock_configurations(db, product_id)
    return da


# --- An order that follows its list ----------------------------------------------------


@dataclass(frozen=True)
class Followed:
    """The list of an order after the changes its person ticked."""

    loads: list[tuple[DrukArmyProductFile, SpecFile]]  # the files that came into it
    files: dict[int, int]  # ``drukarmy_files.id`` → how many a unit takes; 0 – it has left the list
    contents: dict[int, dict[str, str]]  # as ``Built.contents``
    notes: list[dict[str, Any]]


async def follow(
    db: AsyncSession,
    known: Known,
    da_product_id: int,
    set_key: str,
    order: Followed,
    ticked: Sequence[Change],
    listed: Sequence[SpecFile],
    lang: str,
    user_id: int | None,
) -> Followed:
    """Bring the product, and what was said of it, up to date with what is ticked of a list just read – and with
    nothing else. ``order`` – its list until now, of the variant ``set_key``. The line is the caller's, and so is the
    gate of the product. Flushes, never commits. ``ProductBusy`` – as :func:`build`."""
    da = await _own(db, da_product_id, known.product_id)
    return await _Following(db, lang, user_id).run(da, set_key, order, ticked, listed)


def is_set(row: DrukArmyProductFile) -> bool:
    """A ready 3MF: a file of parts, not one part."""
    return bool(row.printable) and _is_3mf(row.da_name)


def _is_3mf(name: str) -> bool:
    return name.lower().endswith(".3mf")


#: How an order says of a ready 3MF that it is one part of it for now (``DrukArmyTake.contents``): nobody has read the
#: file, or the line could not take its parts just then.
WAITING = ("waits", "held")


def held_in(row: DrukArmyProductFile, version: str) -> tuple[Held, ...] | None:
    """What that version of a ready 3MF holds; None – nobody has read it, nothing – it does not say."""
    said = (row.contents or {}).get(version)
    return None if said is None else tuple(Held(*one) for one in said)


def _newest(row: DrukArmyProductFile) -> str | None:
    """The newest version anybody has read that says what it holds."""
    return max((version for version, held in (row.contents or {}).items() if held), default=None)


def stands_for(row: DrukArmyProductFile, parts: Mapping[int, ProductPart]) -> ProductPart | None:
    """The part that a file counted as one is."""
    return parts.get(row.part_id) or part_index(parts.values()).get(_key(row.library_name))


@dataclass(frozen=True)
class Ready:
    """A ready 3MF of a product, and what the objects in it are."""

    row: DrukArmyProductFile
    parts: Mapping[str, int | None]  # an object's key → its part

    def makes(self, version: str) -> dict[str, int]:
        """How many of each object are on its plates, all of them together."""
        return {held.key: held.copies for held in held_in(self.row, version) or ()}


async def ready_of(db: AsyncSession, product_ids: Iterable[int]) -> dict[int, list[Ready]]:
    """The ready 3MFs of these products that somebody has read."""
    rows = await db.execute(
        select(DrukArmyProduct.product_id, DrukArmyProductFile)
        .join(DrukArmyProduct, DrukArmyProduct.id == DrukArmyProductFile.da_product_id)
        .where(DrukArmyProduct.product_id.in_(sorted(product_ids)), DrukArmyProductFile.contents.is_not(None))
        .order_by(DrukArmyProductFile.id)
    )
    sets = [(product_id, row) for product_id, row in rows if is_set(row)]
    objects: dict[int, dict[str, int | None]] = defaultdict(dict)
    if sets:
        held = select(DrukArmyFilePart).where(DrukArmyFilePart.file_id.in_([row.id for _, row in sets]))
        for found in await db.scalars(held):
            objects[found.file_id][found.key] = found.part_id
    out: dict[int, list[Ready]] = defaultdict(list)
    for product_id, row in sets:
        out[product_id].append(Ready(row, objects[row.id]))
    return out


@dataclass(frozen=True)
class Inside:
    """What stands in a ready 3MF of a list, for a unit."""

    held: list[tuple[str, int, bool]]  # what it is called, how many, and whether a model of the list counts it
    same_as: int | None  # the file before it that holds the same


@dataclass(frozen=True)
class Known:
    """One of DrukArmy's products as BamDude knows it, for whoever counts by a list of its files."""

    product_id: int
    parts: dict[int, ProductPart]
    rows: dict[int, DrukArmyProductFile]
    objects: Mapping[int, Mapping[str, DrukArmyFilePart]]  # of a file without any there are none

    def asked(self, files: Iterable[Sequence[int]], versions: Mapping[int, str]) -> dict[int, int]:
        """How many of each part a unit takes by a list – ``[[drukarmy_files.id, count], …]``. A ready 3MF is what
        its version in ``versions`` holds, and one part when it has none there."""
        out: dict[int, int] = {}
        for number, told in counted(self._listed(files, versions)).items():
            whole, objects = stands_for(self.rows[number], self.parts), self.objects.get(number, {})
            pieces = [(objects[key].part_id, qty) for key, qty in told.objects.items() if key in objects]
            for part_id, qty in [(whole.id if whole else None, told.whole), *pieces]:
                if qty and part_id in self.parts and not self.parts[part_id].ignored:
                    out[part_id] = min(out.get(part_id, 0) + qty, line_config.MAX_COUNT)
        return out

    def inside(self, files: Iterable[Sequence[int]], versions: Mapping[int, str]) -> dict[int, Inside]:
        """What the ready 3MFs with a version in ``versions`` hold. A file the list takes none of says nothing."""
        listed = {file.file_id: file for file in self._listed(files, versions)}
        out = {}
        for number, told in counted(list(listed.values())).items():
            of, held = self.objects.get(number, {}), listed[number].contents or ()
            counts = [(self._called(one, of.get(one.key)), one.copies * listed[number].qty) for one in held]
            if held:
                by_model = [one.key in told.by_model for one in held]
                out[number] = Inside([(*said, by) for said, by in zip(counts, by_model, strict=True)], told.same_as)
        return out

    def object_called(
        self, file_id: int | None, da_name: str, sets: Iterable[int], among: Collection[int]
    ) -> int | None:
        """Which of the parts ``among`` a model is that came into a list: an object of one of the ready 3MFs
        ``sets``."""
        held = {of.part_id for number in sets for of in self.objects.get(number, {}).values()}
        parts = [self.parts[number] for number in sorted(held.intersection(among, self.parts))]
        if _is_3mf(da_name) or not parts:
            return None
        if (row := self.rows.get(file_id)) is not None and (known := stands_for(row, self.parts)) is not None:
            return known.id if known in parts else None
        part = part_called(parts, [_key(_on_disk(*_split(da_name)))])
        return part.id if part is not None else None

    def was(self, files: Iterable[Sequence[int]], versions: Mapping[int, str]) -> list[Was]:
        """The files of an order as it has them, for the list of today to be compared with."""
        out = []
        for number, qty in files:
            if (row := self.rows.get(number)) is None:
                continue
            held, of = held_in(row, versions[number]) if number in versions else None, self.objects.get(number, {})
            made = (
                [self.parts.get(of[one.key].part_id) for one in held if one.key in of]
                if held
                else [stands_for(row, self.parts)]
            )
            parts = [part for part in made if part is not None]
            theirs = bool(parts) and all(typed(part.print_params) for part in parts)
            out.append(
                Was(
                    row.id,
                    row.da_created_at,
                    row.da_name,
                    row.library_name,
                    qty,
                    row.params,
                    keeps_params=theirs or not row.printable,
                    contents=held,
                )
            )
        return out

    def _listed(self, files: Iterable[Sequence[int]], versions: Mapping[int, str]) -> list[Listed]:
        """Without those that have left the list: a model that is asked for no more counts nothing of a 3MF."""
        return [
            _listed(row, qty, held_in(row, versions[number]) if number in versions else None)
            for number, qty in files
            if qty and (row := self.rows.get(number)) is not None and row.printable
        ]

    def _called(self, held: Held, of: DrukArmyFilePart | None) -> str:
        part = self.parts.get(of.part_id) if of is not None else None
        return part.name if part is not None else without_ending(held.name)


async def known(db: AsyncSession, da_product_id: int) -> Known | None:
    """None – it has no product any more."""
    da = await db.get(DrukArmyProduct, da_product_id, populate_existing=True)
    if da is None or da.product_id is None:
        return None
    rows, objects = await _files(db, da.id)
    parts = {part.id: part for part in await _parts(db, da.product_id)}
    return Known(da.product_id, parts, {row.id: row for row in rows}, objects)


async def file(db: AsyncSession, file_id: int) -> DrukArmyProductFile | None:
    return await db.get(DrukArmyProductFile, file_id, populate_existing=True)


async def mark_withdrawn(
    db: AsyncSession,
    da_product_id: int,
    listed: Sequence[SpecFile],
    off: Collection[MadeAs],
    gone: Collection[int] = (),
) -> None:
    """Remember which files of a product DrukArmy took off, by a list just read. ``off`` – what its curator discarded,
    ``gone`` – our numbers of the files that nothing here has a list with any more. One that is listed is there again.
    The library's copies are marked after the commit (``drukarmy_files.retag``). Flushes."""
    mine = select(DrukArmyProductFile).where(DrukArmyProductFile.da_product_id == da_product_id)
    rows = (await db.scalars(mine.order_by(DrukArmyProductFile.id).execution_options(populate_existing=True))).all()
    made = [(row.da_created_at, row.da_name) for row in rows]
    for row, key, now in zip(rows, made, said_now(made, listed), strict=True):
        if now is not None:
            row.withdrawn = False
        elif key in off or row.id in gone:
            row.withdrawn = True
    await db.flush()


async def sets_among(db: AsyncSession, file_ids: Iterable[int]) -> set[int]:
    """Which of these files are ready 3MFs."""
    rows = await db.scalars(select(DrukArmyProductFile).where(DrukArmyProductFile.id.in_(sorted(file_ids))))
    return {row.id for row in rows if is_set(row)}


async def _files(
    db: AsyncSession, da_product_id: int
) -> tuple[list[DrukArmyProductFile], defaultdict[int, dict[str, DrukArmyFilePart]]]:
    """The files of a product, and what the objects of its ready 3MFs are."""
    now = {"populate_existing": True}
    mine = select(DrukArmyProductFile).where(DrukArmyProductFile.da_product_id == da_product_id)
    rows = list(await db.scalars(mine.order_by(DrukArmyProductFile.id).execution_options(**now)))
    objects = defaultdict(dict)
    held = select(DrukArmyFilePart).where(DrukArmyFilePart.file_id.in_([row.id for row in rows]))
    for found in await db.scalars(held.order_by(DrukArmyFilePart.id).execution_options(**now)):
        objects[found.file_id][found.key] = found
    return rows, objects


def _listed(row: DrukArmyProductFile, qty: int, held: tuple[Held, ...] | None) -> Listed:
    return Listed(row.id, qty, frozenset() if is_set(row) else frozenset({row.da_name, row.library_name}), held or None)


# --- What a list of files makes of a product ---------------------------------------------


@dataclass(frozen=True)
class _Asked:
    """A file of a list."""

    row: DrukArmyProductFile
    qty: int
    params: Stored
    title: str | None = None


@dataclass(frozen=True)
class _Piece:
    """What of a file is one part: the file itself, or an object on the plates of a ready 3MF."""

    row: DrukArmyProductFile
    of: DrukArmyProductFile | DrukArmyFilePart  # it keeps the part, and how many were last said
    qty: int
    key: str
    name: str
    title: str
    params: Stored
    #: Who answers for the same part in this list, when it is not this object.
    like: DrukArmyProductFile | DrukArmyFilePart | None = None
    told: bool = True  # its parameters are what DrukArmy says now

    @property
    def whole(self) -> bool:
        return self.of is self.row


class _Kit:
    """A product as one of DrukArmy's variants takes it, and what a list of files makes of it."""

    da: DrukArmyProduct
    product_id: int
    parts: dict[int, ProductPart]
    rows: list[DrukArmyProductFile]
    objects: dict[int, dict[str, DrukArmyFilePart]]
    ours: set[int]
    standing: set[int]  # the parts that made the product until now
    chosen: set[int]

    def __init__(self, db: AsyncSession, lang: str) -> None:
        self.db, self.lang = db, lang if lang in _GROUP else "en"
        self.key = ""  # "" – the list names no variant
        self.variant: str | None = None  # and what it is called
        self.group: ProductVariantGroup | None = None
        self.option: int | None = None
        self.shared = False  # the option is a variant of another code as well
        self.base: dict[int, int] = {}  # group → option: what the code's SKU names in a person's product
        self.by_name: set[int] = set()  # a person's parts that this list was the first to know by a file's name
        self.wanted: dict[int, int] = {}  # part → how many the list needs for a unit
        self.notes: list[dict[str, Any]] = []
        self.theirs = False  # the kit was here before DrukArmy's: it is compared with the list and never written
        self.first = False  # a list without a variant that the product itself is made of
        self.contents: dict[int, tuple[Held, ...]] = {}  # of the ready 3MFs that are taken by their parts
        #: What only the line is of: 3MFs of a version older than what the product has of them already, and files its
        #: list has no more.
        self.behind: set[int] = set()
        #: What is not asked now, and still says how many of a part there are: by what was said of it last.
        self.stands: list[tuple[DrukArmyProductFile, DrukArmyProductFile | DrukArmyFilePart]] = []
        #: 3MFs whose parts came into the product in place of the one it stood in its kit as.
        self.opened: set[int] = set()
        self.typed: Stored = None  # a person's parameters for every part made here
        self.on_plates: set[str] | None = None  # what the product's other 3MFs hold

    async def _load(self) -> None:
        self.parts = {part.id: part for part in await _parts(self.db, self.product_id)}
        self.rows, self.objects = await _files(self.db, self.da.id)
        self.ours = {of.part_id for _, of in self._told()} & self.parts.keys()
        self.standing = {
            part.id
            for part in self.parts.values()
            if part.id in self.ours or (self.da.adopted and part.kind == "printed" and not part.ignored)
        }

    def _told(self) -> Iterable[tuple[DrukArmyProductFile, DrukArmyProductFile | DrukArmyFilePart]]:
        """Everything a part and its count are said of, each with its file."""
        for row in self.rows:
            yield row, row
            yield from ((row, of) for of in self.objects[row.id].values())

    def _says(self, row: DrukArmyProductFile, of: DrukArmyProductFile | DrukArmyFilePart) -> bool:
        """This variant's list had it, and the product was told so."""
        return self.key in (of.counts or {}) and not (of is row and self._is_beside(row))

    def _list(self) -> list[int] | None:
        """The files of this variant's list, as they stand in it. None – of one made before BamDude kept it."""
        listed = (self.da.lists or {}).get(self.key)
        return None if listed is None else [int(number) for number, (_, left) in listed.items() if not left]

    def _is_list(self, files: Iterable[int], said: Collection[int]) -> None:
        """What the list has from now on. ``said`` – the files whose printing DrukArmy's word is taken of now."""
        lists = self.da.lists or {}
        was = lists.get(self.key) or {}
        now = 1 + max((when for listed in lists.values() for known in listed.values() for when in known), default=1)
        listed = {str(number): [now if number in said else was.get(str(number), (1, 0))[0], 0] for number in files}
        gone = {number: [at, left or now] for number, (at, left) in was.items() if number not in listed}
        self.da.lists = {**lists, self.key: listed | gone}

    def _gone(self) -> set[int]:
        """The files that list has no more, though the product has as many as was said of them last."""
        listed = self._list()
        return set() if listed is None else {row.id for row in self.rows if self.key in (row.counts or {})} - {*listed}

    @staticmethod
    def _is_dropped(row: DrukArmyProductFile, of: DrukArmyProductFile | DrukArmyFilePart) -> bool:
        """An object the newest version of its 3MF has no more."""
        newest = _newest(row)
        return of is not row and newest is not None and of.key not in {one.key for one in held_in(row, newest)}

    def _last(self, part_id: int) -> int | None:
        """How many of the part this variant's list had the last time; None – it had none."""
        said = [of.counts[self.key] for row, of in self._told() if of.part_id == part_id and self._says(row, of)]
        return sum(said) if said else None

    def _stood(self, part_id: int) -> int:
        """How many of the part what is not asked now makes."""
        return sum(of.counts[self.key] for _, of in self.stands if of.part_id == part_id)

    def _named_by_sku(self, groups: Iterable[ProductVariantGroup]) -> dict[int, int]:
        named = self.da.sku_options or () if self.da.adopted else ()
        return {group.id: option.id for group in groups for option in group.options if option.id in named}

    async def _choices(self) -> dict[int, int]:
        """The options the line takes, and with them what is in its kit."""
        if self.group is not None:
            self.base.pop(self.group.id, None)  # the request says it itself
        choices = {**self.base, **({self.group.id: self.option} if self.group else {})}
        defaults = (await default_options(self.db, [self.product_id]))[self.product_id]
        self.chosen = set({**defaults, **choices}.values())
        return choices

    async def _stand_in(self, key: str) -> bool:
        """Look at the product as the variant ``key`` takes it; False – its option is no more."""
        self.key, self.variant, self.group, self.option = key, None, None, None
        self.shared, self.theirs, self.wanted, self.notes, self.by_name = False, False, {}, [], set()
        groups = await product_variants.groups(self.db, self.product_id)
        self.base = self._named_by_sku(groups)
        variant = await self.db.scalar(
            select(DrukArmyVariant).where(DrukArmyVariant.da_product_id == self.da.id, DrukArmyVariant.set_key == key)
        )
        for group in groups:
            for option in group.options:
                if variant is not None and option.id == variant.option_id:
                    self.group, self.option = group, option.id
                    self.variant = option.name if key else None
        if self.group is None and key:
            return False
        if self.group is not None:
            self.shared, self.theirs = await self._is_shared(self.option), variant.adopted
        await self._choices()
        return True

    async def _is_shared(self, option_id: int) -> bool:
        return any(other.da_product_id != self.da.id for other in await self._variants_at(option_id))

    async def _variants_at(self, option_id: int) -> Sequence[DrukArmyVariant]:
        return (await self.db.scalars(select(DrukArmyVariant).where(DrukArmyVariant.option_id == option_id))).all()

    def _ours_in_full(self) -> list[int]:
        """The variant with the options its SKU stands on: other combinations of the product are not it."""
        return [*(option for group, option in self.base.items() if group != self.group.id), self.option]

    def _bound_to(self) -> list[int]:
        """What a part of this list is written for. An option BamDude has added is in no kit but the code's
        own. Where another code has it too, or the list is of a person's options alone, their other
        combinations have kits already, so the part is for the very one the line takes."""
        if self.shared or (self.option is None and self.da.adopted):
            return sorted(self.chosen)
        return self._ours_in_full() if self.option is not None else []

    # --- what its files make of it --------------------------------------------------------

    async def _take_parts(self, pieces: Sequence[_Piece]) -> None:
        """Every part these make, its count and its print parameters. Of the rest of the list the last word stands
        (``self.stands``). What is ``self.behind`` is asked by the line alone: the product is of a newer version."""
        now = {id(piece.of) for piece in pieces if not piece.qty or piece.row.id not in self.behind}
        self.stands = [(row, of) for row, of in self.stands if self._says(row, of) and id(of) not in now]
        by_key = part_index(self.parts.values())
        made: set[int] = set()
        self.answers: dict[int, list[_Piece]] = defaultdict(list)
        for piece in pieces:
            if not piece.qty:
                continue
            part = self._part_of(piece, by_key)
            if part is None:
                part = await self._make_part(piece)
                made.add(part.id)
                if self.theirs and piece.row.id not in self.opened:
                    self._note("part_new_zero", piece, theirs=piece.qty)
                elif self.da.adopted and self.standing:
                    self._note("part_new", piece)
            elif piece.told and part.id not in made:
                if part.id not in self.answers:  # of several files of one part the first says how it is printed
                    self._take_params(part, piece)
                elif piece.whole and typed(part.print_params) and own(piece.params) != last_said(part.print_params):
                    self._tell_params(part, piece)  # a person's word is held against each
            piece.of.part_id = part.id
            self._learn(part, piece)
            self.answers[part.id].append(piece)
        by_model = self._left_to_models()
        self.stands = [(row, of) for row, of in self.stands if of not in by_model]
        for part_id, answers in self.answers.items():
            part, asks = self.parts[part_id], sum(piece.qty for piece in answers)
            if part.ignored:  # a person said it is no part of the product, and no line may want it
                self._note("count_kept", answers[0], ours=0, theirs=min(asks, line_config.MAX_COUNT))
                continue
            self.wanted[part_id] = min(asks, line_config.MAX_COUNT)
            told = self._new(part_id)
            if told:  # else what the product has of the file is of another version
                asks = sum(piece.qty for piece in told if piece.of not in by_model)
                await self._settle(part, asks, told[0], is_new=part_id in made)
        for piece in pieces:
            if piece.qty:
                if piece.row.id not in self.behind:
                    piece.of.counts = {**(piece.of.counts or {}), self.key: piece.qty}
            else:
                if piece.of.part_id not in self.parts:
                    piece.of.part_id = piece.like.part_id if piece.like else None
                    if (part := self.parts.get(piece.of.part_id)) is not None:
                        self._learn(part, piece)
                self._leave(piece.of, said=True)
        for of in by_model:
            of.counts = {**(of.counts or {}), self.key: 0}

    def _left_to_models(self) -> list[DrukArmyFilePart]:
        """The objects a model of the product's list counts, though the order's list has them without it."""
        told = [(piece.row, piece.of) for pieces in self.answers.values() for piece in pieces]
        known = [(row, of) for row, of in told if row.id not in self.behind]
        known += [(row, of) for row, of in self.stands if of.part_id in self.answers and of.counts[self.key]]
        models = [row for row, of in known if of is row and not is_set(row)]
        return [
            of
            for row, of in known
            if of is not row
            and any(
                model.part_id == of.part_id and is_its_model((model.da_name, model.library_name), of.key)
                for model in models
            )
        ]

    def _new(self, part_id: int) -> list[_Piece]:
        """What says anew how many of the part the product has."""
        return [
            piece
            for piece in self.answers.get(part_id, ())
            if piece.row.id not in self.behind and not (piece.whole and self._is_beside(piece.row))
        ]

    async def _settle(self, part: ProductPart, asks: int, piece: _Piece, *, is_new: bool = False) -> None:
        """The part's count in the product, where the list may say it. ``piece`` – whose name stands beside a word."""
        others = self._stood(part.id)
        total = min(asks + others, line_config.MAX_COUNT)
        opened = piece.row.id in self.opened
        is_its = opened or self.first
        if is_new:
            if opened or (not self.theirs and (self.key or self.first)):
                await self._write(part, {*_options(part), *self._bound_to()}, {}, general=total)
        elif self.theirs:
            self._compare(part, total, piece)
        elif self.key or (is_its and self.group is not None):  # the first list of no variant is an option's as well
            await self._take_count(part, total, self._last(part.id), piece)
        elif is_its and (_is_our_zero(part) or self._is_said(part, others) or await self._is_seeded(part)):
            await self._write(part, {*_options(part), *self._bound_to()}, {}, general=total)
        elif self.da.adopted:
            self._compare(part, total, piece)

    def _gone_from(self, row: DrukArmyProductFile) -> list[DrukArmyFilePart]:
        """What the list had of a 3MF that its version now has not."""
        there = {held.key for held in self.contents.get(row.id, ())}
        if row.id in self.behind:
            return []
        return [of for key, of in self.objects[row.id].items() if key not in there and self.key in (of.counts or {})]

    async def _let_go(self, gone: Iterable[DrukArmyProductFile | DrukArmyFilePart]) -> None:
        """The list has none of these any more. Of a part that others of its files still make there are as many as
        they say."""
        gone = list(gone)
        self.stands = [(row, of) for row, of in self.stands if not any(of is left for left in gone)]
        for part_id in dict.fromkeys(of.part_id for of in gone):
            others = ((row, of) for row, of in self.stands if of.part_id == part_id and of.counts[self.key])
            row, of = next(others, (None, None))
            part = self.parts.get(part_id)
            if part is not None and of is not None and not part.ignored and not self._new(part_id):
                name = row.library_name if of is row else of.key
                await self._settle(part, 0, _Piece(row, of, of.counts[self.key], name, name, name, None))
        for of in gone:
            self._leave(of)

    def _pieces(self, asked: Sequence[_Asked]) -> list[_Piece]:
        """The files that are one part, then the objects of the others: a model comes before what it stands for."""
        printed = [entry for entry in asked if entry.row.printable]
        told = counted([_listed(entry.row, entry.qty, self.contents.get(entry.row.id)) for entry in printed])
        files = {entry.row.id: entry for entry in printed}
        wholes, objects = [], []
        for number, entry in files.items():
            row, count, held = entry.row, told[number], self.contents.get(number, ())
            if not held:
                title = entry.title or row.library_name.rpartition(".")[0] or row.library_name
                key = _key(row.library_name)
                wholes.append(_Piece(row, row, count.whole, key, row.library_name, title, entry.params))
            alone = sum(one.copies for one in held) == 1
            params = entry.params if alone else without_estimate(entry.params)
            for one in held:
                of = self._object(row, one.key)
                like = self.objects[count.same_as][one.key] if count.same_as is not None else None
                if (model := count.by_model.get(one.key)) is not None:
                    like = files[model].row
                    if like.part_id not in self.parts and of.part_id in self.parts:
                        self._is_of(like, self.parts[of.part_id])  # the model came into the list after the set
                title = without_ending(one.name)
                objects.append(_Piece(row, of, count.objects.get(one.key, 0), one.key, one.name, title, params, like))
        return wholes + objects

    def _object(self, row: DrukArmyProductFile, key: str) -> DrukArmyFilePart:
        found = self.objects[row.id].get(key)
        if found is None:
            found = self.objects[row.id][key] = DrukArmyFilePart(file_id=row.id, key=key)
            self.db.add(found)
        return found

    def _part_of(self, piece: _Piece, by_key: dict[str, ProductPart]) -> ProductPart | None:
        if piece.of.part_id in self.parts:
            return self.parts[piece.of.part_id]
        if piece.whole:  # a part deleted here and made again by hand under the file's name is the file's part
            return by_key.get(piece.key)  # as ``stands_for`` has it
        standing = {row.part_id for row in self.rows if is_set(row)}
        part = part_called(
            [
                part
                for part in self.parts.values()
                if part.kind == "printed" and not (part.auto and part.id in standing)
            ],
            [piece.key],
        )
        if part is not None and self.da.adopted and part.id not in self.ours:
            self.by_name.add(part.id)
        return part

    def _is_of(self, model: DrukArmyProductFile, part: ProductPart) -> None:
        """The part was here before its model: what is printed of the model counts for it."""
        model.part_id = part.id
        if (key := _key(model.library_name)) not in part_index(self.parts.values()):
            part.aliases = [*(part.aliases or [part.name_key]), key]

    def _learn(self, part: ProductPart, piece: _Piece) -> None:
        """What is cut from the 3MF is counted by the names of its objects."""
        if not piece.whole and piece.key not in part_index(self.parts.values()):
            part.aliases = [*(part.aliases or [part.name_key]), piece.key]

    def _is_beside(self, row: DrukArmyProductFile) -> bool:
        """The file stands as one part though the product has its parts: of a version read before."""
        return bool(self.objects[row.id]) and is_set(row)

    def _leave(self, of: DrukArmyProductFile | DrukArmyFilePart, *, said: bool = False) -> None:
        """The list has none of it: none in the line. What the product has stays, so it is still what was said
        last – unless another file answers for the part now. ``said`` – the list does have it, only by another."""
        if of.part_id in self.parts:
            self.wanted.setdefault(of.part_id, 0)
        answered = self._new(of.part_id) or self._stood(of.part_id)
        if answered or (said and self.key not in (of.counts or {})):
            of.counts = {**(of.counts or {}), self.key: 0}

    async def _make_part(self, piece: _Piece) -> ProductPart:
        """It stands in no kit yet."""
        part = ProductPart(
            product_id=self.product_id,
            kind="printed",
            name=_apart(
                piece.title,
                f"{self.variant} – {piece.title}" if self.variant else piece.title,
                _is_free({variant_key(other.name) for other in self.parts.values()}),
                lambda text, number: f"{text[: _NAME_LENGTH - len(number)]}{number}",
            ),
            name_key=piece.key,
            qty_per_unit=0,
            aliases=[piece.key],
            auto=True,
            sort_order=max((other.sort_order for other in self.parts.values()), default=-1) + 1,
            option_links=[],
            print_params=self.typed or piece.params,
        )
        self.db.add(part)
        await self.db.flush()
        self.parts[part.id] = part
        return part

    def _is_said(self, part: ProductPart, others: int) -> bool:
        """The product has as many of it as the files read before said, so this one adds to them."""
        return bool(others) and not part.own_counts and dict(self._kit([part])).get(part) == others

    async def _is_seeded(self, part: ProductPart) -> bool:
        """BamDude made it of a 3MF's plates before it could read them for the product (``product_sync``): as many
        as stand there, in every variant. When a 3MF of a person's holds it too, whose it is nobody can tell."""
        if self.da.adopted or not part.auto or part.option_links or part.id in self.ours:
            return False
        if self.on_plates is None:
            copies = (
                select(DrukArmyFileCopy.library_file_id)
                .join(DrukArmyProductFile, DrukArmyProductFile.id == DrukArmyFileCopy.file_id)
                .where(DrukArmyProductFile.da_product_id == self.da.id, DrukArmyFileCopy.library_file_id.is_not(None))
            )
            plates = await self.db.execute(
                select(ProductPlate.plate_index, LibraryFile.file_metadata)
                .join(LibraryFile, LibraryFile.id == ProductPlate.library_file_id)
                .where(ProductPlate.product_id == self.product_id, ProductPlate.library_file_id.not_in(copies))
            )
            self.on_plates = {key for index, meta in plates for key in plate_key_counts(meta, index)[0]}
        return known_by(part).isdisjoint(self.on_plates)

    def _placeholder(self, row: DrukArmyProductFile) -> ProductPart | None:
        """The part for the whole of a ready 3MF, unless it became one of its objects."""
        part = stands_for(row, self.parts)
        return None if part is None or part.id in {of.part_id for of in self.objects[row.id].values()} else part

    async def _is_persons(self, part: ProductPart, row: DrukArmyProductFile) -> bool:
        """The part for a whole 3MF is no more the one BamDude made: renamed, recounted, merged, on a shelf, or
        an order printing extras holds its count."""
        if not part.auto or known_by(part) != {_key(row.library_name)}:
            return True
        if any(of is not row and of.part_id == part.id for _, of in self._told()):
            return True
        if await self.db.scalar(select(exists().where(ProductPartStockMovement.product_part_id == part.id))):
            return True
        try:
            await line_config.ensure_no_extra_snapshot(self.db, self.product_id, [part.id])
        except line_config.LineConfigError:
            return True
        return False

    async def _take_count(self, part: ProductPart, total: int, last: int | None, piece: _Piece) -> None:
        """A part the product already has, in this variant's list. ``last`` – what the list said the
        last time; None – this variant did not have it, and 0 is no more of it: another file answered."""
        bound = part.bound.get(self.group.id, frozenset())  # none – a person put it in every variant
        joins = not last and bound and self.option not in bound
        if _is_our_zero(part) or await self._is_seeded(part):
            await self._write(part, {*_options(part), *self._bound_to()}, {}, general=total)
        elif (
            standard_per(part)
            and (joins or (self.option in bound and self._stands(part) == last))
            and self._is_apart(part)
        ):
            own = {option: qty for option, qty in part.own_counts.items() if option != self.option}
            if total != standard_per(part) and not self._counts_elsewhere(part):
                own[self.option] = total
            await self._write(part, {*_options(part), self.option}, own)
            if (
                joins
                and part.id in self.by_name
                and self.group.id != self.da.group_id
                and self.option in _options(part)
            ):
                self._note("part_joined", piece)  # it was a part of other variants only, and may be another model
        self._compare(part, total, piece)

    def _compare(self, part: ProductPart, total: int, piece: _Piece) -> None:
        ours = dict(self._kit([part])).get(part, 0)
        if ours != total:
            self._note("count_kept", piece, ours=ours, theirs=total)

    def _kit(self, parts: Iterable[ProductPart]) -> Composition:
        """How many of these the product itself puts into a unit of the line."""
        return composition(list(parts), "product", self.chosen, {})

    def _stands(self, part: ProductPart) -> int:
        """How many of the part a unit of this variant takes by the product."""
        bound = part.bound.get(self.group.id)
        return standard_per(part, {self.option}) if bound is None or self.option in bound else 0

    def _is_apart(self, part: ProductPart) -> bool:
        """Written into this option, the part stays out of what another code has under it."""
        apart = [part.bound.get(group) == {option} for group, option in self.base.items()]
        return not self.shared or (bool(apart) and all(apart))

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
                await line_config.ensure_no_extra_snapshot(self.db, self.product_id, [part.id])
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

    def _take_params(self, part: ProductPart, piece: _Piece) -> None:
        """The print parameters, until a person writes their own: then they are told when DrukArmy says another thing.
        Whose they are and what was said last the part itself remembers, whatever file it was of then."""
        if not typed(part.print_params):
            part.print_params = piece.params
        elif own(piece.params) != last_said(part.print_params):
            self._tell_params(part, piece)
            part.print_params = when_told(part.print_params, own(piece.params))

    def _tell_params(self, part: ProductPart, piece: _Piece) -> None:
        ours, theirs = own(part.print_params), own(piece.params)
        if ours != theirs and not self._has_said(piece):
            differ = sorted(name for name in ours.keys() | theirs.keys() if ours.get(name) != theirs.get(name))
            self._note(
                "params_kept",
                piece,
                ours={name: ours.get(name) for name in differ},
                theirs={name: theirs.get(name) for name in differ},
            )

    def _has_said(self, piece: _Piece) -> bool:
        """This list's file said the same the last time: another file of the part asks for something else."""
        return bool((piece.of.counts or {}).get(self.key)) and own(piece.row.params) == own(piece.params)

    def _note(self, code: str, of: DrukArmyProductFile | _Piece, **more: Any) -> None:
        name = of.library_name if isinstance(of, DrukArmyProductFile) else of.name
        self.notes.append({"code": code, "file": name, **more})


class _ByList(_Kit):
    """A product by a list of files just read. ``user_id`` – whose copies its ready 3MFs are taken by."""

    def __init__(self, db: AsyncSession, lang: str, user_id: int | None) -> None:
        super().__init__(db, lang)
        self.user_id = user_id
        self.versions: dict[int, dict[str, str]] = {}

    async def _listed(
        self, files: Sequence[SpecFile], among: Sequence[SpecFile] | None = None
    ) -> list[tuple[DrukArmyProductFile, SpecFile]]:
        """Each file with its row, a new one where DrukArmy has a new file. ``among`` – the whole list, when these are
        only some of it."""
        known = any(self.key in (row.counts or {}) for row in self.rows)
        among = files if among is None else among
        names = {(file.created_at, file.da_name) for file in among}
        called, taken = set(part_index(self.parts.values())), {_key(row.library_name) for row in self.rows}
        found = []
        for file in files:
            row = self._row_of(file, among, names)
            part = None
            is_model = file.printable and not _is_3mf(file.da_name)  # a set is known by its objects
            if is_model and (row is None or stands_for(row, self.parts) is None):
                here = {one.part_id for other in among if (one := self._row_of(other, among, names)) is not None}
                part = self._part_of_model(file.da_name, here)
            if row is None:
                name = self._library_name(file.da_name, taken | (called - (known_by(part) if part else set())))
                taken.add(_key(name))
                row = DrukArmyProductFile(da_product_id=self.da.id, da_created_at=file.created_at, library_name=name)
                self.db.add(row)
                self.rows.append(row)
            if part is not None:
                self._is_of(row, part)
                if self.da.adopted:
                    self.by_name.add(part.id)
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
        stem, tail = _split(name)
        lead = f"{self.variant.replace(': ', ' – ')} – {stem}" if self.variant else stem
        return _apart(
            stem, lead, lambda made: _key(made) not in taken, lambda text, number: _on_disk(text, f"{number}{tail}")
        )

    def _part_of_model(self, da_name: str, here: Collection[int | None]) -> ProductPart | None:
        """The part this very file is of already: an object of a ready 3MF this variant's list has or had – the
        curator gives its model as well, or in its place – or the one a person made of it, under its name or the one
        the file has when it is saved from DrukArmy's site. A part answers to one file of a list (``here`` – the parts
        that the models of this one are), a person's to one of all the product's; of several that fit none is
        guessed."""
        held = {of.part_id for row, of in self._told() if of is not row and self.key in (of.counts or {})}
        answered = {row.part_id for row in self.rows}
        free = [
            part
            for part in self.parts.values()
            if part.kind == "printed"
            and (part.id not in here if part.id in held else self.da.adopted and part.id not in answered)
        ]
        return part_called(free, [_key(_on_disk(*_split(da_name)))])

    async def _read_contents(self, listed: list[tuple[DrukArmyProductFile, SpecFile]]) -> None:
        """Which version of each ready 3MF the order is made of – the copy its taker has, else the newest – and
        whether anybody has read it."""
        sets = {row.id: (row, file) for row, file in listed if is_set(row)}
        copies = select(DrukArmyFileCopy.file_id, DrukArmyFileCopy.da_updated_at).where(
            DrukArmyFileCopy.file_id.in_(sets),
            DrukArmyFileCopy.user_id == self.user_id,
            DrukArmyFileCopy.state == "ready",
            DrukArmyFileCopy.library_file_id.is_not(None),
            DrukArmyFileCopy.da_updated_at.is_not(None),
        )
        theirs = dict((await self.db.execute(copies)).tuples().all()) if sets else {}
        for number, (row, file) in sets.items():
            version = version_key(theirs.get(number) or file.updated_at)
            held, stands = held_in(row, version), self._placeholder(row) if row.part_id in self.parts else None
            if stands is not None and await self._is_persons(stands, row):
                became = "changed"
            elif held is None:
                became = "waits"
            elif not held:
                became = "unread"
            else:
                became = "parts"
                self.contents[number] = held
                if self._is_behind(row, version):
                    self.behind.add(number)
                if stands is not None and dict(self._kit([stands])).get(stands):
                    self.opened.add(number)  # an order still has it: ``open_up`` takes it away there
                    await self._write(stands, _options(stands), {}, general=0)
            self.versions[number] = {"at": version, "is": became}

    def _is_behind(self, row: DrukArmyProductFile, version: str) -> bool:
        """The product has what this variant takes of the file, by a newer version that holds something else."""
        newest = _newest(row)
        return (
            version < newest
            and {*held_in(row, version)} != {*held_in(row, newest)}
            and any(self.key in (of.counts or {}) for of in self.objects[row.id].values())
        )


class _Build(_ByList):
    """A take's product, brought up to date with what its request asks for."""

    product: Product

    def __init__(
        self, db: AsyncSession, facts: TakeFacts, lang: str, separate_product: bool, user_id: int | None
    ) -> None:
        super().__init__(db, lang, user_id)
        self.facts = facts
        self.separate = separate_product  # asked for, though another product has the SKU
        self.key = set_key(facts.options)  # "" – the request names no variant
        self.variant = self.key and (variant_name(facts.options, self.lang) or facts.variant_sku or "?")
        self.loose: set[int] = set()  # parts that could not be bound to «no variant»

    async def run(self, files: Sequence[SpecFile] | None) -> Built:
        db = self.db
        self.da, known = await _claim(db, self.facts.code, self.separate)
        created = await self._open_product(known)
        self.product_id = self.product.id
        await self._load()
        self.first = not self.ours
        da_variant = await self._choose()
        choices = await self._choices()
        if da_variant is not None:
            self.theirs = bool(self.standing) and da_variant.adopted
        else:
            kit = [part.id for part, _ in self._kit(self.parts.values())]
            self.theirs = self.da.adopted and not self.standing.isdisjoint(kit)
        listed = await self._listed(files or ())
        if files is None:
            self.notes.append({"code": "files_closed"})
        else:
            await self._read_contents(listed)
            said = dict.fromkeys(row.id for row, _ in listed)
            self._is_list(said, said)
            asked = [_Asked(row, file.qty, file.params, in_language(file.title, self.lang)) for row, file in listed]
            behind = [(row, of) for row, of in self._told() if row.id in self.behind]
            self.stands = [(row, of) for row, of in behind if not self._is_dropped(row, of)]
            await self._take_parts(self._pieces(asked))
            for row in dict.fromkeys(row for row, _ in listed):
                for of in self._gone_from(row):
                    if row.id in self.contents and of.counts[self.key]:
                        self._note("file_left", _Piece(row, of, 0, of.key, of.key, of.key, None))
                    self._leave(of)
                if row.id in self.behind:  # what only a newer version has is in the product, and not in this order
                    there = {held.key for held in self.contents[row.id]}
                    newer = {of.part_id for key, of in self.objects[row.id].items() if key not in there}
                    self.wanted = dict.fromkeys(newer & self.parts.keys(), 0) | self.wanted
            units: dict[int, int] = defaultdict(int)  # one file may be listed twice
            for row, file in listed:
                units[row.id] += file.qty
                row.counts, row.params = {**(row.counts or {}), self.key: units[row.id]}, file.params
            self._leave_out({row.id for row, _ in listed})
            self._leave_out_unlisted([file for _, file in listed])
        for part_id in self.loose - self.wanted.keys():
            self.wanted[part_id] = 0
        await db.flush()
        part_images.mark_changed(db, [self.product.id])
        return Built(
            self.product,
            self.da,
            da_variant if self.key else None,
            created,
            choices,
            self._for_the_line(),
            listed,
            self.notes,
            self.versions,
        )

    # --- the product and its variant -------------------------------------------------

    async def _open_product(self, known: int | None) -> bool:
        db, facts = self.db, self.facts
        product = await db.get(Product, known, populate_existing=True) if known else None
        if product is not None:
            self.product = product
            await lock_configurations(db, product.id)
            if self.da.product_id is None:
                self.da.product_id, self.da.group_id, self.da.adopted = product.id, None, True
                await db.flush()
                self.notes.append({"code": "product_joined", "theirs": facts.code})
            if self.da.adopted:
                rows = (await product_skus.load(db, [product.id]))[product.id]
                sku = next((row for row in rows if sku_key(row.sku) == sku_key(facts.code)), None)
                if sku is not None:
                    self.da.sku_options = sorted(sku.options)
                self.base = self._named_by_sku(await product_variants.groups(db, product.id))
            return False
        self.product = product = Product(
            name=(in_language(facts.name, self.lang) or facts.code)[:_NAME_LENGTH],
            description=in_language(facts.description, self.lang),
            status="draft",
        )
        db.add(product)
        await db.flush()
        self.da.product_id, self.da.group_id, self.da.adopted = product.id, None, False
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
        self.group = await self._group(groups)
        if self.group is None and not self.key:
            return None
        row = await self._variant_row(self.key)
        name = self.variant or _NO_VARIANT[self.lang]
        if self.group is None:
            await self._open_group(groups, name)
            option = self.group.options[-1]
        else:
            option = next((option for option in self.group.options if option.id == row.option_id), None)
            if option is None:
                words = {variant_key(name)}
                if self.group.id != self.da.group_id:
                    (value,) = self.facts.options
                    name = variant_name([DrukArmyOption(name=DrukArmyText(), value=value.value)], self.lang) or name
                    words = value_words(value)
                option = await self._called(words)
                if option is not None:
                    here = [other.adopted for other in await self._variants_at(option.id)]
                    # BamDude made it, for another code of the product? Then it is no person's.
                    row.option_id, row.adopted = option.id, bool(self.standing) and all(here)
                    await db.flush()
            if option is not None:
                self.option = option.id
                self.shared = await self._is_shared(option.id)
                return row
            name = _option_name(name, self.group.options)
            await product_variants.add_option(db, product.id, self.group.id, name)
            groups = await product_variants.groups(db, product.id)
            self.group = next(group for group in groups if group.id == self.group.id)
            option = next(option for option in self.group.options if option.name == name)
        self.option = row.option_id = option.id
        row.adopted = False
        await db.flush()
        sku = self.key and self.facts.variant_sku
        if sku and len(sku) <= ProductSku.sku.type.length and sku_key(sku) != sku_key(self.facts.code):
            await self._name_sku(sku, lambda: product_skus.create(db, product.id, sku, self._ours_in_full()))
        return row

    async def _called(self, words: set[str]) -> ProductVariantOption | None:
        """The group's option of that name, unless it is another variant of this very code."""
        for option in self.group.options:
            if variant_key(option.name) in words and all(
                other.da_product_id != self.da.id for other in await self._variants_at(option.id)
            ):
                return option
        return None

    async def _group(self, groups: Sequence[ProductVariantGroup]) -> ProductVariantGroup | None:
        """The one the variant is in already, the person's own for its trait, BamDude's – the first there is."""
        ours = next((group for group in groups if group.id == self.da.group_id), None)
        linked = await self.db.scalar(
            select(DrukArmyVariant.option_id).where(
                DrukArmyVariant.da_product_id == self.da.id, DrukArmyVariant.set_key == self.key
            )
        )
        there = next((group for group in groups if linked in {option.id for option in group.options}), None)
        if there is not None or not self.key or not self.da.adopted:
            return there or ours
        return await self._persons_group(groups) or ours

    async def _persons_group(self, groups: Sequence[ProductVariantGroup]) -> ProductVariantGroup | None:
        """The person's own group for the trait DrukArmy's variant differs by. Of several traits none is
        guessed: DrukArmy lists the files of the whole variant."""
        if len(self.facts.options) != 1:
            return None
        trait = trait_names(self.facts.options[0].name.model_dump())
        named = [group for group in groups if bare_name(group.name) in trait]
        if len(named) == 1:
            return named[0]
        # Renamed since? Then the variants that are linked already show it.
        rows = await self.db.scalars(
            select(DrukArmyVariant).where(
                DrukArmyVariant.da_product_id == self.da.id, DrukArmyVariant.option_id.is_not(None)
            )
        )
        there = {
            row.option_id for row in rows if len(row.options or ()) == 1 and trait_names(row.options[0]["name"]) & trait
        }
        return next((group for group in groups if there & {option.id for option in group.options}), None)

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
        unbound part would be in every one. A part a person added to DrukArmy's product stays as it is."""
        taken = {variant_key(group.name) for group in groups}
        options = [name]
        if self.standing:
            options = [_NO_VARIANT[self.lang], _apart(name, name, _is_free({variant_key(_NO_VARIANT[self.lang])}))]
        self.group = await product_variants.create_group(
            self.db, self.product.id, _apart(*_GROUP[self.lang], _is_free(taken)), options
        )
        self.da.group_id = self.group.id
        await self.db.flush()
        if not self.standing:
            return
        none = await self._variant_row("")
        # The parts a person's product had make it theirs, also those that are DrukArmy's files; what BamDude made
        # does not.
        ours = {part_id for part_id in self.ours if self.parts[part_id].auto}
        none.option_id, none.adopted = self.group.options[0].id, self.da.adopted and bool(self.standing - ours)
        await self.db.flush()
        for part in [self.parts[part_id] for part_id in sorted(self.standing)]:
            if not _is_our_zero(part) and not await self._bind(part, {*_options(part), none.option_id}):
                self.loose.add(part.id)

    # --- what is in it no more ------------------------------------------------------------

    def _leave_out(self, listed: set[int]) -> None:
        """What this list had before and has no more: none in the line, the product keeps it."""
        for row in self.rows:
            if row.id in listed or self.key not in (row.counts or {}):
                continue
            of = [row, *self.objects[row.id].values()]
            if {one.part_id for one in of} & self.parts.keys():
                for one in of:
                    if self.key in (one.counts or {}):
                        self._leave(one)
                self._note("file_left", row)
            if row.part_id is None:  # its parts keep what was said of them
                row.counts = {**row.counts, self.key: 0}

    def _leave_out_unlisted(self, files: Sequence[SpecFile]) -> None:
        """A printed part of a person's product that stands in this kit though DrukArmy does not list it: none
        in the line. Not when DrukArmy lists no model, or an archive that may hold the part. A 3MF nobody has
        read may hold it too, and its parts come into the line later: until then nothing is said of it."""
        if not self.da.adopted or not files or not all(file.printable for file in files):
            return
        unread = any(entry["is"] == "waits" for entry in self.versions.values())
        for part, _ in self._kit(self.parts.values()):
            if part.kind == "printed" and not part.ignored and part.id not in self.wanted:
                self.wanted[part.id] = 0
                if not unread:
                    self.notes.append({"code": "part_unlisted", "file": part.name})

    def _for_the_line(self) -> dict[int, int]:
        """The counts the product does not give by itself for the line's choices."""
        standard = {part.id: per for part, per in self._kit(self.parts.values())}
        return {part_id: qty for part_id, qty in sorted(self.wanted.items()) if standard.get(part_id, 0) != qty}


class _Opening(_Kit):
    """The parts of a ready 3MF in place of the part that stood for it, in every variant that has the file."""

    async def run(self, da: DrukArmyProduct, row_id: int, version: str) -> OpenedUp | None:
        self.da, self.product_id = da, da.product_id
        await self._load()
        row = next((row for row in self.rows if row.id == row_id), None)
        held = held_in(row, version) if row else None
        if not held:
            return None
        whole, stands = stands_for(row, self.parts), self._placeholder(row)
        became = whole.id if whole is not None and stands is None else None
        if (stands is None and not self.objects[row.id]) or (
            stands is not None and await self._is_persons(stands, row)
        ):
            return OpenedUp(self.product_id, stands and stands.id, became, changed=True)
        kits = {
            key: dict(self._kit([stands] if stands else ()))
            for key, qty in (row.counts or {}).items()
            if qty and await self._stand_in(key)
        }
        if not kits:  # its variants are gone from the product
            return OpenedUp(self.product_id, stands and stands.id, became, changed=True)
        self.contents = {
            other.id: held_in(other, latest)
            for other in self.rows
            if other.part_id is None and self.objects[other.id] and (latest := _newest(other))
        } | {row.id: held}
        older = bool(self.objects[row.id]) and version < _newest(row)
        if stands is not None:
            if typed(stands.print_params):
                self.typed = without_estimate(stands.print_params)
            if not older and len(held) == 1 and await self._becomes(stands, row, held[0], version):
                became = stands.id
            await self._write(stands, set() if became else _options(stands), {}, general=0)
            if became:
                self._object(row, held[0].key).part_id = stands.id
                stands.aliases = [*known_by(stands), held[0].key]
                if held[0].copies > 1:
                    stands.print_params = without_estimate(stands.print_params)
        row.part_id = None
        notes, left = {}, set()
        for key, stood in kits.items():
            await self._stand_in(key)
            units = sum(stood.values())
            self.first = units > 0
            self.theirs = (self.theirs or (self.group is None and self.da.adopted)) and not self.first
            of_the_first = self.first and not key  # the product is made of that list, whatever a later one says
            gone = self._gone()
            there = [other for other in self.rows if other is row or other.id not in gone]
            asked = [_Asked(other, qty, other.params) for other in there if (qty := (other.counts or {}).get(key))]
            if of_the_first:
                asked = [replace(entry, qty=units) if entry.row is row else entry for entry in asked]
            asked.sort(key=lambda entry: entry.row is row)  # what the others make stands
            if older:
                await self._make_sure(asked, row)
                continue
            self.behind = set()
            said = [(other, of) for other, of in self._told() if other is not row and self._says(other, of)]
            passed = [(other, of) for other, of in said if other.id in gone or self._is_dropped(other, of)]
            self.stands = [one for one in said if one not in passed]
            pieces = [replace(one, told=not self._is_said_since(one)) for one in self._pieces(asked) if one.row is row]
            if row.id in gone:
                left.add(self.option)
                when = {int(number): (at, out) for number, (at, out) in self.da.lists[key].items()}
                last = when.get(row.id, (0, 0))[1]
                since = [  # what was still there when this one left had the count, or has taken it over
                    of
                    for other, of in passed
                    if of.counts[key] and when.get(other.id, (0, 0))[not self._is_dropped(other, of)] >= last
                ]
                known = {of.part_id for of in (*(of for _, of in self.stands), *since)}
                pieces = [self._unless_known(piece, known) for piece in pieces]
            if of_the_first:
                self.stands = [
                    (other, of)
                    for other, of in self.stands
                    if (part := self.parts.get(of.part_id)) is not None and not _is_our_zero(part)
                ]
                pieces = [self._of_the_first(piece, units, held) for piece in pieces]
            await self._take_parts(pieces)
            for _, of in passed:
                self._leave(of)
            missing = self._gone_from(row)
            for of in missing:
                if of.counts[key]:
                    self._note("file_left", _Piece(row, of, 0, of.key, of.key, of.key, None))
            await self._let_go(missing)
            self._tell_unlisted()
            if self.notes:
                notes[key] = self.notes
        await self.db.flush()
        part_images.mark_changed(self.db, [self.product_id])
        objects = self.objects[row.id]
        parts = {one.key: objects[one.key].part_id for one in held if objects[one.key].part_id in self.parts}
        placeholder = None if became or stands is None else stands.id
        return OpenedUp(self.product_id, placeholder, became, parts, notes=notes, left=left)

    def _has_said(self, piece: _Piece) -> bool:
        return False  # the file's row says already what is said now, and its parts hear it for the first time

    def _is_said_since(self, piece: _Piece) -> bool:
        """How the part is printed another file has said after this one, whatever variant's list it is of. Of one
        list its model says, whatever is said of the 3MFs beside it, else the first of them."""
        if (part := self._part_of(piece, {})) is None:
            return False
        models = {str(row.id) for row in self.rows if not is_set(row) and row.part_id == part.id}
        never = 0, False, 0
        said: dict[int, tuple[int, bool, int]] = {}
        for listed in (self.da.lists or {}).values():
            beside = [listed[number] for number in models & listed.keys()]
            for place, (number, (at, _)) in enumerate(listed.items()):
                is_model = number in models
                if is_model or not any(since <= at and (not left or left > at) for since, left in beside):
                    said[int(number)] = max(said.get(int(number), never), (at, is_model, -place))
        return any(
            of.part_id == part.id and of.counts and said.get(row.id, never) > said.get(piece.row.id, never)
            for row, of in self._told()
            if row is not piece.row and not self._is_dropped(row, of)
        )

    def _of_the_first(self, piece: _Piece, units: int, held: Iterable[Held]) -> _Piece:
        """An object of the first list without a variant. A model or a 3MF that a later one has of the same part
        answers for the order's line and says how the part is printed, and in the product there is none of it yet."""
        part = self._part_of(piece, {}) or (self.parts.get(piece.like.part_id) if piece.like else None)
        if piece.qty or part is None or not _is_our_zero(part):
            return piece
        piece.of.part_id = part.id
        copies = sum(one.copies for one in held if one.key == piece.key)
        return replace(piece, qty=units * copies, told=piece.told and piece.like is None)

    def _unless_known(self, piece: _Piece, known: set[int | None]) -> _Piece:
        """An object of a 3MF the list has no more. It stays in the product as what has left does, unless another file
        has said how many there are."""
        part = self._part_of(piece, {})
        if part is None or part.id not in known:
            return piece
        piece.of.part_id = part.id
        self._learn(part, piece)
        return replace(piece, qty=0)

    async def _make_sure(self, asked: Sequence[_Asked], row: DrukArmyProductFile) -> None:
        """The product is of a newer version: what this one holds only has to be a part of it, in no kit."""
        for piece in self._pieces(asked):
            if piece.row is not row or piece.of.part_id in self.parts:
                continue
            part = self.parts.get(piece.like.part_id) if piece.like else self._part_of(piece, {})
            part = part or await self._make_part(piece)
            piece.of.part_id = part.id
            self._learn(part, piece)

    def _tell_unlisted(self) -> None:
        """As ``_Build._leave_out_unlisted``, once every 3MF of the list is read. The line has none of them already."""
        listed = [row for row in self.rows if self.key in (row.counts or {})]
        if not self.da.adopted or not all(row.printable for row in listed):
            return
        if any(is_set(row) and row.part_id in self.parts and not row.contents for row in listed):
            return
        named = {of.part_id for _, of in self._told() if self.key in (of.counts or {})}
        for part, _ in self._kit(self.parts.values()):
            if part.kind == "printed" and not part.ignored and part.id not in named:
                self.notes.append({"code": "part_unlisted", "file": part.name})

    async def _becomes(self, part: ProductPart, row: DrukArmyProductFile, one: Held, version: str) -> bool:
        """The only kind of object is no part yet, and every order that holds the part can be told."""
        if self._part_of(_Piece(row, self._object(row, one.key), 1, one.key, one.name, one.name, None), {}):
            return False
        waiting = await self.db.scalars(select(DrukArmyTake.contents).where(DrukArmyTake.contents.is_not(None)))
        for entry in (contents.get(str(row.id)) for contents in waiting):
            if entry and entry["is"] in WAITING and entry["at"] != version:
                return False
        return not await order_part_removal.is_held_for_good(self.db, part)


class _Following(_ByList):
    """The product of an order whose list follows DrukArmy's by some of its changes. What is not ticked is neither
    in the product nor in what was said of it."""

    async def run(
        self,
        da: DrukArmyProduct,
        key: str,
        order: Followed,
        ticked: Sequence[Change],
        listed: Sequence[SpecFile],
    ) -> Followed:
        self.da, self.product_id = da, da.product_id
        await self._load()
        if not await self._stand_in(key):  # its option is gone from the product
            self.theirs = True
            await self._choices()
        elif self.group is None:
            self.theirs = da.adopted

        said = {(file.created_at, file.da_name): file for file in listed}
        added = [change for change in ticked if change.kind == "added"]
        loads = await self._listed([said[change.made_as] for change in added], listed)
        rows = {row.id: row for row in self.rows}
        files, reread, told = dict(order.files), list(loads), {row.id: file for row, file in loads}
        for change, (row, _) in zip(added, loads, strict=True):
            files[row.id] = change.now
        for change in ticked:
            match change.kind:
                case "removed":
                    files[change.file_id] = 0
                case "count":
                    files[change.file_id] = change.now
                case "params":
                    told[change.file_id] = said[change.made_as]
                case "contents":
                    reread.append((rows[change.file_id], said[change.made_as]))
        left = [rows[number] for number, qty in order.files.items() if qty and not files[number]]

        held = {n: held_in(rows[n], entry["at"]) for n, entry in order.contents.items() if entry["is"] == "parts"}
        before = self._counts(order.files, held)
        await self._read_contents(reread)
        contents = {n: entry for n, entry in order.contents.items() if files.get(n)} | self.versions
        self.contents = {n: ones for n, ones in held.items() if files.get(n)} | self.contents
        self.behind |= {n for n in self.contents if self._is_behind(rows[n], contents[n]["at"])}
        now = self._counts(files, self.contents)
        differs = {one for one in before.keys() | now.keys() if before.get(one) != now.get(one)}

        pieces = [
            replace(piece, told=piece.row.id in told)
            for piece in self._pieces([self._ask(rows[n], qty, told.get(n)) for n, qty in files.items() if qty])
        ]
        changed, new = [], set()
        for piece in pieces:  # what answers for another comes before it
            is_new = (piece.row.id, None if piece.whole else piece.key) in differs
            # What this list has by another file may stand in the product with the count it had when it left.
            if is_new or (not piece.qty and (piece.of.counts or {}).get(key) and id(piece.like) in new):
                new.add(id(piece.of))
            elif piece.qty or piece.of.part_id in self.parts:  # else it is not known as the part that file makes
                continue
            changed.append(piece)
        gone = [of for row in left for of in (row, *self.objects[row.id].values()) if self._says(row, of)]
        gone += [of for row, _ in reread for of in self._gone_from(row)]
        news = {row.id for row, _ in reread} | told.keys()
        news |= {change.file_id for change in ticked if change.kind == "count"}
        still = self._list()
        if still is None:  # what this order and DrukArmy have
            there = said_now([(row.da_created_at, row.da_name) for row in self.rows], listed)
            still = [row.id for row, file in zip(self.rows, there, strict=True) if file is not None]
            still += [n for n, qty in order.files.items() if qty]
        out = {row.id for row in left}  # a newer order's list may be another: only the ticks change it
        still = dict.fromkeys([*(n for n in still if n not in out), *sorted(news)])
        self.behind |= {n for n, qty in files.items() if qty and n not in still}
        self.stands = [(row, of) for row, of in self._told() if row.id in still and not self._is_dropped(row, of)]
        self._is_list(still, told)

        await self._take_parts(changed)
        await self._let_go(gone)
        settled = {part_id for part_id in self.answers if self._new(part_id)} | {of.part_id for of in gone}
        for row, of in self._told():  # what the product's list has no more
            is_out = row.id not in still or self._is_dropped(row, of)
            if is_out and of.part_id in settled and self._says(row, of):
                self._leave(of)
        taken = {id(piece.of) for piece in changed}
        for piece in pieces:  # other parameters alone make no part
            part = stands_for(piece.row, self.parts) if piece.whole else self.parts.get(piece.of.part_id)
            if piece.told and piece.qty and part is not None and id(piece.of) not in taken:
                self._take_params(part, piece)

        for number, file in told.items():
            rows[number].params = file.params
        for number, qty in files.items():
            if qty and qty != order.files.get(number):
                rows[number].counts = {**(rows[number].counts or {}), key: qty}
        for row in left:
            if row.part_id is None:  # its parts keep what was said of them
                row.counts = {**(row.counts or {}), key: 0}
        await self.db.flush()
        part_images.mark_changed(self.db, [self.product_id])

        names = {row.library_name for row in left}
        names |= {one.name for n, ones in held.items() for one in ones if (n, one.key) not in now}
        untrue = {(code, piece.name) for piece in changed for code in ("part_new", "part_new_zero", "count_kept")}
        untrue |= {("params_kept", piece.name) for piece in pieces if piece.told}
        untrue |= {("file_left", row.library_name) for row, _ in loads}
        untrue |= {("part_unlisted", self.parts[part_id].name) for part_id in self.answers}
        notes = [n for n in order.notes if (n["code"], n.get("file")) not in untrue and n.get("file") not in names]
        # What came and what went its person has just ticked.
        notes += [n for n in self.notes if n["code"] not in ("file_new", "file_left") and n not in notes]
        return Followed(loads, files, contents, notes)

    def _ask(self, row: DrukArmyProductFile, qty: int, file: SpecFile | None) -> _Asked:
        """``file`` – what DrukArmy says of it now, when that is ticked."""
        if file is None:
            return _Asked(row, qty, row.params)
        return _Asked(row, qty, file.params, in_language(file.title, self.lang))

    def _counts(
        self, files: Mapping[int, int], held: Mapping[int, tuple[Held, ...]]
    ) -> dict[tuple[int, str | None], int]:
        """How many of each file a list asks for, and of each object of its ready 3MFs."""
        rows = {row.id: row for row in self.rows if row.printable}
        told = counted([_listed(rows[n], qty, held.get(n)) for n, qty in files.items() if qty and n in rows])
        asks = {(number, None): one.whole for number, one in told.items()}
        asks |= {(number, key): qty for number, one in told.items() for key, qty in one.objects.items()}
        return {one: qty for one, qty in asks.items() if qty}


async def _with_sku(db: AsyncSession, code: str) -> int | None:
    """The product that has the code as a SKU, its own or a combination's."""
    return await db.scalar(select(ProductSku.product_id).where(ProductSku.sku_key == sku_key(code)))


async def _claim(db: AsyncSession, code: str, separate_product: bool) -> tuple[DrukArmyProduct, int | None]:
    """The code's row, made if need be, for this transaction alone: two people taking one product meet
    here. With it the number of the product it goes into, if there is one. That product's gate comes first,
    as it does for whoever deletes the product or moves its SKU; one that turns out to be another by then is
    ``ProductBusy``, for its gate would come after the row."""
    await db.execute(insert_ignoring_conflicts(db, DrukArmyProduct.__table__, [{"code": code}], ["code"]))
    product_id = await db.scalar(select(DrukArmyProduct.product_id).where(DrukArmyProduct.code == code))
    if product_id is None and not separate_product:
        product_id = await _with_sku(db, code)
    if product_id is not None:
        await product_gate(db, [product_id])
    row = await db.scalar(
        select(DrukArmyProduct)
        .where(DrukArmyProduct.code == code)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    now = row.product_id
    if now is None and not separate_product:
        now = await _with_sku(db, code)
    if now is not None and now != product_id:
        raise ProductBusy("products")
    return row, now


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


def trait_names(name: dict[str, str | None]) -> set[str]:
    """What a trait of DrukArmy's is called, in every language and without its unit."""
    return {bare_name(said) for said in name.values()} - {""}


def _split(name: str) -> tuple[str, str]:
    """A file's name and its ending, made fit for a disk."""
    stem, dot, ending = name.rpartition(".")
    return (stem, f".{safe_path_component(ending, fallback='bin', max_bytes=16)}") if dot else (name, "")


def _on_disk(stem: str, tail: str) -> str:
    return safe_path_component(stem, fallback="file", max_bytes=MAX_FILENAME_BYTES - len(tail.encode())) + tail


def _options(part: ProductPart) -> set[int]:
    return {link.option_id for link in part.option_links}


def _is_our_zero(part: ProductPart) -> bool:
    return bool(part.auto) and standard_per(part) == 0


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


# --- Two products that become one ------------------------------------------------------


async def absorb(db: AsyncSession, m: MergeMap, codes: Sequence[CodeMove]) -> None:
    """The codes of both products are the first's (spec workshop-product-merge). It holds what a person
    brought together, so from now on it is a person's (``adopted``) for every one of them.

    A variant goes with its option. One that has become an option of the first is a person's by the rule a take
    has (``_Build._choose``); one that came with the second is still BamDude's own."""
    moves = {code.id: code for code in codes}
    now = {"populate_existing": True}
    for row in await db.scalars(select(DrukArmyProduct).where(DrukArmyProduct.id.in_(moves)).execution_options(**now)):
        move = moves[row.id]
        row.product_id, row.group_id, row.adopted = m.target_id, move.group_id, True
        row.sku_options = sorted(move.options)
    became = {theirs: ours for theirs, ours in m.options.items() if theirs != ours}
    here: dict[int, list[bool]] = defaultdict(list)
    listed = select(DrukArmyVariant).where(DrukArmyVariant.option_id.in_([*became, *became.values()]))
    moving = []
    for variant in await db.scalars(listed.execution_options(**now)):
        if variant.option_id in became:
            moving.append(variant)
        else:
            here[variant.option_id].append(variant.adopted)
    for variant in moving:
        variant.option_id = became[variant.option_id]
        variant.adopted = all(here[variant.option_id])
    await db.flush()
    for theirs, ours in m.parts.items():
        if theirs != ours:
            await repoint_part(db, theirs, ours)


# --- What is deleted here ------------------------------------------------------------


async def detach_product(db: AsyncSession, product_id: int) -> None:
    """A product about to go, with its parts, groups and options: taken again, it is made anew, and what
    its lists said last is no word on the new one's parts."""
    parts = select(ProductPart.id).where(ProductPart.product_id == product_id)
    theirs = select(DrukArmyProduct.id).where(DrukArmyProduct.product_id == product_id)
    options = (
        select(ProductVariantOption.id)
        .join(ProductVariantGroup, ProductVariantGroup.id == ProductVariantOption.group_id)
        .where(ProductVariantGroup.product_id == product_id)
    )
    await db.execute(update(DrukArmyProductFile).where(DrukArmyProductFile.part_id.in_(parts)).values(part_id=None))
    await db.execute(update(DrukArmyFilePart).where(DrukArmyFilePart.part_id.in_(parts)).values(part_id=None))
    await db.execute(
        delete(DrukArmyFilePart).where(
            DrukArmyFilePart.file_id.in_(
                select(DrukArmyProductFile.id).where(DrukArmyProductFile.da_product_id.in_(theirs))
            )
        )
    )
    await db.execute(
        update(DrukArmyProductFile).where(DrukArmyProductFile.da_product_id.in_(theirs)).values(counts=null())
    )
    await db.execute(update(DrukArmyVariant).where(DrukArmyVariant.option_id.in_(options)).values(option_id=None))
    await db.execute(
        update(DrukArmyProduct)
        .where(DrukArmyProduct.product_id == product_id)
        .values(product_id=None, group_id=None, sku_options=null(), lists=null())
    )


async def detach_part(db: AsyncSession, part_id: int) -> None:
    for said in (DrukArmyProductFile, DrukArmyFilePart):
        await db.execute(update(said).where(said.part_id == part_id).values(part_id=None))


async def repoint_part(db: AsyncSession, from_id: int, to_id: int) -> None:
    """The person says the two parts are one: the files and objects of the merged one are the target's."""
    for said in (DrukArmyProductFile, DrukArmyFilePart):
        await db.execute(update(said).where(said.part_id == from_id).values(part_id=to_id))


async def detach_options(db: AsyncSession, option_ids: Iterable[int]) -> None:
    ids = sorted(set(option_ids))
    if not ids:
        return
    await db.execute(update(DrukArmyVariant).where(DrukArmyVariant.option_id.in_(ids)).values(option_id=None))
    known = select(DrukArmyProduct).where(DrukArmyProduct.sku_options.is_not(None))
    for row in await db.scalars(known.execution_options(populate_existing=True)):
        row.sku_options = [option for option in row.sku_options or () if option not in ids]
    await db.flush()


async def detach_group(db: AsyncSession, group_id: int) -> None:
    """A group about to go; its options go with it."""
    options = await db.scalars(select(ProductVariantOption.id).where(ProductVariantOption.group_id == group_id))
    await detach_options(db, options)
    await db.execute(update(DrukArmyProduct).where(DrukArmyProduct.group_id == group_id).values(group_id=None))
