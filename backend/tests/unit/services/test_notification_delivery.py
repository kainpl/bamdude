"""A sender's answer says what became of the message (spec notification-channel-failure, «Що вважати доставкою»)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from backend.app.services.notification_credentials import credential_safe_sender
from backend.app.services.notification_delivery import ChatDelivery, Delivery
from backend.app.services.notification_service import NotificationService


def provider(kind="ntfy", config='{"topic": "farm"}', **fields):
    base = {"id": 1, "name": "Farm", "provider_type": kind, "config": config, "attach_photo": True}
    return SimpleNamespace(**{**base, "photo_skip_events": None, "quiet_hours_enabled": False, **fields})


def test_it_is_still_the_pair_every_caller_knows():
    ok, detail = Delivery(True, "sent")
    assert (ok, detail) == (True, "sent")
    assert Delivery(True, "sent") == (True, "sent")


def test_a_plain_pair_is_a_delivery_or_a_failure():
    assert Delivery.of((True, "sent")).outcome == "delivered"
    assert Delivery.of((False, "HTTP 500")).outcome == "failed"
    skipped = Delivery.skipped("Skipped - quiet hours")
    assert Delivery.of(skipped) is skipped


@pytest.mark.parametrize(
    ("exc", "cause", "says"),
    [
        (httpx.ConnectTimeout(""), "unreachable", "No connection to the service"),
        (httpx.ConnectError("name not resolved"), "unreachable", "No connection to the service: name not resolved"),
        (ConnectionRefusedError("refused"), "unreachable", "No connection to the service: refused"),
        (httpx.ReadTimeout(""), "timeout", "The service did not answer in time"),
        (TimeoutError(), "timeout", "The service did not answer in time"),
        (ValueError(""), None, "ValueError"),
        (ValueError("bad port"), None, "bad port"),
    ],
)
def test_an_exception_always_has_something_to_say(exc, cause, says):
    answer = Delivery.from_exception(exc)
    assert (answer.outcome, answer.cause, answer.detail) == ("failed", cause, says)


def test_cleaning_reaches_the_chats_and_keeps_the_facts():
    chats = (ChatDelivery(1, 11, "Ivan", False, "token SECRET refused", "timeout"), ChatDelivery(2, 12, "Store", True))
    answer = Delivery(False, "SECRET", outcome="chats_refused", cause="timeout", about="chat", chats=chats)
    clean = answer.redacted(lambda text: text.replace("SECRET", "***"))
    assert clean == (False, "***")
    assert (clean.outcome, clean.cause, clean.about) == ("chats_refused", "timeout", "chat")
    assert [c.reason for c in clean.chats] == ["token *** refused", ""]


async def test_a_sender_that_raises_without_a_text_still_gives_a_reason():
    @credential_safe_sender("ntfy")
    async def sender(self, config):
        raise httpx.ConnectTimeout("")

    answer = await sender(None, {"topic": "farm"})
    assert (answer.outcome, answer.cause) == ("failed", "unreachable")
    assert answer.detail


async def test_home_assistant_without_an_answer_gives_a_reason(monkeypatch):
    monkeypatch.setenv("HA_URL", "https://ha.example")
    monkeypatch.setenv("HA_TOKEN", "CANARY_TOKEN")
    service = NotificationService()
    client = AsyncMock()
    client.post.side_effect = httpx.ReadTimeout("")
    monkeypatch.setattr(service, "_get_client", AsyncMock(return_value=client))
    answer = await service._send_homeassistant({}, "t", "m")
    assert (answer.outcome, answer.cause, answer.detail) == ("failed", "timeout", "The service did not answer in time")


async def test_settings_bamdude_could_not_read_are_not_home_assistants_trouble(monkeypatch):
    monkeypatch.setattr(
        "backend.app.api.routes.settings.get_homeassistant_settings", AsyncMock(side_effect=OSError("disk"))
    )
    answer = await NotificationService()._send_homeassistant({}, "t", "m", db=AsyncMock())
    assert (answer.success, answer.outcome) == (False, "own")


async def test_a_webhook_without_an_answer_gives_a_reason(monkeypatch):
    service = NotificationService()
    client = AsyncMock()
    client.post.side_effect = httpx.ConnectTimeout("")
    monkeypatch.setattr(service, "_get_client", AsyncMock(return_value=client))
    answer = await service._send_webhook({"webhook_url": "https://hook.example/x"}, "t", "m")
    assert (answer.cause, answer.detail) == ("unreachable", "No connection to the service")


async def test_quiet_hours_are_no_delivery(monkeypatch):
    service = NotificationService()
    monkeypatch.setattr(service, "_is_in_quiet_hours", lambda p: True)
    answer = await service._send_to_provider(provider(), "t", "m")
    assert answer == (True, "Skipped - quiet hours")
    assert answer.outcome == "skipped"


async def test_an_error_before_the_sender_is_bamdudes_own(monkeypatch):
    service = NotificationService()
    monkeypatch.setattr(service, "photo_link", AsyncMock(side_effect=RuntimeError("database is locked")))
    answer = await service._send_to_provider(provider("bark", '{"device_key": "k"}'), "t", "m")
    assert (answer.success, answer.outcome) == (False, "own")


async def test_a_channel_that_is_not_set_up_is_a_failure():
    answer = await NotificationService()._send_to_provider(provider(config="{}"), "t", "m")
    assert (answer.outcome, answer.detail) == ("failed", "Topic is required")
