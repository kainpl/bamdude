"""What BamDude stores under a Bambu Cloud preset's id follows the preset when an edit renumbers it (upstream #3930).

Bambu Cloud has no update call: an edit deletes the preset and creates it again,
and the copy has a new ``setting_id``. Everything stored under the old id would
then name a preset that no longer exists: a slicing pipeline's printer, process
and filament presets, a spool's slicer preset (Spoolman's spools in their extra
fields) and the cloud copy a local filament preset was pushed to. ``follow``
moves those to the new id, for both doors that edit a cloud preset: the Profiles
page (``PUT /cloud/settings/{id}``) and a push of a local preset
(``filament_push``).

Where a reference names its source (pipelines), only Bambu Cloud ones move: a
local or Orca preset with the same id string is another preset. A spool's
``slicer_filament`` and a push's ``pushed_cloud_id`` hold a bare id; a Bambu
Cloud setting id is unique, so an exact match is that preset. The user tier's
mirrors of private cloud presets are the sync's own (``filament_preset_sync``),
which is asked to run soon.

The cloud edit is done by the time this runs, so nothing here fails it: an error
is logged, and the references keep the old id.
"""

from __future__ import annotations

import json
import logging
from typing import cast

from sqlalchemy import CursorResult, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.slicer_pipeline import SlicerPipeline
from backend.app.models.spool import Spool
from backend.app.models.user_filament import UserFilamentPreset

logger = logging.getLogger(__name__)

CLOUD_SOURCE = "cloud"  # a PresetRef's source for Bambu Cloud (slicer_pipeline: local / orca_cloud / cloud / standard)


def listings_changed() -> None:
    """A Bambu Cloud preset was created, edited or deleted: the cached lists are dropped and the mirrors re-read.

    The Slice dialog's cloud list is cached for minutes; a cached list would still
    offer an edited preset under its old, deleted id, and a slice with it is refused.
    """
    from backend.app.api.routes.slicer_presets import invalidate_cloud_presets  # noqa: PLC0415 -- the route module
    from backend.app.services.filament_preset_sync import request_sync_soon  # noqa: PLC0415

    invalidate_cloud_presets()
    request_sync_soon()


async def follow(db: AsyncSession, old_id: str, new_id: str | None, new_name: str | None = None) -> None:
    """Move every stored reference to Bambu Cloud preset ``old_id`` to ``new_id``; never raises.

    ``new_name``, when given, also becomes the name a spool shows beside the id.
    Commits ``db``; Spoolman is written after the commit.
    """
    if not old_id or not new_id or old_id == new_id:
        return
    try:
        await _retarget_rows(db, old_id, new_id, new_name)
    except Exception:  # noqa: BLE001 -- the cloud edit stands; the references keep the old id
        await db.rollback()
        logger.exception("Cloud preset %s is now %s, but its stored references could not be moved", old_id, new_id)
    try:
        await _retarget_spoolman(old_id, new_id, new_name)
    except Exception:  # noqa: BLE001 -- Spoolman is off, unreachable or refused: those spools keep the old id
        logger.exception("Cloud preset %s is now %s, but Spoolman spools could not be moved", old_id, new_id)


def _retarget_filaments(filament_presets_json: str | None, old_id: str, new_id: str) -> str | None:
    """The pipeline's filament list with ``old_id`` moved to ``new_id``, or None when nothing changed."""
    try:
        refs = json.loads(filament_presets_json or "[]")
    except (TypeError, ValueError):
        return None
    if not isinstance(refs, list):
        return None
    changed = False
    for ref in refs:
        if isinstance(ref, dict) and ref.get("source") == CLOUD_SOURCE and ref.get("id") == old_id:
            ref["id"] = new_id
            changed = True
    return json.dumps(refs) if changed else None


async def _retarget_rows(db: AsyncSession, old_id: str, new_id: str, new_name: str | None) -> None:
    pipelines = (
        (
            await db.execute(
                select(SlicerPipeline).where(
                    or_(
                        SlicerPipeline.printer_preset_id == old_id,
                        SlicerPipeline.process_preset_id == old_id,
                        SlicerPipeline.filament_presets_json.contains(old_id, autoescape=True),
                    )
                )
            )
        )
        .scalars()
        .all()
    )
    moved_pipelines = 0
    for pipeline in pipelines:
        changed = False
        if pipeline.printer_preset_source == CLOUD_SOURCE and pipeline.printer_preset_id == old_id:
            pipeline.printer_preset_id = new_id
            changed = True
        if pipeline.process_preset_source == CLOUD_SOURCE and pipeline.process_preset_id == old_id:
            pipeline.process_preset_id = new_id
            changed = True
        filaments = _retarget_filaments(pipeline.filament_presets_json, old_id, new_id)
        if filaments is not None:
            pipeline.filament_presets_json = filaments
            changed = True
        moved_pipelines += changed

    spool_values: dict[str, str] = {"slicer_filament": new_id}
    if new_name:
        spool_values["slicer_filament_name"] = _fit(new_name, Spool.slicer_filament_name)
    moved_spools = await _update(db, update(Spool).where(Spool.slicer_filament == old_id).values(**spool_values))
    moved_pushes = await _update(
        db,
        update(UserFilamentPreset).where(UserFilamentPreset.pushed_cloud_id == old_id).values(pushed_cloud_id=new_id),
    )
    await db.commit()
    if moved_pipelines or moved_spools or moved_pushes:
        logger.info(
            "Cloud preset %s is now %s: moved %d pipeline(s), %d spool(s) and %d pushed preset(s)",
            old_id,
            new_id,
            moved_pipelines,
            moved_spools,
            moved_pushes,
        )


def _fit(name: str, column) -> str:
    """``name`` cut to the column's width: PostgreSQL refuses a longer one, and an edit allows any."""
    length = getattr(column.type, "length", None)
    return name[:length] if length else name


async def _update(db: AsyncSession, statement) -> int:
    """Run one UPDATE; the number of rows it changed."""
    result = cast(CursorResult, await db.execute(statement.execution_options(synchronize_session=False)))
    return result.rowcount or 0


async def _retarget_spoolman(old_id: str, new_id: str, new_name: str | None) -> None:
    """Move Spoolman spools whose slicer preset is ``old_id`` to ``new_id``; nothing when Spoolman is off.

    Spoolman keeps a spool's preset in its extra fields, so this writes to the
    Spoolman server named by one settled snapshot of the source, and stops when
    the source changes on the way.
    """
    from backend.app.api.routes._spoolman_helpers import _extract_extra_str  # noqa: PLC0415
    from backend.app.api.routes.spoolman_inventory import _client_for  # noqa: PLC0415
    from backend.app.services import spoolman_source, spoolman_source_changes  # noqa: PLC0415

    source = await spoolman_source_changes.settled_snapshot()
    if not source.enabled:
        return
    client = await _client_for(source.enabled, source.url)
    moved = 0
    for spool in await client.get_all_spools(allow_archived=True):
        if _extract_extra_str(spool.get("extra") or {}, "bambu_slicer_filament") != old_id:
            continue
        if spoolman_source.generation() != source.generation:
            logger.info("Spoolman's source changed while cloud preset %s moved to %s: stopped", old_id, new_id)
            break
        fields = {"bambu_slicer_filament": json.dumps(new_id)}
        if new_name:
            await client.ensure_extra_field("bambu_slicer_filament_name")
            fields["bambu_slicer_filament_name"] = json.dumps(new_name)
        await client.merge_spool_extra(spool["id"], fields)
        moved += 1
    if moved:
        logger.info("Cloud preset %s is now %s: moved %d Spoolman spool(s)", old_id, new_id, moved)
