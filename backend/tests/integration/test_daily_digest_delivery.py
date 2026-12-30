"""The daily digest is delivered or kept — never lost.

Two defects (upstream dad7fea37): a digest due inside the provider's quiet
hours was "skipped" by the ordinary sender, logged as sent and its queue
deleted; and a digest whose send failed lost its events all the same.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from backend.app.models.notification import NotificationDigestQueue, NotificationLog, NotificationProvider
from backend.app.models.telegram_chat import TelegramChat
from backend.app.services import notification_service as module
from backend.app.services.notification_service import NotificationService

pytestmark = pytest.mark.asyncio


async def ntfy(db, **fields) -> NotificationProvider:
    provider = NotificationProvider(
        name="ntfy",
        provider_type="ntfy",
        enabled=True,
        config=json.dumps({"server": "https://ntfy.invalid", "topic": "farm"}),
        subscribed_events=["on_print_complete"],
        daily_digest_enabled=True,
        daily_digest_time="08:00",
        **fields,
    )
    db.add(provider)
    await db.commit()
    await db.refresh(provider)
    return provider


async def queue(db, provider, title="Done", *, age=timedelta(minutes=5)):
    db.add(
        NotificationDigestQueue(
            provider_id=provider.id,
            event_type="print_complete",
            title=title,
            message="Print done",
            created_at=datetime.utcnow() - age,
        )
    )
    await db.commit()


async def queued(db, provider) -> list[str]:
    rows = await db.execute(
        select(NotificationDigestQueue.title)
        .where(NotificationDigestQueue.provider_id == provider.id)
        .order_by(NotificationDigestQueue.created_at)
    )
    return list(rows.scalars().all())


@pytest.fixture
def ntfy_sends(monkeypatch):
    calls: list[str] = []
    outcome = {"ok": True}

    async def fake(self, config, title, message, *args, **kwargs):
        calls.append(message)
        return (True, "ok") if outcome["ok"] else (False, "server down")

    monkeypatch.setattr(NotificationService, "_send_ntfy", fake)
    return calls, outcome


async def test_the_digest_goes_out_during_quiet_hours(async_client, db_session, ntfy_sends, monkeypatch):
    calls, _ = ntfy_sends
    provider = await ntfy(db_session, quiet_hours_enabled=True, quiet_hours_start="00:00", quiet_hours_end="23:59")
    monkeypatch.setattr(NotificationService, "_is_in_quiet_hours", lambda self, p: True)
    await queue(db_session, provider)

    await NotificationService().send_digest(provider.id)

    assert len(calls) == 1
    assert await queued(db_session, provider) == []


async def test_an_ordinary_notification_still_respects_quiet_hours(async_client, db_session, ntfy_sends, monkeypatch):
    calls, _ = ntfy_sends
    provider = await ntfy(db_session)
    monkeypatch.setattr(NotificationService, "_is_in_quiet_hours", lambda self, p: True)

    ok, detail = await NotificationService()._send_to_provider(provider, "t", "m", db_session)

    assert ok and "quiet" in detail.lower()
    assert calls == []


async def test_a_failed_digest_keeps_its_events_for_the_next(async_client, db_session, ntfy_sends):
    calls, outcome = ntfy_sends
    provider = await ntfy(db_session)
    await queue(db_session, provider, "First")
    outcome["ok"] = False

    await NotificationService().send_digest(provider.id)
    assert await queued(db_session, provider) == ["First"]

    await queue(db_session, provider, "Second", age=timedelta(minutes=1))
    outcome["ok"] = True
    await NotificationService().send_digest(provider.id)

    assert "First" in calls[-1] and "Second" in calls[-1]
    assert await queued(db_session, provider) == []


async def test_an_event_too_old_to_retry_is_dropped_unsent(async_client, db_session, ntfy_sends):
    calls, _ = ntfy_sends
    provider = await ntfy(db_session)
    await queue(db_session, provider, "Ancient", age=timedelta(hours=module.DIGEST_RETRY_HOURS + 1))
    await queue(db_session, provider, "Fresh")

    await NotificationService().send_digest(provider.id)

    assert "Fresh" in calls[-1] and "Ancient" not in calls[-1]
    assert await queued(db_session, provider) == []


async def test_only_stale_events_means_nothing_is_sent(async_client, db_session, ntfy_sends):
    calls, _ = ntfy_sends
    provider = await ntfy(db_session)
    await queue(db_session, provider, "Ancient", age=timedelta(hours=module.DIGEST_RETRY_HOURS + 1))

    await NotificationService().send_digest(provider.id)

    assert calls == []
    assert await queued(db_session, provider) == []


async def test_an_event_from_an_earlier_day_carries_its_date(async_client, db_session, ntfy_sends):
    calls, _ = ntfy_sends
    provider = await ntfy(db_session)
    await queue(db_session, provider, "Yesterday", age=timedelta(hours=30))

    await NotificationService().send_digest(provider.id)

    earlier = (datetime.now(timezone.utc) - timedelta(hours=30)).astimezone()  # the farm's clock, not UTC
    assert earlier.strftime("%d.%m") in calls[-1]


# ── Longer than one message ────────────────────────────────────────────────────


@pytest.fixture
def no_pause(monkeypatch):
    async def at_once(_seconds):
        return None

    monkeypatch.setattr(module.asyncio, "sleep", at_once)


async def channel(db, kind, config) -> NotificationProvider:
    provider = NotificationProvider(
        name=kind,
        provider_type=kind,
        enabled=True,
        config=json.dumps(config),
        subscribed_events=["on_print_complete"],
        daily_digest_enabled=True,
        daily_digest_time="08:00",
    )
    db.add(provider)
    await db.commit()
    await db.refresh(provider)
    return provider


async def a_busy_day(db, provider, count=300):
    db.add_all(
        NotificationDigestQueue(
            provider_id=provider.id,
            event_type="print_complete",
            title=f"Друк деталі №{n:03d} завершено.",
            message="Print done",
            created_at=datetime.utcnow() - timedelta(minutes=5) + timedelta(milliseconds=n),
        )
        for n in range(count)
    )
    await db.commit()


async def journal(db, provider) -> NotificationLog:
    rows = await db.execute(select(NotificationLog).where(NotificationLog.provider_id == provider.id))
    return rows.scalars().one()


async def test_a_long_telegram_digest_arrives_whole(async_client, db_session, monkeypatch, no_pause):
    """Telegram refuses a text over 4096 characters: such a digest never arrived, and only grew."""
    bot = await channel(db_session, "telegram", {"bot_token": "123:CANARY"})
    db_session.add(TelegramChat(chat_id=42, provider_id=bot.id, label="Ivan", is_active=True, daily_digest=True))
    await a_busy_day(db_session, bot)
    sent: list[str] = []

    async def telegram(self, config, message, chat_id="", **kwargs):
        if len(message) > 4096:
            return False, "HTTP 400: Bad Request: message is too long"
        sent.append(message)
        return True, "ok"

    monkeypatch.setattr(NotificationService, "_send_telegram", telegram)
    await NotificationService().send_digest(bot.id)

    assert len(sent) > 1
    assert sent[0].startswith(f"*Daily Digest - 300 Events (1/{len(sent)})*\n")
    assert all("".join(sent).count(f"№{n:03d}") == 1 for n in range(300))
    assert await queued(db_session, bot) == []
    entry = await journal(db_session, bot)
    assert (entry.success, entry.title) == (True, "Daily Digest - 300 Events"), "one digest, one line of the log"
    assert "№000" in entry.message and "№299" in entry.message


@pytest.fixture
def discord(monkeypatch):
    sent: list[tuple[str, str]] = []
    outcome = {"fail_from": None}

    async def fake(self, config, title, message, *args, **kwargs):
        sent.append((title, message))
        if outcome["fail_from"] is not None and len(sent) >= outcome["fail_from"]:
            return False, "HTTP 502: Bad Gateway"
        return (True, "ok") if len(title) + len(message) <= 4096 else (False, "HTTP 400: Bad Request")

    monkeypatch.setattr(NotificationService, "_send_discord", fake)
    return sent, outcome


async def test_a_long_discord_digest_arrives_whole(async_client, db_session, discord, no_pause):
    sent, _ = discord
    provider = await channel(db_session, "discord", {"webhook_url": "https://discord.com/api/webhooks/1/x"})
    await a_busy_day(db_session, provider)

    await NotificationService().send_digest(provider.id)

    assert [title for title, _ in sent] == [
        f"Daily Digest - 300 Events ({n}/{len(sent)})" for n in range(1, len(sent) + 1)
    ]
    assert len(sent) > 1 and await queued(db_session, provider) == []


async def test_a_digest_cut_short_is_not_delivered(async_client, db_session, discord, no_pause):
    sent, outcome = discord
    provider = await channel(db_session, "discord", {"webhook_url": "https://discord.com/api/webhooks/1/x"})
    await a_busy_day(db_session, provider)
    outcome["fail_from"] = 2

    await NotificationService().send_digest(provider.id)

    assert len(sent) == 2, "the rest is not tried"
    assert len(await queued(db_session, provider)) == 300, "and the whole of it goes with the next one"
    assert (await journal(db_session, provider)).success is False


# ── Whose time it is ───────────────────────────────────────────────────────────


class TestTheMinutesOfALook:
    """A digest that takes longer than a minute to send must not cost the next channel its own."""

    @pytest.fixture
    def service(self, async_client, monkeypatch):
        service = NotificationService()
        self.sent: list[int] = []

        async def send(provider_id):
            self.sent.append(provider_id)

        monkeypatch.setattr(service, "send_digest", send)
        return service

    async def _look(self, service, monkeypatch, *times):
        for hour, minute, second in times:

            class Clock(datetime):
                @classmethod
                def now(cls, tz=None, _at=datetime(2026, 12, 30, hour, minute, second)):  # noqa: B008
                    return _at

            monkeypatch.setattr(module, "datetime", Clock)
            await service.check_and_send_digests()

    async def test_the_minutes_the_last_look_ran_past_are_not_skipped(self, service, db_session, monkeypatch):
        provider = await ntfy(db_session)  # 08:00
        await self._look(service, monkeypatch, (7, 58, 50), (8, 1, 20))
        assert self.sent == [provider.id]

    async def test_each_minute_is_looked_at_once(self, service, db_session, monkeypatch):
        provider = await ntfy(db_session)
        await self._look(service, monkeypatch, (8, 0, 1), (8, 0, 59), (8, 1, 2), (8, 2, 2))
        assert self.sent == [provider.id]

    async def test_a_start_looks_at_its_own_minute_only(self, service, db_session, monkeypatch):
        await ntfy(db_session)
        await self._look(service, monkeypatch, (8, 1, 0))
        assert self.sent == []

    async def test_a_computer_that_slept_sends_nothing_of_the_night(self, service, db_session, monkeypatch):
        await ntfy(db_session)
        await self._look(service, monkeypatch, (2, 0, 0), (11, 0, 0))
        assert self.sent == []

    async def test_a_clock_set_back_goes_on_from_there(self, service, db_session, monkeypatch):
        provider = await ntfy(db_session)
        await self._look(service, monkeypatch, (8, 30, 0), (7, 59, 0), (8, 0, 0))
        assert self.sent == [provider.id]
