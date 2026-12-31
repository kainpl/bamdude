"""The bot against a real HTTP server that goes away and comes back.

``test_telegram_bot_restart.py`` fakes the network half of ``telegram_bot``; here aiogram itself runs –
its session, its long poll and its own retries – against a small stand-in for Telegram on 127.0.0.1.
"""

import asyncio
import json

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.types.bot_full_info import BotFullInfo
from aiohttp import web

TOKEN = "123:AAfake"
CHAT = {"id": 77, "type": "private", "first_name": "Olena"}
PERSON = {"id": 77, "is_bot": False, "first_name": "Olena"}


class _Telegram:
    """``getMe``, ``setMyCommands`` and ``getUpdates``; ``down()`` refuses connections like a dead router."""

    def __init__(self) -> None:
        self.port: int | None = None
        self.runner: web.AppRunner | None = None
        self.asked: list[str] = []
        self.answer_updates = (200, {"ok": True, "result": []})
        self.pending: list[dict] = []  # what nobody has confirmed yet; Telegram keeps it for a day
        self.said: list[str] = []
        self.refuse_get_me_after: int | None = None

    async def _handle(self, request: web.Request) -> web.Response:
        method = request.match_info["method"]
        self.asked.append(method)
        if method == "getMe":
            if self.refuse_get_me_after is not None and self.asked.count("getMe") > self.refuse_get_me_after:
                self.refuse_get_me_after = None
                return web.Response(status=502, text="<html>Bad Gateway</html>")
            # Every flag aiogram requires of the answer, whatever this version of it lists.
            result = {name: False for name, field in BotFullInfo.model_fields.items() if field.is_required()}
            result |= {"id": 123, "is_bot": True, "first_name": "BamDude", "username": "bamdude_test_bot"}
            return web.json_response({"ok": True, "result": result})
        if method == "getUpdates":
            asked = await request.post()
            confirmed = int(asked.get("offset") or 0)
            self.pending = [update for update in self.pending if update["update_id"] >= confirmed]
            if not self.pending and asked.get("timeout") != "0":
                await asyncio.sleep(0.02)  # a short long poll
            status, body = self.answer_updates
            if status == 200:
                body = {"ok": True, "result": self.pending[:100]}
            return web.Response(status=status, text=json.dumps(body), content_type="application/json")
        if method == "sendMessage":
            self.said.append((await request.post())["text"])
            return web.json_response({"ok": True, "result": {"message_id": 9, "date": 1_767_000_000, "chat": CHAT}})
        return web.json_response({"ok": True, "result": True})

    def press(self, update_id: int, data: str, date: int = 1_767_000_000) -> None:
        """Somebody presses a button; the bot gets it now or whenever it asks next."""
        message = {"message_id": 5, "date": date, "chat": CHAT, "text": "X1C"}
        query = {"id": str(update_id), "from": PERSON, "chat_instance": "1", "data": data, "message": message}
        self.pending.append({"update_id": update_id, "callback_query": query})

    def write(self, update_id: int, text: str) -> None:
        message = {"message_id": 6, "date": 1_767_000_000, "chat": CHAT, "from": PERSON, "text": text}
        self.pending.append({"update_id": update_id, "message": message})

    async def up(self) -> None:
        app = web.Application()
        app.router.add_route("*", "/bot{token}/{method}", self._handle)
        self.runner = web.AppRunner(app, shutdown_timeout=0.1)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", self.port or 0)
        await site.start()
        self.port = self.runner.addresses[0][1]

    async def down(self) -> None:
        if self.runner is not None:
            await self.runner.cleanup()
            self.runner = None


@pytest.fixture
async def telegram(monkeypatch):
    from backend.app.services import telegram_bot as tb

    server = _Telegram()
    await server.up()

    def make_bot(token, default=None):
        api = TelegramAPIServer.from_base(f"http://127.0.0.1:{server.port}")
        return Bot(token=token, default=default, session=AiohttpSession(api=api))

    async def providers():
        return [(1, TOKEN)]

    async def english():
        return "en"

    dispatchers = []

    def make_dispatcher():
        dispatchers.append(Dispatcher())
        return dispatchers[-1]

    monkeypatch.setattr(tb, "Bot", make_bot)
    monkeypatch.setattr(tb, "Dispatcher", make_dispatcher)
    monkeypatch.setattr(tb, "_lifecycle_lock", asyncio.Lock())
    monkeypatch.setattr(tb, "_RETRY_DELAYS", (0.05,))
    monkeypatch.setattr(tb, "_answered_at", {})
    monkeypatch.setattr(tb, "_missed", {})
    monkeypatch.setattr(tb, "current_bot_providers", providers)
    monkeypatch.setattr("backend.app.i18n.get_language", english)

    yield tb, server

    await tb.stop_telegram_bot()
    for dispatcher in dispatchers:
        tb._detach_sub_routers(dispatcher)
    await server.down()


async def _until(condition, timeout: float = 15.0) -> None:
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)


def _polls(server) -> int:
    return server.asked.count("getUpdates")


async def test_a_running_bot_takes_commands_again_after_the_network_comes_back(telegram):
    """aiogram asks on by itself; the status says so meanwhile, and the session is not rebuilt."""
    tb, server = telegram
    await tb.start_telegram_bot()
    await _until(lambda: _polls(server) >= 2)
    bot = tb.get_bot(1)
    assert tb.bot_status(1).state == "running"

    await server.down()
    await _until(lambda: tb.bot_status(1).state == "connecting")
    assert TOKEN not in tb.bot_status(1).error

    asked = _polls(server)
    await server.up()
    await _until(lambda: _polls(server) >= asked + 2)
    await _until(lambda: tb.bot_status(1).state == "running")
    assert tb.get_bot(1) is bot


async def test_a_bot_started_without_a_network_takes_commands_once_it_is_there(telegram):
    tb, server = telegram
    await server.down()
    await tb.start_telegram_bot()
    assert tb.get_bot(1) is None and tb.bot_status(1).state == "connecting"

    await server.up()
    await _until(lambda: _polls(server) >= 2)
    assert tb.bot_status(1).state == "running"


async def test_a_stopped_bot_asks_telegram_for_nothing_more(telegram):
    """Cancelled, aiogram's ``start_polling`` leaves its long polls behind: they reopened their
    connection a second later and took commands away from the session that came after them."""
    tb, server = telegram
    await tb.start_telegram_bot()
    await _until(lambda: _polls(server) >= 3)
    await tb.stop_telegram_bot()
    asked = len(server.asked)
    await asyncio.sleep(1.5)  # aiogram's own first pause after a failed poll is one second
    assert len(server.asked) == asked


async def test_a_session_that_failed_as_it_opened_is_built_again(telegram):
    """The start's ``getMe`` is answered, the one aiogram opens the session with is not."""
    tb, server = telegram
    server.refuse_get_me_after = 1
    await tb.start_telegram_bot()

    await _until(lambda: _polls(server) >= 2)
    assert server.asked.count("getMe") >= 3
    assert tb.bot_status(1).state == "running"


@pytest.mark.parametrize(
    ("status", "description", "state"),
    [
        (409, "Conflict: terminated by other getUpdates request", "conflict"),
        (401, "Unauthorized", "refused"),
    ],
)
async def test_what_telegram_answers_a_running_bot_is_its_status(telegram, status, description, state):
    tb, server = telegram
    await tb.start_telegram_bot()
    await _until(lambda: _polls(server) >= 1)

    server.answer_updates = (status, {"ok": False, "error_code": status, "description": description})
    await _until(lambda: tb.bot_status(1).state == state)
    assert description in tb.bot_status(1).error

    server.answer_updates = (200, {"ok": True, "result": []})
    await _until(lambda: tb.bot_status(1).state == "running")


# What piled up while the bot was away. Telegram hands all of it over at once, up to a day old.


@pytest.fixture
async def stops(telegram, db_session, test_engine, monkeypatch):
    """A chat that may control printers; the printers its «Stop» went to."""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from backend.app.models.group import Group
    from backend.app.models.notification import NotificationProvider
    from backend.app.models.telegram_chat import TelegramChat
    from backend.app.services.telegram_handlers import actions

    group = Group(name="Ops", permissions=["printers:control"])
    provider = NotificationProvider(id=1, name="Bot", provider_type="telegram", enabled=True, config="{}")
    db_session.add_all([group, provider])
    await db_session.flush()
    db_session.add(TelegramChat(chat_id=77, provider_id=1, is_active=True, group_id=group.id))
    await db_session.commit()

    async def nothing(*args, **kwargs):
        return True

    async def english():
        return "en"

    stopped: list[int] = []
    maker = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr("backend.app.core.database.async_session", maker)
    monkeypatch.setattr("backend.app.services.telegram_handlers.auth_middleware.get_language", english)
    monkeypatch.setattr(actions, "get_language", english)
    monkeypatch.setattr(actions, "ensure_fresh", nothing)
    monkeypatch.setattr("backend.app.services.telegram_handlers.printers.show_printer_detail", nothing)
    monkeypatch.setattr(
        "backend.app.services.print_control.stop_print_by_user", lambda printer_id: stopped.append(printer_id) or True
    )
    return stopped


async def _is_caught_up(server) -> None:
    """Everything that waited is confirmed, and one more poll has gone by."""
    await _until(lambda: not server.pending)
    asked = _polls(server)
    await _until(lambda: _polls(server) >= asked + 2)


async def test_a_stop_pressed_while_the_bot_was_away_stops_nothing(telegram, stops, monkeypatch):
    """An hour later the printer runs another print. The person is told once, and a new press works."""
    tb, server = telegram
    await tb.start_telegram_bot()
    await _until(lambda: _polls(server) >= 3)
    await server.down()
    await _until(lambda: tb.bot_status(1).state == "connecting")

    server.press(1, "action:stop:1")
    server.press(2, "action:stop:2")
    server.write(3, "/status")
    monkeypatch.setattr(tb, "_AWAY_AFTER", 0.0)
    await server.up()
    await _until(lambda: tb.bot_status(1).state == "running")
    monkeypatch.setattr(tb, "_AWAY_AFTER", 60)
    await _is_caught_up(server)
    await _until(lambda: server.said)
    assert stops == []
    assert len(server.said) == 1 and "not carried out" in server.said[0]

    server.press(4, "action:stop:1")
    await _until(lambda: stops == [1])
    assert len(server.said) == 1


async def test_what_was_pressed_before_the_server_started_is_not_carried_out(telegram, stops):
    """Nobody knows how long ago that was. What is pressed from the start on works at once."""
    tb, server = telegram
    # Date 0 is how Telegram gives a button under a message too old for the bot to read.
    server.press(1, "action:stop:1", date=0)
    await tb.start_telegram_bot()
    await _until(lambda: server.said)
    await _is_caught_up(server)
    assert stops == []

    server.press(2, "action:stop:2")
    await _until(lambda: stops == [2])


async def test_a_press_in_the_seconds_of_a_restart_is_carried_out(telegram, stops):
    """Saving a provider rebuilds the session; a break that short changes nothing for a person."""
    tb, server = telegram
    await tb.start_telegram_bot()
    await _until(lambda: _polls(server) >= 3)
    await tb.stop_telegram_bot()
    server.press(1, "action:stop:1")
    await tb.start_telegram_bot()
    await _until(lambda: stops == [1])
    assert server.said == []


async def test_a_pile_longer_than_one_answer_is_a_pile_to_its_end(telegram, stops):
    """Telegram hands over a hundred at a time."""
    tb, server = telegram
    for update_id in range(1, 251):
        server.press(update_id, "action:stop:1")
    await tb.start_telegram_bot()
    await _is_caught_up(server)
    server.press(251, "action:stop:3")
    await _until(lambda: stops)
    assert stops == [3]
    assert len(server.said) == 1


async def test_a_chat_registers_with_a_start_sent_before_the_bot_was_added(telegram, stops, db_session):
    """The usual order: the bot is made and greeted in Telegram, then its token is entered here."""
    from sqlalchemy import delete, select

    from backend.app.models.telegram_chat import TelegramChat

    await db_session.execute(delete(TelegramChat))
    await db_session.commit()
    tb, server = telegram
    server.write(1, "/start")
    await tb.start_telegram_bot()
    await _until(lambda: server.said)
    assert "registered" in server.said[0]
    assert (await db_session.execute(select(TelegramChat.chat_id))).scalars().all() == [77]
