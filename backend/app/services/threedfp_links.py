"""A spool's link to a 3D Filament Profiles filament: one reader, one writer, the doors that remove it.

A built-in spool's link is its id's, and goes with the spool through
:func:`delete_for_spools` -- every door that deletes a built-in spool calls it (SQLite
enforces no foreign key here, and a cascade is no door).

A Spoolman spool's link names a number, and a number proves nothing alone (m266): the
link keeps the ``registered`` stamp of the spool it was made for, and :func:`read`
judges it by ``spoolman_spool_identity.verdict`` each time:

- ``same`` -- shown;
- ``unknown`` (a link without a stamp) -- the spool's stamp is adopted, the link shown;
- ``other`` / ``gone`` -- the link was another spool's: not shown, and removed;
- Spoolman did not answer -- shown as stored; nothing is removed.

Writes of a Spoolman link happen under the source guard, at the generation the spool
was read under; a Spoolman spool's delete (``spoolman_delete._clean_up``) and a change of
the Spoolman database (``spoolman_spool_identity.clear_all``) remove them.
"""

from __future__ import annotations

import logging
from typing import Literal

from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core import database
from backend.app.models.spool import Spool
from backend.app.models.threedfp_spool_link import ThreeDfpSpoolLink

logger = logging.getLogger(__name__)

Inventory = Literal["inventory", "spoolman"]


def _of(inventory: Inventory, spool_id: int):
    if inventory == "inventory":
        return ThreeDfpSpoolLink.spool_id == spool_id
    return ThreeDfpSpoolLink.spoolman_spool_id == spool_id


async def delete_for_spools(db: AsyncSession, spool_ids: list[int]) -> None:
    """The built-in spools' links -- the caller's transaction, before it deletes the spools."""
    if spool_ids:
        await db.execute(delete(ThreeDfpSpoolLink).where(ThreeDfpSpoolLink.spool_id.in_(spool_ids)))


async def delete_for_spoolman(db: AsyncSession, number: int) -> None:
    """A deleted Spoolman spool's link -- the caller's transaction, under the source guard."""
    await db.execute(delete(ThreeDfpSpoolLink).where(ThreeDfpSpoolLink.spoolman_spool_id == number))


# --- reading ------------------------------------------------------------------


async def read(db: AsyncSession, inventory: Inventory, spool_id: int) -> int | None:
    """The 3DFP filament the spool is linked to, judged as the module says."""
    link = (await db.execute(select(ThreeDfpSpoolLink).where(_of(inventory, spool_id)))).scalar_one_or_none()
    if link is None:
        return None
    if inventory == "inventory":
        return link.filament_id
    filament_id, stored = link.filament_id, link.spoolman_registered
    await db.commit()
    return await _judge(spool_id, filament_id, stored)


async def _judge(number: int, filament_id: int, stored: str | None) -> int | None:
    from backend.app.api.routes.spoolman_inventory import _client_for  # noqa: PLC0415
    from backend.app.services import (  # noqa: PLC0415
        spoolman_source,
        spoolman_source_changes,
        spoolman_spool_identity as identity,  # noqa: PLC0415
    )
    from backend.app.services.spoolman import SpoolmanNotFoundError  # noqa: PLC0415

    try:
        source = await spoolman_source_changes.settled_snapshot()
        if not source.enabled:
            return filament_id
        client = await _client_for(source.enabled, source.url)
        try:
            spool = await client.get_spool(number)
        except SpoolmanNotFoundError:
            spool = None
    except Exception as exc:  # noqa: BLE001 -- Spoolman did not answer: the link stands as stored
        logger.info("3DFP link of Spoolman spool %s kept unjudged: %s", number, exc)
        return filament_id

    verdict = identity.verdict(stored, spool)
    if verdict == identity.SAME:
        return filament_id
    try:
        async with spoolman_source.guard():
            if spoolman_source.generation() != source.generation:
                return filament_id
            async with database.async_session() as db:
                if verdict == identity.UNKNOWN:
                    await db.execute(
                        update(ThreeDfpSpoolLink)
                        .where(
                            ThreeDfpSpoolLink.spoolman_spool_id == number,
                            ThreeDfpSpoolLink.spoolman_registered.is_(None),
                        )
                        .values(spoolman_registered=identity.stamp_of(spool))
                        .execution_options(synchronize_session=False)
                    )
                else:
                    # Only the link that was judged: a link re-made meanwhile is the new spool's.
                    await db.execute(
                        delete(ThreeDfpSpoolLink).where(
                            ThreeDfpSpoolLink.spoolman_spool_id == number,
                            ThreeDfpSpoolLink.spoolman_registered == stored,
                        )
                    )
                await db.commit()
    except Exception:  # noqa: BLE001 -- the next read judges again
        logger.exception("Could not settle the 3DFP link of Spoolman spool %s", number)
        return filament_id
    if verdict == identity.UNKNOWN:
        return filament_id
    logger.info("Removed the 3DFP link of Spoolman spool %s: the number now names another spool", number)
    return None


# --- writing ------------------------------------------------------------------


async def write(db: AsyncSession, inventory: Inventory, spool_id: int, filament_id: int | None) -> int | None:
    """Link the spool to ``filament_id``, or unlink it with None; 404 when the spool is not there."""
    if inventory == "inventory":
        if (await db.execute(select(Spool.id).where(Spool.id == spool_id))).scalar_one_or_none() is None:
            raise HTTPException(status_code=404, detail="Spool not found")
        await _store(db, inventory, spool_id, filament_id, stamp=None)
        await db.commit()
        return filament_id
    return await _write_spoolman(db, spool_id, filament_id)


async def _write_spoolman(db: AsyncSession, number: int, filament_id: int | None) -> int | None:
    from backend.app.api.routes.spoolman_inventory import _client_for, _translate_spoolman_errors  # noqa: PLC0415
    from backend.app.services import (  # noqa: PLC0415
        spoolman_source,
        spoolman_source_changes,
        spoolman_spool_identity as identity,  # noqa: PLC0415
    )

    await db.commit()
    try:
        source = await spoolman_source_changes.settled_snapshot()
    except spoolman_source_changes.SourceUnsettled:
        raise spoolman_source_changes.source_changed() from None
    client = await _client_for(source.enabled, source.url)
    # The spool the link is made for: Spoolman's own 404 is "not there", anything else a failure.
    async with _translate_spoolman_errors():
        spool = await client.get_spool(number)
    async with spoolman_source.guard(db):
        if spoolman_source.generation() != source.generation:
            raise spoolman_source_changes.source_changed()
        await _store(db, "spoolman", number, filament_id, stamp=identity.stamp_of(spool))
        await db.commit()
    return filament_id


async def _store(
    db: AsyncSession, inventory: Inventory, spool_id: int, filament_id: int | None, *, stamp: str | None
) -> None:
    link = (await db.execute(select(ThreeDfpSpoolLink).where(_of(inventory, spool_id)))).scalar_one_or_none()
    if filament_id is None:
        if link is not None:
            await db.delete(link)
        return
    if link is None:
        db.add(
            ThreeDfpSpoolLink(
                spool_id=spool_id if inventory == "inventory" else None,
                spoolman_spool_id=spool_id if inventory == "spoolman" else None,
                spoolman_registered=stamp,
                filament_id=filament_id,
            )
        )
        return
    link.filament_id = filament_id
    if inventory == "spoolman":
        link.spoolman_registered = stamp
