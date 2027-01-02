"""DrukArmy client: connecting an account, asking whose it is, reading print requests, taking them,
showing a test print, reporting what was shipped.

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
- A "manage" scope lets in to what the "read" one of the same resource does.
- Taking a request twice makes two takes. ``AnswerLost`` is the only failure after which a take may
  exist; whoever gets it reads the person's takes before sending another.
- A report of a parcel is as little repeatable as a take. Its waybill lives in two places there: the
  report's own number and a list of numbers. A number in either is taken for every report of the
  request, and a saved number of the report comes back into its list.
- A file of a test print is kept under the name it came with, and only ever added. A new one sends the
  take back to its curator: an accepted take as well, and the check its person has passed is taken away.
- Pictures and files are presigned storage links, signed anew in every answer, or an address of
  DrukArmy's own file door, which wants a person signed in to its site: no token of ours opens it.
- Revoking by the refresh token closes the connection for every BamDude that shares it (DrukArmy
  keeps one per application and account); revoking by an access token closes that pair only.

No answer body, token or httpx exception text is logged: an exception can carry the request.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import AsyncIterator, Iterable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
from pathlib import Path
from typing import IO, Any
from urllib.parse import quote, urlsplit

import httpx

from backend.app.core.config import APP_VERSION

logger = logging.getLogger(__name__)

API_BASE = "https://api.drukarmy.org.ua"
SITE = "https://app.drukarmy.org.ua"
# BamDude's own public client, registered by DrukArmy. Not a secret: it is shown to anyone who connects.
CLIENT_ID = "4326d729-09fe-47c4-8661-41cff8ab73ac"
# Only what BamDude does today: the person reads this on DrukArmy's consent screen.
_READ_REQUESTS = "read:requests"
_TAKE_REQUESTS = "manage:requests"
SCOPE = f"user {_READ_REQUESTS} {_TAKE_REQUESTS}"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
# DrukArmy's Cloudflare lets a client past its browser check by this name: it must start with "BamDude/".
USER_AGENT = f"BamDude/{APP_VERSION}"
TIMEOUT = 15.0
# A report carries up to ten photos, a test print a video, over a farm's line.
_REPORT_TIMEOUT = httpx.Timeout(300.0, connect=TIMEOUT, pool=TIMEOUT)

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
_FILE_CHUNK = 1024 * 1024
# Their largest page of takes and files, and more pages than any list of files has.
_PER_PAGE = 50
_MAX_PAGES = 100
_STORAGE_HOST = ".digitaloceanspaces.com"
_MAX_SAID = 300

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


class TooLarge(DrukArmyError):
    """A file with more bytes than were allowed."""


class TokenRejected(DrukArmyError):
    """A resource was asked with an access token DrukArmy does not accept."""


class AnswerLost(DrukArmyError):
    """The call was sent and its answer did not come: it may have been carried out."""


class RefusedFor(StrEnum):
    SCOPE = "scope"  # the connection was made without the right to read requests
    TAKE_SCOPE = "take_scope"  # ... or without the right to take them
    NO_ACCESS = "no_access"  # the account has no maker role there
    GONE = "gone"  # this request is not shown to the account, or not any more
    PRINTER = "user_printer_missing"  # the DrukArmy profile names no printer
    COUNTRY = "user_country_missing"
    FULL = "full"  # others have taken all of it
    PRINTER_SIZE = "printer_size"  # the product is larger than the printers of the profile
    LIMIT = "limit"  # too many requests taken at once
    NOT_ALLOWED = "not_allowed"  # shown to the account, which may not take it
    CHANGE = "change"  # a number of a take it does not accept
    WAYBILL_TAKEN = "waybill_taken"  # another parcel of the same request has this number
    REPORT = "report"  # anything else in a report it does not accept
    SAMPLE = "sample"  # a file of a test print, or what is said of it


class RequestsRefused(DrukArmyError):
    """DrukArmy does not show or give its requests, with a reason the person can act on. ``said`` –
    its own words about what was sent, for the person only: they are no part of the message, which is logged."""

    def __init__(self, call: str, reason: RefusedFor, said: str | None = None):
        super().__init__(f"{call}: refused ({reason})")
        self.reason = reason
        self.said = said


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
class Waybill:
    entry: str  # its id in the report's list of numbers
    number: str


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
    files: Sequence[tuple[str, tuple[str, IO[bytes], str]]] | None = None,
    timeout: float | httpx.Timeout = TIMEOUT,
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
            files=files,
            params=params,
            headers=headers,
            timeout=timeout,
            follow_redirects=False,
        )
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as e:
        raise DrukArmyError(f"{call}: not sent ({type(e).__name__})") from None
    except httpx.HTTPError as e:
        raise AnswerLost(f"{call}: no answer ({type(e).__name__})") from None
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
    if resp.status_code == 404 or _code(resp) == "insufficient_scope":
        raise RequestsRefused(call, not_found if await _holds(access_token, _READ_REQUESTS) else RefusedFor.SCOPE)
    if resp.status_code == 422:
        for reason in (RefusedFor.PRINTER, RefusedFor.COUNTRY):
            if reason in _field_codes(resp):
                raise RequestsRefused(call, reason)
    raise _failure(call, resp)


async def _holds(access_token: str, scope: str) -> bool:
    """Whether a live token holds the scope; TokenRejected for one that is not live."""
    call = "scope"
    resp = await _send(call, "GET", "/api/oauth/me", token=access_token)
    if resp.status_code in (401, 404):
        raise TokenRejected(f"{call}: answered {resp.status_code}")
    held = _body(resp).get("scope")
    if resp.status_code != 200 or not isinstance(held, str):
        raise _failure(call, resp)
    return bool({scope, scope.replace("read:", "manage:")} & set(held.split()))


def _field_errors(resp: httpx.Response) -> list[dict[str, Any]]:
    fields = _error(resp).get("fields")
    entries = [e for value in fields.values() if isinstance(value, list) for e in value] if _is_dict(fields) else []
    return [e for e in entries if _is_dict(e)]


def _field_codes(resp: httpx.Response) -> set[str]:
    return {e["code"] for e in _field_errors(resp) if isinstance(e.get("code"), str)}


def _said(resp: httpx.Response) -> str | None:
    """Their own words about what is wrong."""
    for error in (*_field_errors(resp), _error(resp)):
        message = error.get("message")
        if isinstance(message, str) and message.strip():
            return message[:_MAX_SAID]
    return None


def _is_dict(value: object) -> bool:
    return isinstance(value, dict)


# --- Takes ---------------------------------------------------------------------


async def take(access_token: str, request_id: int, quantity: int) -> int:
    """Take so many of a request; the take's number. Everything else about it is read afterwards.

    Sent once. ``AnswerLost`` means that a take may exist: the caller looks for it before it sends
    another."""
    call = "take"
    resp = await _send(
        call,
        "POST",
        "/api/fulfillment_requests",
        form={"request_id": str(request_id), "reserved_quantity": str(quantity)},
        token=access_token,
    )
    if resp.is_success:
        number = _body(resp).get("id")
        if isinstance(number, bool) or not isinstance(number, int):
            raise AnswerLost(f"{call}: answered {resp.status_code} without a number")
        return number
    if resp.is_server_error:
        raise AnswerLost(f"{call}: answered {resp.status_code}")
    if resp.status_code == 401:
        raise TokenRejected(f"{call}: answered 401")
    if resp.status_code == 422:
        raise RequestsRefused(call, _TAKE_REFUSALS.get(_code(resp) or "", RefusedFor.LIMIT))
    if resp.status_code == 404 or _code(resp) == "insufficient_scope":
        try:
            reason = await _why_not_taken(access_token, request_id)
        except AnswerLost as e:  # the take was refused: this answer is only about why
            raise DrukArmyError(f"{call}: refused, and the reason was not read ({e})") from None
        raise RequestsRefused(call, reason)
    raise _failure(call, resp)


_TAKE_REFUSALS = {"total_fulfilled": RefusedFor.FULL, "printer_size_error": RefusedFor.PRINTER_SIZE}


async def _why_not_taken(access_token: str, request_id: int) -> RefusedFor:
    """One 404 stands for all of them, so the request is looked at again."""
    if not await _holds(access_token, _TAKE_REQUESTS):
        return RefusedFor.TAKE_SCOPE
    try:
        card = await print_request(access_token, request_id)
    except RequestsRefused as e:
        return e.reason
    reserved, wanted = card.get("reserved"), card.get("quantity")
    full = isinstance(reserved, int) and isinstance(wanted, int) and reserved >= wanted
    return RefusedFor.FULL if full else RefusedFor.NOT_ALLOWED


async def refuse(access_token: str, take_id: int, *, archive: bool = False) -> None:
    """Give back what is not shipped of a take, and put it into their archive if it is ``archive``. One that
    is over already is ``GONE``, like one that is not this person's: the take itself tells them apart, and an
    ``AnswerLost`` from what was done."""
    call = "refusal"
    form = {"archived": "true"} if archive else None
    resp = await _send(call, "POST", f"/api/fulfillment_requests/{take_id}/cancel", form=form, token=access_token)
    await _written(call, resp, access_token)


async def _written(call: str, resp: httpx.Response, access_token: str) -> None:
    """What the answer to a write on a take says; nothing – it was carried out."""
    if resp.is_success:
        return
    if resp.is_server_error:
        raise AnswerLost(f"{call}: answered {resp.status_code}")
    if resp.status_code == 401:
        raise TokenRejected(f"{call}: answered 401")
    if resp.status_code == 404 or _code(resp) == "insufficient_scope":
        held = await _holds(access_token, _TAKE_REQUESTS)
        raise RequestsRefused(call, RefusedFor.GONE if held else RefusedFor.TAKE_SCOPE)
    raise _failure(call, resp)


async def change(
    access_token: str,
    take_id: int,
    *,
    reserved: int | None = None,
    printed: int | None = None,
    archived: bool | None = None,
    touch: bool = False,
    minutes: int | None = None,
    comment: str | None = None,
) -> None:
    """Set a take's numbers; ``touch`` says only that it is still in work. ``minutes`` and ``comment`` are of
    its test print, and "" empties the comment. What is set is whole, so a second time does nothing more.
    What became of the take is read afterwards: DrukArmy may close it or open it again by what it is sent,
    and an ``AnswerLost`` may have been carried out."""
    call = "change"
    said = {"reserved": reserved, "printed": printed, "archived": archived, "touch": touch or None}
    form = {name: str(value).lower() for name, value in said.items() if value is not None}
    of_sample = {"time_to_print": minutes, "quality_check_comment": comment}
    form |= {name: str(value) for name, value in of_sample.items() if value is not None}
    resp = await _send(call, "PUT", f"/api/fulfillment_requests/{take_id}", form=form, token=access_token)
    if resp.status_code == 422:
        if minutes is not None or comment is not None:
            raise RequestsRefused(call, RefusedFor.SAMPLE, _said(resp))
        raise RequestsRefused(call, RefusedFor.CHANGE)
    await _written(call, resp, access_token)


async def attach(access_token: str, take_id: int, file: Path, *, content_type: str) -> None:
    """Add a file to a take's test print, under its own name: that is how it is found there afterwards.

    Sent once. ``AnswerLost`` means that it may be there: the caller reads the take before it sends it
    again. ``OSError`` – it could not be opened, and nothing was sent."""
    call = "sending a test print"
    form = {"record_type": "FulfillmentRequest", "record_id": str(take_id), "name": "quality_checks"}
    (opened,) = await asyncio.to_thread(_opened, [file])
    try:
        resp = await _send(
            call,
            "POST",
            "/api/attachments",
            form=form,
            files=[("file", (file.name, opened, content_type))],
            token=access_token,
            timeout=_REPORT_TIMEOUT,
        )
    finally:
        opened.close()
    await _given(call, resp, access_token, RefusedFor.SAMPLE)


async def takes(
    access_token: str, *, request_id: int | None = None, archived: bool | None = None, pages: int | None = None
) -> list[dict[str, Any]]:
    """The person's takes, the newest first; ``archived`` None – those in their archive too. ``pages`` –
    how many pages of fifty at most."""
    params = {} if request_id is None else {"request_id": str(request_id)}
    if archived is not None:
        params["archived"] = str(archived).lower()
    return await _every_page("takes", "/api/fulfillment_requests", access_token, params, pages=pages)


async def take_by_id(access_token: str, take_id: int) -> dict[str, Any]:
    """One take of this person. ``address`` and ``customer_address`` in it go no further than the caller."""
    return await _read_requests(
        "one take", f"/api/fulfillment_requests/{take_id}", access_token, not_found=RefusedFor.GONE
    )


async def restore(access_token: str, take_id: int) -> None:
    """Bring a cancelled take back, with as many taken as were shipped. One that is not cancelled is
    ``GONE``, like one that is not this person's."""
    call = "restoring"
    resp = await _send(call, "POST", f"/api/fulfillment_requests/{take_id}/restore", token=access_token)
    await _written(call, resp, access_token)


# --- Parcels -------------------------------------------------------------------


async def send_report(
    access_token: str,
    take_id: int,
    *,
    quantity: int,
    method: str,
    waybill: str | None,
    comment: str | None,
    photos: Sequence[Path],
) -> int:
    """Report a parcel with its photos; the report's number.

    Sent once. ``AnswerLost`` means that it may be there: the caller reads the take before it sends
    another. ``OSError`` – a photo that could not be opened, and nothing was sent."""
    call = "sending a report"
    said = {"ttn": waybill, "fulfillment_request_comment": comment}
    form = {
        "fulfillment_request_id": str(take_id),
        "quantity_sent": str(quantity),
        "shipping_method": method,
        **{name: value for name, value in said.items() if value},
    }
    files = await asyncio.to_thread(_opened, photos)
    try:
        resp = await _send(
            call,
            "POST",
            "/api/fulfillment_reports",
            form=form,
            files=[
                ("images[][file]", (path.name, file, "image/jpeg")) for path, file in zip(photos, files, strict=True)
            ],
            token=access_token,
            timeout=_REPORT_TIMEOUT,
        )
    finally:
        for file in files:
            file.close()
    await _reported(call, resp, access_token)
    number = _body(resp).get("id")
    if isinstance(number, bool) or not isinstance(number, int):
        raise AnswerLost(f"{call}: answered {resp.status_code} without a number")
    return number


def _opened(paths: Iterable[Path]) -> list[IO[bytes]]:
    files: list[IO[bytes]] = []
    try:
        for path in paths:
            files.append(path.open("rb"))
    except OSError:
        for file in files:
            file.close()
        raise
    return files


async def _reported(call: str, resp: httpx.Response, access_token: str) -> None:
    """What the answer to a write on a report says; nothing – it was carried out."""
    if resp.status_code == 422 and "taken_for_shipment" in _field_codes(resp):
        raise RequestsRefused(call, RefusedFor.WAYBILL_TAKEN, _said(resp))
    await _given(call, resp, access_token, RefusedFor.REPORT)


async def _given(call: str, resp: httpx.Response, access_token: str, refused: RefusedFor) -> None:
    """What the answer to a form with files says; nothing – it was carried out. ``refused`` – what it means
    when DrukArmy does not like what it was given."""
    if resp.status_code == 408:
        raise AnswerLost(f"{call}: answered 408")
    if resp.status_code == 403 and _code(resp) == "forbidden":
        raise RequestsRefused(call, RefusedFor.NO_ACCESS)
    if resp.is_client_error and resp.status_code not in (401, 403, 404, 429) and _code(resp) != "insufficient_scope":
        raise RequestsRefused(call, refused, _said(resp))
    await _written(call, resp, access_token)


async def change_report(access_token: str, number: int, *, waybill: str) -> None:
    """Set the number of a report's waybill; "" clears it. The one it had stays in its list."""
    call = "changing a report"
    resp = await _send(call, "PUT", f"/api/fulfillment_reports/{number}", form={"ttn": waybill}, token=access_token)
    await _reported(call, resp, access_token)


async def waybills(access_token: str, number: int) -> list[Waybill]:
    """The list of numbers of a report; its own number may be missing from it."""
    rows = await _every_page(
        "waybills", f"/api/fulfillment_reports/{number}/trackings", access_token, {}, not_found=RefusedFor.GONE
    )
    return [
        Waybill(str(row["id"]), row["number"]) for row in rows if row.get("id") and isinstance(row.get("number"), str)
    ]


async def drop_waybill(access_token: str, number: int, entry: str) -> None:
    """Take a number out of a report's list; one that is not there is dropped already."""
    call = "dropping a waybill"
    path = f"/api/fulfillment_reports/{number}/trackings/{quote(entry, safe='')}"
    resp = await _send(call, "DELETE", path, token=access_token)
    try:
        await _written(call, resp, access_token)
    except RequestsRefused as e:
        if e.reason is not RefusedFor.GONE:
            raise


async def report(access_token: str, number: int) -> dict[str, Any]:
    """One report of this person. Only here DrukArmy says how many were sent beside how many were
    accepted; the recipient's address and phone may be in it too."""
    return await _read_requests("report", f"/api/fulfillment_reports/{number}", access_token, not_found=RefusedFor.GONE)


async def print_specs(access_token: str, request_id: int) -> list[dict[str, Any]]:
    """The files of a request this person has taken. Their links live an hour."""
    return await _every_page(
        "file list", f"/api/requests/{request_id}/print_specs", access_token, {}, not_found=RefusedFor.GONE
    )


async def _every_page(
    call: str, path: str, access_token: str, params: dict[str, str], *, pages: int | None = None, **refused: RefusedFor
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for page in range(1, _MAX_PAGES + 1):
        body = await _read_requests(
            call, path, access_token, {"page": str(page), "per_page": str(_PER_PAGE), **params}, **refused
        )
        found = body.get("results")
        rows += [row for row in found if isinstance(row, dict)] if isinstance(found, list) else []
        if not found or page == pages or page >= _seconds(body.get("total_pages"), 1):
            return rows
    raise DrukArmyError(f"{call}: it does not end")


async def request_by_key(access_token: str, key: str) -> dict[str, Any]:
    """A request by its key: shown also when it is no longer offered. It holds the ``address`` too."""
    return await _read_requests(
        "request by key", f"/api/requests/{quote(key, safe='')}", access_token, not_found=RefusedFor.GONE
    )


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


def is_page_link(url: object) -> bool:
    """Whether this may be opened as a page: nothing but a plain https address."""
    return bool(_https_host(url))


def is_storage_link(url: object) -> bool:
    """Whether this link opens DrukArmy's storage by itself."""
    return _https_host(url).endswith(_STORAGE_HOST)


def is_file_link(url: object) -> bool:
    """Whether this is DrukArmy's own file, for a person's browser: its storage or its file door."""
    return is_storage_link(url) or _https_host(url) == urlsplit(API_BASE).hostname


@asynccontextmanager
async def _from_storage(call: str, url: str) -> AsyncIterator[httpx.Response]:
    """The answer to a storage link. No token goes with it, no redirect is followed."""
    client = _shared_http_client or httpx.AsyncClient()
    try:
        if not is_storage_link(url):
            raise DrukArmyError(f"{call}: not DrukArmy's storage")
        async with client.stream(
            "GET", url, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT, follow_redirects=False
        ) as resp:
            if resp.status_code != 200:
                raise DrukArmyError(f"{call}: answered {resp.status_code}")
            yield resp
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        raise DrukArmyError(f"{call}: no answer ({type(e).__name__})") from None
    finally:
        if client is not _shared_http_client:
            await client.aclose()


async def download_picture(url: str) -> bytes:
    """A picture by the storage link an answer gave."""
    call = "picture"
    data = bytearray()
    async with _from_storage(call, url) as resp:
        async for chunk in resp.aiter_bytes():
            data += chunk
            if len(data) > MAX_PICTURE_BYTES:
                raise DrukArmyError(f"{call}: too large")
    return bytes(data)


async def download_file(url: str, destination: Path, *, limit: int) -> int:
    """Write what a storage link gives to ``destination``; how many bytes. Nothing is left there
    when it fails."""
    call = "file"
    written = 0
    async with _from_storage(call, url) as resp:
        file = await asyncio.to_thread(destination.open, "wb")
        try:
            async for chunk in resp.aiter_bytes(_FILE_CHUNK):
                written += len(chunk)
                if written > limit:
                    raise TooLarge(f"{call}: too large")
                await asyncio.to_thread(file.write, chunk)
            await asyncio.to_thread(file.close)
        except BaseException:
            file.close()
            destination.unlink(missing_ok=True)
            raise
    return written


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
