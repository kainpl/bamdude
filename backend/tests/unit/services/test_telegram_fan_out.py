"""One bot, several chats: what one message to all of them comes to (spec notification-channel-failure, the table
«один бот, кілька чатів»)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from backend.app.services.notification_delivery import Delivery
from backend.app.services.notification_service import NotificationService

CONFIG = {"bot_token": "123:CANARY"}

OK = Delivery(True, "Message sent successfully")
BLOCKED = Delivery(False, "HTTP 403: bot was blocked by the user", about="chat")
SLOWED = Delivery(False, "HTTP 429: Too Many Requests", about="chat")
BAD_GATEWAY = Delivery(False, "HTTP 502: Bad Gateway")
LATE = Delivery(False, "The service did not answer in time", cause="timeout")
OFFLINE = Delivery(False, "No connection to the service", cause="unreachable")
REVOKED = Delivery(False, "HTTP 401: Unauthorized", about="token")


def chats(count):
    labels = ["Ivan", "Store", None, "Night"]
    return [(SimpleNamespace(id=n + 1, chat_id=100 + n, label=labels[n]), ["text"]) for n in range(count)]


async def fan_out(monkeypatch, *answers):
    service = NotificationService()
    send = AsyncMock(side_effect=list(answers))
    monkeypatch.setattr(service, "_send_telegram", send)
    return await service._fan_out_to_chats(CONFIG, chats(len(answers)), noun="message", provider_id=1), send


async def test_everybody_got_it(monkeypatch):
    answer, _ = await fan_out(monkeypatch, OK, OK)
    assert (answer.success, answer.outcome) == (True, "delivered")
    assert [c.ok for c in answer.chats] == [True, True]


@pytest.mark.parametrize("trouble", [BLOCKED, SLOWED, BAD_GATEWAY, LATE])
async def test_one_chats_trouble_is_its_own_and_stops_nobody(monkeypatch, trouble):
    answer, send = await fan_out(monkeypatch, trouble, OK, OK)
    assert send.await_count == 3
    assert (answer.success, answer.outcome) == (True, "delivered")
    assert [(c.ok, c.reason, c.cause) for c in answer.chats] == [
        (False, trouble.detail, trouble.cause),
        (True, "", None),
        (True, "", None),
    ]
    assert "Ivan" in answer.detail and trouble.detail in answer.detail


async def test_telegram_answered_about_its_chats_so_the_bot_works(monkeypatch):
    answer, _ = await fan_out(monkeypatch, BLOCKED, LATE)
    assert (answer.success, answer.outcome) == (False, "chats_refused")
    assert [c.reason for c in answer.chats] == [BLOCKED.detail, LATE.detail]


@pytest.mark.parametrize("trouble", [BAD_GATEWAY, LATE])
async def test_nobody_reached_is_the_channels_failure(monkeypatch, trouble):
    answer, send = await fan_out(monkeypatch, trouble, trouble)
    assert send.await_count == 2
    assert (answer.success, answer.outcome, answer.cause) == (False, "failed", trouble.cause)
    assert answer.reason == trouble.detail


async def test_without_a_connection_the_other_chats_are_not_waited_for(monkeypatch):
    service = NotificationService()
    send = AsyncMock(side_effect=[OK, OFFLINE])
    monkeypatch.setattr(service, "_send_telegram", send)
    answer = await service._fan_out_to_chats(CONFIG, chats(4), noun="message", provider_id=1)
    assert send.await_count == 2
    assert answer.outcome == "delivered"
    assert [c.ok for c in answer.chats] == [True, False, False, False]
    assert {c.reason for c in answer.chats if not c.ok} == {OFFLINE.detail}


async def test_a_refused_token_is_asked_about_once(monkeypatch):
    service = NotificationService()
    send = AsyncMock(return_value=REVOKED)
    monkeypatch.setattr(service, "_send_telegram", send)
    answer = await service._fan_out_to_chats(CONFIG, chats(3), noun="message", provider_id=1)
    assert send.await_count == 1
    assert (answer.success, answer.outcome, answer.reason) == (False, "token_refused", REVOKED.detail)


async def test_a_chat_without_a_name_is_called_by_its_number(monkeypatch):
    answer, _ = await fan_out(monkeypatch, OK, OK, BLOCKED)
    assert [c.label for c in answer.chats] == ["Ivan", "Store", "102"]
    assert "102: HTTP 403" in answer.detail


@pytest.mark.parametrize(
    ("status", "about"),
    [(400, "chat"), (403, "chat"), (429, "chat"), (401, "token"), (404, "token"), (500, "service"), (502, "service")],
)
async def test_whom_an_answer_of_telegram_is_about(monkeypatch, status, about):
    service = NotificationService()
    client = AsyncMock()
    client.post.return_value = httpx.Response(
        status, text="refused", request=httpx.Request("POST", "https://t.example")
    )
    monkeypatch.setattr(service, "_get_client", AsyncMock(return_value=client))
    answer = await service._send_telegram(CONFIG, "text", chat_id="42")
    assert (answer.success, answer.about) == (False, about)


async def test_no_connection_to_telegram_is_no_connection(monkeypatch):
    service = NotificationService()
    client = AsyncMock()
    client.post.side_effect = httpx.ConnectTimeout("")
    monkeypatch.setattr(service, "_get_client", AsyncMock(return_value=client))
    answer = await service._send_telegram(CONFIG, "text", chat_id="42")
    assert (answer.cause, answer.about) == ("unreachable", "service")


class TestSeveralMessagesToAChat:
    """A daily digest too long for one message (``notification_digest``)."""

    @pytest.fixture
    def pauses(self, monkeypatch):
        slept = AsyncMock()
        monkeypatch.setattr("backend.app.services.notification_service.asyncio.sleep", slept)
        return lambda: [call.args[0] for call in slept.await_args_list]

    async def _send(self, monkeypatch, texts, *answers, count=2):
        service = NotificationService()
        send = AsyncMock(side_effect=list(answers))
        monkeypatch.setattr(service, "_send_telegram", send)
        targets = [(chat, texts) for chat, _ in chats(count)]
        answer = await service._fan_out_to_chats(CONFIG, targets, noun="digest", provider_id=1)
        return answer, [(call.kwargs["chat_id"], call.args[1]) for call in send.await_args_list]

    async def test_each_chat_gets_them_in_order_a_second_apart(self, monkeypatch, pauses):
        answer, sent = await self._send(monkeypatch, ["1/2", "2/2"], OK, OK, OK, OK)
        assert sent == [("100", "1/2"), ("100", "2/2"), ("101", "1/2"), ("101", "2/2")]
        assert answer.success and [c.ok for c in answer.chats] == [True, True]
        assert pauses() == [1.0, 1.0], "between the messages of one chat, not between chats"

    async def test_one_message_waits_for_nothing(self, monkeypatch, pauses):
        await self._send(monkeypatch, ["whole"], OK, OK)
        assert pauses() == []

    async def test_more_than_a_group_takes_in_a_minute_go_slower(self, monkeypatch, pauses):
        # Telegram: no more than 20 messages a minute to one group.
        await self._send(monkeypatch, ["x"] * 21, *[OK] * 21, count=1)
        assert pauses() == [3.0] * 20

    async def test_a_chat_that_missed_one_missed_the_digest_and_gets_no_more_of_it(self, monkeypatch, pauses):
        answer, sent = await self._send(monkeypatch, ["1/3", "2/3", "3/3"], OK, SLOWED, OK, OK, OK)
        assert sent[:3] == [("100", "1/3"), ("100", "2/3"), ("101", "1/3")]
        assert [(c.ok, c.reason) for c in answer.chats] == [(False, SLOWED.detail), (True, "")]


class TestNobodyToSendTo:
    """The two senders before the fan-out, on the real chats."""

    @pytest.fixture
    def service(self, monkeypatch):
        service = NotificationService()
        monkeypatch.setattr(service, "_send_telegram", AsyncMock(return_value=OK))
        return service

    async def _bot(self, factory):
        return await factory(name="Bot", provider_type="telegram", config='{"bot_token": "123:CANARY"}')

    async def test_a_bot_without_chats(self, service, async_client, notification_provider_factory):
        bot = await self._bot(notification_provider_factory)
        answer = await service._send_telegram_to_chats(CONFIG, "m", event_type="print_failed", provider_id=bot.id)
        assert (answer.success, answer.outcome) == (False, "own")

    async def test_nobody_subscribed(self, service, async_client, db_session, notification_provider_factory):
        from backend.app.models.telegram_chat import TelegramChat

        bot = await self._bot(notification_provider_factory)
        db_session.add(TelegramChat(chat_id=5, provider_id=bot.id, is_active=True, notify_events=[]))
        await db_session.commit()
        answer = await service._send_telegram_to_chats(CONFIG, "m", event_type="print_failed", provider_id=bot.id)
        assert (answer.success, answer.outcome) == (True, "skipped")
        digest = await service._send_telegram_digest_to_chats(CONFIG, "t", "b", provider_id=bot.id)
        assert (digest.success, digest.outcome) == (True, "skipped")
