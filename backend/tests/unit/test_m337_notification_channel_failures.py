"""m337: the columns are added empty, and the new event joins the stored subscriptions once."""

import json

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.app.migrations import m337_notification_channel_failures as m337

COLUMNS = {
    "failure_since",
    "failure_last_at",
    "failure_ended_at",
    "failure_kind",
    "failure_reason",
    "failure_notified_at",
}


@pytest.fixture
async def engine(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'old.db'}")
    async with engine.begin() as conn:
        await conn.execute(text("CREATE TABLE notification_providers (id INTEGER PRIMARY KEY, name TEXT)"))
        await conn.execute(text("CREATE TABLE telegram_chats (id INTEGER PRIMARY KEY, chat_id INTEGER)"))
        await conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, inbox_events JSON)"))
        await conn.execute(text("INSERT INTO notification_providers VALUES (1, 'Bot')"))
        await conn.execute(text("INSERT INTO telegram_chats VALUES (1, 42)"))
        for user_id, events in enumerate((None, "null", "[]", '["print_failed"]'), start=1):
            await conn.execute(text("INSERT INTO users VALUES (:id, :events)"), {"id": user_id, "events": events})
    yield engine
    await engine.dispose()


async def _subscriptions(engine):
    async with engine.connect() as conn:
        rows = (await conn.execute(text("SELECT inbox_events FROM users ORDER BY id"))).scalars().all()
    return [row if row is None else json.loads(row) for row in rows]


async def test_both_tables_get_their_columns_empty(engine):
    async with engine.begin() as conn:
        await m337.upgrade(conn)
        await m337.upgrade(conn)
        for owner in ("notification_providers", "telegram_chats"):
            row = (await conn.execute(text(f"SELECT * FROM {owner}"))).mappings().one()
            assert set(row) >= COLUMNS
            assert {row[column] for column in COLUMNS} == {None}


async def test_the_event_joins_a_stored_selection_and_nothing_else(engine):
    sessions = async_sessionmaker(engine)
    await m337.seed(sessions)
    expected = [None, None, [], ["print_failed", "notification_channel_failed"]]
    assert await _subscriptions(engine) == expected
    await m337.seed(sessions)
    assert await _subscriptions(engine) == expected


async def test_a_development_start_does_not_switch_the_event_back_on(engine):
    async with engine.begin() as conn:
        await m337.replay(conn)
    assert await _subscriptions(engine) == [None, None, [], ["print_failed"]]
