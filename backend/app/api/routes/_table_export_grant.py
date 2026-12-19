"""The one-time link a browser saves a table export by.

A navigation carries no header, so the page asks ``POST …/export/link`` (under
its ordinary authentication) and gets back a URL holding a media-download
grant (``core/auth.create_media_download_grant``: one use, two minutes, a
browser session only). The grant is bound to the export's parameters: its
``nonce`` is ``"<kind>-export:" + sha256(canonical query)``, and the download
door checks the query it was called with against it — an edited URL is
refused, never answered with a different file.

Unlike the media-download jobs' grants there is no job behind this one: the
download door builds the file itself. It runs no permission gate of its own
(the grant is its credential), so who may see what is read there again from
the person the grant names — never from the request, which carries nothing.
"""

from __future__ import annotations

import hashlib
import logging
import types
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, TypeVar, Union, get_args, get_origin
from urllib.parse import quote, urlencode

from fastapi import HTTPException, Request
from pydantic import BaseModel, ValidationError

from backend.app.api.routes.media_downloads import NativeDownloadFailure
from backend.app.core.auth import MEDIA_DOWNLOAD_GRANT_SECONDS, create_media_download_grant, live_capture
from backend.app.core.config import settings

_NOT_FOUND = "Download not found"

logger = logging.getLogger(__name__)

Model = TypeVar("Model", bound=BaseModel)
Result = TypeVar("Result")


def canonical_query(params: Mapping[str, Any]) -> str:
    """The export's parameters as one order-free query string.

    Empty values are dropped (``None``, ``""``, ``False``, an empty list), so a
    parameter left out and one sent empty bind the same way; ``True`` is
    ``"true"``; a list is a repeated key with its values sorted.
    """
    items: list[tuple[str, str]] = []
    for key, value in params.items():
        if value is None or value is False or value == "" or value == [] or value == ():
            continue
        if value is True:
            items.append((key, "true"))
        elif isinstance(value, (list, tuple)):
            items.extend((key, str(v)) for v in value)
        else:
            items.append((key, str(value)))
    return urlencode(sorted(items))


def bound_to(kind: str, query: str) -> str:
    return f"{kind}-export:{hashlib.sha256(query.encode('utf-8')).hexdigest()}"


async def mint_export_link(
    request: Request,
    *,
    kind: str,
    door: str,
    filename: str,
    params: Mapping[str, Any],
    required_permissions: tuple[str, ...] = (),
) -> dict:
    """A one-time URL of ``door`` for these parameters; 403 for anything but a browser session."""
    query = canonical_query(params)
    grant = await create_media_download_grant(
        authority=live_capture(request),
        bound_to=bound_to(kind, query),
        required_permissions=required_permissions,
    )
    url = f"{settings.api_prefix}{door}/{grant}/{quote(filename, safe='')}"
    return {"url": f"{url}?{query}" if query else url, "expires_in": MEDIA_DOWNLOAD_GRANT_SECONDS}


def export_grant_requirements(kind: str, required_permissions: tuple[str, ...]) -> Callable:
    """What a grant of this export kind opens, asked before it is spent: a grant of another kind is not found."""

    def requirements(bound: str | None, _capture):
        if not (bound or "").startswith(f"{kind}-export:"):
            raise HTTPException(404, _NOT_FOUND)
        return required_permissions, None

    return requirements


def check_bound(redeemed: str | None, kind: str, query: str) -> None:
    """The download door's query must be the one the grant was minted for."""
    if redeemed != bound_to(kind, query):
        raise NativeDownloadFailure(404, _NOT_FOUND)


def grant_user_id(request: Request) -> int:
    """The person whose session minted the spent grant."""
    return live_capture(request).user_id


def _is_list(annotation: Any) -> bool:
    if get_origin(annotation) is list:
        return True
    if get_origin(annotation) in (Union, types.UnionType):
        return any(_is_list(arg) for arg in get_args(annotation))
    return False


def download_query(model: type[Model], request: Request) -> Model:
    """The download door's parameters, read by the door itself.

    The browser saves whatever the door answers, so a query that does not
    parse (a hand-edited URL) is a failed download, ``download-failed.txt`` —
    never the app's JSON 422 written to disk as a spreadsheet.
    """
    params = request.query_params
    data: dict[str, Any] = {}
    for name, field in model.model_fields.items():
        key = field.alias or name
        if key in params:
            data[name] = params.getlist(key) if _is_list(field.annotation) else params[key]
    try:
        return model.model_validate(data)
    except ValidationError:
        raise NativeDownloadFailure(404, _NOT_FOUND) from None


async def made_or_failed(make: Callable[[], Awaitable[Result]], kind: str) -> Result:
    """Make the file; whatever goes wrong before its first byte is a failed download, not a bare 500."""
    try:
        return await make()
    except HTTPException:
        raise
    except Exception:
        logger.exception("The %s export could not be made", kind)
        raise NativeDownloadFailure(500, "The export could not be made") from None
