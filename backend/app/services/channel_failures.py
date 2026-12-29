"""The failure state of a notification channel and of a Telegram chat: its one writer.

A sender only records what became of a message (:func:`record`). Once a minute :func:`review` reads those facts
beside the state of the bots, and :func:`step` alone says whether a failure is over and whether administrators are
to be told: once per failure, and not more often than every six hours. A notice and ``failure_notified_at`` are one
commit, so a restart repeats nothing.

Spec: notification-channel-failure. Rule: ``docs/development/invariants/notifications.md``.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Literal

COOLDOWN = timedelta(hours=6)
# How long Telegram may leave a bot without an answer before that is a failure.
BOT_SILENT = timedelta(minutes=5)
# "Running" is the last long poll's word: it holds for up to 70 seconds after the network went.
BOT_MARGIN = timedelta(minutes=2)

BotFact = Literal["running", "refused", "silent", "conflict"]
Tell = Literal["failed", "failed_and_over", "recovered"]


@dataclass(frozen=True)
class Failure:
    """The ``failure_*`` columns of one row."""

    since: datetime | None = None
    last_at: datetime | None = None
    ended_at: datetime | None = None
    kind: str | None = None
    reason: str | None = None
    notified_at: datetime | None = None

    @property
    def open(self) -> bool:
        return self.since is not None and self.ended_at is None


def step(
    failure: Failure, *, now: datetime, enabled: bool = True, bot: BotFact | None = None
) -> tuple[Failure, Tell | None]:
    """The state after one look at it, and what to tell administrators."""
    if not enabled:
        return Failure(notified_at=failure.notified_at), None
    failure = _with_bot(failure, bot, now)
    if failure.since is None:
        return failure, None

    told = failure.notified_at is not None and failure.notified_at >= failure.since
    cooling = failure.notified_at is not None and now - failure.notified_at < COOLDOWN
    # ``record`` may have written a moment after this look took its time.
    telling = max(now, failure.since)
    if failure.open:
        if told or cooling:
            return failure, None
        return replace(failure, notified_at=telling), "failed"
    if told:
        return Failure(notified_at=failure.notified_at), "recovered"
    if cooling:
        return Failure(notified_at=failure.notified_at), None
    return Failure(notified_at=telling), "failed_and_over"


def _with_bot(failure: Failure, bot: BotFact | None, now: datetime) -> Failure:
    """The failure as the bot's state leaves it. A channel has one failure: the bot's and the messages' are the same."""
    # The message an ended failure cost was followed by one that came through.
    last_at, reason = (failure.last_at, failure.reason) if failure.open else (None, None)
    if bot == "refused" and not (failure.open and failure.kind == "bot_refused"):
        # Never the outage it followed: "check the token" is other advice than "BamDude keeps trying".
        return Failure(since=now, last_at=last_at, kind="bot_refused", reason=reason, notified_at=failure.notified_at)
    if bot == "silent" and not (failure.open and failure.kind in ("bot_refused", "bot_silent")):
        return Failure(
            since=failure.since or now,
            last_at=last_at,
            kind="bot_silent",
            reason=reason,
            notified_at=failure.notified_at,
        )
    if bot == "running" and failure.open and (failure.last_at is None or now - failure.last_at > BOT_MARGIN):
        return replace(failure, ended_at=now)
    if bot == "conflict" and failure.open and failure.kind != "delivery":
        return replace(failure, ended_at=now)
    return failure
