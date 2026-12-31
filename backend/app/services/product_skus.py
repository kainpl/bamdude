"""A product's SKUs: the one writer and the one resolver (spec workshop-variant-skus).

A SKU is a row: the product plus a set of variant options (m282). The EMPTY set is the
product's own SKU — ``Product.sku`` reads it. A set may be partial ("Colour: black" with no
tail): it then holds for any value of the groups it leaves out (decision 2).

**Which SKU a configuration carries** — ``resolve``, the only reader that decides it:
the rows whose every option is chosen match; the largest match wins when it is the only
largest and holds every other match; otherwise the product's own SKU; with none, ``None``
(«—» on screen). A part, or a line of parts only, has no choice and gets the product's own.

**Ambiguity** (rule 6) — two sets conflict when they are compatible (no group where they
name different options), neither holds the other, and no row has their union. Then a
configuration holding both would have two equally specific SKUs. The writer refuses such
a save (``sku_ambiguous``), a delete that would leave one included. With no conflict the
matches always fold into one largest set, so the resolver's fallback to the product's SKU
is defensive only: editing variants cannot leave a conflict behind, because the union row
of S and T names only options of S and T, and a deleted option takes it along with S or T.

**Writing** — only this module writes ``product_skus`` / ``product_sku_options``
(``test_product_skus_have_one_writer.py``). Every write takes the product's gate first, so
two saves cannot both pass the conflict check; ``drop_for_options`` runs inside the variant
writer, which already holds it. ``sku_key`` is unique across the whole database — the
product's SKUs and every combination's — and a lost race on the index is the same 409.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from itertools import combinations
from typing import TYPE_CHECKING, Any

from sqlalchemy import exists, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.product import Product, ProductSku, ProductSkuOption, sku_key
from backend.app.models.product_variant import ProductVariantGroup, ProductVariantOption
from backend.app.services.product_gate import product_gate

if TYPE_CHECKING:
    from backend.app.services.product_merge_plan import MergeMap, SkuMove

SKU_TAKEN = "Another product already has this SKU"
SET_TAKEN = "This set of options already has a SKU"
AMBIGUOUS = "This SKU overlaps another one"
FOREIGN_OPTION = "An option belongs to another product"
TWO_OF_A_GROUP = "A SKU names one option per group"
NO_OPTIONS = "A SKU of a combination names at least one option"
BLANK = "A SKU cannot be blank"
NOT_FOUND = "SKU not found"


@dataclass(frozen=True)
class SkuRow:
    """One SKU as the resolver reads it. ``groups`` maps option id → its group id."""

    id: int
    sku: str
    options: frozenset[int]
    groups: Mapping[int, int] = field(default_factory=dict)

    @cached_property
    def by_group(self) -> dict[int, int]:
        """Group id → the option the set names of it. Kept: a product's rows are compared pair by pair."""
        return {group: option for option, group in self.groups.items()}


class SkuError(Exception):
    """A refusal; ``status`` is the HTTP answer and ``payload()`` its detail."""

    def __init__(self, status: int, detail: str | dict[str, Any]) -> None:
        super().__init__(detail if isinstance(detail, str) else detail["message"])
        self.status = status
        self.detail = detail

    def payload(self) -> str | dict[str, Any]:
        return self.detail


# ---------------------------------------------------------------- reading


def set_key(option_ids: Collection[int]) -> str:
    """The canonical text of a set: ids ascending, joined by ``,``; ``""`` for the empty set."""
    return ",".join(str(i) for i in sorted(set(option_ids)))


def _row(sku: ProductSku) -> SkuRow:
    return SkuRow(
        id=sku.id,
        sku=sku.sku,
        options=frozenset(o.option_id for o in sku.choices),
        groups={o.option_id: o.group_id for o in sku.choices},
    )


async def load(db: AsyncSession, product_ids: Collection[int]) -> dict[int, list[SkuRow]]:
    """Every SKU of these products, the product's own included, in one query (+ the options)."""
    ids = sorted({int(i) for i in product_ids})
    out: dict[int, list[SkuRow]] = {pid: [] for pid in ids}
    if not ids:
        return out
    for sku in (await db.execute(select(ProductSku).where(ProductSku.product_id.in_(ids)))).scalars():
        out[sku.product_id].append(_row(sku))
    return out


async def of_combinations(db: AsyncSession, product_ids: Collection[int]) -> dict[int, list[str]]:
    """The SKUs of combinations alone, as texts, in one query. A list a product is picked from
    carries them beside the product's own: the page searches what it holds, and a search reaches
    every SKU (``matches`` is the same rule in SQL)."""
    ids = sorted({int(i) for i in product_ids})
    out: dict[int, list[str]] = {pid: [] for pid in ids}
    if not ids:
        return out
    rows = await db.execute(
        select(ProductSku.product_id, ProductSku.sku).where(ProductSku.product_id.in_(ids), ProductSku.set_key != "")
    )
    for pid, sku in rows.all():
        out[pid].append(sku)
    for skus in out.values():
        skus.sort(key=str.casefold)
    return out


def base(rows: Sequence[SkuRow]) -> str | None:
    """The product's own SKU — the row with the empty set."""
    return next((r.sku for r in rows if not r.options), None)


def resolve(rows: Sequence[SkuRow], chosen: Collection[int]) -> str | None:
    """The SKU of a configuration whose chosen options are ``chosen`` (rule 5)."""
    picked = set(chosen)
    specific = [r for r in rows if r.options and r.options <= picked]
    if specific:
        size = max(len(r.options) for r in specific)
        largest = [r for r in specific if len(r.options) == size]
        if len(largest) == 1 and all(r.options <= largest[0].options for r in specific):
            return largest[0].sku
    return base(rows)


def chosen_in(configuration: Any) -> set[int]:
    """The chosen options of a configuration out — already merged over the product's
    standards, so a group added after the row was recorded reads as its standard."""
    if configuration is None:
        return set()
    return {c.option_id for c in configuration.choices}


def _compatible(a: SkuRow, b: SkuRow) -> bool:
    """In every group both name they name the same option: as many options in common as groups."""
    return len(a.options & b.options) == len(a.by_group.keys() & b.by_group.keys())


def conflicts(rows: Sequence[SkuRow]) -> list[tuple[int, int]]:
    """The pairs of rows (ids ascending) that rule 6 calls ambiguous."""
    sets = {r.options for r in rows}
    specific = sorted((r for r in rows if r.options), key=lambda r: r.id)
    return [(a.id, b.id) for a, b in combinations(specific, 2) if _ambiguous(a, b, sets)]


def conflicts_with(row: SkuRow, rows: Sequence[SkuRow]) -> bool:
    """Would ``row`` beside ``rows`` be ambiguous? One row more can be so only with itself: whatever the
    others could not tell apart before, it does not make worse."""
    sets = {r.options for r in rows} | {row.options}
    return bool(row.options) and any(r.options and _ambiguous(r, row, sets) for r in rows)


def _ambiguous(a: SkuRow, b: SkuRow, sets: Collection[frozenset[int]]) -> bool:
    """A combination can match both, neither says more than the other, and no row (``sets``) has both."""
    if a.options <= b.options or b.options <= a.options:
        return False
    return _compatible(a, b) and (a.options | b.options) not in sets


def matches(needle: str):
    """The search clause: the product has a SKU — its own or a combination's — like ``needle``
    (already escaped by the caller, ``escape="\\\\"``)."""
    return exists().where(ProductSku.product_id == Product.id, ProductSku.sku.ilike(needle, escape="\\"))


# ---------------------------------------------------------------- writing


async def _flush(db: AsyncSession) -> None:
    """Two saves can pass the checks at once; the unique indexes settle it, and the loser hears
    the same 409 — never a 500."""
    try:
        await db.flush()
    except IntegrityError as e:
        text = str(e.orig)
        if "sku_key" in text:
            raise SkuError(409, SKU_TAKEN) from e
        if "set_key" in text or "uq_product_skus_product_set" in text:
            raise SkuError(409, {"error": "sku_set_taken", "message": SET_TAKEN, "sku": None}) from e
        raise


def _clean(sku: str | None) -> str | None:
    text = (sku or "").strip()
    return text or None


async def _refuse_taken_sku(db: AsyncSession, sku: str, own_id: int | None) -> None:
    query = select(ProductSku.id).where(ProductSku.sku_key == sku_key(sku))
    if own_id is not None:
        query = query.where(ProductSku.id != own_id)
    if await db.scalar(query.limit(1)) is not None:
        raise SkuError(409, SKU_TAKEN)


async def _options_of(db: AsyncSession, product_id: int, option_ids: Sequence[int]) -> dict[int, int]:
    """``option id → group id`` of a set, refused unless every option is the product's and
    no group is named twice. An option named twice counts once — it is still the same set."""
    ids = list(dict.fromkeys(option_ids))
    if not ids:
        raise SkuError(422, NO_OPTIONS)
    found = dict(
        (
            await db.execute(
                select(ProductVariantOption.id, ProductVariantOption.group_id)
                .join(ProductVariantGroup, ProductVariantGroup.id == ProductVariantOption.group_id)
                .where(ProductVariantOption.id.in_(ids), ProductVariantGroup.product_id == product_id)
            )
        ).all()
    )
    if len(set(ids)) != len(found):
        raise SkuError(422, FOREIGN_OPTION)
    if len(ids) != len(set(found.values())):
        raise SkuError(422, TWO_OF_A_GROUP)
    return found


async def _refuse_taken_set(db: AsyncSession, product_id: int, key: str, own_id: int | None) -> None:
    query = select(ProductSku.sku).where(ProductSku.product_id == product_id, ProductSku.set_key == key)
    if own_id is not None:
        query = query.where(ProductSku.id != own_id)
    holder = await db.scalar(query.limit(1))
    if holder is not None:
        raise SkuError(409, {"error": "sku_set_taken", "message": SET_TAKEN, "sku": holder})


def _refuse_new_conflicts(before: Sequence[SkuRow], after: Sequence[SkuRow], touched: int | None) -> None:
    """Refuse when ``after`` has a conflict ``before`` did not — a row written around the
    writer is not this save's to answer for. The refusal names the row of the pair that is
    not ``touched`` (the one being saved)."""
    old = set(conflicts(before))
    by_id = {r.id: r for r in after}
    for a, b in conflicts(after):
        if (a, b) not in old:
            other = by_id[b] if a == touched else by_id[a]
            raise SkuError(
                409, {"error": "sku_ambiguous", "message": AMBIGUOUS, "with": {"id": other.id, "sku": other.sku}}
            )


async def _get(db: AsyncSession, product_id: int, sku_id: int) -> ProductSku:
    sku = await db.get(ProductSku, sku_id)
    # The product's own SKU is edited through the product (set_base), never as a combination.
    if sku is None or sku.product_id != product_id or sku.set_key == "":
        raise SkuError(404, NOT_FOUND)
    return sku


async def set_base(db: AsyncSession, product: Product, sku: str | None) -> None:
    """Write the product's own SKU; blank removes it. ``product.sku`` is refreshed."""
    await product_gate(db, [product.id])
    text = _clean(sku)
    row = await db.scalar(select(ProductSku).where(ProductSku.product_id == product.id, ProductSku.set_key == ""))
    if text is None:
        if row is not None:
            await db.delete(row)
    else:
        await _refuse_taken_sku(db, text, row.id if row else None)
        if row is None:
            db.add(ProductSku(product_id=product.id, sku=text, sku_key=sku_key(text), set_key=""))
        else:
            row.sku, row.sku_key = text, sku_key(text)
    await _flush(db)
    await db.refresh(product, ["sku"])


async def create(db: AsyncSession, product_id: int, sku: str, option_ids: Sequence[int]) -> ProductSku:
    """A SKU of a combination."""
    await product_gate(db, [product_id])
    text = _clean(sku)
    if text is None:
        raise SkuError(422, BLANK)
    groups = await _options_of(db, product_id, option_ids)
    key = set_key(groups)
    await _refuse_taken_sku(db, text, None)
    await _refuse_taken_set(db, product_id, key, None)
    before = (await load(db, [product_id]))[product_id]
    draft = SkuRow(id=0, sku=text, options=frozenset(groups), groups=groups)
    _refuse_new_conflicts(before, [*before, draft], touched=0)
    row = ProductSku(
        product_id=product_id,
        sku=text,
        sku_key=sku_key(text),
        set_key=key,
        choices=[ProductSkuOption(option_id=o, group_id=g) for o, g in sorted(groups.items())],
    )
    db.add(row)
    await _flush(db)
    return row


async def update(
    db: AsyncSession,
    product_id: int,
    sku_id: int,
    *,
    sku: str | None = None,
    option_ids: Sequence[int] | None = None,
) -> ProductSku:
    """Rename a combination's SKU, change its set, or both."""
    await product_gate(db, [product_id])
    row = await _get(db, product_id, sku_id)
    text = row.sku
    if sku is not None:
        text = _clean(sku)
        if text is None:
            raise SkuError(422, BLANK)
        await _refuse_taken_sku(db, text, row.id)
    groups = {o.option_id: o.group_id for o in row.choices}
    if option_ids is not None:
        groups = await _options_of(db, product_id, option_ids)
        await _refuse_taken_set(db, product_id, set_key(groups), row.id)
        before = (await load(db, [product_id]))[product_id]
        after = [r for r in before if r.id != row.id]
        after.append(SkuRow(id=row.id, sku=text, options=frozenset(groups), groups=groups))
        _refuse_new_conflicts(before, after, touched=row.id)
        kept = set(groups)
        for link in [o for o in row.choices if o.option_id not in kept]:
            row.choices.remove(link)
        have = {o.option_id for o in row.choices}
        row.choices.extend(
            ProductSkuOption(option_id=o, group_id=g) for o, g in sorted(groups.items()) if o not in have
        )
        row.set_key = set_key(groups)
    row.sku, row.sku_key = text, sku_key(text)
    await _flush(db)
    return row


async def delete(db: AsyncSession, product_id: int, sku_id: int) -> None:
    """Delete a combination's SKU, unless that leaves two others ambiguous."""
    await product_gate(db, [product_id])
    row = await _get(db, product_id, sku_id)
    before = (await load(db, [product_id]))[product_id]
    _refuse_new_conflicts(before, [r for r in before if r.id != row.id], touched=None)
    await db.delete(row)
    await _flush(db)


async def absorb(db: AsyncSession, m: MergeMap, moves: Sequence[SkuMove]) -> None:
    """The SKUs of a product that becomes another one (spec workshop-product-merge) go where the plan puts
    them, with their numbers; those it has no place for go first. The gates are the caller's, and the plan
    has asked the same rules as a save here."""
    found = select(ProductSku).where(ProductSku.product_id == m.source_id).execution_options(populate_existing=True)
    rows = {row.id: row for row in await db.scalars(found)}
    for move in moves:
        if move.options is None:
            await db.delete(rows[move.id])
    await db.flush()
    named = sorted({option for move in moves for option in move.options or ()})
    query = select(ProductVariantOption.id, ProductVariantOption.group_id).where(ProductVariantOption.id.in_(named))
    group_of = dict((await db.execute(query)).all())
    for move in moves:
        if move.options is None:
            continue
        row = rows[move.id]
        have = {choice.option_id: choice for choice in row.choices}
        row.choices = [have.get(option) or ProductSkuOption(option_id=option) for option in sorted(move.options)]
        for choice in row.choices:
            choice.group_id = group_of[choice.option_id]
        row.product_id, row.set_key = m.target_id, set_key(move.options)
    await _flush(db)


async def drop_for_options(db: AsyncSession, option_ids: Collection[int]) -> list[str]:
    """Delete every SKU that names one of these options and return their texts (rule 9).

    Called by the variant writer in its own transaction, under the gate it holds.
    """
    ids = sorted({int(i) for i in option_ids})
    if not ids:
        return []
    doomed = (
        (
            await db.execute(
                select(ProductSku)
                .where(ProductSku.id.in_(select(ProductSkuOption.sku_id).where(ProductSkuOption.option_id.in_(ids))))
                .order_by(ProductSku.id)
            )
        )
        .scalars()
        .all()
    )
    texts = [row.sku for row in doomed]
    for row in doomed:
        await db.delete(row)
    if doomed:
        await db.flush()
    return texts
