"""What BamDude stores under a Bambu Cloud preset's id follows the preset when an edit renumbers it (upstream #3930).

BamDude saves an edit of a Bambu Cloud preset by deleting the preset and posting
a copy (``BambuCloudService.update_setting``), and the copy has a new
``setting_id``. Everything stored under the old id would then name a preset that
no longer exists: a slicing pipeline's printer, process and filament presets (the
interface's saved slice settings), a spool's slicer preset (Spoolman's spools in
their extra fields), the cloud copy a local filament preset was pushed to, and a
Flow Rate calibration waiting for its second pass. ``follow`` moves those to the
new id, for both doors that edit a cloud preset: the Profiles page
(``PUT /cloud/settings/{id}``) and a push of a local preset (``filament_push``),
which moves every copy it renumbered in one call (``follow_many``).

Where a reference names its source (pipelines, a calibration's presets), only
Bambu Cloud ones move: a local or Orca preset with the same id string is another
preset. A spool's ``slicer_filament`` and a push's ``pushed_cloud_id`` hold a
bare id; a Bambu Cloud setting id is unique, so an exact match is that preset.
The user tier's mirrors of private cloud presets are the sync's own
(``filament_preset_sync``), which is asked to run once the references have moved
(``listings_changed``, called after ``follow``).

The cloud edit is done by the time this runs, so nothing here fails it: what
could not be moved keeps the old id, is logged, and is named in the answer
(``Followed.left_behind``) so the person is told. An edit that lost the preset
(deleted, and neither its copy nor the old one saved again) has no new id: what
still names the old one is named as lost (``database_lost``, ``spoolman_lost``),
and moves when the person creates the preset again from the editor. The editor
is handed a token for that (``lost_token``) and the create hands it back
(``replaces_token``): it proves this account, under this Bambu Cloud sign-in, lost
that id as a preset of that type, so a create can move only the references of a
preset its own edit lost.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, cast

from sqlalchemy import CursorResult, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.calibration_session import CalibrationSession
from backend.app.models.slicer_pipeline import SlicerPipeline
from backend.app.models.spool import Spool
from backend.app.models.user_filament import UserFilamentPreset

if TYPE_CHECKING:
    from backend.app.services.cloud_credentials import CredentialSnapshot

logger = logging.getLogger(__name__)

CLOUD_SOURCE = "cloud"  # a PresetRef's source for Bambu Cloud (slicer_pipeline: local / orca_cloud / cloud / standard)
# The Spoolman sweep runs inside the edit's request: a Spoolman that stops answering
# keeps the answer waiting no longer than this, and its spools are reported left behind.
SPOOLMAN_SECONDS = 20.0

# (old id, new id – None when the preset is gone with none, the name the new one was saved under)
Move = tuple[str, str | None, str | None]

# A lost preset's token is signed with this process's key: a restart forgets it, and the
# create then moves nothing and says so (``not_moved``).
_TOKEN_KEY = secrets.token_bytes(32)
LOST_TOKEN_SECONDS = 24 * 3600
_TOKEN_MAX_LENGTH = 4096


@dataclass
class Followed:
    """What ``follow`` could not move: ``left_behind`` names the places.

    ``database`` / ``spoolman``: references that still name the old id although a new one
    exists (a move that failed, or a create that could not confirm the loss);
    ``database_lost`` / ``spoolman_lost``: references to a preset gone with no new id yet.
    ``by_preset`` says the same per old id, for a door that answers per preset (a push).
    """

    left_behind: list[str] = field(default_factory=list)
    by_preset: dict[str, list[str]] = field(default_factory=dict)


def lost_token(credential: CredentialSnapshot, preset_type: str, setting_id: str) -> str:
    """A token proving that this account's edit lost ``setting_id``, a ``preset_type`` preset, with no new id.

    Bound to the BamDude account and to its Bambu Cloud sign-in: the credential's
    generation changes with every sign-in (another Bambu account or the same one again)
    and every renewal, so a token outlives none of them.
    """
    payload = {
        "account": credential.account_identity,
        "sign_in": credential.generation,
        "type": preset_type,
        "id": setting_id,
    }
    data = json.dumps({**payload, "expires": time.monotonic() + LOST_TOKEN_SECONDS}, sort_keys=True).encode()
    encoded = base64.urlsafe_b64encode(data).rstrip(b"=")
    return (encoded + b"." + hmac.new(_TOKEN_KEY, encoded, hashlib.sha256).hexdigest().encode()).decode()


def lost_setting_id(token: str | None, credential: CredentialSnapshot, preset_type: str) -> str | None:
    """The id ``token`` proves this account lost as a ``preset_type`` preset; None when it proves nothing.

    Nothing is proven by a token of another account, another Bambu Cloud sign-in or
    another type, an expired one, or one an earlier process signed.
    """
    if not isinstance(token, str) or len(token) > _TOKEN_MAX_LENGTH:
        return None
    try:
        encoded, signature = token.encode("ascii").split(b".")
        if not hmac.compare_digest(hmac.new(_TOKEN_KEY, encoded, hashlib.sha256).hexdigest().encode(), signature):
            return None
        payload = json.loads(base64.urlsafe_b64decode(encoded + b"=" * (-len(encoded) % 4)))
        if payload["account"] != credential.account_identity or payload["sign_in"] != credential.generation:
            return None
        if payload["type"] != preset_type:
            return None
        if time.monotonic() > payload["expires"]:
            return None
        setting_id = payload["id"]
    except (ValueError, KeyError, TypeError, UnicodeError):
        return None
    return setting_id if isinstance(setting_id, str) and setting_id else None


def listings_changed() -> None:
    """A Bambu Cloud preset was created, edited or deleted: the cached lists are dropped and the mirrors re-read.

    The Slice dialog's cloud list is cached for minutes; a cached list would still
    offer an edited preset under its old, deleted id, and a slice with it is refused.
    After an edit it is called once ``follow`` has committed: the mirror sync reads a
    pushed copy's row, and must find it already on the new id.
    """
    from backend.app.api.routes.slicer_presets import invalidate_cloud_presets  # noqa: PLC0415 -- the route module
    from backend.app.services.filament_preset_sync import request_sync_soon  # noqa: PLC0415

    invalidate_cloud_presets()
    request_sync_soon()


async def follow(db: AsyncSession, old_id: str, new_id: str | None, new_name: str | None = None) -> Followed:
    """Move every stored reference to Bambu Cloud preset ``old_id`` to ``new_id``; never raises.

    ``new_name``, when given, also becomes the name a spool shows beside the id.
    Commits ``db``; Spoolman is written after the commit.
    """
    return await follow_many(db, [(old_id, new_id, new_name)])


async def follow_many(db: AsyncSession, moves: Iterable[Move]) -> Followed:
    """``follow`` for several renumbered presets at once: one commit, one Spoolman sweep; never raises.

    A preset gone with no new id moves nothing: what still names it is reported left behind as lost.
    """
    moves = [(old_id, new_id, new_name) for old_id, new_id, new_name in moves if old_id and old_id != new_id]
    followed = Followed()
    renumbered = [move for move in moves if move[1]]
    gone = [old_id for old_id, new_id, _name in moves if not new_id]
    if renumbered:
        await _move(db, renumbered, followed)
    if gone:
        await _report_stranded(db, gone, followed, lost=True)
    return followed


async def report_unmoved(db: AsyncSession, old_id: str) -> Followed:
    """A preset was created again for ``old_id``, but the loss is unconfirmed: nothing moves, what names it is told.

    Ends ``db``'s read before Spoolman is asked; never raises.
    """
    followed = Followed()
    await _report_stranded(db, [old_id], followed, lost=False)
    return followed


async def _move(db: AsyncSession, moves: list[Move], followed: Followed) -> None:
    """Move the rows and the Spoolman spools of renumbered presets; what could not move is noted in ``followed``."""
    try:
        for old_id, new_id, new_name in moves:
            await _retarget_rows(db, old_id, cast(str, new_id), new_name)
        await db.commit()
    except Exception:  # noqa: BLE001 -- the cloud edit stands; the references keep the old id
        await db.rollback()
        logger.exception("Cloud presets were renumbered (%s), but their stored references could not be moved", moves)
        _note(followed, "database", [old_id for old_id, _new, _name in moves])
    try:
        async with asyncio.timeout(SPOOLMAN_SECONDS):
            complete = await _retarget_spoolman(moves)
    except Exception as exc:  # noqa: BLE001 -- unreachable, refused or too slow: those spools keep the old id
        logger.warning(
            "Cloud presets were renumbered (%s), but Spoolman spools could not be moved: %s",
            moves,
            str(exc) or type(exc).__name__,
        )
        complete = False
    if not complete:
        # One sweep for every move: which spools it missed is not known, so every moved preset is named.
        _note(followed, "spoolman", [old_id for old_id, _new, _name in moves])


async def _report_stranded(db: AsyncSession, old_ids: list[str], followed: Followed, *, lost: bool) -> None:
    """Presets nothing was moved from: whatever still names one is left behind (or might be, unread).

    ``lost``: gone with no new id (``database_lost`` / ``spoolman_lost``); else a new preset
    exists that the references could not be moved to (``database`` / ``spoolman``). The
    database read ends before Spoolman is asked: no transaction is held across its answer.
    """
    database, spoolman = ("database_lost", "spoolman_lost") if lost else ("database", "spoolman")
    try:
        named = [old_id for old_id in old_ids if await _rows_naming(db, old_id)]
        await db.commit()
    except Exception:  # noqa: BLE001 -- unread is not "nothing": the person is told to look
        await db.rollback()
        logger.exception("Could not read what still names the cloud presets %s", old_ids)
        named = list(old_ids)
    _note(followed, database, named)
    try:
        async with asyncio.timeout(SPOOLMAN_SECONDS):
            named = sorted(await _spoolman_naming(set(old_ids)))
    except Exception as exc:  # noqa: BLE001 -- unread is not "nothing"
        logger.warning("Could not read which Spoolman spools name the cloud presets %s: %s", old_ids, exc)
        named = list(old_ids)
    _note(followed, spoolman, named)
    if followed.left_behind:
        logger.warning(
            "Cloud presets %s %s; still named in: %s",
            old_ids,
            "are gone with no new id" if lost else "were created again, but their references stay",
            followed.left_behind,
        )


def _note(followed: Followed, place: str, old_ids: Iterable[str]) -> None:
    """``place`` holds references to each of ``old_ids`` that could not be moved; nothing when there are none."""
    for old_id in old_ids:
        if place not in followed.left_behind:
            followed.left_behind.append(place)
        places = followed.by_preset.setdefault(old_id, [])
        if place not in places:
            places.append(place)


async def _rows_naming(db: AsyncSession, old_id: str) -> bool:
    """Whether a row ``_retarget_rows`` would move still names Bambu Cloud preset ``old_id``."""
    from backend.app.services.calibration_archive_prune import TERMINAL_SESSION_STATES  # noqa: PLC0415

    pipelines = await db.execute(
        select(
            SlicerPipeline.printer_preset_source,
            SlicerPipeline.printer_preset_id,
            SlicerPipeline.process_preset_source,
            SlicerPipeline.process_preset_id,
            SlicerPipeline.filament_presets_json,
        ).where(
            or_(
                SlicerPipeline.printer_preset_id == old_id,
                SlicerPipeline.process_preset_id == old_id,
                SlicerPipeline.filament_presets_json.contains(old_id, autoescape=True),
            )
        )
    )
    for printer_source, printer_id, process_source, process_id, filaments in pipelines:
        if (printer_source, printer_id) == (CLOUD_SOURCE, old_id) or (process_source, process_id) == (
            CLOUD_SOURCE,
            old_id,
        ):
            return True
        # Moved onto itself: not None exactly when a Bambu Cloud reference names it.
        if _retarget_filaments(filaments, old_id, old_id) is not None:
            return True
    sessions = await db.execute(
        select(CalibrationSession.dispatch_args_json).where(
            CalibrationSession.status.not_in(TERMINAL_SESSION_STATES),
            CalibrationSession.dispatch_args_json.contains(old_id, autoescape=True),
        )
    )
    if any(_retarget_dispatch_args(args, old_id, old_id) is not None for (args,) in sessions):
        return True
    for column in (Spool.slicer_filament, UserFilamentPreset.pushed_cloud_id):
        if (await db.execute(select(column).where(column == old_id).limit(1))).first() is not None:
            return True
    return False


async def _spoolman_naming(old_ids: set[str]) -> set[str]:
    """Which of ``old_ids`` a Spoolman spool names as its slicer preset; none with Spoolman off."""
    from backend.app.api.routes._spoolman_helpers import _extract_extra_str  # noqa: PLC0415
    from backend.app.api.routes.spoolman_inventory import _client_for  # noqa: PLC0415
    from backend.app.services import spoolman_source_changes  # noqa: PLC0415

    source = await spoolman_source_changes.settled_snapshot()
    if not source.enabled:
        return set()
    client = await _client_for(source.enabled, source.url)
    return {
        named
        for spool in await client.get_all_spools(allow_archived=True)
        if (named := _extract_extra_str(spool.get("extra") or {}, "bambu_slicer_filament")) in old_ids
    }


def _is_cloud_ref(ref, old_id: str) -> bool:
    return isinstance(ref, dict) and ref.get("source") == CLOUD_SOURCE and ref.get("id") == old_id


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
        if _is_cloud_ref(ref, old_id):
            ref["id"] = new_id
            changed = True
    return json.dumps(refs) if changed else None


def _retarget_dispatch_args(dispatch_args_json: str | None, old_id: str, new_id: str) -> str | None:
    """A calibration's stored presets with ``old_id`` moved to ``new_id``, or None when nothing changed."""
    try:
        args = json.loads(dispatch_args_json or "{}")
    except (TypeError, ValueError):
        return None
    if not isinstance(args, dict):
        return None
    refs = [args.get("printer_preset"), args.get("process_preset")]
    if isinstance(args.get("filament_presets"), list):
        refs.extend(args["filament_presets"])
    changed = False
    for ref in refs:
        if _is_cloud_ref(ref, old_id):
            ref["id"] = new_id
            changed = True
    return json.dumps(args, default=str) if changed else None


async def _retarget_rows(db: AsyncSession, old_id: str, new_id: str, new_name: str | None) -> None:
    """Move the rows of one renumbered preset; flushes, the caller commits."""
    from backend.app.services.calibration_archive_prune import TERMINAL_SESSION_STATES  # noqa: PLC0415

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

    # A Flow Rate calibration slices its second pass from the presets its first was
    # sliced with; one still open would slice it with the deleted id.
    sessions = (
        (
            await db.execute(
                select(CalibrationSession).where(
                    CalibrationSession.status.not_in(TERMINAL_SESSION_STATES),
                    CalibrationSession.dispatch_args_json.contains(old_id, autoescape=True),
                )
            )
        )
        .scalars()
        .all()
    )
    moved_sessions = 0
    for session in sessions:
        args = _retarget_dispatch_args(session.dispatch_args_json, old_id, new_id)
        if args is not None:
            session.dispatch_args_json = args
            moved_sessions += 1

    spool_values: dict[str, str] = {"slicer_filament": new_id}
    if new_name:
        spool_values["slicer_filament_name"] = _fit(new_name, Spool.slicer_filament_name)
    moved_spools = await _update(db, update(Spool).where(Spool.slicer_filament == old_id).values(**spool_values))
    moved_pushes = await _update(
        db,
        update(UserFilamentPreset).where(UserFilamentPreset.pushed_cloud_id == old_id).values(pushed_cloud_id=new_id),
    )
    await db.flush()
    if moved_pipelines or moved_sessions or moved_spools or moved_pushes:
        logger.info(
            "Cloud preset %s is now %s: moved %d pipeline(s), %d calibration(s), %d spool(s) and %d pushed preset(s)",
            old_id,
            new_id,
            moved_pipelines,
            moved_sessions,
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


async def _retarget_spoolman(moves: list[Move]) -> bool:
    """Move Spoolman spools whose slicer preset was renumbered; True when none is left behind.

    Spoolman keeps a spool's preset in its extra fields, so this writes to the
    Spoolman server named by one settled snapshot of the source, and stops when
    the source changes on the way. Spoolman off leaves nothing behind; a spool it
    refuses is skipped and the others still move. A name field Spoolman will not
    create costs the shown name, never the id: the spools move without it.
    """
    from backend.app.api.routes._spoolman_helpers import _extract_extra_str  # noqa: PLC0415
    from backend.app.api.routes.spoolman_inventory import _client_for  # noqa: PLC0415
    from backend.app.services import spoolman_source, spoolman_source_changes  # noqa: PLC0415

    source = await spoolman_source_changes.settled_snapshot()
    if not source.enabled:
        return True
    client = await _client_for(source.enabled, source.url)
    renumbered = {old_id: (cast(str, new_id), new_name) for old_id, new_id, new_name in moves}
    moved = refused = 0
    name_field: bool | None = None  # unknown until a spool needs it; False when Spoolman refused it
    for spool in await client.get_all_spools(allow_archived=True):
        target = renumbered.get(_extract_extra_str(spool.get("extra") or {}, "bambu_slicer_filament") or "")
        if target is None:
            continue
        if spoolman_source.generation() != source.generation:
            logger.info("Spoolman's source changed while renumbered cloud presets moved: stopped after %d", moved)
            return False
        new_id, new_name = target
        fields = {"bambu_slicer_filament": json.dumps(new_id)}
        if new_name and name_field is None:
            try:
                await client.ensure_extra_field("bambu_slicer_filament_name")
                name_field = True
            except Exception as exc:  # noqa: BLE001 -- the ids still move, without the shown name
                logger.warning("Spoolman refused the slicer preset name field; spools move without it: %s", exc)
                name_field = False
        if new_name and name_field:
            fields["bambu_slicer_filament_name"] = json.dumps(new_name)
        try:
            await client.merge_spool_extra(spool["id"], fields)
        except Exception as exc:  # noqa: BLE001 -- one spool refused: the others still move
            refused += 1
            logger.warning("Spoolman spool %s keeps a renumbered cloud preset's old id: %s", spool["id"], exc)
            continue
        moved += 1
    if moved:
        logger.info("Renumbered cloud presets: moved %d Spoolman spool(s)", moved)
    return refused == 0
