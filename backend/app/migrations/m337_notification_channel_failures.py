"""When a notification channel or a Telegram chat stopped delivering (spec notification-channel-failure).

Six columns on ``notification_providers`` and ``telegram_chats``: when the failure began, the last message
it cost, when it ended, what it is, why, and when administrators were last told. A row, not a table of
failures: SQLite hands a deleted channel's number to the next one, which would inherit its failure.

The seed adds the new event to every stored subscription list of the web inbox. A stored list is a full
selection, so an event born later is off in it -- the rule for every other event. Not for this one: whoever
ever changed a subscription would never hear that their channels are dead, and nothing else says it. An
empty list ("send me nothing") stays empty; NULL, and the JSON ``null`` the subscriptions page's reset
writes, mean the defaults, which have the event already.

DEBUG re-runs the newest migration at every start, so ``replay`` adds columns only: otherwise the event
would come back each time somebody switched it off.
"""

from sqlalchemy import JSON, Integer, column, select, table, update

from backend.app.migrations.helpers import add_column

version = 337
name = "notification_channel_failures"

EVENT = "notification_channel_failed"

_users = table("users", column("id", Integer), column("inbox_events", JSON))


async def upgrade(conn):
    for owner in ("notification_providers", "telegram_chats"):
        for definition in (
            "failure_since DATETIME",
            "failure_last_at DATETIME",
            "failure_ended_at DATETIME",
            "failure_kind VARCHAR(20)",
            "failure_reason TEXT",
            "failure_notified_at DATETIME",
        ):
            await add_column(conn, owner, definition)


replay = upgrade


async def seed(session_factory):
    async with session_factory() as db:
        for user_id, events in (await db.execute(select(_users.c.id, _users.c.inbox_events))).all():
            if isinstance(events, list) and events and EVENT not in events:
                await db.execute(update(_users).where(_users.c.id == user_id).values(inbox_events=[*events, EVENT]))
        await db.commit()
