"""The failure state of a notification channel and of a Telegram chat: its one writer.

A sender only records what became of a message (:func:`record`). Once a minute :func:`review` reads those facts
beside the state of the bots, and :func:`step` alone says whether a failure is over and whether administrators are
to be told: once per failure, and not more often than every six hours. A notice and ``failure_notified_at`` are one
commit, so a restart repeats nothing.

Spec: notification-channel-failure. Rule: ``docs/development/invariants/notifications.md``.
"""

from __future__ import annotations

from dataclasses import dataclass, fields, replace
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import ColumnElement, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.i18n import current_language, t
from backend.app.models.notification import NotificationProvider
from backend.app.models.telegram_chat import TelegramChat
from backend.app.services.notification_delivery import Cause, Delivery, connection_error

COOLDOWN = timedelta(hours=6)
# How long Telegram may leave a bot without an answer before that is a failure.
BOT_SILENT = timedelta(minutes=5)
# "Running" is the last long poll's word: it holds for up to 70 seconds after the network went.
BOT_MARGIN = timedelta(minutes=2)

BotFact = Literal["running", "refused", "silent", "conflict"]
Tell = Literal["failed", "failed_and_over", "recovered"]

_REASON_LIMIT = 300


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

    @classmethod
    def of(cls, row: Any) -> Failure:
        """The state in a row of either table, or in a mapping of its columns."""
        read = row.__getitem__ if hasattr(row, "keys") else row.__getattribute__
        return cls(**{field.name: read(f"failure_{field.name}") for field in fields(cls)})

    def columns(self) -> dict[str, Any]:
        return {f"failure_{field.name}": getattr(self, field.name) for field in fields(self)}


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


# ── The rows ──────────────────────────────────────────────────────────────────
#
# Order everywhere: the channel's row, then accounts, then its chats. The first statement of a writing transaction
# is a write: it holds the channel's row on PostgreSQL and takes SQLite's one writer, so what is read after it stays
# true until the commit. ``updated_at`` is a person's edit and stays.

Owner = type[NotificationProvider] | type[TelegramChat]

_STATE = tuple(f"failure_{field.name}" for field in fields(Failure))


def _state_columns(owner: Owner) -> list[Any]:
    return [getattr(owner, name) for name in _STATE]


async def _hold(db: AsyncSession, provider_id: int, *conditions: ColumnElement[bool]) -> bool:
    """Take the channel's row; ``False`` when there is none that meets the conditions."""
    held = await db.execute(
        update(NotificationProvider)
        .where(NotificationProvider.id == provider_id, *conditions)
        .values(failure_since=NotificationProvider.failure_since, updated_at=NotificationProvider.updated_at)
        .execution_options(synchronize_session=False)
    )
    return held.rowcount > 0


async def _write(db: AsyncSession, owner: Owner, row_id: int, was: Failure, state: Failure) -> None:
    """Replace the state that was read; a row somebody reset in between is left as they left it."""
    if state == was:
        return
    await db.execute(
        update(owner)
        .where(owner.id == row_id, owner.failure_since.is_not_distinct_from(was.since))
        .values(**state.columns(), updated_at=owner.updated_at)
        .execution_options(synchronize_session=False)
    )


async def _forget_old_error(db: AsyncSession, provider_id: int, failure: Failure) -> None:
    """A failure that ended without a delivered message takes its error off the card; a newer one stays."""
    if failure.last_at is None:
        return
    await db.execute(
        update(NotificationProvider)
        .where(NotificationProvider.id == provider_id, NotificationProvider.last_error_at <= failure.last_at)
        .values(last_error=None, last_error_at=None, updated_at=NotificationProvider.updated_at)
        .execution_options(synchronize_session=False)
    )


# ── What a send records ───────────────────────────────────────────────────────


def _reason(reason: str, cause: Cause | None) -> str:
    """Why, for a person: the service's own words, or ours when it said nothing."""
    language = current_language()
    if cause == "timeout":
        return t(language, "notify_ui", "channel_failure.reason_timeout")
    if cause == "unreachable":
        said = connection_error(reason)
        reason = t(language, "notify_ui", "channel_failure.reason_unreachable") + (f" ({said})" if said else "")
    return reason if len(reason) <= _REASON_LIMIT else reason[: _REASON_LIMIT - 1] + "…"


def _lost(failure: Failure, reason: str, now: datetime) -> Failure:
    """One more message that did not get through: a new failure, or the same one going on."""
    if failure.open and failure.kind != "delivery":
        return replace(failure, last_at=now, reason=reason)
    return replace(failure, since=failure.since or now, last_at=now, ended_at=None, kind="delivery", reason=reason)


def _delivered(failure: Failure, now: datetime) -> Failure:
    """A message that came through ends the messages' failure; the bot's own is ended by the bot alone."""
    return replace(failure, ended_at=now) if failure.open and failure.kind == "delivery" else failure


async def record(db: AsyncSession, provider_id: int, delivery: Delivery, *, sent_config: str, now: datetime) -> None:
    """What became of one message, or of one digest, of a channel. The caller commits.

    ``sent_config`` is the channel's ``config`` the message went out with: an answer to settings a person has
    changed since says nothing about the new ones.
    """
    if delivery.outcome in ("skipped", "own"):
        return
    if not await _hold(
        db, provider_id, NotificationProvider.config == sent_config, NotificationProvider.enabled.is_(True)
    ):
        return
    row = await db.execute(select(*_state_columns(NotificationProvider)).where(NotificationProvider.id == provider_id))
    was = Failure.of(row.mappings().one())

    if delivery.outcome in ("delivered", "chats_refused"):
        state = _delivered(was, now)
        if state != was and delivery.outcome == "chats_refused":
            await _forget_old_error(db, provider_id, was)
    else:
        reason = _reason(delivery.reason, delivery.cause)
        state = _lost(was, reason, now)
        if delivery.outcome == "token_refused" and not (was.open and was.kind == "bot_refused"):
            state = Failure(since=now, last_at=now, kind="bot_refused", reason=reason, notified_at=was.notified_at)
    await _write(db, NotificationProvider, provider_id, was, state)

    if delivery.outcome in ("delivered", "chats_refused") and delivery.chats:
        await _record_chats(db, provider_id, delivery, now)


async def _record_chats(db: AsyncSession, provider_id: int, delivery: Delivery, now: datetime) -> None:
    rows = await db.execute(
        select(TelegramChat.id, TelegramChat.chat_id, *_state_columns(TelegramChat)).where(
            TelegramChat.provider_id == provider_id, TelegramChat.is_active.is_(True)
        )
    )
    # Both numbers: SQLite may have given a deleted chat's row number to another chat.
    known = {(row["id"], row["chat_id"]): Failure.of(row) for row in rows.mappings()}
    for chat in sorted(delivery.chats, key=lambda chat: chat.row_id):
        was = known.get((chat.row_id, chat.chat_id))
        if was is not None:
            state = _delivered(was, now) if chat.ok else _lost(was, _reason(chat.reason, chat.cause), now)
            await _write(db, TelegramChat, chat.row_id, was, state)
