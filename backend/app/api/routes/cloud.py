"""
Bambu Lab Cloud API Routes

Handles authentication and profile management with Bambu Cloud.
"""

import json
import logging
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Request
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.core.auth import RequirePermission, _api_key_authority_or_none, is_api_key_token, security
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.models.user import User
from backend.app.schemas.cloud import (
    CloudAuthStatus,
    CloudDevice,
    CloudLoginRequest,
    CloudLoginResponse,
    CloudTokenRequest,
    CloudVerifyRequest,
    FirmwareUpdateInfo,
    FirmwareUpdatesResponse,
    SlicerSetting,
    SlicerSettingCreate,
    SlicerSettingDeleteResponse,
    SlicerSettingsResponse,
    SlicerSettingUpdate,
)
from backend.app.services import cloud_preset_refs
from backend.app.services.bambu_cloud import (
    _SLICER_API_VERSION,
    BambuCloudAuthError,
    BambuCloudError,
    BambuCloudNameTaken,
    BambuCloudService,
    BambuCloudUpdateFailed,
    cloud_setting_id,
)

# Credential storage is a service seam (upstream #2845); these names stay
# importable from here for the routes and tests that already use them.
from backend.app.services.bambu_cloud_credentials import (  # noqa: F401
    CLOUD_EMAIL_KEY,
    CLOUD_REFRESH_TOKEN_KEY,
    CLOUD_REGION_KEY,
    CLOUD_TOKEN_INVALID_KEY,
    CLOUD_TOKEN_KEY,
    _normalise_region,
    get_stored_refresh_token,
    get_stored_token,
    is_cloud_token_invalid,
    mark_cloud_token_invalid,
    renew_or_invalidate,
)
from backend.app.utils.filament_ids import filament_id_to_setting_id
from backend.app.utils.slicer_strings import first_slicer_string

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/cloud", tags=["cloud"])


async def _refresh_or_invalidate(cloud, captured) -> str | None:
    """The service's answer to Bambu's expiry 401 (its ``on_auth_failure``).

    Delegates to the credential seam — refresh and persist, else mark dead;
    a renewal that could not reach Bambu writes nothing — and hands the
    outcome back so the service can repeat the request once after a renewal.
    The service's snapshot follows the stored pair, so what the request guards
    afterwards is the credential it actually finished with.
    """
    from backend.app.services.cloud_credentials import CredentialSnapshot

    held = getattr(cloud, "credential_snapshot", None)
    outcome, _token, stored = await renew_or_invalidate(
        held if isinstance(held, CredentialSnapshot) else captured, cloud
    )
    if stored is not None:
        cloud.credential_snapshot = stored
    return outcome


def _cloud_failure(exc: BambuCloudError) -> HTTPException:
    """What a route answers when a Bambu Cloud call failed.

    401 only when Bambu refused the credential (the session expired and could
    not be renewed). Everything else — Bambu unreachable, a 5xx, a page where
    JSON belongs, a refusal of this one request — is a 502: the upstream's
    failure, not the caller's and not ours. The stored token is never cleared
    here: an expiry is already recorded by the service's handler (the status
    then says "expired", and the email and region stay for the next sign-in),
    and a network failure proves nothing about it. A rename onto a name another
    preset holds is our own check, made before anything changed: the caller's
    to change (409 ``preset_name_taken``), never retried as an upstream failure.
    """
    if isinstance(exc, BambuCloudAuthError):
        return HTTPException(status_code=401, detail="Authentication expired")
    if isinstance(exc, BambuCloudNameTaken):
        return HTTPException(status_code=409, detail={"error": "preset_name_taken", "message": str(exc)})
    return HTTPException(status_code=502, detail=str(exc))


async def store_token(
    db: AsyncSession,
    token: str,
    email: str,
    region: str,
    user: User | None = None,
    refresh_token: str | None = None,
    *,
    captured=None,
) -> None:
    """Replace the pair only in the account/provider incarnation that began the login."""
    from backend.app.services.bambu_cloud import invalidate_validation_cache
    from backend.app.services.cloud_credentials import snapshot, write

    captured = captured or await snapshot(db, user, "bambu")
    invalidate_validation_cache(token)
    await write(
        db,
        captured,
        {
            "cloud_token": token,
            "cloud_refresh_token": refresh_token,
            "cloud_email": email,
            "cloud_region": _normalise_region(region),
            "cloud_token_invalid_at": None,
        },
        replace_binding=True,
    )


async def clear_token(db: AsyncSession, user: User | None = None, *, captured=None) -> None:
    from backend.app.services.bambu_cloud import invalidate_validation_cache
    from backend.app.services.cloud_credentials import snapshot, write

    captured = captured or await snapshot(db, user, "bambu")
    token, _, _ = await get_stored_token(db, user)
    if token:
        invalidate_validation_cache(token)
    await write(
        db,
        captured,
        {
            "cloud_token": None,
            "cloud_refresh_token": None,
            "cloud_email": None,
            "cloud_region": None,
            "cloud_token_invalid_at": None,
        },
        replace_binding=True,
    )


async def build_authenticated_cloud(db: AsyncSession, user: User | None) -> BambuCloudService | None:
    from backend.app.services.cloud_credentials import snapshot

    captured = await snapshot(db, user, "bambu")
    # Read the credential from this generation, not the auth dependency's detached ORM snapshot.
    owner = await db.get(User, captured.user_id, populate_existing=True)
    token, _, region = await get_stored_token(db, owner)
    if not token:
        return None
    refresh = await get_stored_refresh_token(db, owner)
    await db.commit()  # No database checkout or account guard across cloud I/O.
    cloud = BambuCloudService(region=region, on_auth_failure=lambda: _refresh_or_invalidate(cloud, captured))
    cloud.set_token(token)
    cloud.set_refresh_token(refresh)
    cloud.credential_snapshot = captured
    return cloud


async def resolve_api_key_cloud_owner(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(security)] = None,
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
    db: AsyncSession = Depends(get_db),
    request: Request = None,
) -> User | None:
    """Permissive dep: resolve "the user behind this API key" for cloud routes.

    Returns the owning ``User`` when:

    1. The request carries a valid, enabled API key (X-API-Key header or
       a Bearer API key).
    2. The key has ``can_access_cloud=True`` AND a non-NULL ``user_id``.
    3. That user exists and is active.

    Returns ``None`` for every other case (no auth header, JWT, key without
    cloud access, key without owner, missing/inactive owner). Designed to
    be combined with the route's existing ``current_user`` dependency:

        cloud_token_user = current_user or api_key_cloud_owner

    This way a JWT-authenticated request keeps using its own token (the old
    behaviour), an API-key request gets routed to the key's owner's token
    (the new #1182 behaviour), and an ownerless / cloud-denied API key
    silently falls through so the route can 401 like before.

    Invalid keys resolve to None: ``RequirePermission`` guards the route and
    supplies its usual 403/401. A saturated hash worker returns transient 503
    here as everywhere else; it must not be mistaken for an invalid key.
    """
    api_key_value: str | None = None
    if x_api_key:
        api_key_value = x_api_key
    elif credentials is not None and is_api_key_token(credentials.credentials):
        api_key_value = credentials.credentials

    if not api_key_value:
        return None

    authority = await _api_key_authority_or_none(request, api_key_value)
    if authority is None or "can_access_cloud" not in authority.scope_flags or authority.key.user_id is None:
        return None

    # Load the user with groups so downstream permission checks (if the
    # caller composes this with anything that inspects permissions) work
    # without lazy-loading.
    result = await db.execute(
        select(User)
        .where(User.id == authority.key.user_id, User.is_active.is_(True))
        .options(selectinload(User.groups))
    )
    owner = result.scalar_one_or_none()
    if owner is not None:
        from backend.app.core.auth_lifetime import capture_key

        owner._cloud_authority = capture_key(authority.key)
    return owner


@router.get("/status", response_model=CloudAuthStatus)
async def get_auth_status(
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.CLOUD_AUTH),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    """Get current cloud authentication status.

    "We hold a token" is not the same claim as "Bambu accepts it", and this
    endpoint used to make the former while reporting the latter: it asked
    ``cloud.is_authenticated``, which was a string-presence check behind a
    self-renewing expiry, so it answered ``true`` for as long as any token
    existed - including tokens Bambu had been rejecting for months (upstream
    #2562). It now asks Bambu.

    The verdict is cached for five minutes inside the service, so the several
    components polling this endpoint don't each pay a round-trip. When Bambu
    can't be reached the answer is ``None`` and we report the last known state
    rather than signing the user out over a transient outage.

    ``region`` is exposed so the frontend can show "Connected (China)" after a
    reload without relying on local state.
    """
    current_user = current_user or api_key_cloud_owner
    from backend.app.services.cloud_credentials import snapshot

    captured = await snapshot(db, current_user, "bambu")
    current_user = await db.get(User, captured.user_id, populate_existing=True)
    token, email, region = await get_stored_token(db, current_user)
    if not token:
        return CloudAuthStatus(is_authenticated=False, email=None, region=None, sign_in_expired=False)

    known_invalid = await is_cloud_token_invalid(db, current_user)
    refresh = await get_stored_refresh_token(db, current_user)

    await db.commit()
    # An expired access token is renewed here as on every other path, so a
    # status poll is not the one request that declares a renewable sign-in dead.
    cloud = BambuCloudService(region=region, on_auth_failure=lambda: _refresh_or_invalidate(cloud, captured))
    cloud.set_token(token)
    cloud.set_refresh_token(refresh)
    try:
        if known_invalid:
            # Already recorded as dead. Don't re-ask Bambu on every poll - only a
            # new login can change this, and that clears the flag.
            accepted: bool | None = False
        else:
            accepted = await cloud.validate_token()
    finally:
        await cloud.close()

    if accepted is None:
        # Bambu unreachable / 5xx / Cloudflare challenge. Report what we last
        # knew - a cloud outage must not present as "your sign-in expired".
        accepted = not known_invalid

    return CloudAuthStatus(
        is_authenticated=bool(accepted),
        email=email if accepted else None,
        region=region if accepted else None,
        # Distinguishes "you were signed in and the token died" from "you never
        # signed in" - the UI shows the same login form either way, but only the
        # former deserves an explanation for why it reappeared.
        sign_in_expired=not accepted,
    )


@router.post("/login", response_model=CloudLoginResponse)
async def login(
    request: CloudLoginRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.CLOUD_AUTH),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    """
    Initiate login to Bambu Cloud.

    This will trigger either:
    - Email verification: A code is sent to the user's email
    - TOTP verification: User enters code from their authenticator app

    After receiving/generating the code, call /cloud/verify to complete the login.
    For TOTP, include the tfa_key from this response in the verify request.
    """
    current_user = current_user or api_key_cloud_owner
    from backend.app.services.cloud_credentials import snapshot

    captured = await snapshot(db, current_user, "bambu")
    await db.commit()
    cloud = BambuCloudService(region=request.region)

    try:
        result = await cloud.login_request(request.email, request.password)

        if result.get("success") and cloud.access_token:
            # Direct login succeeded (rare)
            await store_token(
                db,
                cloud.access_token,
                request.email,
                request.region,
                current_user,
                cloud.refresh_token,
                captured=captured,
            )
            from backend.app.services.filament_preset_sync import request_sync_soon

            request_sync_soon()  # freshly connected cloud mirrors within seconds (spec A trigger)

        return CloudLoginResponse(
            success=result.get("success", False),
            needs_verification=result.get("needs_verification", False),
            message=result.get("message", "Unknown error"),
            verification_type=result.get("verification_type"),
            tfa_key=result.get("tfa_key"),
            reason=result.get("reason"),
        )
    except BambuCloudError as e:
        # Bambu could not be reached. A wrong password is Bambu's own answer
        # and comes back above as ``success=False`` with its message.
        raise HTTPException(status_code=502, detail=str(e))
    finally:
        await cloud.close()


@router.post("/verify", response_model=CloudLoginResponse)
async def verify_code(
    request: CloudVerifyRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.CLOUD_AUTH),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    """
    Complete login with verification code (email or TOTP).

    For email verification:
    - After calling /cloud/login, the user receives an email with a 6-digit code
    - Submit the code with email address

    For TOTP verification:
    - The user enters the 6-digit code from their authenticator app
    - Include the tfa_key from the /cloud/login response

    ``request.region`` must match the region used in /cloud/login so that
    the TOTP call hits the correct TFA endpoint (bambulab.com vs bambulab.cn).
    """
    current_user = current_user or api_key_cloud_owner
    from backend.app.services.cloud_credentials import snapshot

    captured = await snapshot(db, current_user, "bambu")
    await db.commit()
    cloud = BambuCloudService(region=request.region)

    try:
        # Use TOTP verification if tfa_key is provided
        if request.tfa_key:
            result = await cloud.verify_totp(request.tfa_key, request.code)
        else:
            result = await cloud.verify_code(request.email, request.code)

        if result.get("success") and cloud.access_token:
            await store_token(
                db,
                cloud.access_token,
                request.email,
                request.region,
                current_user,
                cloud.refresh_token,
                captured=captured,
            )
            from backend.app.services.filament_preset_sync import request_sync_soon

            request_sync_soon()  # freshly connected cloud mirrors within seconds (spec A trigger)

        return CloudLoginResponse(
            success=result.get("success", False),
            needs_verification=False,
            message=result.get("message", "Unknown error"),
            reason=result.get("reason"),
        )
    except BambuCloudError as e:
        # Bambu could not be reached — not a wrong code (see ``login``).
        raise HTTPException(status_code=502, detail=str(e))
    finally:
        await cloud.close()


@router.post("/token", response_model=CloudAuthStatus)
async def set_token(
    request: CloudTokenRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.CLOUD_AUTH),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    """
    Set access token directly.

    For users who already have a token (e.g., from Bambu Studio). The
    selected ``region`` is persisted alongside the token so every subsequent
    request hits the right Bambu API endpoint, including after a restart.
    """
    current_user = current_user or api_key_cloud_owner
    from backend.app.services.cloud_credentials import snapshot

    # A pasted token comes with the whitespace around it. One that cannot be
    # a bearer at all (empty, a space or a line break inside, not ASCII) is
    # refused here: sent on, it fails inside the HTTP client and would read as
    # "Bambu Cloud could not be reached".
    access_token = request.access_token.strip()
    if not access_token or not access_token.isascii() or not all(33 <= ord(ch) <= 126 for ch in access_token):
        raise HTTPException(status_code=401, detail="Invalid token")

    captured = await snapshot(db, current_user, "bambu")
    await db.commit()
    cloud = BambuCloudService(region=request.region)
    cloud.set_token(access_token)

    try:
        # Verify token works by trying to get profile
        await cloud.get_user_profile()
        await store_token(db, access_token, "token-auth", request.region, current_user, captured=captured)
        from backend.app.services.filament_preset_sync import request_sync_soon

        request_sync_soon()  # freshly connected cloud mirrors within seconds (spec A trigger)
        return CloudAuthStatus(is_authenticated=True, email="token-auth", region=request.region)
    except BambuCloudError as e:
        # "Invalid token" only when Bambu itself refused it; an unreachable
        # Bambu says nothing about the token the user pasted.
        if isinstance(e, BambuCloudAuthError) or e.status_code in (401, 403):
            raise HTTPException(status_code=401, detail="Invalid token")
        raise HTTPException(status_code=502, detail=str(e))
    finally:
        await cloud.close()


@router.post("/logout")
async def logout(
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.CLOUD_AUTH),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    """Log out of Bambu Cloud."""
    current_user = current_user or api_key_cloud_owner
    await clear_token(db, current_user)
    return {"success": True}


@router.get("/settings", response_model=SlicerSettingsResponse)
async def get_slicer_settings(
    version: str = _SLICER_API_VERSION,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.CLOUD_AUTH),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    """
    Get all slicer settings (filament, printer, process presets).

    Requires authentication.
    """
    current_user = current_user or api_key_cloud_owner
    cloud = await build_authenticated_cloud(db, current_user)
    if cloud is None or not cloud.is_authenticated:
        if cloud is not None:
            await cloud.close()
        raise HTTPException(status_code=401, detail="Not authenticated")

    try:
        data = await cloud.get_slicer_settings(version)

        result = SlicerSettingsResponse()

        # Map API keys to our types (API uses 'print' for process presets)
        type_mapping = {
            "filament": "filament",
            "printer": "printer",
            "print": "process",  # API calls it 'print', we call it 'process'
        }

        for api_key, our_type in type_mapping.items():
            type_data = data.get(api_key, {})
            private_settings = type_data.get("private", [])
            public_settings = type_data.get("public", [])

            parsed = []
            # Private (custom) presets first
            for s in private_settings:
                parsed.append(
                    SlicerSetting(
                        setting_id=s.get("setting_id", s.get("id", "")),
                        name=s.get("name", "Unknown"),
                        type=our_type,
                        version=s.get("version"),
                        user_id=s.get("user_id"),
                        updated_time=s.get("updated_time"),
                        is_custom=True,
                        filament_vendor=first_slicer_string(s.get("filament_vendor")),
                    )
                )
            # Public (default) presets
            for s in public_settings:
                parsed.append(
                    SlicerSetting(
                        setting_id=s.get("setting_id", s.get("id", "")),
                        name=s.get("name", "Unknown"),
                        type=our_type,
                        version=s.get("version"),
                        user_id=s.get("user_id"),
                        updated_time=s.get("updated_time"),
                        is_custom=False,
                        filament_vendor=first_slicer_string(s.get("filament_vendor")),
                    )
                )
            setattr(result, our_type, parsed)

        return result
    except BambuCloudError as e:
        raise _cloud_failure(e)
    finally:
        await cloud.close()


@router.get("/settings/{setting_id}")
async def get_setting_detail(
    setting_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.CLOUD_AUTH),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    """
    Get detailed information for a specific setting/preset.

    Returns the full preset configuration.
    """
    current_user = current_user or api_key_cloud_owner
    cloud = await build_authenticated_cloud(db, current_user)
    if cloud is None or not cloud.is_authenticated:
        if cloud is not None:
            await cloud.close()
        raise HTTPException(status_code=401, detail="Not authenticated")

    try:
        data = await cloud.get_setting_detail(setting_id)
        return data
    except BambuCloudError as e:
        raise _cloud_failure(e)
    finally:
        await cloud.close()


@router.get("/filaments", response_model=list[SlicerSetting])
async def get_filament_presets(
    version: str = _SLICER_API_VERSION,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.INVENTORY_READ),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    """
    Get just filament presets (convenience endpoint).

    Returns all filament presets with custom presets first.
    Uses the same cache as get_slicer_settings.
    """
    current_user = current_user or api_key_cloud_owner
    settings = await get_slicer_settings(version=version, db=db, current_user=current_user)
    return settings.filament


# Cache for filament preset info (setting_id -> {name, k})
_filament_cache: dict[str, dict] = {}
_filament_cache_time: float = 0
FILAMENT_CACHE_TTL = 300  # 5 minutes


async def _enrich_from_local_presets(
    unresolved_ids: list[str],
    result: dict,
    db: AsyncSession,
) -> dict:
    """Fall back to local profiles for filament IDs not resolved by cloud.

    Matches by checking the setting_id field inside the local preset's
    resolved JSON blob (stored in the 'setting' column).
    """
    from sqlalchemy import text

    from backend.app.models.local_preset import LocalPreset

    # Build lookup: converted setting_id -> original filament_id
    id_map: dict[str, str] = {}
    for fid in unresolved_ids:
        converted = _filament_id_to_setting_id(fid)
        id_map[converted] = fid
        # Also map the original in case the JSON uses that form
        id_map[fid] = fid

    try:
        # Query filament presets that have a setting_id matching any of our IDs
        # json_extract is supported in SQLite >= 3.9 and all modern Python builds
        candidates = await db.execute(
            select(LocalPreset).where(
                LocalPreset.preset_type == "filament",
                text("json_extract(setting, '$.setting_id') IS NOT NULL"),
            )
        )
        for preset in candidates.scalars().all():
            try:
                setting_data = json.loads(preset.setting) if isinstance(preset.setting, str) else preset.setting
                preset_setting_id = setting_data.get("setting_id", "")
                if preset_setting_id in id_map:
                    original_id = id_map[preset_setting_id]
                    info = {"name": preset.name, "k": None}
                    # Try to extract K value from the local preset
                    pa = setting_data.get("pressure_advance")
                    if pa is not None:
                        try:
                            k_val = float(pa[0]) if isinstance(pa, list) else float(pa)
                            info["k"] = k_val
                        except (ValueError, TypeError, IndexError):
                            pass
                    _filament_cache[original_id] = info
                    result[original_id] = info
            except Exception:
                continue
    except Exception as e:
        logger.warning("Failed to search local presets for filament info: %s", e)

    # (The old built-in name table fallback is gone: the identity resolver
    # in Phase 0 IS the catalog and already named everything nameable.)

    # Fill remaining unresolved with empty entries
    for fid in unresolved_ids:
        if fid not in result:
            _filament_cache[fid] = {"name": "", "k": None}
            result[fid] = {"name": "", "k": None}

    return result


# _filament_id_to_setting_id is now imported from backend.app.utils.filament_ids
_filament_id_to_setting_id = filament_id_to_setting_id


@router.post("/filament-info")
async def get_filament_info(
    setting_ids: list[str] = Body(...),
    include_content: bool = Query(False),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.INVENTORY_READ),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    """
    Get filament preset info (name and K value) for multiple setting IDs.

    Lookup order: the identity resolver (catalog + mirrors — NO network)
    names every id it can; the cloud phase runs only for ids the resolver
    cannot name, or for ALL ids when ``include_content=true`` — the
    calibration wizard's opt-in for bed/nozzle/max-vol-speed content values
    the identity catalog deliberately does not carry. Tooltip/card callers
    never hit the cloud.
    """
    current_user = current_user or api_key_cloud_owner
    import time

    logger.info("get_filament_info called with %s IDs: %s", len(setting_ids), setting_ids)

    global _filament_cache, _filament_cache_time

    # Clear stale cache
    if time.time() - _filament_cache_time > FILAMENT_CACHE_TTL:
        _filament_cache = {}
        _filament_cache_time = time.time()

    from backend.app.services.cloud_credentials import changed, current, snapshot

    captured = await snapshot(db, current_user, "bambu") if current_user is not None else None
    namespace = captured.namespace if captured is not None else ("public",)
    result = {}
    unresolved_ids: list[str] = []

    # Phase 0: the identity resolver — catalog + mirrors, zero network.
    from backend.app.services.filament_identity import resolve_raw, resolve_tray

    resolver_named: set[str] = set()
    for setting_id in setting_ids:
        if not setting_id:
            continue
        resolved = await resolve_tray(db, setting_id)
        if not resolved.family:
            resolved = (
                await resolve_raw(db, setting_id, owner_user_id=current_user.id)
                if current_user is not None
                else resolved
            )
        if resolved.family and resolved.display_name:
            entry: dict = {"name": resolved.display_name, "k": None}
            if resolved.nozzle_temp_min is not None:
                entry["nozzle_temp_min"] = resolved.nozzle_temp_min
            if resolved.nozzle_temp_max is not None:
                entry["nozzle_temp_max"] = resolved.nozzle_temp_max
            result[setting_id] = entry
            resolver_named.add(setting_id)

    # Phase 1: Check cache (content-enriched entries from earlier wizard calls)
    for setting_id in setting_ids:
        if not setting_id or setting_id in resolver_named:
            continue
        if (namespace, setting_id) in _filament_cache:
            result[setting_id] = _filament_cache[namespace, setting_id]
        elif setting_id in _filament_cache:
            result[setting_id] = _filament_cache[setting_id]
        else:
            unresolved_ids.append(setting_id)

    if include_content:
        # The wizard wants cloud content values for every id, resolver-named
        # or not; the cloud loop's entries merge OVER the resolver names.
        unresolved_ids = [sid for sid in setting_ids if sid]

    # Phase 2: Try cloud for uncached IDs
    if unresolved_ids:
        cloud = await build_authenticated_cloud(db, current_user) if current_user is not None else None
        # Release the request's DB transaction before the sequential Bambu Cloud
        # round-trips below (#2572). build_authenticated_cloud has read the
        # stored token — the only DB access this phase needs — and nothing until
        # the fallback phase touches the DB again. Without this the session sat
        # "idle in transaction" for the full duration of N external HTTP calls
        # (the printer overview mounts one filament-info request per card, so a
        # farm dashboard pins a pooled connection per in-flight request). A later
        # DB read transparently opens a fresh transaction on the same session.
        await db.rollback()
        if cloud is not None and cloud.is_authenticated:
            try:
                still_unresolved: list[str] = []
                for setting_id in unresolved_ids:
                    try:
                        api_setting_id = _filament_id_to_setting_id(setting_id)
                        data = await cloud.get_setting_detail(api_setting_id)
                        setting = data.get("setting", {})
                        name = data.get("name", "")
                        k_value = setting.get("pressure_advance")
                        if k_value is not None:
                            try:
                                k_value = float(k_value)
                            except (ValueError, TypeError):
                                k_value = None

                        info: dict = {"name": name, "k": k_value}

                        # Derive bed / nozzle / max-volumetric-speed from the
                        # cloud preset content so the calibration wizard's
                        # production-mode form can auto-fill those values
                        # (operator picks a filament preset → BS-shape
                        # temperatures + speed appear without manual entry).
                        # Bambu's preset JSON stores these as
                        # ConfigOptionFloatsNullable / ConfigOptionInts —
                        # list-valued, one entry per logical filament slot;
                        # we surface the first non-null entry as the
                        # canonical value for the calibration's single-slot
                        # use case. The cloud also exposes these as
                        # string-typed values for back-compat with older
                        # GUIs; cast best-effort.
                        def _first_numeric(value):
                            # ``"nil"`` is Bambu's serialization sentinel for
                            # nullable ConfigOption entries (BS Config.hpp
                            # ``"nil"`` literal — "inherit from parent").
                            # Treat it the same as None / "" so the caller
                            # falls through to parent inheritance lookup.
                            if value is None or value == "nil":
                                return None
                            if isinstance(value, list):
                                for entry in value:
                                    if entry is None or entry == "" or entry == "nil":
                                        continue
                                    try:
                                        return float(entry)
                                    except (ValueError, TypeError):
                                        continue
                                return None
                            try:
                                return float(value)
                            except (ValueError, TypeError):
                                return None

                        # Bambu serializes nullable ConfigOption fields with
                        # the literal string ``"nil"`` as a sentinel for
                        # "inherit from parent" — see BS
                        # ``ConfigOptionVectorBase`` in Config.hpp (search
                        # `"nil"`). Cloud presets returned by
                        # ``get_setting_detail`` carry only the delta
                        # against ``base_id``; fields the operator left at
                        # parent defaults come back as ``["nil"]`` (or
                        # plain absent). Bed temp + max-vol-speed worked
                        # because they're usually filament-specific
                        # overrides; ``nozzle_temperature`` is more often
                        # inherited from the base material preset (e.g.
                        # ``Generic PETG-HF @BBL A1M`` keeps temps from
                        # ``fdm_filament_pet`` parent).
                        #
                        # Walk the ``base_id`` chain until a non-nil value
                        # surfaces. Each hop hits the cloud, so cap depth
                        # at 5 (BS inheritance chains are at most 2-3 hops
                        # in practice).
                        async def _resolve_inherited_numeric(
                            initial_setting: dict, initial_base_id: str | None, key: str, max_depth: int = 5
                        ):
                            """Walk the cloud preset inheritance chain to
                            find a non-nil numeric value for ``key``.
                            Stops at first concrete value, ``base_id ==
                            None``, depth cap, or fetch failure."""
                            val = _first_numeric(initial_setting.get(key))
                            if val is not None:
                                return val
                            cur_base = initial_base_id
                            for _ in range(max_depth):
                                if not cur_base:
                                    return None
                                try:
                                    parent_data = await cloud.get_setting_detail(cur_base)
                                except Exception as e:
                                    logger.debug(
                                        "get_filament_info: parent fetch failed for %s: %s",
                                        cur_base,
                                        e,
                                    )
                                    return None
                                parent_setting = parent_data.get("setting", {}) or {}
                                val = _first_numeric(parent_setting.get(key))
                                if val is not None:
                                    return val
                                cur_base = parent_data.get("base_id") or parent_setting.get("inherits")
                            return None

                        base_id = data.get("base_id") or setting.get("inherits")
                        nozzle_temp = await _resolve_inherited_numeric(setting, base_id, "nozzle_temperature")
                        bed_temp = _first_numeric(setting.get("hot_plate_temp") or setting.get("bed_temperature"))
                        if bed_temp is None:
                            bed_temp = await _resolve_inherited_numeric(setting, base_id, "hot_plate_temp")
                        max_vol_speed = _first_numeric(setting.get("filament_max_volumetric_speed"))
                        if max_vol_speed is None:
                            max_vol_speed = await _resolve_inherited_numeric(
                                setting, base_id, "filament_max_volumetric_speed"
                            )
                        if nozzle_temp is not None:
                            info["nozzle_temperature"] = nozzle_temp
                        else:
                            temp_keys = sorted(k for k in setting if "temp" in k.lower() or "nozzle" in k.lower())
                            logger.warning(
                                "get_filament_info: setting_id=%s nozzle_temperature unresolved "
                                "(base_id=%s); local temp/nozzle keys: %s",
                                setting_id,
                                base_id,
                                temp_keys,
                            )
                        if bed_temp is not None:
                            info["hot_plate_temp"] = bed_temp
                        if max_vol_speed is not None:
                            info["filament_max_volumetric_speed"] = max_vol_speed
                        # The service's snapshot: it follows a token renewed
                        # by this very request.
                        if not await current(db, cloud.credential_snapshot):
                            raise changed()
                        await db.commit()
                        _filament_cache[namespace, setting_id] = info
                        result[setting_id] = info

                        if not name:
                            still_unresolved.append(setting_id)
                    except Exception as e:
                        # A 400 here is the *expected* answer, not a fault, and the
                        # local-preset phase below exists to handle it. Two routine
                        # causes: many official presets are only addressable with a
                        # printer-variant suffix ("GFSA00" resolves, "GFSL05" does not
                        # — only "GFSL05_07" @BBL A1 does), and the bare ID is all the
                        # AMS reports; and personal "P…" presets belong to the Bambu
                        # account that sliced the file, so another account will never
                        # resolve them. One WARNING per AMS tray per tooltip refresh
                        # trains users to ignore the log. Anything else — expired
                        # token, 5xx, a connection failure — stays WARNING: a fault.
                        expected_miss = isinstance(e, BambuCloudError) and e.status_code == 400
                        logger.log(
                            logging.DEBUG if expected_miss else logging.WARNING,
                            "Failed to get cloud preset %s (API ID: %s): %s",
                            setting_id,
                            _filament_id_to_setting_id(setting_id),
                            e,
                        )
                        still_unresolved.append(setting_id)

                unresolved_ids = still_unresolved
            finally:
                captured = cloud.credential_snapshot
                await cloud.close()
        elif cloud is not None:
            await cloud.close()

    # Phase 3: Try local profiles for any IDs still without a name
    if unresolved_ids:
        result = await _enrich_from_local_presets(unresolved_ids, result, db)

    if captured is not None and not await current(db, captured):
        raise changed()
    return result


@router.get("/devices", response_model=list[CloudDevice])
async def get_devices(
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.PRINTERS_READ),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    """
    Get list of bound printer devices.

    Returns printers registered to the user's Bambu account.
    """
    current_user = current_user or api_key_cloud_owner
    cloud = await build_authenticated_cloud(db, current_user)
    if cloud is None or not cloud.is_authenticated:
        if cloud is not None:
            await cloud.close()
        raise HTTPException(status_code=401, detail="Not authenticated")

    try:
        data = await cloud.get_devices()
        devices = data.get("devices", [])

        return [
            CloudDevice(
                dev_id=d.get("dev_id", ""),
                name=d.get("name", "Unknown"),
                dev_model_name=d.get("dev_model_name"),
                dev_product_name=d.get("dev_product_name"),
                online=d.get("online", False),
            )
            for d in devices
        ]
    except BambuCloudError as e:
        raise _cloud_failure(e)
    finally:
        await cloud.close()


@router.get("/firmware-updates", response_model=FirmwareUpdatesResponse)
async def get_firmware_updates(
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.FIRMWARE_READ),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    """
    Check for firmware updates for all bound devices.

    Returns firmware version info for each device including:
    - Current installed version
    - Latest available version
    - Whether an update is available
    - Release notes for the latest version

    Requires cloud authentication.
    """
    current_user = current_user or api_key_cloud_owner
    cloud = await build_authenticated_cloud(db, current_user)
    if cloud is None or not cloud.is_authenticated:
        if cloud is not None:
            await cloud.close()
        raise HTTPException(status_code=401, detail="Not authenticated")

    try:
        # First get list of bound devices
        devices_data = await cloud.get_devices()
        devices = devices_data.get("devices", [])

        updates = []
        updates_available = 0

        # Check firmware for each device
        for device in devices:
            device_id = device.get("dev_id", "")
            device_name = device.get("name", "Unknown")

            try:
                firmware_info = await cloud.get_firmware_version(device_id)
                update_available = firmware_info.get("update_available", False)

                if update_available:
                    updates_available += 1

                updates.append(
                    FirmwareUpdateInfo(
                        device_id=device_id,
                        device_name=device_name,
                        current_version=firmware_info.get("current_version"),
                        latest_version=firmware_info.get("latest_version"),
                        update_available=update_available,
                        release_notes=firmware_info.get("release_notes"),
                    )
                )
            except BambuCloudAuthError:
                # The sign-in expired: that is the answer, not "unknown firmware".
                raise
            except BambuCloudError as e:
                logger.warning("Failed to get firmware info for %s: %s", device_name, e)
                # Still include device but with unknown firmware status
                updates.append(
                    FirmwareUpdateInfo(
                        device_id=device_id,
                        device_name=device_name,
                        current_version=None,
                        latest_version=None,
                        update_available=False,
                        release_notes=None,
                    )
                )

        return FirmwareUpdatesResponse(updates=updates, updates_available=updates_available)

    except BambuCloudError as e:
        raise _cloud_failure(e)
    finally:
        await cloud.close()


@router.post("/settings")
async def create_setting(
    request: SlicerSettingCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.CLOUD_AUTH),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    """
    Create a new slicer preset/setting.

    Creates a new preset on Bambu Cloud. The preset inherits from a base preset
    and only stores the delta (modified values).

    Type should be: 'filament', 'print', or 'printer'
    """
    current_user = current_user or api_key_cloud_owner
    cloud = await build_authenticated_cloud(db, current_user)
    if cloud is None or not cloud.is_authenticated:
        if cloud is not None:
            await cloud.close()
        raise HTTPException(status_code=401, detail="Not authenticated")

    # The editor creates again a preset an edit of this account lost (upstream #3930): the
    # token the edit's refusal carried proves which id, of which type, under which Bambu Cloud
    # sign-in. Nothing else moves what names a preset: an id the token does not prove moves
    # nothing and is said so.
    lost_id = (
        cloud_preset_refs.lost_setting_id(request.replaces_token, cloud.credential_snapshot, request.type)
        if request.replaces_token
        else None
    )
    replaced_gone: bool | None = None
    try:
        data = await cloud.create_setting(
            preset_type=request.type,
            name=request.name,
            base_id=request.base_id,
            setting=request.setting,
            version=request.version,
        )
        if lost_id:
            replaced_gone = await _is_gone(cloud, request.type, lost_id)
    except BambuCloudError as e:
        raise _cloud_failure(e)
    finally:
        await cloud.close()
    data = data if isinstance(data, dict) else {}
    followed = cloud_preset_refs.Followed()
    new_id = cloud_setting_id(data)
    if request.replaces_token and not lost_id:
        followed.left_behind.append("not_moved")
    elif lost_id and replaced_gone and new_id:
        # Still gone: what names the lost id follows the new preset.
        followed = await cloud_preset_refs.follow(db, lost_id, new_id, data.get("name") or request.name)
    elif lost_id and replaced_gone is not False:
        # Unread, or no id in the answer: nothing moves, and what names the lost id is told.
        followed = await cloud_preset_refs.report_unmoved(db, lost_id)
    cloud_preset_refs.listings_changed()
    return {**data, "references_left_behind": followed.left_behind}


async def _is_gone(cloud, preset_type: str, setting_id: str) -> bool | None:
    """Whether this account's list no longer shows ``setting_id``; None when the list cannot be read."""
    try:
        return not await cloud.has_own_setting(preset_type, setting_id)
    except BambuCloudError as exc:
        logger.warning("Could not read whether cloud preset %s is gone: %s", setting_id, exc)
        return None


@router.put("/settings/{setting_id}")
async def update_setting(
    setting_id: str,
    request: SlicerSettingUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.CLOUD_AUTH),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    """
    Update an existing slicer preset/setting.

    Updates the preset's name and/or settings on Bambu Cloud.
    """
    current_user = current_user or api_key_cloud_owner
    cloud = await build_authenticated_cloud(db, current_user)
    if cloud is None or not cloud.is_authenticated:
        if cloud is not None:
            await cloud.close()
        raise HTTPException(status_code=401, detail="Not authenticated")

    try:
        data = await cloud.update_setting(
            setting_id=setting_id,
            name=request.name,
            setting=request.setting,
        )
    except BambuCloudUpdateFailed as e:
        # The old preset was deleted and its copy not saved; it was created again
        # from what was read before, under yet another id, which the references
        # then follow (upstream #3930). The editor is told that id, or that there
        # is none, so its next Save does not name the deleted one.
        followed = await cloud_preset_refs.follow(db, setting_id, e.restored_setting_id)
        cloud_preset_refs.listings_changed()
        # Gone with no new id: the editor creates it again, and the create hands this token back
        # to prove the loss, so what names the old id follows the new preset.
        lost_token = (
            cloud_preset_refs.lost_token(cloud.credential_snapshot, e.preset_type, setting_id)
            if e.restored_setting_id is None and e.preset_type
            else None
        )
        raise HTTPException(
            status_code=502,
            detail={
                "error": "cloud_edit_refused",
                "message": str(e),
                "restored_setting_id": e.restored_setting_id,
                "lost_token": lost_token,
                "references_left_behind": followed.left_behind,
            },
        ) from e
    except BambuCloudError as e:
        raise _cloud_failure(e)
    finally:
        await cloud.close()
    # The edit is a new copy under a new id: what BamDude stored under the old id
    # follows it, then the cached lists are dropped (upstream #3930).
    followed = await cloud_preset_refs.follow(db, setting_id, cloud_setting_id(data), data.get("name"))
    cloud_preset_refs.listings_changed()
    return {**data, "references_left_behind": followed.left_behind}


@router.delete("/settings/{setting_id}", response_model=SlicerSettingDeleteResponse)
async def delete_setting(
    setting_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.CLOUD_AUTH),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    """
    Delete a slicer preset/setting.

    Removes the preset from Bambu Cloud. This cannot be undone.
    """
    current_user = current_user or api_key_cloud_owner
    cloud = await build_authenticated_cloud(db, current_user)
    if cloud is None or not cloud.is_authenticated:
        if cloud is not None:
            await cloud.close()
        raise HTTPException(status_code=401, detail="Not authenticated")

    try:
        result = await cloud.delete_setting(setting_id)
        cloud_preset_refs.listings_changed()
        return SlicerSettingDeleteResponse(
            success=result.get("success", True),
            message=result.get("message", "Setting deleted"),
        )
    except BambuCloudError as e:
        raise _cloud_failure(e)
    finally:
        await cloud.close()


# Path to field definition files
FIELDS_DATA_DIR = Path(__file__).parent.parent.parent / "data"

# Cache for field definitions (loaded once)
_fields_cache: dict[str, dict] = {}


def _load_fields(preset_type: str) -> dict:
    """Load field definitions from JSON file."""
    if preset_type in _fields_cache:
        return _fields_cache[preset_type]

    # Map API type names to file names
    file_map = {
        "filament": "filament_fields.json",
        "slicer_filament_types": "slicer_filament_types.json",
        "print": "process_fields.json",
        "process": "process_fields.json",
        "printer": "printer_fields.json",
    }

    filename = file_map.get(preset_type)
    if not filename:
        raise HTTPException(status_code=400, detail=f"Unknown preset type: {preset_type}")

    file_path = FIELDS_DATA_DIR / filename
    if not file_path.exists():
        raise HTTPException(status_code=404, detail=f"Field definitions not found for: {preset_type}")

    with open(file_path, encoding="utf-8") as f:
        data = json.load(f)

    _fields_cache[preset_type] = data
    return data


async def _preset_fields(db: AsyncSession, preset_type: str) -> dict:
    data = _load_fields(preset_type)
    if preset_type != "filament":
        return data

    from backend.app.api.routes.settings import get_setting

    preferred = await get_setting(db, "preferred_slicer") or "bambu_studio"
    catalog = _load_fields("slicer_filament_types").get(preferred)
    if catalog is None:
        return data
    options = [{"value": material, "label": material} for material in catalog["values"]]
    fields = [{**field, "options": options} if field["key"] == "filament_type" else field for field in data["fields"]]
    return {**data, "fields": fields}


@router.get("/builtin-filaments")
async def get_builtin_filaments(
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
):
    """
    Get official filament names as a fallback source.

    Served from the distilled system catalog (backend/app/data/
    filament_catalog/) — the hardcoded table it used to read is gone.
    """
    from backend.app.utils import filament_catalog as catalog

    return [
        {"filament_id": fam.filament_id, "name": fam.alias, "retired": fam.retired}
        for fam in catalog.search_families("", limit=1000, retired=True)
    ]


# Cache for filament_id → name mapping (resolved from cloud preset details)
_filament_id_name_cache: dict[tuple, tuple[float, dict[str, str]]] = {}
_filament_id_name_cache_time: float = 0


@router.get("/filament-id-map")
async def get_filament_id_map(
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.INVENTORY_READ),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    """
    Get filament_id → name mapping for user cloud presets.

    K-profiles store a filament_id (e.g., "P4d64437") which is different from
    the cloud preset setting_id (e.g., "PFUS9ac902733670a9"). This endpoint
    fetches details for all custom presets and returns the mapping.
    Cached for 5 minutes.
    """
    current_user = current_user or api_key_cloud_owner
    import time

    from backend.app.services.cloud_credentials import changed, current, snapshot

    if current_user is None:
        return {}
    captured = await snapshot(db, current_user, "bambu")
    namespace = captured.namespace
    cached = _filament_id_name_cache.get(namespace)
    if cached and time.time() - cached[0] < FILAMENT_CACHE_TTL:
        if not await current(db, captured):
            raise changed()
        return dict(cached[1])

    cloud = await build_authenticated_cloud(db, current_user)
    if cloud is None or not cloud.is_authenticated:
        if cloud is not None:
            await cloud.close()
        return {}

    try:
        data = await cloud.get_slicer_settings()
        custom_presets = data.get("filament", {}).get("private", [])

        result: dict[str, str] = {}
        for preset in custom_presets:
            setting_id = preset.get("setting_id", "")
            if not setting_id:
                continue
            try:
                detail = await cloud.get_setting_detail(setting_id)
                # A preset's own id sits on the envelope OR inside the preset
                # JSON under ``setting`` — BambuStudio writes it into a family
                # root's JSON only. Reading just the envelope left such a
                # custom filament out, and its K-profiles showed a raw P-id
                # (upstream 9434875f, #3003).
                setting = detail.get("setting")
                fid = detail.get("filament_id") or (setting.get("filament_id") if isinstance(setting, dict) else "")
                name = detail.get("name", "")
                if fid and name:
                    # Strip printer/nozzle suffix: "Devil Design PLA Basic @Bambu Lab H2D 0.4 nozzle" → "Devil Design PLA Basic"
                    clean_name = name.split(" @")[0].strip() if " @" in name else name
                    result[fid] = clean_name
            except Exception:
                pass

        if not await current(db, cloud.credential_snapshot):
            raise changed()
        # Bound account/generation namespaces; expiration is not authorization.
        if len(_filament_id_name_cache) >= 256:
            _filament_id_name_cache.pop(next(iter(_filament_id_name_cache)))
        _filament_id_name_cache[namespace] = (time.time(), dict(result))
        return result
    except HTTPException:
        raise
    except Exception:
        return {}
    finally:
        await cloud.close()


@router.get("/fields/{preset_type}")
async def get_preset_fields(
    preset_type: Literal["filament", "print", "process", "printer"],
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.CLOUD_AUTH),
):
    """
    Get field definitions for a preset type.

    Returns a list of field definitions including:
    - key: The setting key name
    - label: Human-readable label
    - type: Field type (text, number, boolean, select)
    - category: Grouping category
    - description: Field description
    - options: For select fields, available options
    - unit: Unit of measurement (if applicable)
    - min/max/step: For number fields, validation constraints
    """
    return await _preset_fields(db, preset_type)


@router.get("/fields")
async def get_all_preset_fields(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.CLOUD_AUTH),
):
    """
    Get all field definitions for all preset types.

    Returns field definitions organized by type.
    """
    return {
        "filament": await _preset_fields(db, "filament"),
        "process": _load_fields("process"),
        "printer": _load_fields("printer"),
    }
