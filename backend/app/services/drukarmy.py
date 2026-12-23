"""DrukArmy client: connecting an account, asking whose it is, reading print requests.

DrukArmy (https://drukarmy.org.ua) is a Ukrainian volunteer 3D-printing community. BamDude is a
public client of its OAuth 2.0 device authorization grant (RFC 8628): no secret, no redirect URL.
The person approves a code in their DrukArmy account, and BamDude polls until the tokens arrive.

What this module knows of DrukArmy's rules; what to do about them is
``services/drukarmy_connection``'s:

- An access token lives 15 minutes. A refresh token is one-use, and a used one presented again
  closes the whole connection. The connection itself lasts 90 days from the pairing, which no
  answer says (``CONNECTION_LIFETIME``); a refresh does not extend it.
- The scopes are judged by the first poll, not by the device code request.
- ``GET /api/verify`` answers 401 for an expired or revoked token and 404 for one it does not
  know: both mean "not with this token".
- The requests answer 404 for everything they refuse: a token they do not know, a missing scope, an
  account without a maker role, a request that is gone. ``GET /api/oauth/me`` tells the first two
  apart: it checks no scope and no role.
- Pictures and files are presigned storage links, signed anew in every answer, or an address of
  DrukArmy's own file door, which wants a person signed in to its site: no token of ours opens it.
- Revoking by the refresh token closes the connection for every BamDude that shares it (DrukArmy
  keeps one per application and account); revoking by an access token closes that pair only.

No answer body, token or httpx exception text is logged: an exception can carry the request.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
from typing import Any
from urllib.parse import urlsplit

import httpx

from backend.app.core.config import APP_VERSION

logger = logging.getLogger(__name__)

API_BASE = "https://api.drukarmy.org.ua"
# BamDude's own public client, registered by DrukArmy. Not a secret: it is shown to anyone who connects.
CLIENT_ID = "4326d729-09fe-47c4-8661-41cff8ab73ac"
# Only what BamDude does today: the person reads this on DrukArmy's consent screen.
_REQUESTS_SCOPE = "read:requests"
SCOPE = f"user {_REQUESTS_SCOPE}"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
# DrukArmy's Cloudflare lets a client past its browser check by this name: it must start with "BamDude/".
USER_AGENT = f"BamDude/{APP_VERSION}"
TIMEOUT = 15.0

# DrukArmy's ``OAUTH_REFRESH_TOKEN_TTL``, counted from the pairing. A hint for the person only:
# whether the connection still works is decided by DrukArmy's answer to a refresh.
CONNECTION_LIFETIME = timedelta(days=90)

DEFAULT_INTERVAL = 5
_DEFAULT_CODE_TTL = 900
_DEFAULT_TOKEN_TTL = 900
# The width of the columns these are stored in (m321); a longer value is not one we can keep.
_MAX_SECRET = 255
_MAX_USER_CODE = 64
_MAX_URI = 500

MAX_PICTURE_BYTES = 10 * 1024 * 1024
_STORAGE_HOST = ".digitaloceanspaces.com"

_ERROR_CODE = re.compile(r"[a-z_]{1,40}")


class PairingState(StrEnum):
    PENDING = "authorization_pending"
    SLOW_DOWN = "slow_down"
    DENIED = "access_denied"
    EXPIRED = "expired_token"
    BAD_SCOPE = "invalid_scope"
    COMPLETE = "complete"


# DrukArmy says ``invalid_grant`` for a code that is expired, used or unknown.
_POLL_STATES = {
    "authorization_pending": PairingState.PENDING,
    "slow_down": PairingState.SLOW_DOWN,
    "access_denied": PairingState.DENIED,
    "expired_token": PairingState.EXPIRED,
    "invalid_grant": PairingState.EXPIRED,
    "invalid_scope": PairingState.BAD_SCOPE,
}


class DrukArmyError(Exception):
    """No answer, or one that says nothing usable. The message is safe to log."""


class ClientRejected(DrukArmyError):
    """DrukArmy does not accept BamDude itself (unknown or switched off)."""


class GrantEnded(DrukArmyError):
    """A refresh was refused: the connection is over."""


class TokenRejected(DrukArmyError):
    """A resource was asked with an access token DrukArmy does not accept."""


class RefusedFor(StrEnum):
    SCOPE = "scope"  # the connection was made without the right to read requests
    NO_ACCESS = "no_access"  # the account has no maker role there
    GONE = "gone"  # this request is not shown to the account, or not any more
    PRINTER = "user_printer_missing"  # the DrukArmy profile names no printer
    COUNTRY = "user_country_missing"


class RequestsRefused(DrukArmyError):
    """DrukArmy does not show its requests, with a reason the person can act on."""

    def __init__(self, call: str, reason: RefusedFor):
        super().__init__(f"{call}: refused ({reason})")
        self.reason = reason


@dataclass(frozen=True)
class Pairing:
    device_code: str = field(repr=False)
    user_code: str
    uri: str
    expires_in: int
    interval: int


@dataclass(frozen=True)
class Tokens:
    access: str = field(repr=False)
    refresh: str = field(repr=False)
    expires_in: int


@dataclass(frozen=True)
class Identity:
    code: str | None
    nickname: str | None


_shared_http_client: httpx.AsyncClient | None = None


def set_shared_http_client(client: httpx.AsyncClient | None) -> None:
    """Register the app's shared ``httpx.AsyncClient`` (``main.lifespan``)."""
    global _shared_http_client
    _shared_http_client = client


# A failure is named by its call, not by the path: the log's redaction takes what follows "token:".
async def _send(
    call: str,
    method: str,
    path: str,
    *,
    form: dict[str, str] | None = None,
    params: dict[str, str] | None = None,
    token: str | None = None,
) -> httpx.Response:
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    client = _shared_http_client or httpx.AsyncClient()
    try:
        return await client.request(
            method,
            f"{API_BASE}{path}",
            data=form,
            params=params,
            headers=headers,
            timeout=TIMEOUT,
            follow_redirects=False,
        )
    except httpx.HTTPError as e:
        raise DrukArmyError(f"{call}: no answer ({type(e).__name__})") from None
    finally:
        if client is not _shared_http_client:
            await client.aclose()


def _body(resp: httpx.Response) -> dict[str, Any]:
    try:
        body = resp.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _error(resp: httpx.Response) -> dict[str, Any]:
    error = _body(resp).get("error")
    return error if isinstance(error, dict) else {}


def _code(resp: httpx.Response) -> str | None:
    code = _error(resp).get("code")
    return code if isinstance(code, str) and _ERROR_CODE.fullmatch(code) else None


def _failure(call: str, resp: httpx.Response) -> DrukArmyError:
    """What an answer that is none of the expected ones says about us or about them."""
    if resp.status_code == 422:
        fields = _error(resp).get("fields")
        if isinstance(fields, dict) and "client_id" in fields:
            return ClientRejected(f"{call}: DrukArmy does not accept the BamDude client")
    return DrukArmyError(f"{call}: answered {resp.status_code} ({_code(resp) or 'no code'})")


def _text(value: object, limit: int) -> str | None:
    return value if isinstance(value, str) and 0 < len(value) <= limit else None


def _seconds(value: object, default: int) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else default


def _tokens(call: str, resp: httpx.Response) -> Tokens:
    body = _body(resp)
    access, refresh = _text(body.get("access_token"), _MAX_SECRET), _text(body.get("refresh_token"), _MAX_SECRET)
    if not access or not refresh:
        raise DrukArmyError(f"{call}: answered without both tokens")
    return Tokens(access, refresh, _seconds(body.get("expires_in"), _DEFAULT_TOKEN_TTL))


async def request_pairing() -> Pairing:
    """Ask for a code. The link is the one with the code in it, when DrukArmy gives it."""
    call = "device code"
    resp = await _send(call, "POST", "/api/oauth/device/code", form={"client_id": CLIENT_ID, "scope": SCOPE})
    if resp.status_code != 200:
        raise _failure(call, resp)
    body = _body(resp)
    device_code = _text(body.get("device_code"), _MAX_SECRET)
    user_code = _text(body.get("user_code"), _MAX_USER_CODE)
    uri = _text(body.get("verification_uri_complete") or body.get("verification_uri"), _MAX_URI)
    # The link becomes a button the person presses.
    if not device_code or not user_code or not uri or not uri.startswith("https://"):
        raise DrukArmyError(f"{call}: answered without a usable code and link")
    return Pairing(
        device_code=device_code,
        user_code=user_code,
        uri=uri,
        expires_in=_seconds(body.get("expires_in"), _DEFAULT_CODE_TTL),
        interval=_seconds(body.get("interval"), DEFAULT_INTERVAL),
    )


async def poll(device_code: str) -> tuple[PairingState, Tokens | None]:
    """Ask once whether the code was approved; the tokens come with COMPLETE only."""
    call = "poll"
    resp = await _send(
        call,
        "POST",
        "/api/oauth/token",
        form={"grant_type": DEVICE_GRANT, "device_code": device_code, "client_id": CLIENT_ID},
    )
    if resp.status_code == 200:
        return PairingState.COMPLETE, _tokens(call, resp)
    state = _POLL_STATES.get(_code(resp) or "") if resp.status_code == 400 else None
    if state is None:
        raise _failure(call, resp)
    return state, None


async def refresh(refresh_token: str) -> Tokens:
    """Spend a refresh token on a new pair."""
    call = "refresh"
    resp = await _send(
        call,
        "POST",
        "/api/oauth/token",
        form={"grant_type": "refresh_token", "refresh_token": refresh_token, "client_id": CLIENT_ID},
    )
    if resp.status_code == 200:
        return _tokens(call, resp)
    if resp.status_code == 400 and _code(resp) in ("invalid_grant", "invalid_scope"):
        raise GrantEnded(f"{call}: {_code(resp)}")
    raise _failure(call, resp)


async def identity(access_token: str) -> Identity:
    """Whose account the token is. A person may have no nickname."""
    call = "identity"
    resp = await _send(call, "GET", "/api/verify", token=access_token)
    if resp.status_code in (401, 404):
        raise TokenRejected(f"{call}: answered {resp.status_code}")
    if resp.status_code != 200:
        raise _failure(call, resp)
    user = _body(resp).get("user")
    if not isinstance(user, dict):
        raise DrukArmyError(f"{call}: answered without a user")
    return Identity(code=_name(user.get("code")), nickname=_name(user.get("nickname")))


def _name(value: object) -> str | None:
    return value.strip()[:_MAX_SECRET] or None if isinstance(value, str) else None


# --- Print requests ----------------------------------------------------------


async def requests_page(access_token: str, params: dict[str, str]) -> dict[str, Any]:
    return await _read_requests("requests", "/api/requests", access_token, params)


async def requests_filters(access_token: str, params: dict[str, str]) -> dict[str, Any]:
    return await _read_requests("request filters", "/api/requests/available_params/print", access_token, params)


async def requests_counts(access_token: str, params: dict[str, str]) -> dict[str, Any]:
    return await _read_requests("request counts", "/api/requests/scope_counts/print", access_token, params)


async def print_request(access_token: str, request_id: int) -> dict[str, Any]:
    """One request. The answer holds the recipient's ``address``: it must go no further than the caller."""
    return await _read_requests("request", f"/api/requests/{request_id}", access_token, not_found=RefusedFor.GONE)


async def _read_requests(
    call: str,
    path: str,
    access_token: str,
    params: dict[str, str] | None = None,
    *,
    not_found: RefusedFor = RefusedFor.NO_ACCESS,
) -> dict[str, Any]:
    resp = await _send(call, "GET", path, params=params, token=access_token)
    if resp.status_code == 200:
        body = _body(resp)
        if not body:
            raise DrukArmyError(f"{call}: answered with nothing usable")
        return body
    if resp.status_code == 401:
        raise TokenRejected(f"{call}: answered 401")
    if resp.status_code == 404:
        raise RequestsRefused(call, not_found if await _may_read_requests(access_token) else RefusedFor.SCOPE)
    if resp.status_code == 422:
        for reason in (RefusedFor.PRINTER, RefusedFor.COUNTRY):
            if reason in _field_codes(resp):
                raise RequestsRefused(call, reason)
    raise _failure(call, resp)


async def _may_read_requests(access_token: str) -> bool:
    """Whether a live token holds the scope; TokenRejected for one that is not live."""
    call = "scope"
    resp = await _send(call, "GET", "/api/oauth/me", token=access_token)
    if resp.status_code in (401, 404):
        raise TokenRejected(f"{call}: answered {resp.status_code}")
    scope = _body(resp).get("scope")
    if resp.status_code != 200 or not isinstance(scope, str):
        raise _failure(call, resp)
    return _REQUESTS_SCOPE in scope.split()


def _field_codes(resp: httpx.Response) -> set[str]:
    fields = _error(resp).get("fields")
    entries = [e for value in fields.values() if isinstance(value, list) for e in value] if _is_dict(fields) else []
    return {e["code"] for e in entries if _is_dict(e) and isinstance(e.get("code"), str)}


def _is_dict(value: object) -> bool:
    return isinstance(value, dict)


def _https_host(url: object) -> str:
    """The host of a plain https link; empty for anything else."""
    if not isinstance(url, str):
        return ""
    try:
        parts = urlsplit(url)
        plain = parts.scheme == "https" and parts.port in (None, 443) and parts.username is None
    except ValueError:
        return ""
    return (parts.hostname or "") if plain else ""


def is_storage_link(url: object) -> bool:
    """Whether this link opens DrukArmy's storage by itself."""
    return _https_host(url).endswith(_STORAGE_HOST)


def is_file_link(url: object) -> bool:
    """Whether this is DrukArmy's own file, for a person's browser: its storage or its file door."""
    return is_storage_link(url) or _https_host(url) == urlsplit(API_BASE).hostname


async def download_picture(url: str) -> bytes:
    """A picture by the storage link an answer gave. No token goes with it, no redirect is followed."""
    call = "picture"
    client = _shared_http_client or httpx.AsyncClient()
    try:
        if not is_storage_link(url):
            raise DrukArmyError(f"{call}: not DrukArmy's storage")
        async with client.stream(
            "GET", url, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT, follow_redirects=False
        ) as resp:
            if resp.status_code != 200:
                raise DrukArmyError(f"{call}: answered {resp.status_code}")
            data = bytearray()
            async for chunk in resp.aiter_bytes():
                data += chunk
                if len(data) > MAX_PICTURE_BYTES:
                    raise DrukArmyError(f"{call}: too large")
            return bytes(data)
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        raise DrukArmyError(f"{call}: no answer ({type(e).__name__})") from None
    finally:
        if client is not _shared_http_client:
            await client.aclose()


async def revoke(token: str) -> bool:
    """Close a connection (by its refresh token) or one pair (by its access token). True only
    when DrukArmy confirmed it."""
    call = "revoke"
    try:
        resp = await _send(call, "POST", "/api/oauth/revoke", form={"token": token, "client_id": CLIENT_ID})
    except DrukArmyError as e:
        logger.info("DrukArmy: could not revoke: %s", e)
        return False
    if resp.status_code != 200:
        logger.info("DrukArmy: could not revoke: %s", _failure(call, resp))
        return False
    return True
