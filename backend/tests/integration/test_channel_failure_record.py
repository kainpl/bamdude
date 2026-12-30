"""A send writes down what became of its message (spec notification-channel-failure, «Що вважати доставкою»,
«один бот, кілька чатів», «Дайджест», «Запізніла відповідь», «Причина»)."""

import json
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select, text, update

from backend.app.models.notification import NotificationDigestQueue, NotificationLog, NotificationProvider
from backend.app.models.telegram_chat import TelegramChat
from backend.app.services import channel_failures
from backend.app.services.notification_delivery import Delivery
from backend.app.services.notification_service import NotificationService

pytestmark = pytest.mark.asyncio

REFUSED = Delivery(False, "HTTP 500: Internal Server Error")
OK = Delivery(True, "sent")
BLOCKED = Delivery(False, "HTTP 403: bot was blocked by the user", about="chat")
REVOKED = Delivery(False, "HTTP 401: Unauthorized", about="token")


@pytest.fixture
def service(async_client):
    return NotificationService()


@pytest.fixture
async def ntfy(notification_provider_factory):
    return await notification_provider_factory(name="Phone")


@pytest.fixture
async def bot(db_session, notification_provider_factory):
    """A bot with two chats that hear of a failed print."""
    bot = await notification_provider_factory(
        name="Farm bot", provider_type="telegram", config={"bot_token": "123:CANARY"}
    )
    for number, label in ((11, "Ivan"), (12, "Store")):
        db_session.add(
            TelegramChat(
                chat_id=number,
                provider_id=bot.id,
                label=label,
                is_active=True,
                notify_events=["print_failed"],
                daily_digest=True,
            )
        )
    await db_session.commit()
    return bot


async def channel(db, provider_id):
    row = (
        (await db.execute(select(NotificationProvider.__table__).where(NotificationProvider.id == provider_id)))
        .mappings()
        .one()
    )
    return row


async def chats(db):
    rows = (await db.execute(select(TelegramChat.__table__).order_by(TelegramChat.chat_id))).mappings().all()
    return {row["label"]: row for row in rows}


async def send(service, db, provider_id, *answers, event_type="print_failed"):
    """One message through the real fan-out; ``answers`` are what the service says, per call."""
    kind = await db.scalar(select(NotificationProvider.provider_type).where(NotificationProvider.id == provider_id))
    setattr(service, f"_send_{kind}", AsyncMock(side_effect=list(answers)))
    provider = await db.get(NotificationProvider, provider_id, populate_existing=True)
    await service._send_to_providers([provider], "Title", "Text", db, event_type)


class TestOneService:
    async def test_a_lost_message_begins_a_failure_and_the_next_one_continues_it(self, service, db_session, ntfy):
        await send(service, db_session, ntfy.id, REFUSED)
        first = await channel(db_session, ntfy.id)
        assert (first["failure_kind"], first["failure_reason"]) == ("delivery", REFUSED.detail)
        assert first["failure_since"] == first["failure_last_at"] == first["last_error_at"]
        assert (first["failure_ended_at"], first["last_error"]) == (None, REFUSED.detail)

        await send(service, db_session, ntfy.id, Delivery(False, "HTTP 502: Bad Gateway"))
        second = await channel(db_session, ntfy.id)
        assert second["failure_since"] == first["failure_since"]
        assert second["failure_last_at"] > first["failure_last_at"]
        assert second["failure_reason"] == "HTTP 502: Bad Gateway"

    async def test_a_delivered_message_ends_it(self, service, db_session, ntfy):
        await send(service, db_session, ntfy.id, REFUSED)
        await send(service, db_session, ntfy.id, OK)
        row = await channel(db_session, ntfy.id)
        assert row["failure_since"] and row["failure_ended_at"] == row["last_success"]

        # Lost again before the review came: the same failure, still untold.
        await send(service, db_session, ntfy.id, REFUSED)
        again = await channel(db_session, ntfy.id)
        assert (again["failure_since"], again["failure_ended_at"]) == (row["failure_since"], None)

    async def test_a_healthy_channel_has_nothing_written(self, service, db_session, ntfy):
        await send(service, db_session, ntfy.id, OK)
        row = await channel(db_session, ntfy.id)
        assert row["last_success"] is not None
        assert [row[c] for c in row if c.startswith("failure_")] == [None] * 6

    async def test_a_message_held_by_quiet_hours_is_no_delivery(self, service, db_session, ntfy, monkeypatch):
        await send(service, db_session, ntfy.id, REFUSED)
        before = await channel(db_session, ntfy.id)
        monkeypatch.setattr(service, "_is_in_quiet_hours", lambda provider: True)
        await send(service, db_session, ntfy.id)
        after = await channel(db_session, ntfy.id)
        assert {c: v for c, v in after.items() if c != "updated_at"} == {
            c: v for c, v in before.items() if c != "updated_at"
        }

    async def test_an_error_of_bamdudes_own_is_no_failure_of_the_channel(self, service, db_session, ntfy, monkeypatch):
        monkeypatch.setattr(service, "_is_in_quiet_hours", lambda provider: 1 / 0)
        await send(service, db_session, ntfy.id)
        row = await channel(db_session, ntfy.id)
        assert row["failure_since"] is None

    async def test_an_answer_to_other_settings_changes_no_state(self, service, db_session, ntfy):
        async def saved_meanwhile(*args, **kwargs):
            await db_session.execute(
                update(NotificationProvider)
                .where(NotificationProvider.id == ntfy.id)
                .values(config=json.dumps({"server": "https://ntfy.sh", "topic": "fixed"}))
                .execution_options(synchronize_session=False)
            )
            await db_session.commit()
            return REFUSED

        service._send_ntfy = saved_meanwhile
        await service._send_to_providers([ntfy], "Title", "Text", db_session, "print_failed")
        assert (await channel(db_session, ntfy.id))["failure_since"] is None

    async def test_no_answer_in_time_has_a_reason_in_the_farms_language(self, service, db_session, ntfy, monkeypatch):
        monkeypatch.setattr(channel_failures, "current_language", lambda: "uk")
        for exc, reason in (
            (httpx.ReadTimeout(""), "сервіс не відповів вчасно"),
            (httpx.ConnectTimeout(""), "немає з'єднання із сервісом"),
            (httpx.ConnectError("name not resolved"), "немає з'єднання із сервісом (name not resolved)"),
        ):
            await send(service, db_session, ntfy.id, Delivery.from_exception(exc))
            assert (await channel(db_session, ntfy.id))["failure_reason"] == reason

    async def test_a_reason_is_short_and_names_no_credential(self, service, db_session, notification_provider_factory):
        provider = await notification_provider_factory(
            provider_type="webhook", config={"webhook_url": "https://hook.example/CANARY_PATH", "auth_header": "CANARY"}
        )
        client = AsyncMock()
        client.post.return_value = httpx.Response(
            400,
            text="CANARY refused at https://hook.example/CANARY_PATH " + "x" * 900,
            request=httpx.Request("POST", "https://hook.example"),
        )
        service._get_client = AsyncMock(return_value=client)
        await service._send_to_providers([provider], "Title", "Text", db_session, "print_failed")
        reason = (await channel(db_session, provider.id))["failure_reason"]
        assert reason.startswith("HTTP 400") and "CANARY" not in reason and len(reason) <= 300

    async def test_a_journal_that_cannot_be_written_is_not_the_channels_trouble(
        self, service, db_session, notification_provider_factory
    ):
        first = await notification_provider_factory(name="First")
        second = await notification_provider_factory(name="Second")
        ids = first.id, second.id
        await db_session.execute(text("ALTER TABLE notification_logs RENAME TO gone"))
        await db_session.commit()
        service._send_ntfy = AsyncMock(return_value=OK)
        try:
            await service._send_to_providers([first, second], "Title", "Text", db_session, "print_failed")
        finally:
            await db_session.rollback()
            await db_session.execute(text("ALTER TABLE gone RENAME TO notification_logs"))
            await db_session.commit()
        assert service._send_ntfy.await_count == 2
        for provider_id in ids:
            row = await channel(db_session, provider_id)
            assert (row["failure_since"], row["last_error"]) == (None, None)
            assert row["last_success"] is not None


class TestOneBotSeveralChats:
    async def test_a_chat_that_missed_it_has_its_own_failure(self, service, db_session, bot):
        await send(service, db_session, bot.id, BLOCKED, OK)
        row, rows = await channel(db_session, bot.id), await chats(db_session)
        assert (row["failure_since"], row["last_error"]) == (None, None)
        assert row["last_success"] is not None
        assert (rows["Ivan"]["failure_kind"], rows["Ivan"]["failure_reason"]) == ("delivery", BLOCKED.detail)
        assert rows["Store"]["failure_since"] is None
        log = (await db_session.execute(select(NotificationLog))).scalars().one()
        assert log.success is True
        assert log.error_message == f"Ivan: {BLOCKED.detail}"

    async def test_a_chat_that_gets_it_again_is_over(self, service, db_session, bot):
        await send(service, db_session, bot.id, BLOCKED, OK)
        await send(service, db_session, bot.id, OK, OK)
        ivan = (await chats(db_session))["Ivan"]
        assert ivan["failure_since"] and ivan["failure_ended_at"]

    async def test_nobody_got_it_but_telegram_answered(self, service, db_session, bot):
        await send(service, db_session, bot.id, Delivery(False, "HTTP 502"), Delivery(False, "HTTP 502"))
        assert (await channel(db_session, bot.id))["last_error"] is not None
        await send(service, db_session, bot.id, BLOCKED, BLOCKED)
        row, rows = await channel(db_session, bot.id), await chats(db_session)
        assert row["failure_ended_at"] is not None, "the bot itself works"
        # Nothing was delivered, so the old error would otherwise stand on a channel that is fine.
        assert (row["last_success"], row["last_error"], row["last_error_at"]) == (None, None, None)
        assert [r["failure_reason"] for r in rows.values()] == [BLOCKED.detail] * 2
        log = (await db_session.execute(select(NotificationLog).order_by(NotificationLog.id))).scalars().all()[-1]
        assert log.success is False

    async def test_nobody_reached_is_the_channels_failure_alone(self, service, db_session, bot):
        await send(service, db_session, bot.id, Delivery(False, "HTTP 502"), Delivery(False, "HTTP 502"))
        row, rows = await channel(db_session, bot.id), await chats(db_session)
        assert (row["failure_kind"], row["failure_reason"]) == ("delivery", "HTTP 502")
        assert [r["failure_since"] for r in rows.values()] == [None, None]

    async def test_a_refused_token_is_the_bots_failure(self, service, db_session, bot):
        await send(service, db_session, bot.id, REVOKED)
        row = await channel(db_session, bot.id)
        assert (row["failure_kind"], row["failure_reason"]) == ("bot_refused", REVOKED.detail)
        await send(service, db_session, bot.id, REVOKED)
        again = await channel(db_session, bot.id)
        assert again["failure_since"] == row["failure_since"]
        assert again["failure_last_at"] > row["failure_last_at"]

    async def test_a_delivered_message_does_not_end_the_bots_own_failure(self, service, db_session, bot):
        await send(service, db_session, bot.id, REVOKED)
        await send(service, db_session, bot.id, OK, OK)
        row = await channel(db_session, bot.id)
        assert (row["failure_kind"], row["failure_ended_at"]) == ("bot_refused", None)
        # The card says "the last message was not delivered" from these two: it was.
        assert (row["failure_last_at"], row["failure_reason"]) == (None, None)

    async def test_a_lost_message_under_a_silent_bot_keeps_the_cause(self, service, db_session, bot):
        since = datetime(2026, 12, 29, 2, 10)
        await db_session.execute(
            text("UPDATE notification_providers SET failure_since = :s, failure_kind = 'bot_silent'"),
            {"s": since.isoformat(" ") + ".000000"},
        )
        await db_session.commit()
        await send(service, db_session, bot.id, Delivery(False, "HTTP 502"), Delivery(False, "HTTP 502"))
        row = await channel(db_session, bot.id)
        assert (row["failure_since"], row["failure_kind"], row["failure_reason"]) == (since, "bot_silent", "HTTP 502")
        assert row["failure_last_at"] is not None

    async def test_an_event_nobody_asked_for_says_nothing(self, service, db_session, bot):
        await send(service, db_session, bot.id, event_type="print_start")
        row = await channel(db_session, bot.id)
        assert (row["last_success"], row["last_error"], row["failure_since"]) == (None, None, None)

    async def test_a_bot_without_chats_is_shown_on_the_card_only(self, service, db_session, bot):
        await db_session.execute(update(TelegramChat).values(is_active=False))
        await db_session.commit()
        await send(service, db_session, bot.id)
        row = await channel(db_session, bot.id)
        assert (row["last_error"], row["failure_since"]) == ("No active Telegram chats configured", None)


class TestTheDigest:
    async def _queued(self, db, provider_id):
        db.add(
            NotificationDigestQueue(
                provider_id=provider_id,
                event_type="print_failed",
                title="Print failed",
                message="Cube",
                created_at=datetime.utcnow() - timedelta(minutes=5),
            )
        )
        await db.commit()

    async def _left(self, db):
        rows = (await db.execute(select(NotificationDigestQueue.id))).all()
        return len(rows)

    async def test_a_lost_digest_is_a_failure_and_keeps_its_queue(self, service, db_session, ntfy):
        await self._queued(db_session, ntfy.id)
        service._send_ntfy = AsyncMock(return_value=REFUSED)
        await service.send_digest(ntfy.id)
        row = await channel(db_session, ntfy.id)
        assert (row["failure_kind"], row["last_error"]) == ("delivery", REFUSED.detail)
        assert await self._left(db_session) == 1

        service._send_ntfy = AsyncMock(return_value=OK)
        await service.send_digest(ntfy.id)
        row = await channel(db_session, ntfy.id)
        assert row["failure_ended_at"] and row["last_success"]
        assert await self._left(db_session) == 0

    async def test_a_digest_some_chat_got_is_sent(self, service, db_session, bot):
        await self._queued(db_session, bot.id)
        service._send_telegram = AsyncMock(side_effect=[BLOCKED, OK])
        await service.send_digest(bot.id)
        assert await self._left(db_session) == 0
        assert (await channel(db_session, bot.id))["failure_since"] is None
        assert (await chats(db_session))["Ivan"]["failure_reason"] == BLOCKED.detail
