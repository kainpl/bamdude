"""Daily summaries are per chat and never infer production from notification counts."""

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from backend.app.models.telegram_chat import TelegramChat
from backend.app.services import telegram_digest as digest
from backend.app.services.notification_service import NotificationService
from backend.app.services.telegram_handlers.stats import cb_digest
from backend.tests.integration.test_daily_digest_delivery import a_busy_day, channel
from backend.tests.integration.test_workshop_stock_plan_regressions import archive, shop  # noqa: F401

pytestmark = pytest.mark.integration


async def test_parts_not_events_and_details_check_scope(async_client, db_session, monkeypatch):
    bot = await channel(db_session, "telegram", {"bot_token": "123:CANARY"})
    chat = TelegramChat(chat_id=42, provider_id=bot.id, is_active=True, daily_digest=True, digest_format="compact")
    db_session.add(chat)
    await a_busy_day(db_session, bot, 417)
    send = AsyncMock(return_value=(True, "ok"))
    monkeypatch.setattr(NotificationService, "_send_telegram", send)
    await NotificationService().send_digest(bot.id)
    send.assert_awaited_once()
    assert "417" in send.await_args.args[1]
    keyboard = send.await_args.kwargs["extra_data"]["keyboard"]
    data = keyboard.inline_keyboard[0][0].callback_data
    callback = SimpleNamespace(
        data=data, answer=AsyncMock(), message=SimpleNamespace(chat=SimpleNamespace(id=42), answer=AsyncMock())
    )
    await cb_digest(callback, chat)
    callback.message.answer.assert_awaited_once()
    assert "№000" in callback.message.answer.await_args.args[0]
    saved = await db_session.scalar(select(TelegramChat.digest_details).where(TelegramChat.id == chat.id))
    assert sum(page.count("№") for page in saved["pages"]) == 417
    assert all(len(page.encode("utf-16-le")) <= 8192 for page in saved["pages"])
    callback.data = data.replace(saved["key"], "wrong")
    await cb_digest(callback, chat)
    assert callback.answer.await_args.kwargs["show_alert"]
    callback.data = data
    chat.digest_details = dict(saved, printers=[99])
    chat.printer_ids = [1]
    await db_session.commit()
    await cb_digest(callback, chat)
    callback.message.answer.assert_awaited_once()


async def test_day_uses_finish_and_excludes_unverified_losses(db_session, shop):
    now = datetime(2026, 3, 30, 10)
    end = digest._midnight(now.date())
    start = digest._midnight(now.date() - timedelta(days=1))
    for at, status in [(start, "completed"), (end, "completed"), (start, "failed")]:
        a, _ = await archive(db_session, shop, status=status, quantities=(2, 1))
        a.printer_id = shop["printer"].id
        a.completed_at = at
        a.quantity = 3
        a.defective_count = int(status == "completed")
        a.filament_used_grams = 300
        a.cost = 90
        a.wear_cost = 10
    await db_session.commit()
    permissions = {"printers:read", "stats:read", "archives:read_all", "orders:read", "inventory:read"}
    chat = SimpleNamespace(printer_scope=lambda: None, get_permissions=lambda: permissions, digest_finance=True)
    text = await digest.production(db_session, chat, "en", now)
    assert "1 completed" in text and "1 failed" in text
    assert "2 pcs" in text and "100 g" in text and "30.00" in text
    assert "Synthetic stock plan" in text
    assert "Failures" not in text
    chat.digest_finance = False
    text = await digest.production(db_session, chat, "en", now)
    assert "30.00" not in text and "Wear" not in text
    chat.printer_scope = lambda: frozenset([shop["printer"].id])
    assert "Synthetic stock plan" not in await digest.production(db_session, chat, "en", now)
    chat.printer_scope = lambda: frozenset()
    assert not await digest.production(db_session, chat, "en", now)


async def test_report_on_quiet_day_and_no_stale_alarms(async_client, db_session, printer_factory, monkeypatch):
    from backend.app.models.group import Group
    from backend.app.services.printer_manager import printer_manager

    await printer_factory(name="Test1")
    group = Group(name="Digest group", permissions=["printers:read"])
    db_session.add(group)
    bot = await channel(db_session, "telegram", {"bot_token": "123:CANARY"})
    db_session.add_all(
        TelegramChat(
            chat_id=i, provider_id=bot.id, is_active=True, group_id=group.id, daily_digest=True, digest_format=mode
        )
        for i, mode in enumerate(("full", "production", "compact"), 1)
    )
    await db_session.commit()
    state = SimpleNamespace(connected=True, state="FAILED", hms_errors=[])
    monkeypatch.setattr(printer_manager, "peek_status", lambda _pid: (state, 123, False))
    send = AsyncMock(return_value=(True, "ok"))
    monkeypatch.setattr(NotificationService, "_send_telegram", send)
    await NotificationService().send_digest(bot.id)
    send.assert_awaited_once()
    assert send.await_args.kwargs["chat_id"] == "2"
    assert "1/1" in send.await_args.args[1] and "Test1" not in send.await_args.args[1]
    state.hms_errors = ["warning"]
    await NotificationService().send_digest(bot.id)
    assert "Test1" in send.await_args.args[1] and "HMS" in send.await_args.args[1]


async def test_upgrade_preserves_original_digest(tmp_path):
    from sqlalchemy.ext.asyncio import create_async_engine

    from backend.app.migrations import m342_telegram_digest

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'old.db'}")
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql("CREATE TABLE telegram_chats (id INTEGER PRIMARY KEY, daily_digest BOOLEAN)")
            await conn.exec_driver_sql("INSERT INTO telegram_chats VALUES (10, 1)")
            await m342_telegram_digest.upgrade(conn)
            await m342_telegram_digest.upgrade(conn)
            result = await conn.exec_driver_sql(
                "SELECT daily_digest, digest_format, digest_finance, digest_details FROM telegram_chats"
            )
            assert result.one() == (1, "full", 0, None)
    finally:
        await engine.dispose()


async def test_chat_settings_roundtrip_without_event_text(async_client, db_session):
    bot = await channel(db_session, "telegram", {"bot_token": "123:CANARY"})
    chat = TelegramChat(
        chat_id=42, provider_id=bot.id, is_active=True, daily_digest=True, digest_details={"pages": ["private"]}
    )
    db_session.add(chat)
    await db_session.commit()
    url = f"/api/v1/telegram/chats/{chat.id}"
    result = await async_client.put(url, json={"digest_format": "production", "digest_finance": True})
    assert result.status_code == 200, result.text
    assert result.json()["digest_format"] == "production" and result.json()["digest_finance"]
    assert "private" not in result.text and "digest_details" not in result.json()
    assert (await async_client.put(url, json={"digest_format": "invalid"})).status_code == 422


async def test_forecast_uses_ledger_and_excludes_corrections(db_session):
    from functools import partial

    from backend.app.i18n import t
    from backend.app.models.spool import Spool
    from backend.app.models.spool_usage_history import SpoolUsageHistory

    end = datetime(2026, 5, 8)
    used = Spool(material="PETG", label_weight=1000, weight_used=700)
    db_session.add_all([used, Spool(material="PETG", label_weight=3000, weight_used=0)])
    await db_session.flush()
    for age, status in [(1, "completed"), (2, "ams_sync"), (8, "completed"), (0, "completed")]:
        db_session.add(
            SpoolUsageHistory(spool_id=used.id, weight_used=700, status=status, created_at=end - timedelta(days=age))
        )
    await db_session.flush()
    [line] = await digest._stock(db_session, partial(t, "en", "telegram_ui"), end - timedelta(days=7), end)
    assert "3.0 kg" in line and "~30 d" in line


async def test_direct_transport_keeps_keyboard_and_literal_names(monkeypatch):
    from backend.app.services import telegram_bot

    monkeypatch.setattr(telegram_bot, "get_bot", lambda *args: None)
    reply = SimpleNamespace(status_code=200, json=lambda: {"ok": True})
    client = SimpleNamespace(post=AsyncMock(return_value=reply))
    service = NotificationService()
    monkeypatch.setattr(service, "_get_client", AsyncMock(return_value=client))
    name = "*Order_01* [test]"
    ok, _ = await service._send_telegram(
        {"bot_token": "123:CANARY"},
        name,
        chat_id="123",
        event_type="daily_digest",
        extra_data={"keyboard": digest.details_keyboard("uk", "test")},
    )
    assert ok
    data = client.post.await_args.kwargs["json"]
    assert data["text"] == name and "parse_mode" not in data
    assert data["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "digest:test:0"


async def test_attention_uses_current_assignment_and_current_scope(db_session, printer_factory, monkeypatch):
    from backend.app.models.spool import Spool
    from backend.app.models.spool_assignment import SpoolAssignment
    from backend.app.services.printer_manager import printer_manager

    printer = await printer_factory(name="Mini-2")
    await printer_factory(name="Other")
    spool = Spool(material="PETG", label_weight=1000, weight_used=950, low_stock_threshold_pct=15)
    db_session.add(spool)
    await db_session.flush()
    assignment = SpoolAssignment(spool_id=spool.id, printer_id=printer.id, ams_id=255, tray_id=0)
    db_session.add(assignment)
    await db_session.flush()
    state = SimpleNamespace(connected=True, state="RUNNING", hms_errors=[])
    monkeypatch.setattr(printer_manager, "peek_status", lambda _pid: (state, 123, False))
    chat = SimpleNamespace(
        printer_scope=lambda: frozenset([printer.id]),
        get_permissions=lambda: {"printers:read", "maintenance:read", "inventory:read"},
    )
    now = datetime(2026, 3, 30, 10)
    text = await digest.production(db_session, chat, "uk", now)
    assert "Мало філаменту · Mini-2" in text and "1/1" in text and "Other" not in text
    await db_session.delete(assignment)
    await db_session.flush()
    assert "Мало філаменту" not in await digest.production(db_session, chat, "uk", now)
    state.hms_errors = ["old"]
    monkeypatch.setattr(printer_manager, "peek_status", lambda _pid: (state, 123, True))
    text = await digest.production(db_session, chat, "uk", now)
    assert "0/1" in text and "HMS" not in text and "Немає свіжих даних · Mini-2" in text


async def test_aiogram_keeps_summary_plain_and_attaches_keyboard(monkeypatch):
    from backend.app.services import telegram_bot

    bot = SimpleNamespace(token="123:CANARY")
    monkeypatch.setattr(telegram_bot, "get_bot", lambda *args: bot)
    send = AsyncMock(return_value=True)
    monkeypatch.setattr(telegram_bot, "send_message", send)
    keyboard = digest.details_keyboard("en", "test")
    ok, _ = await NotificationService()._send_telegram(
        {"bot_token": bot.token},
        "*test_*",
        chat_id="42",
        provider_id=1,
        event_type="daily_digest",
        extra_data={"keyboard": keyboard},
    )
    assert ok
    send.assert_awaited_once_with(1, "42", "*test_*", parse_mode=None, reply_markup=keyboard)
