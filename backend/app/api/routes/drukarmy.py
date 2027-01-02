"""DrukArmy routes: a person's own account connection, and the print requests it shows.

    GET  /drukarmy/status         what is stored, without asking DrukArmy
    POST /drukarmy/device/start   ask for a code (or return the one being approved)
    POST /drukarmy/device/poll    where the pairing stands; the server keeps DrukArmy's pace
    POST /drukarmy/device/cancel  drop the pairing
    GET  /drukarmy/account        ask DrukArmy who this is
    POST /drukarmy/disconnect     forget the connection, then close it at DrukArmy
    POST /drukarmy/sync/resume    let BamDude ask DrukArmy by itself again after a restore
    GET  /drukarmy/settings       where this person's files go
    PUT  /drukarmy/settings
    GET  /drukarmy/requests           search the requests open to this person
    GET  /drukarmy/requests/filters   what a section can be narrowed by, and how many it holds
    GET  /drukarmy/requests/{id}      one request
    GET  /drukarmy/product            the product here a take of a code goes into
    POST /drukarmy/requests/{id}/take  take it, and make its order
    GET  /drukarmy/takes              what this person took and has no order for
    POST /drukarmy/takes/{id}/order   make the order of one
    GET  /drukarmy/orders/{id}        what an order knows of its request; null for an ordinary one
    GET  /drukarmy/orders/{id}/request  that request as DrukArmy shows it now, asked with the reader's connection
    POST /drukarmy/orders/{id}/quantity  make both sides the order's quantity, or DrukArmy's
    POST /drukarmy/orders/{id}/prolong   tell DrukArmy the take is in work
    POST /drukarmy/orders/{id}/close     close the take of a completed order with less shipped than taken
    POST /drukarmy/orders/{id}/restore   bring its cancelled take back
    POST /drukarmy/orders/{id}/files  load what is missing of its files
    POST /drukarmy/orders/{id}/file-changes/read     how DrukArmy's list differs from the order now
    POST /drukarmy/orders/{id}/file-changes/preview  what some of these changes would make of it
    POST /drukarmy/orders/{id}/file-changes          make them
    GET  /drukarmy/orders/{id}/recipient  who its parcel goes to, asked of DrukArmy and kept nowhere
    POST /drukarmy/orders/{id}/reports  report a dispatch note of it that has no report
    POST /drukarmy/reports/{id}/retry   send a report that did not go once more
    POST /drukarmy/reports/{id}/change  send it with what is said now
    POST /drukarmy/reports/{id}/drop    leave its dispatch note without a report
    POST /drukarmy/reports/{id}/answer  is the report made on the site this one
    POST /drukarmy/reports/{id}/note    which dispatch note a report made on the site is of
    GET  /drukarmy/orders/{id}/sample   what the window of a test print opens with, once the take is read
    GET  /drukarmy/orders/{id}/sample-kit  the plates of one kit, and how long it prints
    POST /drukarmy/orders/{id}/samples  send a test print to the curator
    POST /drukarmy/samples/{id}/retry   send one that did not go once more
    POST /drukarmy/samples/{id}/change  send it with what is said now
    POST /drukarmy/samples/{id}/drop    send no more of it
    GET  /drukarmy/orders/{id}/photos  the photos of what was printed for it
    POST /drukarmy/orders/{id}/photos  add one
    POST /drukarmy/orders/{id}/videos  add a video of its test print (the body is the file)
    GET  /drukarmy/photos/{id}        a photo, for an ``<img>``; ``?small=true`` – its small copy
    DELETE /drukarmy/photos/{id}      one no report is waiting for
    GET  /drukarmy/pictures/{key}     a picture of theirs, for an ``<img>``

Each person reads and changes their own row only. API keys do not hold ``drukarmy:auth``.
The rules are ``services/drukarmy_connection``'s, ``services/drukarmy_requests``'s,
``services/drukarmy_folders``'s, ``services/drukarmy_takes``'s, ``services/drukarmy_changes``'s,
``services/drukarmy_reports``'s, ``services/drukarmy_samples``'s and ``services/drukarmy_photos``'s.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, HTTPException, Path, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes._workshop_rights import GATES
from backend.app.api.routes.library import file_name_visible
from backend.app.api.routes.library_thumbnail_jobs import request_authority
from backend.app.api.routes.projects import plan_row_out
from backend.app.core.auth import (
    RequestCredentials,
    RequirePermission,
    library_name_scope,
    request_credentials,
    require_media_permission,
)
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.core.printer_scope import request_printer_scope
from backend.app.i18n.api_errors import refusal_language, translate_sentence
from backend.app.models.library import LibraryFile
from backend.app.models.user import User
from backend.app.schemas.drukarmy import (
    DrukArmyBringBack,
    DrukArmyClose,
    DrukArmyDecision,
    DrukArmyDisconnectResponse,
    DrukArmyFileChanges,
    DrukArmyFileChoice,
    DrukArmyFileResult,
    DrukArmyFolderChoice,
    DrukArmyFolderSetting,
    DrukArmyKnownProduct,
    DrukArmyLinkIn,
    DrukArmyOrder,
    DrukArmyOrderIn,
    DrukArmyPairing,
    DrukArmyPhotoOut,
    DrukArmyPollResponse,
    DrukArmyRecipient,
    DrukArmyRequestDetail,
    DrukArmyRequestFilters,
    DrukArmyRequestPage,
    DrukArmySearch,
    DrukArmySection,
    DrukArmyStatus,
    DrukArmyTakeIn,
    DrukArmyTakeOut,
    DrukArmyUnorderedTake,
)
from backend.app.schemas.drukarmy_report import (
    DrukArmyNoteOfSite,
    DrukArmyNoteReport,
    DrukArmyReportAnswer,
    DrukArmyReportChange,
    DrukArmyReportRef,
    ParcelDocumentOut,
    SaveParcelSticker,
)
from backend.app.schemas.drukarmy_sample import (
    DrukArmySampleIn,
    DrukArmySampleKit,
    DrukArmySampleRef,
    DrukArmySampleWindow,
)
from backend.app.services import (
    drukarmy_catalog,
    drukarmy_changes,
    drukarmy_connection,
    drukarmy_folders,
    drukarmy_kit,
    drukarmy_parcels,
    drukarmy_photos,
    drukarmy_recipient,
    drukarmy_reports,
    drukarmy_requests,
    drukarmy_samples,
    drukarmy_sticker,
    drukarmy_sync,
    drukarmy_takes,
    drukarmy_videos,
    parcel_documents,
    part_images,
)
from backend.app.services.drukarmy_connection import Connection
from backend.app.services.library_folder_access import FolderActor, request_actor

router = APIRouter(prefix="/drukarmy", tags=["drukarmy"])

# A number of theirs.
Number = Annotated[int, Path(ge=1, le=2**63 - 1)]


def _a_person(user: User | None) -> User:
    if user is None:
        raise HTTPException(status_code=403, detail="A PrintArmy account belongs to a person.")
    return user


async def _person(current_user: User | None = RequirePermission(Permission.DRUKARMY_AUTH)) -> User:
    return _a_person(current_user)


async def _status(db: AsyncSession, conn: Connection) -> DrukArmyStatus:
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
        sync_held=await drukarmy_sync.held(db),
    )


@router.get("/status", response_model=DrukArmyStatus)
async def get_status(db: AsyncSession = Depends(get_db), user: User = Depends(_person)):
    """What is stored, without asking DrukArmy."""
    return await _status(db, await drukarmy_connection.load(db, user))


@router.post("/device/start", response_model=DrukArmyStatus)
async def device_start(db: AsyncSession = Depends(get_db), user: User = Depends(_person)):
    """Start connecting; the answer carries the code to approve."""
    return await _status(db, await drukarmy_connection.start(db, user))


@router.post("/device/poll", response_model=DrukArmyPollResponse)
async def device_poll(db: AsyncSession = Depends(get_db), user: User = Depends(_person)):
    """Where the pairing stands. Ask as often as you like: DrukArmy is asked at its own pace."""
    return DrukArmyPollResponse.model_validate({"status": str(await drukarmy_connection.poll(db, user))})


@router.post("/device/cancel", response_model=DrukArmyStatus)
async def device_cancel(db: AsyncSession = Depends(get_db), user: User = Depends(_person)):
    await drukarmy_connection.cancel(db, user)
    return await _status(db, await drukarmy_connection.load(db, user))


@router.get("/account", response_model=DrukArmyStatus)
async def get_account(db: AsyncSession = Depends(get_db), user: User = Depends(_person)):
    """Ask DrukArmy whose account this is, refreshing the connection when it is due. The card asks whenever
    it is opened, so a farm held after a restore answers with what is stored."""
    if await drukarmy_sync.held(db):
        return await _status(db, await drukarmy_connection.load(db, user))
    return await _status(db, await drukarmy_connection.account(db, user))


@router.post("/disconnect", response_model=DrukArmyDisconnectResponse)
async def disconnect(db: AsyncSession = Depends(get_db), user: User = Depends(_person)):
    """Forget the connection here, then close it at DrukArmy."""
    return DrukArmyDisconnectResponse(revoked=await drukarmy_connection.disconnect(db, user))


@router.post("/sync/resume", status_code=204)
async def resume_sync(
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
):
    """After a restore: this is the farm that goes on, and BamDude may ask DrukArmy by itself again."""
    _a_person(current_user)
    await drukarmy_sync.resume(db)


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
    request_id: Number,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(_person),
):
    return await drukarmy_requests.one(db, user, request_id)


# --- Taking one -----------------------------------------------------------------


async def _taker(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(
        Permission.DRUKARMY_AUTH,
        Permission.ORDERS_CREATE,
        Permission.PRODUCTS_CREATE,
        Permission.PRODUCTS_UPDATE,
        Permission.LIBRARY_UPLOAD,
    ),
) -> FolderActor:
    """Who takes a request makes an order, a product and its files."""
    return await request_actor(request, db, _a_person(current_user))


async def _authority(request: Request, actor: FolderActor = Depends(_taker)) -> Any:
    """Whose word the files are loaded on once the request is answered."""
    return await request_authority(request, actor.user)


async def _from_stock(creds: RequestCredentials = Depends(request_credentials)) -> bool:
    """Ready units go into the order only by who may move the stock."""
    return await creds.allows(GATES[Permission.STOCK_MOVE])


@router.get("/product", response_model=DrukArmyKnownProduct | None)
async def known_product(
    code: str = Query(max_length=64), db: AsyncSession = Depends(get_db), _: FolderActor = Depends(_taker)
):
    """The product a take of PrintArmy's ``code`` would go into; None – it makes a new one."""
    found = await drukarmy_catalog.known_product(db, code)
    return found and DrukArmyKnownProduct(id=found.id, name=found.name, linked=found.linked)


@router.post("/requests/{request_id}/take", response_model=DrukArmyTakeOut)
async def take_request(
    request_id: Number,
    wanted: DrukArmyTakeIn,
    db: AsyncSession = Depends(get_db),
    actor: FolderActor = Depends(_taker),
    authority: Any = Depends(_authority),
    from_stock: bool = Depends(_from_stock),
):
    """Take so many at DrukArmy and make the order. Sent once: a second press meanwhile is refused, and
    a person who has open takes of the request is told of them first."""
    out = await drukarmy_takes.take(
        db,
        actor,
        request_id,
        wanted.quantity,
        wanted,
        known=wanted.known,
        authority=authority,
        from_stock=from_stock,
    )
    if out.reason:
        out.reason = translate_sentence(out.reason, refusal_language())
    return out


@router.get("/takes", response_model=list[DrukArmyUnorderedTake])
async def list_unordered(db: AsyncSession = Depends(get_db), user: User = Depends(_person)):
    """What this person took – here or on DrukArmy's site – and has no order for, with the parcels of such takes
    that are not reported yet."""
    return await drukarmy_parcels.strip(db, user)


async def _linker(
    current_user: User | None = RequirePermission(
        Permission.DRUKARMY_AUTH, Permission.ORDERS_READ, Permission.ORDERS_UPDATE
    ),
) -> User:
    return _a_person(current_user)


@router.get("/takes/link-options")
async def link_options(db: AsyncSession = Depends(get_db), user: User = Depends(_linker)):
    return await drukarmy_takes.link_options(db)


@router.post("/takes/{take_id}/link", response_model=DrukArmyTakeOut)
async def link_take(
    take_id: Number, body: DrukArmyLinkIn, db: AsyncSession = Depends(get_db), user: User = Depends(_linker)
):
    await drukarmy_takes.link_existing(db, user, take_id, body)
    return DrukArmyTakeOut(state="ordered", take_id=take_id, project_id=body.project_id)


@router.post("/takes/{take_id}/order", response_model=DrukArmyTakeOut)
async def order_take(
    take_id: Number,
    wish: DrukArmyOrderIn,
    db: AsyncSession = Depends(get_db),
    actor: FolderActor = Depends(_taker),
    authority: Any = Depends(_authority),
    from_stock: bool = Depends(_from_stock),
):
    """Make the order of a take, for what is left to ship of it. Nothing is sent to DrukArmy."""
    project_id = await drukarmy_takes.order(db, actor, take_id, wish, authority=authority, from_stock=from_stock)
    return DrukArmyTakeOut(state="ordered", take_id=take_id, project_id=project_id)


@router.post("/takes/{take_id}/refuse", status_code=204)
async def refuse_take(take_id: Number, db: AsyncSession = Depends(get_db), user: User = Depends(_person)):
    """Give back at DrukArmy what is not shipped of a take, with an order here or without. The order stays."""
    await drukarmy_takes.refuse(db, user, take_id)


# --- Its order ---------------------------------------------------------------------


async def _block(request: Request, db: AsyncSession, project_id: int, user: User) -> DrukArmyOrder | None:
    scope = await library_name_scope(request, db, user)
    return await drukarmy_sync.block(db, project_id, user, lambda file: file_name_visible(file, user, scope))


@router.get("/orders/{project_id}", response_model=DrukArmyOrder | None)
async def get_order(
    project_id: Number,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.ORDERS_READ),
):
    """What an order knows of the request it was made of, for whoever reads the order. DrukArmy is not asked."""
    return await _block(request, db, project_id, _a_person(current_user))


@router.get("/orders/{project_id}/request", response_model=DrukArmyRequestDetail)
async def get_order_request(
    project_id: Number,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.ORDERS_READ, Permission.DRUKARMY_AUTH),
):
    """The card of the request an order was made of, also when it recruits no more. Asked with the connection of
    who looks, whoever took it."""
    user = _a_person(current_user)
    take = await drukarmy_takes.made_of(db, project_id)
    return await drukarmy_requests.of_order(db, user, key=take.request_key, request_id=take.request_id)


@router.post("/orders/{project_id}/read", response_model=DrukArmyOrder | None)
async def read_order(
    project_id: Number,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.ORDERS_READ, Permission.DRUKARMY_AUTH),
):
    """The same, once DrukArmy has said how the take stands now and what follows from it was done. Only for
    who took the request. Held after a restore, it is answered with what is kept."""
    user = _a_person(current_user)
    if await drukarmy_sync.held(db):  # whose account it is may be a question to DrukArmy as well
        await drukarmy_takes.taken_by(db, user.id, project_id)
    else:
        take_id = await drukarmy_takes.own_take(db, user, project_id)
        try:
            if not drukarmy_sync.sync_runtime.sends_sample(take_id):  # it goes for minutes, and is read there
                await drukarmy_sync.settle(db, take_id, by_person=True)
        except HTTPException as e:
            if drukarmy_connection.code_of(e) != "drukarmy_busy":  # its photos are going there now
                raise
    return await _block(request, db, project_id, user)


async def _changer(
    current_user: User | None = RequirePermission(Permission.ORDERS_READ, Permission.ORDERS_UPDATE),
) -> User:
    """Whoever may change the order's quantity decides about it, with the connection of who took the request."""
    return _a_person(current_user)


@router.post("/orders/{project_id}/quantity", response_model=DrukArmyOrder | None)
async def decide_quantity(
    project_id: Number,
    decision: DrukArmyDecision,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(_changer),
    creds: RequestCredentials = Depends(request_credentials),
):
    """Answer the question the order's page asks: both sides become the order's quantity or DrukArmy's."""
    numbers = {"ours": decision.ours, "theirs": decision.theirs}
    await drukarmy_sync.choose(db, user, creds, project_id, decision.side, **numbers)
    return await _block(request, db, project_id, user)


@router.post("/orders/{project_id}/prolong", response_model=DrukArmyOrder | None)
async def prolong_take(
    project_id: Number, request: Request, db: AsyncSession = Depends(get_db), user: User = Depends(_changer)
):
    """Tell DrukArmy that the take is in work, so that it does not cancel it."""
    await drukarmy_sync.prolong(db, user, project_id)
    return await _block(request, db, project_id, user)


@router.post("/orders/{project_id}/close", response_model=DrukArmyOrder | None)
async def close_take(
    project_id: Number,
    shown: DrukArmyClose,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(_changer),
):
    """Close the take of a completed order with what was shipped: the rest goes back to the request."""
    await drukarmy_sync.close(db, user, project_id, reserved=shown.reserved, shipped=shown.shipped)
    return await _block(request, db, project_id, user)


@router.post("/orders/{project_id}/restore", response_model=DrukArmyOrder | None)
async def restore_take(
    project_id: Number,
    shown: DrukArmyBringBack,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.ORDERS_READ, Permission.DRUKARMY_AUTH),
):
    """Bring the order's cancelled take back with the order's quantity. Only for who took the request."""
    user = _a_person(current_user)
    await drukarmy_sync.restore(db, user, project_id, ours=shown.ours)
    return await _block(request, db, project_id, user)


async def _loader(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.DRUKARMY_AUTH, Permission.LIBRARY_UPLOAD),
) -> FolderActor:
    return await request_actor(request, db, _a_person(current_user))


@router.post("/orders/{project_id}/files", response_model=DrukArmyOrder | None)
async def load_order_files(
    project_id: Number,
    request: Request,
    newer: bool = False,
    db: AsyncSession = Depends(get_db),
    actor: FolderActor = Depends(_loader),
):
    """Load what is missing of the order's files, with fresh links; ``newer`` – and what DrukArmy has changed
    since, as new versions of the files here. Only for who took the request."""
    authority = await request_authority(request, actor.user)
    await drukarmy_takes.load_files(db, actor, project_id, authority=authority, newer=newer)
    return await _block(request, db, project_id, actor.user)


async def _follower(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(
        Permission.DRUKARMY_AUTH,
        Permission.ORDERS_UPDATE,
        Permission.PRODUCTS_CREATE,
        Permission.PRODUCTS_UPDATE,
        Permission.LIBRARY_UPLOAD,
    ),
) -> FolderActor:
    """What of the list comes into an order comes into its product and the library too."""
    return await request_actor(request, db, _a_person(current_user))


@router.post("/orders/{project_id}/file-changes/read", response_model=DrukArmyFileChanges)
async def read_file_changes(
    project_id: Number, db: AsyncSession = Depends(get_db), actor: FolderActor = Depends(_follower)
):
    """Ask DrukArmy for the list of files, and say how it differs from what the order is made of. Only for who took
    the request."""
    return await drukarmy_changes.read(db, actor.user, project_id)


@router.post("/orders/{project_id}/file-changes/preview", response_model=DrukArmyFileResult)
async def preview_file_changes(
    project_id: Number,
    choice: DrukArmyFileChoice,
    db: AsyncSession = Depends(get_db),
    actor: FolderActor = Depends(_follower),
):
    """What the ticked changes would make of the order. DrukArmy is not asked, and nothing is written."""
    return await drukarmy_changes.preview(db, actor.user, project_id, choice)


@router.post("/orders/{project_id}/file-changes", response_model=DrukArmyOrder | None)
async def apply_file_changes(
    project_id: Number,
    choice: DrukArmyFileChoice,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: FolderActor = Depends(_follower),
    may_move_stock: bool = Depends(_from_stock),
):
    """Make the ticked changes in the order, its product and the library; the rest of them stays as it is. A line that
    holds stock moves it with its counts, and that asks ``stock:move`` too."""
    authority = await request_authority(request, actor.user)
    await drukarmy_changes.apply(db, actor, project_id, choice, authority=authority, may_move_stock=may_move_stock)
    return await _block(request, db, project_id, actor.user)


# --- Its parcels ----------------------------------------------------------------------


async def _shipper(
    current_user: User | None = RequirePermission(
        Permission.ORDERS_READ, Permission.ORDERS_UPDATE, Permission.STOCK_MOVE
    ),
) -> User:
    """Whoever may issue the order's goods, not only who took the request."""
    return _a_person(current_user)


@router.get("/reports/{report_id}/documents", response_model=list[ParcelDocumentOut])
async def documents(
    report_id: Number, response: Response, db: AsyncSession = Depends(get_db), _: User = Depends(_shipper)
):
    response.headers["Cache-Control"] = "private, no-store"
    return await parcel_documents.versions(db, report_id)


@router.post("/reports/{report_id}/documents/sticker")
async def save_document(
    report_id: Number, body: SaveParcelSticker, db: AsyncSession = Depends(get_db), _: User = Depends(_shipper)
) -> dict[str, int]:
    return {"id": await parcel_documents.save_sticker(db, report_id, expected=body.waybill)}


@router.get(
    "/reports/{report_id}/documents/{document_id}",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
async def read_document(
    report_id: Number, document_id: Number, db: AsyncSession = Depends(get_db), _: User = Depends(_shipper)
):
    return Response(
        await parcel_documents.read(db, report_id, document_id),
        media_type="application/pdf",
        headers={
            "Cache-Control": "private, no-store",
            "Content-Disposition": f'inline; filename="parcel-{report_id}-{document_id}.pdf"',
        },
    )


@router.get("/orders/{project_id}/recipient", response_model=DrukArmyRecipient | None)
async def get_recipient(
    project_id: Number,
    response: Response,
    pressed: bool = False,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(_shipper),
):
    """Who the parcel goes to, for the window that issues the goods; null – DrukArmy does not say. ``pressed`` –
    somebody asked for it by a button: held after a restore, it is not read otherwise."""
    response.headers["Cache-Control"] = "no-store"
    return await drukarmy_recipient.of_order(db, project_id, pressed=pressed)


@router.post("/orders/{project_id}/reports", response_model=DrukArmyReportRef)
async def report_note(
    project_id: Number, wanted: DrukArmyNoteReport, db: AsyncSession = Depends(get_db), user: User = Depends(_shipper)
):
    """Report a dispatch note that has no report, or one that was not to have it."""
    report_id = await drukarmy_sync.report_note(db, project_id, wanted.issue_id, wanted, actor=user)
    await drukarmy_sync.hurry(db, report_id)
    return DrukArmyReportRef(report_id=report_id)


@router.get(
    "/reports/{report_id}/sticker.pdf", response_class=Response, responses={200: {"content": {"application/pdf": {}}}}
)
async def parcel_sticker(
    report_id: Number, dpi: int = Query(203), db: AsyncSession = Depends(get_db), _: User = Depends(_shipper)
):
    """A single 101 mm PrintArmy sticker for the batch, read on explicit request."""
    if dpi not in (203, 300):
        raise HTTPException(status_code=422, detail="Supported resolutions are 203 and 300 dpi.")
    pdf = await drukarmy_sticker.sticker(db, report_id, dpi=dpi)
    return Response(
        pdf,
        media_type="application/pdf",
        headers={
            "Cache-Control": "private, no-store",
            "Content-Disposition": f'inline; filename="parcel-{report_id}.pdf"',
        },
    )


@router.post("/reports/{report_id}/retry", status_code=204)
async def retry_report(report_id: Number, db: AsyncSession = Depends(get_db), _: User = Depends(_shipper)):
    """Send a report that did not go once more, as it is."""
    await drukarmy_reports.retry(db, report_id)
    await drukarmy_sync.hurry(db, report_id)


@router.post("/reports/{report_id}/change", status_code=204)
async def change_report(
    report_id: Number, wanted: DrukArmyReportChange, db: AsyncSession = Depends(get_db), _: User = Depends(_shipper)
):
    """Send it with what is said now; ``waybill`` corrects the dispatch note as well."""
    await drukarmy_reports.change(db, report_id, wanted)
    await drukarmy_sync.hurry(db, report_id)


@router.post("/reports/{report_id}/without-waybill", status_code=204)
async def send_without_waybill(report_id: Number, db: AsyncSession = Depends(get_db), _: User = Depends(_shipper)):
    """Send it with the waybill in the comment only: PrintArmy has the number in another report."""
    await drukarmy_reports.without_waybill(db, report_id)
    await drukarmy_sync.hurry(db, report_id)


@router.post("/reports/{report_id}/drop", status_code=204)
async def drop_report(report_id: Number, db: AsyncSession = Depends(get_db), _: User = Depends(_shipper)):
    """Leave its dispatch note without a report; the ones after it go on."""
    await drukarmy_reports.drop(db, report_id)
    await drukarmy_sync.hurry(db, report_id)


@router.post("/reports/{report_id}/answer", status_code=204)
async def answer_report(
    report_id: Number, said: DrukArmyReportAnswer, db: AsyncSession = Depends(get_db), _: User = Depends(_shipper)
):
    """Whether the report made on PrintArmy's site is this one: if not, this one is sent."""
    await drukarmy_reports.answer(db, report_id, said)
    await drukarmy_sync.hurry(db, report_id)


@router.post("/reports/{report_id}/note", status_code=204)
async def note_of_report(
    report_id: Number, said: DrukArmyNoteOfSite, db: AsyncSession = Depends(get_db), user: User = Depends(_shipper)
):
    """The parcel reported on PrintArmy's site is this dispatch note: nothing is sent, and their waybills are
    kept as one from now on."""
    await drukarmy_sync.is_note(db, report_id, said.issue_id, actor=user)
    await drukarmy_sync.hurry(db, report_id)


# --- The test print ------------------------------------------------------------------


async def _editor(
    current_user: User | None = RequirePermission(Permission.ORDERS_READ, Permission.ORDERS_UPDATE),
) -> User:
    """Whoever keeps the order, not only who took the request: a picture or a test print moves no stock."""
    return _a_person(current_user)


@router.get("/orders/{project_id}/sample", response_model=DrukArmySampleWindow)
async def get_sample_window(
    project_id: Number, request: Request, db: AsyncSession = Depends(get_db), _: User = Depends(_editor)
):
    """What the window of a test print opens with, once the take is read with the connection of who took it."""
    return await drukarmy_sync.sample_window(db, project_id, printers=request_printer_scope(request))


@router.get("/orders/{project_id}/sample-kit", response_model=DrukArmySampleKit)
@part_images.attach
async def get_sample_kit(
    project_id: Number,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.ORDERS_READ),
):
    """The plates that print one kit of what the take is of, and how long it takes. Nothing is planned by it."""
    user = _a_person(current_user)
    scope = await library_name_scope(request, db, user)
    files: dict[int, str] = {}

    def sees(file: LibraryFile) -> bool:
        if visible := file_name_visible(file, user, scope):
            files[file.id] = file.filename
        return visible

    kit = await drukarmy_kit.of_order(db, await drukarmy_takes.made_of(db, project_id), sees)
    return DrukArmySampleKit(
        line_id=kit.line_id,
        others=kit.others,
        rows=[plan_row_out(row, kit.part_names, files) for row in kit.rows],
        minutes=kit.minutes,
        busy=kit.busy,
    )


@router.post("/orders/{project_id}/samples", response_model=DrukArmySampleRef, status_code=201)
async def send_sample(
    project_id: Number, wanted: DrukArmySampleIn, db: AsyncSession = Depends(get_db), user: User = Depends(_editor)
):
    """Send a test print to the take's curator. It is written down, and goes by itself from here on."""
    sample_id = await drukarmy_sync.press_sample(db, project_id, wanted, actor=user)
    await drukarmy_sync.hurry_sample(db, sample_id)
    return DrukArmySampleRef(sample_id=sample_id)


@router.post("/samples/{sample_id}/retry", status_code=204)
async def retry_sample(sample_id: Number, db: AsyncSession = Depends(get_db), _: User = Depends(_editor)):
    """Send a test print that did not go once more, as it is."""
    await drukarmy_samples.retry(db, sample_id)
    await drukarmy_sync.hurry_sample(db, sample_id)


@router.post("/samples/{sample_id}/change", status_code=204)
async def change_sample(
    sample_id: Number, wanted: DrukArmySampleIn, db: AsyncSession = Depends(get_db), _: User = Depends(_editor)
):
    """Send it with what is said now; the files that are there already stay."""
    await drukarmy_samples.change(db, sample_id, wanted)
    await drukarmy_sync.hurry_sample(db, sample_id)


@router.post("/samples/{sample_id}/drop", status_code=204)
async def drop_sample(sample_id: Number, db: AsyncSession = Depends(get_db), _: User = Depends(_editor)):
    """Send no more of it; a file that is going is cut off. With nothing there its files are free again."""
    await drukarmy_samples.drop(db, sample_id)


# --- The photos of the batch --------------------------------------------------------


@router.get("/orders/{project_id}/photos", response_model=list[DrukArmyPhotoOut])
async def list_photos(
    project_id: Number,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.ORDERS_READ),
):
    _a_person(current_user)
    return await drukarmy_photos.of_order(db, project_id)


@router.post("/orders/{project_id}/photos", response_model=DrukArmyPhotoOut, status_code=201)
async def add_photo(
    project_id: Number,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(_editor),
):
    """Add a photo (PNG, JPEG or WebP); what is kept says nothing of where it was taken."""
    return await drukarmy_photos.add(db, project_id, file, user)


@router.post("/orders/{project_id}/videos", response_model=DrukArmyPhotoOut, status_code=201)
async def add_video(
    project_id: Number,
    request: Request,
    name: str | None = None,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(_editor),
):
    """Add a video (MP4, MOV, WebM or MKV), the file itself as the body. It is made into what goes to PrintArmy
    afterwards; what is kept says nothing of where it was taken."""
    length = request.headers.get("content-length", "")
    length = int(length) if length.isdecimal() else None
    return await drukarmy_videos.receive(db, project_id, name, request.stream(), length, user)


@router.delete("/photos/{photo_id}", status_code=204)
async def delete_photo(photo_id: Number, db: AsyncSession = Depends(get_db), _: User = Depends(_editor)):
    await drukarmy_photos.delete(db, photo_id)


@router.get("/photos/{photo_id}")
async def get_photo(
    photo_id: Number,
    small: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_media_permission(Permission.ORDERS_READ)),
):
    """A photo by a media token (``<img>``) or the headers; a video is given by its parts, ``small`` – its picture.
    It never changes and its number is not given again, so the browser may keep it."""
    _a_person(current_user)
    photo = await drukarmy_photos.shown(db, photo_id)
    path = drukarmy_photos.file_of(photo, small=small)
    if path is None or not path.is_file():
        raise HTTPException(status_code=404, detail="Photo not found")
    headers = {"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"}
    kind = "image/jpeg" if small else drukarmy_photos.content_type_of(photo)
    return FileResponse(str(path), media_type=kind, headers=headers)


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
