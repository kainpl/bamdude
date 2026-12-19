"""How much an accessory or a part has been used, and how long one lasts (spec equipment-wear §1, §4).

Readers only. An instance of a group with a basis (``hours`` / ``prints`` / ``grams``) has one
number of use: its seed, when it was seeded in the group's basis (``spare_parts_stock`` seeds it
when the basis is set, and a commission may raise it), plus the units of its print rows written in
that basis. A row a Git restore brought back is history: it counts in the print's total, never here.
An instance of a group without basis has no counter -- the stock shows its hours on printers.

An item's learned life is the mean usage of the instances that wore out on a carrier (retired and
still retired, not written off as a loss), read at their latest retirement in the group's basis,
once there are at least
:data:`LEARNED_LIFE_MIN` of them. The person's life wins; both are shown.
"""

from __future__ import annotations

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.print_wear_row import PrintWearRow
from backend.app.models.spare_parts import SparePartGroup, SparePartItem
from backend.app.models.spare_parts_stock import SparePartAct, SparePartActLine, SparePartInstance

#: Worn-out instances an item needs before its mean is its learned life.
LEARNED_LIFE_MIN = 3


async def usage_of(db: AsyncSession, instance_ids: list[int]) -> dict[int, float]:
    """Each instance's counter in its group's basis; an instance of a group without basis is absent."""
    if not instance_ids:
        return {}
    rows = (
        await db.execute(
            select(
                SparePartInstance.id,
                SparePartInstance.usage_seed,
                SparePartInstance.usage_basis,
                SparePartGroup.wear_basis,
            )
            .join(SparePartItem, SparePartItem.id == SparePartInstance.item_id)
            .join(SparePartGroup, SparePartGroup.id == SparePartItem.group_id)
            .where(SparePartInstance.id.in_(instance_ids), SparePartGroup.wear_basis.is_not(None))
        )
    ).all()
    basis_of = {instance_id: basis for instance_id, _seed, _seed_basis, basis in rows}
    usage = {
        instance_id: float(seed or 0) if seed_basis == basis else 0.0 for instance_id, seed, seed_basis, basis in rows
    }
    if not usage:
        return {}
    sums = await db.execute(
        select(PrintWearRow.instance_id, PrintWearRow.basis, func.sum(PrintWearRow.units))
        .where(PrintWearRow.instance_id.in_(list(usage)), PrintWearRow.restored.is_(False))
        .group_by(PrintWearRow.instance_id, PrintWearRow.basis)
    )
    for instance_id, basis, units in sums.all():
        if basis == basis_of[instance_id]:
            usage[instance_id] += float(units or 0)
    return usage


async def learned_life(db: AsyncSession, item_ids: list[int]) -> dict[int, float | None]:
    """Each item's mean usage at retirement of its worn-out instances, or None below three. An
    instance counts once, by its latest retirement, and only while it is still retired: one a
    reversal brought back did not wear out."""
    if not item_ids:
        return {}
    result: dict[int, float | None] = dict.fromkeys(item_ids)
    latest = (
        select(func.max(SparePartActLine.id))
        .join(SparePartAct, SparePartAct.id == SparePartActLine.act_id)
        .where(SparePartAct.kind == "retire", SparePartActLine.instance_id.is_not(None))
        .group_by(SparePartActLine.instance_id)
    )
    rows = await db.execute(
        select(SparePartActLine.item_id, func.count(), func.avg(SparePartActLine.usage_at))
        .join(SparePartAct, SparePartAct.id == SparePartActLine.act_id)
        .join(SparePartInstance, SparePartInstance.id == SparePartActLine.instance_id)
        .join(SparePartItem, SparePartItem.id == SparePartActLine.item_id)
        .join(SparePartGroup, SparePartGroup.id == SparePartItem.group_id)
        .where(
            SparePartActLine.item_id.in_(item_ids),
            SparePartAct.kind == "retire",
            SparePartInstance.state == "retired",
            SparePartActLine.id.in_(latest),
            SparePartActLine.instance_id.is_not(None),
            SparePartActLine.usage_at.is_not(None),
            or_(SparePartActLine.value_state.is_(None), SparePartActLine.value_state != "loss"),
            and_(SparePartGroup.wear_basis.is_not(None)),
        )
        .group_by(SparePartActLine.item_id)
    )
    for item_id, count, mean in rows.all():
        if count >= LEARNED_LIFE_MIN and mean is not None:
            result[item_id] = round(float(mean), 2)
    return result


async def life_of(db: AsyncSession, item: SparePartItem) -> float | None:
    """The life a new valuation of this item takes: the person's, else the learned one."""
    if item.life_units is not None and item.life_units > 0:
        return float(item.life_units)
    return (await learned_life(db, [item.id]))[item.id]
