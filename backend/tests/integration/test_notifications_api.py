"""Integration tests for Notifications API endpoints.

Tests the full request/response cycle for /api/v1/notifications/ endpoints.
"""

import json
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient

from backend.app.models.telegram_chat import TelegramChat
from backend.app.services.notification_service import NotificationService


class TestNotificationsAPI:
    """Integration tests for /api/v1/notifications/ endpoints."""

    # ========================================================================
    # List endpoints
    # ========================================================================

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_list_notification_providers_empty(self, async_client: AsyncClient):
        """Verify empty list is returned when no providers exist."""
        response = await async_client.get("/api/v1/notifications/")

        assert response.status_code == 200
        assert response.json() == []

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_list_notification_providers_with_data(
        self, async_client: AsyncClient, notification_provider_factory, db_session
    ):
        """Verify list returns existing providers."""
        _provider = await notification_provider_factory(name="Test Provider")

        response = await async_client.get("/api/v1/notifications/")

        assert response.status_code == 200
        data = response.json()
        assert len(data) >= 1
        assert any(p["name"] == "Test Provider" for p in data)

    # ========================================================================
    # Create endpoints
    # ========================================================================

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_create_callmebot_provider(self, async_client: AsyncClient):
        """Verify callmebot notification provider can be created."""
        data = {
            "name": "Test CallMeBot",
            "provider_type": "callmebot",
            "enabled": True,
            "config": {"phone": "+1234567890", "apikey": "test-api-key"},
            "on_print_start": True,
            "on_print_complete": True,
            "on_print_failed": True,
            "on_print_stopped": False,
        }

        response = await async_client.post("/api/v1/notifications/", json=data)

        assert response.status_code == 200
        result = response.json()
        assert result["name"] == "Test CallMeBot"
        assert result["provider_type"] == "callmebot"
        assert result["on_print_start"] is True
        assert result["on_print_stopped"] is False

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_create_ntfy_provider(self, async_client: AsyncClient):
        """Verify ntfy notification provider can be created."""
        data = {
            "name": "Test Ntfy",
            "provider_type": "ntfy",
            "enabled": True,
            "config": {
                "server": "https://ntfy.sh",
                "topic": "test-topic",
            },
            "on_print_complete": True,
        }

        response = await async_client.post("/api/v1/notifications/", json=data)

        assert response.status_code == 200
        result = response.json()
        assert result["provider_type"] == "ntfy"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_create_provider_with_printer(self, async_client: AsyncClient, printer_factory, db_session):
        """Verify provider can be linked to specific printer."""
        printer = await printer_factory(name="Test Printer")

        data = {
            "name": "Printer Ntfy",
            "provider_type": "ntfy",
            "config": {"server": "https://ntfy.sh", "topic": "test-topic"},
            "printer_ids": [printer.id],
        }

        response = await async_client.post("/api/v1/notifications/", json=data)

        assert response.status_code == 200
        result = response.json()
        assert result["printer_ids"] == [printer.id]

    # ========================================================================
    # Get single endpoint
    # ========================================================================

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_get_notification_provider(
        self, async_client: AsyncClient, notification_provider_factory, db_session
    ):
        """Verify single provider can be retrieved."""
        provider = await notification_provider_factory(name="Get Test Provider")

        response = await async_client.get(f"/api/v1/notifications/{provider.id}")

        assert response.status_code == 200
        result = response.json()
        assert result["id"] == provider.id
        assert result["name"] == "Get Test Provider"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_get_provider_not_found(self, async_client: AsyncClient):
        """Verify 404 for non-existent provider."""
        response = await async_client.get("/api/v1/notifications/9999")

        assert response.status_code == 404

    # ========================================================================
    # Update endpoints (CRITICAL - toggle persistence)
    # ========================================================================

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_update_event_toggles(self, async_client: AsyncClient, notification_provider_factory, db_session):
        """CRITICAL: Verify notification event toggles persist correctly."""
        provider = await notification_provider_factory(
            on_print_start=True,
            on_print_complete=True,
            on_print_stopped=False,
        )

        # Toggle on_print_stopped to True
        response = await async_client.patch(f"/api/v1/notifications/{provider.id}", json={"on_print_stopped": True})

        assert response.status_code == 200
        assert response.json()["on_print_stopped"] is True

        # Verify change persisted
        response = await async_client.get(f"/api/v1/notifications/{provider.id}")
        assert response.json()["on_print_stopped"] is True

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_update_ams_alarm_toggles(self, async_client: AsyncClient, notification_provider_factory, db_session):
        """CRITICAL: Verify AMS alarm toggles persist correctly."""
        provider = await notification_provider_factory(
            on_ams_humidity_high=False,
            on_ams_temperature_high=False,
        )

        # Enable AMS alarms
        response = await async_client.patch(
            f"/api/v1/notifications/{provider.id}",
            json={
                "on_ams_humidity_high": True,
                "on_ams_temperature_high": True,
            },
        )

        assert response.status_code == 200
        result = response.json()
        assert result["on_ams_humidity_high"] is True
        assert result["on_ams_temperature_high"] is True

        # Verify persistence
        response = await async_client.get(f"/api/v1/notifications/{provider.id}")
        result = response.json()
        assert result["on_ams_humidity_high"] is True
        assert result["on_ams_temperature_high"] is True

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_enable_disable_provider(self, async_client: AsyncClient, notification_provider_factory, db_session):
        """Verify provider can be enabled/disabled."""
        provider = await notification_provider_factory(enabled=True)

        # Disable
        response = await async_client.patch(f"/api/v1/notifications/{provider.id}", json={"enabled": False})

        assert response.status_code == 200
        assert response.json()["enabled"] is False

        # Enable
        response = await async_client.patch(f"/api/v1/notifications/{provider.id}", json={"enabled": True})

        assert response.status_code == 200
        assert response.json()["enabled"] is True

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_update_quiet_hours(self, async_client: AsyncClient, notification_provider_factory, db_session):
        """Verify quiet hours can be configured."""
        provider = await notification_provider_factory(quiet_hours_enabled=False)

        response = await async_client.patch(
            f"/api/v1/notifications/{provider.id}",
            json={
                "quiet_hours_enabled": True,
                "quiet_hours_start": "22:00",
                "quiet_hours_end": "07:00",
            },
        )

        assert response.status_code == 200
        result = response.json()
        assert result["quiet_hours_enabled"] is True
        assert result["quiet_hours_start"] == "22:00"
        assert result["quiet_hours_end"] == "07:00"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_update_daily_digest(self, async_client: AsyncClient, notification_provider_factory, db_session):
        """Verify daily digest can be configured."""
        provider = await notification_provider_factory(daily_digest_enabled=False)

        response = await async_client.patch(
            f"/api/v1/notifications/{provider.id}",
            json={
                "daily_digest_enabled": True,
                "daily_digest_time": "09:00",
            },
        )

        assert response.status_code == 200
        result = response.json()
        assert result["daily_digest_enabled"] is True
        assert result["daily_digest_time"] == "09:00"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_update_multiple_event_toggles(
        self, async_client: AsyncClient, notification_provider_factory, db_session
    ):
        """Verify multiple event toggles can be updated at once."""
        provider = await notification_provider_factory(
            on_print_start=True,
            on_print_complete=True,
            on_print_failed=True,
            on_print_stopped=False,
            on_printer_offline=False,
        )

        response = await async_client.patch(
            f"/api/v1/notifications/{provider.id}",
            json={
                "on_print_start": False,
                "on_print_stopped": True,
                "on_printer_offline": True,
            },
        )

        assert response.status_code == 200
        result = response.json()
        assert result["on_print_start"] is False
        assert result["on_print_stopped"] is True
        assert result["on_printer_offline"] is True
        # Unchanged fields should remain
        assert result["on_print_complete"] is True
        assert result["on_print_failed"] is True

    # ========================================================================
    # Test notification endpoint
    # ========================================================================

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_test_notification(
        self, async_client: AsyncClient, notification_provider_factory, mock_httpx_client, db_session
    ):
        """Verify test notification can be sent."""
        provider = await notification_provider_factory()

        response = await async_client.post(f"/api/v1/notifications/{provider.id}/test")

        assert response.status_code == 200
        result = response.json()
        assert result["success"] is True

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_test_notification_disabled_provider(
        self, async_client: AsyncClient, notification_provider_factory, db_session
    ):
        """Verify test notification works even for disabled provider."""
        provider = await notification_provider_factory(enabled=False)

        response = await async_client.post(f"/api/v1/notifications/{provider.id}/test")

        # Test should still work for disabled providers
        assert response.status_code == 200

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_test_notification_for_telegram_uses_its_active_chats(
        self, async_client: AsyncClient, notification_provider_factory, db_session, monkeypatch
    ):
        """A saved Telegram provider has chats, not a legacy config chat_id."""
        provider = await notification_provider_factory(provider_type="telegram", config={"bot_token": "test-token"})
        db_session.add(TelegramChat(chat_id=42, provider_id=provider.id, is_active=True, notify_events=[]))
        await db_session.commit()

        sent: list[tuple[str, int | None]] = []

        async def fake_send(self, config, message, chat_id="", **kwargs):
            sent.append((chat_id, kwargs.get("provider_id")))
            return True, "ok"

        monkeypatch.setattr(NotificationService, "_send_telegram", fake_send)

        response = await async_client.post(f"/api/v1/notifications/{provider.id}/test")

        assert response.status_code == 200
        assert response.json()["success"] is True
        assert sent == [("42", provider.id)]

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_test_all_for_telegram_uses_its_active_chats(
        self, async_client: AsyncClient, notification_provider_factory, db_session, monkeypatch
    ):
        """Regression: /test-all must not ask Telegram config for chat_id."""
        provider = await notification_provider_factory(provider_type="telegram", config={"bot_token": "test-token"})
        db_session.add(TelegramChat(chat_id=42, provider_id=provider.id, is_active=True, notify_events=[]))
        await db_session.commit()

        sent: list[tuple[str, int | None]] = []

        async def fake_send(self, config, message, chat_id="", **kwargs):
            sent.append((chat_id, kwargs.get("provider_id")))
            return True, "ok"

        monkeypatch.setattr(NotificationService, "_send_telegram", fake_send)

        response = await async_client.post("/api/v1/notifications/test-all")

        assert response.status_code == 200
        assert response.json()["success"] == 1
        assert response.json()["failed"] == 0
        assert sent == [("42", provider.id)]

    # ========================================================================
    # Delete endpoint
    # ========================================================================

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_delete_notification_provider(
        self, async_client: AsyncClient, notification_provider_factory, db_session
    ):
        """Verify notification provider can be deleted."""
        provider = await notification_provider_factory()
        provider_id = provider.id

        response = await async_client.delete(f"/api/v1/notifications/{provider_id}")

        assert response.status_code == 200

        # Verify deleted
        response = await async_client.get(f"/api/v1/notifications/{provider_id}")
        assert response.status_code == 404

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_delete_nonexistent_provider(self, async_client: AsyncClient):
        """Verify deleting non-existent provider returns 404."""
        response = await async_client.delete("/api/v1/notifications/9999")

        assert response.status_code == 404

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_create_provider_with_first_layer_complete(self, async_client: AsyncClient):
        """Verify first layer complete toggle persists on create."""
        data = {
            "name": "First Layer Test",
            "provider_type": "ntfy",
            "config": {"server": "https://ntfy.sh", "topic": "test"},
            "on_first_layer_complete": True,
        }

        response = await async_client.post("/api/v1/notifications/", json=data)

        assert response.status_code == 200
        result = response.json()
        assert result["on_first_layer_complete"] is True

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_update_first_layer_complete_toggle(
        self, async_client: AsyncClient, notification_provider_factory, db_session
    ):
        """CRITICAL: Verify first layer complete toggle persists correctly."""
        provider = await notification_provider_factory(on_first_layer_complete=False)

        response = await async_client.patch(
            f"/api/v1/notifications/{provider.id}",
            json={"on_first_layer_complete": True},
        )

        assert response.status_code == 200
        assert response.json()["on_first_layer_complete"] is True

        # Verify persistence
        response = await async_client.get(f"/api/v1/notifications/{provider.id}")
        assert response.json()["on_first_layer_complete"] is True

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_first_layer_complete_independent_from_other_toggles(
        self, async_client: AsyncClient, notification_provider_factory, db_session
    ):
        """Verify first layer complete is independent from bed cooled and print complete."""
        provider = await notification_provider_factory(
            on_print_complete=True,
            on_bed_cooled=False,
            on_first_layer_complete=True,
        )

        response = await async_client.get(f"/api/v1/notifications/{provider.id}")
        result = response.json()
        assert result["on_print_complete"] is True
        assert result["on_bed_cooled"] is False
        assert result["on_first_layer_complete"] is True

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_photo_skip_events_round_trip(self, async_client: AsyncClient):
        """Upstream #2877: the events sent without a photo persist on create and PATCH."""
        data = {
            "name": "Photo Skip",
            "provider_type": "ntfy",
            "config": {"server": "https://ntfy.sh", "topic": "test"},
            "photo_skip_events": ["print_progress", "print_start"],
        }
        response = await async_client.post("/api/v1/notifications/", json=data)
        assert response.status_code == 200
        provider_id = response.json()["id"]
        assert response.json()["photo_skip_events"] == ["print_progress", "print_start"]

        response = await async_client.patch(
            f"/api/v1/notifications/{provider_id}", json={"photo_skip_events": ["first_layer_complete"]}
        )
        assert response.status_code == 200
        response = await async_client.get(f"/api/v1/notifications/{provider_id}")
        assert response.json()["photo_skip_events"] == ["first_layer_complete"]

        # A PATCH that does not name the list leaves it alone.
        response = await async_client.patch(f"/api/v1/notifications/{provider_id}", json={"name": "Renamed"})
        assert response.status_code == 200
        assert response.json()["photo_skip_events"] == ["first_layer_complete"]

        response = await async_client.patch(f"/api/v1/notifications/{provider_id}", json={"photo_skip_events": []})
        assert response.status_code == 200
        response = await async_client.get(f"/api/v1/notifications/{provider_id}")
        assert response.json()["photo_skip_events"] == []

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_photo_skip_events_refuses_an_unknown_event(
        self, async_client: AsyncClient, notification_provider_factory
    ):
        provider = await notification_provider_factory()
        response = await async_client.patch(
            f"/api/v1/notifications/{provider.id}", json={"photo_skip_events": ["print_progres"]}
        )
        assert response.status_code == 422

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_channel_from_before_the_column_skips_nothing(
        self, async_client: AsyncClient, notification_provider_factory, db_session
    ):
        from sqlalchemy import text

        provider = await notification_provider_factory(name="Before m296")
        await db_session.execute(
            text("UPDATE notification_providers SET photo_skip_events = NULL WHERE id = :id"), {"id": provider.id}
        )
        await db_session.commit()

        response = await async_client.get(f"/api/v1/notifications/{provider.id}")
        assert response.status_code == 200
        assert response.json()["photo_skip_events"] == []

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_create_provider_with_missing_spool_assignment_toggle(self, async_client: AsyncClient):
        """Verify missing spool assignment toggle persists on create."""
        data = {
            "name": "Missing Spool Assignment Test",
            "provider_type": "ntfy",
            "config": {"server": "https://ntfy.sh", "topic": "test"},
            "on_print_missing_spool_assignment": True,
        }

        response = await async_client.post("/api/v1/notifications/", json=data)

        assert response.status_code == 200
        result = response.json()
        assert result["on_print_missing_spool_assignment"] is True

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_update_missing_spool_assignment_toggle(
        self, async_client: AsyncClient, notification_provider_factory, db_session
    ):
        """CRITICAL: Verify missing spool assignment toggle persists correctly."""
        provider = await notification_provider_factory(on_print_missing_spool_assignment=False)

        response = await async_client.patch(
            f"/api/v1/notifications/{provider.id}",
            json={"on_print_missing_spool_assignment": True},
        )

        assert response.status_code == 200
        assert response.json()["on_print_missing_spool_assignment"] is True

        response = await async_client.get(f"/api/v1/notifications/{provider.id}")
        assert response.json()["on_print_missing_spool_assignment"] is True


class TestNotificationTemplatesAPI:
    """Integration tests for /api/v1/notification-templates/ endpoints."""

    @pytest.fixture
    async def seeded_templates(self, db_session):
        """Seed notification templates for tests."""
        from backend.app.models.notification_template import DEFAULT_TEMPLATES, NotificationTemplate

        templates = []
        for template_data in DEFAULT_TEMPLATES:
            template = NotificationTemplate(**template_data)
            db_session.add(template)
            templates.append(template)
        await db_session.commit()
        for template in templates:
            await db_session.refresh(template)
        return templates

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_list_templates(self, async_client: AsyncClient, seeded_templates):
        """Verify default templates are seeded and can be listed."""
        response = await async_client.get("/api/v1/notification-templates/")

        assert response.status_code == 200
        templates = response.json()
        # Should have default templates seeded
        assert len(templates) >= 1

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_get_template_by_id(self, async_client: AsyncClient, seeded_templates):
        """Verify template can be retrieved by ID."""
        # Get first template ID from seeded data
        template_id = seeded_templates[0].id

        response = await async_client.get(f"/api/v1/notification-templates/{template_id}")

        assert response.status_code == 200
        template = response.json()
        assert template["id"] == template_id

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_update_template(self, async_client: AsyncClient, seeded_templates):
        """Verify template can be updated."""
        # Get first template
        template_id = seeded_templates[0].id

        # Update it (route uses PUT, not PATCH)
        response = await async_client.put(
            f"/api/v1/notification-templates/{template_id}",
            json={
                "title_template": "Custom Title: {printer}",
                "body_template": "Custom body for {filename}",
            },
        )

        assert response.status_code == 200
        result = response.json()
        assert result["title_template"] == "Custom Title: {printer}"
        assert result["body_template"] == "Custom body for {filename}"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_reset_template_to_default(self, async_client: AsyncClient, seeded_templates):
        """Verify template can be reset to default."""
        template_id = seeded_templates[0].id

        response = await async_client.post(f"/api/v1/notification-templates/{template_id}/reset")

        assert response.status_code == 200
        result = response.json()
        assert result["is_default"] is True

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_an_edited_template_outlives_a_restart_and_a_language_change(
        self, async_client: AsyncClient, seeded_templates, db_session
    ):
        """#164: the locale sync of every start wrote the shipped text over a person's own."""
        from backend.app.services import locale_updater

        template = seeded_templates[0]
        saved = await async_client.put(
            f"/api/v1/notification-templates/{template.id}",
            json={"title_template": "Mine: {printer}", "body_template": "My words for {filename}"},
        )
        assert saved.json()["is_default"] is False

        for lang in ("en", "uk"):
            await locale_updater._update_notification_templates(db_session, lang)
            await db_session.commit()

        after = (await async_client.get(f"/api/v1/notification-templates/{template.id}")).json()
        assert (after["title_template"], after["body_template"]) == ("Mine: {printer}", "My words for {filename}")
        # The editor's list shows the name, which nobody can edit: it follows the language all the same.
        assert after["name"] == locale_updater.shipped_template(template.event_type, "uk")["name"]

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_save_that_changes_nothing_leaves_the_template_shipped(self, async_client: AsyncClient, db_session):
        from sqlalchemy import select

        from backend.app.models.notification_template import NotificationTemplate
        from backend.app.services import locale_updater

        await locale_updater._update_notification_templates(db_session, "en")
        await db_session.commit()
        row = (
            await db_session.execute(
                select(NotificationTemplate).where(NotificationTemplate.event_type == "print_start")
            )
        ).scalar_one()

        saved = await async_client.put(
            f"/api/v1/notification-templates/{row.id}",
            json={"title_template": row.title_template, "body_template": row.body_template},
        )

        assert saved.json()["is_default"] is True

    @pytest.mark.asyncio
    @pytest.mark.integration
    @pytest.mark.parametrize("lang", ["en", "uk"])
    async def test_reset_gives_every_shipped_template_back_in_the_system_language(
        self, async_client: AsyncClient, db_session, lang
    ):
        """#164: a reset wrote English on a Ukrainian farm, and answered 500 for what only the JSON ships."""
        import json

        from sqlalchemy import select

        from backend.app.models.notification_template import NotificationTemplate
        from backend.app.models.settings import Settings
        from backend.app.services import locale_updater

        db_session.add(Settings(key="language", value=lang))
        await locale_updater._update_notification_templates(db_session, lang)
        await db_session.commit()
        shipped = json.loads(
            (locale_updater.DATA_DIR / f"notification_templates_{lang}.json").read_text(encoding="utf-8")
        )
        ids = dict((await db_session.execute(select(NotificationTemplate.event_type, NotificationTemplate.id))).all())
        await db_session.commit()
        assert set(shipped) <= set(ids)

        for event_type, text in shipped.items():
            url = f"/api/v1/notification-templates/{ids[event_type]}"
            await async_client.put(url, json={"title_template": "mine", "body_template": "mine"})
            response = await async_client.post(f"{url}/reset")
            assert response.status_code == 200, (event_type, response.text)
            result = response.json()
            assert (result["title_template"], result["body_template"], result["is_default"]) == (
                text["title_template"],
                text["body_template"],
                True,
            ), event_type

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_language_change_reaches_the_next_message(self, seeded_templates, db_session):
        """A template read once was kept in memory, and the messages stayed in the old language until a restart."""
        from backend.app.services import locale_updater
        from backend.app.services.notification_service import notification_service

        await locale_updater.update_locale_data(db_session, "en")
        assert (await notification_service._get_template(db_session, "print_start")).title_template == "Print Started"

        await locale_updater.update_locale_data(db_session, "uk")

        template = await notification_service._get_template(db_session, "print_start")
        assert template.title_template == locale_updater.shipped_template("print_start", "uk")["title_template"]
        notification_service.clear_template_cache()


class TestHomeAssistantNotificationProvider:
    """Integration tests for Home Assistant notification provider."""

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_create_homeassistant_provider(self, async_client: AsyncClient):
        """Verify homeassistant notification provider can be created with empty config."""
        data = {
            "name": "HA Notifications",
            "provider_type": "homeassistant",
            "enabled": True,
            "config": {},
            "on_print_complete": True,
            "on_print_failed": True,
        }

        response = await async_client.post("/api/v1/notifications/", json=data)

        assert response.status_code == 200
        result = response.json()
        assert result["name"] == "HA Notifications"
        assert result["provider_type"] == "homeassistant"
        assert result["on_print_complete"] is True
        assert result["on_print_failed"] is True

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_update_homeassistant_provider(
        self, async_client: AsyncClient, notification_provider_factory, db_session
    ):
        """Verify homeassistant provider can be updated."""
        provider = await notification_provider_factory(
            name="HA Test",
            provider_type="homeassistant",
            config="{}",
        )

        response = await async_client.patch(
            f"/api/v1/notifications/{provider.id}",
            json={"on_print_start": True, "on_printer_offline": True},
        )

        assert response.status_code == 200
        result = response.json()
        assert result["on_print_start"] is True
        assert result["on_printer_offline"] is True

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_test_homeassistant_config_without_ha_settings(self, async_client: AsyncClient):
        """Verify test-config returns error when HA is not configured."""
        response = await async_client.post(
            "/api/v1/notifications/test-config",
            json={"provider_type": "homeassistant", "config": {}},
        )

        assert response.status_code == 200
        result = response.json()
        assert result["success"] is False
        assert "not configured" in result["message"].lower() or "Home Assistant" in result["message"]


class TestSignalNotificationProvider:
    """Integration tests for the Signal (signal-cli-rest-api) notification provider."""

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_create_signal_provider(self, async_client: AsyncClient):
        """Verify a signal notification provider can be created."""
        data = {
            "name": "Signal Notifications",
            "provider_type": "signal",
            "enabled": True,
            "config": {
                "server": "http://localhost:8080",
                "sender_number": "+15550000000",
                "recipient_type": "numbers",
                "numbers": "+15551111111",
            },
            "on_print_complete": True,
            "on_print_failed": True,
        }

        response = await async_client.post("/api/v1/notifications/", json=data)

        assert response.status_code == 200
        result = response.json()
        assert result["name"] == "Signal Notifications"
        assert result["provider_type"] == "signal"
        assert result["config"]["sender_number"] == "+15550000000"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_update_signal_provider(self, async_client: AsyncClient, notification_provider_factory, db_session):
        """Verify a signal provider's recipient config can be switched to a group."""
        provider = await notification_provider_factory(
            name="Signal Test",
            provider_type="signal",
            config='{"server": "http://localhost:8080", "sender_number": "+15550000000", "recipient_type": "numbers", "numbers": "+15551111111"}',
        )

        response = await async_client.patch(
            f"/api/v1/notifications/{provider.id}",
            json={
                "config": {
                    "server": "http://localhost:8080",
                    "sender_number": "+15550000000",
                    "recipient_type": "group",
                    "group_id": "group.abc123==",
                }
            },
        )

        assert response.status_code == 200
        result = response.json()
        assert result["config"]["recipient_type"] == "group"
        assert result["config"]["group_id"] == "group.abc123=="

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_test_signal_config_without_server(self, async_client: AsyncClient):
        """Verify test-config returns a clear error when the Signal API URL is missing."""
        response = await async_client.post(
            "/api/v1/notifications/test-config",
            json={"provider_type": "signal", "config": {"sender_number": "+15550000000", "numbers": "+15551111111"}},
        )

        assert response.status_code == 200
        result = response.json()
        assert result["success"] is False
        assert "Signal API URL" in result["message"]


class TestProviderEventsEndpoint:
    """``GET /notifications/events`` — the list the provider form renders from.

    It exists because three hand-kept copies on the frontend drifted: the
    dialog offered 18 of the 34 flags, and six of the sixteen it hid default to
    ON, so a new provider quietly sent events nobody had been shown. These
    tests pin the contract that makes a hand-kept copy unnecessary.
    """

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_every_provider_flag_is_listed_exactly_once(self, async_client: AsyncClient):
        from backend.app.models.notification import PROVIDER_EVENT_DEFAULTS

        response = await async_client.get("/api/v1/notifications/events")

        assert response.status_code == 200
        rows = response.json()
        flags = [row["flag"] for row in rows]
        assert len(flags) == len(set(flags))
        assert set(flags) == set(PROVIDER_EVENT_DEFAULTS)

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_the_defaults_are_the_registry_defaults(self, async_client: AsyncClient):
        """What the form pre-ticks has to be what the backend would store anyway."""
        from backend.app.models.notification import PROVIDER_EVENT_DEFAULTS

        rows = (await async_client.get("/api/v1/notifications/events")).json()

        assert {row["flag"]: row["default"] for row in rows} == PROVIDER_EVENT_DEFAULTS

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_every_row_carries_catalogued_events_severity_and_group(self, async_client: AsyncClient):
        from backend.app.services.notification_events import EVENT_CATALOG, GROUPS, SEVERITIES

        rows = (await async_client.get("/api/v1/notifications/events")).json()

        for row in rows:
            assert row["event_types"], row["flag"]
            assert set(row["event_types"]) <= set(EVENT_CATALOG), row["flag"]
            assert row["group"] in GROUPS, row["flag"]
            assert row["severity"] in SEVERITIES, row["flag"]

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_the_photo_events_are_marked(self, async_client: AsyncClient):
        """The form lists the events a channel may send without its photo from this mark (upstream #2877)."""
        from backend.app.schemas.notification import PHOTO_EVENTS

        rows = (await async_client.get("/api/v1/notifications/events")).json()

        marked = {event for row in rows if row["photo"] for event in row["event_types"]}
        assert marked == PHOTO_EVENTS
        assert all(len(row["event_types"]) == 1 for row in rows if row["photo"])

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_the_sensor_aggregates_carry_their_members_and_the_strictest_severity(
        self, async_client: AsyncClient
    ):
        """One switch silences several events, so it must look as serious as the worst."""
        rows = {row["flag"]: row for row in (await async_client.get("/api/v1/notifications/events")).json()}

        assert rows["on_sensor_threshold"]["event_types"] == [
            "sensor_above_max",
            "sensor_below_min",
            "sensor_back_in_range",
        ]
        assert rows["on_sensor_threshold"]["severity"] == "error"
        assert rows["on_sensor_silent"]["event_types"] == ["sensor_silent", "sensor_speaking_again"]
        assert rows["on_sensor_silent"]["severity"] == "warning"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_rows_arrive_grouped_in_catalog_order(self, async_client: AsyncClient):
        """The UI renders the list as it arrives, so the order is part of the contract."""
        from backend.app.services.notification_events import GROUPS

        rows = (await async_client.get("/api/v1/notifications/events")).json()

        seen: list[str] = []
        for row in rows:
            if not seen or seen[-1] != row["group"]:
                seen.append(row["group"])
        assert len(seen) == len(set(seen)), f"a group is split across the list: {seen}"
        assert seen == [g for g in GROUPS if g in seen]

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_the_path_is_not_read_as_a_provider_id(self, async_client: AsyncClient):
        """``/events`` must be declared above ``/{provider_id}``; the other way it 422s."""
        response = await async_client.get("/api/v1/notifications/events")

        assert response.status_code == 200
        assert isinstance(response.json(), list)


class TestTelegramProviderRestarts:
    """Which provider edits may bounce the Telegram poller, and which may not (#50).

    A restart drops a healthy ``getUpdates`` long poll and builds a new bot;
    every save of a telegram provider used to do it, so renaming one raced a
    start against the poller it was replacing. The bot reads exactly one
    thing — ``telegram_bot.current_bot_provider``, the OLDEST enabled telegram
    row's token — and the routes ask that reader before and after a save:
    only a different answer costs a restart. So a token on a disabled row, on
    a non-telegram row or on a younger enabled telegram row is as invisible
    as a rename, and creating a second enabled telegram provider behind the
    bot's own changes nothing either.
    """

    @pytest.fixture
    def restart_bot(self):
        """The attribute the routes' lazy import resolves at call time."""
        with patch("backend.app.services.telegram_bot.restart_telegram_bot", new_callable=AsyncMock) as mock:
            yield mock

    @staticmethod
    async def _telegram(notification_provider_factory, **kwargs):
        kwargs.setdefault("provider_type", "telegram")
        kwargs.setdefault("config", {"bot_token": "111:AAold"})
        return await notification_provider_factory(**kwargs)

    # ------------------------------------------------------------------
    # What the card reads: does the bot take commands
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_telegram_provider_says_whether_its_bot_takes_commands(
        self, async_client: AsyncClient, notification_provider_factory, monkeypatch
    ):
        from backend.app.services import telegram_bot as tb

        up = await self._telegram(notification_provider_factory, name="Up")
        out = await self._telegram(notification_provider_factory, name="Out", config={"bot_token": "222:AAsecret"})
        off = await self._telegram(notification_provider_factory, name="Off", enabled=False)
        other = await notification_provider_factory(name="Other")
        monkeypatch.setattr(
            tb,
            "_statuses",
            {
                up.id: tb.BotStatus("running"),
                out.id: tb.BotStatus("connecting", "Cannot connect to https://api.telegram.org/bot222:AAsecret/getMe"),
                off.id: tb.BotStatus("connecting", "a leftover"),
                other.id: tb.BotStatus("connecting", "not a bot at all"),
            },
        )

        rows = {row["name"]: row for row in (await async_client.get("/api/v1/notifications/")).json()}

        assert (rows["Up"]["bot_state"], rows["Up"]["bot_error"]) == ("running", None)
        assert rows["Out"]["bot_state"] == "connecting"
        assert "Cannot connect" in rows["Out"]["bot_error"]
        assert "AAsecret" not in rows["Out"]["bot_error"]
        for name in ("Off", "Other"):
            assert (rows[name]["bot_state"], rows[name]["bot_error"]) == (None, None)

    # ------------------------------------------------------------------
    # Update: only the token and the enabled flag matter
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_renaming_a_provider_leaves_the_poller_alone(
        self, async_client: AsyncClient, notification_provider_factory, restart_bot
    ):
        provider = await self._telegram(notification_provider_factory, name="Farm bot")

        response = await async_client.patch(f"/api/v1/notifications/{provider.id}", json={"name": "Shop bot"})

        assert response.status_code == 200
        assert response.json()["name"] == "Shop bot"
        assert restart_bot.await_count == 0

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_the_digest_schedule_is_not_the_bots_business(
        self, async_client: AsyncClient, notification_provider_factory, restart_bot
    ):
        provider = await self._telegram(notification_provider_factory, daily_digest_enabled=False)

        response = await async_client.patch(
            f"/api/v1/notifications/{provider.id}",
            json={"daily_digest_enabled": True, "daily_digest_time": "09:00"},
        )

        assert response.status_code == 200
        result = response.json()
        assert result["daily_digest_enabled"] is True
        assert result["daily_digest_time"] == "09:00"
        assert restart_bot.await_count == 0

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_config_key_beside_the_token_does_not_restart(
        self, async_client: AsyncClient, notification_provider_factory, restart_bot, db_session
    ):
        """The comparison is the token, not the config blob."""
        provider = await self._telegram(notification_provider_factory, config={"bot_token": "111:AAold"})

        response = await async_client.patch(
            f"/api/v1/notifications/{provider.id}",
            json={"config": {"bot_token": "111:AAold", "chat_id": "42"}},
        )

        assert response.status_code == 200
        assert response.json()["config"] == {}
        assert response.json()["secrets_configured"]["bot_token"] is True
        await db_session.refresh(provider)
        assert json.loads(provider.config) == {"bot_token": "111:AAold", "chat_id": "42"}
        assert restart_bot.await_count == 0

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_new_token_restarts(self, async_client: AsyncClient, notification_provider_factory, restart_bot):
        provider = await self._telegram(notification_provider_factory, config={"bot_token": "111:AAold"})

        response = await async_client.patch(
            f"/api/v1/notifications/{provider.id}",
            json={"config": {"bot_token": "222:AAnew"}},
        )

        assert response.status_code == 200
        assert restart_bot.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_switching_the_provider_off_restarts(
        self, async_client: AsyncClient, notification_provider_factory, restart_bot
    ):
        """The bot is running on this row's token; it has to let go of it."""
        provider = await self._telegram(notification_provider_factory, enabled=True)

        response = await async_client.patch(f"/api/v1/notifications/{provider.id}", json={"enabled": False})

        assert response.status_code == 200
        assert restart_bot.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_switching_the_provider_on_restarts(
        self, async_client: AsyncClient, notification_provider_factory, restart_bot
    ):
        """``current_bot_provider`` only sees enabled rows, so this one just became the bot's."""
        provider = await self._telegram(notification_provider_factory, enabled=False)

        response = await async_client.patch(f"/api/v1/notifications/{provider.id}", json={"enabled": True})

        assert response.status_code == 200
        assert restart_bot.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_editing_a_disabled_providers_token_leaves_the_poller_alone(
        self, async_client: AsyncClient, notification_provider_factory, restart_bot
    ):
        """A disabled row's token is invisible to ``current_bot_provider``, so nothing the bot runs on moved.

        On an install that also carries an enabled telegram provider,
        bouncing the poller here would drop a healthy long poll for an edit
        the bot cannot see.
        """
        provider = await self._telegram(notification_provider_factory, enabled=False, config={"bot_token": "111:AAold"})

        response = await async_client.patch(
            f"/api/v1/notifications/{provider.id}",
            json={"config": {"bot_token": "222:AAnew"}},
        )

        assert response.status_code == 200
        assert restart_bot.await_count == 0

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_retyping_a_telegram_provider_as_something_else_restarts(
        self, async_client: AsyncClient, notification_provider_factory, restart_bot
    ):
        """The bot was polling on this row; after the retype it is not a telegram row at all."""
        provider = await self._telegram(notification_provider_factory, enabled=True)

        response = await async_client.patch(
            f"/api/v1/notifications/{provider.id}",
            json={"provider_type": "ntfy", "config": {"topic": "fresh-topic"}},
        )

        assert response.status_code == 200
        assert response.json()["provider_type"] == "ntfy"
        assert restart_bot.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_retyping_another_provider_as_telegram_restarts(
        self, async_client: AsyncClient, notification_provider_factory, restart_bot
    ):
        """An enabled row that just became telegram is what ``current_bot_provider`` now reads, there being no older one."""
        provider = await notification_provider_factory(
            provider_type="ntfy",
            enabled=True,
            config={"server": "https://ntfy.sh", "topic": "farm"},
        )

        response = await async_client.patch(
            f"/api/v1/notifications/{provider.id}",
            json={"provider_type": "telegram", "config": {"bot_token": "444:AAnew"}},
        )

        assert response.status_code == 200
        assert response.json()["provider_type"] == "telegram"
        assert restart_bot.await_count == 1

    # ------------------------------------------------------------------
    # Create
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_creating_an_enabled_provider_restarts(self, async_client: AsyncClient, restart_bot):
        response = await async_client.post(
            "/api/v1/notifications/",
            json={
                "name": "Farm bot",
                "provider_type": "telegram",
                "enabled": True,
                "config": {"bot_token": "111:AAold"},
            },
        )

        assert response.status_code == 200
        assert restart_bot.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_creating_a_disabled_provider_does_not_restart(self, async_client: AsyncClient, restart_bot):
        """A row the token reader cannot see changes nothing about the poller."""
        response = await async_client.post(
            "/api/v1/notifications/",
            json={
                "name": "Spare bot",
                "provider_type": "telegram",
                "enabled": False,
                "config": {"bot_token": "333:AAspare"},
            },
        )

        assert response.status_code == 200
        assert response.json()["enabled"] is False
        assert restart_bot.await_count == 0

    # ------------------------------------------------------------------
    # Delete
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_deleting_an_enabled_provider_restarts(
        self, async_client: AsyncClient, notification_provider_factory, restart_bot
    ):
        """The restart re-reads the next enabled provider, if there is one."""
        provider = await self._telegram(notification_provider_factory, enabled=True)

        response = await async_client.delete(f"/api/v1/notifications/{provider.id}")

        assert response.status_code == 200
        assert restart_bot.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_deleting_a_disabled_provider_does_not_restart(
        self, async_client: AsyncClient, notification_provider_factory, restart_bot
    ):
        provider = await self._telegram(notification_provider_factory, enabled=False)

        response = await async_client.delete(f"/api/v1/notifications/{provider.id}")

        assert response.status_code == 200
        assert restart_bot.await_count == 0

    # ------------------------------------------------------------------
    # Other provider types
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_non_telegram_provider_never_restarts(self, async_client: AsyncClient, restart_bot):
        """Create, rename, re-key, switch off and delete an ntfy row: no bot involved."""
        created = await async_client.post(
            "/api/v1/notifications/",
            json={
                "name": "Ntfy",
                "provider_type": "ntfy",
                "enabled": True,
                "config": {"server": "https://ntfy.sh", "topic": "farm"},
            },
        )
        assert created.status_code == 200
        provider_id = created.json()["id"]

        for payload in (
            {"name": "Ntfy renamed"},
            {"config": {"server": "https://ntfy.sh", "topic": "other"}},
            {"enabled": False},
        ):
            assert (await async_client.patch(f"/api/v1/notifications/{provider_id}", json=payload)).status_code == 200

        assert (await async_client.delete(f"/api/v1/notifications/{provider_id}")).status_code == 200
        assert restart_bot.await_count == 0

    # ------------------------------------------------------------------
    # More than one telegram row: every enabled one is a bot of its own
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_the_reader_lists_every_enabled_telegram_row_oldest_first(
        self, async_client: AsyncClient, notification_provider_factory
    ):
        """``current_bot_providers`` answers with every enabled row, in id order.

        One enabled provider, one bot — the session holds them all — and the
        order is the one the token-duplicate backstop leans on: the oldest row
        of a shared token is the one that polls it.

        The order cannot be pinned harder here: on SQLite, where this suite
        runs, an unordered read over a table scan is rowid order anyway, so
        dropping the ``ORDER BY`` stays green. The half of that clause with
        real value is PostgreSQL, where an UPDATE can move the row — the
        reader's docstring's argument, not this test's.

        ``async_client`` is requested for its side effect: it is the fixture
        that points the module-level session factory the reader opens at the
        test database.
        """
        from backend.app.services.telegram_bot import current_bot_providers

        older = await self._telegram(notification_provider_factory, config={"bot_token": "111:AAolder"})
        younger = await self._telegram(notification_provider_factory, config={"bot_token": "222:AAyounger"})
        assert older.id < younger.id

        assert await current_bot_providers() == [(older.id, "111:AAolder"), (younger.id, "222:AAyounger")]

        with patch("backend.app.services.telegram_bot.restart_telegram_bot", new_callable=AsyncMock):
            assert (
                await async_client.patch(f"/api/v1/notifications/{older.id}", json={"enabled": False})
            ).status_code == 200
        assert await current_bot_providers() == [(younger.id, "222:AAyounger")], "a switched-off row is not a bot"

        with patch("backend.app.services.telegram_bot.restart_telegram_bot", new_callable=AsyncMock):
            assert (
                await async_client.patch(f"/api/v1/notifications/{older.id}", json={"enabled": True})
            ).status_code == 200
        assert await current_bot_providers() == [(older.id, "111:AAolder"), (younger.id, "222:AAyounger")]

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_second_enabled_telegram_row_is_a_second_bot_and_costs_a_restart(
        self, async_client: AsyncClient, notification_provider_factory, restart_bot
    ):
        """Created, re-keyed and deleted beside the first: each moves the session's bots.

        Under one bot per process a younger enabled row was invisible — the
        reader never returned it, so nothing it did was worth a restart. Now
        it IS a bot, and the session must gain it, re-key it and lose it.
        """
        first = await self._telegram(notification_provider_factory, config={"bot_token": "111:AAbot"})

        created = await async_client.post(
            "/api/v1/notifications/",
            json={
                "name": "Second bot",
                "provider_type": "telegram",
                "enabled": True,
                "config": {"bot_token": "222:AAsecond"},
            },
        )
        assert created.status_code == 200
        second_id = created.json()["id"]
        assert restart_bot.await_count == 1, "the session must pick the new bot up"

        response = await async_client.patch(
            f"/api/v1/notifications/{second_id}",
            json={"config": {"bot_token": "333:AAsecond-rekeyed"}},
        )
        assert response.status_code == 200
        assert restart_bot.await_count == 2

        assert (await async_client.delete(f"/api/v1/notifications/{second_id}")).status_code == 200
        assert restart_bot.await_count == 3

        # A name, though, is still nothing any bot reads.
        assert (
            await async_client.patch(f"/api/v1/notifications/{first.id}", json={"name": "Renamed"})
        ).status_code == 200
        assert restart_bot.await_count == 3, "a rename is still not a restart"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_removing_the_bots_row_hands_the_poller_to_the_next_one(
        self, async_client: AsyncClient, notification_provider_factory, restart_bot
    ):
        """Delete the oldest of two enabled rows: the reader now answers with the other's token."""
        bots = await self._telegram(notification_provider_factory, config={"bot_token": "111:AAbot"})
        await self._telegram(notification_provider_factory, config={"bot_token": "222:AAnext"})

        assert (await async_client.delete(f"/api/v1/notifications/{bots.id}")).status_code == 200
        assert restart_bot.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_switching_the_bots_row_off_and_on_moves_the_reader_twice(
        self, async_client: AsyncClient, notification_provider_factory, restart_bot
    ):
        """Off hands the poller to the younger row; on takes it back — one restart each."""
        bots = await self._telegram(notification_provider_factory, config={"bot_token": "111:AAbot"})
        await self._telegram(notification_provider_factory, config={"bot_token": "222:AAnext"})

        assert (
            await async_client.patch(f"/api/v1/notifications/{bots.id}", json={"enabled": False})
        ).status_code == 200
        assert restart_bot.await_count == 1

        assert (await async_client.patch(f"/api/v1/notifications/{bots.id}", json={"enabled": True})).status_code == 200
        assert restart_bot.await_count == 2


class TestTelegramTokenIsUnique:
    """A bot token belongs to ONE Telegram provider row, and the API says so (m180).

    A telegram provider row IS a bot — its token — and Telegram serves one
    ``getUpdates`` consumer per token, so two rows behind one token are one
    bot polled twice (409 from Telegram) the moment every enabled provider
    gets its own poller. m180 cleaned up the installs that already carried
    such a pair; these are the doors that stop a new one.

    The owner's ``enabled`` flag is deliberately not asked: a switched-off
    row still owns its bot, and letting a duplicate in beside it would only
    postpone the clash to whenever somebody switches it back on.
    """

    @pytest.fixture
    def restart_bot(self):
        """The attribute the routes' lazy import resolves at call time."""
        with patch("backend.app.services.telegram_bot.restart_telegram_bot", new_callable=AsyncMock) as mock:
            yield mock

    @staticmethod
    async def _telegram(notification_provider_factory, **kwargs):
        kwargs.setdefault("provider_type", "telegram")
        kwargs.setdefault("config", {"bot_token": "111:AAold"})
        return await notification_provider_factory(**kwargs)

    @staticmethod
    def _create(name: str, token: str, **fields):
        return {
            "name": name,
            "provider_type": "telegram",
            "enabled": True,
            "config": {"bot_token": token},
            **fields,
        }

    # ------------------------------------------------------------------
    # Create
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_creating_a_second_row_behind_one_token_is_refused(
        self, async_client: AsyncClient, notification_provider_factory, restart_bot
    ):
        """409, and the refusal names the row that already owns the bot."""
        await self._telegram(notification_provider_factory, name="Farm bot", config={"bot_token": "111:AAbot"})

        response = await async_client.post("/api/v1/notifications/", json=self._create("Second bot", "111:AAbot"))

        assert response.status_code == 409
        assert "Farm bot" in response.json()["detail"]
        assert restart_bot.await_count == 0

        listed = (await async_client.get("/api/v1/notifications/")).json()
        assert [row["name"] for row in listed] == ["Farm bot"]

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_switched_off_owner_still_owns_its_token(
        self, async_client: AsyncClient, notification_provider_factory, restart_bot
    ):
        """Enabling the spare row later must not produce the pair m180 just undid."""
        await self._telegram(
            notification_provider_factory, name="Spare bot", enabled=False, config={"bot_token": "111:AAbot"}
        )

        response = await async_client.post("/api/v1/notifications/", json=self._create("Farm bot", "111:AAbot"))

        assert response.status_code == 409
        assert "Spare bot" in response.json()["detail"]
        assert restart_bot.await_count == 0

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_the_token_is_compared_trimmed(
        self, async_client: AsyncClient, notification_provider_factory, restart_bot
    ):
        """Telegram reads the same bot either way; a stray space is not a second token."""
        await self._telegram(notification_provider_factory, name="Farm bot", config={"bot_token": "111:AAbot"})

        response = await async_client.post("/api/v1/notifications/", json=self._create("Second bot", "  111:AAbot  "))

        assert response.status_code == 409
        assert "Farm bot" in response.json()["detail"]

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_another_provider_type_holding_the_same_string_does_not_block(
        self, async_client: AsyncClient, notification_provider_factory, restart_bot
    ):
        """An ntfy row is not a bot, so nothing it carries in its config owns a token."""
        await notification_provider_factory(
            name="Ntfy",
            provider_type="ntfy",
            config={"server": "https://ntfy.sh", "topic": "farm", "bot_token": "111:AAbot"},
        )

        response = await async_client.post("/api/v1/notifications/", json=self._create("Farm bot", "111:AAbot"))

        assert response.status_code == 200
        assert restart_bot.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_row_whose_config_is_not_json_owns_nothing(
        self, async_client: AsyncClient, notification_provider_factory, restart_bot
    ):
        """A restore or a hand edit can leave one behind; it must not turn provider CRUD into a 500."""
        await self._telegram(notification_provider_factory, name="Hand edited", config="not json at all")

        response = await async_client.post("/api/v1/notifications/", json=self._create("Farm bot", "111:AAbot"))

        assert response.status_code == 200
        assert response.json()["name"] == "Farm bot"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_row_with_no_token_yet_owns_nothing(
        self, async_client: AsyncClient, notification_provider_factory, restart_bot
    ):
        """Two half-filled rows are not one bot twice — there is no bot yet."""
        await self._telegram(notification_provider_factory, name="Half set up", config={})

        response = await async_client.post(
            "/api/v1/notifications/",
            json={"name": "Also half", "provider_type": "telegram", "enabled": False, "config": {}},
        )

        assert response.status_code == 200

    # ------------------------------------------------------------------
    # Update
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_updating_a_row_onto_anothers_token_is_refused_and_persists_nothing(
        self, async_client: AsyncClient, notification_provider_factory, restart_bot, db_session
    ):
        """The refusal lands after the attributes were applied, so the rollback is the contract."""
        await self._telegram(notification_provider_factory, name="Farm bot", config={"bot_token": "111:AAbot"})
        other = await self._telegram(
            notification_provider_factory, name="Shop bot", config={"bot_token": "222:AAother"}
        )

        response = await async_client.patch(
            f"/api/v1/notifications/{other.id}",
            json={"name": "Renamed too", "config": {"bot_token": "111:AAbot"}},
        )

        assert response.status_code == 409
        assert "Farm bot" in response.json()["detail"]
        assert restart_bot.await_count == 0

        kept = (await async_client.get(f"/api/v1/notifications/{other.id}")).json()
        assert kept["config"] == {}
        assert kept["secrets_configured"]["bot_token"] is True
        await db_session.refresh(other)
        assert json.loads(other.config) == {"bot_token": "222:AAother"}
        assert kept["name"] == "Shop bot"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_re_sending_a_rows_own_token_is_not_a_duplicate(
        self, async_client: AsyncClient, notification_provider_factory, restart_bot, db_session
    ):
        """The row is never its own owner — and the pair the reader answers with has not moved."""
        provider = await self._telegram(
            notification_provider_factory, name="Farm bot", config={"bot_token": "111:AAbot"}
        )

        response = await async_client.patch(
            f"/api/v1/notifications/{provider.id}",
            json={"name": "Renamed", "config": {"bot_token": "111:AAbot"}},
        )

        assert response.status_code == 200
        assert response.json()["name"] == "Renamed"
        assert response.json()["config"] == {}
        assert response.json()["secrets_configured"]["bot_token"] is True
        await db_session.refresh(provider)
        assert json.loads(provider.config) == {"bot_token": "111:AAbot"}
        assert restart_bot.await_count == 0

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_legacy_disabled_duplicate_can_still_be_renamed(
        self, async_client: AsyncClient, notification_provider_factory, restart_bot
    ):
        """m180's retained disabled row may be maintained, but not re-enabled."""
        await self._telegram(notification_provider_factory, name="Farm bot", config={"bot_token": "111:AAbot"})
        duplicate = await self._telegram(
            notification_provider_factory,
            name="Old duplicate",
            enabled=False,
            config={"bot_token": "111:AAbot"},
        )

        renamed = await async_client.patch(f"/api/v1/notifications/{duplicate.id}", json={"name": "Retired bot"})
        assert renamed.status_code == 200
        assert renamed.json()["name"] == "Retired bot"
        assert restart_bot.await_count == 0

        enabled = await async_client.patch(f"/api/v1/notifications/{duplicate.id}", json={"enabled": True})
        assert enabled.status_code == 409
        assert "Farm bot" in enabled.json()["detail"]

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_retyping_a_row_into_telegram_onto_a_taken_token_is_refused(
        self, async_client: AsyncClient, notification_provider_factory, restart_bot
    ):
        """The question is asked of the FINAL row: the retype brings its config with it."""
        await self._telegram(notification_provider_factory, name="Farm bot", config={"bot_token": "111:AAbot"})
        other = await notification_provider_factory(
            name="Ntfy", provider_type="ntfy", config={"server": "https://ntfy.sh", "topic": "farm"}
        )

        response = await async_client.patch(
            f"/api/v1/notifications/{other.id}",
            json={"provider_type": "telegram", "config": {"bot_token": "111:AAbot"}},
        )

        assert response.status_code == 409
        assert "Farm bot" in response.json()["detail"]
        assert restart_bot.await_count == 0

        kept = (await async_client.get(f"/api/v1/notifications/{other.id}")).json()
        assert kept["provider_type"] == "ntfy"
