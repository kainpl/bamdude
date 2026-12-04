"""A new version of a library file (spec library-file-new-version r3).

Part 1 — what a new version does to the products that use the file (§2). A library row cannot change its bytes
without telling its products what became of their plates and parts: ``product_sync`` rewrites plates by index
and seeds an unknown object name as a new part, which order lines' stored compositions do not know. So, before
the version commits and inside its transaction:

- each ``ProductPlate`` follows its plate's pair — the row (and its id, which working-plan entries and an
  ad-hoc product's origin name) stays, its ``plate_index`` moves; a plate with no pair goes, as it always did;
- a rename the operator agreed to makes the new object name an alias of the existing part;
- a product whose parts changed without the operator's word, or whose plates could not all be paired, is marked
  (``Product.version_notice``) — never silently re-composed.
"""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.library import LibraryFile
from backend.app.models.product import Product, ProductPart, ProductPlate, product_files
from backend.app.services.library_version_pairing import plate_sets
from backend.app.services.product_composition import (
    AliasTaken,
    AliasTooLong,
    add_alias,
    normalise_alias,
    part_index,
)
from backend.app.services.product_gate import product_gate
from backend.app.services.product_sync import resync_file_products

logger = logging.getLogger(__name__)

NOTICE_PARTS_CHANGED = "parts_changed"
NOTICE_PAIRING_NEEDED = "pairing_needed"


@dataclass
class PairingDecision:
    """What a version does to its products' plates and parts — the operator's word, or the automatic pairing."""

    #: Previous plate index → new plate index. A previous plate not named here has no pair.
    plate_pairs: dict[int, int] = field(default_factory=dict)
    #: ``(previous name_key, new name_key)`` the operator agreed are the same part.
    accepted_renames: list[tuple[str, str]] = field(default_factory=list)
    #: Plates were left unpaired for want of an answer (an automatic pairing met an ambiguous plate).
    unresolved: bool = False


async def _linked_and_plated(db: AsyncSession, library_file_id: int) -> tuple[list[ProductPlate], list[int]]:
    plates = list(
        (
            await db.execute(
                select(ProductPlate).where(ProductPlate.library_file_id == library_file_id).order_by(ProductPlate.id)
            )
        ).scalars()
    )
    linked = set(
        (
            await db.execute(
                select(product_files.c.product_id).where(product_files.c.library_file_id == library_file_id)
            )
        ).scalars()
    )
    return plates, sorted(linked | {plate.product_id for plate in plates})


def _union(sets: dict[int, Counter[str]]) -> set[str]:
    return {key for counts in sets.values() for key in counts}


async def apply_pairing(
    db: AsyncSession, library_file_id: int, old_meta: dict | None, decision: PairingDecision
) -> None:
    """Carry the products of ``library_file_id`` over to its new version.

    Call it after the row's new ``file_metadata`` is flushed and before the version commits. Takes the product
    gates of every product the file touches first (no-op where the caller already holds them); the session must
    have nothing unflushed when they are not yet held.
    """
    plates, product_ids = await _linked_and_plated(db, library_file_id)
    if not product_ids:
        return
    await product_gate(db, product_ids)
    new_meta = await db.scalar(select(LibraryFile.file_metadata).where(LibraryFile.id == library_file_id))
    old_sets, new_sets = plate_sets(old_meta), plate_sets(new_meta)
    pairs = dict(decision.plate_pairs)
    parts_by_product: dict[int, list[ProductPart]] = {pid: [] for pid in product_ids}
    for part in (
        await db.execute(select(ProductPart).where(ProductPart.product_id.in_(product_ids)).order_by(ProductPart.id))
    ).scalars():
        parts_by_product[part.product_id].append(part)
    products = {
        product.id: product
        for product in (await db.execute(select(Product).where(Product.id.in_(product_ids)))).scalars()
    }

    # What the version would do to each product's parts — judged before any is seeded.
    renamed_old = {old for old, _new in decision.accepted_renames}
    renamed_new = {normalise_alias(new) for _old, new in decision.accepted_renames}
    old_keys, new_keys = _union(old_sets), _union(new_sets)
    changed: set[int] = set()
    for product_id, parts in parts_by_product.items():
        known = part_index(parts)
        seeded = any(key not in known and key not in renamed_new for key in new_keys)
        lost = any(key in known and key not in new_keys and key not in renamed_old for key in old_keys)
        if seeded or lost:
            changed.add(product_id)

    # Plates follow their pairs. A plate with no pair goes; the rest move in two steps, because
    # ``uq_product_plates_file_plate`` would refuse a swap made one row at a time.
    for plate in plates:
        if plate.plate_index not in pairs and plate.plate_index in old_sets:
            await db.delete(plate)
    moving = [p for p in plates if p.plate_index in pairs and pairs[p.plate_index] != p.plate_index]
    for plate in moving:
        plate.plate_index = -(plate.plate_index + 1)
    await db.flush()
    for plate in moving:
        plate.plate_index = pairs[-plate.plate_index - 1]
    for product in products.values():
        if product.origin_plate_index is not None and product.origin_plate_index in pairs:
            product.origin_plate_index = pairs[product.origin_plate_index]
    await db.flush()

    # Agreed renames: the new name is an alias of the part the order lines already hold.
    for product_id, parts in parts_by_product.items():
        for old_key, new_key in decision.accepted_renames:
            target = part_index(parts).get(old_key)
            if target is None:
                continue
            try:
                add_alias(parts, target, normalise_alias(new_key))
            except (AliasTaken, AliasTooLong):
                logger.info(
                    "version of library file %s: alias %r refused on product %s", library_file_id, new_key, product_id
                )
                changed.add(product_id)
    await db.flush()

    await resync_file_products(db, library_file_id)

    kind_of = {
        product_id: NOTICE_PAIRING_NEEDED if decision.unresolved else NOTICE_PARTS_CHANGED
        for product_id in product_ids
        if decision.unresolved or product_id in changed
    }
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    for product_id, kind in kind_of.items():
        product = products.get(product_id)
        if product is not None:
            product.version_notice = {"kind": kind, "library_file_id": library_file_id, "at": now}
    await db.flush()
