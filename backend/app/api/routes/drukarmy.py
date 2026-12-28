"""DrukArmy routes: a person's own account connection, and the print requests it shows.

    GET  /drukarmy/status         what is stored, without asking DrukArmy
    POST /drukarmy/device/start   ask for a code (or return the one being approved)
    POST /drukarmy/device/poll    where the pairing stands; the server keeps DrukArmy's pace
    POST /drukarmy/device/cancel  drop the pairing
    GET  /drukarmy/account        ask DrukArmy who this is
    POST /drukarmy/disconnect     forget the connection, then close it at DrukArmy
    GET  /drukarmy/settings       where this person's files go
    PUT  /drukarmy/settings
    GET  /drukarmy/requests           search the requests open to this person
    GET  /drukarmy/requests/filters   what a section can be narrowed by, and how many it holds
    GET  /drukarmy/requests/{id}      one request
    GET  /drukarmy/pictures/{key}     a picture of theirs, for an ``<img>``

Each person reads and changes their own row only. API keys do not hold ``drukarmy:auth``.
The rules are ``services/drukarmy_connection``'s, ``services/drukarmy_requests``'s and
``services/drukarmy_folders``'s.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.auth import RequirePermission, require_media_permission
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.models.user import User
from backend.app.schemas.drukarmy import (
    DrukArmyDisconnectResponse,
    DrukArmyFolderChoice,
    DrukArmyFolderSetting,
    DrukArmyPairing,
    DrukArmyPollResponse,
    DrukArmyRequestDetail,
    DrukArmyRequestFilters,
    DrukArmyRequestPage,
    DrukArmySearch,
    DrukArmySection,
    DrukArmyStatus,
)
from backend.app.services import drukarmy_connection, drukarmy_folders, drukarmy_requests
from backend.app.services.drukarmy_connection import Connection
from backend.app.services.library_folder_access import FolderActor, request_actor

router = APIRouter(prefix="/drukarmy", tags=["drukarmy"])


async def _person(current_user: User | None = RequirePermission(Permission.DRUKARMY_AUTH)) -> User:
    if current_user is None:  # pragma: no cover - the right is denied to every key
        raise HTTPException(status_code=403, detail="A PrintArmy account belongs to a person.")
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


async def _actor(request: Request, db: AsyncSession = Depends(get_db), user: User = Depends(_person)) -> FolderActor:
    return await request_actor(request, db, user)


@router.get("/settings", response_model=DrukArmyFolderSetting)
async def get_folder_setting(db: AsyncSession = Depends(get_db), actor: FolderActor = Depends(_actor)):
    return await drukarmy_folders.setting(db, actor)


@router.put("/settings", response_model=DrukArmyFolderSetting)
async def put_folder_setting(
    choice: DrukArmyFolderChoice, db: AsyncSession = Depends(get_db), actor: FolderActor = Depends(_actor)
):
    """Files taken from now on go there; what is somewhere already stays."""
    await drukarmy_folders.choose(db, actor, choice.kind, choice.folder_id)
    await db.commit()
    return await drukarmy_folders.setting(db, actor)


# --- Print requests ------------------------------------------------------------


@router.get("/requests", response_model=DrukArmyRequestPage)
async def list_requests(
    wanted: Annotated[DrukArmySearch, Query()], db: AsyncSession = Depends(get_db), user: User = Depends(_person)
):
    """The requests DrukArmy offers this person, a page at a time."""
    return await drukarmy_requests.search(db, user, wanted)


@router.get("/requests/filters", response_model=DrukArmyRequestFilters)
async def request_filters(
    section: DrukArmySection = DrukArmySection.ENGINEERING,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(_person),
):
    return await drukarmy_requests.filters(db, user, section)


@router.get("/requests/{request_id}", response_model=DrukArmyRequestDetail)
async def get_request(
    request_id: Annotated[int, Path(ge=1, le=2**63 - 1)],
    db: AsyncSession = Depends(get_db),
    user: User = Depends(_person),
):
    return await drukarmy_requests.one(db, user, request_id)


@router.get("/pictures/{key}")
async def get_picture(
    key: Annotated[str, Path(pattern=r"^[0-9a-f]{64}$")],
    _user: User | None = Depends(require_media_permission(Permission.DRUKARMY_AUTH)),
):
    """A request's picture by the key an answer gave: no address from the client is ever fetched.

    What a key names never changes, so the browser keeps it.
    """
    data, mime = await drukarmy_requests.picture(key)
    return Response(
        content=data,
        media_type=mime,
        headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"},
    )
