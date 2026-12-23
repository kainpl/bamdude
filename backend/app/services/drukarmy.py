"""DrukArmy client: connecting an account and asking whose it is.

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

import httpx

from backend.app.core.config import APP_VERSION

logger = logging.getLogger(__name__)

API_BASE = "https://api.drukarmy.org.ua"
# BamDude's own public client, registered by DrukArmy. Not a secret: it is shown to anyone who connects.
CLIENT_ID = "4326d729-09fe-47c4-8661-41cff8ab73ac"
# Only what BamDude does today: the person reads this on DrukArmy's consent screen.
SCOPE = "user"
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
async def _send(call: str, method: str, path: str, *, form: dict[str, str] | None = None, token: str | None = None):
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    client = _shared_http_client or httpx.AsyncClient()
    try:
        return await client.request(
            method, f"{API_BASE}{path}", data=form, headers=headers, timeout=TIMEOUT, follow_redirects=False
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
