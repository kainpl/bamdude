"""A routing sentence in the language of the person who reads it.

``filament_intake.routing_detail`` answers ``{"code", "params", "message"}``: the
code and its facts are the refusal, the message is one reading of them. Who reads
it decides the language:

* a refusal leaves through the API boundary (``api_errors.translate_detail``),
  which says it again in the request's language from its code and facts
  (``restate``) — the raise site never knows who asked, and a refusal built in the
  system language would reach a person who chose another one in that language;
* a preview answered to one request is built inside ``speaking(lang)``;
* everything else — a waiting reason stored on a row, a notification, Telegram —
  stays in the system language, because everyone reads it.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from backend.app.i18n import FALLBACK_LANG, current_language, t

NAMESPACE = "filament_routing"

_speaking: ContextVar[str | None] = ContextVar("bamdude_routing_language", default=None)


def routing_language() -> str:
    """The language a routing sentence is built in here: the reader's inside ``speaking``, else the system's."""
    return _speaking.get() or current_language()


@contextmanager
def speaking(lang: str) -> Iterator[None]:
    """Build the routing sentences of this block in ``lang`` — for an answer only its requester reads."""
    token = _speaking.set(lang)
    try:
        yield
    finally:
        _speaking.reset(token)


def sentence(code: str, params: Mapping[str, Any], lang: str) -> str:
    """The sentence an operator reads, plus the facts behind it when there are any.

    The facts ride as a SEPARATE sentence rather than as placeholders inside the
    existing ones: every caller that refuses without them keeps working, and a
    code whose message has no ``{}`` can be raised from anywhere as before.
    """
    message = t(lang, NAMESPACE, code, **params)
    if params.get("wanted"):
        params = {**params, "wanted": wanted_phrase(params, lang)}
        if params.get("loaded"):
            detail = "detail.wanted_and_loaded"
        elif "loaded" in params:
            # Known to be empty — not the same as not asked. A grouped refusal
            # (one line for a whole printer model) passes no ``loaded`` at all,
            # because the trays it would name belong to one printer of many.
            detail = "detail.wanted_nothing_loaded"
        else:
            detail = "detail.wanted_only"
        message = f"{message} {t(lang, NAMESPACE, detail, **params)}"
    if params.get("rack_slots"):
        # The AMS 3P slots a queued job waits for (``queue_hold``), as the printer card names them.
        message = f"{message} {t(lang, NAMESPACE, 'detail.rack_slots', rack_slots=params['rack_slots'])}"
    if params.get("print_tools"):
        # A direct rack's PrintTools the refusal is about (manual feed, a detached
        # tool) — a sentence of its own, so a caller without them reads no hole.
        message = f"{message} {t(lang, NAMESPACE, 'detail.print_tools', print_tools=params['print_tools'])}"
    # N52: the filaments a refusal of the author's filament scope is about, each its own sentence.
    if params.get("filament"):
        message = f"{message} {t(lang, NAMESPACE, 'detail.filament', filament=params['filament'])}"
    if params.get("blocked"):
        message = f"{message} {t(lang, NAMESPACE, 'detail.blocked', blocked=params['blocked'])}"
    if params.get("printer"):
        # A printer queue's wait names its printer (G02 N16): the row is read beside other printers' rows.
        message = t(lang, NAMESPACE, "detail.on_printer", printer=params["printer"], message=message)
    return message


def wanted_phrase(params: Mapping[str, Any], lang: str) -> str:
    """What a channel needs, as a refusal names it: the filament, a strict channel's colour, and
    «none left in inventory» when the inventory knew it and has none (G02 N16)."""
    wanted = str(params.get("wanted") or "")
    if params.get("colour"):
        wanted = t(lang, NAMESPACE, "detail.wanted_in_colour", wanted=wanted, colour=params["colour"])
    if params.get("none_left"):
        wanted = t(lang, NAMESPACE, "detail.none_left", wanted=wanted)
    return wanted


def is_routing_code(code: str) -> bool:
    """A code the routing catalogue has a sentence for (``t`` answers the bare key when it has none)."""
    return t(FALLBACK_LANG, NAMESPACE, code) != code


def restate(detail: Any, lang: str) -> dict | None:
    """A routing refusal said again in ``lang`` from its own code and facts; ``None`` for any other detail."""
    if not isinstance(detail, dict):
        return None
    code, params = detail.get("code"), detail.get("params")
    if not (isinstance(code, str) and isinstance(params, dict) and isinstance(detail.get("message"), str)):
        return None
    if not is_routing_code(code):
        return None
    return {**detail, "message": sentence(code, params, lang)}
