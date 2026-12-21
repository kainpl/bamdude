"""Where printers, accessories and parts stand against their life, and the reminders it raises
(spec equipment-wear §6).

One reader, :func:`rows`, for the «Ресурс» list and the reminders: a subject with a valuation is
read by the valuation's units -- what it has left of the life its last commission or revaluation
gave it -- never by its money (a gift, a valuation priced 0, still wears); an instance without one
by its counter against its item's life. ``soon`` is :data:`LIFE_SOON_FRACTION` of that life left
or less, ``due`` nothing left.

:func:`check` runs after a print's commit: a level that rose since the subject's stored notice is
announced through the maintenance notification and stored; a level that fell (a revaluation, a
replacement) is stored without a word. ``printers.life_notice`` is written here only; an instance's
through ``spare_parts_stock.set_life_notice``. Accessories and parts only with extended maintenance
on -- a printer reminds whatever the switch.

«Потрібна дія»: an act line whose money waits for a person (a price waiting on a carrier with no
life, a separately depreciated item installed new without one) is one admin inbox notice,
:func:`announce_needs_action`, after the writer's commit -- once per act line by its dedupe key.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core import printer_scope
from backend.app.models.asset_valuation import AssetValuation
from backend.app.models.pending_carrier_price import PendingCarrierPrice
from backend.app.models.printer import Printer
from backend.app.models.spare_parts import SparePartGroup, SparePartItem
from backend.app.models.spare_parts_stock import SparePartActLine, SparePartInstallation, SparePartInstance
from backend.app.services.asset_valuations import Subject

logger = logging.getLogger(__name__)

#: ``soon``: this share of the life or less left.
LIFE_SOON_FRACTION = 0.10
_SAME = 1e-9
_RANK = {None: 0, "ok": 0, "soon": 1, "due": 2}

Level = Literal["ok", "soon", "due"]


@dataclass(frozen=True)
class LifeRow:
    """One subject against its life, in its basis. ``life`` None: no life is known (``left`` too);
    ``needs_action``: a price waits on it, or it is depreciated separately without a life."""

    subject: Subject
    label: str
    printer_id: int | None
    basis: str
    used: float | None
    life: float | None
    left: float | None
    level: Level
    needs_action: bool
    pending_amount: float | None
    #: The waiting prices behind ``pending_amount`` -- what a person lets go from the row.
    pending_ids: tuple[int, ...] = ()


def _level(life: float | None, left: float | None) -> Level:
    if life is None or left is None:
        return "ok"
    if left <= _SAME:
        return "due"
    if left <= LIFE_SOON_FRACTION * life + _SAME:
        return "soon"
    return "ok"


def _span(valuations: list[AssetValuation]) -> float | None:
    """The life the newest commission or revaluation gave: a commission's full life, a
    revaluation's remaining life (it counts from its own record on)."""
    for valuation in reversed(valuations):
        if valuation.kind == "commission":
            return float(valuation.full_life) if valuation.full_life else float(valuation.remaining_life or 0)
        if valuation.kind == "revaluation":
            return float(valuation.remaining_life or 0)
    return None


async def _valuations(db: AsyncSession, subjects_where) -> dict[tuple[str, int], list[AssetValuation]]:
    out: dict[tuple[str, int], list[AssetValuation]] = {}
    for valuation in (
        await db.execute(select(AssetValuation).where(subjects_where).order_by(AssetValuation.id))
    ).scalars():
        key = (
            ("printer", valuation.printer_id)
            if valuation.printer_id is not None
            else ("instance", valuation.instance_id)
        )
        out.setdefault(key, []).append(valuation)
    return out


async def _pending(db: AsyncSession) -> dict[tuple[str, int], tuple[float, tuple[int, ...]]]:
    """Each carrier's waiting prices: their sum and their ids, oldest first."""
    out: dict[tuple[str, int], tuple[float, tuple[int, ...]]] = {}
    for pending_id, printer_id, instance_id, amount in await db.execute(
        select(
            PendingCarrierPrice.id,
            PendingCarrierPrice.printer_id,
            PendingCarrierPrice.carrier_instance_id,
            PendingCarrierPrice.amount,
        )
        .where(PendingCarrierPrice.state == "pending")
        .order_by(PendingCarrierPrice.id)
    ):
        key = ("instance", instance_id) if instance_id is not None else ("printer", printer_id)
        if key[1] is not None:
            total, ids = out.get(key, (0.0, ()))
            out[key] = (total + float(amount or 0), (*ids, pending_id))
    return out


def _from_valuations(valuations: list[AssetValuation], usage: float) -> tuple[float | None, float | None, float | None]:
    """``(used, life, left)`` by the valuations' units."""
    from backend.app.services.asset_valuations import _life_left

    span = _span(valuations)
    left = _life_left(valuations[-1], usage)
    if span is None:
        return None, None, left
    return max(0.0, span - left), span, left


async def _printer_rows(db: AsyncSession, printers: list[Printer], pending: dict) -> list[LifeRow]:
    if not printers:
        return []
    valuations = await _valuations(db, AssetValuation.printer_id.in_([p.id for p in printers]))
    rows = []
    for printer in printers:
        own = valuations.get(("printer", printer.id))
        waiting, waiting_ids = pending.get(("printer", printer.id), (None, ()))
        if not own and waiting is None:
            continue
        used = life = left = None
        if own:
            used, life, left = _from_valuations(own, (printer.runtime_seconds or 0) / 3600.0)
        rows.append(
            LifeRow(
                subject=Subject.printer(printer.id),
                label=printer.name or "",
                printer_id=printer.id,
                basis="hours",
                used=used,
                life=life,
                left=left,
                level=_level(life, left),
                needs_action=waiting is not None,
                pending_amount=waiting,
                pending_ids=waiting_ids,
            )
        )
    return rows


async def _standing(db: AsyncSession, instance_ids: list[int]) -> dict[int, int | None]:
    """Each instance's printer now: directly, or through the accessory it is in."""
    installs = {
        row.instance_id: row
        for row in (
            await db.execute(select(SparePartInstallation).where(SparePartInstallation.removed_at.is_(None)))
        ).scalars()
    }

    def printer_of(instance_id: int, depth: int = 0) -> int | None:
        row = installs.get(instance_id)
        if row is None or depth > 3:
            return None
        if row.carrier_instance_id is not None:
            return printer_of(row.carrier_instance_id, depth + 1)
        return row.printer_id

    return {instance_id: printer_of(instance_id) for instance_id in instance_ids}


async def _instance_rows(
    db: AsyncSession, scope: printer_scope.Scope, pending: dict, *, printer_id=None, archived=frozenset()
) -> list[LifeRow]:
    from backend.app.services import asset_usage, spare_parts_catalog
    from backend.app.services.entity_codes import code_for

    found = list(
        (
            await db.execute(
                select(SparePartInstance, SparePartItem, SparePartGroup)
                .join(SparePartItem, SparePartItem.id == SparePartInstance.item_id)
                .join(SparePartGroup, SparePartGroup.id == SparePartItem.group_id)
                .where(
                    SparePartInstance.state.in_(("installed", "used")),
                    SparePartGroup.wear_basis.is_not(None),
                )
                .order_by(SparePartInstance.id)
            )
        ).all()
    )
    if not found:
        return []
    standing = await _standing(db, [instance.id for instance, _item, _group in found])
    found = [
        entry
        for entry in found
        if printer_scope.allows(scope, standing[entry[0].id])
        and standing[entry[0].id] not in archived
        and (printer_id is None or standing[entry[0].id] == printer_id)
    ]
    if not found:
        return []
    ids = [instance.id for instance, _item, _group in found]
    valuations = await _valuations(db, AssetValuation.instance_id.in_(ids))
    usage = await asset_usage.usage_of(db, ids)
    labels = await spare_parts_catalog.item_labels(db, sorted({item.id for _i, item, _g in found}))
    lives: dict[int, float | None] = {}
    rows = []
    for instance, item, group in found:
        own = valuations.get(("instance", instance.id))
        used_now = usage.get(instance.id, 0.0)
        separate = bool(item.depreciate_separately)
        if own:
            used, life, left = _from_valuations(own, used_now)
            no_life = False
        else:
            if item.id not in lives:
                lives[item.id] = await asset_usage.life_of(db, item)
            life = lives[item.id]
            used = used_now
            left = None if life is None else max(0.0, life - used_now)
            no_life = separate and life is None
        waiting, waiting_ids = pending.get(("instance", instance.id), (None, ()))
        name = labels.get(item.id, ("", ""))[0]
        label = f"{name} ({code_for('spare_part_instance', instance.id)})"
        if instance.serial:
            label = f"{label} {instance.serial}"
        rows.append(
            LifeRow(
                subject=Subject.instance(instance.id),
                label=label,
                printer_id=standing[instance.id],
                basis=group.wear_basis,
                used=used,
                life=life,
                left=left,
                level=_level(life, left),
                needs_action=no_life or waiting is not None,
                pending_amount=waiting,
                pending_ids=waiting_ids,
            )
        )
    return rows


async def rows(db: AsyncSession, scope: printer_scope.Scope) -> list[LifeRow]:
    """Every printer in ``scope`` with a valuation (or a price waiting on it), then every accessory
    and part on a printer in ``scope`` or on the shelf -- with extended maintenance on. An archived
    printer is left out, and so is what stands on it: it is retired from the farm."""
    from backend.app.services import downtime_records

    printers = list(
        (
            await db.execute(
                select(Printer)
                .where(*([w] if (w := printer_scope.where_strict(scope, Printer.id)) is not None else []))
                .order_by(Printer.id)
            )
        ).scalars()
    )
    archived = frozenset(printer.id for printer in printers if printer.archived)
    pending = await _pending(db)
    out = await _printer_rows(db, [printer for printer in printers if not printer.archived], pending)
    if await downtime_records.is_enabled(db):
        out += await _instance_rows(db, scope, pending, archived=archived)
    return out


async def check(printer_id: int) -> None:
    """After a print's commit: announce what rose to ``soon`` or ``due`` on ``printer_id``, clear what
    fell. Never raises -- the print is already written."""
    try:
        await _check(printer_id)
    except Exception:  # noqa: BLE001
        logger.warning("Printer %s life reminders not checked", printer_id, exc_info=True)


async def _check(printer_id: int) -> None:
    from backend.app.core.database import async_session
    from backend.app.services import downtime_records, spare_parts_stock
    from backend.app.services.notification_service import notification_service

    async with async_session() as db:
        printer = await db.get(Printer, printer_id)
        if printer is None:
            return
        pending = await _pending(db)
        subjects = await _printer_rows(db, [printer], pending)
        if await downtime_records.is_enabled(db):
            subjects += await _instance_rows(db, None, pending, printer_id=printer_id)
        notices = {
            instance.id: instance.life_notice
            for instance in (
                await db.execute(
                    select(SparePartInstance).where(
                        SparePartInstance.id.in_([r.subject.instance_id for r in subjects if r.subject.instance_id])
                    )
                )
            ).scalars()
        }
        announce = []
        for row in subjects:
            level = None if row.level == "ok" else row.level
            stored = printer.life_notice if row.subject.printer_id is not None else notices.get(row.subject.instance_id)
            if level == stored:
                continue
            if _RANK[level] > _RANK[stored]:
                announce.append({"name": row.label, "is_due": level == "due"})
            if row.subject.printer_id is not None:
                await db.execute(update(Printer).where(Printer.id == printer_id).values(life_notice=level))
            else:
                await spare_parts_stock.set_life_notice(db, row.subject.instance_id, level)
        # A printer that counts no life any more (its valuations deleted) keeps no old notice: a
        # new valuation that reaches its end reminds again.
        if printer.life_notice is not None and not any(row.subject.printer_id is not None for row in subjects):
            await db.execute(update(Printer).where(Printer.id == printer_id).values(life_notice=None))
        await db.commit()
        if announce:
            await notification_service.on_maintenance_due(printer_id, printer.name or "", announce, db)


async def announce_needs_action(line_ids: list[int]) -> None:
    """One admin inbox notice per act line whose money waits for a person; after the writer's
    commit, in a session of its own. Never raises: the stock change is already made."""
    if not line_ids:
        return
    try:
        await _announce(line_ids)
    except Exception:  # noqa: BLE001
        logger.warning("Equipment «needs action» notice not written", exc_info=True)


async def _announce(line_ids: list[int]) -> None:
    from backend.app.core.database import async_session
    from backend.app.models.spare_parts_stock import SparePartAct
    from backend.app.models.user import User
    from backend.app.services import notification_inbox, spare_parts_catalog
    from backend.app.services.notification_service import InternalTemplateNotReady, render_internal_event

    async with async_session() as db:
        for line_id in sorted(set(line_ids)):
            line = await db.get(SparePartActLine, line_id)
            if line is None:
                continue
            act = await db.get(SparePartAct, line.act_id)
            part = (await spare_parts_catalog.item_labels(db, [line.item_id])).get(line.item_id, ("", ""))[0]
            target = part
            if line.value_instance_id is not None:
                carrier = await db.get(SparePartInstance, line.value_instance_id)
                if carrier is not None:
                    target = (await spare_parts_catalog.item_labels(db, [carrier.item_id])).get(
                        carrier.item_id, (part, "")
                    )[0]
            elif line.value_printer_id is not None:
                target = await db.scalar(select(Printer.name).where(Printer.id == line.value_printer_id)) or ""
            amount = line.value_amount if line.value_amount is not None else abs(line.amount or 0)
            variables = {
                "part": part,
                "printer": (act.printer_name if act is not None else "") or "",
                "amount": f"{amount:.2f}",
                "target": target,
            }
            try:
                title, message = await render_internal_event(db, "equipment_needs_action", variables)
            except InternalTemplateNotReady:
                logger.warning("Equipment «needs action» notice for act line %s postponed: no template yet", line_id)
                continue
            if db.get_bind().dialect.name == "sqlite":
                # SQLite's write reservation first, as the other admin episodes take it.
                await db.execute(update(User).where(User.id == -1).values(id=User.id))
            batch = await notification_inbox.stage_admin_event(
                db,
                event_type="equipment_needs_action",
                episode_id=f"line:{line_id}",
                title=title,
                message=message,
                extra_data={"url": "/maintenance", "act_line_id": line_id},
            )
            await db.commit()
            await notification_inbox.dispatch_staged(batch)
