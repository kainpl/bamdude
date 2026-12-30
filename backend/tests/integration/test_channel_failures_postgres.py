"""The failure state of a channel under PostgreSQL's row locks (spec notification-channel-failure, «Дані»)."""

import asyncio
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.app import i18n
from backend.app.models.notification import NotificationProvider
from backend.app.models.settings import Settings
from backend.app.models.telegram_chat import TelegramChat
from backend.app.models.user import User
from backend.app.models.user_notification import UserNotification
from backend.app.services import channel_failures, locale_updater, notification_service, telegram_bot
from backend.app.services.notification_delivery import ChatDelivery, Delivery
from backend.tests import embedded_pg_cluster

pytestmark = [pytest.mark.integration, pytest.mark.slow]
pytest.importorskip("embedded_postgres")

T0 = datetime(2026, 12, 29, 2, 10)
CONFIG = '{"bot_token": "123:CANARY"}'
LOST = Delivery(False, "HTTP 500")


@pytest.fixture
async def farm(monkeypatch):
    """A bot with one chat, linked to its administrator, on a PostgreSQL of its own."""
    url, name = await embedded_pg_cluster.database_for_test(monkeypatch)
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(notification_service, "_internal_templates_ready", True)
    monkeypatch.setattr(i18n, "_current_language", "en")
    monkeypatch.setattr(telegram_bot, "bot_status", lambda _id: None)
    try:
        async with sessions() as db:
            await locale_updater._update_notification_templates(db, "en")
            db.add(Settings(key="language", value="en"))
            admin = User(username=str(uuid.uuid4()), password_hash="x", role="admin", is_active=True)
            bot = NotificationProvider(name="Bot", provider_type="telegram", enabled=True, config=CONFIG)
            db.add_all([admin, bot])
            await db.flush()
            chat = TelegramChat(chat_id=42, provider_id=bot.id, label="Ivan", is_active=True, user_id=admin.id)
            db.add(chat)
            await db.commit()
            ids = bot.id, chat.id, admin.id
        yield sessions, *ids
    finally:
        await engine.dispose()
        await embedded_pg_cluster.drop_database(name)


async def _record(sessions, bot_id, delivery, minutes, *, linger=0.0):
    async with sessions() as db:
        now = T0 + timedelta(minutes=minutes)
        await channel_failures.record(db, bot_id, delivery, sent_config=CONFIG, now=now)
        await asyncio.sleep(linger)
        await db.commit()


async def _chat_lost(sessions, bot_id, chat_id, minutes):
    chats = (ChatDelivery(chat_id, 42, "Ivan", False, "HTTP 403: blocked"),)
    await _record(sessions, bot_id, Delivery(False, "x", outcome="chats_refused", chats=chats), minutes)


async def _scalars(sessions, query):
    async with sessions() as db:
        return (await db.execute(query)).scalars().all()


async def test_two_messages_lost_at_once_are_one_failure_and_one_notice(farm):
    sessions, bot_id, *_ = farm
    await asyncio.wait_for(
        asyncio.gather(*(_record(sessions, bot_id, LOST, minute, linger=0.3) for minute in (0, 1))), 30
    )
    [since] = await _scalars(sessions, select(NotificationProvider.failure_since))
    [last] = await _scalars(sessions, select(NotificationProvider.failure_last_at))
    assert since in (T0, T0 + timedelta(minutes=1)) and last is not None

    reviews = (channel_failures.review(now=T0 + timedelta(minutes=2), session_factory=sessions) for _ in range(2))
    await asyncio.wait_for(asyncio.gather(*reviews), 30)
    assert len(await _scalars(sessions, select(UserNotification.id))) == 1


async def test_the_review_beside_deleting_the_channel(farm):
    sessions, bot_id, chat_id, _ = farm
    await _chat_lost(sessions, bot_id, chat_id, 0)
    held = asyncio.Event()

    async def deleted():
        async with sessions() as db:
            await channel_failures.hold(db, bot_id)
            held.set()
            await asyncio.sleep(0.5)
            await db.execute(delete(TelegramChat).where(TelegramChat.provider_id == bot_id))
            await db.execute(delete(NotificationProvider).where(NotificationProvider.id == bot_id))
            await db.commit()

    async def reviewed():
        await held.wait()
        await channel_failures.review(now=T0 + timedelta(minutes=1), session_factory=sessions)

    await asyncio.wait_for(asyncio.gather(deleted(), reviewed()), 30)
    assert await _scalars(sessions, select(NotificationProvider.id)) == []
    assert await _scalars(sessions, select(UserNotification.id)) == []


async def test_the_review_beside_deleting_the_person_of_a_chat(farm, caplog):
    sessions, bot_id, chat_id, admin_id = farm
    await _chat_lost(sessions, bot_id, chat_id, 0)
    held = asyncio.Event()

    async def deleted():
        async with sessions() as db:
            await db.execute(text("SELECT id FROM users WHERE id = :id FOR UPDATE"), {"id": admin_id})
            held.set()
            await asyncio.sleep(0.5)
            # PostgreSQL's own ON DELETE SET NULL writes the chat's row from here.
            await db.execute(update(TelegramChat).where(TelegramChat.user_id == admin_id).values(user_id=None))
            await db.execute(delete(User).where(User.id == admin_id))
            await db.commit()

    async def reviewed():
        await held.wait()
        await channel_failures.review(now=T0 + timedelta(minutes=1), session_factory=sessions)

    await asyncio.wait_for(asyncio.gather(deleted(), reviewed()), 30)
    assert await _scalars(sessions, select(User.id)) == []
    # The administrators changed under this look: it wrote nothing, and the next one does.
    assert "postponed (HTTPException)" in caplog.text
    await channel_failures.review(now=T0 + timedelta(minutes=2), session_factory=sessions)
    [told] = await _scalars(sessions, select(TelegramChat.failure_notified_at))
    assert told == T0 + timedelta(minutes=2)
