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


class _Telegram:
    """``getMe``, ``setMyCommands`` and ``getUpdates``; ``down()`` refuses connections like a dead router."""

    def __init__(self) -> None:
        self.port: int | None = None
        self.runner: web.AppRunner | None = None
        self.asked: list[str] = []
        self.answer_updates = (200, {"ok": True, "result": []})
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
            await asyncio.sleep(0.02)  # a short long poll
            status, body = self.answer_updates
            return web.Response(status=status, text=json.dumps(body), content_type="application/json")
        return web.json_response({"ok": True, "result": True})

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

    async def no_record(*_args):
        return None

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
    monkeypatch.setattr(tb, "current_bot_providers", providers)
    monkeypatch.setattr(tb, "_record_provider_error", no_record)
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
