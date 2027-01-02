"""The switch of the access from afar and the sessions made through it, in the caller's transaction."""

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.auth_lifetime import stage_end_remote_sessions, utcnow
from backend.app.models.auth_session import AuthSession
from backend.app.models.cloud_link import CLOUD_LINK_ROW_ID, CloudLink
from backend.app.models.settings import Settings
from backend.app.models.user import User
from backend.app.models.user_totp import UserTOTP


async def own_row(db: AsyncSession) -> CloudLink:
    """The row, held: SQLite's one writer is taken before anything is read."""
    await db.execute(update(CloudLink).where(CloudLink.id == CLOUD_LINK_ROW_ID).values(id=CloudLink.id))
    return await db.get_one(CloudLink, CLOUD_LINK_ROW_ID, populate_existing=True)


async def turn_on(db: AsyncSession) -> None:
    row = await own_row(db)
    row.remote_enabled, row.remote_off_reason = True, None


async def turn_off(db: AsyncSession, reason: str | None = None) -> None:
    """Closed until a person at home opens it again, and nobody is still signed in from afar when they do.

    ``reason`` is why BamDude did it itself.
    """
    row = await own_row(db)
    row.remote_enabled, row.remote_off_reason = False, reason
    await stage_end_remote_sessions(db)


async def sessions_open(db: AsyncSession) -> int:
    """How many sessions made from afar still open the farm."""
    return await db.scalar(
        select(func.count())
        .select_from(AuthSession)
        .where(AuthSession.remote.is_(True), AuthSession.revoked_at.is_(None), AuthSession.expires_at > utcnow())
    )


async def password_only(db: AsyncSession) -> list[str]:
    """The administrators whom a password alone lets in. Who signs in at a provider is asked there."""
    people = (
        await db.scalars(
            select(User)
            .where(User.is_active.is_(True), or_(User.auth_source != "oidc", User.password_hash.is_not(None)))
            .order_by(User.username)
        )
    ).all()
    with_app = set(await db.scalars(select(UserTOTP.user_id).where(UserTOTP.is_enabled.is_(True))))
    letters = {f"user_{person.id}_email_2fa_enabled": person.id for person in people if person.email}
    with_letter = {
        letters[key]
        for key, value in await db.execute(select(Settings.key, Settings.value).where(Settings.key.in_(letters)))
        if (value or "").lower() == "true"
    }
    return [p.username for p in people if p.is_administrator and p.id not in with_app | with_letter]
