"""
Kotushkin API routes — connect the installation to kotushkin.com and look up filament prices.

    GET  /kotushkin/status         connected or not, a pairing in flight, kinds used
    POST /kotushkin/device/start   ask Kotushkin for a code; the admin approves it on kotushkin.com
    POST /kotushkin/device/poll    one poll of the token endpoint (the frontend calls it every interval)
    POST /kotushkin/device/cancel  forget the pairing in flight
    POST /kotushkin/disconnect     forget the tokens and revoke them at Kotushkin
    GET  /kotushkin/search         catalogue search (no prices)
    GET  /kotushkin/items/{id}     one filament kind's prices in each shop

Connecting is an admin action for the whole installation; reading prices
needs ``inventory:read``, the status ``settings:read`` or ``inventory:read``. The service (``services/kotushkin.py``) owns the
stored tokens, the single-flight refresh and the kind limit; every write
there commits before network I/O, so no route holds a transaction across a
call to Kotushkin.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.auth import RequireAdmin, RequireAnyPermission, RequirePermission
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.models.user import User
from backend.app.schemas.kotushkin import (
    KotushkinItemResponse,
    KotushkinItemsUsage,
    KotushkinPairing,
    KotushkinPollResponse,
    KotushkinSearchResponse,
    KotushkinStatus,
)
from backend.app.services import kotushkin as kt

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/kotushkin", tags=["kotushkin"])


def _refusal(e: kt.KotushkinError) -> HTTPException:
    headers = {"Retry-After": str(e.retry_after)} if e.retry_after else None
    return HTTPException(e.status, {"error": e.code, "message": e.message}, headers=headers)


def _pairing(stored: kt.Stored) -> KotushkinPairing | None:
    started = stored.device_started_at
    if not stored.device_code or started is None or kt._now() - started > kt.DEVICE_CODE_TTL:
        return None
    return KotushkinPairing(
        user_code=stored.raw.get(kt.K_USER_CODE, ""),
        verification_uri=stored.raw.get(kt.K_VERIFY, ""),
        verification_uri_complete=stored.raw.get(kt.K_VERIFY_COMPLETE, ""),
        interval=stored.interval,
        expires_at=started + kt.DEVICE_CODE_TTL,
    )


def _status(stored: kt.Stored, *, show_code: bool) -> KotushkinStatus:
    pairing = None if stored.connected else _pairing(stored)
    return KotushkinStatus(
        connected=stored.connected,
        connected_at=stored.connected_at,
        pairing=pairing if show_code else None,
        pairing_in_progress=pairing is not None,
        items=KotushkinItemsUsage(**kt.items_usage(stored)),
    )


@router.get("/status", response_model=KotushkinStatus)
async def get_status(
    db: AsyncSession = Depends(get_db),
    user: User | None = RequireAnyPermission(Permission.SETTINGS_READ, Permission.INVENTORY_READ),
):
    """Presence only: the tokens are never returned. Inventory readers ask it to show the prices button."""
    stored = await kt.load(db)
    show_code = user is not None and user.has_permission(Permission.SETTINGS_UPDATE.value)
    return _status(stored, show_code=show_code)


@router.post("/device/start", response_model=KotushkinPairing, dependencies=[RequireAdmin()])
async def device_start(
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
):
    """Ask Kotushkin for a code. The device code stays here; the admin sees the user code and link."""
    from backend.app.api.routes.settings import get_setting

    stored = await kt.load(db)
    if stored.connected:
        raise HTTPException(
            409,
            {"error": "kotushkin_already_connected", "message": "Kotushkin is already connected. Disconnect first."},
        )
    # Shown on Kotushkin's approval card so the person can recognise this installation.
    instance_url = (await get_setting(db, "external_url") or "").strip() or str(request.base_url).rstrip("/")
    await db.rollback()
    try:
        data = await kt.request_device_code(instance_url or None, "BamDude")
    except kt.KotushkinError as e:
        raise _refusal(e) from None
    try:
        interval = max(1, int(data.get("interval") or 5))
    except (TypeError, ValueError):
        interval = 5
    try:
        await kt.write(
            db,
            {
                # A pair another base issued is forgotten, never revoked there or sent here.
                **dict.fromkeys(kt._CONNECTION_KEYS),
                kt.K_BASE: kt.api_base(),
                kt.K_DEVICE: str(data["device_code"]),
                kt.K_USER_CODE: str(data["user_code"]),
                kt.K_VERIFY: str(data.get("verification_uri") or ""),
                kt.K_VERIFY_COMPLETE: str(data.get("verification_uri_complete") or ""),
                kt.K_DEVICE_AT: kt._iso(kt._now()),
                kt.K_INTERVAL: str(interval),
            },
            expect=stored.generation,
        )
    except kt.StateChanged:
        raise HTTPException(
            409, {"error": "kotushkin_changed", "message": "The Kotushkin connection changed. Reload the page."}
        ) from None
    pairing = _pairing(await kt.load(db))
    await db.rollback()
    if pairing is None:
        raise HTTPException(
            409, {"error": "kotushkin_changed", "message": "The Kotushkin connection changed. Reload the page."}
        )
    return pairing


@router.post("/device/poll", response_model=KotushkinPollResponse, dependencies=[RequireAdmin()])
async def device_poll(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
):
    stored = await kt.load(db)
    await db.rollback()
    if stored.connected:
        return KotushkinPollResponse(status="complete", connected=True)
    if not stored.device_code:
        raise HTTPException(
            409, {"error": "kotushkin_no_pairing", "message": "No Kotushkin connection is in progress."}
        )
    if _pairing(stored) is None:
        await _forget_pairing(db, stored.generation)
        return KotushkinPollResponse(status="expired_token", connected=False)
    try:
        outcome, data = await kt.poll_device_code(stored.device_code)
    except kt.KotushkinError as e:
        raise _refusal(e) from None
    if outcome == "authorization_pending":
        return KotushkinPollResponse(status=outcome, connected=False, interval=stored.interval)
    if outcome == "slow_down":
        interval = stored.interval + 5
        try:
            await kt.write(db, {kt.K_INTERVAL: str(interval)}, expect=stored.generation)
        except kt.StateChanged:
            pass
        return KotushkinPollResponse(status=outcome, connected=False, interval=interval)
    if outcome == "complete" and data is not None:
        try:
            await kt.store_new_connection(db, data, expect=stored.generation)
        except kt.StateChanged:
            # Cancelled (or completed by another tab) while this poll was in flight.
            current = await kt.load(db)
            await db.rollback()
            if current.connected:
                return KotushkinPollResponse(status="complete", connected=True)
            await kt.revoke(str(data["refresh_token"]))
            return KotushkinPollResponse(status="expired_token", connected=False)
        logger.info("Kotushkin connected")
        return KotushkinPollResponse(status="complete", connected=True)
    await _forget_pairing(db, stored.generation)
    current = await kt.load(db)
    await db.rollback()
    if current.connected:
        return KotushkinPollResponse(status="complete", connected=True)
    return KotushkinPollResponse(status=outcome, connected=False)  # type: ignore[arg-type]


async def _forget_pairing(db: AsyncSession, generation: int) -> None:
    try:
        await kt.write(db, dict.fromkeys(kt._DEVICE_KEYS), expect=generation)
    except kt.StateChanged:
        pass


@router.post("/device/cancel", dependencies=[RequireAdmin()])
async def device_cancel(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
):
    await kt.write(db, dict.fromkeys(kt._DEVICE_KEYS))
    return {"success": True}


@router.post("/disconnect", dependencies=[RequireAdmin()])
async def disconnect(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
):
    """Forget the tokens first, then revoke the refresh token (which ends the link at Kotushkin)."""
    stored = await kt.take_connection(db)
    token = stored.refresh or stored.access
    if token:
        await kt.revoke(token)
    logger.info("Kotushkin disconnected")
    return {"success": True}


@router.get("/search", response_model=KotushkinSearchResponse)
async def search(
    q: str = Query("", max_length=120),
    materials: str = Query("", max_length=60),
    brands: str = Query("", max_length=60),
    colors: str = Query("", max_length=60),
    page: int = Query(0, ge=0, le=2),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
):
    """Find a filament in Kotushkin's catalogue. Free of the kind limit; no prices here."""
    try:
        return await kt.search(db, q.strip(), {"materials": materials, "brands": brands, "colors": colors}, page)
    except kt.KotushkinError as e:
        raise _refusal(e) from None


@router.get("/items/{item_id}", response_model=KotushkinItemResponse)
async def get_item(
    item_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
):
    """One filament kind's prices in each shop. Opens one of the 5 kinds a week."""
    if item_id <= 0 or item_id >= 10**18:
        raise HTTPException(404, "Filament not found")
    try:
        return await kt.item(db, item_id)
    except kt.KotushkinError as e:
        raise _refusal(e) from None
