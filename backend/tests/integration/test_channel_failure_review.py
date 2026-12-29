"""What administrators are told of a failing channel, case by case (spec notification-channel-failure, «Випадки»)."""

import json
import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import delete, event, select, update

from backend.app import i18n
from backend.app.models.notification import NotificationProvider
from backend.app.models.settings import Settings
from backend.app.models.telegram_chat import TelegramChat
from backend.app.models.user import User
from backend.app.models.user_notification import UserNotification
from backend.app.services import channel_failures, locale_updater, notification_service, telegram_bot
from backend.app.services.notification_delivery import ChatDelivery, Delivery
from backend.app.services.telegram_bot import BotStatus

pytestmark = pytest.mark.asyncio

T0 = datetime(2026, 12, 29, 2, 10)
FAILED, RECOVERED = channel_failures.FAILED, channel_failures.RECOVERED
OK = Delivery(True, "sent")
OFFLINE = Delivery.from_exception(httpx.ConnectError("name not resolved"))
SERVER_ERROR = Delivery(False, "HTTP 500: Internal Server Error.")
REVOKED = Delivery(False, "HTTP 401: Unauthorized", outcome="token_refused", about="token")
BLOCKED = "HTTP 403: bot was blocked by the user"


class Farm:
    """One administrator who hears of both events, and the clock of the test in minutes from T0."""

    def __init__(self, db, sessions):
        self.db, self.sessions, self.bots = db, sessions, {}

    async def channel(self, name="Телефон", kind="ntfy", config=None, **fields):
        row = NotificationProvider(
            name=name, provider_type=kind, enabled=True, config=json.dumps(config or {"topic": "farm"}), **fields
        )
        self.db.add(row)
        await self.db.commit()
        return row.id

    async def bot(self, name="Бот ферми", chats=("Іван", "Склад", None)):
        bot_id = await self.channel(name, "telegram", {"bot_token": "123:CANARY"})
        for number, label in enumerate(chats, start=100 * bot_id):
            self.db.add(TelegramChat(chat_id=number, provider_id=bot_id, label=label, is_active=True))
        await self.db.commit()
        self.bots[bot_id] = BotStatus("running")
        return bot_id

    async def sent(self, channel_id, delivery, minutes):
        async with self.sessions() as db:
            config = await db.scalar(select(NotificationProvider.config).where(NotificationProvider.id == channel_id))
            now = T0 + timedelta(minutes=minutes)
            await channel_failures.record(db, channel_id, delivery, sent_config=config, now=now)
            await db.commit()

    async def to_chats(self, bot_id, minutes, **reasons):
        """One message to every chat of the bot; ``reasons`` name, by row order, why a chat did not get it."""
        async with self.sessions() as db:
            chats = (
                (await db.execute(select(TelegramChat).where(TelegramChat.provider_id == bot_id).order_by("id")))
                .scalars()
                .all()
            )
            answers = tuple(
                ChatDelivery(
                    c.id, c.chat_id, c.label or str(c.chat_id), f"n{i}" not in reasons, reasons.get(f"n{i}", "")
                )
                for i, c in enumerate(chats)
            )
        some = any(answer.ok for answer in answers)
        outcome = "delivered" if some else "chats_refused"
        await self.sent(bot_id, Delivery(some, "detail", outcome=outcome, chats=answers), minutes)

    async def look(self, *minutes):
        for minute in minutes:
            await channel_failures.review(now=T0 + timedelta(minutes=minute))

    async def told(self):
        """The notices so far, oldest first, as (event, title, message)."""
        async with self.sessions() as db:
            rows = (await db.execute(select(UserNotification).order_by(UserNotification.id))).scalars().all()
            return [(row.event_type, row.title, row.message) for row in rows]

    async def state(self, channel_id, model=NotificationProvider):
        async with self.sessions() as db:
            return (await db.execute(select(model.__table__).where(model.id == channel_id))).mappings().one()


@pytest.fixture
async def farm(async_client, db_session, monkeypatch):
    from backend.app.core import database

    farm = Farm(db_session, database.async_session)
    monkeypatch.setattr(telegram_bot, "bot_status", lambda provider_id: farm.bots.get(provider_id))
    monkeypatch.setattr(notification_service, "_internal_templates_ready", True)
    monkeypatch.setattr(i18n, "_current_language", "uk")
    monkeypatch.setattr(channel_failures, "_silent_looks", {})
    monkeypatch.setattr(channel_failures, "_postponed", set())
    await locale_updater._update_notification_templates(db_session, "uk")
    await db_session.execute(update(User).values(inbox_events=[]))  # the client's own administrator
    await db_session.execute(delete(Settings).where(Settings.key == "language"))
    db_session.add(Settings(key="language", value="uk"))
    db_session.add(
        User(
            username=str(uuid.uuid4()),
            password_hash="x",
            role="admin",
            is_active=True,
            inbox_events=[FAILED, RECOVERED],
        )
    )
    await db_session.commit()
    return farm


class TestOneChannel:
    async def test_a_night_without_the_internet(self, farm):
        phone = await farm.channel()
        for minute in range(0, 200, 5):
            await farm.sent(phone, OFFLINE, minute)
            await farm.look(minute + 1)
        assert await farm.told() == [
            (
                FAILED,
                "Збій каналу сповіщень: Телефон",
                "Повідомлення не доставлено: немає зʼєднання із сервісом (name not resolved). "
                "BamDude не надсилає його повторно.",
            )
        ]
        await farm.sent(phone, OK, 210)
        await farm.look(211, 212)
        assert (await farm.told())[1:] == [
            (RECOVERED, "Канал сповіщень знову працює: Телефон", "Повідомлення знову доходять.")
        ]
        state = await farm.state(phone)
        assert [state[c] for c in state if c.startswith("failure_") and c != "failure_notified_at"] == [None] * 5

    async def test_the_notice_opens_the_channels_card(self, farm):
        phone = await farm.channel()
        await farm.sent(phone, OFFLINE, 0)
        await farm.look(1)
        async with farm.sessions() as db:
            row = (await db.execute(select(UserNotification))).scalars().one()
        assert row.extra_data == {"url": f"/settings?tab=notifications&provider={phone}"}
        assert row.severity == "error"

    async def test_a_connection_that_blinks_every_hour(self, farm):
        phone = await farm.channel()
        for hour in range(5):
            await farm.sent(phone, OFFLINE, hour * 60)
            await farm.look(hour * 60 + 1)
            await farm.sent(phone, OK, hour * 60 + 10)
            await farm.look(hour * 60 + 11)
        assert [kind for kind, *_ in await farm.told()] == [FAILED, RECOVERED]

    async def test_one_error_and_the_next_message_came_through(self, farm):
        phone = await farm.channel(name="Discord")
        await farm.sent(phone, SERVER_ERROR, 0)
        await farm.sent(phone, OK, 0.1)
        await farm.look(1, 2)
        assert await farm.told() == [
            (
                FAILED,
                "Збій каналу сповіщень: Discord",
                "Повідомлення не доставлено: HTTP 500: Internal Server Error. BamDude не надсилає його повторно. "
                "Відтоді канал знову працює.",
            )
        ]

    async def test_a_restart_in_the_middle_repeats_nothing(self, farm):
        bot = await farm.bot()
        farm.bots[bot] = BotStatus("refused", "Unauthorized")
        await farm.look(0)
        channel_failures._silent_looks.clear()
        farm.bots[bot] = None
        await farm.look(1)
        farm.bots[bot] = BotStatus("refused", "Unauthorized")
        await farm.look(2, 3)
        assert len(await farm.told()) == 1

    async def test_a_channel_switched_off_is_not_talked_of(self, farm):
        phone = await farm.channel()
        await farm.sent(phone, OFFLINE, 0)
        await farm.db.execute(update(NotificationProvider).values(enabled=False))
        await farm.db.commit()
        await farm.look(1)
        assert await farm.told() == []
        assert (await farm.state(phone))["failure_since"] is None

    async def test_a_wrong_address_corrected_to_another_wrong_one_is_told_at_once(self, farm, async_client):
        phone = await farm.channel()
        await farm.sent(phone, OFFLINE, 0)
        await farm.look(1)
        other = {"config": {"server": "https://ntfy.sh", "topic": "other"}}
        assert (await async_client.patch(f"/api/v1/notifications/{phone}", json=other)).status_code == 200
        await farm.look(2)
        await farm.sent(phone, SERVER_ERROR, 5)
        await farm.look(6)
        assert [kind for kind, *_ in await farm.told()] == [FAILED, FAILED]

    async def test_settings_saved_during_the_look_leave_it_to_the_next_one(self, farm, monkeypatch):
        bot = await farm.bot()
        farm.bots[bot] = BotStatus("refused", "Unauthorized")
        settle = channel_failures._settle

        async def saved_just_before(*args):
            async with farm.sessions() as db:
                await db.execute(update(NotificationProvider).values(config='{"bot_token": "123:NEW"}'))
                await db.commit()
            await settle(*args)

        monkeypatch.setattr(channel_failures, "_settle", saved_just_before)
        await farm.look(0)
        assert await farm.told() == [], "it was the old token that Telegram refused"


class TestTheBot:
    async def test_a_revoked_token(self, farm):
        bot = await farm.bot()
        farm.bots[bot] = BotStatus("refused", "Unauthorized")
        await farm.look(0, 1)
        assert await farm.told() == [
            (FAILED, "Збій каналу сповіщень: Бот ферми", "Telegram відхилив токен бота. Перевірте токен.")
        ]
        assert (await farm.state(bot))["failure_last_at"] is None, "no message was lost"

    async def test_a_message_refused_for_the_token_is_that_same_failure(self, farm):
        bot = await farm.bot()
        farm.bots[bot] = BotStatus("refused", "Unauthorized")
        await farm.look(0)
        await farm.sent(bot, REVOKED, 5)
        await farm.look(6)
        assert len(await farm.told()) == 1
        assert (await farm.state(bot))["failure_last_at"] == T0 + timedelta(minutes=5)

    async def test_the_computer_came_up_before_the_router(self, farm):
        bot = await farm.bot()
        farm.bots[bot] = BotStatus("connecting", "Cannot connect")
        await farm.look(0, 1)
        farm.bots[bot] = BotStatus("running")
        await farm.look(2, 3)
        assert await farm.told() == []

    async def test_telegram_silent_for_five_minutes(self, farm):
        bot = await farm.bot()
        farm.bots[bot] = BotStatus("connecting", "Cannot connect")
        await farm.look(0, 1, 2, 3, 4)
        assert await farm.told() == []
        await farm.look(5, 6)
        assert [message for *_, message in await farm.told()] == [
            "Telegram не відповідає боту вже понад 5 хвилин. BamDude пробує далі сам."
        ]
        farm.bots[bot] = BotStatus("running")
        await farm.look(60)
        assert [kind for kind, *_ in await farm.told()] == [FAILED, RECOVERED]

    async def test_a_bot_being_restarted_does_not_start_the_count_again(self, farm):
        bot = await farm.bot()
        farm.bots[bot] = BotStatus("connecting", "Cannot connect")
        await farm.look(0, 1, 2)
        farm.bots[bot] = None
        await farm.look(3)
        farm.bots[bot] = BotStatus("connecting", "Cannot connect")
        await farm.look(4, 5, 6)
        assert len(await farm.told()) == 1

    async def test_the_messages_and_then_the_bot_are_one_failure(self, farm):
        bot = await farm.bot()
        await farm.sent(bot, OFFLINE, 0)
        await farm.look(1)
        farm.bots[bot] = BotStatus("connecting", "Cannot connect")
        await farm.look(*range(2, 10))
        assert len(await farm.told()) == 1
        assert (await farm.state(bot))["failure_kind"] == "bot_silent"

    async def test_the_working_bot_takes_the_line_off_the_card(self, farm):
        bot = await farm.bot()
        await farm.db.execute(update(NotificationProvider).values(last_error="x", last_error_at=T0))
        await farm.db.commit()
        await farm.sent(bot, OFFLINE, 0)
        await farm.look(1)
        assert (await farm.state(bot))["failure_since"] == T0, "it may only have not noticed yet"
        await farm.look(3)
        state = await farm.state(bot)
        assert (state["failure_since"], state["last_error"], state["last_error_at"]) == (None, None, None)

    async def test_a_newer_error_stays_on_the_card(self, farm):
        bot = await farm.bot()
        await farm.sent(bot, OFFLINE, 0)
        await farm.db.execute(
            update(NotificationProvider).values(last_error="the test's", last_error_at=T0 + timedelta(minutes=1))
        )
        await farm.db.commit()
        await farm.look(3)
        assert (await farm.state(bot))["last_error"] == "the test's"

    async def test_a_token_refused_after_an_outage_is_told_too_but_not_sooner_than_six_hours(self, farm):
        bot = await farm.bot()
        await farm.sent(bot, OFFLINE, 0)
        await farm.look(1)
        farm.bots[bot] = BotStatus("refused", "Unauthorized")
        await farm.look(30, 300, 360)
        assert len(await farm.told()) == 1
        assert (await farm.state(bot))["failure_kind"] == "bot_refused"
        await farm.look(361, 362)
        assert [message for *_, message in await farm.told()][1:] == ["Telegram відхилив токен бота. Перевірте токен."]

    async def test_two_programs_on_one_token(self, farm):
        bot = await farm.bot()
        farm.bots[bot] = BotStatus("conflict", "terminated by other getUpdates request")
        await farm.look(*range(20))
        assert await farm.told() == []
        await farm.sent(bot, OFFLINE, 20)
        await farm.look(21, 25)
        assert len(await farm.told()) == 1


class TestTheChats:
    async def test_one_of_three_blocked_the_bot(self, farm):
        bot = await farm.bot()
        for minute in (0, 10, 20):
            await farm.to_chats(bot, minute, n0=BLOCKED)
            await farm.look(minute + 1)
        assert await farm.told() == [
            (
                FAILED,
                "Збій каналу сповіщень: Бот ферми, чат «Іван»",
                f"Не отримали повідомлення:\n«Іван»: {BLOCKED}",
            )
        ]
        assert (await farm.state(bot))["failure_since"] is None
        await farm.to_chats(bot, 30)
        await farm.look(31, 32)
        assert (await farm.told())[1:] == [
            (RECOVERED, "Канал сповіщень знову працює: Бот ферми, чат «Іван»", "Повідомлення знову доходять.")
        ]

    async def test_several_at_once_are_one_notice(self, farm):
        bot = await farm.bot()
        await farm.to_chats(bot, 0, n0=BLOCKED, n1="HTTP 429: Too Many Requests", n2="HTTP 400: chat not found")
        await farm.to_chats(bot, 0.5, n0=BLOCKED, n2="HTTP 400: chat not found")
        await farm.look(1, 2)
        [(kind, title, message)] = await farm.told()
        assert (kind, title) == (FAILED, "Збій каналу сповіщень: Бот ферми, чатів: 3")
        assert message.splitlines() == [
            "Не отримали повідомлення:",
            f"«Іван»: {BLOCKED}",
            "«Склад»: HTTP 429: Too Many Requests (вже отримує)",
            f"«{100 * bot + 2}»: HTTP 400: chat not found",
        ]

    async def test_the_bot_and_a_chat_are_told_of_apart(self, farm):
        bot = await farm.bot()
        await farm.to_chats(bot, 0, n0=BLOCKED)
        farm.bots[bot] = BotStatus("refused", "Unauthorized")
        await farm.look(1, 2)
        assert [title for _, title, _ in await farm.told()] == [
            "Збій каналу сповіщень: Бот ферми",
            "Збій каналу сповіщень: Бот ферми, чат «Іван»",
        ]

    async def test_a_chat_switched_off_is_not_talked_of(self, farm):
        bot = await farm.bot()
        await farm.to_chats(bot, 0, n0=BLOCKED)
        await farm.db.execute(update(TelegramChat).values(is_active=False))
        await farm.db.commit()
        await farm.look(1)
        assert await farm.told() == []


class TestWritingIt:
    async def test_a_healthy_farm_is_only_read(self, farm, db_session):
        await farm.channel()
        await farm.bot()
        statements = []
        engine = db_session.bind.sync_engine

        def seen(conn, cursor, statement, *args):
            statements.append(statement.split()[0].upper())

        event.listen(engine, "before_cursor_execute", seen)
        try:
            await farm.look(0, 1)
        finally:
            event.remove(engine, "before_cursor_execute", seen)
        assert set(statements) == {"SELECT"} and len(statements) == 4

    async def test_nobody_asked_for_it_and_it_still_counts_as_told(self, farm):
        await farm.db.execute(update(User).values(inbox_events=[]))
        await farm.db.commit()
        phone = await farm.channel()
        await farm.sent(phone, OFFLINE, 0)
        await farm.look(1)
        assert await farm.told() == []
        assert (await farm.state(phone))["failure_notified_at"] == T0 + timedelta(minutes=1)

    async def test_templates_not_ready_leave_it_for_the_next_look(self, farm, monkeypatch, caplog):
        phone, other = await farm.channel(), await farm.channel(name="Інший")
        await farm.sent(phone, OFFLINE, 0)
        monkeypatch.setattr(notification_service, "_internal_templates_ready", False)
        await farm.look(1, 2, 3)
        assert await farm.told() == []
        assert len([r for r in caplog.records if "postponed" in r.message]) == 1, "said once, not every minute"
        monkeypatch.setattr(notification_service, "_internal_templates_ready", True)
        await farm.look(4, 5)
        assert len(await farm.told()) == 1
        assert (await farm.state(other))["failure_since"] is None

    async def test_one_channels_trouble_does_not_stop_the_next(self, farm, monkeypatch):
        first, second = await farm.channel(name="Перший"), await farm.channel(name="Другий")
        await farm.sent(first, OFFLINE, 0)
        await farm.sent(second, OFFLINE, 0)
        real = channel_failures._stage

        async def stage(db, tell, channel, *args):
            if channel == "Перший":
                raise RuntimeError("database is locked")
            return await real(db, tell, channel, *args)

        monkeypatch.setattr(channel_failures, "_stage", stage)
        await farm.look(1)
        assert [title for _, title, _ in await farm.told()] == ["Збій каналу сповіщень: Другий"]
        monkeypatch.setattr(channel_failures, "_stage", real)
        await farm.look(2)
        assert len(await farm.told()) == 2

    async def test_the_loop_survives_a_review_that_raises(self, farm, monkeypatch):
        import asyncio

        looks = []

        async def broken():
            looks.append(1)
            raise RuntimeError("boom")

        async def no_wait(_seconds):
            if len(looks) == 2:
                raise asyncio.CancelledError

        monkeypatch.setattr(channel_failures, "review", broken)
        monkeypatch.setattr(notification_service, "asyncio", SimpleNamespace(sleep=no_wait))
        with pytest.raises(asyncio.CancelledError):
            await notification_service.NotificationService()._digest_scheduler_loop()
        assert len(looks) == 2
