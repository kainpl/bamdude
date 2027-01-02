"""A person's DrukArmy connection: pairing, the working token, who they are there, disconnecting.

Every change of ``users.drukarmy_*`` is made here, under one lock per account and through the
credential seam (``services/cloud_credentials``, provider ``drukarmy``). The lock is what keeps the
one-use refresh token from being sent twice: DrukArmy reads a second use as a leak and closes the
connection. Each step reads the stored state again under the lock, and no transaction is open while
it waits for the lock or for DrukArmy.

:func:`usable_token` is the only function that sends a refresh token; whatever asks DrukArmy for
something does it through :func:`ask`, which takes its access token from there. The refresh token is NOT taken out of storage before it
is sent (Kotushkin's way): when an answer is lost the token was either used or not, forgetting it
loses the connection for certain, and sending it again loses it at worst.

A new pair belongs to the account, not to the browser that happened to ask: it is stored without the
session's authority, so signing out of BamDude in that second does not lose it. The seam still
requires an active account, the right and an unchanged generation.

DrukArmy counts the poll interval before it looks at the approval, and every early poll makes the
interval longer. So the server keeps the pace, not the pages: a poll that comes too soon is answered
"pending" without asking. The pace is in memory; after a restart it catches up by itself.

No DrukArmy answer becomes a 401: the frontend signs a person out on one.
"""

from __future__ import annotations

import asyncio
import logging
import time
import weakref
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import NoReturn

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.user import User
from backend.app.services import drukarmy
from backend.app.services.cloud_credentials import CredentialSnapshot, snapshot, write
from backend.app.services.drukarmy import PairingState, RefusedFor

logger = logging.getLogger(__name__)

PROVIDER = "drukarmy"

# A token that ends sooner than this is refreshed first.
_LEEWAY = timedelta(minutes=2)
# Added to DrukArmy's own interval, and after each ``slow_down`` -- twice what DrukArmy adds, so the
# pace catches up when polls made before a restart were already counted.
_PACE_MARGIN = 1
_SLOW_DOWN_STEP = 10
# Before the second try to store a pair DrukArmy has just issued.
_STORE_RETRY_DELAY = 1.0

_PAIR = ("drukarmy_token", "drukarmy_refresh_token", "drukarmy_token_expires_at")
_NAME = ("drukarmy_nickname", "drukarmy_code")
_PENDING = (
    "drukarmy_pending_device_code",
    "drukarmy_pending_user_code",
    "drukarmy_pending_uri",
    "drukarmy_pending_expires_at",
)
_COLUMNS = (*_PAIR, "drukarmy_connected_at", *_NAME, *_PENDING)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _monotonic() -> float:
    return time.monotonic()


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _stored(value: datetime) -> datetime:
    """The database keeps naive UTC."""
    return value.astimezone(timezone.utc).replace(tzinfo=None)


@dataclass(frozen=True)
class Connection:
    """One read of what is stored, with the snapshot a write from it needs."""

    captured: CredentialSnapshot = field(repr=False)
    access: str | None = field(repr=False)
    refresh: str | None = field(repr=False)
    access_until: datetime | None
    connected_at: datetime | None
    nickname: str | None
    code: str | None
    device_code: str | None = field(repr=False)
    user_code: str | None
    uri: str | None
    pairing_until: datetime | None

    @property
    def connected(self) -> bool:
        return bool(self.refresh)

    @property
    def ended(self) -> bool:
        """There was a connection, and DrukArmy no longer accepts it."""
        return not self.refresh and self.connected_at is not None

    @property
    def name(self) -> str | None:
        return self.nickname or self.code

    @property
    def valid_until(self) -> datetime | None:
        return self.connected_at + drukarmy.CONNECTION_LIFETIME if self.connected and self.connected_at else None

    @property
    def pairing(self) -> bool:
        """An attempt the person can still approve."""
        return bool(self.device_code) and self.pairing_until is not None and _now() < self.pairing_until

    @property
    def pairing_expired(self) -> bool:
        """The attempt ran out and nobody has been told yet (``poll`` tells and removes it)."""
        return bool(self.device_code) and not self.pairing and not self.connected

    @property
    def pairing_seconds(self) -> int:
        return max(0, int((self.pairing_until - _now()).total_seconds())) if self.pairing_until else 0

    def usable(self, rejected: str | None) -> bool:
        return (
            bool(self.access)
            and self.access != rejected
            and self.access_until is not None
            and _now() + _LEEWAY < self.access_until
        )


def _refusal(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"error": code, "message": message})


def _refuse_unconnected(*, ended: bool) -> NoReturn:
    if ended:
        raise _refusal(
            409, "drukarmy_ended", "The PrintArmy connection ended or was revoked. Connect again in Settings."
        )
    raise _refusal(409, "drukarmy_not_connected", "PrintArmy is not connected. Connect it in Settings.")


def code_of(error: HTTPException) -> str | None:
    return error.detail.get("error") if isinstance(error.detail, dict) else None


def words_of(error: HTTPException) -> str:
    detail = error.detail
    return str(detail["message"] if isinstance(detail, dict) else detail)


#: The one refusal of a report with an answer of its own: the parcel may be reported without its number.
WAYBILL_TAKEN = "PrintArmy already has this waybill in another report of the same print request."


def _refuse_requests(reason: RefusedFor, said: str | None = None) -> NoReturn:
    """DrukArmy answers, and shows or gives no request, or takes no report or test print: what the person can do about it."""
    if reason is RefusedFor.SCOPE:
        raise _refusal(
            409,
            "drukarmy_scope_missing",
            "This PrintArmy connection does not let BamDude read print requests. "
            "Disconnect the account in Settings and connect it again.",
        )
    if reason is RefusedFor.TAKE_SCOPE:
        raise _refusal(
            409,
            "drukarmy_take_scope_missing",
            "This PrintArmy connection does not let BamDude take requests. "
            "Disconnect the account in Settings and connect it again.",
        )
    if reason is RefusedFor.FULL:
        raise _refusal(409, "drukarmy_request_full", "Others have already taken all of this print request.")
    if reason is RefusedFor.PRINTER_SIZE:
        raise _refusal(
            409, "drukarmy_printer_too_small", "The product is larger than the printers in your PrintArmy profile."
        )
    if reason is RefusedFor.LIMIT:
        raise _refusal(
            409, "drukarmy_take_limit", "PrintArmy gives this account no more requests until it finishes some."
        )
    if reason is RefusedFor.NOT_ALLOWED:
        raise _refusal(
            409, "drukarmy_request_not_allowed", "PrintArmy does not let this account take this print request."
        )
    if reason is RefusedFor.CHANGE:
        raise _refusal(409, "drukarmy_change_refused", "PrintArmy did not accept this change.")
    if reason is RefusedFor.WAYBILL_TAKEN:
        raise _refusal(409, "drukarmy_waybill_taken", WAYBILL_TAKEN)
    if reason is RefusedFor.REPORT:
        if said:
            raise _refusal(409, "drukarmy_report_refused", f"PrintArmy did not accept this report: {said}")
        raise _refusal(409, "drukarmy_report_refused", "PrintArmy did not accept this report.")
    if reason is RefusedFor.SAMPLE:
        if said:
            raise _refusal(409, "drukarmy_sample_refused", f"PrintArmy did not accept this test print: {said}")
        raise _refusal(409, "drukarmy_sample_refused", "PrintArmy did not accept this test print.")
    if reason is RefusedFor.PRINTER:
        raise _refusal(
            409, "drukarmy_printer_missing", "PrintArmy shows no print requests until your profile there has a printer."
        )
    if reason is RefusedFor.COUNTRY:
        raise _refusal(
            409, "drukarmy_country_missing", "PrintArmy shows no print requests until your profile there has a country."
        )
    if reason is RefusedFor.GONE:
        raise _refusal(404, "drukarmy_request_gone", "PrintArmy no longer offers this print request.")
    raise _refusal(409, "drukarmy_no_access", "PrintArmy shows no print requests to this account: it is not a maker's.")


def _fail(e: drukarmy.DrukArmyError, *, repeated: bool = False) -> NoReturn:
    if isinstance(e, drukarmy.RequestsRefused):
        _refuse_requests(e.reason, e.said)
    if not repeated:
        logger.warning("DrukArmy: %s", e)
    if isinstance(e, drukarmy.ClientRejected):
        raise _refusal(502, "drukarmy_client_rejected", "PrintArmy does not accept BamDude right now.") from e
    raise _refusal(502, "drukarmy_unreachable", "PrintArmy did not answer. Try again later.") from e


_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = weakref.WeakKeyDictionary()


@asynccontextmanager
async def _locked(db: AsyncSession, user: User):
    """The account's lock, waited for with no transaction open. Not reentrant."""
    await db.commit()
    locks = _LOCKS.setdefault(asyncio.get_running_loop(), {})
    async with locks.setdefault(user.account_identity, asyncio.Lock()):
        yield


async def load(db: AsyncSession, user: User) -> Connection:
    """What is stored for this person; the read's transaction is ended."""
    captured = await snapshot(db, user, PROVIDER)
    row = (
        await db.execute(select(*(getattr(User, name) for name in _COLUMNS)).where(User.id == captured.user_id))
    ).one()
    await db.commit()
    return Connection(
        captured=captured,
        access=row.drukarmy_token,
        refresh=row.drukarmy_refresh_token,
        access_until=_utc(row.drukarmy_token_expires_at),
        connected_at=_utc(row.drukarmy_connected_at),
        nickname=row.drukarmy_nickname,
        code=row.drukarmy_code,
        device_code=row.drukarmy_pending_device_code,
        user_code=row.drukarmy_pending_user_code,
        uri=row.drukarmy_pending_uri,
        pairing_until=_utc(row.drukarmy_pending_expires_at),
    )


async def _write_for_account(db: AsyncSession, conn: Connection, values: dict) -> None:
    """A write that belongs to the account rather than to the browser session that asked."""
    await write(db, replace(conn.captured, authority=None), values)


async def _store_pair(db: AsyncSession, conn: Connection, tokens: drukarmy.Tokens, values: dict) -> None:
    """Keep a pair DrukArmy just issued, or close it there: nobody else knows it exists. By its
    access token, which closes this pair and not the connection another BamDude may share.

    The refresh token that bought the pair is used up, so a database that was busy for a moment gets
    a second try before the connection is given up; a write the seam refuses does not.
    """
    pair = {
        "drukarmy_token": tokens.access,
        "drukarmy_refresh_token": tokens.refresh,
        "drukarmy_token_expires_at": _stored(_now() + timedelta(seconds=tokens.expires_in)),
        **values,
    }
    try:
        try:
            await _write_for_account(db, conn, pair)
        except HTTPException:
            raise
        except Exception as e:
            logger.warning("DrukArmy: a new pair was not stored, trying again: %s", type(e).__name__)
            await db.rollback()
            await asyncio.sleep(_STORE_RETRY_DELAY)
            if not await _is_stored(db, conn, tokens):  # the commit may have gone through after all
                await _write_for_account(db, conn, pair)
    except Exception:
        await db.rollback()
        await drukarmy.revoke(tokens.access)
        raise


async def _is_stored(db: AsyncSession, conn: Connection, tokens: drukarmy.Tokens) -> bool:
    stored = await db.scalar(select(User.drukarmy_refresh_token).where(User.id == conn.captured.user_id))
    await db.commit()
    return stored == tokens.refresh


# --- Pairing ----------------------------------------------------------------


@dataclass
class _Pace:
    device_code: str = field(repr=False)
    interval: int
    next_at: float
    # What came of the last request, repeated to a poll that comes too soon: "pending" there would
    # say that DrukArmy answers again.
    failure: drukarmy.DrukArmyError | None = None


_PACES: dict[str, _Pace] = {}


def _pace(conn: Connection) -> _Pace:
    """This attempt's pace; after a restart a new one, that may ask at once."""
    pace = _PACES.get(conn.captured.account_identity)
    if pace is None or pace.device_code != conn.device_code:
        pace = _Pace(conn.device_code or "", drukarmy.DEFAULT_INTERVAL + _PACE_MARGIN, _monotonic())
        _PACES[conn.captured.account_identity] = pace
    return pace


async def start(db: AsyncSession, user: User) -> Connection:
    """Ask DrukArmy for a code. An attempt already running is returned as it is: a second code
    would replace the one the person is approving in another page."""
    async with _locked(db, user):
        conn = await load(db, user)
        if conn.connected:
            raise _refusal(409, "drukarmy_already_connected", "PrintArmy is already connected.")
        if conn.pairing:
            return conn
        try:
            pairing = await drukarmy.request_pairing()
        except drukarmy.DrukArmyError as e:
            _fail(e)
        await write(
            db,
            conn.captured,
            {
                "drukarmy_pending_device_code": pairing.device_code,
                "drukarmy_pending_user_code": pairing.user_code,
                "drukarmy_pending_uri": pairing.uri,
                "drukarmy_pending_expires_at": _stored(_now() + timedelta(seconds=pairing.expires_in)),
            },
        )
        interval = pairing.interval + _PACE_MARGIN
        _PACES[conn.captured.account_identity] = _Pace(pairing.device_code, interval, _monotonic() + interval)
        return await load(db, user)


async def poll(db: AsyncSession, user: User) -> PairingState:
    """What a waiting page is told. Asks DrukArmy only when its interval has passed."""
    async with _locked(db, user):
        conn = await load(db, user)
        if not conn.device_code:
            if conn.connected:
                return PairingState.COMPLETE  # another page collected it
            raise _refusal(409, "drukarmy_no_pairing", "No PrintArmy connection is being set up.")
        if not conn.pairing:
            await _end_pairing(db, conn)
            return PairingState.EXPIRED
        pace = _pace(conn)
        if _monotonic() < pace.next_at:
            if pace.failure:
                _fail(pace.failure, repeated=True)
            return PairingState.PENDING
        pace.failure = None
        try:
            state, tokens = await drukarmy.poll(conn.device_code)
        except drukarmy.DrukArmyError as e:
            pace.failure = e
            _fail(e)
        finally:
            # From the end of the request, whatever came of it: counted from the send, a slow
            # answer would make the next poll an early one.
            pace.next_at = _monotonic() + pace.interval
        if state is PairingState.SLOW_DOWN:
            pace.interval += _SLOW_DOWN_STEP
            pace.next_at = _monotonic() + pace.interval
            return PairingState.PENDING
        if state is PairingState.PENDING:
            return state
        if tokens is None:
            await _end_pairing(db, conn)
            return state
        # The name of the account connected before goes: this may be another one.
        await _store_pair(
            db,
            conn,
            tokens,
            {"drukarmy_connected_at": _stored(_now()), **dict.fromkeys(_NAME), **dict.fromkeys(_PENDING)},
        )
        _PACES.pop(conn.captured.account_identity, None)
        logger.info("DrukArmy: user %s connected an account", conn.captured.user_id)
    # Connected already; the name only labels the card, and the card asks again.
    try:
        await _remember(db, user, tokens.access, await drukarmy.identity(tokens.access))
    except drukarmy.DrukArmyError as e:
        logger.info("DrukArmy: the name was not read right after connecting: %s", e)
    return PairingState.COMPLETE


async def _end_pairing(db: AsyncSession, conn: Connection) -> None:
    await write(db, conn.captured, dict.fromkeys(_PENDING))
    _PACES.pop(conn.captured.account_identity, None)


async def cancel(db: AsyncSession, user: User) -> None:
    async with _locked(db, user):
        conn = await load(db, user)
        if conn.device_code:
            await _end_pairing(db, conn)


# --- The connection ----------------------------------------------------------


async def usable_token(db: AsyncSession, user: User, *, rejected: str | None = None) -> str:
    """An access token DrukArmy should accept, refreshed when it is about to end.

    ``rejected`` is a token DrukArmy has just refused: it is not given again. Raises 409
    ``drukarmy_not_connected`` / ``drukarmy_ended`` and 502 ``drukarmy_client_rejected`` /
    ``drukarmy_unreachable``; the last two change nothing that is stored.
    """
    conn = await load(db, user)
    if conn.connected and conn.usable(rejected):
        return conn.access or ""
    async with _locked(db, user):
        conn = await load(db, user)
        if not conn.refresh:
            _refuse_unconnected(ended=conn.ended)
        if conn.usable(rejected):  # another request refreshed it meanwhile
            return conn.access or ""
        try:
            tokens = await drukarmy.refresh(conn.refresh)
        except drukarmy.GrantEnded as e:
            logger.info("DrukArmy: the connection of user %s ended: %s", conn.captured.user_id, e)
            await _write_for_account(db, conn, dict.fromkeys(_PAIR))
            _refuse_unconnected(ended=True)
        except drukarmy.DrukArmyError as e:
            _fail(e)
        await _store_pair(db, conn, tokens, {})
        return tokens.access


async def ask[T](db: AsyncSession, user: User, call: Callable[[str], Awaitable[T]]) -> tuple[str, T]:
    """Ask DrukArmy with this person's working token; one it refuses is refreshed once. The token
    that worked, and the answer. No transaction is open while it asks, and every failure leaves here
    as a refusal the person can read.
    """
    token = await usable_token(db, user)
    try:
        try:
            return token, await call(token)
        except drukarmy.TokenRejected:
            token = await usable_token(db, user, rejected=token)
            return token, await call(token)
    except drukarmy.TokenRejected as e:
        logger.warning("DrukArmy: a token just issued is refused: %s", e)
        raise _refusal(502, "drukarmy_refused", "PrintArmy does not let this account in.") from e
    except drukarmy.DrukArmyError as e:
        _fail(e)


async def account(db: AsyncSession, user: User) -> Connection:
    """Ask DrukArmy who this is; what is stored after the answer."""
    token, who = await ask(db, user, drukarmy.identity)
    await _remember(db, user, token, who)
    return await load(db, user)


async def _remember(db: AsyncSession, user: User, token: str, who: drukarmy.Identity) -> None:
    """Keep the name, if the connection is still the one that was asked; else drop it silently.
    Under the lock, so it never moves the generation in the middle of a refresh."""
    async with _locked(db, user):
        conn = await load(db, user)
        if conn.access != token or (conn.nickname, conn.code) == (who.nickname, who.code):
            return
        try:
            await _write_for_account(db, conn, {"drukarmy_nickname": who.nickname, "drukarmy_code": who.code})
        except HTTPException as e:
            if e.status_code != 409:
                raise
            await db.rollback()


async def disconnect(db: AsyncSession, user: User) -> bool:
    """Forget everything here first, then close the connection there. Whether DrukArmy confirmed
    it; True when there was nothing to close."""
    async with _locked(db, user):
        conn = await load(db, user)
        await write(db, conn.captured, dict.fromkeys(_COLUMNS))
        _PACES.pop(conn.captured.account_identity, None)
    if not conn.refresh:
        return True
    logger.info("DrukArmy: user %s disconnected the account", conn.captured.user_id)
    return await drukarmy.revoke(conn.refresh)
