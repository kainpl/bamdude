"""What became of a message: a notification sender's answer (spec notification-channel-failure).

Every sender answers ``(success, detail)``. That pair cannot tell a message that arrived from one nobody was meant to
get, nor one Telegram chat's trouble from the whole bot's — and the state of a channel is read from exactly that.
``Delivery`` is the same pair with those facts on it: it unpacks and compares as the pair, so a caller that only asks
"did it go" reads it as before.
"""

from __future__ import annotations

import socket
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Literal

import httpx

Outcome = Literal["delivered", "failed", "token_refused", "chats_refused", "skipped", "own"]
Cause = Literal["timeout", "unreachable"]
About = Literal["service", "token", "chat"]

# ``smtplib`` raises the socket's own errors.
_UNREACHABLE = "No connection to the service"
_CONNECT_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, ConnectionError, socket.gaierror)
_TIMEOUTS = (httpx.TimeoutException, TimeoutError)


def connection_error(reason: str) -> str:
    """What the library said of a connection it did not get, out of an ``unreachable`` reason; may be empty."""
    return reason.removeprefix(_UNREACHABLE).removeprefix(": ")


@dataclass(frozen=True)
class ChatDelivery:
    """What became of the message in one Telegram chat."""

    row_id: int
    chat_id: int
    label: str
    ok: bool
    reason: str = ""
    cause: Cause | None = None


class Delivery(tuple):
    """``(success, detail)`` and what it means for the channel.

    ``outcome``:
    ``delivered`` — somebody got it; a Telegram message some chats did not get is still that, and ``chats`` says which.
    ``failed`` — the service refused it, did not answer, or the channel is not set up.
    ``token_refused`` — Telegram does not take the bot's token.
    ``chats_refused`` — Telegram answered about its chats, and none of them got it: the bot itself works.
    ``skipped`` — it was not to be sent (quiet hours, nobody subscribed).
    ``own`` — it says nothing of the service: nobody to send to, or an error of BamDude's own.
    """

    outcome: Outcome
    cause: Cause | None
    about: About
    reason: str  # why it did not arrive, without a sentence around it
    chats: tuple[ChatDelivery, ...]

    def __new__(
        cls,
        success: bool,
        detail: str,
        *,
        outcome: Outcome | None = None,
        cause: Cause | None = None,
        about: About = "service",
        reason: str | None = None,
        chats: tuple[ChatDelivery, ...] = (),
    ) -> Delivery:
        self = super().__new__(cls, (success, detail))
        self.outcome = outcome or ("delivered" if success else "failed")
        self.cause = cause
        self.about = about
        self.reason = detail if reason is None else reason
        self.chats = tuple(chats)
        return self

    @property
    def success(self) -> bool:
        return self[0]

    @property
    def detail(self) -> str:
        return self[1]

    @classmethod
    def of(cls, answer) -> Delivery:
        """A sender's answer as a ``Delivery``; a plain pair is a delivery or a failure."""
        if isinstance(answer, cls):
            return answer
        success, detail = answer
        return cls(success, detail)

    @classmethod
    def skipped(cls, detail: str) -> Delivery:
        return cls(True, detail, outcome="skipped")

    @classmethod
    def own(cls, detail: str) -> Delivery:
        return cls(False, detail, outcome="own")

    @classmethod
    def from_exception(cls, exc: BaseException) -> Delivery:
        """What an exception says. Never without a text: a connection that timed out has none of its own."""
        text = str(exc).strip()
        if isinstance(exc, _CONNECT_ERRORS):
            return cls(False, f"{_UNREACHABLE}: {text}" if text else _UNREACHABLE, cause="unreachable")
        if isinstance(exc, _TIMEOUTS):
            return cls(False, "The service did not answer in time", cause="timeout")
        return cls(False, text or type(exc).__name__)

    def redacted(self, clean: Callable[[str], str]) -> Delivery:
        """The same answer with every text of it cleaned of credentials."""
        return type(self)(
            self.success,
            clean(self.detail),
            outcome=self.outcome,
            cause=self.cause,
            about=self.about,
            reason=clean(self.reason),
            chats=tuple(replace(chat, reason=clean(chat.reason)) if chat.reason else chat for chat in self.chats),
        )
