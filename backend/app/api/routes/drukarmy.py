"""DrukArmy routes: a person's own account connection.

    GET  /drukarmy/status         what is stored, without asking DrukArmy
    POST /drukarmy/device/start   ask for a code (or return the one being approved)
    POST /drukarmy/device/poll    where the pairing stands; the server keeps DrukArmy's pace
    POST /drukarmy/device/cancel  drop the pairing
    GET  /drukarmy/account        ask DrukArmy who this is
    POST /drukarmy/disconnect     forget the connection, then close it at DrukArmy

Each person reads and changes their own row only. API keys do not hold ``drukarmy:auth``.
The rules are ``services/drukarmy_connection``'s.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.auth import RequirePermission
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.models.user import User
from backend.app.schemas.drukarmy import (
    DrukArmyDisconnectResponse,
    DrukArmyPairing,
    DrukArmyPollResponse,
    DrukArmyStatus,
)
from backend.app.services import drukarmy_connection
from backend.app.services.drukarmy_connection import Connection

router = APIRouter(prefix="/drukarmy", tags=["drukarmy"])


async def _person(current_user: User | None = RequirePermission(Permission.DRUKARMY_AUTH)) -> User:
    if current_user is None:  # pragma: no cover - the right is denied to every key
        raise HTTPException(status_code=403, detail="A DrukArmy account belongs to a person.")
    return current_user


def _status(conn: Connection) -> DrukArmyStatus:
    pairing = None
    if conn.pairing and not conn.connected and conn.user_code and conn.uri:
        pairing = DrukArmyPairing(user_code=conn.user_code, verification_uri=conn.uri, expires_in=conn.pairing_seconds)
    return DrukArmyStatus(
        connected=conn.connected,
        ended=conn.ended,
        name=conn.name,
        code=conn.code,
        connected_at=conn.connected_at,
        valid_until=conn.valid_until,
        pairing=pairing,
        pairing_expired=conn.pairing_expired,
    )


@router.get("/status", response_model=DrukArmyStatus)
async def get_status(db: AsyncSession = Depends(get_db), user: User = Depends(_person)):
    """What is stored, without asking DrukArmy."""
    return _status(await drukarmy_connection.load(db, user))


@router.post("/device/start", response_model=DrukArmyStatus)
async def device_start(db: AsyncSession = Depends(get_db), user: User = Depends(_person)):
    """Start connecting; the answer carries the code to approve."""
    return _status(await drukarmy_connection.start(db, user))


@router.post("/device/poll", response_model=DrukArmyPollResponse)
async def device_poll(db: AsyncSession = Depends(get_db), user: User = Depends(_person)):
    """Where the pairing stands. Ask as often as you like: DrukArmy is asked at its own pace."""
    return DrukArmyPollResponse.model_validate({"status": str(await drukarmy_connection.poll(db, user))})


@router.post("/device/cancel", response_model=DrukArmyStatus)
async def device_cancel(db: AsyncSession = Depends(get_db), user: User = Depends(_person)):
    await drukarmy_connection.cancel(db, user)
    return _status(await drukarmy_connection.load(db, user))


@router.get("/account", response_model=DrukArmyStatus)
async def get_account(db: AsyncSession = Depends(get_db), user: User = Depends(_person)):
    """Ask DrukArmy whose account this is, refreshing the connection when it is due."""
    return _status(await drukarmy_connection.account(db, user))


@router.post("/disconnect", response_model=DrukArmyDisconnectResponse)
async def disconnect(db: AsyncSession = Depends(get_db), user: User = Depends(_person)):
    """Forget the connection here, then close it at DrukArmy."""
    return DrukArmyDisconnectResponse(revoked=await drukarmy_connection.disconnect(db, user))
