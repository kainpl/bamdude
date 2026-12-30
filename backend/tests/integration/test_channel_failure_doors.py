"""What a person's own doors do to the failure state (spec notification-channel-failure, «Кнопки «Тест»», the resets)."""

import json
from datetime import datetime
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, update

from backend.app.models.notification import NotificationProvider
from backend.app.models.telegram_chat import TelegramChat
from backend.app.services import channel_failures, telegram_bot
from backend.app.services.notification_delivery import ChatDelivery, Delivery
from backend.app.services.notification_service import notification_service

pytestmark = pytest.mark.asyncio

T0 = datetime(2026, 12, 29, 2, 10)
OK = Delivery(True, "sent")
REFUSED = Delivery(False, "HTTP 500")
FAILURE = {
    "failure_since": T0,
    "failure_last_at": T0,
    "failure_kind": "delivery",
    "failure_reason": "HTTP 500",
    "failure_notified_at": T0,
}
CLEAN = dict.fromkeys([*FAILURE, "failure_ended_at"])
QUIET = {**CLEAN, "failure_notified_at": T0}  # over without a word; the six hours stay


@pytest.fixture
def sent(monkeypatch):
    """What the test message's sender answers."""
    sender = AsyncMock(return_value=OK)
    monkeypatch.setattr(notification_service, "send_test_notification", sender)
    return sender


@pytest.fixture(autouse=True)
def no_bot(monkeypatch):
    monkeypatch.setattr(telegram_bot, "restart_telegram_bot", AsyncMock())


@pytest.fixture
async def phone(db_session, notification_provider_factory):
    """An ntfy channel in the middle of a failure administrators were told about."""
    row = await notification_provider_factory(name="Phone")
    await db_session.execute(update(NotificationProvider).where(NotificationProvider.id == row.id).values(**FAILURE))
    await db_session.commit()
    return row.id


@pytest.fixture
async def bot(db_session, notification_provider_factory):
    """A bot and two of its chats, all three failing."""
    row = await notification_provider_factory(name="Bot", provider_type="telegram", config={"bot_token": "123:CANARY"})
    for number in (11, 12):
        db_session.add(TelegramChat(chat_id=number, provider_id=row.id, label=f"c{number}", is_active=True, **FAILURE))
    await db_session.execute(update(NotificationProvider).where(NotificationProvider.id == row.id).values(**FAILURE))
    await db_session.commit()
    return row.id


@pytest.fixture
def state(async_client):
    from backend.app.core import database

    async def read(row_id, model=NotificationProvider):
        async with database.async_session() as db:
            row = (await db.execute(select(model.__table__).where(model.id == row_id))).mappings().one()
        return {name: row[name] for name in CLEAN}

    return read


@pytest.fixture
def chat_ids(async_client):
    from backend.app.core import database

    async def read(bot_id):
        async with database.async_session() as db:
            query = select(TelegramChat.id).where(TelegramChat.provider_id == bot_id).order_by(TelegramChat.chat_id)
            return (await db.execute(query)).scalars().all()

    return read


class TestTheTestButton:
    async def test_a_delivered_test_ends_the_failure_without_a_word(self, async_client, sent, phone, state):
        assert (await async_client.post(f"/api/v1/notifications/{phone}/test")).json()["success"] is True
        assert await state(phone) == QUIET

    async def test_test_all_does_the_same(self, async_client, sent, phone, state):
        await async_client.post("/api/v1/notifications/test-all")
        assert await state(phone) == QUIET

    async def test_a_failure_that_is_over_and_untold_goes_too(self, async_client, db_session, sent, phone, state):
        ended = {"failure_ended_at": T0, "failure_notified_at": None}
        await db_session.execute(update(NotificationProvider).values(**ended))
        await db_session.commit()
        await async_client.post(f"/api/v1/notifications/{phone}/test")
        assert await state(phone) == CLEAN

    async def test_a_failed_test_begins_and_ends_nothing(
        self, async_client, sent, phone, state, notification_provider_factory
    ):
        sent.return_value = REFUSED
        well = (await notification_provider_factory(name="Well")).id
        for channel in (phone, well):
            answer = (await async_client.post(f"/api/v1/notifications/{channel}/test")).json()
            assert answer == {"success": False, "message": "HTTP 500"}
        await async_client.post("/api/v1/notifications/test-all")
        assert await state(phone) == {**CLEAN, **FAILURE}
        assert await state(well) == CLEAN

    async def test_unsaved_settings_say_nothing_of_the_saved_ones(self, async_client, sent, phone, state):
        draft = {"provider_type": "ntfy", "config": {"server": "https://ntfy.sh", "topic": "other"}}
        for path in (f"{phone}/test-config", "test-config"):
            answer = await async_client.post(f"/api/v1/notifications/{path}", json=draft)
            assert answer.json()["success"] is True, answer.text
        assert await state(phone) == {**CLEAN, **FAILURE}

    async def test_only_the_chats_the_test_reached(self, async_client, sent, bot, state, chat_ids):
        first, second = await chat_ids(bot)
        chats = (ChatDelivery(first, 11, "c11", True), ChatDelivery(second, 12, "c12", False, "HTTP 403"))
        sent.return_value = Delivery(True, "1 of 2", chats=chats)
        await async_client.post(f"/api/v1/notifications/{bot}/test")
        assert await state(bot) == QUIET
        assert await state(first, TelegramChat) == QUIET
        assert await state(second, TelegramChat) == {**CLEAN, **FAILURE}

    async def test_the_bots_own_failure_is_ended_by_the_bot(self, async_client, db_session, sent, bot, state):
        await db_session.execute(update(NotificationProvider).values(failure_kind="bot_silent"))
        await db_session.commit()
        await async_client.post(f"/api/v1/notifications/{bot}/test")
        still_silent = {**CLEAN, **FAILURE, "failure_kind": "bot_silent"}
        assert await state(bot) == {**still_silent, "failure_last_at": None, "failure_reason": None}

    async def test_an_answer_to_settings_changed_since(self, async_client, db_session, sent, phone, state):
        async def saved_meanwhile(*_args, **_kwargs):
            await db_session.execute(update(NotificationProvider).values(config='{"topic": "new"}'))
            await db_session.commit()
            return OK

        sent.side_effect = saved_meanwhile
        await async_client.post(f"/api/v1/notifications/{phone}/test")
        assert await state(phone) == {**CLEAN, **FAILURE}

    async def test_a_chats_own_test(self, async_client, db_session, monkeypatch, bot, state, chat_ids):
        first, second = await chat_ids(bot)
        await db_session.execute(update(NotificationProvider).values(last_error="HTTP 500", last_error_at=T0))
        await db_session.commit()
        monkeypatch.setattr(telegram_bot, "send_message", AsyncMock(return_value=False))
        assert (await async_client.post(f"/api/v1/telegram/chats/{first}/test")).status_code == 500
        assert await state(first, TelegramChat) == {**CLEAN, **FAILURE}
        monkeypatch.setattr(telegram_bot, "send_message", AsyncMock(return_value=True))
        assert (await async_client.post(f"/api/v1/telegram/chats/{first}/test")).status_code == 200
        assert await state(first, TelegramChat) == QUIET
        assert await state(bot) == QUIET, "Telegram took a message with this token"
        assert (await async_client.get(f"/api/v1/notifications/{bot}")).json()["last_error"] is None
        assert await state(second, TelegramChat) == {**CLEAN, **FAILURE}

    async def test_a_chats_own_test_under_a_silent_bot(self, async_client, db_session, monkeypatch, bot, chat_ids):
        first, _second = await chat_ids(bot)
        silent = {"failure_kind": "bot_silent", "last_error": "HTTP 500", "last_error_at": T0}
        await db_session.execute(update(NotificationProvider).values(**silent))
        await db_session.commit()
        monkeypatch.setattr(telegram_bot, "send_message", AsyncMock(return_value=True))
        assert (await async_client.post(f"/api/v1/telegram/chats/{first}/test")).status_code == 200
        shown = (await async_client.get(f"/api/v1/notifications/{bot}")).json()
        assert (shown["failure_kind"], shown["failure_last_at"]) == ("bot_silent", None)
        assert shown["last_error"] is None, "the bot's return would find no lost message to take it off by"


class TestWhatTheApiShows:
    SHOWN = {
        "failing_since": "2026-12-29T02:10:00",
        "failure_last_at": "2026-12-29T02:10:00",
        "failure_kind": "delivery",
        "failure_reason": "HTTP 500",
    }

    async def test_an_open_failure_of_a_channel_and_of_a_chat(self, async_client, db_session, bot, chat_ids):
        first, _ = await chat_ids(bot)
        await db_session.execute(update(TelegramChat).where(TelegramChat.id == first).values(failure_ended_at=T0))
        await db_session.commit()
        nothing = dict.fromkeys(self.SHOWN)

        channel = (await async_client.get(f"/api/v1/notifications/{bot}")).json()
        ended, failing = (await async_client.get("/api/v1/telegram/chats")).json()
        for row, expected in ((channel, self.SHOWN), (ended, nothing), (failing, self.SHOWN)):
            assert {name: row[name] for name in expected} == expected

    async def test_nobody_writes_it_through_the_api(self, async_client, phone, state):
        await async_client.patch(f"/api/v1/notifications/{phone}", json={"name": "x", "failure_last_at": None})
        assert await state(phone) == {**CLEAN, **FAILURE}


class TestAChannelIsChanged:
    @pytest.mark.parametrize(
        "change",
        [
            {"config": {"server": "https://ntfy.sh", "topic": "new"}},
            {"enabled": False},
            {"provider_type": "discord", "config": {"webhook_url": "https://discord.com/api/webhooks/1/x"}},
        ],
    )
    async def test_it_starts_afresh(self, async_client, phone, state, change):
        answer = await async_client.patch(f"/api/v1/notifications/{phone}", json=change)
        assert answer.status_code == 200, answer.text
        assert await state(phone) == CLEAN

    async def test_other_edits_leave_the_failure(self, async_client, db_session, phone, state):
        stored = json.loads(await db_session.scalar(select(NotificationProvider.config)))
        for change in (
            {"name": "Mobile"},
            {"daily_digest_time": "09:00"},
            {"enabled": True},
            {"config": dict(reversed(stored.items()))},
        ):
            answer = await async_client.patch(f"/api/v1/notifications/{phone}", json=change)
            assert answer.status_code == 200, answer.text
        assert await state(phone) == {**CLEAN, **FAILURE}

    async def test_its_chats_start_afresh_with_it(self, async_client, bot, state, chat_ids):
        channel_failures._silent_looks[bot] = 3
        await async_client.patch(f"/api/v1/notifications/{bot}", json={"config": {"bot_token": "123:FIXED"}})
        assert [await state(bot), *[await state(c, TelegramChat) for c in await chat_ids(bot)]] == [CLEAN] * 3
        assert bot not in channel_failures._silent_looks

    async def test_deleting_it_takes_its_chats(self, async_client, db_session, bot, chat_ids):
        assert (await async_client.delete(f"/api/v1/notifications/{bot}")).status_code == 200
        assert await chat_ids(bot) == []


class TestAChatIsChanged:
    async def test_switching_it_off_starts_it_afresh(self, async_client, bot, state, chat_ids):
        first, second = await chat_ids(bot)
        assert (await async_client.put(f"/api/v1/telegram/chats/{first}", json={"is_active": False})).status_code == 200
        assert await state(first, TelegramChat) == CLEAN
        assert await state(second, TelegramChat) == {**CLEAN, **FAILURE}
        assert await state(bot) == {**CLEAN, **FAILURE}

    async def test_other_edits_leave_the_failure(self, async_client, bot, state, chat_ids):
        first, _ = await chat_ids(bot)
        for change in ({"label": "Renamed"}, {"is_active": True}):
            assert (await async_client.put(f"/api/v1/telegram/chats/{first}", json=change)).status_code == 200
        assert await state(first, TelegramChat) == {**CLEAN, **FAILURE}


class TestHomeAssistantIsMoved:
    @pytest.fixture
    async def home(self, async_client, db_session, phone, notification_provider_factory, monkeypatch):
        for name in ("HA_URL", "HA_TOKEN"):
            monkeypatch.delenv(name, raising=False)
        row = await notification_provider_factory(name="Home", provider_type="homeassistant", config={})
        saved = {"ha_url": "http://ha.local:8123", "ha_token": "one"}
        assert (await async_client.put("/api/v1/settings/", json=saved)).status_code == 200
        await db_session.execute(
            update(NotificationProvider).where(NotificationProvider.id == row.id).values(**FAILURE)
        )
        await db_session.commit()
        return row.id

    @pytest.mark.parametrize("change", [{"ha_token": "two"}, {"ha_url": "http://ha.new:8123", "ha_token": "one"}])
    async def test_its_channels_start_afresh(self, async_client, home, phone, state, change):
        answer = await async_client.put("/api/v1/settings/", json=change)
        assert answer.status_code == 200, answer.text
        assert await state(home) == CLEAN
        assert await state(phone) == {**CLEAN, **FAILURE}, "another kind of channel"

    async def test_the_same_values_change_nothing(self, async_client, home, state):
        same = {"ha_url": "http://ha.local:8123", "ha_token": "one", "currency": "UAH"}
        assert (await async_client.put("/api/v1/settings/", json=same)).status_code == 200
        assert await state(home) == {**CLEAN, **FAILURE}
