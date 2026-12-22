"""The bot's add-printer dialog asks whether the printer takes AutoQueue jobs, as the web form does."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from sqlalchemy import select

from backend.app.models.printer_queue import PrinterQueue
from backend.app.services.printer_manager import printer_manager
from backend.app.services.telegram_handlers import printer_add_scene as scene, printers

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


def _marks(keyboard):
    return {button.callback_data: button.text[0] for row in keyboard.inline_keyboard for button in row}


@pytest.mark.parametrize(("taps", "mark", "stored"), [(0, "\u2705", True), (1, "\u2b1c", False), (2, "\u2705", True)])
async def test_the_answer_is_on_the_queue_before_the_printer_connects(db_session, monkeypatch, taps, mark, stored):
    seen = []

    async def connect(printer):
        seen.append(
            await db_session.scalar(
                select(PrinterQueue.auto_distribute_eligible).where(PrinterQueue.printer_id == printer.id)
            )
        )
        return True

    monkeypatch.setattr(printer_manager, "connect_printer", connect)
    monkeypatch.setattr(printers, "show_printer_list", AsyncMock())
    state = FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=1, user_id=1))
    await state.update_data(name="New", ip_address="192.0.2.9", serial_number="00M09A333333333", model="X1C")
    message = SimpleNamespace(
        text="12345678",
        message_id=7,
        answer=AsyncMock(return_value=SimpleNamespace(message_id=7)),
        edit_reply_markup=AsyncMock(),
    )
    callback = SimpleNamespace(message=message, answer=AsyncMock())

    await scene.msg_access_code(message, state)
    keyboard = message.answer.await_args.kwargs["reply_markup"]
    for _ in range(taps):
        await scene.cb_toggle_auto_queue(callback, state)
        keyboard = message.edit_reply_markup.await_args.kwargs["reply_markup"]
    assert _marks(keyboard)["printer_add:auto_queue"] == mark

    await scene.cb_confirm(callback, state)

    assert seen == [stored]


async def test_an_abandoned_dialog_s_buttons_change_and_add_nothing(monkeypatch):
    shown = AsyncMock()
    monkeypatch.setattr(printers, "show_printer_list", shown)
    state = FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=1, user_id=1))
    asked = {"name": "New", "confirm_message_id": 8, "takes_auto_queue": False}
    await state.set_state(scene.AddPrinterState.confirming)
    await state.update_data(**asked)
    old = SimpleNamespace(message_id=7, edit_reply_markup=AsyncMock())
    callback = SimpleNamespace(message=old, answer=AsyncMock())

    await scene.cb_toggle_auto_queue(callback, state)
    await scene.cb_confirm(callback, state)

    assert await state.get_data() == asked
    assert await state.get_state() == scene.AddPrinterState.confirming.state
    old.edit_reply_markup.assert_not_awaited()
    shown.assert_not_awaited()
