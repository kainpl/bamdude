"""The Home Assistant switch in Settings stops the notifications sent through it, as it stops plugs and sensors.

Nothing goes out, nothing is written down as sent, and administrators are told once why the channel is quiet.
"""

import json
import uuid
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete, select, update

from backend.app import i18n
from backend.app.core import database
from backend.app.models.notification import NotificationDigestQueue, NotificationLog, NotificationProvider
from backend.app.models.settings import Settings
from backend.app.models.user import User
from backend.app.models.user_notification import UserNotification
from backend.app.services import channel_failures, locale_updater, notification_service as module
from backend.app.services.notification_service import NotificationService

pytestmark = pytest.mark.asyncio

T0 = datetime(2026, 12, 30, 9, 0)
SETTINGS = "/api/v1/settings/"


@pytest.fixture(autouse=True)
def no_environment(monkeypatch):
    for name in ("HA_URL", "HA_TOKEN"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def switch(async_client):
    async def turn(on: bool):
        body = {"ha_url": "http://ha.local:8123", "ha_token": "one", "ha_enabled": on}
        answer = await async_client.put(SETTINGS, json=body)
        assert answer.status_code == 200, answer.text

    return turn


@pytest.fixture
async def home(async_client, notification_provider_factory):
    return await notification_provider_factory(
        name="Дім", provider_type="homeassistant", config="{}", daily_digest_enabled=True, daily_digest_time="08:00"
    )


@pytest.fixture
def ha(monkeypatch):
    """What reached Home Assistant."""
    posts: list[tuple] = []

    class Answer:
        status_code = 200

    client = AsyncMock()
    client.post.side_effect = lambda url, **request: posts.append((url, request["json"])) or Answer()
    monkeypatch.setattr(NotificationService, "_get_client", AsyncMock(return_value=client))
    return posts


async def _print_ends(db):
    """One event the way every caller raises it."""
    service = NotificationService()
    providers = await service._get_providers_for_event(db, "on_print_complete", None)
    await service._send_to_providers(providers, "Done", "Print done", db, "print_complete")


async def _count(db, model) -> int:
    return len((await db.execute(select(model.id))).scalars().all())


class TestSending:
    async def test_on_it_goes_out(self, db_session, switch, home, ha):
        await switch(True)
        await _print_ends(db_session)
        assert len(ha) == 1
        assert await _count(db_session, NotificationLog) == 1

    async def test_off_nothing_goes_out_and_nothing_says_it_did(self, db_session, switch, home, ha):
        await switch(False)
        await _print_ends(db_session)
        assert ha == []
        assert await _count(db_session, NotificationLog) == 0, "the log is of what was sent"
        assert await _count(db_session, NotificationDigestQueue) == 0
        await db_session.refresh(home)
        assert (home.last_success, home.last_error, home.failure_since) == (None, None, None)

    async def test_other_channels_are_not_touched(self, db_session, switch, home, ha, notification_provider_factory):
        other = await notification_provider_factory(name="Phone", provider_type="ntfy", config='{"topic": "farm"}')
        await switch(False)
        rows = await NotificationService()._get_providers_for_event(db_session, "on_print_complete", None)
        assert [row.name for row in rows if row.provider_type != "inbox"] == [other.name]

    async def test_an_action_is_stopped_too(self, db_session, switch, ha, notification_provider_factory):
        await notification_provider_factory(
            name="Light",
            provider_type="homeassistant",
            config=json.dumps({"mode": "action", "service": "light.turn_on", "data": '{"entity_id": "light.shop"}'}),
        )
        await switch(False)
        await _print_ends(db_session)
        assert ha == []

    async def test_an_environment_that_sets_both_is_on(self, db_session, switch, home, ha, monkeypatch):
        await switch(False)
        monkeypatch.setenv("HA_URL", "http://ha.env:8123")
        monkeypatch.setenv("HA_TOKEN", "env")
        await _print_ends(db_session)
        assert [url for url, _ in ha] == ["http://ha.env:8123/api/services/persistent_notification/create"]

    async def test_the_digest_waits_with_its_events(self, db_session, switch, home, ha):
        db_session.add(
            NotificationDigestQueue(provider_id=home.id, event_type="print_complete", title="Done", message="Done")
        )
        await db_session.commit()
        await switch(False)
        await NotificationService().send_digest(home.id)
        assert ha == []
        assert await _count(db_session, NotificationDigestQueue) == 1
        assert await _count(db_session, NotificationLog) == 0

        await switch(True)
        await NotificationService().send_digest(home.id)
        assert len(ha) == 1
        assert await _count(db_session, NotificationDigestQueue) == 0

    async def test_a_test_says_why_nothing_comes(self, async_client, switch, home, ha):
        await switch(False)
        answer = (await async_client.post(f"/api/v1/notifications/{home.id}/test")).json()
        assert answer["success"] is False
        assert "turned off" in answer["message"] and "Settings → Network" in answer["message"]
        draft = {"provider_type": "homeassistant", "config": {}}
        answer = (await async_client.post("/api/v1/notifications/test-config", json=draft)).json()
        assert answer["success"] is False and "turned off" in answer["message"]
        assert ha == []


class TestTellingOfIt:
    @pytest.fixture
    async def told(self, db_session, monkeypatch):
        monkeypatch.setattr(module, "_internal_templates_ready", True)
        monkeypatch.setattr(i18n, "_current_language", "uk")
        monkeypatch.setattr(channel_failures, "_postponed", set())
        await locale_updater._update_notification_templates(db_session, "uk")
        await db_session.execute(update(User).values(inbox_events=[]))
        await db_session.execute(delete(Settings).where(Settings.key == "language"))
        db_session.add(Settings(key="language", value="uk"))
        events = [channel_failures.FAILED, channel_failures.RECOVERED]
        db_session.add(
            User(username=str(uuid.uuid4()), password_hash="x", role="admin", is_active=True, inbox_events=events)
        )
        await db_session.commit()

        async def read():
            async with database.async_session() as db:
                rows = await db.execute(select(UserNotification).order_by(UserNotification.id))
                return [(row.title, row.message) for row in rows.scalars()]

        return read

    async def _look(self, *minutes):
        for minute in minutes:
            await channel_failures.review(now=T0 + timedelta(minutes=minute))

    async def _shown(self, async_client, channel):
        return (await async_client.get(f"/api/v1/notifications/{channel.id}")).json()

    async def test_once_and_the_card_says_it(self, async_client, switch, home, told):
        # So does a farm that sent through Home Assistant with the switch off, at its first start after the update.
        await switch(False)
        await self._look(0, 1, 2, 500)
        assert await told() == [
            (
                "Збій каналу сповіщень: Дім",
                "Інтеграцію з Home Assistant вимкнено в «Налаштування → Мережа», "
                "тож через цей канал нічого не надсилається.",
            )
        ]
        card = await self._shown(async_client, home)
        assert (card["failure_kind"], card["failure_last_at"]) == ("integration_off", None)
        assert card["failing_since"] is not None

    async def test_switched_on_in_settings_the_card_is_clean_at_once(self, async_client, switch, home, told):
        await switch(False)
        await self._look(0)
        await switch(True)
        assert (await self._shown(async_client, home))["failing_since"] is None
        await self._look(1)
        assert len(await told()) == 1

    async def test_switched_on_past_the_settings_page_the_review_ends_it(
        self, async_client, switch, home, told, monkeypatch
    ):
        await switch(False)
        await self._look(0)
        monkeypatch.setenv("HA_URL", "http://ha.env:8123")
        monkeypatch.setenv("HA_TOKEN", "env")
        await self._look(1)
        assert [title for title, _ in await told()] == [
            "Збій каналу сповіщень: Дім",
            "Канал сповіщень знову працює: Дім",
        ]
        assert (await self._shown(async_client, home))["failing_since"] is None

    async def test_a_channel_switched_off_itself_is_not_talked_of(self, async_client, db_session, switch, home, told):
        home.enabled = False
        await db_session.commit()
        await switch(False)
        await self._look(0, 1)
        assert await told() == []

    async def test_a_working_channel_is_not_talked_of(self, async_client, switch, home, told):
        await switch(True)
        await self._look(0, 1)
        assert await told() == []
        assert (await self._shown(async_client, home))["failing_since"] is None

    async def test_switched_on_between_the_look_and_the_notice(self, async_client, switch, home, told, monkeypatch):
        await switch(False)
        settle = channel_failures._settle

        async def late(*args):
            await switch(True)
            await settle(*args)

        monkeypatch.setattr(channel_failures, "_settle", late)
        await self._look(0)
        assert await told() == []
        assert (await self._shown(async_client, home))["failing_since"] is None

    async def test_a_failure_of_another_kind_gives_way_to_it(self, async_client, db_session, switch, home, told):
        await switch(False)
        await db_session.execute(
            update(NotificationProvider)
            .where(NotificationProvider.id == home.id)
            .values(failure_since=T0, failure_last_at=T0, failure_kind="delivery", failure_reason="HTTP 500")
        )
        await db_session.commit()
        await self._look(1)
        card = await self._shown(async_client, home)
        assert (card["failure_kind"], card["failure_last_at"], card["failure_reason"]) == (
            "integration_off",
            None,
            None,
        )
        assert len(await told()) == 1


async def test_saving_other_settings_leaves_the_state_alone(async_client, db_session, switch, home):
    await switch(True)
    await db_session.execute(
        update(NotificationProvider)
        .where(NotificationProvider.id == home.id)
        .values(failure_since=T0, failure_last_at=T0, failure_kind="delivery", failure_reason="HTTP 500")
    )
    await db_session.commit()
    answer = await async_client.put(SETTINGS, json={"ha_enabled": True, "currency": "UAH"})
    assert answer.status_code == 200, answer.text
    await db_session.refresh(home)
    assert home.failure_since == T0
