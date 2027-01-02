"""Unified slicer-preset listing for the SliceModal.

Returns the printer / process / filament options grouped by source tier in
priority order — local (DB-backed imports) > orca_cloud > cloud (Bambu
Cloud, per-user, live-fetched) > standard (slicer-bundled stock fallback).
No cross-tier dedup: every tier surfaces its full list so a name that exists
in several tiers appears in each group and the user can pick any source; the
order only drives auto-pick and visual group rendering. Cloud failure modes
(signed out / expired / network) are surfaced via a status field so the
modal can render a precise banner without faking an "ok with empty list"
response.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes.cloud import resolve_api_key_cloud_owner
from backend.app.api.routes.orca_cloud import (
    _ORCA_TYPE_TO_BAMBU,
    _build_authenticated_service as _build_orca_service,
    _load_credentials as _load_orca_credentials,
)
from backend.app.core.auth import RequireAdmin, require_permission
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.models.local_preset import LocalPreset
from backend.app.models.user import User
from backend.app.schemas.slicer import PresetRef
from backend.app.schemas.slicer_presets import (
    FilamentPresetInfo,
    LoadedFilamentsResponse,
    UnifiedPreset,
    UnifiedPresetsBySlot,
    UnifiedPresetsResponse,
)
from backend.app.services.bambu_cloud import (
    BambuCloudAuthError,
    BambuCloudError,
    BambuCloudService,
)
from backend.app.services.bambu_cloud_credentials import get_stored_token, renew_for_service, renewal_credentials
from backend.app.services.orca_cloud import (
    OrcaCloudAuthError,
    OrcaCloudError,
)
from backend.app.services.preset_resolver import resolve_preset_ref
from backend.app.services.slicer_api import (
    SlicerApiError,
    SlicerApiUnavailableError,
)
from backend.app.services.slicer_routing import SlicerTarget
from backend.app.utils import filament_catalog
from backend.app.utils.printer_models import PRINTER_MODEL_MAP
from backend.app.utils.slicer_strings import first_slicer_string, slicer_strings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/slicer", tags=["Slicer Presets"])


# In-process cache for the bundled-profile list, per slicer (``SlicerTarget.
# cache_key``): each slicer ships its own profiles. The slicer sidecar walks a
# read-only filesystem inside its own container, so the list only changes
# across sidecar rebuilds — a long TTL is safe and avoids a sidecar round-trip
# on every modal open. Per-user cache is unnecessary because bundled profiles
# are global.
_BUNDLED_TTL_S = 3600.0
_bundled_cache: dict[tuple, tuple[float, dict[str, list[UnifiedPreset]]]] = {}

# Per-user cache for the cloud preset list. Cache key is (user_id, token_hash):
# keying on the token hash means a logout/login or token-change automatically
# invalidates the entry without needing the cloud-auth route handlers to call
# back into this module. 5 minutes balances "users see their freshly-saved
# presets quickly" against "a busy install doesn't hit the cloud once per
# modal open per user".
_CLOUD_TTL_S = 300.0


@dataclass(frozen=True)
class _BambuCloudPresetListing:
    slots: dict[str, list[UnifiedPreset]]
    public_ids: dict[str, set[str]]


_cloud_cache: dict[tuple[int, str], tuple[float, _BambuCloudPresetListing]] = {}

# Orca Cloud also keys the picker cache on (user_id, access_token-fingerprint).
_orca_cloud_cache: dict[tuple[int, str], tuple[float, dict[str, list[UnifiedPreset]]]] = {}


def invalidate_cloud_presets() -> None:
    """Drop the cached Bambu Cloud preset lists after a preset was created, edited or deleted (upstream #3930).

    An edit gives the preset a new id; a cached list would still offer the old,
    deleted one for up to ``_CLOUD_TTL_S``, and a slice with it is refused. Every
    user's entry: one cloud account can be signed in for several users.
    """
    _cloud_cache.clear()


def _token_fingerprint(token: str) -> str:
    """Short stable hash of the cloud token for use as a cache-key component.
    Storing only the hash means we can safely keep multiple per-(user, token)
    entries without leaking the token via the in-process dict."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]


_CLOUD_TYPE_TO_SLOT = {
    "filament": "filament",
    "printer": "printer",
    "print": "process",  # Bambu Cloud calls process presets "print"
}


def _empty_slots() -> dict[str, list[UnifiedPreset]]:
    return {"printer": [], "process": [], "filament": []}


async def is_stock_bambu_process(db: AsyncSession, user: User | None, ref: PresetRef) -> bool:
    return await is_stock_bambu_preset(db, user, ref, "process")


async def is_stock_bambu_preset(db: AsyncSession, user: User | None, ref: PresetRef, slot: str) -> bool:
    """A bundled preset, or one of Bambu's public cloud presets of ``slot``."""
    if ref.source == "standard":
        return True
    if ref.source != "cloud":
        return False
    listing, _ = await _load_bambu_cloud_listing(db, user, renew=False)
    return listing is not None and ref.id in listing.public_ids.get(slot, set())


async def _fetch_cloud_presets(
    db: AsyncSession, user: User | None, *, refresh: bool = False
) -> tuple[dict[str, list[UnifiedPreset]], str]:
    listing, status = await _load_bambu_cloud_listing(db, user, refresh=refresh)
    return (listing.slots if listing is not None else _empty_slots()), status


async def _load_bambu_cloud_listing(
    db: AsyncSession, user: User | None, *, refresh: bool = False, renew: bool = True
) -> tuple[_BambuCloudPresetListing | None, str]:
    """Load the deduplicated picker and the authoritative public IDs together.

    Defence-in-depth: even if a stored ``cloud_token`` survived a permission
    revocation (admin reset, legacy state), users without ``CLOUD_AUTH`` are
    treated as not-authenticated for this endpoint — the cloud tier never
    surfaces for them. This keeps the per-tier visibility consistent with the
    /cloud/* endpoint suite that already gates on ``CLOUD_AUTH``.

    ``refresh=True`` skips the in-process cache for this call (the SliceModal's
    manual Refresh button uses it so a user who just deleted a preset in Bambu
    Studio / Handy picks up the change without waiting for the TTL). The fresh
    result is still written back to the cache so later non-refresh callers
    benefit (#1581).
    """
    if user is not None and not user.has_permission(Permission.CLOUD_AUTH.value):
        return None, "not_authenticated"

    token, _email, region = await get_stored_token(db, user)
    if not token:
        return None, "not_authenticated"

    user_key = user.id if user is not None else 0
    cache_key = (user_key, _token_fingerprint(token))
    now = time.monotonic()
    if not refresh:
        cached = _cloud_cache.get(cache_key)
        if cached and now - cached[0] < _CLOUD_TTL_S:
            return cached[1], "ok"

    # An expired access token is renewed with the stored refresh token, as the
    # cloud routes do, and the listing repeated once; "expired" is answered
    # only when it cannot be renewed.
    # A slice can classify an already-resolved preset just before publishing
    # the export. That optional lookup must not rotate the credential snapshot
    # held by the slice itself.
    captured, refresh_token = await renewal_credentials(db, user) if renew else (None, None)
    # Everything the call needs is read: finish the short transaction, so no
    # database connection is held while Bambu takes its time to answer.
    await db.commit()
    cloud = BambuCloudService(
        region=region,
        on_auth_failure=(lambda: renew_for_service(cloud, captured)) if captured is not None else None,
    )
    cloud.set_token(token)
    if captured is not None:
        cloud.set_refresh_token(refresh_token)
    try:
        try:
            raw = await cloud.get_slicer_settings()
        except BambuCloudAuthError:
            return None, "expired"
        except BambuCloudError as e:
            logger.warning("Cloud preset fetch failed for user %s: %s", user_key, e)
            return None, "unreachable"
        except Exception as e:  # noqa: BLE001 — defensive: never crash the modal
            logger.warning("Cloud preset fetch unexpected error for user %s: %s", user_key, e)
            return None, "unreachable"

        slots = _empty_slots()
        public_ids: dict[str, set[str]] = {}
        for cloud_type, slot in _CLOUD_TYPE_TO_SLOT.items():
            type_data = raw.get(cloud_type, {})
            # The cloud splits presets into "private" (the user's own) and
            # "public" (Bambu's stock cloud presets). Both are valid choices
            # — surface them in the natural order private → public so a user's
            # customisations appear above the stock entries with the same
            # names. Stock entries that share names with private ones get
            # deduped out within the cloud tier itself.
            seen_names: set[str] = set()
            private = type_data.get("private", [])
            public = type_data.get("public", [])
            public_ids[slot] = {
                str(setting_id) for entry in public if (setting_id := entry.get("setting_id") or entry.get("id"))
            }
            # Resolve Bambu's base IDs within the same slot, before display
            # deduplication. The list gives us these links without detail calls.
            names_by_id = {
                str(setting_id): e["name"]
                for e in private + public
                if (setting_id := e.get("setting_id") or e.get("id")) and isinstance(e.get("name"), str)
            }
            for index, entry in enumerate(private + public):
                name = entry.get("name")
                setting_id = entry.get("setting_id") or entry.get("id")
                if not name or not setting_id or name in seen_names:
                    continue
                seen_names.add(name)
                preset = UnifiedPreset(id=setting_id, name=name, source="cloud")
                if index < len(private):
                    base_id = str(entry.get("base_id") or "")
                    base_name = names_by_id.get(base_id) if base_id != str(setting_id) else None
                    preset.inherits = _saved_from(name, base_name or entry.get("inherits"), "User")
                    if slot != "printer" and base_name:
                        # A private preset can have the same name as its stock
                        # base. The ID distinguishes them even after deduplication.
                        preset.inherits = base_name
                        preset.inherits_id = base_id
                if slot in ("process", "filament"):
                    preset.compatible_printers = _content_compatible_printers(entry)
                if slot == "filament":
                    preset.filament_type = _cloud_filament_material(entry, str(setting_id))
                slots[slot].append(preset)

        # The per-preset detail endpoint
        # (/v1/iot-service/api/slicer/setting/{id}) is rate-limited at roughly
        # 10/sec per token, so fetching N filament presets to enrich them
        # one-by-one trips Bambu's limiter and returns 429 on every request
        # for users with large preset libraries. So a filament's MATERIAL is
        # read from what the list entry already is (see
        # _cloud_filament_material), and never its colour.
        #
        # The metadata-enrich pass (see _enrich_cloud_metadata) covers what is
        # still missing: a Bambu Cloud entry without its own
        # filament_type/colour inherits those values from a same-named local /
        # orca_cloud / standard entry so it can still score for type/colour
        # matches in pickFilamentForSlot.
        listing = _BambuCloudPresetListing(slots, public_ids)
        _cloud_cache[cache_key] = (now, listing)
        return listing, "ok"
    finally:
        await cloud.close()


async def _fetch_orca_cloud_presets(
    db: AsyncSession, user: User | None, *, refresh: bool = False
) -> tuple[dict[str, list[UnifiedPreset]], str]:
    """Mirror of :func:`_fetch_cloud_presets` but for Orca Cloud. Same status
    vocabulary (``ok`` / ``not_authenticated`` / ``expired`` / ``unreachable``),
    same caching shape, same defence-in-depth permission gate
    (``orca_cloud:auth`` rather than ``cloud:auth``).

    Filament metadata (``filament_type`` / ``filament_colour``) is extracted
    from the profile's inline ``content`` dict — unlike Bambu Cloud where
    we'd have to fetch each setting separately and hit a rate limit, Orca's
    ``/sync/pull`` already returns full content per profile, so the metadata
    enrichment is free here.
    """
    if user is not None and not user.has_permission(Permission.ORCA_CLOUD_AUTH.value):
        return _empty_slots(), "not_authenticated"

    creds = await _load_orca_credentials(db, user)
    if not creds.token:
        return _empty_slots(), "not_authenticated"

    user_key = user.id if user is not None else 0
    cache_key = (user_key, _token_fingerprint(creds.token))
    now = time.monotonic()
    if not refresh:
        cached = _orca_cloud_cache.get(cache_key)
        if cached and now - cached[0] < _CLOUD_TTL_S:
            return cached[1], "ok"

    try:
        svc = await _build_orca_service(db, user)
    except HTTPException as e:
        # ``_build_orca_service`` raises 401 when the token is missing,
        # the refresh-token rotation failed, or the JIT refresh hit Orca's
        # backend and got rejected; 502 when Orca is unreachable. Translate
        # to the status vocabulary the SliceModal expects.
        if e.status_code == 401:
            return _empty_slots(), "expired"
        return _empty_slots(), "unreachable"

    try:
        try:
            raw_profiles = await svc.list_profiles()
        except OrcaCloudAuthError:
            return _empty_slots(), "expired"
        except OrcaCloudError as e:
            logger.warning("Orca Cloud preset fetch failed for user %s: %s", user_key, e)
            return _empty_slots(), "unreachable"
        except Exception as e:  # noqa: BLE001 — defensive: never crash the modal
            logger.warning("Orca Cloud preset fetch unexpected error for user %s: %s", user_key, e)
            return _empty_slots(), "unreachable"

        slots = _empty_slots()
        # The user's own filament profiles by name: a profile that stores only
        # what its author changed is read through the profile it was saved from.
        filament_siblings: dict[str, dict] = {}
        for entry in raw_profiles:
            content = entry.get("content") if isinstance(entry, dict) else None
            if isinstance(content, dict) and _ORCA_TYPE_TO_BAMBU.get(str(content.get("type", ""))) == "filament":
                sibling_name = str(entry.get("name") or content.get("name") or "").strip()
                if sibling_name:
                    filament_siblings.setdefault(sibling_name, content)
        for entry in raw_profiles:
            content = entry.get("content") if isinstance(entry, dict) else None
            if not isinstance(content, dict):
                continue
            slot = _ORCA_TYPE_TO_BAMBU.get(str(content.get("type", "")))
            if slot is None:
                continue
            preset_id = entry.get("id")
            name = entry.get("name") or preset_id
            if not preset_id or not name:
                continue
            filament_type: str | None = None
            filament_colour: str | None = None
            if slot == "filament":
                # Bambu/Orca filament profiles store these as single-element
                # lists (the historical multi-extruder shape) -- a JSON array,
                # or the slicer's INI string. Take the first non-empty element.
                filament_type = first_slicer_string(content.get("filament_type"))
                filament_colour = first_slicer_string(content.get("default_filament_colour"))
                if filament_type is None:
                    filament_type = _orca_filament_material(content, filament_siblings)
            preset = UnifiedPreset(
                id=str(preset_id),
                name=str(name),
                source="orca_cloud",
                filament_type=filament_type,
                filament_colour=filament_colour,
            )
            if slot in ("process", "filament"):
                # The profile's own compatible-printer list, straight out of the
                # content Orca already hands us (upstream #2628). Without it the
                # SliceModal falls back to reading the printer out of the profile
                # NAME — and a profile whose name carries no model ("Overture PLA
                # Matte @0.2") then reads as "can't tell", which the picker treats
                # as usable and auto-picks for a printer it was never built for.
                preset.compatible_printers = _content_compatible_printers(content)
            preset.inherits = _saved_from(str(name), content.get("inherits"), content.get("from"))
            slots[slot].append(preset)
        _orca_cloud_cache[cache_key] = (now, slots)
        return slots, "ok"
    finally:
        await svc.close()


async def _fetch_local_presets(db: AsyncSession) -> dict[str, list[UnifiedPreset]]:
    """Local imports — no caching needed, single indexed DB read."""
    result = await db.execute(select(LocalPreset).order_by(LocalPreset.name))
    presets = result.scalars().all()
    slots = _empty_slots()
    type_to_slot = {"filament": "filament", "printer": "printer", "process": "process"}
    for p in presets:
        slot = type_to_slot.get(p.preset_type)
        if slot is None:
            continue
        extra: dict[str, str | float | list[str] | None] = {}
        if slot == "filament":
            extra["filament_type"], extra["filament_colour"] = _parse_filament_metadata(p.setting)
            extra["filament_flow_ratio"] = _parse_filament_flow_ratio(p.setting)
        if slot in ("process", "filament"):
            # Precise compatibility link — the slicer's own compatible_printers
            # list, captured at import time. Lets the SliceModal + calibration
            # filter process / filament dropdowns by the selected printer
            # without the name-suffix heuristic (#1325).
            extra["compatible_printers"] = _parse_compatible_printers(p.compatible_printers)
        if (p.inherits or "").strip():
            extra["inherits"] = _saved_from(p.name, p.inherits, _setting_origin(p.setting))
        slots[slot].append(
            UnifiedPreset(id=str(p.id), name=p.name, source="local", **extra),
        )
    return slots


def _cloud_filament_material(entry: dict, setting_id: str) -> str | None:
    """The material of a Bambu Cloud filament preset, by what the preset IS.

    In this order, the first that answers:

    1. the family catalogue by the preset's ``setting_id``
       (``family_for_setting_id``; a variant the catalogue does not carry
       answers through its base id, so a printer newer than the catalogue --
       an H3C preset of a known family -- still has a material);
    2. the family the list entry itself names (``filament_id``) -- how a user's
       own preset, whose setting id no catalogue knows, states its family;
    3. the entry's own ``filament_type`` -- a family of the user's own.

    Never the preset's NAME ("... @BBL H2C"): upstream 9ac3f0f20 reads the
    material of same-named bundle profiles, and a name is not an identity.
    Nothing known is ``None`` -- "material unknown", which stays eligible in
    the dialog's pre-pick rather than being guessed.
    """
    family = filament_catalog.family_for_setting_id(setting_id)
    if family is None:
        family_id = filament_catalog.bambu_filament_id(first_slicer_string(entry.get("filament_id")))
        family = filament_catalog.get_family(family_id) if family_id else None
    if family is not None and family.filament_type:
        return family.filament_type
    return first_slicer_string(entry.get("filament_type"))


def _orca_filament_material(content: dict, siblings: dict[str, dict]) -> str | None:
    """The material of an Orca Cloud filament profile that states none.

    A profile saved with only the keys its author changed carries no
    ``filament_type``; its family does. The family is resolved the way the
    cloud mirror resolves it (``filament_preset_sync._orca_family_id``: the
    profile's own ``filament_id``, else the profile it was saved from, through
    the user's other profiles and the catalogue by exact name), and a family
    no catalogue knows leaves the material unknown.
    """
    from backend.app.services.filament_preset_sync import _orca_family_id

    family_id = _orca_family_id(content, siblings)
    family = filament_catalog.get_family(family_id) if family_id else None
    return family.filament_type if family is not None and family.filament_type else None


def _saved_from(name: str, inherits: object, origin: object) -> str | None:
    """The preset a custom preset was saved from, or ``None``.

    The slicer's own rule (BambuStudio.cpp, the system name of a loaded
    machine preset): a preset whose ``from`` is ``system`` IS its system name;
    any other is known by its ``inherits``. So a parent is reported only for a
    preset that is not a system one -- a system "... 0.6 nozzle" preset
    inherits the 0.4 preset as file layout, which is no "saved from".
    """
    if isinstance(origin, str) and origin.strip().lower() == "system":
        return None
    if not isinstance(inherits, str):
        return None
    parent = inherits.strip()
    return parent if parent and parent != name else None


def _setting_origin(setting_json: str | None) -> str | None:
    """The ``from`` of a stored preset JSON; ``None`` when it states none."""
    try:
        data = json.loads(setting_json or "")
    except (ValueError, TypeError):
        return None
    origin = data.get("from") if isinstance(data, dict) else None
    return origin if isinstance(origin, str) else None


def _content_compatible_printers(content: dict) -> list[str] | None:
    """Pull ``compatible_printers`` out of a profile content dict.

    Reads Bambu Cloud's list entry, Orca Cloud's inline ``content``, or an
    entry of the sidecar's bundled listing.

    Orca profiles carry it as a list of printer-preset names (the same shape
    ``orca_profiles.py`` stores on import), a bare string for a single printer,
    or -- from Orca Cloud -- ONE string of quoted names joined by ``;`` (see
    :func:`slicer_strings`, the one decoder of all three). Returns ``None`` for
    missing / empty / malformed values so the caller leaves the field unset and
    the SliceModal falls back to the name-based matcher, rather than treating
    "no data" as "compatible with nothing".
    """
    raw = content.get("compatible_printers") if isinstance(content, dict) else None
    names = [x.strip() for x in slicer_strings(raw)]
    return names or None


def _parse_compatible_printers(raw: str | None) -> list[str] | None:
    """``LocalPreset.compatible_printers`` stores a JSON array of printer-preset
    names. Return the parsed list, or ``None`` on missing / malformed data so
    the matcher falls back to its name-suffix heuristic for that preset."""
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, list):
        return None
    names = [s for s in data if isinstance(s, str) and s.strip()]
    return names or None


def _parse_filament_metadata(setting_json: str | None) -> tuple[str | None, str | None]:
    """Extract first-slot ``filament_type`` and ``filament_colour`` from a
    stored preset JSON. OrcaSlicer stores both as arrays (per-extruder) — we
    take the first entry since pre-pick matching is one-slot-at-a-time.
    Defensive parse: any error returns ``(None, None)`` so a corrupt row never
    breaks the listing."""
    if not setting_json:
        return None, None
    try:
        data = json.loads(setting_json)
    except (ValueError, TypeError):
        return None, None
    if not isinstance(data, dict):
        return None, None
    return first_slicer_string(data.get("filament_type")), first_slicer_string(data.get("filament_colour"))


def _parse_filament_flow_ratio(setting_json: str | None) -> float | None:
    """Extract the filament preset's stored ``filament_flow_ratio`` so the
    Flow Rate verify-download page can auto-prefill the baseline input
    with the operator's current value (saves them from typing it). BS
    stores it as a per-extruder vector; we surface the first scalar.
    Any parse failure returns ``None`` so a corrupt row never breaks the
    listing."""
    if not setting_json:
        return None
    try:
        data = json.loads(setting_json)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    raw = data.get("filament_flow_ratio")
    if isinstance(raw, list) and raw:
        raw = raw[0]
    if isinstance(raw, (int, float)) and float(raw) > 0:
        return float(raw)
    if isinstance(raw, str):
        try:
            v = float(raw)
        except ValueError:
            return None
        return v if v > 0 else None
    return None


async def _fetch_bundled_presets(db: AsyncSession, *, refresh: bool = False) -> dict[str, list[UnifiedPreset]]:
    """Standard slicer-bundled profiles via the sidecar's ``/profiles/bundled``.

    ``refresh=True`` skips the in-process cache; see ``_fetch_cloud_presets``
    for the rationale (#1581).
    """
    from backend.app.services.slicer_routing import resolve_slicer

    # The listing has no per-request pick to read: the preferred slicer's.
    target = await resolve_slicer(db)
    now = time.monotonic()
    for key in [key for key, (stored, _) in _bundled_cache.items() if now - stored >= _BUNDLED_TTL_S]:
        del _bundled_cache[key]
    cached = _bundled_cache.get(target.cache_key())
    if not refresh and cached is not None:
        return cached[1]

    if target.base_url is None:
        # No sidecar configured at all — return empty rather than caching, so
        # users who configure one mid-session see results on next open.
        return _empty_slots()

    try:
        async with target.service() as svc:
            raw = await svc.list_bundled_profiles()
    except SlicerApiError as e:
        logger.info("Bundled preset fetch from sidecar at %s failed: %s", target.base_url, e)
        return _empty_slots()
    except Exception as e:  # noqa: BLE001 — never break the modal on sidecar issues
        logger.warning("Bundled preset fetch unexpected error: %s", e)
        return _empty_slots()

    slots = _empty_slots()
    for slot in ("printer", "process", "filament"):
        for entry in raw.get(slot, []) or []:
            name = entry.get("name")
            if not name:
                continue
            # Bundled presets are addressed by name (the slicer resolves them
            # by name during the ``inherits:`` walk), so name doubles as id.
            preset = UnifiedPreset(id=name, name=name, source="standard")
            if slot == "filament":
                preset.filament_type = entry.get("filament_type")
                preset.filament_colour = entry.get("filament_colour")
            if slot in ("process", "filament"):
                # The slicer's own compatible-printer list, and the only
                # truthful answer for several Bambu printers (upstream
                # e9daa212, #2982): the bundle ships no process preset named
                # after a P1S, an X1, an X1E or an H2D Pro — each is served by
                # another model's preset that names it here. Read from the
                # NAME, a P1S had zero compatible processes and the auto-pick
                # landed on an A1 0.2-nozzle process the CLI then refused.
                #
                # A sidecar that predates the field returns None here, which
                # leaves the SliceModal on the name matcher for the standard
                # tier — degraded exactly as before, not broken.
                preset.compatible_printers = _content_compatible_printers(entry)
            slots[slot].append(preset)

    _bundled_cache[target.cache_key()] = (now, slots)
    return slots


def _enrich_cloud_metadata(
    orca_cloud: dict[str, list[UnifiedPreset]],
    cloud: dict[str, list[UnifiedPreset]],
    local: dict[str, list[UnifiedPreset]],
    standard: dict[str, list[UnifiedPreset]],
) -> tuple[
    dict[str, list[UnifiedPreset]],
    dict[str, list[UnifiedPreset]],
    dict[str, list[UnifiedPreset]],
    dict[str, list[UnifiedPreset]],
]:
    """Backfill Bambu Cloud filament metadata; do NOT dedup tiers.

    Every tier surfaces its full list — a name that exists in both ``local``
    and ``orca_cloud`` shows up in BOTH dropdown groups so the user can pick
    either source. Tier ORDER (``local > orca_cloud > cloud > standard``) is
    communicated by the SliceModal's group rendering and by the name-collision
    fallback in ``findPresetByName``; this function does not enforce it.

    Filament metadata merge: a Bambu Cloud entry without its own
    ``filament_type`` / ``filament_colour`` (Bambu Cloud doesn't surface
    these in the list response for rate-limiting reasons — see
    :func:`_fetch_cloud_presets`) inherits values from a same-named entry
    in ``local`` / ``orca_cloud`` / ``standard``. This is the only reason
    this function exists post-#1712 — without the enrich the Bambu Cloud
    tier can't score in ``pickFilamentForSlot``.

    """
    # Build a name → metadata lookup from the tiers that carry it (local,
    # orca_cloud, standard). Bambu cloud is intentionally skipped — it
    # doesn't populate filament_type/colour in the list response. Take
    # whichever non-empty entry shows up first.
    metadata_by_name: dict[str, tuple[str | None, str | None]] = {}
    for tier in (local, orca_cloud, standard):
        for p in tier["filament"]:
            if p.name in metadata_by_name:
                continue
            if p.filament_type or p.filament_colour:
                metadata_by_name[p.name] = (p.filament_type, p.filament_colour)

    # Backfill Bambu Cloud entries that don't have their own metadata.
    for p in cloud["filament"]:
        if (p.filament_type is None or p.filament_colour is None) and p.name in metadata_by_name:
            t, c = metadata_by_name[p.name]
            if p.filament_type is None and t is not None:
                p.filament_type = t
            if p.filament_colour is None and c is not None:
                p.filament_colour = c

    return orca_cloud, cloud, local, standard


@router.get("/printer-models")
def list_printer_models(
    _: User | None = Depends(require_permission(Permission.LIBRARY_UPLOAD)),
) -> dict[str, str]:
    """Canonical Bambu printer-model registry, surfaced for the SliceModal.

    Returns the backend's ``PRINTER_MODEL_MAP`` unmodified: keys are the long
    "Bambu Lab <model>" form that appears in 3MF metadata and in slicer
    printer-preset names, values are the normalized short codes used in
    BambuStudio's ``@BBL <code>`` cloud-preset filenames. The frontend uses this
    mapping to classify cloud / standard presets against the selected printer
    when no slicer bundle has been uploaded that covers the preset (#1325) —
    avoiding a second, manually-maintained model table on the frontend. Gated by
    ``LIBRARY_UPLOAD`` like the presets listing — any user who can slice can read it.
    """
    return dict(PRINTER_MODEL_MAP)


@router.get("/presets", response_model=UnifiedPresetsResponse)
async def list_unified_presets(
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_permission(Permission.LIBRARY_UPLOAD)),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
    refresh: bool = Query(False, description="Bypass the in-process cloud + bundled preset caches (#1581)."),
) -> UnifiedPresetsResponse:
    """List slicer presets across the local / orca_cloud / cloud / standard source tiers.

    See the module docstring for the tier priority order and the
    no-cross-tier-dedup rule (each tier surfaces its full list; a name may
    appear in several groups). Drives the SliceModal preset dropdowns. Permission gate matches the
    slice action itself (``LIBRARY_UPLOAD``) so any user who can slice can
    see the preset options for the dialog. The cloud branch is independently
    gated on ``CLOUD_AUTH`` inside :func:`_fetch_cloud_presets` so a user
    with only ``LIBRARY_UPLOAD`` doesn't see cloud presets they shouldn't
    have access to.

    For API-key callers (no JWT user) with ``can_access_cloud=True`` set on
    the key, ``api_key_cloud_owner`` resolves to the key's owner so cloud
    presets surface against that user's stored Bambu Cloud token (#1182).
    Without an API-key cloud-owner, the cloud tier remains empty (the same
    behaviour as a JWT request from a user with no cloud token).
    """
    cloud_token_user = current_user or api_key_cloud_owner
    orca_cloud, orca_cloud_status = await _fetch_orca_cloud_presets(db, cloud_token_user, refresh=refresh)
    cloud, cloud_status = await _fetch_cloud_presets(db, cloud_token_user, refresh=refresh)
    local = await _fetch_local_presets(db)
    standard = await _fetch_bundled_presets(db, refresh=refresh)

    orca_cloud, cloud, local, standard = _enrich_cloud_metadata(orca_cloud, cloud, local, standard)

    return UnifiedPresetsResponse(
        orca_cloud=UnifiedPresetsBySlot(**orca_cloud),
        cloud=UnifiedPresetsBySlot(**cloud),
        local=UnifiedPresetsBySlot(**local),
        standard=UnifiedPresetsBySlot(**standard),
        cloud_status=cloud_status,
        orca_cloud_status=orca_cloud_status,
    )


@router.get("/loaded-filaments", response_model=LoadedFilamentsResponse)
async def list_loaded_filaments(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_permission(Permission.LIBRARY_UPLOAD, Permission.PRINTERS_READ)),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
) -> LoadedFilamentsResponse:
    """Online printers and the filaments loaded on them, for the Slice dialog's
    "only online printers" / "only loaded filaments" filters.

    Online is active, not archived and connected; an API key sees the printers
    on its list. A filament is the spool a slot holds and its family — read
    from the feed snapshot, so a slot advertised under another profile answers
    with its real spool. Read-only: nothing is asked of a printer or of
    Spoolman. Needs the right to slice AND the right to read printers: the
    answer is printer facts (who is online, what is loaded).
    """
    from backend.app.core.printer_scope import request_printer_scope
    from backend.app.services.printer_manager import printer_manager
    from backend.app.services.slice_loaded_filaments import loaded_filaments

    return await loaded_filaments(
        db,
        printer_manager,
        allowed=request_printer_scope(request),
        user=current_user,
        key_owner=api_key_cloud_owner,
    )


@router.get("/filament-preset/info", response_model=FilamentPresetInfo)
async def get_filament_preset_info(
    source: str,
    id: str,
    db: AsyncSession = Depends(get_db),
    user: User | None = Depends(require_permission(Permission.PRINTERS_READ)),
) -> FilamentPresetInfo:
    """Resolve a filament preset's flow-rate-relevant metadata on demand.

    The ``/slicer/presets`` listing is thin (id + name + filament_type +
    colour) — for cloud / standard sources the listing doesn't expose
    ``filament_flow_ratio`` because resolving every entry to its full JSON
    on every modal open would hit Bambu Cloud N times. This endpoint
    resolves a single picked preset via :func:`resolve_preset_ref` and
    returns the flow-rate fields the Flow Rate verify-download page
    needs to auto-prefill the pass-1 baseline. Per-call cost = one
    cloud-detail fetch (cloud), one DB read (local), or no I/O
    (standard's stub). Frontend caches the result per ``(source, id)``.
    """
    from backend.app.schemas.slicer import PresetRef
    from backend.app.services.preset_resolver import resolve_preset_ref

    if source not in ("cloud", "orca_cloud", "local", "standard"):
        raise HTTPException(400, f"Invalid source {source!r}")
    ref = PresetRef(source=source, id=id)  # type: ignore[arg-type]
    try:
        content = await resolve_preset_ref(db, user, ref, slot="filament")
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001 — never break the modal on a resolve failure
        logger.warning("filament-preset/info resolve failed for %s/%s: %s", source, id, e)
        return FilamentPresetInfo()

    flow_ratio = _parse_filament_flow_ratio(content)
    filament_type, _ = _parse_filament_metadata(content)
    return FilamentPresetInfo(flow_ratio=flow_ratio, filament_type=filament_type)


# Per-slicer health cache: ``{(kind, url): (timestamp, payload)}``. 30 s TTL
# keeps a tab's modal-render-time check off the wire while the user clicks
# around, but is still tight enough that a sidecar that just came up (e.g.
# user ran ``docker compose up`` after opening the modal) becomes available
# within half a minute. Cache is process-local; a fleet running multiple
# BamDude workers re-checks per-worker, which is fine -- the hit is one
# 5 s-timeout HTTP GET.
_HEALTH_TTL_SECONDS = 30.0
_health_cache: dict[tuple[str, str], tuple[float, dict]] = {}


@router.get("/health/{slicer}")
async def get_slicer_health(
    slicer: str,
    db: AsyncSession = Depends(get_db),
    _: User | None = Depends(require_permission(Permission.LIBRARY_READ)),
):
    """Probe a sidecar's ``GET /health`` endpoint and return its status.

    Used by the SliceModal radio to dim an unreachable slicer option and
    by Settings → Slicing to render a green/red indicator
    next to each URL field. ``slicer`` must be ``orcaslicer`` or
    ``bambu_studio``.

    Response shape:

    - ``{healthy: true, version: "2.3.2", sidecar_version: "1.10.0",
      sidecar_node_version: "26.15.1", sidecar_commit: "<40 hex>",
      sidecar_required: "1.8.0", sidecar_outdated: false}`` when the sidecar
      replied 2xx. ``version`` is the SLICER's; ``sidecar_version`` is the
      sidecar's own code version (None for an image that predates it), with
      the Node.js it runs on and the commit its image was built from (None
      for an image that does not say) and
      ``sidecar_outdated`` says it is older than this backend needs — the
      slicer card then tells the operator to rebuild the containers. Such a
      sidecar stays ``healthy``: it slices, as far as it can.
    - ``{healthy: false, error: "<message>", url: "..."}`` when the URL
      is empty, the sidecar is unreachable, or it replied non-2xx. URL
      is included so the modal can show "BambuStudio at <url> unreachable".

    ``source`` says which of the two it is. For the slicer installed on this
    computer (``installed``) the answer has no address; it has the ``state``,
    the ``version``, the ``checked_version`` this BamDude was checked with, the
    ``downloaded_bytes`` of presets on their way and the ``restarts`` of its
    service, which is a sidecar of our own (``sidecar_version``).

    A sidecar's answer is cached 30 s per ``(slicer, resolved_url)`` to keep
    the modal-render poll off the wire under fast clicks.
    """
    import time

    import httpx

    from backend.app.services import slicer_api
    from backend.app.services.slicer_routing import resolve_slicer, slicer_label

    target = await resolve_slicer(db, slicer_override=slicer, wait=False)
    chosen, api_url = target.kind, target.base_url
    if chosen is None:
        raise HTTPException(status_code=400, detail=f"Unknown slicer: '{slicer}'.")
    if target.source == "installed":
        return await _installed_health(target)
    if not api_url:
        return {
            "healthy": False,
            "source": "sidecar",
            "error": f"{slicer_label(chosen)} API URL is not configured.",
            "url": None,
        }

    cache_key = (chosen, api_url)
    now = time.monotonic()
    cached = _health_cache.get(cache_key)
    if cached and (now - cached[0]) < _HEALTH_TTL_SECONDS:
        return cached[1]

    payload: dict
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.get(f"{api_url}/health")
        if response.status_code >= 200 and response.status_code < 300:
            body = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
            version = body.get("version") or body.get("checks", {}).get("orcaslicer", {}).get("version")
            payload = {
                "healthy": True,
                "url": api_url,
                "version": version,
                **slicer_api.sidecar_facts(body),
                "sidecar_required": str(slicer_api.REQUIRED_SIDECAR_VERSION),
                "sidecar_outdated": slicer_api.sidecar_is_outdated(slicer_api.sidecar_version_of(body)),
            }
        else:
            payload = {"healthy": False, "url": api_url, "error": f"sidecar returned HTTP {response.status_code}"}
    except httpx.RequestError as exc:
        payload = {"healthy": False, "url": api_url, "error": f"sidecar unreachable: {type(exc).__name__}"}

    payload["source"] = "sidecar"
    _health_cache[cache_key] = (now, payload)
    return payload


async def _installed_health(target: SlicerTarget) -> dict:
    from backend.app.i18n.api_errors import refusal_language, translate_sentence
    from backend.app.services.local_slicer.runtime import local_slicers
    from backend.app.services.slicer_routing import installed_refusal

    kind = target.kind
    status = await local_slicers.status(kind)
    if target.state == "off":
        state = "off"
    else:
        # Found and chosen, but nothing has asked for it yet: the first slice starts it.
        state = "starting" if status["state"] == "available" else status["state"]
    facts = ("reason", "version", "checked_version", "downloaded_bytes", "restarts")
    facts += ("sidecar_version", "sidecar_node_version", "sidecar_commit")
    health = {key: status[key] for key in facts}
    health |= {"healthy": state == "ready", "source": "installed", "url": None, "state": state}
    if state != "ready":
        health["error"] = translate_sentence(installed_refusal(kind, state), refusal_language())
    return health


async def _slicer_sources(db: AsyncSession) -> dict:
    from backend.app.services.local_slicer.runtime import local_slicers
    from backend.app.services.slicer_routing import SLICER_KINDS, slicer_source

    return {
        kind: {"source": await slicer_source(db, kind), "installed": await local_slicers.status(kind)}
        for kind in SLICER_KINDS
    }


@router.get("/sources", dependencies=[RequireAdmin()])
async def get_slicer_sources(
    db: AsyncSession = Depends(get_db),
    _: User | None = Depends(require_permission(Permission.SETTINGS_READ)),
) -> dict:
    """Where each slicer runs, and the one installed on this computer whether it is chosen or not.

    ``installed.state`` is ``available`` for a slicer that was found and is not chosen, else what its service is
    doing. The only answer that names the program's folder.
    """
    return await _slicer_sources(db)


@router.post("/sources/rescan", dependencies=[RequireAdmin()])
async def rescan_slicer_sources(
    db: AsyncSession = Depends(get_db),
    _: User | None = Depends(require_permission(Permission.SETTINGS_UPDATE)),
) -> dict:
    """Look for the installed slicers again, and try once more with one that had given up."""
    from backend.app.services.local_slicer.runtime import local_slicers

    await db.commit()  # it may take seconds: no transaction waits with it
    await local_slicers.rescan()
    return await _slicer_sources(db)


@router.get("/preview-progress/{request_id}")
async def get_preview_slice_progress(
    request_id: str,
    db: AsyncSession = Depends(get_db),
    _: User | None = Depends(require_permission(Permission.LIBRARY_READ)),
):
    """Proxy to the sidecar's ``GET /slice/progress/:requestId``.

    The SliceModal's filament-requirements call kicks off a real preview
    slice on the sidecar to discover which AMS slots the picked plate
    actually consumes. That HTTP call holds open for the full slice
    duration (multi-second to multi-minute on complex models), and the
    browser can't reach the sidecar directly thanks to the same-origin
    policy + the sidecar's CORS allowlist. This endpoint forwards the
    poll so the modal's inline spinner can show "Generating G-code (45%)"
    instead of an opaque elapsed-time counter while the preview runs.

    Returns the sidecar's snapshot verbatim, or 404 when the request_id
    is unknown / completed and grace-window-expired.
    """
    from backend.app.services.slicer_routing import resolve_slicer

    target = await resolve_slicer(db)
    if target.base_url is None:
        raise HTTPException(status_code=503, detail="No slicer is ready")
    try:
        async with target.service() as service:
            snapshot = await service.progress(request_id)
    except SlicerApiUnavailableError:
        # Sidecar unreachable: surface as 503 instead of 500 so the
        # frontend's poller can keep trying without flagging a hard error.
        raise HTTPException(status_code=503, detail="The slicer does not answer") from None
    if snapshot is None:
        raise HTTPException(status_code=404, detail="Progress unavailable")
    return snapshot


@router.get("/preset-values")
async def get_preset_values(
    source: str = Query(..., description="Preset tier: 'local', 'cloud', 'orca_cloud' or 'standard'."),
    id: str = Query(..., description="Preset id within that tier."),
    slot: str = Query(
        "process",
        description=(
            "Preset slot: 'process', 'printer' for the nozzle the line widths are judged against, or "
            "'filament' for the slice dialog's Filament tab."
        ),
    ),
    slicer: str | None = Query(
        None,
        description="The slicer the dialog slices with ('orcaslicer' or 'bambu_studio'); the preferred one when absent.",
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_permission(Permission.LIBRARY_UPLOAD)),
) -> dict:
    """Effective values of a preset, with its ``inherits:`` chain flattened.

    Flattened by the sidecar of ``slicer``, the one the slice will run on: the
    slice route resolves the same preset there to count the slots it prints
    with, and each slicer bundles its own profile tree.

    Drives the slice dialog's process-settings panel. Without this the panel can
    only show the option schema's compiled-in defaults, so a preset that sets a
    0.42 mm line width appears as the C++ default of 0 — which means "derive
    from the nozzle", not "zero". A printer preset's values give the panel the
    nozzle diameters the slicer's ``validate`` holds the line widths to.

    ⚠️ The flattening is done by the SIDECAR, deliberately. A "Standard" pick is
    only an ``{inherits: "<name>"}`` stub on our side, and even local/cloud
    presets are deltas: the values live in the profile tree bundled inside the
    running sidecar image. Our own resolver walks OrcaSlicer's *published* tree
    instead, which can disagree with what actually slices — numbers from it
    would be confidently wrong.

    Returns ``{"resolved": false, "values": {}, "reason": "..."}`` rather than an
    error whenever the values cannot be obtained. ⚠️ ``reason`` is what makes the
    fallback actionable: an install rebuilds its sidecar independently of
    BamDude's own version, so the common cause is a sidecar older than this
    endpoint — which the user fixes by rebuilding, if we say so instead of
    "could not read the values".
    """
    # The sidecar's resolver names a printer preset by its profile directory, `machine`.
    category = {"process": "process", "printer": "machine", "filament": "filament"}.get(slot)
    if category is None:
        raise HTTPException(status_code=400, detail="Only the 'process', 'printer' and 'filament' slots are supported")

    ref = PresetRef(source=source, id=id)

    def unresolved(reason: str) -> dict:
        return {"resolved": False, "values": {}, "reason": reason}

    try:
        profile_json = await resolve_preset_ref(db, current_user, ref, slot)
    except HTTPException:
        # A preset the caller cannot resolve is not a reason to break the panel;
        # the slice itself reports it properly if they go ahead.
        logger.info("Could not resolve %s preset %s for value lookup", slot, id)
        return unresolved("preset_unresolved")

    from backend.app.services.slicer_routing import resolve_slicer

    target = await resolve_slicer(db, slicer_override=slicer)
    if target.base_url is None:
        return unresolved("not_configured")

    service = target.service()
    try:
        resolved = await service.resolve_profile(profile_json, category)
    except SlicerApiUnavailableError:
        return unresolved("sidecar_unavailable")
    finally:
        await service.close()

    if resolved.values is None:
        return unresolved(resolved.reason)
    body = {"resolved": True, "values": resolved.values, "reason": "ok"}
    if slot == "printer":
        from backend.app.services.slice_nozzle_plan import dialog_extruders

        # The slice dialog's flow and side pickers (G01·П1 §11): the nozzle plan's own profile reader.
        body["extruders"] = dialog_extruders(resolved.values)
    return body
