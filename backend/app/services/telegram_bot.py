"""Telegram bot service using aiogram 3.x.

Manages bot lifecycle, polling, and provides send methods for notifications.
A telegram notification provider IS a bot (its token), and the process runs
one polling session holding a bot for EVERY enabled provider — see
``current_bot_providers`` and the registry comment below.
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Literal

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramConflictError, TelegramNotFound, TelegramUnauthorizedError
from aiogram.methods import GetUpdates
from aiogram.utils.token import TokenValidationError

logger = logging.getLogger(__name__)

# The registry: one polling session, one bot per enabled telegram provider.
#
# A telegram provider row IS a bot (its token), and Telegram serves one
# ``getUpdates`` consumer per token — different tokens are independent, so the
# number of bots a process can run is the number of providers, not one.
# aiogram polls them the way it was built to: ONE ``Dispatcher`` handed every
# bot (``start_polling(*bots)`` runs a task per bot), one router tree, and the
# handler receives the bot the update arrived on (``message.bot``), so replies
# go back through it without anybody looking a bot up. The FSM keys its state
# by ``bot_id`` already.
#
# Not a dispatcher per bot: the handler modules export module-level ``Router``
# singletons and aiogram refuses to attach one to two dispatchers, so that
# shape would mean turning every handler module into a router factory — for
# the single gain of restarting one bot without touching the others. Not our
# own ``getUpdates`` loop either: that is offset, backoff, allowed_updates and
# the startup/shutdown hooks re-implemented. The price of the shared session —
# any provider save reconnects every bot — is close to nil: Telegram re-serves
# updates nobody confirmed, so a command from the second the restart takes
# arrives after it (see ``_AWAY_AFTER``), and a provider save is an operator's
# action, not a flow.
_bots: dict[int, Bot] = {}  # provider id -> its bot, oldest provider first
_bot_ids: dict[int, int] = {}  # Telegram bot account id (from get_me) -> provider id
_dispatcher: Dispatcher | None = None
_polling_task: asyncio.Task | None = None

# One lock over the whole lifecycle, because the registry above is FOUR
# references and every operation rewrites all of them around network awaits —
# the token read, ``get_me()``, ``set_my_commands()``. Two of those operations
# overlapping is not hypothetical: saving a notification provider restarts the
# bot, and the UI saves from more than one place, so ``restart_telegram_bot``
# could be entered again while the first one was still between "I built a Bot"
# and "I stored the polling task". The second start then overwrote
# ``_polling_task`` while the first poller was still running: nothing referenced
# the old task any more, so shutdown had nothing to cancel, and the orphan sat
# inside a ``getUpdates`` long poll — two pollers competing for the same
# updates (Telegram refuses one of them with 409 Conflict, and which poller a
# button press reaches is a coin toss) and a container that would not come
# down. #50.
#
# So: start / stop / restart are serialised end to end, network awaits
# included, and ``restart`` holds the lock across both halves. The three public
# functions are thin wrappers; ``_start_locked`` / ``_stop_locked`` below do
# the work and assume the lock is held.
_lifecycle_lock = asyncio.Lock()


@dataclass(frozen=True)
class BotStatus:
    """Whether a provider's bot takes commands, and what stands in its way.

    ``connecting`` — nobody answers for Telegram; it is asked again until somebody does.
    ``refused`` — Telegram answered and does not take the token; only a person can change that.
    ``conflict`` — the token is polled elsewhere, and that poller gets the commands.
    """

    state: Literal["running", "connecting", "refused", "conflict"]
    error: str | None = None


# Notifications go out without a running bot too (the direct HTTP route), so a bot that takes no
# commands looks healthy from everywhere else: this is what the provider's card reads, and the minute
# review of the channels (``channel_failures.review``). Nothing of it goes into the provider's row.
_statuses: dict[int, BotStatus] = {}  # provider id -> its bot's status
_unreached: dict[int, str] = {}  # provider id -> the token of a bot nobody has answered for yet

# The one task that tries again: a bot nobody answered for at start (a server up before its router),
# and a session that ended by itself. It exists only while there is something to try. A bot that RUNS
# and loses the network needs none of this: aiogram asks ``getUpdates`` on until it is answered.
_retry_task: asyncio.Task | None = None
_RETRY_DELAYS = (5, 10, 20, 40, 60)  # seconds; the last one repeats
_GET_ME_TIMEOUT = 15  # seconds; a start waits for this, and a missed answer is asked for again


@dataclass
class Missed:
    """The updates that waited for a bot while it was away; none of them is carried out."""

    update_ids: set[int] = field(default_factory=set)
    told: set[int] = field(default_factory=set)  # the chats that have been told
    complete: bool = False


# Telegram keeps what is sent to a bot for a day and hands all of it over once the bot asks again.
# A «Stop» pressed an hour ago would stop the print that runs now, so after a break this long nothing
# of it is carried out and the chat is told once (``TelegramAuthMiddleware``). Measured here, by the
# answers to the long poll, and never by a message's date: a button's press has none, and a small
# computer's clock can be hours off until it has a network. Both survive a rebuilt session.
_AWAY_AFTER = 60  # seconds without an answer, which otherwise comes every ten or so
_FULL_ANSWER = 100  # updates Telegram hands over at a time; a full answer may have more behind it
_answered_at: dict[int, float] = {}  # Telegram bot account id -> when its poll was last answered
_missed: dict[int, Missed] = {}  # Telegram bot account id -> what waited during its last break


def _is_behind(bot_id: int) -> bool:
    """Whether what Telegram holds for the bot now has waited, for all we know, too long."""
    missed = _missed.get(bot_id)
    if missed is not None and not missed.complete:
        return True
    answered_at = _answered_at.get(bot_id)
    # Never answered since BamDude started: nobody can say how long it was down.
    return answered_at is None or time.monotonic() - answered_at >= _AWAY_AFTER


def _note_missed(bot_id: int, updates: list) -> None:
    missed = _missed.get(bot_id)
    if missed is None or missed.complete:
        if not updates:
            return  # nothing waited, and the last pile may still be on its way through the handlers
        missed = _missed[bot_id] = Missed()
    missed.update_ids.update(update.update_id for update in updates)
    missed.complete = len(updates) < _FULL_ANSWER
    if missed.complete:
        logger.info("%d Telegram update(s) had waited for the bot and are not carried out", len(missed.update_ids))


def missed_while_away(bot_id: int, update_id: int) -> Missed | None:
    """The pile an update belongs to, or ``None`` for one that came while the bot was there."""
    missed = _missed.get(bot_id)
    return missed if missed is not None and update_id in missed.update_ids else None


def _status_of(error: Exception) -> BotStatus:
    """What an answer of Telegram, or the lack of one, says about the bot."""
    # The first line: an answer that is no JSON (a proxy's page) is quoted whole below it.
    text = (str(error).strip().splitlines() or [type(error).__name__])[0][:300]
    # 404 is how Telegram answers a token of the wrong shape.
    if isinstance(error, (TelegramUnauthorizedError, TelegramNotFound, TokenValidationError)):
        return BotStatus("refused", text)
    if isinstance(error, TelegramConflictError):
        return BotStatus("conflict", text)
    return BotStatus("connecting", text)


def _observe_updates(provider_id: int):
    """A request middleware: the long poll's own outcome is the running bot's status.

    After a break the first question is asked without waiting: what is answered at once was sent
    before it, and what comes later is somebody pressing a button now.
    """

    async def observe(make_request, bot, method):
        if not isinstance(method, GetUpdates):
            return await make_request(bot, method)
        behind = _is_behind(bot.id)
        if behind:
            method = method.model_copy(update={"timeout": 0})  # aiogram asks with the one object throughout
        try:
            response = await make_request(bot, method)
        except Exception as e:
            if _bots.get(provider_id) is bot:
                _statuses[provider_id] = _status_of(e)
            raise
        if behind:
            _note_missed(bot.id, response)
        _answered_at[bot.id] = time.monotonic()
        if _bots.get(provider_id) is bot:
            _statuses[provider_id] = BotStatus("running")
        return response

    return observe


def bot_status(provider_id: int) -> BotStatus | None:
    """The status of a telegram provider's bot; ``None`` when no bot is meant to run for it."""
    return _statuses.get(provider_id)


def _detach_sub_routers(dispatcher: Dispatcher) -> None:
    """Clear ``_parent_router`` on every sub-router of ``dispatcher``.

    Handler modules export module-level ``Router`` singletons (``start_router``,
    ``printers_router``, …). aiogram refuses to ``include_router`` a router
    whose ``_parent_router`` is non-None — so once a router has been attached
    to a dispatcher, **every** future ``Dispatcher`` instance needs a fresh
    re-attach, which means we must detach from the current one before letting
    that one go out of scope. The public setter rejects ``None``, so we clear
    the private attribute directly. Without this, restarting the bot after a
    token change crashes with ``"Router is already attached to <Dispatcher>"``.
    """
    for sub in list(dispatcher.sub_routers):
        sub._parent_router = None  # noqa: SLF001 - only way to detach
    dispatcher.sub_routers.clear()


async def _discard_bot_locked(dispatcher: Dispatcher | None, bots: dict[int, Bot] | None) -> None:
    """Throw a session's bots away and leave the module holding nothing.

    Three paths end here and they need the same things done: the router
    singletons detached from the dispatcher that is going away (see
    ``_detach_sub_routers``), every bot's HTTP session closed, and the module
    registry cleared. Closing a session is best-effort — one of those paths is
    a start that just failed on one of these bots, and a raise here would
    strand the registry pointing at the wreck. Assumes ``_lifecycle_lock`` is
    held.
    """
    global _dispatcher, _polling_task

    if dispatcher is not None:
        _detach_sub_routers(dispatcher)
    for bot in (bots or {}).values():
        try:
            await bot.session.close()
        except Exception:
            logger.warning("Bot session close raised during teardown", exc_info=True)

    _bots.clear()
    _bot_ids.clear()
    _dispatcher = None
    _polling_task = None


def get_bot(provider_id: int) -> Bot | None:
    """The live bot of a telegram provider, or ``None`` when it is not running.

    Every send names the provider it speaks for: a chat belongs to one bot
    (m180) and no other bot can reach it — Telegram answers "chat not found"
    for a chat that never started that bot.
    """
    return _bots.get(provider_id)


async def current_bot_providers() -> list[tuple[int, str]]:
    """Every bot that should be running — ``(provider id, token)``, oldest provider first.

    One enabled telegram provider, one bot. The ``ORDER BY`` is not
    decoration: an unordered read is rowid order on SQLite but, on
    PostgreSQL, a heap scan whose order an UPDATE can move (the new tuple
    version lands wherever there is room), so a rename could reshuffle the
    answer between two restarts — and this list is compared against itself
    across a provider save to decide whether the poller must be rebuilt.

    A row whose config is not JSON, or carries no token, is not a bot and is
    left out rather than raising: the provider routes ask this on every save,
    and one damaged row must not turn all provider CRUD into a 500.
    """
    from sqlalchemy import select

    from backend.app.core.database import async_session
    from backend.app.models.notification import NotificationProvider

    async with async_session() as db:
        result = await db.execute(
            select(NotificationProvider)
            .where(
                NotificationProvider.provider_type == "telegram",
                NotificationProvider.enabled == True,  # noqa: E712
            )
            .order_by(NotificationProvider.id)
        )
        rows = result.scalars().all()

    import json

    providers: list[tuple[int, str]] = []
    for provider in rows:
        config = provider.config
        if isinstance(config, str):
            try:
                config = json.loads(config)
            except ValueError:
                continue
        token = config.get("bot_token") if isinstance(config, dict) else None
        token = token.strip() if isinstance(token, str) else ""
        if token:
            providers.append((provider.id, token))
    return providers


def running_bot_provider_ids() -> list[int]:
    """The providers the LIVE session polls for, oldest first; empty when no bot runs.

    Read from the registry rather than the provider table: the table may have
    changed since the session started, and what a chat wrote to is the bot
    that is actually up.
    """
    return list(_bots)


def provider_id_for_bot(bot_id: int) -> int | None:
    """Which provider a Telegram bot account id belongs to, or ``None`` if it is not ours.

    The identity an incoming update carries is ``event.bot.id`` — the bot
    account, not our row — so this is the one place that translates it. Built
    from ``get_me()`` at start, because nothing stores it: a token can be
    revoked and reissued for the same bot, and the account id is the
    firmware-side fact, not ours to persist.
    """
    return _bot_ids.get(bot_id)


async def start_telegram_bot() -> None:
    """Start the Telegram bot polling in background."""
    async with _lifecycle_lock:
        await _start_locked()


async def _start_locked() -> None:
    """Build every enabled provider's bot and the one poller. Assumes ``_lifecycle_lock`` is held."""
    global _dispatcher, _polling_task

    if _polling_task is not None and not _polling_task.done():
        # Idempotent: a session is already polling, and a second one would
        # compete with it for the same updates.
        logger.debug("Telegram bot is already polling - start request ignored")
        return

    if _dispatcher is not None:
        # No live poller, but a dispatcher is still here: the poller died on
        # its own (``_run_polling`` logs the exception and returns, so nothing
        # tore the rest down). Its dispatcher still holds the module-level
        # router singletons, and building a second dispatcher now would
        # ``include_router`` them a second time — "Router is already attached".
        # Clear the wreck first: the same teardown ``_stop_locked`` ends with,
        # minus a poller there is nothing left to cancel.
        logger.debug("Clearing a dead Telegram bot before starting a new one")
        await _discard_bot_locked(_dispatcher, dict(_bots))

    _statuses.clear()
    _unreached.clear()

    providers = await current_bot_providers()
    if not providers:
        print("[TG-BOT] No Telegram bot token configured - bot not started")
        return
    print(f"[TG-BOT] {len(providers)} Telegram bot(s) configured")

    # Register handlers
    from backend.app.services.telegram_handlers.actions import router as actions_router
    from backend.app.services.telegram_handlers.auth_middleware import TelegramAuthMiddleware
    from backend.app.services.telegram_handlers.calibration import router as calibration_router
    from backend.app.services.telegram_handlers.defects import router as defects_router
    from backend.app.services.telegram_handlers.downtime_handlers import router as downtime_router
    from backend.app.services.telegram_handlers.fallback import router as fallback_router
    from backend.app.services.telegram_handlers.library_scene import router as library_router
    from backend.app.services.telegram_handlers.library_upload_scene import router as library_upload_router
    from backend.app.services.telegram_handlers.maintenance_handlers import router as maintenance_router
    from backend.app.services.telegram_handlers.power import router as power_router
    from backend.app.services.telegram_handlers.printer_add_scene import router as printer_add_router
    from backend.app.services.telegram_handlers.printers import router as printers_router
    from backend.app.services.telegram_handlers.queue import router as queue_router
    from backend.app.services.telegram_handlers.queue_scene import router as queue_scene_router
    from backend.app.services.telegram_handlers.skip_objects_scene import router as skip_objects_router
    from backend.app.services.telegram_handlers.start import router as start_router
    from backend.app.services.telegram_handlers.stats import router as stats_router

    _dispatcher = Dispatcher()
    # CompletionReply needs tg_chat while aiogram evaluates message filters.
    _dispatcher.message.outer_middleware(TelegramAuthMiddleware())
    _dispatcher.callback_query.middleware(TelegramAuthMiddleware())
    _dispatcher.include_router(start_router)
    _dispatcher.include_router(printers_router)
    _dispatcher.include_router(calibration_router)
    _dispatcher.include_router(maintenance_router)
    # A downtime record's Cause / Description / Close, ``dt:*`` — collides with no catch-all; its
    # description reply is claimed only in its own FSM state.
    _dispatcher.include_router(downtime_router)
    # ⚠️ ABOVE actions_router, whose last handler is the catch-all ``action:*``.
    # The completion message's «Брак…» button is ``action:defects:{archive_id}``,
    # so below it the catch-all would claim it, read the archive id as a printer
    # id and redraw that printer's detail. Same reason ``action:hours:`` lives in
    # printers_router, which is included earlier for exactly this.
    _dispatcher.include_router(defects_router)
    _dispatcher.include_router(actions_router)
    # A printer's plugs and sensors: ``power:*``, which collides with no catch-all above.
    _dispatcher.include_router(power_router)
    # Its own callbacks are ``skipobj:*``, so it collides with nothing above —
    # in particular not with actions_router's catch-all ``action:*``, which is
    # why the entry button is NOT called ``action:skip_objects``.
    _dispatcher.include_router(skip_objects_router)
    _dispatcher.include_router(queue_router)
    _dispatcher.include_router(stats_router)
    _dispatcher.include_router(library_router)
    # Receives documents and hands the stored file back to library_router's
    # ``lib:file:{id}`` picker, so it must sit above the fallback and may sit
    # anywhere below the scenes that claim free text.
    _dispatcher.include_router(library_upload_router)
    _dispatcher.include_router(queue_scene_router)
    _dispatcher.include_router(printer_add_router)
    # ⚠️ LAST, and it must stay last: it answers any message no handler above
    # it claimed. Anywhere earlier and it swallows the bot.
    _dispatcher.include_router(fallback_router)

    # One bot per provider. A token that will not answer takes its own
    # provider out of the session and nothing else: the others are different
    # bots with their own quotas, and a farm must not lose its working bot
    # because somebody pasted a stale token into a second provider.
    claimed_by: dict[str, int] = {}
    for provider_id, token in providers:
        owner = claimed_by.get(token)
        if owner is not None:
            # Two enabled rows behind one token are one bot, and Telegram
            # serves one getUpdates consumer per token — polling it twice is
            # a 409. m180 deduplicated what was already stored and the routes
            # refuse a new pair, so this is the backstop for a hand edit or a
            # restore: the older row polls, the younger says why it does not.
            message = f"This bot token is already polled by Telegram provider {owner}"
            logger.error("Telegram provider %s: %s", provider_id, message)
            _statuses[provider_id] = BotStatus("conflict", message)
            continue

        bot = None
        started = False
        try:
            # The constructor is inside: it refuses a malformed token by raising.
            bot = Bot(token=token, default=DefaultBotProperties(parse_mode=ParseMode.MARKDOWN_V2))
            me = await bot.get_me(request_timeout=_GET_ME_TIMEOUT)
            print(f"[TG-BOT] Started: @{me.username} ({me.full_name})")
            logger.info("Telegram bot started: @%s (%s) for provider %s", me.username, me.full_name, provider_id)
            await _register_commands(bot)
            started = True
        except Exception as e:
            _note_failed_start(provider_id, token, e)
            continue
        finally:
            # Also when a stop cancels us here: the bot is in no registry yet, so nobody else closes it.
            if bot is not None and not started:
                await _close_session(bot)

        claimed_by[token] = provider_id
        _bots[provider_id] = bot
        _bot_ids[me.id] = provider_id
        _statuses[provider_id] = BotStatus("running")
        bot.session.middleware(_observe_updates(provider_id))

    if _unreached:
        _ensure_retry()

    if not _bots:
        # Not one bot answered. Throw the half-built session away, routers
        # included: without the detach the singletons stay bound to this
        # now-orphaned dispatcher and a follow-up start (e.g. the user fixes
        # the token) raises "Router is already attached" inside include_router.
        logger.error("No Telegram bot could be started")
        await _discard_bot_locked(_dispatcher, None)
        return

    # One polling session for all of them: aiogram runs a task per bot inside
    # it and hands each update's handler the bot it arrived on.
    print(f"[TG-BOT] Starting polling for {len(_bots)} bot(s)...")
    _polling_task = asyncio.create_task(_run_polling(_dispatcher, list(_bots.values())))


async def _close_session(bot: Bot) -> None:
    """Close the HTTP session of a bot that did not come to run; never raises for it."""
    try:
        await bot.session.close()
    except Exception:
        logger.warning("Bot session close raised after a failed start", exc_info=True)


def _note_failed_start(provider_id: int, token: str, error: Exception) -> None:
    """Remember why a bot does not run, and whether asking again can change it."""
    status = _status_of(error)
    _statuses[provider_id] = status
    if status.state == "refused":
        _unreached.pop(provider_id, None)
        logger.error("Failed to start the Telegram bot of provider %s: %s", provider_id, status.error)
    else:
        _unreached[provider_id] = token
        logger.error(
            "Failed to start the Telegram bot of provider %s: %s - trying again until Telegram answers",
            provider_id,
            status.error,
        )


def _session_died() -> bool:
    return _polling_task is not None and _polling_task.done()


def _ensure_retry() -> None:
    """Start the task that tries again, unless it is already at it."""
    global _retry_task

    if _retry_task is None or _retry_task.done():
        _retry_task = asyncio.create_task(_retry_until_all_run())


async def _retry_until_all_run() -> None:
    """Try again until every bot Telegram may still answer for runs in a live session."""
    attempt = 0
    # A rebuild that failed on our side (the database, say) has already let go of the old session
    # and of what was to be tried, so the registry alone would say there is nothing left to do.
    half_done = False
    while half_done or _unreached or _session_died():
        await asyncio.sleep(_RETRY_DELAYS[min(attempt, len(_RETRY_DELAYS) - 1)])
        attempt += 1
        try:
            await _retry_once(half_done)
            half_done = False
        except Exception:
            half_done = True
            logger.warning("Trying the Telegram bot again failed", exc_info=True)


async def _retry_once(half_done: bool) -> None:
    """Rebuild the session when that can bring a bot in; leave it alone otherwise.

    A bot nobody answered for is asked about OUTSIDE the lock and with a bot of
    its own: the session is shared, and a try that rebuilt it each time would
    interrupt every bot that runs for one that still cannot.
    """
    if not half_done and not _session_died():
        answers = [await _telegram_answers_for(pid, token) for pid, token in list(_unreached.items())]
        if not any(answers):
            return
    async with _lifecycle_lock:
        if not _unreached and not _session_died() and (_polling_task is not None or not half_done):
            return  # a provider save rebuilt the session while we were asking
        logger.info("Starting the Telegram bot session again")
        await _stop_locked()
        await _start_locked()


async def _telegram_answers_for(provider_id: int, token: str) -> bool:
    """Whether Telegram now knows this bot. A refusal ends the tries for it."""
    bot = Bot(token=token)
    try:
        await bot.get_me(request_timeout=_GET_ME_TIMEOUT)
        return True
    except Exception as e:
        if _unreached.get(provider_id) == token:  # a provider save may have replaced it meanwhile
            status = _status_of(e)
            if status.state == "refused":
                _note_failed_start(provider_id, token, e)
            else:
                _statuses[provider_id] = status
        return False
    finally:
        await _close_session(bot)


async def _cancel_retry() -> None:
    """End the task that tries again and wait until it is gone."""
    global _retry_task

    task, _retry_task = _retry_task, None
    if task is not None and not task.done():
        task.cancel()
        # ``gather`` hands back the task's own cancellation and lets one of ours through.
        await asyncio.gather(task, return_exceptions=True)


async def _register_commands(bot: Bot) -> None:
    """Register bot commands for the Telegram menu button — per bot, they are its own."""
    from aiogram.types import BotCommand

    from backend.app.i18n import get_language, t

    lang = await get_language()
    NS = "telegram_ui"

    commands = [
        BotCommand(command="start", description=t(lang, NS, "commands.start")),
        BotCommand(command="status", description=t(lang, NS, "commands.status")),
        BotCommand(command="camera", description=t(lang, NS, "commands.camera")),
        BotCommand(command="cancel", description=t(lang, NS, "commands.cancel")),
        BotCommand(command="help", description=t(lang, NS, "commands.help")),
    ]

    try:
        await bot.set_my_commands(commands)
        logger.info("Bot commands registered (%s)", lang)
    except Exception as e:
        logger.warning("Failed to register bot commands: %s", e)


async def _run_polling(dispatcher: Dispatcher, bots: list[Bot]) -> None:
    """Run the one polling session (background task).

    Takes what it polls with as arguments instead of reading the module
    registry: the task outlives the call that created it, and by the time it
    first runs the registry can already belong to a newer session — or be
    empty because a stop is under way. It polls what it was handed.

    ``start_polling`` runs a long-poll task per bot inside this one task and
    dispatches every update through the same router tree, handing the handler
    the bot it arrived on. ``dispatcher.stop_polling()`` is what ends it, for
    every bot of the session at once. ⚠️ Cancelling this task does not: aiogram
    waits for its long polls with ``asyncio.wait``, which leaves them running
    when it is cancelled, and closing their HTTP sessions only makes them open
    new ones a second later. Such a leftover polls the same token as the next
    session and swallows part of its commands. ``_stop_locked`` cancels only
    after that, for a task aiogram has not begun yet.

    A lost network does not end it: aiogram repeats ``getUpdates`` until it is
    answered. What does is the ``getMe`` it opens a session with — it is not
    repeated, and one bot's failure there ends the session for all of them.
    Nothing but us starts it again then, see ``_retry_until_all_run``.
    """
    error = "The polling session ended"
    try:
        print("[TG-BOT] Polling started")
        await dispatcher.start_polling(*bots, handle_signals=False)
    except asyncio.CancelledError:
        print("[TG-BOT] Polling cancelled")
        return
    except Exception as e:
        print(f"[TG-BOT] Polling error: {e}")
        logger.error("Telegram bot polling error: %s", e)
        error = str(e) or type(e).__name__
    # A stop lets go of the task before it ends it, so this is a session nobody asked to end.
    if _polling_task is asyncio.current_task():
        for provider_id in _bots:
            _statuses[provider_id] = BotStatus("connecting", error)
        _ensure_retry()


async def stop_telegram_bot() -> None:
    """Stop the Telegram bot, and the tries to start one."""
    # Before the lock: a try may hold it while it waits on Telegram.
    await _cancel_retry()
    async with _lifecycle_lock:
        # And behind it: a start that was under way may have left a new one.
        await _cancel_retry()
        await _stop_locked()


async def _stop_locked() -> None:
    """Tear the session down. Assumes ``_lifecycle_lock`` is held.

    Detaches the module's references BEFORE the first await and works on the
    local copies from there on. Everything below can yield, and whoever looks
    at this module while we are yielding must see "there is no bot", not a
    half-dismantled one — and must never be handed back a Bot we are in the
    middle of closing.
    """
    global _dispatcher, _polling_task

    task, dispatcher, bots = _polling_task, _dispatcher, dict(_bots)
    _polling_task = None
    _dispatcher = None
    _bots.clear()
    _bot_ids.clear()
    _statuses.clear()
    _unreached.clear()

    # Completion drafts are bound to a provider+chat+operator. A stopped bot
    # cannot safely resume its ForceReply prompts after a restart, so remove
    # their addresses before another bot/session accepts updates.
    from backend.app.services.telegram_handlers.defects import clear_completion_drafts

    clear_completion_drafts(set(bots))

    if dispatcher is not None:
        # First, because it is the only thing that ends aiogram's long polls (see
        # ``_run_polling``). It raises RuntimeError("Polling is not started")
        # when there is nothing to end: the session is not open yet, or it ended
        # by itself. Tolerate that case; any other RuntimeError still surfaces.
        try:
            await dispatcher.stop_polling()
        except RuntimeError as e:
            if "not started" not in str(e).lower():
                raise
            logger.debug("stop_polling() reported polling already stopped - ignoring")

    if task is not None and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            # Two cancellations can surface here and they mean opposite things:
            # the poller finishing the cancel we just asked for (ours, swallow
            # it), and somebody cancelling *us* — a bounded shutdown giving up
            # on a poller that will not die. Swallowing the second would make
            # that bound silently useless, so let it travel on.
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise

    # Detach the module-level router singletons so the next Dispatcher can
    # re-attach them, close the session, and leave the globals empty — the
    # same teardown a start that never got off the ground runs. The dispatcher
    # is safe to strip by now: aiogram emits its shutdown hooks INSIDE the
    # poller task (``start_polling`` awaits ``emit_shutdown`` in its own
    # ``finally``), and that task was awaited above, so nothing is still
    # walking the routers we are about to unhook.
    await _discard_bot_locked(dispatcher, bots)

    logger.info("Telegram bot stopped")


async def stop_telegram_bot_bounded(timeout: float = 15.0) -> None:
    """Stop the bot, giving up after ``timeout`` seconds instead of hanging.

    Shutdown runs against a clock: Docker and systemd hand the process a grace
    period and then kill it. A poller parked inside a ``getUpdates`` long poll
    must not be able to spend that budget on our behalf, so the shutdown path
    puts a bound on the wait and says so in the log rather than blocking the
    rest of the teardown.

    What the timeout abandons is the POLLER, not a wrapper task: on 3.12
    ``wait_for`` runs ``stop_telegram_bot`` inline in this task and cancels it
    in place, so the task left behind is the one ``_stop_locked`` was waiting
    on — the long poll that would not die. It dies with the process.

    ⚠️ ``_stop_locked`` clears the registry before its first await, so after a
    timed-out stop the module already holds nothing while that poller is still
    alive — and the cancel re-raise skips ``_discard_bot_locked``, so the
    handler routers stay attached to the abandoned dispatcher. A later
    ``start`` would therefore see a clean slate, crash in ``include_router``
    ("Router is already attached"), and had it got past that, build a SECOND
    session beside the live one — two pollers per token competing for the same
    updates, which is #50 again. Unreachable today because the only caller is the
    lifespan handler at process exit; a second caller has to be a decision,
    not an accident.
    """
    try:
        await asyncio.wait_for(stop_telegram_bot(), timeout=timeout)
    except TimeoutError:
        logger.warning(
            "Telegram bot did not stop within %ss - abandoning it and continuing shutdown",
            timeout,
        )


async def restart_telegram_bot() -> None:
    """Restart the Telegram bot (stop if running, then start with fresh config)."""
    logger.info("Restarting Telegram bot...")
    # Before the wait for the lock: a refusal of the old token must not be read as the new one's.
    _statuses.clear()
    # One acquisition across both halves. Released in between, the module
    # briefly holds no bot at all — and a start let in there builds one that
    # this restart's own start then duplicates.
    async with _lifecycle_lock:
        await _stop_locked()
        await _start_locked()


def _notify_sent(on_sent, bot, sent) -> None:
    """Hand a delivered message to the caller's ``on_sent``; its failure is never the send's."""
    if on_sent is None:
        return
    try:
        on_sent(bot, sent)
    except Exception:  # noqa: BLE001 — bookkeeping about a message that WAS delivered
        logger.debug("on_sent callback failed", exc_info=True)


async def send_message(provider_id: int, chat_id: str | int, text: str, **kwargs) -> bool:
    """Send a text message as the bot of ``provider_id``.

    ``False`` when that provider's bot is not running — the caller then has
    the direct HTTP route, which needs no poller.
    """
    bot = _bots.get(provider_id)
    if bot is None:
        return False
    # ``on_sent(bot, message)`` — for a caller that needs the id Telegram gave the message.
    on_sent = kwargs.pop("on_sent", None)
    try:
        sent = await bot.send_message(chat_id=chat_id, text=text, **kwargs)
        _notify_sent(on_sent, bot, sent)
        return True
    except Exception as e:
        logger.error("Failed to send Telegram message (%s)", type(e).__name__)
        return False


async def send_photo(provider_id: int, chat_id: str | int, photo: bytes, caption: str | None = None, **kwargs) -> bool:
    """Send a photo as the bot of ``provider_id`` (``False`` when it is not running)."""
    bot = _bots.get(provider_id)
    if bot is None:
        return False
    on_sent = kwargs.pop("on_sent", None)
    try:
        from aiogram.types import BufferedInputFile

        file = BufferedInputFile(photo, filename="photo.jpg")
        sent = await bot.send_photo(chat_id=chat_id, photo=file, caption=caption, **kwargs)
        _notify_sent(on_sent, bot, sent)
        return True
    except Exception as e:
        logger.error("Failed to send Telegram photo (%s)", type(e).__name__)
        return False
