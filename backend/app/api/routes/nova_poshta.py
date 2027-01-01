"""Per-user Nova Poshta sender defaults. No shipments are sent by the directory."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.auth import RequirePermission
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.models.stock_issue import NpBooking
from backend.app.models.user import User
from backend.app.services import (
    nova_poshta as np,
    np_booking,
    np_markings,
    np_quote,
    np_tracking,
    parcel_bridge,
    parcel_profiles as profiles,
)

router = APIRouter(prefix="/nova-poshta", tags=["stock"])


async def shipper(
    response: Response,
    user: User | None = RequirePermission(Permission.ORDERS_READ, Permission.ORDERS_UPDATE, Permission.STOCK_MOVE),
) -> User:
    if user is None:
        raise HTTPException(403, "Sign in to use a personal shipping account.")
    response.headers["Cache-Control"] = "no-store"
    return user


class Status(np.Origins):
    creation_enabled: bool = Field(default_factory=np_booking.enabled)
    configured: bool


async def secret(user: User, db: AsyncSession) -> str | None:
    return await db.scalar(select(User.np_secret).where(User.account_identity == user.account_identity))


@router.put("/key")
async def replace_key(
    request: Request, user: User = Depends(shipper), db: AsyncSession = Depends(get_db)
) -> dict[str, bool]:
    # Never echo the input in a request validation error.
    if request.headers.get("content-type", "").partition(";")[0] != "application/json":
        raise HTTPException(415, "JSON required.")
    try:
        data = await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(422, "Invalid key.") from None
    key = data.get("key") if isinstance(data, dict) else None
    if not isinstance(key, str) or not key.isascii() or not key.isalnum() or not 16 <= len(key) <= 256:
        raise HTTPException(422, "Invalid key.")
    try:
        encrypted = np.encrypt(key)
    except np.Unavailable:
        raise HTTPException(503, "Encryption unavailable.") from None
    old, saved = (await db.execute(select(User.np_secret, User.np_origins).where(User.id == user.id))).one()
    if old or saved:
        try:
            compatible = await np.verify_replacement(encrypted, [np.Origin.model_validate(o) for o in saved or []])
        except np.Rejected:
            raise HTTPException(422, "Carrier declined the proposed key.") from None
        except np.Unavailable:
            raise HTTPException(503, "Cannot verify the proposed key.") from None
        if not compatible:
            raise HTTPException(409, "Check the sender and saved origins before replacing the key.")
    current = (
        await db.execute(select(User.np_secret, User.np_origins).where(User.id == user.id).with_for_update())
    ).one()
    if current.np_secret != old or current.np_origins != saved:
        raise HTTPException(409, "Shipping settings changed. Refresh and try again.")
    await db.execute(update(User).where(User.account_identity == user.account_identity).values(np_secret=encrypted))
    return {"configured": True}


@router.post("/key/check")
async def check_key(user: User = Depends(shipper), db: AsyncSession = Depends(get_db)) -> np.KeyCheck:
    """Read the signed-in operator's sender directory once without changing the stored key."""
    return await np.check_key(await secret(user, db))


@router.delete("/key")
async def remove_key(user: User = Depends(shipper), db: AsyncSession = Depends(get_db)) -> dict[str, bool]:
    await db.execute(update(User).where(User.account_identity == user.account_identity).values(np_secret=None))
    return {"configured": False}


@router.get("/origins")
async def origins(user: User = Depends(shipper), db: AsyncSession = Depends(get_db)) -> Status:
    saved = await db.scalar(select(User.np_origins).where(User.id == user.id))
    return Status(configured=bool(await secret(user, db)), origins=saved or [])


@router.put("/origins")
async def save_origins(body: np.Origins, user: User = Depends(shipper), db: AsyncSession = Depends(get_db)) -> Status:
    await db.execute(update(User).where(User.id == user.id).values(np_origins=body.model_dump(mode="json")["origins"]))
    return Status(configured=bool(await secret(user, db)), origins=body.origins)


async def selected_origin(db: AsyncSession, user: User, name: str) -> np.Origin:
    settings = await origins(user, db)
    for item in settings.origins:
        if item.name == name:
            return item
    raise HTTPException(409, "Choose an available origin.")


@router.post("/quote")
async def quote(
    body: np_quote.Route, user: User = Depends(shipper), db: AsyncSession = Depends(get_db)
) -> np_quote.Estimate:
    origin = await selected_origin(db, user, body.origin)
    return await np_quote.estimate(await secret(user, db), origin, body)


@router.get("/operations/{operation}")
async def operation_status(
    operation: UUID, user: User = Depends(shipper), db: AsyncSession = Depends(get_db)
) -> np_booking.Status:
    row = await db.scalar(
        select(NpBooking).where(NpBooking.owner == user.account_identity, NpBooking.operation == str(operation))
    )
    if not row:
        raise HTTPException(404, "Unknown operation.")
    return np_booking.status(row)


@router.get("/issues/{issue_id}")
async def booking(
    issue_id: int, user: User = Depends(shipper), db: AsyncSession = Depends(get_db)
) -> np_booking.Status | None:
    row = await db.get(NpBooking, issue_id)
    if row and row.owner != user.account_identity:
        raise np_booking.conflict()
    return np_booking.status(row) if row else None


@router.post("/issues/{issue_id}/create")
async def create(
    issue_id: int, body: np_booking.Create, user: User = Depends(shipper), db: AsyncSession = Depends(get_db)
) -> np_booking.Status:
    return await np_booking.book(db, issue_id, user, body)


@router.post("/issues/{issue_id}/attach")
async def attach(
    issue_id: int, body: np_booking.Attach, user: User = Depends(shipper), db: AsyncSession = Depends(get_db)
) -> np_booking.Status:
    return await np_booking.attach(db, issue_id, user, body)


@router.get("/issues/{issue_id}/markings")
async def markings(issue_id: int, user: User = Depends(shipper), db: AsyncSession = Depends(get_db)):
    return await np_markings.saved(db, await np_markings.confirmed(db, user, issue_id))


@router.post("/issues/{issue_id}/markings")
async def obtain_markings(
    issue_id: int, operation: UUID, user: User = Depends(shipper), db: AsyncSession = Depends(get_db)
):
    return await np_markings.obtain(db, user, issue_id, operation)


@router.get("/issues/{issue_id}/markings/{place}.pdf", response_class=Response)
async def download_marking(
    issue_id: int, place: int, user: User = Depends(shipper), db: AsyncSession = Depends(get_db)
):
    from backend.app.models.stock_issue import ParcelDocument

    row = await np_markings.confirmed(db, user, issue_id)
    content = await db.scalar(
        np_markings.current(row).where(ParcelDocument.place == place).with_only_columns(ParcelDocument.content)
    )
    if not content:
        raise HTTPException(404, "No marking for this place.")
    return Response(
        content,
        media_type="application/pdf",
        headers={
            "Cache-Control": "private, no-store",
            "Content-Disposition": f'attachment; filename="marking-{issue_id}-{place}.pdf"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/profiles")
async def get_profiles(user: User = Depends(shipper), db: AsyncSession = Depends(get_db)) -> profiles.Preferences:
    saved = await db.scalar(select(User.parcel_profiles).where(User.account_identity == user.account_identity))
    return profiles.Preferences(profiles=saved or [])


@router.put("/profiles")
async def set_profiles(
    body: profiles.Preferences, user: User = Depends(shipper), db: AsyncSession = Depends(get_db)
) -> profiles.Preferences:
    await db.execute(
        update(User)
        .where(User.account_identity == user.account_identity)
        .values(parcel_profiles=body.model_dump(mode="json")["profiles"])
    )
    return body


@router.post("/issues/{issue_id}/sheet.pdf", response_class=Response)
async def print_sheet(
    issue_id: int, body: profiles.PrintRequest, user: User = Depends(shipper), db: AsyncSession = Depends(get_db)
):
    return Response(
        await profiles.export(db, user, issue_id, body),
        media_type="application/pdf",
        headers={
            "Cache-Control": "private, no-store",
            "Content-Disposition": f'attachment; filename="dispatch-{issue_id}.pdf"',
        },
    )


@router.post("/issues/{issue_id}/print")
async def desktop_print(
    issue_id: int,
    body: parcel_bridge.Submit,
    user: User = Depends(shipper),
    _: User | None = RequirePermission(Permission.LABEL_JOBS_CREATE, Permission.LABEL_DEVICES_READ),
    db: AsyncSession = Depends(get_db),
):
    return await parcel_bridge.submit(db, user, issue_id, body)


@router.get("/print/{operation}")
async def desktop_status(operation: UUID, user: User = Depends(shipper), db: AsyncSession = Depends(get_db)):
    return await parcel_bridge.status(db, user, operation)


@router.get("/issues/{issue_id}/tracking")
async def shipment(issue_id: int, user: User = Depends(shipper), db: AsyncSession = Depends(get_db)):
    return np_tracking.view(await np_markings.confirmed(db, user, issue_id))


@router.post("/issues/{issue_id}/tracking")
async def track(issue_id: int, user: User = Depends(shipper), db: AsyncSession = Depends(get_db)):
    return await np_tracking.refresh(db, user, issue_id)


@router.put("/issues/{issue_id}/expense")
async def expense(
    issue_id: int, body: np_tracking.Expense, user: User = Depends(shipper), db: AsyncSession = Depends(get_db)
):
    row = await np_markings.confirmed(db, user, issue_id, True)
    if str(body.operation) != row.operation:
        raise np_booking.conflict()
    row.sender_kopecks = int(body.paid_uah * 100) if body.paid_uah is not None else None
    return np_tracking.view(row)


@router.post("/directory")
async def directory(
    body: np.DirectoryRequest, user: User = Depends(shipper), db: AsyncSession = Depends(get_db)
) -> list[np.Entry]:
    try:
        return await np.lookup(await secret(user, db), body)
    except ValueError:
        raise HTTPException(422, "Select a parent or enter a city name.") from None
    except np.Unavailable:
        raise HTTPException(503, "Nova Poshta directory unavailable.") from None
