"""3D Filament Profiles routes (upstream #2981).

    POST /threedfp/device/start   ask 3DFP for a device code, keep it, return the user_code
    POST /threedfp/device/poll    one poll of the token endpoint; stores the token once approved
    GET  /threedfp/status         connected or not, from what is stored (no 3DFP call)
    GET  /threedfp/account        the live plan, scopes and quota (3DFP's /me, free of quota)
    POST /threedfp/disconnect     forget the token, then revoke it at 3DFP
    GET  /threedfp/lookup?q=      a barcode, a 3DFP filament id or a 3DFP filament link
    GET  /threedfp/filaments/{id} one filament with its weights and store links

    GET/PUT /threedfp/spool-links/{inventory}/{spool_id}   the filament a spool is linked to

Each person connects their own account, on their own user row; an API key uses its
owner's (``resolve_api_key_cloud_owner``), and a key without an owner is refused 403
before anything is read. Every credential write goes through ``services/cloud_credentials``
(provider ``threedfp``): a snapshot first, the network after the commit, the write a
compare-and-swap on the snapshot's generation.

A token is used only with the base that issued it (``users.threedfp_token_base``); a
token of another base reads as not connected, and the status says to connect again.

A 401 is never returned for 3DFP's answers: the frontend signs a person out on a 401,
and 3DFP refusing its token says nothing about the BamDude session. A connection 3DFP
no longer accepts is 409 ``threedfp_disconnected``.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal, NoReturn

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes.cloud import resolve_api_key_cloud_owner
from backend.app.core.auth import RequirePermission
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.models.user import User
from backend.app.schemas.threedfp import (
    ThreeDfpAccountResponse,
    ThreeDfpDevicePollResponse,
    ThreeDfpDeviceStartResponse,
    ThreeDfpFilament,
    ThreeDfpLookupResponse,
    ThreeDfpQuota,
    ThreeDfpSpoolLinkBody,
    ThreeDfpStatusResponse,
    ThreeDfpStore,
)
from backend.app.services import threedfp_links
from backend.app.services.cloud_credentials import CredentialSnapshot, changed, current, snapshot, write
from backend.app.services.threedfp import DevicePoll, ThreeDfpClient, ThreeDfpError, api_base

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/threedfp", tags=["threedfp"])
# The spool links are inventory data, not account access: the inventory rights, no cloud right.
links_router = APIRouter(prefix="/threedfp", tags=["threedfp"])

# 3DFP's device codes last 600 s; a pending attempt older than this is dead.
DEVICE_CODE_TTL = timedelta(minutes=10)

PROVIDER = "threedfp"

_TOKEN_COLUMNS = ("threedfp_token", "threedfp_token_base", "threedfp_email")
_PENDING_COLUMNS = (
    "threedfp_pending_device_code",
    "threedfp_pending_interval",
    "threedfp_pending_at",
    "threedfp_pending_base",
)


def _refusal(status: int, code: str, message: str, headers: dict | None = None) -> HTTPException:
    return HTTPException(status_code=status, detail={"error": code, "message": message}, headers=headers)


def _not_connected() -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={
            "error": "threedfp_not_connected",
            "message": "3D Filament Profiles is not connected. Connect it in Settings.",
        },
    )


def _unreachable() -> HTTPException:
    return HTTPException(
        status_code=502,
        detail={"error": "threedfp_unreachable", "message": "3D Filament Profiles could not be reached."},
    )


@dataclass
class _Creds:
    captured: CredentialSnapshot
    token: str | None
    token_base: str | None
    email: str | None
    stale_base: bool
    pending_device_code: str | None
    pending_interval: int | None
    pending_at: datetime | None
    pending_base: str | None


def _owner(current_user: User | None, api_key_cloud_owner: User | None) -> User:
    user = current_user or api_key_cloud_owner
    if user is None:
        # An API key with the cloud scope but no owner: there is no account to use. Not the
        # snapshot's 401, which the frontend would read as "signed out".
        raise _refusal(
            403,
            "cloud_owner_required",
            "This API key has no owner whose 3D Filament Profiles account could be used.",
        )
    return user


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


async def _load(db: AsyncSession, user: User) -> _Creds:
    """The caller's stored connection, as of a fresh credential snapshot."""
    captured = await snapshot(db, user, PROVIDER)
    row = await db.get(User, captured.user_id, populate_existing=True)
    base = api_base()
    token = row.threedfp_token if row else None
    token_base = row.threedfp_token_base if row else None
    own_base = bool(token) and token_base == base
    pending_base = row.threedfp_pending_base if row else None
    own_pending = bool(row and row.threedfp_pending_device_code) and pending_base == base
    return _Creds(
        captured=captured,
        token=token if own_base else None,
        token_base=token_base if own_base else None,
        email=row.threedfp_email if row and own_base else None,
        stale_base=bool(token) and not own_base,
        pending_device_code=row.threedfp_pending_device_code if own_pending else None,
        pending_interval=row.threedfp_pending_interval if own_pending else None,
        pending_at=_as_utc(row.threedfp_pending_at) if own_pending else None,
        pending_base=pending_base if own_pending else None,
    )


def _cleared(*columns: str) -> dict:
    return dict.fromkeys(columns)


async def _forget_dead_token(db: AsyncSession, captured: CredentialSnapshot) -> None:
    """3DFP itself said the token is gone: forget it, unless the credential changed meanwhile."""
    try:
        await write(db, captured, _cleared(*_TOKEN_COLUMNS))
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        await db.rollback()


async def _fail(e: ThreeDfpError, db: AsyncSession, captured: CredentialSnapshot) -> NoReturn:
    """Turn a 3DFP error into the answer for the browser (never a 401)."""
    if e.token_is_dead:
        await _forget_dead_token(db, captured)
        raise _refusal(
            409,
            "threedfp_disconnected",
            "3D Filament Profiles no longer accepts this connection. Connect again in Settings.",
        ) from e
    if e.status == 402:
        raise _refusal(402, "threedfp_plan", "Your 3D Filament Profiles plan does not include this.") from e
    if e.status == 429:
        headers = {"Retry-After": e.retry_after} if e.retry_after else None
        raise _refusal(429, "threedfp_rate_limited", "3D Filament Profiles request limit reached.", headers) from e
    if e.status == 404:
        raise _refusal(404, "threedfp_not_found", "Not found on 3D Filament Profiles.") from e
    logger.warning("3D Filament Profiles call failed: %s", e)
    raise _unreachable() from e


async def _connected(db: AsyncSession, user: User) -> _Creds:
    creds = await _load(db, user)
    if not creds.token:
        raise _not_connected()
    # The snapshot is taken; the network comes after the read transaction ends.
    await db.commit()
    return creds


_HEX = re.compile(r"^#?([0-9A-Fa-f]{6})$")
_TEXT_FIELDS = ("brand_name", "material", "material_type", "color", "bambu_filament_id")
_NUMBER_FIELDS = ("nominal_weight", "spool_weight", "temp_min", "temp_max")


def _text(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _filament(record: dict) -> ThreeDfpFilament:
    """Keep the fields the spool form uses, dropping a colour or store link that isn't
    what it claims to be: the store url ends up in an href."""
    rgb = record.get("rgb")
    match = _HEX.match(rgb) if isinstance(rgb, str) else None
    stores = []
    for store in record.get("stores") or []:
        if isinstance(store, dict) and isinstance(store.get("url"), str) and store["url"].startswith("https://"):
            try:
                stores.append(ThreeDfpStore.model_validate(store))
            except ValueError:
                continue
    page = record.get("url")
    fields: dict[str, object] = {key: _text(record.get(key)) for key in _TEXT_FIELDS}
    fields.update({key: _number(record.get(key)) for key in _NUMBER_FIELDS})
    return ThreeDfpFilament.model_validate(
        {
            **fields,
            "id": record["id"],
            "discontinued": record.get("discontinued") is True,
            "rgb": f"#{match.group(1).upper()}" if match else None,
            "url": page if isinstance(page, str) and page.startswith("https://") else None,
            "stores": stores,
        }
    )


_DETAILS_URL = re.compile(r"/filament/details/(\d+)")


def parse_lookup(query: str) -> tuple[Literal["gtin", "id"], str] | None:
    """A barcode (8 to 14 digits), a 3DFP filament id, or a link to a filament's page."""
    query = query.strip()
    link = _DETAILS_URL.search(query)
    if link:
        return "id", link.group(1)
    digits = re.sub(r"[\s-]", "", query)
    if not digits.isdigit():
        return None
    if 8 <= len(digits) <= 14:
        return "gtin", digits
    if len(digits) < 8 and int(digits) > 0:
        return "id", str(int(digits))
    return None


# --- Connecting ------------------------------------------------------------


@router.post("/device/start", response_model=ThreeDfpDeviceStartResponse)
async def device_start(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.THREEDFP_AUTH),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    user = _owner(current_user, api_key_cloud_owner)
    captured = await snapshot(db, user, PROVIDER)
    await db.commit()
    base = api_base()
    # 3DFP shows the name when the person approves and in their connected apps.
    host = request.url.hostname
    device_name = f"BamDude on {host}" if host else "BamDude"
    async with ThreeDfpClient(base=base) as client:
        try:
            data = await client.request_device_code(device_name)
        except ThreeDfpError as e:
            logger.warning("3D Filament Profiles device code failed: %s", e)
            if e.client_rejected:
                raise _refusal(
                    502, "threedfp_client_rejected", "3D Filament Profiles did not accept the BamDude client."
                ) from e
            raise _unreachable() from e
    interval = int(data.get("interval") or 5)
    await write(
        db,
        captured,
        {
            "threedfp_pending_device_code": str(data["device_code"]),
            "threedfp_pending_interval": interval,
            "threedfp_pending_at": datetime.now(timezone.utc).replace(tzinfo=None),
            "threedfp_pending_base": base,
        },
    )
    return ThreeDfpDeviceStartResponse(
        user_code=str(data["user_code"]),
        verification_uri=str(data.get("verification_uri") or ""),
        verification_uri_complete=str(data.get("verification_uri_complete") or data.get("verification_uri") or ""),
        interval=interval,
        expires_in=int(data.get("expires_in") or DEVICE_CODE_TTL.total_seconds()),
    )


@router.post("/device/poll", response_model=ThreeDfpDevicePollResponse)
async def device_poll(
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.THREEDFP_AUTH),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    user = _owner(current_user, api_key_cloud_owner)
    creds = await _load(db, user)
    if not creds.pending_device_code or not creds.pending_at:
        raise HTTPException(status_code=400, detail="No connection is being set up. Click Connect first.")
    if datetime.now(timezone.utc) - creds.pending_at > DEVICE_CODE_TTL:
        await write(db, creds.captured, _cleared(*_PENDING_COLUMNS))
        return ThreeDfpDevicePollResponse(status=DevicePoll.EXPIRED)
    await db.commit()

    async with ThreeDfpClient(base=creds.pending_base) as client:
        try:
            status = await client.poll_token(creds.pending_device_code)
        except ThreeDfpError as e:
            logger.warning("3D Filament Profiles token poll failed: %s", e)
            raise _unreachable() from e
        if status in DevicePoll.ONGOING:
            return ThreeDfpDevicePollResponse.model_validate({"status": status})
        if status in DevicePoll.TERMINAL:
            await write(db, creds.captured, _cleared(*_PENDING_COLUMNS))
            return ThreeDfpDevicePollResponse.model_validate({"status": status})

        email = None
        try:
            account = (await client.me()).get("account")
            if isinstance(account, dict) and isinstance(account.get("email"), str):
                email = account["email"]
        except ThreeDfpError as e:
            # The token is what matters; the email only labels the card.
            logger.info("3D Filament Profiles /me failed right after connecting: %s", e)

        try:
            await write(
                db,
                creds.captured,
                {
                    "threedfp_token": client.token,
                    "threedfp_token_base": creds.pending_base,
                    "threedfp_email": email,
                    **_cleared(*_PENDING_COLUMNS),
                },
            )
        except HTTPException:
            # The connection changed while this poll ran (another tab, a disconnect): the token
            # just issued belongs to nobody now, so it is revoked rather than left valid.
            await db.rollback()
            await client.revoke()
            raise
    return ThreeDfpDevicePollResponse(status=DevicePoll.COMPLETE, connected=True)


@router.get("/status", response_model=ThreeDfpStatusResponse)
async def get_status(
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.THREEDFP_AUTH),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    """What is stored, without asking 3DFP; never the token."""
    creds = await _load(db, _owner(current_user, api_key_cloud_owner))
    return ThreeDfpStatusResponse(connected=bool(creds.token), email=creds.email, reconnect=creds.stale_base)


@router.get("/account", response_model=ThreeDfpAccountResponse)
async def get_account(
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.THREEDFP_AUTH),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    creds = await _connected(db, _owner(current_user, api_key_cloud_owner))
    async with ThreeDfpClient(creds.token, base=creds.token_base) as client:
        try:
            me = await client.me()
        except ThreeDfpError as e:
            await _fail(e, db, creds.captured)
    # The account shown is the one this snapshot's token belongs to, or nothing.
    if not await current(db, creds.captured):
        raise changed()
    raw_account = me.get("account")
    account: dict = raw_account if isinstance(raw_account, dict) else {}
    email = account.get("email") if isinstance(account.get("email"), str) else None
    if email and email != creds.email:
        await write(db, creds.captured, {"threedfp_email": email})
    quota = me.get("quota") if isinstance(me.get("quota"), dict) else None
    upgrade = me.get("upgrade_url")
    scopes = me.get("active_scopes")
    return ThreeDfpAccountResponse(
        email=email,
        plan=me.get("plan") if isinstance(me.get("plan"), str) else None,
        active_scopes=[s for s in scopes if isinstance(s, str)] if isinstance(scopes, list) else [],
        quota=ThreeDfpQuota.model_validate(quota) if quota else None,
        upgrade_url=upgrade if isinstance(upgrade, str) and upgrade.startswith("https://") else None,
    )


@router.post("/disconnect")
async def disconnect(
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.THREEDFP_AUTH),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    """Forget the connection first, then revoke the token at the base that issued it."""
    creds = await _load(db, _owner(current_user, api_key_cloud_owner))
    row = await db.get(User, creds.captured.user_id)
    token, token_base = (row.threedfp_token, row.threedfp_token_base) if row else (None, None)
    await write(db, creds.captured, _cleared(*_TOKEN_COLUMNS, *_PENDING_COLUMNS))
    if token and token_base:
        async with ThreeDfpClient(token, base=token_base) as client:
            await client.revoke()
    return {"success": True}


# --- Lookup ----------------------------------------------------------------


@router.get("/lookup", response_model=ThreeDfpLookupResponse)
async def lookup(
    q: str = Query(..., min_length=1, max_length=200),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.THREEDFP_AUTH),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    """Filaments for a barcode, or the one filament for an id or a link.

    A barcode answers summaries (no weights or stores); the form fetches the chosen one
    with ``/filaments/{id}``.
    """
    parsed = parse_lookup(q)
    if parsed is None:
        raise HTTPException(
            status_code=400, detail="Enter a barcode, a 3D Filament Profiles filament id or a link to one."
        )
    kind, value = parsed
    creds = await _connected(db, _owner(current_user, api_key_cloud_owner))
    async with ThreeDfpClient(creds.token, base=creds.token_base) as client:
        try:
            if kind == "gtin":
                records = await client.lookup_gtin(value)
            else:
                records = [await client.get_filament(int(value))]
        except ThreeDfpError as e:
            if e.status == 404:
                return ThreeDfpLookupResponse(results=[])
            await _fail(e, db, creds.captured)
    return ThreeDfpLookupResponse(results=[_filament(r) for r in records if isinstance(r.get("id"), int)])


@router.get("/filaments/{filament_id}", response_model=ThreeDfpFilament)
async def get_filament(
    filament_id: int = Path(..., gt=0),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.THREEDFP_AUTH),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    creds = await _connected(db, _owner(current_user, api_key_cloud_owner))
    async with ThreeDfpClient(creds.token, base=creds.token_base) as client:
        try:
            record = await client.get_filament(filament_id)
        except ThreeDfpError as e:
            await _fail(e, db, creds.captured)
    return _filament(record)


# --- Spool links -----------------------------------------------------------


@links_router.get("/spool-links/{inventory}/{spool_id}", response_model=ThreeDfpSpoolLinkBody)
async def get_spool_link(
    inventory: threedfp_links.Inventory,
    spool_id: int = Path(..., gt=0),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
):
    return ThreeDfpSpoolLinkBody(filament_id=await threedfp_links.read(db, inventory, spool_id))


@links_router.put("/spool-links/{inventory}/{spool_id}", response_model=ThreeDfpSpoolLinkBody)
async def put_spool_link(
    inventory: threedfp_links.Inventory,
    body: ThreeDfpSpoolLinkBody,
    spool_id: int = Path(..., gt=0),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Link a spool to a 3DFP filament, or unlink it with ``null``."""
    return ThreeDfpSpoolLinkBody(filament_id=await threedfp_links.write(db, inventory, spool_id, body.filament_id))
