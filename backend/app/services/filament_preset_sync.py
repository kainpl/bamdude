"""Server-only mirrors of PRIVATE cloud filament presets (spec A §3). The
browser never talks to the clouds (CSP) and the server owns the tokens, so
this loop is the sole writer of user_filament_presets rows with
source='cloud_*'.

Asymmetric resolution, per the verified contracts (vault
60-specs/bs-filament-preset-system §11):
- Bambu's LISTING is pre-enriched — filament_id comes straight off the row.
- Orca enriches nothing — a root carries filament_id in content, a child
  resolves by walking its `inherits` NAME against the orca system catalog.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.user import User
from backend.app.models.user_filament import UserFilamentFamily, UserFilamentPreset
from backend.app.services import cloud_credentials
from backend.app.utils import filament_catalog as catalog
from backend.app.utils.slicer_strings import first_slicer_string, preset_vendor

logger = logging.getLogger(__name__)

SYNC_INTERVAL_S = 300  # 5 min (spec A §3)


@dataclass
class SyncOutcome:
    ok: bool
    upserted: int = 0
    deleted: int = 0
    families_added: int = 0
    detail: str = ""


async def _build_bambu_cloud(db: AsyncSession, user: User | None):
    """Patch-point for tests. Delegates to routes/cloud.py::build_authenticated_cloud."""
    from backend.app.api.routes.cloud import build_authenticated_cloud

    return await build_authenticated_cloud(db, user)


async def build_authenticated_service(db: AsyncSession, user: User | None):
    """Patch-point for tests; the ONE shared Orca refresh path (Task 7's goal).

    Delegates to the route-layer builder so the JIT-refreshed, rotated token
    pair is always persisted through the same code the routes use — Orca's
    refresh tokens are one-shot outside a ~60s grace window, so a second
    persistence path would eventually revoke the pairing.
    """
    from backend.app.api.routes.orca_cloud import _build_authenticated_service

    return await _build_authenticated_service(db, user)


def _alias_of(name: str) -> str:
    return name.split("@")[0].strip() if "@" in name else name.strip()


def _scalar(value):
    """The first item of an option a profile stores per extruder.

    A JSON list gives its first element as before. A string goes through the
    one decoder of the slicer's INI form (:func:`first_slicer_string`): Orca
    Cloud can hand ``filament_type`` over as ``'"PETG"'``, and stored raw the
    mirror's material would carry the quotes.
    """
    if isinstance(value, list):
        value = value[0] if value else None
    if isinstance(value, str):
        return first_slicer_string(value)
    return value


def _int_or_none(value):
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return None


async def _upsert_family(
    db: AsyncSession,
    *,
    filament_id: str,
    ecosystem: str,
    name: str,
    vendor: str | None,
    filament_type: str | None,
    origin: str,
) -> bool:
    """Ensure a custom-family row exists for a P-hash the system catalog lacks.
    Returns True when a new row was added."""
    if catalog.get_family(filament_id):
        return False
    # id-global lookup: a filament_id is a content hash of the name, so the
    # same id in another ecosystem IS this family (spec B groundwork).
    existing = (
        (await db.execute(select(UserFilamentFamily).where(UserFilamentFamily.filament_id == filament_id)))
        .scalars()
        .first()
    )
    if existing:
        existing.orphaned = False
        if vendor and not existing.vendor:
            existing.vendor = vendor  # its first preset named none
        return False
    db.add(
        UserFilamentFamily(
            filament_id=filament_id,
            ecosystem=ecosystem,
            alias=_alias_of(name),
            vendor=vendor,
            filament_type=filament_type,
            origin=origin,
        )
    )
    return True


def _verbatim(value) -> str | None:
    """A cloud timestamp as the ``String`` column stores it.

    Both clouds send ``updated_time`` as an integer (Unix seconds). SQLite kept
    the int in the VARCHAR column without a word; PostgreSQL's driver refuses
    it ("expected str, got int") and the whole sync tick failed — found the
    first time a real database ran on the bundled PostgreSQL.
    """
    return None if value is None else str(value)


async def _reconcile(
    db: AsyncSession,
    *,
    owner_id: int | None,
    ecosystem: str,
    source: str,
    incoming: dict[str, dict],
    captured,
) -> SyncOutcome:
    """incoming: cloud_id -> column dict. Upserts + deletes + family upkeep."""
    from backend.app.services.cloud_credentials import guard_snapshot

    await guard_snapshot(db, captured)
    outcome = SyncOutcome(ok=True)
    existing_rows = (
        (
            await db.execute(
                select(UserFilamentPreset).where(
                    UserFilamentPreset.owner_user_id == owner_id,
                    UserFilamentPreset.ecosystem == ecosystem,
                    UserFilamentPreset.source == source,
                )
            )
        )
        .scalars()
        .all()
    )
    existing = {r.cloud_id: r for r in existing_rows}

    for cloud_id, cols in incoming.items():
        row = existing.get(cloud_id)
        if row is None:
            db.add(
                UserFilamentPreset(
                    owner_user_id=owner_id, ecosystem=ecosystem, source=source, cloud_id=cloud_id, **cols
                )
            )
        else:
            for key, value in cols.items():
                setattr(row, key, value)
        outcome.upserted += 1
        fid = cols.get("family_filament_id")
        if fid and await _upsert_family(
            db,
            filament_id=fid,
            ecosystem=ecosystem,
            name=cols["name"],
            vendor=cols.get("vendor"),
            filament_type=cols.get("filament_type"),
            origin=source,
        ):
            outcome.families_added += 1

    vanished = set(existing) - set(incoming)
    for cloud_id in vanished:
        await db.delete(existing[cloud_id])
        outcome.deleted += 1

    if vanished:
        # A family nobody mirrors anymore is marked orphaned, never deleted —
        # spools / filament_calibration rows may still reference the id.
        remaining_fids = {c.get("family_filament_id") for c in incoming.values()}
        user_fams = (
            (await db.execute(select(UserFilamentFamily).where(UserFilamentFamily.ecosystem == ecosystem)))
            .scalars()
            .all()
        )
        for fam in user_fams:
            if fam.origin == source and fam.filament_id not in remaining_fids:
                fam.orphaned = True

    # A family minted under one of OrcaSlicer's own "OF…" ids, by a pull made
    # before those were translated: no printer resolves that id, and the rows
    # above have just been re-derived onto Bambu's. Out of the picker — marked,
    # never deleted, as every family: a spool may still name it.
    for fam in (
        (await db.execute(select(UserFilamentFamily).where(UserFilamentFamily.orphaned.is_(False)))).scalars().all()
    ):
        if catalog.bambu_filament_id(fam.filament_id) != fam.filament_id:
            fam.orphaned = True

    await db.commit()
    return outcome


async def sync_bambu_presets_for_user(db: AsyncSession, user: User | None) -> SyncOutcome:
    cloud = await _build_bambu_cloud(db, user)
    if cloud is None or not cloud.is_authenticated:
        if cloud is not None:
            await cloud.close()
        return SyncOutcome(ok=False, detail="bambu cloud not connected")
    try:
        listing = await cloud.get_slicer_settings()
    except Exception as e:  # noqa: BLE001 — sync must never crash the loop
        logger.info("bambu preset sync failed: %s", e)
        return SyncOutcome(ok=False, detail=str(e))
    finally:
        await cloud.close()

    private = ((listing.get("filament") or {}).get("private")) or []
    incoming: dict[str, dict] = {}
    for row in private:
        sid = row.get("setting_id")
        if not sid:
            continue
        temps = row.get("nozzle_temperature") or [None, None]
        incoming[sid] = {
            "name": row.get("name") or "",
            "family_filament_id": row.get("filament_id"),  # pre-resolved by the cloud
            "base_ref": row.get("base_id"),
            "vendor": preset_vendor(row.get("filament_vendor")),
            "filament_type": row.get("filament_type"),
            "nozzle_temp_min": temps[0] if len(temps) > 0 else None,
            "nozzle_temp_max": temps[1] if len(temps) > 1 else None,
            "updated_time": _verbatim(row.get("update_time")),
        }
    # Spec B §5 dedup: a listing row whose setting_id equals a local row's
    # pushed_cloud_id is OUR pushed copy — the local row IS the identity, so
    # it never mints a cloud_bambu duplicate. A pushed id gone from the
    # listing means the copy was deleted in BS: the family shows as
    # no-longer-pushed.
    from backend.app.services.cloud_credentials import guard_snapshot

    captured = cloud.credential_snapshot
    await guard_snapshot(db, captured)
    pushed_rows = (
        (
            await db.execute(
                select(UserFilamentPreset).where(
                    UserFilamentPreset.source == "local",
                    UserFilamentPreset.bambu_pushed_owner_identity == captured.account_identity,
                    UserFilamentPreset.pushed_cloud_id.is_not(None),
                )
            )
        )
        .scalars()
        .all()
    )
    for row in pushed_rows:
        if row.pushed_cloud_id in incoming:
            incoming.pop(row.pushed_cloud_id)
        else:
            row.pushed_cloud_id = None
            row.pushed_at = None
            row.push_dirty = False

    owner_id = user.id if user is not None else None
    return await _reconcile(
        db, owner_id=owner_id, ecosystem="bambu", source="cloud_bambu", incoming=incoming, captured=captured
    )


# How far a profile's ``inherits`` is followed through the user's own profiles.
_INHERIT_HOPS = 5


def _orca_family_id(content: dict, siblings: dict[str, dict] | None = None) -> str | None:
    """The family an Orca profile belongs to, as the id a PRINTER knows.

    Its own ``filament_id`` first — through ``catalog.bambu_filament_id``, the
    one place OrcaSlicer's own "OF…" ids become Bambu's (an Orca id the table
    lacks is no id at all). A profile that stores only a diff takes its
    parent's (upstream #3216): another of the user's profiles (``siblings``, by
    name, up to ``_INHERIT_HOPS``), else the system preset of that exact name,
    else — for a system preset of a printer the catalogue does not carry — the
    family named before the "@".
    """
    siblings = siblings or {}
    current = content
    seen: set[str] = set()
    for _hop in range(_INHERIT_HOPS + 1):
        own = catalog.bambu_filament_id(str(_scalar(current.get("filament_id")) or ""))
        if own:
            return own
        inherits = str(_scalar(current.get("inherits")) or "").strip()
        if not inherits or inherits in seen:
            return None
        seen.add(inherits)
        parent = siblings.get(inherits)
        if isinstance(parent, dict):
            current = parent
            continue
        preset = catalog.preset_by_name(inherits, "orca") or catalog.preset_by_name(inherits, "bambu")
        if preset:
            return preset.filament_id
        family = catalog.family_by_alias(_alias_of(inherits)) if "@" in inherits else None
        return family.filament_id if family else None
    return None


async def sync_orca_presets_for_user(db: AsyncSession, user: User | None) -> SyncOutcome:
    try:
        svc = await build_authenticated_service(db, user)
    except Exception as e:  # noqa: BLE001 — includes HTTPException("not connected")
        return SyncOutcome(ok=False, detail=str(e))
    try:
        profiles = await svc.list_profiles()
    except Exception as e:  # noqa: BLE001
        logger.info("orca preset sync failed: %s", e)
        return SyncOutcome(ok=False, detail=str(e))
    finally:
        await svc.close()

    # Two passes: a profile may inherit another of the user's own, so every
    # filament profile of the pull is known by name before any family is asked.
    parsed: list[tuple[dict, dict]] = []
    siblings: dict[str, dict] = {}
    for profile in profiles:
        content = profile.get("content") or {}
        if isinstance(content, str):
            try:
                content = json.loads(content)
            except ValueError:
                content = {}
        if (content.get("type") or "") != "filament":
            continue
        parsed.append((profile, content))
        name = str(profile.get("name") or content.get("name") or "").strip()
        if name:
            siblings.setdefault(name, content)

    incoming: dict[str, dict] = {}
    for profile, content in parsed:
        pid = str(profile.get("id") or "")
        if not pid:
            continue
        incoming[pid] = {
            "name": profile.get("name") or content.get("name") or "",
            "family_filament_id": _orca_family_id(content, siblings),
            "base_ref": content.get("inherits") or None,
            "vendor": preset_vendor(content.get("filament_vendor")),
            "filament_type": _scalar(content.get("filament_type")),
            "nozzle_temp_min": _int_or_none(_scalar(content.get("nozzle_temperature_range_low"))),
            "nozzle_temp_max": _int_or_none(_scalar(content.get("nozzle_temperature_range_high"))),
            "updated_time": _verbatim(profile.get("updated_time")),
        }
    # Own-push dedup (Orca mirror of the §5 rule): a pulled profile whose id
    # equals a local row's orca_pushed_profile_id is OUR pushed copy — the
    # local row IS the identity, so it never mints a cloud_orca duplicate.
    # ⚠️ The vanish check runs against the FULL pull id set, not the
    # filament-filtered ``incoming`` — a pushed profile the type filter
    # skipped must not read as deleted-in-the-cloud.
    all_pulled_ids = {str(p.get("id")) for p in profiles if p.get("id")}
    from backend.app.services.cloud_credentials import guard_snapshot

    captured = svc.credential_snapshot
    await guard_snapshot(db, captured)
    pushed_rows = (
        (
            await db.execute(
                select(UserFilamentPreset).where(
                    UserFilamentPreset.source == "local",
                    UserFilamentPreset.orca_pushed_owner_identity == captured.account_identity,
                    UserFilamentPreset.orca_pushed_profile_id.is_not(None),
                )
            )
        )
        .scalars()
        .all()
    )
    for row in pushed_rows:
        if row.orca_pushed_profile_id in incoming:
            incoming.pop(row.orca_pushed_profile_id)
        elif row.orca_pushed_profile_id not in all_pulled_ids:
            row.orca_pushed_profile_id = None
            row.orca_pushed_at = None
            row.orca_push_dirty = False
            row.orca_pushed_updated_time = None

    owner_id = user.id if user is not None else None
    return await _reconcile(
        db, owner_id=owner_id, ecosystem="orca", source="cloud_orca", incoming=incoming, captured=captured
    )


# ---------------------------------------------------------------------------
# Local preset absorption (spec A §3): identity link rows for LocalPresets,
# written on their own CRUD path, not by the cloud loop.
# ---------------------------------------------------------------------------


async def absorb_local_preset(db: AsyncSession, preset) -> None:
    """Upsert the identity link row for one filament LocalPreset."""
    if preset.preset_type != "filament":
        return
    try:
        content = json.loads(preset.setting or "{}")
    except ValueError:
        content = {}
    fid = _orca_family_id(content)
    existing = (
        (await db.execute(select(UserFilamentPreset).where(UserFilamentPreset.local_preset_id == preset.id)))
        .scalars()
        .first()
    )
    cols = {
        "name": preset.name,
        "family_filament_id": str(fid) if fid else None,
        "base_ref": content.get("inherits") or None,
        "vendor": preset_vendor(content.get("filament_vendor")),
        "filament_type": _scalar(content.get("filament_type")) or preset.filament_type,
        "nozzle_temp_min": preset.nozzle_temp_min,
        "nozzle_temp_max": preset.nozzle_temp_max,
    }
    if existing is None:
        db.add(
            UserFilamentPreset(
                owner_user_id=None,
                ecosystem="orca",
                source="local",
                cloud_id=None,
                local_preset_id=preset.id,
                **cols,
            )
        )
    else:
        for key, value in cols.items():
            setattr(existing, key, value)
    if fid:
        await _upsert_family(
            db,
            filament_id=str(fid),
            ecosystem="orca",
            name=preset.name,
            vendor=cols["vendor"],
            filament_type=cols["filament_type"],
            origin="local",
        )


async def drop_local_preset_row(db: AsyncSession, preset_id: int) -> None:
    row = (
        (await db.execute(select(UserFilamentPreset).where(UserFilamentPreset.local_preset_id == preset_id)))
        .scalars()
        .first()
    )
    if row is not None:
        await db.delete(row)


async def absorb_all_local_presets(db: AsyncSession) -> int:
    """Startup pass: absorb every pre-existing filament LocalPreset."""
    from backend.app.models.local_preset import LocalPreset

    presets = (await db.execute(select(LocalPreset).where(LocalPreset.preset_type == "filament"))).scalars().all()
    count = 0
    for preset in presets:
        await absorb_local_preset(db, preset)
        count += 1
    return count


# ---------------------------------------------------------------------------
# The loop
# ---------------------------------------------------------------------------

_sync_wakeup = asyncio.Event()


def request_sync_soon() -> None:
    """On-demand trigger (slot dialog / spool form / manual button / connect)."""
    _sync_wakeup.set()


async def _sync_all_connected() -> None:
    from backend.app.core import database

    async with database.async_session() as db:
        users = (
            (
                await db.execute(
                    select(User).where(
                        User.is_active.is_(True), (User.cloud_token.is_not(None)) | (User.orca_cloud_token.is_not(None))
                    )
                )
            )
            .scalars()
            .all()
        )
        targets: list[User] = list(users)  # An absent connected owner is never global cloud authority.
        for user in targets:
            if user is None or user.cloud_token:
                await sync_bambu_presets_for_user(db, user)
            if user is None or getattr(user, "orca_cloud_token", None):
                await sync_orca_presets_for_user(db, user)


async def filament_preset_sync_loop() -> None:
    """Lifespan task: every SYNC_INTERVAL_S, or sooner when poked."""
    while True:
        try:
            await asyncio.wait_for(_sync_wakeup.wait(), timeout=SYNC_INTERVAL_S)
        except TimeoutError:
            pass
        _sync_wakeup.clear()
        if not cloud_credentials.admission_open():
            # Start-up, a restore or shutdown: "not yet", not a failure. Start-up pokes the loop
            # again once admission is open.
            logger.debug("filament preset sync skipped: cloud credential admission is closed")
            continue
        try:
            await _sync_all_connected()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("filament preset sync tick failed")
