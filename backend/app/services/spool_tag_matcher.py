"""RFID tag matching and auto-assignment for spool inventory."""

import logging

from sqlalchemy import Table, case, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.models.spool import Spool
from backend.app.models.spool_assignment import SpoolAssignment
from backend.app.utils.filament_effects import effect_from_subtype
from backend.app.utils.filament_remaining import grams_used
from backend.app.utils.tag_normalization import (
    normalize_tag_uid as _normalize_tag_uid,
    normalize_tray_uuid as _normalize_tray_uuid,
)
from backend.app.utils.tray_ids import EXTERNAL_AMS_ID, as_int, external_slot_index, is_external_id

logger = logging.getLogger(__name__)

# Zero-value constants for tag validation
ZERO_TAG_UID = "0000000000000000"
ZERO_TRAY_UUID = "00000000000000000000000000000000"

# Every tag write -- the manual doors (Link, Move, Add from a slot), the AMS
# pass's own link or create, and the CSV import -- is serialized across
# PostgreSQL worker processes by this advisory key: namespace 217, beside 182
# (archive writes), 215 (settings), 216 (admin membership) and 1625 (queue lanes).
TAG_WRITE_ADVISORY_KEY = (217, 1)


async def begin_tag_write(db: AsyncSession, table: Table, row_id: int) -> None:
    """Take the database's serialization of tag writes, before the reads a tag write decides on.

    SQLite: its one write lock, taken now (``take_write_lock`` on ``row_id`` of
    ``table``) so the tag reads after it see every committed write -- pysqlite
    reads outside a transaction until the first write. PostgreSQL: the advisory
    transaction lock of the tag writes. Both last until the transaction ends.
    The manual doors call it as their transaction's first statement; the AMS
    pass commits what it had first, so neither waits for it holding a row.
    """
    from backend.app.core.database import take_write_lock

    if db.get_bind().dialect.name == "postgresql":
        namespace, key = TAG_WRITE_ADVISORY_KEY
        await db.execute(text("SELECT pg_advisory_xact_lock(:namespace, :key)"), {"namespace": namespace, "key": key})
    else:
        await take_write_lock(db, table, row_id)


# The spool-catalogue row for the reusable plastic spool a Bambu RFID roll
# ships on, and the tare to assume when that row is absent. The shipped
# catalogue holds three "Bambu Lab" rows (High Temp 216, Low Temp 250,
# White 253); this is the one an RFID roll arrives on (upstream #2909).
BAMBU_PLASTIC_SPOOL_CATALOG_NAME = "Bambu Lab - Plastic Low Temp"
BAMBU_PLASTIC_SPOOL_CORE_WEIGHT = 250


def is_valid_tag(tag_uid: str, tray_uuid: str) -> bool:
    """Check if a tag/UUID pair contains a non-zero, non-empty value."""
    uid = _normalize_tag_uid(tag_uid)
    uuid = _normalize_tray_uuid(tray_uuid)
    uid_valid = bool(uid) and uid != ZERO_TAG_UID and uid != "0" * len(uid)
    uuid_valid = bool(uuid) and uuid != ZERO_TRAY_UUID and uuid != "0" * len(uuid)
    return uid_valid or uuid_valid


def is_bambu_tag(tag_uid: str, tray_uuid: str, tray_info_idx: str) -> bool:
    """Check if an AMS tray contains a Bambu Lab RFID spool (has valid UUID or slicer preset)."""
    uuid = _normalize_tray_uuid(tray_uuid)
    uuid_valid = bool(uuid) and uuid != ZERO_TRAY_UUID and uuid != "0" * len(uuid)
    has_preset = bool(tray_info_idx)
    return uuid_valid or (is_valid_tag(tag_uid, tray_uuid) and has_preset)


def external_unit(raw_data: object) -> dict:
    """The printer's external inputs as one AMS-shaped unit, 255, each under its stored index.

    ``vt_tray`` names its inputs by global id (247..255); an assignment is stored as
    ``(255, index)``. The trays are copies: the report itself keeps its ids.
    """
    inputs = raw_data.get("vt_tray") if isinstance(raw_data, dict) else None
    if isinstance(inputs, dict):
        inputs = [inputs]
    trays = []
    for tray in inputs if isinstance(inputs, list) else []:
        input_id = as_int(tray.get("id")) if isinstance(tray, dict) else None
        if is_external_id(input_id):
            trays.append({**tray, "id": external_slot_index(input_id)})
    return {"id": EXTERNAL_AMS_ID, "tray": trays}


def tagged_external_units(raw_data: object) -> list[dict]:
    """The external inputs whose spool's tag the printer read, as units to walk beside the AMS ones.

    A spool in an AMS 3H dryer slot that feeds its hotend through the bypass inlet is
    reported on that hotend's external input, tag and all, and its AMS slot reads empty
    (upstream #3992): whatever reads tags out of AMS units reads these too. An input
    without a tag is not here -- its spool is assigned by hand, on every printer.
    """
    unit = external_unit(raw_data)
    trays = [
        tray
        for tray in unit["tray"]
        if tray.get("tray_type") and is_valid_tag(tray.get("tag_uid") or "", tray.get("tray_uuid") or "")
    ]
    return [{**unit, "tray": trays}] if trays else []


async def create_spool_from_tray(db: AsyncSession, tray_data: dict) -> Spool:
    """Create a new Spool inventory entry from AMS tray MQTT data.

    Extracts material, subtype, color, temps, and tag info from the tray dict.
    Takes core_weight from the catalogue row that names the Bambu plastic spool.
    """
    from backend.app.models.spool_catalog import SpoolCatalogEntry
    from backend.app.services.color_catalog_lookup import resolve_bambu_color

    tray_type = tray_data.get("tray_type", "")  # "PLA"
    tray_sub_brands = tray_data.get("tray_sub_brands", "")  # "PLA Basic"
    tray_color = tray_data.get("tray_color", "FFFFFFFF")  # RRGGBBAA
    tray_id_name = tray_data.get("tray_id_name", "")  # Color name e.g. "Jade White"
    tag_uid = _normalize_tag_uid(tray_data.get("tag_uid", ""))
    tray_uuid = _normalize_tray_uuid(tray_data.get("tray_uuid", ""))
    tray_info_idx = tray_data.get("tray_info_idx", "")
    nozzle_min = tray_data.get("nozzle_temp_min", 0)
    nozzle_max = tray_data.get("nozzle_temp_max", 0)
    label_weight = int(tray_data.get("tray_weight", 1000))

    # Parse material and subtype from tray_sub_brands ("PLA Basic" → material="PLA", subtype="Basic")
    material = tray_type or "PLA"
    subtype = None
    if tray_sub_brands and " " in tray_sub_brands:
        parts = tray_sub_brands.split(" ", 1)
        if parts[0].upper() == material.upper():
            subtype = parts[1]
        else:
            # tray_sub_brands is the full material name (e.g. "PETG-HF")
            material = tray_sub_brands
    elif tray_sub_brands and tray_sub_brands.upper() != material.upper():
        material = tray_sub_brands

    # Upgrade subtype for gradient/multi-color variants based on tray_id_name color code.
    # Firmware sends tray_sub_brands="PLA Basic" for gradients and "PLA Silk" for dual/tri-color,
    # but the M*/T* suffix in tray_id_name distinguishes them:
    #   A00-M* = PLA Basic Gradient, A05-M* = PLA Silk Dual Color, A05-T* = PLA Silk Tri Color
    if tray_id_name and "-" in tray_id_name:
        color_code = tray_id_name.split("-", 1)[1]
        if color_code and color_code[0] == "M":
            prefix = tray_id_name.split("-", 1)[0]
            subtype = "Dual Color" if prefix == "A05" else "Gradient"
        elif color_code and color_code[0] == "T":
            subtype = "Tri Color"

    # Resolve color name from the color catalog by hex. The catalog is the single
    # source of truth - tray_id_name codes (e.g. "A17-R1") are NOT globally unique
    # across material families (A17-R1 is PLA Translucent Cherry Pink; A01-R1 is
    # PLA Matte Scarlet Red), so a suffix-based fallback would pick the wrong name
    # (upstream #857).
    #
    # Hex isn't unique either: #FFFFFF maps to "Jade White" (PLA Basic), "Ivory
    # White" (PLA Matte), and "White" (PLA Silk) in the Bambu catalog. Filter by
    # the printer-reported material variant (``tray_sub_brands``, e.g. "PLA Matte")
    # so a new Ivory White roll doesn't get auto-named Jade White just because
    # PLA Basic happens to come first in catalog insertion order. ``ORDER BY id``
    # makes the fallback path (empty ``tray_sub_brands`` — third-party spools /
    # OpenTag tags) deterministic across SQLite + PostgreSQL. Upstream #1227.
    rgba = tray_color if tray_color else None
    color_name = None
    extra_colors = None
    effect_type = None

    # Transparent filament (#1545): the AMS reports alpha=00 for clear spools,
    # and the lookup answers "Clear" without asking the catalogue (it stores
    # RGB only, so 000000 would resolve to "Black"). The lookup itself is
    # shared with the Spoolman auto-create (services/color_catalog_lookup).
    catalog_color = await resolve_bambu_color(db, rgba, tray_sub_brands)
    if catalog_color is not None:
        color_name = catalog_color.name
        # The same row the spool form's colour picker reads, and it hands
        # both of these to a spool added by hand — so a roll the AMS
        # identified must not be drawn flatter than one typed in (b38022ec).
        extra_colors = catalog_color.extra_colors
        effect_type = catalog_color.effect_type

    # If tray_id_name is a human-readable name (no "-" code), fall back to it.
    if not color_name and tray_id_name and "-" not in tray_id_name:
        color_name = tray_id_name

    logger.info(
        "Color resolve: tray_id_name=%r rgba=%r → resolved=%r",
        tray_id_name,
        rgba,
        color_name,
    )

    # Where the catalogue carries no effect — the shipped one carries none — the
    # subtype says how the roll is drawn: it comes from what the printer reports,
    # and "Wood", "Silk", "Gradient" are values of both vocabularies. A subtype
    # that names no effect (Basic, Tough, CF) leaves it empty (upstream b38022ec).
    if effect_type is None:
        effect_type = effect_from_subtype(subtype)

    # The tare comes from the catalogue row that NAMES the spool a Bambu roll
    # ships on (upstream #2909). A "Bambu Lab%" prefix without ORDER BY took
    # whichever of the three rows came back first — High Temp, 216 g, on
    # SQLite — and a 34 g-light tare shifts the inventory's gross weight and
    # the weigh-in check by the same 34 g. A user who corrected that row to
    # their own measurement gets their value; a missing or renamed row falls
    # back to the constant, never to another row.
    core_weight = BAMBU_PLASTIC_SPOOL_CORE_WEIGHT
    core_weight_catalog_id = None
    catalog_entry = (
        await db.execute(
            select(SpoolCatalogEntry)
            .where(func.lower(SpoolCatalogEntry.name) == BAMBU_PLASTIC_SPOOL_CATALOG_NAME.lower())
            .order_by(SpoolCatalogEntry.id)
            .limit(1)
        )
    ).scalar_one_or_none()
    if catalog_entry is not None:
        core_weight = catalog_entry.weight
        core_weight_catalog_id = catalog_entry.id

    # Resolve the family (the identity every K path reads through) and its
    # display name. The tray id IS the family id, so a spool born from a tag
    # is linked at birth — leaving it for the startup backfill meant every
    # spool created between two restarts had no link, and the form then
    # derived one itself (2026-09-04).
    filament_family_id = None
    slicer_filament_name = None
    if tray_info_idx:
        from backend.app.services.filament_identity import resolve_tray

        resolved = await resolve_tray(db, tray_info_idx)
        if resolved.family:
            filament_family_id = resolved.family.filament_id
            slicer_filament_name = resolved.display_name or None
        # Fallback: use tray_sub_brands as the display name
        if not slicer_filament_name and tray_sub_brands:
            slicer_filament_name = tray_sub_brands

    # Calculate initial weight_used from what the tray reports it has left.
    #
    # ⚠️ Unknown → assume full, and a zero reading counts as unknown. ``remain``
    # and ``remain_g`` are sentinels for "the firmware has nothing for you" far
    # more often than they are a measurement, and a spool being born as 1 kg
    # already spent is the loudest possible way to be wrong about a spool nobody
    # has printed with yet. ``grams_used`` carries BS's own precedence and
    # declines on every zero — see ``utils/filament_remaining``.
    remain_raw = tray_data.get("remain")
    try:
        remain_pct = int(remain_raw) if remain_raw is not None else -1
    except (TypeError, ValueError):
        remain_pct = -1
    weight_used = grams_used(tray_data.get("remain_g"), remain_pct, label_weight) or 0.0

    spool = Spool(
        material=material,
        subtype=subtype,
        color_name=color_name,
        rgba=rgba,
        extra_colors=extra_colors,
        effect_type=effect_type,
        brand="Bambu Lab",
        label_weight=label_weight,
        core_weight=core_weight,
        core_weight_catalog_id=core_weight_catalog_id,
        weight_used=weight_used,
        slicer_filament=tray_info_idx or None,
        slicer_filament_name=slicer_filament_name,
        filament_family_id=filament_family_id,
        nozzle_temp_min=int(nozzle_min) if nozzle_min else None,
        nozzle_temp_max=int(nozzle_max) if nozzle_max else None,
        tag_uid=tag_uid if tag_uid and tag_uid != ZERO_TAG_UID else None,
        tray_uuid=tray_uuid if tray_uuid and tray_uuid != ZERO_TRAY_UUID else None,
        data_origin="rfid_auto",
        tag_type="bambulab",
    )
    # A spool of an already-numbered filament arrives with its material number.
    from backend.app.services import inventory_service

    await inventory_service.inherit_material_number(db, spool)
    # Initialize relationships BEFORE db.add() to prevent lazy loads.
    # Setting them after flush() would trigger a lazy load because SQLAlchemy
    # loads the current collection before replacing it on a persistent object.
    # They must also be set before add() because cascade processing during
    # add/flush accesses these collections, and back_populates resolution
    # when creating SpoolAssignment runs synchronously outside the greenlet.
    spool.k_profiles = []
    spool.assignments = []
    db.add(spool)
    await db.flush()

    logger.info(
        "Auto-created spool %d from AMS tray data: %s %s %s (tag=%s uuid=%s)",
        spool.id,
        material,
        subtype or "",
        color_name or "",
        tag_uid,
        tray_uuid,
    )
    return spool


async def find_untagged_candidates(db: AsyncSession, tray_data: dict) -> list[Spool]:
    """Untagged Bambu inventory spools a newly read tag could belong to, best first.

    When a Bambu Lab spool is detected in the AMS but no tag match exists,
    check if the user has a manually-added spool with the same properties
    that hasn't been linked to a tag yet (#918):

    - **Brand**: only consider spools whose brand is unspecified or contains
      ``bambu`` (case-insensitive — covers both ``Bambu`` and ``Bambu Lab`` as
      stored by the form's brand dropdown). Prevents a same-color
      Polymaker / generic spool from accidentally attracting a Bambu UUID.
    - **Subtype**: prefer an exact match (e.g. AMS ``Basic`` → spool subtype
      ``Basic``), but fall back to a NULL-subtype spool — the form's Quick
      Add mode leaves subtype empty, so bulk-logged spools rely on this
      fallback to attract their RFID tag instead of duplicating on first
      AMS read.

    Returns the best preference group only (the exact-subtype spools when
    there are any, else the NULL-subtype ones), oldest first: the user likely
    logged them in purchase order (upstream #3658).
    """
    tray_type = tray_data.get("tray_type", "")
    tray_sub_brands = tray_data.get("tray_sub_brands", "")
    tray_color = tray_data.get("tray_color", "")  # RRGGBBAA

    if not tray_type or not tray_color:
        return []

    # Parse material the same way create_spool_from_tray does
    material = tray_type
    subtype = None
    if tray_sub_brands and " " in tray_sub_brands:
        parts = tray_sub_brands.split(" ", 1)
        if parts[0].upper() == material.upper():
            subtype = parts[1]
        else:
            material = tray_sub_brands
    elif tray_sub_brands and tray_sub_brands.upper() != material.upper():
        material = tray_sub_brands

    # Upgrade subtype for gradient/multi-color variants (same logic as create_spool_from_tray)
    tray_id_name = tray_data.get("tray_id_name", "")
    if tray_id_name and "-" in tray_id_name:
        color_code = tray_id_name.split("-", 1)[1]
        if color_code and color_code[0] == "M":
            prefix = tray_id_name.split("-", 1)[0]
            subtype = "Dual Color" if prefix == "A05" else "Gradient"
        elif color_code and color_code[0] == "T":
            subtype = "Tri Color"

    # Active, untagged spools matching material + color + Bambu-or-unset brand.
    query = select(Spool).where(
        Spool.archived_at.is_(None),
        Spool.tag_uid.is_(None),
        Spool.tray_uuid.is_(None),
        func.upper(Spool.material) == material.upper(),
        func.upper(Spool.rgba) == tray_color.upper(),
        or_(
            Spool.brand.is_(None),
            func.lower(Spool.brand).like("%bambu%"),
        ),
    )

    if subtype:
        # Exact subtype OR NULL fallback. The CASE in ORDER BY puts the
        # exact-subtype rows ahead of the NULL-subtype rows; FIFO within each
        # group.
        query = query.where(
            or_(
                func.upper(Spool.subtype) == subtype.upper(),
                Spool.subtype.is_(None),
            )
        ).order_by(
            case((func.upper(Spool.subtype) == subtype.upper(), 0), else_=1),
            Spool.created_at.asc(),
            Spool.id.asc(),
        )
    else:
        query = query.where(Spool.subtype.is_(None)).order_by(Spool.created_at.asc(), Spool.id.asc())

    spools = list((await db.execute(query)).scalars().all())
    if subtype and spools and spools[0].subtype is not None:
        spools = [s for s in spools if s.subtype is not None]
    # A prompt only needs the candidate ids. Load what an assignment reads once
    # there is a winner, instead of for every spool on every push.
    if spools and not untagged_match_is_ambiguous(spools):
        await db.refresh(spools[0], attribute_names=["k_profiles", "assignments"])
    return spools


def untagged_match_is_ambiguous(candidates: list[Spool]) -> bool:
    """True when the candidates differ in a way only a person can settle (upstream #3658).

    Identical unopened spools (the bulk-logged sealed boxes of #918) are
    interchangeable, so the oldest takes the tag. Once one of them has been
    used, picking by age can put the tag of an opened spool on a sealed one,
    and every gram printed from the slot is then booked to the wrong spool.

    "Used" is the raw ``weight_used``, not net of ``weight_used_baseline``:
    resetting a spool's usage display does not make it sealed again.
    """
    return len(candidates) > 1 and any((s.weight_used or 0) > 0 for s in candidates)


async def find_matching_untagged_spool(db: AsyncSession, tray_data: dict) -> Spool | None:
    """The untagged inventory spool a newly read tag belongs to, if that is clear.

    The oldest spool of the best candidate group (:func:`find_untagged_candidates`),
    or None when there is none, or when the candidates differ and a person has
    to choose (:func:`untagged_match_is_ambiguous`).
    """
    candidates = await find_untagged_candidates(db, tray_data)
    if not candidates or untagged_match_is_ambiguous(candidates):
        return None
    spool = candidates[0]
    logger.info(
        "Found matching untagged spool %d: %s %s %s (rgba=%s)",
        spool.id,
        spool.brand or "",
        spool.material,
        spool.color_name or "",
        spool.rgba or "",
    )
    return spool


async def link_tag_to_inventory_spool(db: AsyncSession, spool: Spool, tray_data: dict) -> None:
    """Link RFID tag data from AMS tray to an existing inventory spool."""
    tag_uid = tray_data.get("tag_uid", "")
    tray_uuid = tray_data.get("tray_uuid", "")
    tray_info_idx = tray_data.get("tray_info_idx", "")

    if tag_uid and tag_uid != ZERO_TAG_UID:
        spool.tag_uid = tag_uid
    if tray_uuid and tray_uuid != ZERO_TRAY_UUID:
        spool.tray_uuid = tray_uuid
    spool.data_origin = "rfid_linked"
    spool.tag_type = "bambulab"

    # Update slicer preset if not already set
    if tray_info_idx and not spool.slicer_filament:
        spool.slicer_filament = tray_info_idx
        from backend.app.utils import filament_catalog as _catalog

        fam = _catalog.get_family(tray_info_idx)
        if fam and not spool.slicer_filament_name:
            spool.slicer_filament_name = fam.alias

    # Fill the family link the same way the startup backfill would, from
    # whatever slicer code the spool now carries — its own if it had one,
    # the tag's otherwise. Never overwrite a link that is already there.
    if not spool.filament_family_id and spool.slicer_filament:
        from backend.app.services.filament_identity import resolve_raw

        resolved = await resolve_raw(db, spool.slicer_filament)
        if resolved.family:
            spool.filament_family_id = resolved.family.filament_id

    await db.flush()
    logger.info(
        "Linked RFID tag to existing spool %d (tag=%s uuid=%s origin=rfid_linked)",
        spool.id,
        spool.tag_uid or "",
        spool.tray_uuid or "",
    )


async def get_archived_spool_by_tag(db: AsyncSession, tag_uid: str, tray_uuid: str) -> Spool | None:
    """The ARCHIVED spool whose reel this is — exact tray UUID first, then exact tag UID.

    ``get_spool_by_tag`` sees active spools only, so on its own a retired reel
    still sitting in the AMS (the usual state right after an auto-switch, when
    the runout close-out archives it) reads as unknown: auto-add would create
    it again, or the untagged matcher would hang its tag on another spool.
    Callers ask this after an active miss and leave such a slot alone.
    """
    tray_uuid_norm = _normalize_tray_uuid(tray_uuid)
    tag_uid_norm = _normalize_tag_uid(tag_uid)
    for column, value, zero in (
        (Spool.tray_uuid, tray_uuid_norm, ZERO_TRAY_UUID),
        (Spool.tag_uid, tag_uid_norm, ZERO_TAG_UID),
    ):
        if not value or value == zero or value == "0" * len(value):
            continue
        spool = (
            await db.execute(select(Spool).where(func.upper(column) == value, Spool.archived_at.is_not(None)).limit(1))
        ).scalar_one_or_none()
        if spool:
            return spool
    return None


async def get_spool_by_tag(db: AsyncSession, tag_uid: str, tray_uuid: str) -> Spool | None:
    """Look up an active spool by RFID tag UID or Bambu Lab tray UUID.

    Prefers tray_uuid match over tag_uid (more reliable).
    """
    tray_uuid_norm = _normalize_tray_uuid(tray_uuid)
    tag_uid_norm = _normalize_tag_uid(tag_uid)

    # Try tray_uuid first (Bambu Lab spools - more reliable)
    if tray_uuid_norm and tray_uuid_norm != ZERO_TRAY_UUID and tray_uuid_norm != "0" * len(tray_uuid_norm):
        result = await db.execute(
            select(Spool)
            .options(selectinload(Spool.k_profiles), selectinload(Spool.assignments))
            .where(func.upper(Spool.tray_uuid) == tray_uuid_norm, Spool.archived_at.is_(None))
            .limit(1)
        )
        spool = result.scalar_one_or_none()
        if spool:
            return spool

    # Fall back to tag_uid
    if tag_uid_norm and tag_uid_norm != ZERO_TAG_UID and tag_uid_norm != "0" * len(tag_uid_norm):
        result = await db.execute(
            select(Spool)
            .options(selectinload(Spool.k_profiles), selectinload(Spool.assignments))
            .where(func.upper(Spool.tag_uid) == tag_uid_norm, Spool.archived_at.is_(None))
            .limit(1)
        )
        spool = result.scalar_one_or_none()
        if spool:
            return spool

        # Compatibility fallback: some readers report 4-byte UID (8 hex) while
        # stored values may contain longer forms. Prefer suffix match only.
        if len(tag_uid_norm) >= 8:
            suffix8 = tag_uid_norm[-8:]
            short_uid_body = tag_uid_norm[1:] if len(tag_uid_norm) == 8 else ""

            # Build LIKE patterns for candidates search
            like_patterns = [
                func.upper(Spool.tag_uid).like(f"%{tag_uid_norm}"),
                func.upper(Spool.tag_uid).like(f"%{suffix8}"),
            ]
            if short_uid_body:
                like_patterns.append(func.upper(Spool.tag_uid).like(f"%{short_uid_body}%"))

            candidates = await db.execute(
                select(Spool)
                .options(selectinload(Spool.k_profiles), selectinload(Spool.assignments))
                .where(
                    Spool.tag_uid.is_not(None),
                    Spool.archived_at.is_(None),
                    or_(*like_patterns),
                )
                .limit(100)
            )
            for candidate in candidates.scalars().all():
                candidate_uid = _normalize_tag_uid(candidate.tag_uid)
                if not candidate_uid:
                    continue
                if candidate_uid == tag_uid_norm:
                    return candidate
                if len(candidate_uid) > len(tag_uid_norm) and candidate_uid.endswith(tag_uid_norm):
                    return candidate
                if len(tag_uid_norm) > len(candidate_uid) and tag_uid_norm.endswith(candidate_uid):
                    return candidate
                # Backward-compatible matching: allow first-character mismatch
                # when remaining characters match. This handles cases where the same
                # physical tag reports different first bytes across different readers
                # (e.g., one reader reports "A45012F", another reports "B45012F").
                if len(tag_uid_norm) == len(candidate_uid) and len(tag_uid_norm) > 1:
                    # Same length: check if all chars except the first match
                    if candidate_uid[1:] == tag_uid_norm[1:]:
                        logger.warning(
                            "Matched spool %d via first-char variance: stored=%s → scanned=%s",
                            candidate.id,
                            candidate_uid,
                            tag_uid_norm,
                        )
                        return candidate
                # Short UID (8 chars) matching: allow first-character mismatch
                # within the first 8 bytes when remaining 7 chars match.
                if len(tag_uid_norm) == 8 and len(candidate_uid) >= 8:
                    if candidate_uid[:8][1:] == tag_uid_norm[1:]:
                        logger.warning(
                            "Matched spool %d via short UID variance: stored=%s → scanned=%s",
                            candidate.id,
                            candidate_uid,
                            tag_uid_norm,
                        )
                        return candidate

    return None


async def auto_assign_spool(
    printer_id: int,
    ams_id: int,
    tray_id: int,
    spool: Spool,
    printer_manager,
    db: AsyncSession,
    tray_info_idx: str = "",
    live_tray: dict | None = None,
) -> SpoolAssignment:
    """Create a SpoolAssignment and auto-configure the AMS slot via MQTT.

    For BL spools (RFID-detected), only K-profile commands are sent here.
    ams_set_filament_setting is NOT sent by this function: the firmware already
    has the filament configuration from the RFID tag, and sending it turns the
    RFID-detected state into a user-configured one (eye → pen icon in
    BambuStudio). The one exception is deliberate and lives elsewhere: a spool
    whose own preset differs from the tag's profile gets that preset afterwards
    (``services/tag_preset``, C33, upstream #3514) -- what #3514 asks for.

    ``live_tray`` is the tray a caller already read and checked for this slot
    (the link-tag and from-slot routes, upstream #3658, and the AMS pass, whose
    tray may be an external input's); without it the tray is looked up in the
    AMS units.
    """
    # Get current tray state for fingerprint
    fingerprint_color = None
    fingerprint_type = None
    tray = live_tray
    state = printer_manager.get_status(printer_id)
    if tray:
        fingerprint_color = tray.get("tray_color", "")
        fingerprint_type = tray.get("tray_type", "")
    elif state and state.raw_data:
        from backend.app.api.routes.inventory import _find_tray_in_ams_data

        ams = state.raw_data.get("ams", [])
        if isinstance(ams, dict):
            ams = ams.get("ams", [])
        tray = _find_tray_in_ams_data(
            ams,
            ams_id,
            tray_id,
        )
        if tray:
            fingerprint_color = tray.get("tray_color", "")
            fingerprint_type = tray.get("tray_type", "")

    from backend.app.services.print_usage_journal import ensure_tail_recorded

    # An open runout tail on this slot is recorded with the reel going out before the
    # binding names the tagged reel (post-rebuild F-R3). Best-effort, in a savepoint. No
    # journal lock: the callers' sessions may already hold SQLite's writer, and nothing
    # may wait for an in-process lock then. A tail callback racing this writes at most a
    # second tail_start, which the episode reader ignores — an episode's first one wins.
    try:
        async with db.begin_nested():
            await ensure_tail_recorded(db, printer_id=printer_id, ams_id=ams_id, tray_id=tray_id, new_spool_id=spool.id)
    except Exception:
        logger.exception("ensure_tail_recorded failed for printer %s", printer_id)

    # Upsert: remove old assignment for this slot
    existing = await db.execute(
        select(SpoolAssignment).where(
            SpoolAssignment.printer_id == printer_id,
            SpoolAssignment.ams_id == ams_id,
            SpoolAssignment.tray_id == tray_id,
        )
    )
    old = existing.scalar_one_or_none()
    if old:
        await db.delete(old)
        await db.flush()

    assignment = SpoolAssignment(
        spool_id=spool.id,
        printer_id=printer_id,
        ams_id=ams_id,
        tray_id=tray_id,
        fingerprint_color=fingerprint_color,
        fingerprint_type=fingerprint_type,
    )
    db.add(assignment)
    await db.flush()
    # A tag door sends no setting: the slot's next pass gives it its spool's weight (G03 §W4, input 2).
    from backend.app.services import slot_filament_weight

    slot_filament_weight.mark_pending((printer_id, ams_id, tray_id))
    from backend.app.services.usage_tracker import warn_if_low_stock_in_slot

    await warn_if_low_stock_in_slot(db, spool)

    # A spool sits in one slot (owner decision Р7): the tag just read here is
    # the proof it is no longer in its other slots — the partial-return hold
    # exists to survive the ABSENCE of proof, and yields to it. Rows only: the
    # journal is not told (a vacated slot is not a loaded one), and a row whose
    # slot feeds a running print stays. Best-effort; never the assignment's fate.
    try:
        from backend.app.services import spool_single_slot

        async with db.begin_nested():
            await spool_single_slot.release_for_callback(
                db, printer_id=printer_id, spool=spool, keep=(printer_id, ams_id, tray_id)
            )
    except Exception:
        logger.exception("Could not take spool %s out of its other slots", spool.id)

    # Replacement-after-runout boundary for the journal (deduped there; the
    # RFID uuid-watch usually records it first for tagged spools).
    try:
        from backend.app.services.print_usage_journal import note_assignment_change

        await note_assignment_change(db, printer_id=printer_id, ams_id=ams_id, tray_id=tray_id, spool_id=spool.id)
    except Exception:
        logger.exception("note_assignment_change failed for printer %s", printer_id)

    # re-Connect MQTT if stalled
    await printer_manager.ensure_fresh_connection(printer_id)

    # Apply K-profile via MQTT (if available)
    # NOTE: Do NOT send ams_set_filament_setting here. This function is only
    # called for BL spools (RFID-detected). The firmware already has the filament
    # configuration from the RFID tag. Sending ams_set_filament_setting would
    # destroy the RFID-detected state (eye → pen icon in BambuStudio/OrcaSlicer).
    # A spool with a preset of its own gets it from its callers, through
    # ``services/tag_preset`` (C33) -- never from here.
    try:
        client = printer_manager.get_client(printer_id)
        if client:
            # Apply K-profile if available — against the nozzle THIS slot
            # feeds. The RFID path used to bind every slot as extruder 0.
            from backend.app.services.calibration_service import (
                apply_active_calibration_to_slot,
                derive_effective_filament_id,
            )
            from backend.app.utils.slot_nozzle import slot_nozzle

            nozzle = slot_nozzle(state, ams_id, tray_id)

            effective_filament_id = await derive_effective_filament_id(
                spool=spool, slot_tray_info_idx=tray_info_idx or None, db=db
            )
            fired = False
            if effective_filament_id:
                fired, fc = await apply_active_calibration_to_slot(
                    db=db,
                    printer_id=printer_id,
                    ams_id=ams_id,
                    slot_id=tray_id,
                    filament_id=effective_filament_id,
                    nozzle_diameter=nozzle.diameter_float,
                    nozzle_volume_type=nozzle.flow_or_standard,
                    extruder_id=nozzle.extruder_or_default,
                    spool_id=spool.id,
                )
                if fired and fc:
                    logger.info(
                        "Applied K-profile (k=%.3f, name=%r) for spool %d on printer %d AMS%d-T%d",
                        fc.pa_k_value or 0,
                        fc.name,
                        spool.id,
                        printer_id,
                        ams_id,
                        tray_id,
                    )

            if not fired and tray is not None:
                # Fallback: preserve the slot's live cali_idx so the printer keeps
                # its existing calibration selection rather than snapping to slot
                # 0 after every RFID re-tap. Upstream Bambuddy commit b30a2831 (#1241).
                live_cali_idx = tray.get("cali_idx")
                if live_cali_idx is not None and live_cali_idx >= 0:
                    cali_filament_id = spool.slicer_filament or tray_info_idx or ""
                    client.extrusion_cali_sel(
                        ams_id=ams_id,
                        tray_id=tray_id,
                        cali_idx=live_cali_idx,
                        filament_id=cali_filament_id,
                        nozzle_diameter=nozzle.diameter,
                    )
                    logger.info(
                        "No stored K-profile for spool %d on printer %d AMS%d-T%d — preserved live cali_idx=%d",
                        spool.id,
                        printer_id,
                        ams_id,
                        tray_id,
                        live_cali_idx,
                    )

            logger.info(
                "Auto-assigned spool %d to printer %d AMS%d-T%d (RFID match)",
                spool.id,
                printer_id,
                ams_id,
                tray_id,
            )
    except Exception as e:
        logger.warning("K-profile apply failed for spool %d (RFID match): %s", spool.id, e)

    # (slot_preset_mappings retired — display names come from the resolver.)

    return assignment
