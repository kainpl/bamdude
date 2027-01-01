"""The access from afar: one owner brings what runs to what is wanted.

Wanted is: a person turned it on at home, the farm is paired, there is an administrator, the portal gave a key and the
package has not ended. Then the entrance is open, the tunnel program runs and the farm looks at its own address from
outside; otherwise none of them does. Everything that changes only says so, and one loop acts.

The key is kept in memory alone: after a restart the portal gives it again.
"""

import asyncio
import contextlib
import logging
import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal, NamedTuple

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.types import ASGIApp

from backend.app.core.auth import has_any_admin
from backend.app.models.cloud_link import CLOUD_LINK_ROW_ID, CloudLink
from backend.app.services import notification_inbox
from backend.app.services.preview_protocol import PreviewError
from backend.app.services.remote_access import notices, rules
from backend.app.services.remote_access.entrance import RemoteEntrance
from backend.app.services.remote_access.groups import ACTIONS
from backend.app.services.remote_access.page import own_page
from backend.app.services.remote_access.rules import Term, steady_clock
from backend.app.services.remote_access.selfcheck import Seen, SelfCheck
from backend.app.services.remote_access.tunnel import TunnelProgram, tunnel_available

logger = logging.getLogger(__name__)

# off: a person, the farm or the package does not want it. needs_key: everything here is ready, a key is missing or
# does not work. open: the tunnel is connected. unreachable: it runs, and the address does not lead here.
StateName = Literal["off", "needs_key", "starting", "open", "unreachable"]

LOOK_SECONDS = 30.0
# Without one connection to Cloudflare for this long the key itself may be the trouble: the program is not always told.
SILENT_SECONDS = 180.0

_KEY = re.compile(r"[A-Za-z0-9+/=_.-]{1,4096}")
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
_CODE = re.compile(r"[a-z0-9_]{1,40}")


@dataclass(frozen=True)
class OpenOrder:
    """What the portal sends to open the farm. ``seconds_left`` None: the package has no end."""

    key: str = field(repr=False)
    host: str
    actions: dict
    seconds_left: float | None
    term: Term | None


def _now() -> str:
    """Names one notice: what it tells of happened now."""
    return f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S%f}"


class RemoteState(NamedTuple):
    state: StateName
    reason: str | None = None


def _moment(value: object) -> datetime | None:
    """A date of the portal as naive UTC."""
    if not isinstance(value, str):
        return None
    try:
        read = datetime.fromisoformat(value)
        return read.astimezone(timezone.utc).replace(tzinfo=None) if read.tzinfo else read
    except (ValueError, OverflowError):
        return None


def read_rules(args: dict) -> tuple[dict, float | None, Term | None]:
    """The list and its time from the portal's words; ``ValueError`` when they are not that.

    No end has to be said: an address that is open for ever is not to come of a word left out.
    """
    actions, left, term = args.get("actions"), args.get("seconds_left", ""), args.get("term")
    if not isinstance(actions, dict) or isinstance(left, bool) or not isinstance(left, (int, float, type(None))):
        raise ValueError("bad_args")
    try:
        left = None if left is None else float(left)
    except OverflowError:
        raise ValueError("bad_args") from None
    told = Term(_moment(term.get("from")), _moment(term.get("until"))) if isinstance(term, dict) else None
    return actions, left, told


def read_order(args: dict) -> OpenOrder:
    key, host = args.get("token"), args.get("host")
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        raise ValueError("bad_args")
    if not isinstance(host, str) or len(host) > 253 or not _HOST.fullmatch(host.lower()):
        raise ValueError("bad_args")
    return OpenOrder(key, host.lower(), *read_rules(args))


class RemoteAccess:
    """One for the process, owned by the event loop."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        online: Callable[[], bool] | None = None,
    ) -> None:
        """``online`` says whether the portal is reached."""
        self._given_sessions = session_factory
        self._given_online = online
        self._app: ASGIApp | None = None
        self._task: asyncio.Task | None = None
        self._changed = asyncio.Event()

        self._order: OpenOrder | None = None
        self._no_key = "no_key"  # why there is none
        self._off: str | None = "starting"  # why it is not wanted here
        self._enough: str | None = None  # what the look from outside found: the access is to be turned off
        self._trouble: str | None = None  # what keeps it from running though it is wanted

        self._entrance: RemoteEntrance | None = None
        self._host = ""
        self._port = 0
        self._program = TunnelProgram(self._hear)
        self._runs_with: str | None = None
        self._again = False
        self._silent_since: float | None = None
        self._crashed = False

        self._check: SelfCheck | None = None
        self._watching: asyncio.Task | None = None
        self._seen: list[Seen] = []
        self._not_arrived = False
        self._to_tell = False
        self._told: tuple[dict, str | None] | None = None  # the list and the end the database knows of

    # ------------------------------------------------------------ what it needs

    def _sessions(self) -> async_sessionmaker[AsyncSession]:
        if self._given_sessions is not None:
            return self._given_sessions
        from backend.app.core import database  # at each use: a restore rebinds it

        return database.async_session

    def _online(self) -> bool:
        if self._given_online is not None:
            return self._given_online()
        from backend.app.services.cloud_link.service import cloud_link_service

        return cloud_link_service.connected

    # ------------------------------------------------------------ the process

    async def start(self, app: ASGIApp) -> None:
        """Look after the access from now on. Nothing opens before the portal gives a key."""
        if self._task is not None:
            return
        self._app, self._off, self._changed = app, "starting", asyncio.Event()
        if not tunnel_available()[0]:
            self._off = "no_program"
            return
        self._task = asyncio.create_task(self._keep(), name="remote-access")

    async def stop(self) -> None:
        """Close everything and forget the key: BamDude stops, or its database is about to be replaced."""
        rules.current.close()
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.wait([task])
        self._forget("no_key")
        self._off = "starting"
        try:
            await self._down()
        except PreviewError:
            logger.error("The tunnel program could not be proven to have ended; its entrance is closed")

    # ------------------------------------------------------------ what it is told

    def look(self) -> None:
        """The switch or the pairing may have changed: read them now, not within half a minute."""
        self._changed.set()

    async def open(self, order: OpenOrder) -> str | None:
        """The portal opens the farm. Why not, if not: the switch is a person's, and only here."""
        if self._task is not None:
            await self._read_wanted()
        if self._off is not None or self._enough is not None:
            self._changed.set()
            return self._off if self._off in ("no_program", "no_administrator") else "remote_off"
        self._take(order.actions, order.seconds_left, order.term)
        if self._order is None or (self._order.key, self._order.host) != (order.key, order.host):
            self._trouble = None
        self._order = order
        self._changed.set()
        return None

    def take_rules(self, actions: dict, seconds_left: float | None, term: Term | None) -> str | None:
        """Another list or another time for the farm that is open; the tunnel does not notice."""
        if self._order is None:
            return "not_open"
        self._take(actions, seconds_left, term)
        self._changed.set()
        return None

    def close(self, reason: object) -> None:
        """The portal closes the farm. The key is no good any more."""
        rules.current.close()
        self._forget(reason if isinstance(reason, str) and _CODE.fullmatch(reason) else "closed")
        self._changed.set()

    def _take(self, actions: dict, seconds_left: float | None, term: Term | None) -> None:
        if ignored := rules.current.take(actions, seconds_left, term):
            logger.warning("The portal's list names what this version does not open: %s", ", ".join(ignored))

    def _forget(self, why: str) -> None:
        self._order, self._no_key = None, why
        rules.current.close()

    # ------------------------------------------------------------ what it says

    def state(self) -> RemoteState:
        if why := self._enough or self._off:
            return RemoteState("off", why)
        if self._order is None:
            return RemoteState("needs_key", self._no_key)
        if not rules.current.open_now():
            return RemoteState("off", "term_ended")
        if self._trouble is not None:
            return RemoteState("unreachable", self._trouble)
        if self._program.ready:
            return RemoteState("unreachable", "not_arrived") if self._not_arrived else RemoteState("open")
        if self._silent_since is not None and steady_clock() - self._silent_since >= SILENT_SECONDS:
            if self._crashed:
                return RemoteState("unreachable", "program")
            return RemoteState("needs_key", "silent") if self._online() else RemoteState("unreachable", "no_internet")
        return RemoteState("starting")

    def public_address(self) -> str | None:
        """Where people open this farm from afar, while it has an address."""
        return f"https://{self._order.host}" if self._order is not None else None

    async def offer(self) -> dict | None:
        """What the portal is told in ``hello``; ``None`` when this computer cannot be opened from afar."""
        there, version = tunnel_available()
        if self._task is None or not there:
            return None
        try:
            page = await own_page()
        except (OSError, ValueError) as exc:
            logger.warning("The access from afar is not offered: the page could not be read (%s)", exc)
            return None
        return {
            "page": page.fingerprint,
            "tunnel": version,
            "actions": [
                {"key": key, "default": action.default, "states": list(action.states)}
                for key, action in ACTIONS.items()
            ],
        }

    # ------------------------------------------------------------ the loop

    async def _keep(self) -> None:
        while True:
            self._changed.clear()
            try:
                await self._settle()
                pause = self._pause()
            except Exception:
                logger.exception("The access from afar could not be brought to what is wanted; tried again")
                pause = LOOK_SECONDS
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(pause):
                    await self._changed.wait()

    def _pause(self) -> float | None:
        if self._off == "switched_off":
            return None  # whoever turns it on says so
        left = rules.current.seconds_left()
        return min(LOOK_SECONDS, left) if left else LOOK_SECONDS

    async def _settle(self) -> None:
        if self._enough is not None:
            self._forget(self._enough)
            await self._down_or_trouble()
            await self._turn_off(self._enough)
            self._enough = None
        await self._read_wanted()
        if self._off is not None:
            self._forget("no_key")
        elif self._order is not None and self._program.exit == "refused" and self._runs_with == self._order.key:
            self._forget("refused")
        if self._off is not None or self._order is None or not rules.current.open_now():
            await self._down_or_trouble()
            return
        try:
            await self._up(self._order)
        except PreviewError:
            self._stuck()
        await self._tell()

    async def _read_wanted(self) -> None:
        """Whether this side wants it. What could not be asked stays as it was."""
        try:
            async with self._sessions()() as db:
                self._off = await self._why_not(db)
        except Exception as exc:
            logger.warning("The switch of the access from afar could not be read – %s", type(exc).__name__)

    @staticmethod
    async def _why_not(db: AsyncSession) -> str | None:
        row = await db.get(CloudLink, CLOUD_LINK_ROW_ID)
        if row is None or not row.remote_enabled:
            return (row and row.remote_off_reason) or "switched_off"
        if not row.instance_id or row.revoked:
            return "not_paired"
        if not row.enabled:
            return "link_off"
        # Without one the farm waits for its first administrator, and that would be whoever comes first.
        return None if await has_any_admin(db) else "no_administrator"

    # ------------------------------------------------------------ up and down

    async def _up(self, order: OpenOrder) -> None:
        if self._entrance is None or self._host != order.host:
            await self._down()
            entrance = RemoteEntrance(self._app, probe=self._answer)
            try:
                self._port = await entrance.open(order.host)
            except OSError as exc:
                self._trouble = "entrance"
                logger.error("The entrance for the tunnel could not be opened: %s", exc)
                return
            self._entrance, self._host = entrance, order.host
        if self._runs_with != order.key or self._again:
            await self._stop_watching()
            another, self._runs_with, self._again = self._runs_with != order.key, None, False
            if another:
                self._seen, self._not_arrived = [], False
            self._silent_since, self._crashed = steady_clock(), False
            await self._program.start(order.key, self._port)
            self._runs_with = order.key
        self._trouble = "program" if self._program.exit == "misused" else None

    def _stuck(self) -> None:
        """The last program may still run: there is no next one until it is proven gone."""
        if self._trouble != "stuck":
            logger.error("The tunnel program could not be proven to have ended: BamDude has to be restarted")
        self._trouble = "stuck"

    async def _down_or_trouble(self) -> None:
        try:
            await self._down()
            self._trouble = None
        except PreviewError:
            self._stuck()

    async def _down(self) -> None:
        """The look from outside, the program, the entrance: in the order opposite to how they came."""
        await self._stop_watching()
        self._runs_with, self._again, self._silent_since, self._crashed = None, False, None, False
        self._seen, self._not_arrived, self._to_tell = [], False, False
        entrance, self._entrance = self._entrance, None
        try:
            await self._program.stop()
        finally:
            if entrance is not None:
                await entrance.close()

    async def _stop_watching(self) -> None:
        watching, self._watching, self._check = self._watching, None, None
        if watching is not None:
            watching.cancel()
            await asyncio.wait([watching])

    def _hear(self, said: dict) -> None:
        """The tunnel program."""
        if said["event"] == "line":
            if self._program.ready:
                self._silent_since, self._crashed = None, False
                if self._watching is None and self._order is not None:
                    self._watching = asyncio.create_task(self._watch(self._order.host), name="remote-access-look")
            elif self._silent_since is None:
                self._silent_since = steady_clock()
        elif said["event"] == "ended":
            self._silent_since = self._silent_since or steady_clock()
            self._crashed = said["exit"] == "crashed"
            if self._watching is not None:
                self._watching.cancel()  # from the next line on it begins anew
                self._watching = self._check = None
        self._changed.set()

    # ------------------------------------------------------------ the look from outside

    def _answer(self, nonce: str) -> str | None:
        return self._check.answer(nonce) if self._check is not None else None

    async def _watch(self, host: str) -> None:
        try:
            check = self._check = SelfCheck(host, await own_page(), self._online)
            async with contextlib.aclosing(check.watch(self._seen)) as looks:
                await self._heed(looks)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("The farm could not look at its own address")

    async def _heed(self, looks: AsyncIterator[tuple[Seen, str]]) -> None:
        async for seen, verdict in looks:
            if seen == "fine":
                if self._not_arrived:
                    logger.info("The farm's address leads here again")
                self._not_arrived = self._to_tell = False
            elif seen != "no_internet":
                logger.warning("The farm's address from outside: %s", seen)
            if verdict == "stop":
                self._enough = seen
            elif verdict == "tell":
                self._not_arrived = self._to_tell = True
            elif verdict == "restart":
                self._again = True
            else:
                continue
            self._changed.set()

    # ------------------------------------------------------------ the administrators

    async def _tell(self) -> None:
        """What a person has to know. What could not be told is tried again at the next look."""
        now, term = dict(rules.current.limits().states), rules.current.term
        ending = notices.ending(rules.current.seconds_left(), term)
        if self._told == (now, ending) and not self._to_tell:
            return
        batches: list[Any] = []
        try:
            async with self._sessions()() as db:
                row = await self._own_row(db)
                if row.remote_actions != now:
                    if wider := rules.widened(row.remote_actions, now):
                        what = notices.groups_of(wider)
                        batches.append(await notices.stage(db, notices.WIDENED, _now(), mandatory=True, groups=what))
                    row.remote_actions = now
                if ending is not None and ending != row.remote_end_told:
                    when = notices.farm_time(term.until)
                    batches.append(await notices.stage(db, notices.ENDING, ending, when=when))
                    row.remote_end_told = ending
                if self._to_tell:
                    address = f"https://{self._host}"
                    batches.append(await notices.stage(db, notices.UNREACHABLE, _now(), address=address))
                await db.commit()
        except Exception as exc:
            logger.warning("A notice of the access from afar is put off – %s", type(exc).__name__)
            return
        self._told, self._to_tell = (now, ending), False
        for batch in batches:
            await notification_inbox.dispatch_staged(batch)

    async def _turn_off(self, reason: str) -> None:
        """Somebody else answers at the farm's address, or the page is not ours: only a person at home opens again."""
        logger.error("The access from afar is turned off: %s", reason)
        async with self._sessions()() as db:
            row = await self._own_row(db)
            row.remote_enabled, row.remote_off_reason = False, reason
            await db.commit()
        try:
            async with self._sessions()() as db:
                await self._own_row(db)
                what = notices.problem(reason)
                batch = await notices.stage(db, notices.STOPPED, _now(), mandatory=True, what=what)
                await db.commit()
        except Exception as exc:
            logger.warning("The notice of it could not be written – %s", type(exc).__name__)
            return
        await notification_inbox.dispatch_staged(batch)

    @staticmethod
    async def _own_row(db: AsyncSession) -> CloudLink:
        """The row, held: SQLite's one writer is taken before anything is read."""
        await db.execute(update(CloudLink).where(CloudLink.id == CLOUD_LINK_ROW_ID).values(id=CloudLink.id))
        return await db.get_one(CloudLink, CLOUD_LINK_ROW_ID, populate_existing=True)


# The process's one.
remote_access = RemoteAccess()
