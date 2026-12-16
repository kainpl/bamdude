"""API refusals answered in the reader's language — translated once, at the boundary.

The API refuses with an English sentence in ``detail`` (``HTTPException(409,
detail="...")``), written where the refusal is decided — some seven hundred of
them. The interface shows that sentence verbatim in a toast, so on a Ukrainian
system it read as a strip of English in the middle of the user's own language.

Translation happens *here*, in the exception handler, gettext-style: the English
sentence is the key, ``data/api_errors_uk.json`` carries the Ukrainian, and the
raise sites never change. An English reader gets the sentence as it was raised;
when a sentence is missing from the catalog it goes out in English —
never as a bare key. An f-string is a template with ``{}`` where the value goes
(``"Printer {} not found"``), matched back against the formatted sentence with a
regex; the Ukrainian side may reorder the values with ``{0}``/``{1}``.

The one family not raised in English is routing (``{"code", "params",
"message"}`` from ``filament_intake.routing_detail``, whose sentences live in the
``filament_routing`` catalogue): it is said again from its code and facts in the
reader's language, English included (``i18n/filament_routing.restate``).

The language is the one BamDude's own interface names for the request, else the
**system** language (``settings.language`` via the warm ``current_language()``
cache). A person may choose an interface language of their own in a browser;
the interface then sends it as ``X-BamDude-Language`` on its API calls, and only
then (``refusal_language``). A language with no catalog is ignored. Never
``Accept-Language``: a third-party client on a Ukrainian server therefore gets
Ukrainian, exactly as it already gets Ukrainian notifications. Any other sentence
answered to one request — a preview, a job's failure, a restore's outcome — takes
the same language (``refusal_language``); notifications, Telegram and everything
the server stores for everyone stay in the system language.

⚠️ A handful of sentences are *read by the frontend*, not shown: the auth
refresh logic in ``api/client.ts`` decides "refresh or log out" by the 401 text.
Those are ``MACHINE_READ`` and are never translated — they are also kept out of
the catalog by ``scripts/api_error_catalog.py``. Everything the frontend needs to
branch on beyond that travels as a structured ``{"error": code, "message": ...}``
detail, where only ``message`` is translated.

Coverage is a test, not a promise: ``tests/unit/test_api_error_details_have_ukrainian.py``
walks the AST for every sentence that can reach the wire and fails when one has
no Ukrainian. ``python scripts/api_error_catalog.py sync`` adds the missing keys.
"""

from __future__ import annotations

import json
import logging
import re
from contextvars import ContextVar
from functools import lru_cache
from typing import Any

from fastapi import FastAPI
from fastapi.exception_handlers import http_exception_handler
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from backend.app.i18n import DATA_DIR, FALLBACK_LANG, current_language, filament_routing

logger = logging.getLogger(__name__)

PLACEHOLDER = "{}"

# Sentences the frontend branches on rather than shows. Translating one would
# silently break the auth flow (a refreshable 401 would be treated as a real
# logout, or the reverse). Grep ``REFRESH_ERROR_MESSAGES`` /
# ``NON_REFRESHABLE_401_MESSAGES`` in ``frontend/src/api/client.ts`` and the
# setup gate / auth middleware in ``main.py`` before touching this set.
MACHINE_READ: frozenset[str] = frozenset(
    {
        "Could not validate credentials",
        "Token has expired",
        "Invalid token",
        "User not found or inactive",
        "Invalid API key",
        "API key has expired",
        "Authentication required",
        # ``setup_required`` and the like need no entry: a bare code is never a sentence (``is_code``).
    }
)

_INDEXED = re.compile(r"\{(\d+)\}")
_CODE = re.compile(r"^[a-z0-9_]+$")

# The interface language BamDude's own frontend names for one request (N53).
LANGUAGE_HEADER = b"x-bamdude-language"
_LANGUAGE_NAME = re.compile(r"^[a-z]{2}$")
_request_language: ContextVar[str | None] = ContextVar("bamdude_request_language", default=None)


def is_code(text: str) -> bool:
    """A ``detail`` like ``parts_not_editable`` is a code the frontend maps itself — never a sentence to translate."""
    return bool(_CODE.match(text))


def _compile(template: str) -> re.Pattern[str]:
    parts = template.split(PLACEHOLDER)
    pattern = "".join(re.escape(part) + ("(.*?)" if i < len(parts) - 1 else "") for i, part in enumerate(parts))
    return re.compile(pattern, re.DOTALL)


_OPENING_QUOTES = ('"', "'", "«", "“")
_CLOSING_QUOTES = ('"', "'", "»", "”")


def _quoted(template: str) -> tuple[bool, ...]:
    """Per placeholder of ``template``: whether the template quotes it — a name a person chose, never a sentence."""
    parts = template.split(PLACEHOLDER)
    return tuple(
        parts[i].endswith(_OPENING_QUOTES) and parts[i + 1].startswith(_CLOSING_QUOTES) for i in range(len(parts) - 1)
    )


def _fill(template: str, values: tuple[str, ...]) -> str:
    """Put the captured values into the translated template — ``{0}``/``{1}`` reorder, ``{}`` runs in order."""
    if _INDEXED.search(template):
        return _INDEXED.sub(
            lambda m: values[int(m.group(1))] if int(m.group(1)) < len(values) else m.group(0), template
        )
    out: list[str] = []
    for i, part in enumerate(template.split(PLACEHOLDER)):
        out.append(part)
        if i < len(values):
            out.append(values[i])
    return "".join(out)


@lru_cache(maxsize=4)
def _catalog(lang: str) -> tuple[dict[str, str], tuple[tuple[re.Pattern[str], str, tuple[bool, ...]], ...]]:
    path = DATA_DIR / f"api_errors_{lang}.json"
    try:
        raw: dict[str, str] = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        logger.warning("No API error catalog for %r at %s — refusals stay in English", lang, path)
        return {}, ()
    exact: dict[str, str] = {}
    templates: list[tuple[re.Pattern[str], str, tuple[bool, ...]]] = []
    for key, value in raw.items():
        if not value:
            continue
        if PLACEHOLDER in key:
            templates.append((_compile(key), value, _quoted(key)))
        else:
            exact[key] = value
    # A longer template is the more specific one; try it before a shorter
    # template whose literal text is a prefix of it.
    templates.sort(key=lambda item: -len(item[0].pattern))
    return exact, tuple(templates)


@lru_cache(maxsize=8)
def _answers_in(lang: str) -> bool:
    """English always; another language only when its catalog is there to answer in."""
    return lang == FALLBACK_LANG or (DATA_DIR / f"api_errors_{lang}.json").is_file()


def requested_language(raw: str | None) -> str | None:
    """The language a request names, when it is one refusals can be answered in; else ``None``."""
    lang = (raw or "").strip().lower()
    if not _LANGUAGE_NAME.match(lang):  # two letters only: the name becomes a file name
        return None
    return lang if _answers_in(lang) else None


def refusal_language() -> str:
    """The language this request is answered in: the interface's own choice, else the system's.

    A refusal, and any other sentence only the requester reads (a preview, a job's
    failure, a restore's outcome). Outside a request it is the system language.
    """
    return _request_language.get() or current_language()


def reload_catalog() -> None:
    """Forget the loaded catalogs (tests swap the file; the app never needs this)."""
    _answers_in.cache_clear()
    _catalog.cache_clear()


def translate_sentence(text: str, lang: str) -> str:
    """The sentence in ``lang``, or unchanged when English, machine-read or unknown.

    A value a template captured is said in ``lang`` too when it is itself one of our
    sentences (a failure that names its cause: "Failed to update setting: {}"), one level deep;
    never a value the template quotes, which is a name a person chose (``'A preset named "{}"'``).
    """
    return _translated(text, lang, nested=True)


def _translated(text: str, lang: str, *, nested: bool) -> str:
    if lang == FALLBACK_LANG or not text or text in MACHINE_READ or is_code(text):
        return text
    exact, templates = _catalog(lang)
    hit = exact.get(text)
    if hit is not None:
        return hit
    for pattern, translated, quoted in templates:
        match = pattern.fullmatch(text)
        if match:
            values = match.groups()
            if nested:
                values = tuple(
                    value if is_name else _translated(value, lang, nested=False)
                    for value, is_name in zip(values, quoted, strict=True)
                )
            return _fill(translated, values)
    return text


def translate_detail(detail: Any, lang: str) -> Any:
    """A ``detail`` of any shape: a sentence is translated, a dict's ``message`` is, anything else passes through.

    A routing refusal (``{"code", "params", "message"}`` with a routing code) is said
    again from its code and facts instead: its message was built in the system
    language where it was raised, and no catalogue maps that back (``filament_routing``).
    """
    if isinstance(detail, str):
        return translate_sentence(detail, lang)
    restated = filament_routing.restate(detail, lang)
    if restated is not None:
        return restated
    if isinstance(detail, dict) and isinstance(detail.get("message"), str):
        return {**detail, "message": translate_sentence(detail["message"], lang)}
    return detail


def json_error(status_code: int, detail: Any) -> JSONResponse:
    """A hand-built refusal (``return JSONResponse(...)`` instead of ``raise``) that still speaks the reader's language.

    A few routes answer with a response object because they must *commit* first
    (a stale cover reference is cleaned up before the 404 goes out) or because
    they were written that way; those never reach the exception handler, so
    they translate here instead.
    """
    return JSONResponse(status_code=status_code, content={"detail": translate_detail(detail, refusal_language())})


async def _handle(request: Request, exc: StarletteHTTPException) -> Response:
    # English too: a routing refusal's message is the system language's until it is said again here.
    translated = translate_detail(exc.detail, refusal_language())
    if translated is not exc.detail:
        exc = StarletteHTTPException(status_code=exc.status_code, detail=translated, headers=exc.headers)
    return await http_exception_handler(request, exc)


class RequestLanguage:
    """Pure ASGI: remembers the interface language a request names for the refusal handler and ``json_error``.

    The handler runs inside the app, and ``json_error`` has no request at hand, so the
    language travels in a context variable set for exactly this request.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        named = next((value for name, value in scope.get("headers") or () if name == LANGUAGE_HEADER), None)
        token = _request_language.set(requested_language(named.decode("latin-1") if named is not None else None))
        try:
            await self.app(scope, receive, send)
        finally:
            _request_language.reset(token)


def install(app: FastAPI) -> None:
    """Replace FastAPI's default ``HTTPException`` handler with the translating one. Same body, same headers."""
    app.add_exception_handler(StarletteHTTPException, _handle)
    app.add_middleware(RequestLanguage)
