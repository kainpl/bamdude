"""Telegram quick actions on a downtime record («Extended maintenance», spec §6.8).

The alert of a failure that opened a record, or joined one (HMS error, failed print, AI pause,
offline), carries one row — Cause, Description, Close downtime — when the farm keeps the
journal, the chat may update maintenance and the printer has an open record. Every tap asks all
of it again, and the record's printer against the chat's scope; a refused tap writes nothing.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import select

from backend.app.core import database
from backend.app.core.printer_scope import load_chat_scope
from backend.app.models.downtime import DowntimeCause, DowntimeRecord
from backend.app.models.group import Group
from backend.app.models.notification import NotificationProvider
from backend.app.models.printer import Printer
from backend.app.models.settings import Settings
from backend.app.models.telegram_chat import TelegramChat
from backend.app.services import downtime_records
from backend.app.services.maintenance_reset import NOBODY
from backend.app.services.notification_service import NotificationService
from backend.app.services.telegram_handlers import downtime_handlers as dt

pytestmark = pytest.mark.asyncio

CHAT = 4242
RIGHTS = ["maintenance:read", "maintenance:update"]


class _State:
    def __init__(self) -> None:
        self.data: dict = {}
        self.state = None

    async def clear(self):
        self.data = {}
        self.state = None

    async def set_state(self, value):
        self.state = value

    async def update_data(self, **values):
        self.data.update(values)

    async def get_data(self):
        return dict(self.data)


async def _switch(db, on: bool) -> None:
    row = await db.scalar(select(Settings).where(Settings.key == "extended_maintenance_enabled"))
    if row is None:
        db.add(Settings(key="extended_maintenance_enabled", value="true" if on else "false"))
    else:
        row.value = "true" if on else "false"
    await db.commit()


@pytest.fixture
async def farm(db_session, printer_factory):
    await _switch(db_session, True)
    printer = await printer_factory(name="Farm-1")
    other = await printer_factory(name="Farm-2")
    group = Group(name="tg-maintenance", permissions=list(RIGHTS))
    provider = NotificationProvider(name="bot", provider_type="telegram", enabled=True, config='{"bot_token": "1:x"}')
    db_session.add_all([group, provider])
    await db_session.flush()
    db_session.add(
        TelegramChat(chat_id=CHAT, provider_id=provider.id, is_active=True, label="Farm chat", group_id=group.id)
    )
    cause = DowntimeCause(name="Heater cartridge", category="hotend", sort_order=1)
    archived = DowntimeCause(name="Old cause", category="hotend", sort_order=2, is_archived=True)
    db_session.add_all([cause, archived])
    await db_session.flush()
    record = await downtime_records.open_manual(
        db_session,
        printer.id,
        started_at=datetime.now(timezone.utc) - timedelta(hours=1),
        ended_at=None,
        cause_id=None,
        description=None,
        performer=NOBODY,
    )
    await db_session.commit()
    return {
        "printer": printer.id,
        "other": other.id,
        "group": group.id,
        "cause": cause.id,
        "archived": archived.id,
        "record": record.id,
    }


async def _chat(db_session) -> TelegramChat:
    """The chat as the auth middleware hands it over: read in a session of its own, its scope loaded."""
    async with database.async_session() as db:
        chat = await db.scalar(select(TelegramChat).where(TelegramChat.chat_id == CHAT))
        await load_chat_scope(db, chat)
    return chat


async def _record(db_session, record_id: int) -> DowntimeRecord | None:
    async with database.async_session() as db:
        return await db.get(DowntimeRecord, record_id)


def _callback(data: str):
    callback = MagicMock()
    callback.data = data
    callback.from_user = MagicMock(id=7)
    callback.answer = AsyncMock()
    callback.message = MagicMock()
    callback.message.chat = MagicMock(id=CHAT)
    callback.message.answer = AsyncMock()
    callback.message.edit_text = AsyncMock()
    return callback


def _message(text: str | None):
    message = MagicMock()
    message.text = text
    message.chat = MagicMock(id=CHAT)
    message.answer = AsyncMock()
    return message


def _data(markup) -> list[str]:
    return [button.callback_data for row in markup.inline_keyboard for button in row]


def _refused(callback) -> bool:
    return any(call.kwargs.get("show_alert") for call in callback.answer.await_args_list)


async def _keyboard(event_type: str, printer_id: int):
    return await NotificationService()._build_telegram_actions(event_type, printer_id, CHAT)


class TestTheAlertKeyboard:
    @pytest.mark.parametrize("event_type", ["printer_error", "print_failed", "ai_failure_detection", "printer_offline"])
    async def test_a_failure_alert_carries_the_row(self, farm, event_type):
        markup = await _keyboard(event_type, farm["printer"])

        rid = farm["record"]
        assert [f"dt:c:{rid}", f"dt:n:{rid}", f"dt:x:{rid}"] == [d for d in _data(markup) if d.startswith("dt:")]

    async def test_not_on_another_event(self, farm):
        markup = await _keyboard("print_progress", farm["printer"])

        assert markup is None or not any(d.startswith("dt:") for d in _data(markup))

    async def test_not_while_the_module_is_off(self, farm, db_session):
        await _switch(db_session, False)

        assert await _keyboard("printer_error", farm["printer"]) is None

    async def test_not_without_the_right(self, farm, db_session):
        group = await db_session.get(Group, farm["group"])
        group.permissions = ["maintenance:read"]
        await db_session.commit()

        assert await _keyboard("printer_error", farm["printer"]) is None

    async def test_not_without_an_open_record(self, farm):
        assert await _keyboard("printer_error", farm["other"]) is None

    async def test_callback_data_fits_telegram(self):
        biggest = 2**31 - 1
        row = dt.alert_row("en", biggest)
        longest = max(dt.CATEGORIES, key=len)
        data = [b.callback_data for b in row] + [
            f"dt:cc:{biggest}:{longest}",
            f"dt:cs:{biggest}:{biggest}",
            f"dt:cb:{biggest}",
            f"dt:nx:{biggest}",
        ]
        assert all(len(d.encode()) <= 64 for d in data)


class TestTheTaps:
    async def test_a_cause_is_picked_by_category_and_written_with_the_chat(self, farm, db_session):
        rid, cid = farm["record"], farm["cause"]
        chat = await _chat(db_session)

        start = _callback(f"dt:c:{rid}")
        await dt.cb_cause(start, chat)
        categories = _data(start.message.answer.await_args.kwargs["reply_markup"])
        assert f"dt:cc:{rid}:hotend" in categories
        assert f"dt:cc:{rid}:bed" not in categories  # no cause there to pick

        category = _callback(f"dt:cc:{rid}:hotend")
        await dt.cb_cause_category(category, chat)
        causes = _data(category.message.edit_text.await_args.kwargs["reply_markup"])
        assert f"dt:cs:{rid}:{cid}" in causes
        assert f"dt:cs:{rid}:{farm['archived']}" not in causes
        assert all(len(d.encode()) <= 64 for d in categories + causes)

        pick = _callback(f"dt:cs:{rid}:{cid}")
        await dt.cb_cause_set(pick, chat)

        record = await _record(db_session, rid)
        assert record.cause_id == cid
        assert record.handled_by_chat_id == chat.id
        assert record.handled_by_name == "Farm chat"
        assert "Heater cartridge" in pick.answer.await_args.args[0]

    async def test_an_archived_cause_is_refused(self, farm, db_session):
        pick = _callback(f"dt:cs:{farm['record']}:{farm['archived']}")
        await dt.cb_cause_set(pick, await _chat(db_session))

        assert _refused(pick)
        assert (await _record(db_session, farm["record"])).cause_id is None

    async def test_a_cause_the_printer_is_not_offered_is_neither_listed_nor_written(self, farm, db_session):
        """The web's rule (``services.downtime_causes``): a Swap Mode cause, for a printer without it."""
        swap = DowntimeCause(name="Swapper jammed", category="bed", sort_order=3, swap_mode_only=True)
        db_session.add(swap)
        await db_session.commit()
        rid = farm["record"]
        chat = await _chat(db_session)

        start = _callback(f"dt:c:{rid}")
        await dt.cb_cause(start, chat)
        assert f"dt:cc:{rid}:bed" not in _data(start.message.answer.await_args.kwargs["reply_markup"])

        pick = _callback(f"dt:cs:{rid}:{swap.id}")
        await dt.cb_cause_set(pick, chat)
        assert _refused(pick)
        assert (await _record(db_session, rid)).cause_id is None

        printer = await db_session.get(Printer, farm["printer"])
        printer.swap_mode_enabled = True
        await db_session.commit()
        offered = _callback(f"dt:c:{rid}")
        await dt.cb_cause(offered, chat)
        assert f"dt:cc:{rid}:bed" in _data(offered.message.answer.await_args.kwargs["reply_markup"])

    async def test_a_reply_becomes_the_description(self, farm, db_session):
        rid = farm["record"]
        chat = await _chat(db_session)
        state = _State()

        await dt.cb_note(_callback(f"dt:n:{rid}"), state, chat)
        assert state.state == dt.DowntimeNoteState.waiting_for_note

        reply = _message("  Belt slipped on Y  ")
        await dt.msg_note(reply, state, chat)

        assert (await _record(db_session, rid)).description == "Belt slipped on Y"
        assert state.state is None
        reply.answer.assert_awaited()

    async def test_a_close_tap_closes(self, farm, db_session):
        tap = _callback(f"dt:x:{farm['record']}")
        await dt.cb_close(tap, await _chat(db_session))

        record = await _record(db_session, farm["record"])
        assert record.ended_at is not None
        assert record.handled_by_name == "Farm chat"
        assert not _refused(tap)

    async def test_a_second_close_is_refused(self, farm, db_session):
        chat = await _chat(db_session)
        await dt.cb_close(_callback(f"dt:x:{farm['record']}"), chat)
        ended = (await _record(db_session, farm["record"])).ended_at

        again = _callback(f"dt:x:{farm['record']}")
        await dt.cb_close(again, chat)

        assert _refused(again)
        assert (await _record(db_session, farm["record"])).ended_at == ended


async def _revoke(db_session, farm):
    group = await db_session.get(Group, farm["group"])
    group.permissions = ["maintenance:read"]
    await db_session.commit()


async def _narrow(db_session, farm):
    chat = await db_session.scalar(select(TelegramChat).where(TelegramChat.chat_id == CHAT))
    chat.printer_ids = [farm["other"]]
    await db_session.commit()


async def _off(db_session, farm):
    await _switch(db_session, False)


async def _delete(db_session, farm):
    record = await db_session.get(DowntimeRecord, farm["record"])
    await downtime_records.delete_record(db_session, record)
    await db_session.commit()


REFUSALS = {"right revoked": _revoke, "outside the scope": _narrow, "module off": _off, "record deleted": _delete}


class TestARefusedTapWritesNothing:
    @pytest.mark.parametrize("refusal", list(REFUSALS))
    async def test_the_cause(self, farm, db_session, refusal):
        await REFUSALS[refusal](db_session, farm)
        tap = _callback(f"dt:cs:{farm['record']}:{farm['cause']}")

        await dt.cb_cause_set(tap, await _chat(db_session))

        assert _refused(tap)
        record = await _record(db_session, farm["record"])
        assert record is None or record.cause_id is None

    @pytest.mark.parametrize("refusal", list(REFUSALS))
    async def test_the_close(self, farm, db_session, refusal):
        await REFUSALS[refusal](db_session, farm)
        tap = _callback(f"dt:x:{farm['record']}")

        await dt.cb_close(tap, await _chat(db_session))

        assert _refused(tap)
        record = await _record(db_session, farm["record"])
        assert record is None or record.ended_at is None

    @pytest.mark.parametrize("refusal", list(REFUSALS))
    async def test_the_pickers_and_the_note_prompt(self, farm, db_session, refusal):
        await REFUSALS[refusal](db_session, farm)
        chat = await _chat(db_session)
        rid = farm["record"]
        state = _State()

        taps = [_callback(f"dt:c:{rid}"), _callback(f"dt:cc:{rid}:hotend"), _callback(f"dt:n:{rid}")]
        await dt.cb_cause(taps[0], chat)
        await dt.cb_cause_category(taps[1], chat)
        await dt.cb_note(taps[2], state, chat)

        assert all(_refused(tap) for tap in taps)
        assert state.state is None

    @pytest.mark.parametrize("refusal", list(REFUSALS))
    async def test_the_note_reply(self, farm, db_session, refusal):
        rid = farm["record"]
        state = _State()
        await dt.cb_note(_callback(f"dt:n:{rid}"), state, await _chat(db_session))
        await REFUSALS[refusal](db_session, farm)

        reply = _message("Belt slipped")
        await dt.msg_note(reply, state, await _chat(db_session))

        record = await _record(db_session, rid)
        assert record is None or record.description is None
        assert state.state is None
        reply.answer.assert_awaited()
