"""Regression tests for ``telegram_bot.start_telegram_bot`` / ``restart_telegram_bot``.

Reproduces the "old bot doesn't die, new one fails to start" failure mode
when a token change causes ``Bot.get_me()`` to raise. The module-level
handler routers (``start_router``, ``printers_router``, …) are singletons
imported into every ``Dispatcher`` instance; aiogram refuses to attach a
router whose ``_parent_router`` still points at an earlier dispatcher.

``stop_telegram_bot`` handles this on the happy path — it walks
``_dispatcher.sub_routers`` and clears ``_parent_router`` on each. But the
error branch of the original ``start_telegram_bot`` only nulled its bot and
``_dispatcher`` and returned. The routers it had just attached stayed bound
to the now-orphaned dispatcher, and the *next* start attempt exploded inside
``include_router`` with ``"Router is already attached to ..."``. Today the
start-failure branch and the dead-poller guard share ``stop``'s teardown
tail (grep ``_discard_bot_locked``).

These tests pin the contract: when start fails (invalid token / network
blip), the next start with a valid token must succeed. We mock the aiogram
``Bot`` so the test doesn't touch the real Telegram API.
"""

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiogram.exceptions import TelegramNetworkError, TelegramUnauthorizedError
from aiogram.methods import GetMe


def _refusal() -> TelegramUnauthorizedError:
    """Telegram answered, and does not know the token."""
    return TelegramUnauthorizedError(method=GetMe(), message="Unauthorized")


def _no_network() -> TelegramNetworkError:
    """Nobody answered: a server that came up before its router did."""
    return TelegramNetworkError(method=GetMe(), message="ClientConnectorDNSError: Cannot connect to host")


@pytest.mark.asyncio
async def test_start_failure_detaches_routers_so_next_start_succeeds(monkeypatch):
    """Token-change scenario: start fails, then succeeds on retry.

    Without the fix this raises ``"Router is already attached"`` from
    ``include_router`` during the second start.
    """
    import aiogram

    from backend.app.services import telegram_bot as tb

    # Token-fetch always returns a non-empty string so we hit the Bot/Dispatcher path.
    monkeypatch.setattr(tb, "current_bot_providers", AsyncMock(return_value=[(1, "123:AAfake")]))

    # Force the global state to a known starting point (clean test).
    tb._bots.clear()
    tb._bot_ids.clear()
    tb._dispatcher = None
    tb._polling_task = None

    # Capture the real handler router singletons so we can inspect their _parent_router.
    from backend.app.services.telegram_handlers.start import router as start_router

    # First start: get_me() raises → start_telegram_bot bails in the except branch.
    # Build a Bot mock that fails get_me on the first call (invalid token), then
    # succeeds on the second (the user fixed it and triggered another restart).
    bot_instances: list[MagicMock] = []

    def _bot_factory(*args, **kwargs):  # noqa: ARG001
        m = MagicMock(spec=aiogram.Bot)
        m.session = MagicMock()
        m.session.close = AsyncMock()
        # First instance fails get_me(); subsequent succeed.
        if not bot_instances:
            m.get_me = AsyncMock(side_effect=_refusal())
        else:
            me = MagicMock()
            me.username = "bamdude_test_bot"
            me.full_name = "BamDude Test"
            m.get_me = AsyncMock(return_value=me)
        m.set_my_commands = AsyncMock()
        bot_instances.append(m)
        return m

    # Patch the Bot constructor inside telegram_bot's import namespace.
    with patch.object(tb, "Bot", side_effect=_bot_factory):
        # Suppress real polling — return a no-op task so we don't actually hit
        # Telegram. ``*_args`` because ``_run_polling`` is handed the dispatcher
        # and the bots it should poll with (see the lifecycle tests below).
        async def _noop(*_args):
            return None

        with patch.object(tb, "_run_polling", _noop):
            # First start: simulates the user pasting a bad token.
            await tb.start_telegram_bot()

            # The registry and the dispatcher are cleared (the except branch ran).
            assert tb._bots == {}, "the registry should be empty after a start failure"
            assert tb._dispatcher is None, "Dispatcher global should be cleared after start failure"

            # THE BUG: the router singletons are still attached to the orphaned
            # dispatcher. Without the fix, _parent_router is non-None here.
            assert start_router._parent_router is None, (
                "start_router._parent_router must be None after a failed start – "
                "otherwise the next include_router() in start_telegram_bot crashes "
                'with "Router is already attached".'
            )

            # Second start: simulates the user correcting the token and re-saving.
            await tb.start_telegram_bot()

            # After the second start, polling task should be set and bot should be live.
            assert tb._bots, "Second start with valid token must succeed"
            assert tb._dispatcher is not None, "Dispatcher must be re-initialized on retry"

    # Cleanup so other tests don't see leaked state.
    if tb._dispatcher:
        for sub in list(tb._dispatcher.sub_routers):
            sub._parent_router = None  # noqa: SLF001
    tb._bots.clear()
    tb._bot_ids.clear()
    tb._dispatcher = None
    tb._polling_task = None


@pytest.mark.asyncio
async def test_restart_with_token_change_clean_path(monkeypatch):
    """Happy path: token change with valid → valid → second start succeeds."""
    import aiogram

    from backend.app.services import telegram_bot as tb

    monkeypatch.setattr(tb, "current_bot_providers", AsyncMock(return_value=[(1, "123:AAvalid")]))

    tb._bots.clear()
    tb._bot_ids.clear()
    tb._dispatcher = None
    tb._polling_task = None

    def _bot_factory(*args, **kwargs):  # noqa: ARG001
        m = MagicMock(spec=aiogram.Bot)
        m.session = MagicMock()
        m.session.close = AsyncMock()
        me = MagicMock()
        me.username = "bamdude_test_bot"
        me.full_name = "BamDude Test"
        m.get_me = AsyncMock(return_value=me)
        m.set_my_commands = AsyncMock()
        return m

    with patch.object(tb, "Bot", side_effect=_bot_factory):

        async def _noop(*_args):
            return None

        with patch.object(tb, "_run_polling", _noop):
            await tb.start_telegram_bot()
            first_bot = tb._bots[1]
            assert first_bot is not None

            await tb.restart_telegram_bot()
            second_bot = tb._bots[1]
            assert second_bot is not None
            assert second_bot is not first_bot, "restart should produce a fresh Bot instance"

    if tb._dispatcher:
        for sub in list(tb._dispatcher.sub_routers):
            sub._parent_router = None  # noqa: SLF001
    tb._bots.clear()
    tb._bot_ids.clear()
    tb._dispatcher = None
    tb._polling_task = None


# ---------------------------------------------------------------------------
# Lifecycle races (#50): one poller per process, under any interleaving.
#
# The module keeps a registry and rewrites it around network awaits,
# so two overlapping restarts could each create a polling task while only the
# last one stayed referenced. The orphan kept long-polling ``getUpdates`` —
# two pollers fighting over the same updates, and a shutdown with nothing to
# cancel. These tests pin the contract rather than the implementation: however
# start / stop / restart interleave, at most one poller is alive and the module
# is holding it.
# ---------------------------------------------------------------------------


class _TelegramHarness:
    """The network half of ``telegram_bot``, faked, plus a record of what it built.

    ``get_me`` is a real coroutine rather than an ``AsyncMock`` on purpose: an
    ``AsyncMock`` returns without ever yielding to the loop, so two concurrent
    starts would run one after the other and the race under test could not
    occur at all.
    """

    def __init__(self, tb):
        self.tb = tb
        self._real_dispatcher = tb.Dispatcher
        self.real_run_polling = tb._run_polling
        self.bots: list[MagicMock] = []
        self.dispatchers: list = []
        self.pollers: list[asyncio.Task] = []
        # The bots each polling session was handed, one list per session —
        # a session now holds every enabled provider's bot, not one.
        self.polled: list[tuple] = []
        # Tokens whose ``get_me`` raises: a bot that will not answer.
        self.bad_tokens: set[str] = set()
        # Tokens nobody answers for: no network yet, or Telegram is down.
        self.offline_tokens: set[str] = set()
        # Never set while a test body runs: the fake pollers stay alive so the
        # test can count them. Released in teardown.
        self.release = asyncio.Event()
        # When set to an Event, ``get_me`` parks on it — the "start is halfway
        # through the network round trip" moment.
        self.get_me_gate: asyncio.Event | None = None

    def make_bot(self, *args, **kwargs):
        import aiogram

        token = kwargs.get("token", "")
        bot = MagicMock(spec=aiogram.Bot)
        bot.session = MagicMock()
        bot.session.close = AsyncMock()
        bot.set_my_commands = AsyncMock()
        bot.send_message = AsyncMock()
        bot.token = token
        me = MagicMock()
        # Distinct per bot, the way Telegram's own account ids are: the module
        # maps them back to provider ids so an update can name its bot.
        me.id = 1000 + len(self.bots)
        me.username = f"bamdude_test_bot_{me.id}"
        me.full_name = "BamDude Test"

        async def _get_me(request_timeout=None):  # noqa: ARG001
            if self.get_me_gate is not None:
                await self.get_me_gate.wait()
            else:
                await asyncio.sleep(0)
            if token in self.bad_tokens:
                raise _refusal()
            if token in self.offline_tokens:
                raise _no_network()
            return me

        bot.get_me = _get_me
        bot.me_id = me.id
        self.bots.append(bot)
        return bot

    def make_dispatcher(self, *args, **kwargs):
        dispatcher = self._real_dispatcher(*args, **kwargs)
        self.dispatchers.append(dispatcher)
        return dispatcher

    async def run_polling(self, *args):
        """Stand-in for ``_run_polling`` that lives until it is cancelled.

        Takes ``*args`` so the very same test runs against every shape of the
        call site this module has had — which is what lets a test show RED
        before a change and GREEN after. The bots of each session are recorded
        so a test can assert the session holds all of them.
        """
        self.pollers.append(asyncio.current_task())
        self.polled.append(tuple(args[1]) if len(args) > 1 else ())
        await self.release.wait()

    @property
    def alive_pollers(self) -> list[asyncio.Task]:
        return [task for task in self.pollers if not task.done()]


@pytest.fixture
async def tg(monkeypatch):
    """``telegram_bot`` with its network faked and its globals reset.

    Teardown detaches the router singletons from every ``Dispatcher`` the test
    built: these tests leave the module mid-flight on purpose, and a router
    still pointing at an abandoned dispatcher makes the *next* test explode
    inside ``include_router``.
    """
    from backend.app.services import telegram_bot as tb

    harness = _TelegramHarness(tb)

    # A fresh lock per test. ``asyncio.Lock`` binds itself to the loop of the
    # first caller that has to *wait* on it, and pytest-asyncio gives every
    # test its own loop — so the module's own lock, contended once, would raise
    # "bound to a different event loop" in the next test. The app has exactly
    # one loop, which is why the module can keep one lock for its lifetime.
    monkeypatch.setattr(tb, "_lifecycle_lock", asyncio.Lock())
    monkeypatch.setattr(tb, "current_bot_providers", AsyncMock(return_value=[(1, "123:AAfake")]))
    monkeypatch.setattr(tb, "Bot", harness.make_bot)
    monkeypatch.setattr(tb, "Dispatcher", harness.make_dispatcher)
    monkeypatch.setattr(tb, "_run_polling", harness.run_polling)

    monkeypatch.setattr(tb, "_RETRY_DELAYS", (0.01,))

    tb._bots.clear()
    tb._bot_ids.clear()
    tb._statuses.clear()
    tb._unreached.clear()
    tb._dispatcher = None
    tb._polling_task = None
    tb._retry_task = None

    yield harness

    harness.release.set()
    if harness.get_me_gate is not None:
        harness.get_me_gate.set()
    await tb._cancel_retry()
    # Cancel in rounds: one of these fakes ignores its first cancel on purpose,
    # so a single ``gather`` would wait on it for as long as it chooses to sleep.
    for _ in range(3):
        pending = [task for task in harness.pollers if not task.done()]
        if not pending:
            break
        for task in pending:
            task.cancel()
        await asyncio.wait(pending, timeout=1)
    for dispatcher in harness.dispatchers:
        tb._detach_sub_routers(dispatcher)
    tb._bots.clear()
    tb._bot_ids.clear()
    tb._statuses.clear()
    tb._unreached.clear()
    tb._dispatcher = None
    tb._polling_task = None


async def _settle() -> None:
    """Give every task that was created a chance to reach its first line."""
    for _ in range(5):
        await asyncio.sleep(0)


async def test_concurrent_restarts_leave_exactly_one_poller(tg):
    """Three restarts at once: one poller survives and the module holds it."""
    tb = tg.tb

    await asyncio.gather(
        tb.restart_telegram_bot(),
        tb.restart_telegram_bot(),
        tb.restart_telegram_bot(),
    )
    await _settle()

    alive = tg.alive_pollers
    assert len(alive) == 1, (
        f"{len(alive)} pollers still running after three concurrent restarts – "
        "each orphan keeps long-polling getUpdates and nothing can cancel it"
    )
    assert tb._polling_task is alive[0], "the module must reference the poller that is actually running"
    assert tb._bots
    assert tb._dispatcher is not None
    for task in tg.pollers:
        assert task.done() or task is tb._polling_task, "a poller that nothing references is an orphan"

    # One poller alive is also what a restart that released the lock between
    # its two halves produces — it just gets there by letting one restart's
    # start be swallowed as "already polling" by another's. Counting the bots
    # tells the two shapes apart: three restarts that each hold the lock end
    # to end build three bots (this is the measured number), the lock-releasing
    # shape builds two.
    assert len(tg.bots) == 3, (
        f"three restarts built {len(tg.bots)} bots - each restart must hold the lock across BOTH "
        "halves, or a start slipping in between somebody else's stop and start does one of them "
        "for them"
    )
    assert tb._bots.get(1) is tg.bots[-1], "the module must hold the bot the last restart built"


async def test_concurrent_starts_build_one_bot_and_one_poller(tg):
    """Two starts at once: the second is a no-op, not a second bot."""
    tb = tg.tb

    await asyncio.gather(tb.start_telegram_bot(), tb.start_telegram_bot())
    await _settle()

    assert len(tg.bots) == 1, f"two concurrent starts built {len(tg.bots)} Bot instances – start must be idempotent"
    alive = tg.alive_pollers
    assert len(alive) == 1, f"expected one live poller, found {len(alive)}"
    assert tb._polling_task is alive[0]


async def test_a_poller_that_died_on_its_own_is_cleared_before_the_next_start(tg):
    """A dead poller leaves a dispatcher behind, and the routers are still bolted to it.

    ``_run_polling`` swallows its own exceptions, so a network failure ends the
    task quietly and the module keeps holding the dispatcher it polled with.
    The handler routers are module-level singletons attached to that
    dispatcher; a start that builds a second one without clearing the first
    raises ``"Router is already attached"`` inside ``include_router``.
    """
    tb = tg.tb

    async def _dies_immediately(*_args):
        raise RuntimeError("polling died: connection reset")

    with patch.object(tb, "_run_polling", _dies_immediately):
        await tb.start_telegram_bot()
        await _settle()

    dead_task = tb._polling_task
    dead_dispatcher = tb._dispatcher
    assert dead_task is not None and dead_task.done(), "the first poller must have ended on its own"
    assert dead_task.exception() is not None, "this test is about a poller that died, not one that stopped"
    assert dead_dispatcher is not None and dead_dispatcher.sub_routers, (
        "the dead poller's dispatcher must still be holding the router singletons"
    )
    attached = len(dead_dispatcher.sub_routers)

    await tb.start_telegram_bot()
    await _settle()

    assert not dead_dispatcher.sub_routers, "the routers must be detached from the dispatcher that died"
    assert tb._dispatcher is not None and tb._dispatcher is not dead_dispatcher
    assert len(tb._dispatcher.sub_routers) == attached, "the new dispatcher must hold each handler router exactly once"
    alive = tg.alive_pollers
    assert len(alive) == 1, f"expected exactly one live poller after the restart, found {len(alive)}"
    assert tb._polling_task is alive[0]
    assert tb._bots.get(1) is tg.bots[-1]


async def test_stop_racing_a_start_leaves_no_orphan(tg):
    """A stop arriving while a start is inside ``get_me()``.

    Either side may win — zero pollers (stop won) or one (start won) — but the
    state has to be coherent: a live poller means a live bot, and no poller is
    left running behind the module's back.
    """
    tb = tg.tb
    tg.get_me_gate = asyncio.Event()

    start = asyncio.create_task(tb.start_telegram_bot())
    await _settle()  # parks inside get_me()

    stop = asyncio.create_task(tb.stop_telegram_bot())
    await _settle()

    tg.get_me_gate.set()
    await asyncio.gather(start, stop)
    await _settle()

    alive = tg.alive_pollers
    assert len(alive) <= 1, f"{len(alive)} pollers alive after a stop raced a start"
    if alive:
        assert tb._polling_task is alive[0]
        assert tb._bots, "a poller is running for a bot the module has already dropped"
        assert tb._dispatcher is not None
    else:
        assert tb._polling_task is None
        assert tb._bots == {}
    for task in tg.pollers:
        assert task.done() or task is tb._polling_task


def _stubborn_poller(tg, started: asyncio.Event):
    """A poller that ignores the first cancel for far longer than any shutdown.

    Stands in for a ``getUpdates`` long poll that does not come back. The
    second cancel — the one the timeout delivers — does end it, so nothing is
    left running after the test.
    """

    async def _run(*_args):
        tg.pollers.append(asyncio.current_task())
        started.set()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            await asyncio.sleep(3600)

    return _run


async def test_stop_can_be_bounded_when_the_poller_ignores_cancellation(tg):
    """``stop`` must stay interruptible, or putting a clock on it changes nothing."""
    tb = tg.tb
    started = asyncio.Event()

    with patch.object(tb, "_run_polling", _stubborn_poller(tg, started)):
        await tb.start_telegram_bot()
        await started.wait()

        with pytest.raises(TimeoutError):
            await asyncio.wait_for(tb.stop_telegram_bot(), 0.5)


async def test_bounded_stop_logs_instead_of_hanging(tg, caplog):
    """The shutdown path gives up out loud rather than spending the grace period."""
    tb = tg.tb
    started = asyncio.Event()

    with patch.object(tb, "_run_polling", _stubborn_poller(tg, started)):
        await tb.start_telegram_bot()
        await started.wait()

        with caplog.at_level(logging.WARNING, logger="backend.app.services.telegram_bot"):
            await tb.stop_telegram_bot_bounded(timeout=0.5)

    assert any("did not stop" in record.getMessage() for record in caplog.records), (
        f"the abandoned stop must be logged, got: {caplog.text!r}"
    )


# ---------------------------------------------------------------------------
# Several bots in one session.
#
# A telegram provider row IS a bot (its token), and Telegram serves one
# getUpdates consumer per token — different tokens are independent. So the
# process runs ONE polling session holding a bot per enabled provider, and a
# token that will not answer costs its own provider a bot and nothing else.
# ---------------------------------------------------------------------------


def _providers(*rows):
    """The reader's answer: ``(provider id, token)``, oldest provider first."""
    return AsyncMock(return_value=list(rows))


async def test_every_enabled_provider_gets_its_own_bot_in_one_session(tg, monkeypatch):
    tb = tg.tb
    monkeypatch.setattr(tb, "current_bot_providers", _providers((1, "111:A"), (2, "222:B"), (3, "333:C")))

    await tb.start_telegram_bot()
    await _settle()

    assert len(tg.alive_pollers) == 1, "one session, not one per bot"
    assert len(tg.bots) == 3
    assert list(tb._bots) == [1, 2, 3], "keyed by provider, oldest first"
    assert tg.polled[-1] == tuple(tg.bots), "the session was handed every bot"
    # An update names its bot by the Telegram account id; the module maps it back.
    assert {bot.me_id: tb.provider_id_for_bot(bot.me_id) for bot in tg.bots} == {
        tg.bots[0].me_id: 1,
        tg.bots[1].me_id: 2,
        tg.bots[2].me_id: 3,
    }
    assert tb.running_bot_provider_ids() == [1, 2, 3]


async def test_a_token_that_will_not_answer_takes_only_its_own_provider_out(tg, monkeypatch):
    """A stale token pasted into one provider must not cost the farm its working bot."""
    tb = tg.tb
    monkeypatch.setattr(tb, "current_bot_providers", _providers((1, "111:A"), (2, "222:BAD"), (3, "333:C")))
    recorded = AsyncMock()
    monkeypatch.setattr(tb, "_record_provider_error", recorded)
    tg.bad_tokens.add("222:BAD")

    await tb.start_telegram_bot()
    await _settle()

    assert list(tb._bots) == [1, 3]
    assert len(tg.alive_pollers) == 1
    assert tg.polled[-1] == (tg.bots[0], tg.bots[2])
    assert recorded.await_args.args[0] == 2, "the failure is written where the operator sees it"
    tg.bots[1].session.close.assert_awaited(), "the bot that never started does not keep a session"


async def test_two_providers_behind_one_token_start_one_bot(tg, monkeypatch):
    """The backstop: one token is one bot, and polling it twice is a 409 from Telegram."""
    tb = tg.tb
    monkeypatch.setattr(tb, "current_bot_providers", _providers((1, "111:SAME"), (2, "111:SAME"), (3, "333:C")))
    recorded = AsyncMock()
    monkeypatch.setattr(tb, "_record_provider_error", recorded)

    await tb.start_telegram_bot()
    await _settle()

    assert list(tb._bots) == [1, 3], "the older row polls the shared token"
    assert recorded.await_args.args[0] == 2
    assert "already polled" in recorded.await_args.args[1]


async def test_no_bot_at_all_starts_no_session(tg, monkeypatch):
    tb = tg.tb
    monkeypatch.setattr(tb, "current_bot_providers", _providers((1, "111:BAD"), (2, "222:BAD2")))
    monkeypatch.setattr(tb, "_record_provider_error", AsyncMock())
    tg.bad_tokens.update({"111:BAD", "222:BAD2"})

    await tb.start_telegram_bot()
    await _settle()

    assert tb._bots == {} and tb._bot_ids == {}
    assert tg.alive_pollers == []
    assert tb._dispatcher is None, "the routers are detached, so the next start can attach them"


async def test_a_send_goes_through_the_bot_of_the_provider_it_names(tg, monkeypatch):
    tb = tg.tb
    monkeypatch.setattr(tb, "current_bot_providers", _providers((1, "111:A"), (2, "222:B")))

    await tb.start_telegram_bot()
    await _settle()

    assert await tb.send_message(2, 4242, "hi") is True
    tg.bots[1].send_message.assert_awaited_once()
    tg.bots[0].send_message.assert_not_awaited()
    assert await tb.send_message(99, 4242, "hi") is False, "a provider with no live bot cannot send"


async def test_stopping_closes_every_bot_of_the_session(tg, monkeypatch):
    tb = tg.tb
    monkeypatch.setattr(tb, "current_bot_providers", _providers((1, "111:A"), (2, "222:B")))

    await tb.start_telegram_bot()
    await _settle()
    await tb.stop_telegram_bot()

    for bot in tg.bots:
        bot.session.close.assert_awaited()
    assert tb._bots == {} and tb._bot_ids == {}


# ---------------------------------------------------------------------------
# A bot nobody answered for is tried again, and so is a session that died.
#
# ``get_me()`` was asked once, at start. A server that came up before its
# router did got no answer, started no bot and never asked again: notifications
# went on by the direct route, so nothing looked broken, while every button
# pressed in the bot was left without an answer until BamDude was restarted.
# ---------------------------------------------------------------------------


async def _until(condition, timeout: float = 3.0) -> None:
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.005)


async def test_a_bot_nobody_answered_for_at_start_runs_once_telegram_answers(tg):
    tb = tg.tb
    tg.offline_tokens.add("123:AAfake")

    await tb.start_telegram_bot()
    assert tb.get_bot(1) is None
    assert tb.bot_status(1).state == "connecting"
    assert "Cannot connect" in tb.bot_status(1).error

    built = len(tg.bots)
    await _until(lambda: len(tg.bots) >= built + 3)  # asked again and again, still nobody there
    assert tb.get_bot(1) is None and tg.alive_pollers == []
    for bot in tg.bots[:built]:
        bot.session.close.assert_awaited()

    tg.offline_tokens.clear()
    await _until(lambda: tg.alive_pollers)
    assert len(tg.alive_pollers) == 1
    assert tb.get_bot(1) is not None
    assert tb.bot_status(1) == tb.BotStatus("running")
    await _until(lambda: tb._retry_task.done())  # nothing left to try


async def test_a_refused_token_is_not_tried_again(tg, monkeypatch):
    tb = tg.tb
    recorded = AsyncMock()
    monkeypatch.setattr(tb, "_record_provider_error", recorded)
    tg.bad_tokens.add("123:AAfake")

    await tb.start_telegram_bot()

    assert tb._retry_task is None
    assert tb.bot_status(1).state == "refused"
    recorded.assert_awaited_once()


async def test_a_token_found_refused_while_trying_again_ends_the_tries(tg, monkeypatch):
    tb = tg.tb
    recorded = AsyncMock()
    monkeypatch.setattr(tb, "_record_provider_error", recorded)
    tg.offline_tokens.add("123:AAfake")
    await tb.start_telegram_bot()

    tg.bad_tokens.add("123:AAfake")  # the network is back, and Telegram does not know the token
    await _until(lambda: tb._retry_task.done())

    assert tb.bot_status(1).state == "refused"
    assert "Unauthorized" in recorded.await_args.args[1], "the refusal is written where the operator sees it"
    assert tb.get_bot(1) is None


async def test_the_bots_that_run_are_left_alone_while_another_is_tried_again(tg, monkeypatch):
    tb = tg.tb
    monkeypatch.setattr(tb, "current_bot_providers", _providers((1, "111:A"), (2, "222:B")))
    tg.offline_tokens.add("222:B")

    await tb.start_telegram_bot()
    await _settle()
    first_bot, built = tb.get_bot(1), len(tg.bots)
    await _until(lambda: len(tg.bots) >= built + 3)
    assert tb.get_bot(1) is first_bot and len(tg.pollers) == 1, "the healthy session was not rebuilt for a try"
    assert (tb.bot_status(1).state, tb.bot_status(2).state) == ("running", "connecting")

    tg.offline_tokens.clear()
    await _until(lambda: tb.get_bot(2) is not None and tg.alive_pollers and len(tg.polled[-1]) == 2)
    assert len(tg.alive_pollers) == 1, "one session holds both"


async def test_a_malformed_token_takes_only_its_own_provider_out(tg, monkeypatch):
    """aiogram refuses such a token in the ``Bot`` constructor, before any request."""
    from aiogram.utils.token import TokenValidationError

    tb = tg.tb
    monkeypatch.setattr(tb, "current_bot_providers", _providers((1, "no-colon"), (2, "222:B")))
    monkeypatch.setattr(tb, "_record_provider_error", AsyncMock())

    def make_bot(*args, **kwargs):
        if ":" not in kwargs["token"]:
            raise TokenValidationError("Token is invalid!")
        return tg.make_bot(*args, **kwargs)

    monkeypatch.setattr(tb, "Bot", make_bot)

    await tb.start_telegram_bot()
    await _settle()

    assert list(tb._bots) == [2] and len(tg.alive_pollers) == 1
    assert tb.bot_status(1).state == "refused"


async def test_a_session_that_died_on_its_own_is_built_again(tg, monkeypatch):
    """aiogram asks ``getMe`` once more as a session opens: a failure there ends every bot of it."""
    tb = tg.tb
    monkeypatch.setattr(tb, "_run_polling", tg.real_run_polling)
    sessions = []

    async def start_polling(self, *bots, **kwargs):  # noqa: ARG001
        sessions.append(bots)
        if len(sessions) == 1:
            raise _no_network()
        await tg.release.wait()

    monkeypatch.setattr(tg._real_dispatcher, "start_polling", start_polling)

    await tb.start_telegram_bot()
    first = tb.get_bot(1)
    await _until(lambda: tb.bot_status(1).state == "connecting")
    await _until(lambda: len(sessions) == 2)

    assert tb.get_bot(1) is not first
    assert tb.bot_status(1).state == "running"
    assert not tb._polling_task.done()
    await tb.stop_telegram_bot()


async def test_a_stop_ends_the_tries(tg):
    tb = tg.tb
    tg.offline_tokens.add("123:AAfake")
    await tb.start_telegram_bot()

    await tb.stop_telegram_bot()
    built = len(tg.bots)
    tg.offline_tokens.clear()
    await asyncio.sleep(0.1)

    assert len(tg.bots) == built and tb.get_bot(1) is None
    assert tb._retry_task is None and tb.bot_status(1) is None


async def test_a_stop_does_not_wait_for_a_try_in_flight(tg):
    """The try holds the lock and waits on Telegram: shutdown must not spend its budget on that."""
    tb = tg.tb
    tg.offline_tokens.add("123:AAfake")
    await tb.start_telegram_bot()
    tg.offline_tokens.clear()
    # The probe is answered; the start it leads to parks inside ``get_me`` with the lock held.
    real_stop = tb._stop_locked

    async def park_after_stop():
        await real_stop()
        tg.get_me_gate = asyncio.Event()

    with patch.object(tb, "_stop_locked", park_after_stop):
        await _until(lambda: tg.get_me_gate is not None and tb._lifecycle_lock.locked())
    await _settle()

    await asyncio.wait_for(tb.stop_telegram_bot(), timeout=1)

    assert tb.get_bot(1) is None and tb._dispatcher is None and tg.alive_pollers == []
    tg.bots[-1].session.close.assert_awaited(), "the bot being asked about does not keep a session"


async def test_a_try_that_failed_on_our_side_is_not_the_last_one(tg, monkeypatch):
    """The rebuild lets the old session go before it reads the providers: a database busy just then."""
    tb = tg.tb
    tg.offline_tokens.add("123:AAfake")
    await tb.start_telegram_bot()

    answers = [RuntimeError("database is locked"), [(1, "123:AAfake")]]
    monkeypatch.setattr(tb, "current_bot_providers", AsyncMock(side_effect=answers))
    tg.offline_tokens.clear()

    await _until(lambda: tg.alive_pollers)
    assert tb.get_bot(1) is not None and tb.bot_status(1).state == "running"
