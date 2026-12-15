"""
Kotushkin — filament prices in Ukrainian shops.

kotushkin.com collects filament offers from Ukrainian shops and merges the
same filament sold by several shops into one item. BamDude reads its catalogue
API to show a spool's current prices and where to buy it.

Auth shape: OAuth 2.0 Device Authorization Grant (RFC 8628), the same shape
as Orca Cloud (``services/orca_cloud.py``). BamDude is a public client
(``client_id=bamdude``, no secret). The admin presses Connect, BamDude shows
a 16-character code and a link; the person signs in on kotushkin.com
(Telegram or Google) and approves it there.

    POST /oauth/device/code   form: client_id, scope, instance_label, instance_url
    POST /oauth/token         grant_type=device_code | refresh_token
    POST /oauth/revoke        token, client_id (always 200)

Tokens: ``kt_at_`` access token (1 h) + ``kt_rt_`` refresh token (60 days).
The refresh token is ONE-USE with no grace window: presenting a used one
before it expires disconnects the installation at once. So a refresh is
claim-then-spend (see :func:`usable_token`): the stored refresh token is
taken out of storage in a committed write BEFORE it goes on the wire, the
new pair is stored right after, and a refresh POST is never retried. When the
answer is lost the connection is gone; the admin connects again.

One connection per installation: the farm reads public catalogue data, not a
person's account, so the pair lives in ``settings`` rows (``SETTINGS_KEYS``),
never on a user. GET /settings never returns them (they are not
``AppSettings`` fields); the support bundle and log redaction cover them by
name (``token`` / ``secret``), the Git backup excludes them explicitly.

Catalogue limits (per Kotushkin account, a reconnect does not reset them):
60 requests a minute, 1000 a day, and item details (prices) for at most
5 filament kinds in 7 days — a kind frees its place 7 days after its last
request. Repeated refusals of a 6th kind block the account, so BamDude keeps
its own list of the kinds it opened (``kotushkin_items_seen``) and refuses a
6th locally, before any request. Answers are cached in memory for a while
to spare the daily quota.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
import weakref
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.config import APP_VERSION
from backend.app.models.settings import Settings

logger = logging.getLogger(__name__)

DEFAULT_BASE = "https://kotushkin.com"


def api_base() -> str:
    """Where a token is issued and the only place it is sent, read on every call (``KOTUSHKIN_API_BASE`` targets a
    local Kotushkin during development). A pair and a pending device code are stored with the base that issued
    them (``K_BASE``) and count as absent under another one, so a changed base never receives this one's tokens."""
    return (os.environ.get("KOTUSHKIN_API_BASE") or DEFAULT_BASE).strip().rstrip("/")


CLIENT_ID = "bamdude"
SCOPE = "catalog:read"
_USER_AGENT = f"BamDude/{APP_VERSION} (+https://github.com/kainpl/bamdude)"

# Refresh when the access token has less than this left.
_REFRESH_LEEWAY = timedelta(minutes=2)
# Kotushkin answers expires_in=900; mirror it so a dead code stops being polled.
DEVICE_CODE_TTL = timedelta(minutes=15)
# A claimed refresh older than this is a crashed refresh: the pair is gone.
_REFRESH_CLAIM_TTL = timedelta(seconds=60)

ITEMS_MAX = 5
ITEMS_WINDOW = timedelta(days=7)
# After Kotushkin itself refuses a new kind, ask it again no sooner than this.
_LIMIT_BACKOFF = timedelta(hours=1)

_SEARCH_TTL = 600.0
_ITEM_TTL = 900.0
_CACHE_SIZE = 200

# ---------------------------------------------------------------------------
# Stored state
# ---------------------------------------------------------------------------

K_ACCESS = "kotushkin_access_token"
K_REFRESH = "kotushkin_refresh_token"
K_EXPIRES = "kotushkin_token_expires_at"
K_CONNECTED_AT = "kotushkin_connected_at"
K_REFRESH_CLAIMED = "kotushkin_refresh_claimed_at"
K_DEVICE = "kotushkin_device_secret"
K_USER_CODE = "kotushkin_device_user_code"
K_VERIFY = "kotushkin_device_verification_uri"
K_VERIFY_COMPLETE = "kotushkin_device_verification_uri_complete"
K_DEVICE_AT = "kotushkin_device_started_at"
K_INTERVAL = "kotushkin_device_interval"
K_ITEMS = "kotushkin_items_seen"
K_LIMIT_AT = "kotushkin_items_refused_at"
K_GENERATION = "kotushkin_generation"
K_BASE = "kotushkin_base"

SETTINGS_KEYS = (
    K_ACCESS,
    K_REFRESH,
    K_EXPIRES,
    K_CONNECTED_AT,
    K_REFRESH_CLAIMED,
    K_DEVICE,
    K_USER_CODE,
    K_VERIFY,
    K_VERIFY_COMPLETE,
    K_DEVICE_AT,
    K_INTERVAL,
    K_ITEMS,
    K_LIMIT_AT,
    K_GENERATION,
    K_BASE,
)
#: Values that let somebody act as this installation. Never leave BamDude.
SECRET_KEYS = frozenset({K_ACCESS, K_REFRESH, K_DEVICE})

_CONNECTION_KEYS = (K_ACCESS, K_REFRESH, K_EXPIRES, K_CONNECTED_AT, K_REFRESH_CLAIMED, K_BASE)
_DEVICE_KEYS = (K_DEVICE, K_USER_CODE, K_VERIFY, K_VERIFY_COMPLETE, K_DEVICE_AT, K_INTERVAL)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


#: The bookkeeping of the week's places. Writing it is no change of the connection: it never moves the generation,
#: so a refresh in flight is never taken for a disconnect because somebody opened a filament meanwhile.
_BOOKKEEPING_KEYS = frozenset({K_ITEMS, K_LIMIT_AT})


@dataclass(frozen=True)
class Stored:
    """One read of the stored state. ``generation`` grows with every change of the connection (its pair, a
    pairing, the base) – not with the bookkeeping of the week's places."""

    raw: dict[str, str]

    @property
    def generation(self) -> int:
        try:
            return int(self.raw.get(K_GENERATION) or 0)
        except ValueError:
            return 0

    @property
    def ours(self) -> bool:
        """The stored pair and device code were issued by the base this process talks to."""
        return self.raw.get(K_BASE) == api_base()

    @property
    def access(self) -> str | None:
        return (self.raw.get(K_ACCESS) or None) if self.ours else None

    @property
    def refresh(self) -> str | None:
        return (self.raw.get(K_REFRESH) or None) if self.ours else None

    @property
    def expires_at(self) -> datetime | None:
        return _parse(self.raw.get(K_EXPIRES))

    @property
    def connected(self) -> bool:
        """A pair of this base is stored. While a refresh is claimed the access token is still there."""
        return bool(self.raw.get(K_CONNECTED_AT)) and bool(self.access or self.refresh)

    @property
    def connected_at(self) -> datetime | None:
        return _parse(self.raw.get(K_CONNECTED_AT))

    @property
    def refresh_claimed_at(self) -> datetime | None:
        return _parse(self.raw.get(K_REFRESH_CLAIMED))

    @property
    def device_code(self) -> str | None:
        return (self.raw.get(K_DEVICE) or None) if self.ours else None

    @property
    def device_started_at(self) -> datetime | None:
        return _parse(self.raw.get(K_DEVICE_AT))

    @property
    def interval(self) -> int:
        try:
            return max(1, int(self.raw.get(K_INTERVAL) or 5))
        except ValueError:
            return 5

    def access_fresh(self) -> bool:
        exp = self.expires_at
        return bool(self.access) and exp is not None and _now() + _REFRESH_LEEWAY < exp

    def items_seen(self) -> dict[int, datetime]:
        """Kinds opened within the window, id -> last request."""
        try:
            data = json.loads(self.raw.get(K_ITEMS) or "{}")
        except ValueError:
            return {}
        cutoff = _now() - ITEMS_WINDOW
        seen: dict[int, datetime] = {}
        if isinstance(data, dict):
            for key, value in data.items():
                when = _parse(value) if isinstance(value, str) else None
                if when is not None and when > cutoff and str(key).isdigit():
                    seen[int(key)] = when
        return seen

    def limit_refused_recently(self) -> bool:
        at = _parse(self.raw.get(K_LIMIT_AT))
        return at is not None and _now() - at < _LIMIT_BACKOFF


async def load(db: AsyncSession) -> Stored:
    rows = await db.execute(
        select(Settings.key, Settings.value)
        .where(Settings.key.in_(SETTINGS_KEYS))
        .execution_options(populate_existing=True)
    )
    return Stored({key: value for key, value in rows.all() if value is not None})


class StateChanged(Exception):
    """The stored state changed since it was read (a disconnect or another connect)."""


_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = weakref.WeakKeyDictionary()


def _lock(name: str) -> asyncio.Lock:
    """This event loop's lock of ``name``: a module-level Lock binds to the first loop that waits on it."""
    locks = _LOCKS.setdefault(asyncio.get_running_loop(), {})
    return locks.setdefault(name, asyncio.Lock())


async def update(db: AsyncSession, decide) -> int:
    """Read the stored state under the installation credential anchor, let ``decide`` choose what to write (a dict,
    where ``None`` deletes a key; ``None`` instead of a dict writes nothing; it may raise), write it and commit.
    Returns the generation now stored.

    The ``state`` lock serialises this process's writers as well: sessions that share one connection (the test
    engine's in-memory SQLite) are not serialised by the anchor alone.
    """
    from backend.app.core.credential_config import lock_credential_config

    async with _lock("state"):
        try:
            await lock_credential_config(db)
            current = await load(db)
            values = decide(current)
        except BaseException:
            await db.rollback()
            raise
        if values is None:
            await db.rollback()
            return current.generation
        generation = current.generation
        if set(values) - _BOOKKEEPING_KEYS:
            generation += 1
            values = {**values, K_GENERATION: str(generation)}
        to_delete = [key for key, value in values.items() if value is None]
        if to_delete:
            await db.execute(delete(Settings).where(Settings.key.in_(to_delete)))
        for key, value in values.items():
            if value is None:
                continue
            row = await db.scalar(select(Settings).where(Settings.key == key))
            if row is None:
                db.add(Settings(key=key, value=value))
            else:
                row.value = value
        await db.commit()
        return generation


async def write(db: AsyncSession, values: dict[str, str | None], *, expect: int | None = None) -> int:
    """Write ``values`` (``None`` deletes) and commit.

    ``expect`` is the generation the caller read before its network call; a
    different stored generation means somebody else wrote in between, and
    nothing is written. Returns the new generation.
    """

    def decide(current: Stored) -> dict[str, str | None]:
        if expect is not None and current.generation != expect:
            raise StateChanged
        return values

    return await update(db, decide)


async def clear_connection(db: AsyncSession, *, expect: int | None = None) -> None:
    await write(db, dict.fromkeys(_CONNECTION_KEYS + _DEVICE_KEYS), expect=expect)
    reset_cache()


async def take_connection(db: AsyncSession) -> Stored:
    """Disconnect: read the pair under the anchor, forget it, commit; return what was stored."""
    taken: list[Stored] = []

    def forget(current: Stored) -> dict[str, str | None]:
        taken.append(current)
        return dict.fromkeys(_CONNECTION_KEYS + _DEVICE_KEYS)

    await update(db, forget)
    reset_cache()
    return taken[0]


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class KotushkinError(Exception):
    """A refusal or failure the route turns into an answer.

    ``code`` is machine-read by the frontend; ``message`` is an English
    sentence translated at the API boundary."""

    def __init__(self, status: int, code: str, message: str, retry_after: int | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.retry_after = retry_after


def not_connected() -> KotushkinError:
    return KotushkinError(409, "kotushkin_not_connected", "Kotushkin is not connected.")


def reconnect_needed() -> KotushkinError:
    return KotushkinError(
        401, "kotushkin_reconnect", "The Kotushkin connection has ended. Connect BamDude to Kotushkin again."
    )


def unreachable() -> KotushkinError:
    return KotushkinError(502, "kotushkin_unreachable", "Kotushkin did not answer. Try again later.")


class _Unsent(Exception):
    """The request never reached Kotushkin (connect failed): safe to keep the refresh token."""


class _Lost(Exception):
    """The request may have reached Kotushkin but the answer did not come back."""


# ---------------------------------------------------------------------------
# HTTP client
# ---------------------------------------------------------------------------

_shared_http_client: httpx.AsyncClient | None = None


def set_shared_http_client(client: httpx.AsyncClient | None) -> None:
    """Tests inject a client with a mock transport here."""
    global _shared_http_client
    _shared_http_client = client


def _client() -> tuple[httpx.AsyncClient, bool]:
    if _shared_http_client is not None:
        return _shared_http_client, False
    # Tokens go only to the configured origin: no redirects, verified TLS.
    return httpx.AsyncClient(timeout=20.0, follow_redirects=False, verify=True), True


async def _send(method: str, path: str, **kwargs: Any) -> httpx.Response:
    client, owned = _client()
    headers = {"User-Agent": _USER_AGENT, "Accept": "application/json", **kwargs.pop("headers", {})}
    try:
        return await client.request(method, f"{api_base()}{path}", headers=headers, **kwargs)
    except (httpx.ConnectError, httpx.ConnectTimeout) as e:
        # Never log the exception text: it may carry the request.
        logger.warning("Kotushkin %s %s: not sent (%s)", method, path, type(e).__name__)
        raise _Unsent from None
    except httpx.HTTPError as e:
        logger.warning("Kotushkin %s %s: no answer (%s)", method, path, type(e).__name__)
        raise _Lost from None
    finally:
        if owned:
            await client.aclose()


def _json(resp: httpx.Response) -> dict[str, Any]:
    try:
        data = resp.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _form(values: dict[str, str]) -> dict[str, Any]:
    return {"data": values, "headers": {"Content-Type": "application/x-www-form-urlencoded"}}


async def request_device_code(instance_url: str | None, instance_label: str) -> dict[str, Any]:
    form = {"client_id": CLIENT_ID, "scope": SCOPE, "instance_label": instance_label[:60]}
    if instance_url:
        form["instance_url"] = instance_url[:200]
    try:
        resp = await _send("POST", "/oauth/device/code", **_form(form))
    except (_Unsent, _Lost):
        raise unreachable() from None
    data = _json(resp)
    if resp.status_code == 429:
        raise KotushkinError(
            429, "kotushkin_rate_limited", "Kotushkin asks to wait before the next connection attempt."
        )
    if resp.status_code >= 400 or not data.get("device_code") or not data.get("user_code"):
        logger.warning("Kotushkin device code refused: %s %s", resp.status_code, data.get("error"))
        raise KotushkinError(502, "kotushkin_refused", "Kotushkin refused to start the connection.")
    return data


async def poll_device_code(device_code: str) -> tuple[str, dict[str, Any] | None]:
    """One poll. Returns (``complete`` | ``authorization_pending`` | ``slow_down`` |
    ``access_denied`` | ``expired_token``, token response or None)."""
    form = {
        "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
        "device_code": device_code,
        "client_id": CLIENT_ID,
    }
    try:
        resp = await _send("POST", "/oauth/token", **_form(form))
    except (_Unsent, _Lost):
        # The device code is not one-use until approved; the next poll asks again.
        raise unreachable() from None
    data = _json(resp)
    if resp.status_code == 200 and data.get("access_token") and data.get("refresh_token"):
        return "complete", data
    error = str(data.get("error") or "")
    if error in ("authorization_pending", "slow_down", "access_denied"):
        return error, None
    if error in ("expired_token", "invalid_grant"):
        return "expired_token", None
    logger.warning("Kotushkin token poll: unexpected answer %s %s", resp.status_code, error)
    raise unreachable()


async def _refresh_request(refresh_token: str) -> dict[str, Any]:
    form = {"grant_type": "refresh_token", "refresh_token": refresh_token, "client_id": CLIENT_ID}
    resp = await _send("POST", "/oauth/token", **_form(form))  # _Unsent / _Lost propagate
    data = _json(resp)
    if resp.status_code == 200 and data.get("access_token") and data.get("refresh_token"):
        return data
    if resp.status_code == 400:
        raise reconnect_needed()
    # Any other answer: the token may or may not have been spent.
    raise _Lost


async def revoke(token: str) -> None:
    """Best effort; Kotushkin answers 200 whatever the token."""
    try:
        await _send("POST", "/oauth/revoke", **_form({"token": token, "client_id": CLIENT_ID}))
    except (_Unsent, _Lost):
        logger.info("Kotushkin revoke was not delivered")


def _expiry(data: dict[str, Any]) -> str:
    try:
        seconds = int(data.get("expires_in") or 3600)
    except (TypeError, ValueError):
        seconds = 3600
    return _iso(_now() + timedelta(seconds=max(60, seconds)))


async def store_new_connection(db: AsyncSession, data: dict[str, Any], *, expect: int) -> None:
    await write(
        db,
        {
            K_BASE: api_base(),
            K_ACCESS: str(data["access_token"]),
            K_REFRESH: str(data["refresh_token"]),
            K_EXPIRES: _expiry(data),
            K_CONNECTED_AT: _iso(_now()),
            K_REFRESH_CLAIMED: None,
            **dict.fromkeys(_DEVICE_KEYS),
        },
        expect=expect,
    )
    reset_cache()


# ---------------------------------------------------------------------------
# Single-flight refresh
# ---------------------------------------------------------------------------


async def usable_token(db: AsyncSession, *, rejected: str | None = None) -> str:
    """An access token to send, refreshing it first when needed.

    ``rejected`` is a token Kotushkin has just answered 401 to: a different
    stored token means another request already refreshed, so it is used as is.
    Only one refresh runs in this process (the ``refresh`` lock); across
    processes the claim does it — the refresh token is removed from storage
    in a committed write before it is sent, so it can never be sent twice.
    """
    stored = await load(db)
    await db.rollback()
    if stored.access_fresh() and stored.access != rejected:
        return stored.access  # type: ignore[return-value]
    async with _lock("refresh"):
        stored = await load(db)
        await db.rollback()
        if not stored.connected:
            raise not_connected()
        if stored.access_fresh() and stored.access != rejected:
            return stored.access  # type: ignore[return-value]
        if not stored.refresh:
            claimed = stored.refresh_claimed_at
            if claimed is not None and _now() - claimed < _REFRESH_CLAIM_TTL:
                raise KotushkinError(
                    503, "kotushkin_busy", "BamDude is renewing its Kotushkin key. Try again in a moment."
                )
            await clear_connection(db, expect=stored.generation)
            raise reconnect_needed()
        refresh_token = stored.refresh
        try:
            generation = await write(db, {K_REFRESH: None, K_REFRESH_CLAIMED: _iso(_now())}, expect=stored.generation)
        except StateChanged:
            raise KotushkinError(
                503, "kotushkin_busy", "BamDude is renewing its Kotushkin key. Try again in a moment."
            ) from None
        try:
            data = await _refresh_request(refresh_token)
        except _Unsent:
            # Never reached Kotushkin: the token is unspent, put it back.
            try:
                await write(db, {K_REFRESH: refresh_token, K_REFRESH_CLAIMED: None}, expect=generation)
            except StateChanged:
                pass
            raise unreachable() from None
        except _Lost:
            # It may have been spent; sending it again would disconnect the farm.
            await _forget_after_refresh(db, generation)
            raise reconnect_needed() from None
        except KotushkinError:
            await _forget_after_refresh(db, generation)
            raise
        try:
            await write(
                db,
                {
                    K_ACCESS: str(data["access_token"]),
                    K_REFRESH: str(data["refresh_token"]),
                    K_EXPIRES: _expiry(data),
                    K_REFRESH_CLAIMED: None,
                },
                expect=generation,
            )
        except StateChanged:
            # Disconnected while the refresh was in flight: drop the new pair.
            await revoke(str(data["refresh_token"]))
            raise not_connected() from None
        return str(data["access_token"])


async def _forget_after_refresh(db: AsyncSession, generation: int) -> None:
    try:
        await clear_connection(db, expect=generation)
    except StateChanged:
        pass


# ---------------------------------------------------------------------------
# Catalogue reads
# ---------------------------------------------------------------------------

_cache: OrderedDict[str, tuple[float, Any]] = OrderedDict()


def reset_cache() -> None:
    _cache.clear()


def _cached(key: str, ttl: float) -> Any | None:
    hit = _cache.get(key)
    if hit is None:
        return None
    if time.monotonic() - hit[0] > ttl:
        _cache.pop(key, None)
        return None
    _cache.move_to_end(key)
    return hit[1]


def _remember(key: str, value: Any) -> None:
    _cache[key] = (time.monotonic(), value)
    _cache.move_to_end(key)
    while len(_cache) > _CACHE_SIZE:
        _cache.popitem(last=False)


def _retry_after(resp: httpx.Response) -> int | None:
    value = resp.headers.get("Retry-After", "")
    return int(value) if value.isdigit() else None


async def _read(db: AsyncSession, path: str, params: dict[str, str]) -> dict[str, Any]:
    """GET a catalogue path; on 401 refresh once and repeat once."""
    token = await usable_token(db)
    for attempt in (1, 2):
        try:
            resp = await _send("GET", path, params=params, headers={"Authorization": f"Bearer {token}"})
        except (_Unsent, _Lost):
            raise unreachable() from None
        if resp.status_code == 401 and attempt == 1:
            token = await usable_token(db, rejected=token)
            continue
        return _answer(resp)
    raise reconnect_needed()


def _answer(resp: httpx.Response) -> dict[str, Any]:
    data = _json(resp)
    if resp.status_code == 200:
        return data
    if resp.status_code == 401:
        raise reconnect_needed()
    if resp.status_code == 403:
        code = data.get("code")
        if code == "pending":
            raise KotushkinError(
                403, "kotushkin_pending", "Kotushkin has not approved this connection yet. Try again later."
            )
        if code == "blocked":
            raise KotushkinError(
                403,
                "kotushkin_blocked",
                "Kotushkin has blocked this connection. Contact Kotushkin support to restore it.",
            )
        raise KotushkinError(403, "kotushkin_forbidden", "Kotushkin refused this request.")
    if resp.status_code == 429:
        raise KotushkinError(
            429,
            "kotushkin_rate_limited",
            "The Kotushkin request limit is reached. Try again later.",
            retry_after=_retry_after(resp),
        )
    if resp.status_code == 400:
        raise KotushkinError(400, "kotushkin_bad_request", "Kotushkin could not read this request.")
    raise unreachable()


_SEARCH_FILTERS = ("materials", "colors", "brands", "weights", "diameters")


async def search(db: AsyncSession, q: str, filters: dict[str, str], page: int) -> dict[str, Any]:
    params = {"q": q} if q else {}
    params.update({key: value for key, value in filters.items() if key in _SEARCH_FILTERS and value})
    if not params:
        raise KotushkinError(400, "kotushkin_query_required", "Enter a filament to search for.")
    params["page"] = str(page)
    params["size"] = "20"
    key = "search:" + json.dumps(params, sort_keys=True)
    hit = _cached(key, _SEARCH_TTL)
    if hit is not None:
        return hit
    data = await _read(db, "/api/v1/products", params)
    result = {
        "total": _int(data.get("total")),
        "page": _int(data.get("page")),
        "items": [entry for entry in (_search_item(i) for i in _list(data.get("items"))) if entry],
    }
    _remember(key, result)
    return result


def item_id_from_path(path: Any) -> int | None:
    match = re.fullmatch(r"/p/([0-9]{1,18})(?:-[^/]*)?", str(path or ""))
    return int(match.group(1)) if match else None


def _search_item(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    item_id = item_id_from_path(raw.get("path"))
    if item_id is None:
        return None
    return {
        "id": item_id,
        "title": _str(raw.get("title")),
        "brand": _str(raw.get("brand")),
        "material": _str(raw.get("material")),
        "color": _colour(raw.get("color_label") or raw.get("color")),
        "weight_g": _int(raw.get("weight_g")),
        "diameter": _str(raw.get("diameter")),
        "shops": _int(raw.get("grouped")) or 1,
        "url": _absolute(raw.get("path")),
    }


async def item(db: AsyncSession, item_id: int) -> dict[str, Any]:
    """Prices of one filament kind. Spends one of the 5 kind places."""
    key = f"item:{item_id}"
    hit = _cached(key, _ITEM_TTL)
    if hit is not None:
        return hit
    reserved = await _reserve_kind(db, item_id)
    try:
        data = await _read(db, "/api/v1/item", {"id": str(item_id)})
    except KotushkinError as e:
        if e.code == "kotushkin_forbidden":
            await _mark_items(db, refused=True, release=item_id if reserved else None)
            raise _items_limit() from None
        if reserved:
            # Kotushkin counts a kind it answered. An answer lost on the way may have been counted all the same;
            # the local list then runs one short, and Kotushkin's own refusal of a sixth sets the backoff.
            await _mark_items(db, release=item_id)
        raise
    await _mark_items(db, item_id)
    result = _item_answer(item_id, data)
    _remember(key, result)
    return result


def _items_limit() -> KotushkinError:
    return KotushkinError(
        403,
        "kotushkin_items_limit",
        "Prices are available for 5 filament kinds a week. A kind frees its place 7 days after it was last opened.",
    )


def _seen_json(seen: dict[int, datetime]) -> str:
    return json.dumps({str(k): _iso(v) for k, v in seen.items()}, sort_keys=True)


async def _reserve_kind(db: AsyncSession, item_id: int) -> bool:
    """Take one of the week's places for ``item_id`` before it is asked for; False when it already holds one.

    Decided in one write under the anchor, so two people opening two new kinds at once never send Kotushkin a
    sixth: Kotushkin blocks an account that keeps asking past its limit."""
    reserved: list[bool] = []

    def take(current: Stored) -> dict[str, str | None] | None:
        if not current.connected:
            raise not_connected()
        seen = current.items_seen()
        if item_id in seen:
            return None
        if len(seen) >= ITEMS_MAX or current.limit_refused_recently():
            raise _items_limit()
        seen[item_id] = _now()
        reserved.append(True)
        return {K_ITEMS: _seen_json(seen)}

    await update(db, take)
    return bool(reserved)


async def _mark_items(
    db: AsyncSession, item_id: int | None = None, *, refused: bool = False, release: int | None = None
) -> None:
    """``item_id`` was answered now, ``release`` gives its place back, ``refused`` starts the backoff after
    Kotushkin refused a new kind."""

    def mark(current: Stored) -> dict[str, str | None] | None:
        seen = current.items_seen()
        values: dict[str, str | None] = {}
        if item_id is not None:
            seen[item_id] = _now()
        if release is not None:
            seen.pop(release, None)
        if item_id is not None or release is not None:
            values[K_ITEMS] = _seen_json(seen)
        if refused:
            values[K_LIMIT_AT] = _iso(_now())
        return values or None

    await update(db, mark)


def items_usage(stored: Stored) -> dict[str, Any]:
    seen = stored.items_seen()
    frees = min(seen.values()) + ITEMS_WINDOW if len(seen) >= ITEMS_MAX else None
    return {"used": len(seen), "max": ITEMS_MAX, "ids": sorted(seen), "next_free_at": frees}


def _item_answer(item_id: int, data: dict[str, Any]) -> dict[str, Any]:
    head = data.get("item") if isinstance(data.get("item"), dict) else {}
    offers = []
    for raw in _list(data.get("offers")):
        if not isinstance(raw, dict):
            continue
        offers.append(
            {
                "shop": _str(raw.get("shop")),
                "title": _str(raw.get("title")),
                "price": _num(raw.get("price")),
                "old_price": _num(raw.get("old_price")),
                "per_kg": _num(raw.get("per_kg")),
                "in_stock": bool(raw.get("in_stock")),
                "url": _absolute(raw.get("buy") or raw.get("url")),
            }
        )
    offers.sort(key=lambda o: (not o["in_stock"], o["price"] if o["price"] is not None else float("inf")))
    stats = data.get("history_stats") if isinstance(data.get("history_stats"), dict) else {}
    return {
        "id": item_id,
        "title": _str(head.get("title")),
        "brand": _str(head.get("brand")),
        "material": _str(head.get("material")),
        "color": _colour(head.get("color_label") or head.get("color")),
        "weight_g": _int(head.get("weight_g")),
        "url": _absolute(head.get("path")) or f"{api_base()}/p/{item_id}",
        "price": _num(head.get("price")),
        "per_kg": _num(head.get("per_kg")),
        "in_stock": bool(head.get("in_stock")),
        "price_min": _num(stats.get("min")),
        "price_max": _num(stats.get("max")),
        "offers": offers,
    }


def _absolute(value: Any) -> str | None:
    """Kotushkin links are site-relative; only http(s) links are passed on."""
    if not isinstance(value, str) or not value:
        return None
    url = urljoin(api_base() + "/", value)
    return url if urlsplit(url).scheme in ("http", "https") else None


def _colour(value: Any) -> str | None:
    """Kotushkin's search labels start with a colour emoji; BamDude shows the name only."""
    text = re.sub(r"^[^\w]+", "", str(value or ""))
    return text or None


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _str(value: Any) -> str | None:
    return str(value) if value not in (None, "") else None


def _int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _num(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None
