"""The failure state of a notification channel and of a Telegram chat: its one writer.

A sender only records what became of a message (:func:`record`). Once a minute :func:`review` reads those facts
beside the state of the bots, and :func:`step` alone says whether a failure is over and whether administrators are
to be told: once per failure, and not more often than every six hours. A notice and ``failure_notified_at`` are one
commit, so a restart repeats nothing.

Spec: notification-channel-failure. Rule: ``docs/development/invariants/notifications.md``.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass, fields, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from sqlalchemy import ColumnElement, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.i18n import current_language, t
from backend.app.models.notification import NotificationProvider
from backend.app.models.telegram_chat import TelegramChat
from backend.app.services.notification_delivery import Cause, Delivery, connection_error

logger = logging.getLogger(__name__)

COOLDOWN = timedelta(hours=6)
# How long Telegram may leave a bot without an answer before that is a failure: five looks, a minute apart, after
# the first. Counted, not timed: a computer that slept, or whose clock was set, has not been waiting.
BOT_SILENT_LOOKS = 5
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


def shown(row: Any) -> dict[str, Any]:
    """What the API tells of the failure of a channel or a chat: nothing once it is over."""
    failure = Failure.of(row)
    if not failure.open:
        failure = Failure()
    return {
        "failing_since": failure.since,
        "failure_last_at": failure.last_at,
        "failure_kind": failure.kind,
        "failure_reason": failure.reason,
    }


def step(
    failure: Failure,
    *,
    now: datetime,
    enabled: bool = True,
    bot: BotFact | None = None,
    integration_on: bool | None = None,
) -> tuple[Failure, Tell | None]:
    """The state after one look at it, and what to tell administrators.

    ``integration_on`` is the switch in Settings of the service the channel goes through; ``None`` without one.
    """
    if not enabled:
        return Failure(notified_at=failure.notified_at), None
    failure = _as_seen(failure, bot, integration_on, now)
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


def _as_seen(failure: Failure, bot: BotFact | None, integration_on: bool | None, now: datetime) -> Failure:
    """The failure as what stands behind the channel leaves it now."""
    if integration_on is None:
        return _with_bot(failure, bot, now)
    off = failure.open and failure.kind == "integration_off"
    if not integration_on and not off:
        # A message lost before is no longer why nothing comes.
        return Failure(since=now, kind="integration_off", notified_at=failure.notified_at)
    return replace(failure, ended_at=now) if integration_on and off else failure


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


async def hold(db: AsyncSession, provider_id: int, *conditions: ColumnElement[bool]) -> bool:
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
    """A message that came through ends the messages' failure. The bot's own is ended by the bot alone; what it had
    cost by then is no longer the last message."""
    if not failure.open:
        return failure
    if failure.kind == "delivery":
        return replace(failure, ended_at=now)
    return replace(failure, last_at=None, reason=None)


async def record(db: AsyncSession, provider_id: int, delivery: Delivery, *, sent_config: str, now: datetime) -> None:
    """What became of one message, or of one digest, of a channel. The caller commits.

    ``sent_config`` is the channel's ``config`` the message went out with: an answer to settings a person has
    changed since says nothing about the new ones.
    """
    if delivery.outcome in ("skipped", "own"):
        return
    if not await hold(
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


# ── What a person's own doors change ──────────────────────────────────────────
#
# Nobody is told of these: the person is at the page. None of them commits.


async def _clear(db: AsyncSession, owner: Owner, *conditions: ColumnElement[bool], keep_notice: bool = False) -> None:
    cleared = Failure().columns()
    if keep_notice:
        del cleared["failure_notified_at"]
    await db.execute(
        update(owner)
        .where(*conditions)
        .values(**cleared, updated_at=owner.updated_at)
        .execution_options(synchronize_session=False)
    )


async def tested(db: AsyncSession, provider_id: int, delivery: Delivery, *, sent_config: str) -> None:
    """A test message of a saved channel that came through ends what it proves over; one that did not says nothing."""
    if delivery.outcome != "delivered":
        return
    if not await hold(db, provider_id, NotificationProvider.config == sent_config):
        return
    await _messages_get_through(db, provider_id)
    for chat in sorted(delivery.chats, key=lambda chat: chat.row_id):
        if chat.ok:
            await _chat_is_reached(db, chat.row_id, chat.chat_id)


async def chat_tested(db: AsyncSession, provider_id: int, row_id: int, chat_id: int) -> None:
    """A test message of one chat came through: Telegram took it with the channel's token."""
    if await hold(db, provider_id):
        row = await db.execute(
            select(*_state_columns(NotificationProvider)).where(NotificationProvider.id == provider_id)
        )
        was = Failure.of(row.mappings().one())
        if was.open:
            # The card has no newer success to hide the old error behind, whatever kind the failure became.
            await _forget_old_error(db, provider_id, was)
        await _messages_get_through(db, provider_id)
        await _chat_is_reached(db, row_id, chat_id)


async def _messages_get_through(db: AsyncSession, provider_id: int) -> None:
    model = NotificationProvider
    await _clear(db, model, model.id == provider_id, model.failure_kind == "delivery", keep_notice=True)
    # The bot's own failure is ended by the bot alone, and no longer names a lost message.
    await db.execute(
        update(model)
        .where(model.id == provider_id, model.failure_kind != "delivery")
        .values(failure_last_at=None, failure_reason=None, updated_at=model.updated_at)
        .execution_options(synchronize_session=False)
    )


async def _chat_is_reached(db: AsyncSession, row_id: int, chat_id: int) -> None:
    await _clear(db, TelegramChat, TelegramChat.id == row_id, TelegramChat.chat_id == chat_id, keep_notice=True)


async def reset_channel(db: AsyncSession, provider_id: int) -> None:
    """Other settings, another type, switched off or on: what was known, and the six hours, were about the old ones."""
    await _clear(db, NotificationProvider, NotificationProvider.id == provider_id)
    await _clear(db, TelegramChat, TelegramChat.provider_id == provider_id)
    _silent_looks.pop(provider_id, None)


async def reset_channels_of_type(db: AsyncSession, provider_type: str) -> None:
    """The service all channels of one type share was moved. For a type whose channels have no chats."""
    await _clear(db, NotificationProvider, NotificationProvider.provider_type == provider_type)


async def reset_chat(db: AsyncSession, row_id: int) -> None:
    """A chat was switched off or on."""
    await _clear(db, TelegramChat, TelegramChat.id == row_id)


# ── The review ────────────────────────────────────────────────────────────────

FAILED = "notification_channel_failed"
RECOVERED = "notification_channel_recovered"

_silent_looks: dict[int, int] = {}  # channel id -> looks in a row at which Telegram left its bot unanswered
_postponed: set[int] = set()  # channels whose notice could not be written; said in the log once


def _look_at_bots(provider_ids: Iterable[int]) -> dict[int, BotFact]:
    """What the bots' states say now; nothing for a bot that is just starting."""
    from backend.app.services.telegram_bot import bot_status

    facts: dict[int, BotFact] = {}
    asked = set(provider_ids)
    for provider_id in asked:
        status = bot_status(provider_id)
        if status is None:
            continue
        if status.state != "connecting":
            _silent_looks.pop(provider_id, None)
            facts[provider_id] = status.state
            continue
        _silent_looks[provider_id] = _silent_looks.get(provider_id, 0) + 1
        if _silent_looks[provider_id] > BOT_SILENT_LOOKS:
            facts[provider_id] = "silent"
    for provider_id in _silent_looks.keys() - asked:
        del _silent_looks[provider_id]
    return facts


async def review(*, now: datetime | None = None, session_factory=None) -> None:
    """Look at every channel once and tell administrators what they have not been told.

    A healthy farm is only read: the write transaction is opened for a channel whose state is about to change.
    """
    if session_factory is None:
        from backend.app.core.database import async_session as session_factory

    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    async with session_factory() as db:
        channels = (
            (
                await db.execute(
                    select(*_channel_columns()).where(
                        or_(
                            NotificationProvider.failure_since.is_not(None),
                            NotificationProvider.enabled.is_(True)
                            & NotificationProvider.provider_type.in_(("telegram", "homeassistant")),
                        )
                    )
                )
            )
            .mappings()
            .all()
        )
        chats = (
            (await db.execute(_chats_query(NotificationProvider.config).where(TelegramChat.failure_since.is_not(None))))
            .mappings()
            .all()
        )
        switches = {row["id"]: await _integration_on(db, row) for row in channels}
    bots = _look_at_bots(row["id"] for row in channels if row["enabled"] and row["provider_type"] == "telegram")

    due: dict[int, str] = {}  # channel id -> the settings it was seen with
    for row in channels:
        was = Failure.of(row)
        seen = {"bot": bots.get(row["id"]), "integration_on": switches[row["id"]]}
        if step(was, now=now, enabled=bool(row["enabled"]), **seen) != (was, None):
            due[row["id"]] = row["config"]
    for row in chats:
        was = Failure.of(row)
        if step(was, now=now, enabled=_hears(row)) != (was, None):
            due[row["provider_id"]] = row["config"]

    for provider_id, config in sorted(due.items()):
        try:
            await _settle(session_factory, provider_id, config, bots.get(provider_id), now)
            _postponed.discard(provider_id)
        except Exception as exc:
            if provider_id not in _postponed:
                _postponed.add(provider_id)
                logger.warning(
                    "Failure notice of notification channel %s postponed (%s)", provider_id, type(exc).__name__
                )


async def _integration_on(db: AsyncSession, channel: Any) -> bool | None:
    """Whether the integration a channel goes through is on in Settings; ``None`` for a channel of its own."""
    from backend.app.services.homeassistant import integration_is_on

    return await integration_is_on(db) if channel["provider_type"] == "homeassistant" else None


def _channel_columns() -> list[Any]:
    model = NotificationProvider
    return [model.id, model.name, model.provider_type, model.enabled, model.config, *_state_columns(model)]


def _chats_query(*more: Any):
    model = TelegramChat
    return select(
        model.id,
        model.provider_id,
        model.chat_id,
        model.label,
        model.is_active,
        NotificationProvider.enabled,
        *more,
        *_state_columns(model),
    ).join(NotificationProvider, NotificationProvider.id == model.provider_id)


def _hears(chat: Any) -> bool:
    return bool(chat["is_active"] and chat["enabled"])


async def _settle(session_factory, provider_id: int, config: str, bot: BotFact | None, now: datetime) -> None:
    """One channel and its chats: the notices, and the state that says they were given, in one commit."""
    from backend.app.services import notification_inbox

    batches = []
    async with session_factory() as db:
        # Saved with other settings since the look: what the bot's state said was about the old ones.
        if not await hold(db, provider_id, NotificationProvider.config == config):
            return
        row = (
            (await db.execute(select(*_channel_columns()).where(NotificationProvider.id == provider_id)))
            .mappings()
            .one()
        )
        was, enabled = Failure.of(row), bool(row["enabled"])
        # Asked again: a person may have switched it since the look.
        switch = await _integration_on(db, row)
        state, tell = step(was, now=now, enabled=enabled, bot=bot, integration_on=switch)
        # The failure the notice is about: ``state`` is already cleared when it is over.
        told = _as_seen(was, bot, switch, now) if enabled else was

        rows = await db.execute(
            _chats_query()
            .where(TelegramChat.provider_id == provider_id, TelegramChat.failure_since.is_not(None))
            .order_by(TelegramChat.id)
        )
        chats = [
            (chat, Failure.of(chat), step(Failure.of(chat), now=now, enabled=_hears(chat))) for chat in rows.mappings()
        ]

        name, url = row["name"], f"/settings?tab=notifications&provider={provider_id}"
        if tell is not None:
            episode = f"p{provider_id}:{told.since.isoformat()}"
            batches.append(await _stage(db, tell, name, _channel_text(told, tell), episode, url))
        lost = [(chat, failure, tell) for chat, failure, (_, tell) in chats if tell in ("failed", "failed_and_over")]
        back = [chat for chat, _, (_, tell) in chats if tell == "recovered"]
        episode = f"c{provider_id}:{now.isoformat()}"
        if lost:
            who = _chats_name(name, [chat for chat, _, _ in lost])
            batches.append(await _stage(db, "failed", who, _chats_text(lost), episode, url))
        if back:
            who = _chats_name(name, back)
            batches.append(await _stage(db, "recovered", who, _say("works"), episode, url))

        await _write(db, NotificationProvider, provider_id, was, state)
        if was.open and not told.open:
            await _forget_old_error(db, provider_id, was)
        for chat, failure, (chat_state, _) in chats:
            await _write(db, TelegramChat, chat["id"], failure, chat_state)
        await db.commit()
    for batch in batches:
        await notification_inbox.dispatch_staged(batch)


async def _stage(db: AsyncSession, tell: Tell, channel: str, what: str, episode: str, url: str):
    from backend.app.services import notification_inbox
    from backend.app.services.notification_service import render_internal_event

    event = RECOVERED if tell == "recovered" else FAILED
    title, message = await render_internal_event(db, event, {"channel": channel, "what": what})
    return await notification_inbox.stage_admin_event(
        db, event_type=event, episode_id=episode, title=title, message=message, extra_data={"url": url}
    )


# ── The words ─────────────────────────────────────────────────────────────────


def _say(key: str, **values: Any) -> str:
    return t(current_language(), "notify_ui", f"channel_failure.{key}", **values)


_WHAT_FAILS = {"bot_refused": "refused", "integration_off": "integration_off"}


def _channel_text(failure: Failure, tell: Tell) -> str:
    if tell == "recovered":
        return _say("works")
    text = (
        _say("lost", reason=_clause(failure.reason))
        if failure.kind == "delivery"
        else _say(_WHAT_FAILS.get(failure.kind, "silent"))
    )
    return f"{text} {_say('works_since')}" if tell == "failed_and_over" else text


def _chats_text(lost: list[tuple[Any, Failure, Tell]]) -> str:
    lines = [
        _say(
            "chat_line" if tell == "failed" else "chat_line_back",
            chat=_chat_name(chat),
            reason=_clause(failure.reason),
        )
        for chat, failure, tell in lost
    ]
    return "\n".join([_say("chats_lost"), *lines])


def _chats_name(channel: str, chats: list[Any]) -> str:
    if len(chats) == 1:
        return _say("one_chat", channel=channel, chat=_chat_name(chats[0]))
    return _say("several_chats", channel=channel, count=len(chats))


def _chat_name(chat: Any) -> str:
    return chat["label"] or str(chat["chat_id"])


def _clause(reason: str | None) -> str:
    """A reason to stand inside our sentence, which has its own full stop."""
    return (reason or "").rstrip(" .")
