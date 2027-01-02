"""Cloud Link client loop — one agent, one portal, one socket at a time.

This is the module that owns the connection: it derives the WebSocket URL from
the configured portal, says hello, and then runs three concurrent jobs over the
same socket — a heartbeat, a pump that empties the uplink, and a reader that
turns inbound ``cmd`` frames into dispatched work. When the socket ends, it
decides whether to come back.

Four rulings shape everything below.

**The URL is parsed, never pattern-matched.** ``portal_url`` is whatever a user
typed into a settings field: it may carry an uppercase scheme, a port, and a
path prefix if the portal sits behind a proxy. :func:`ws_url` splits it, swaps
only the scheme, and appends :data:`LINK_PATH` below the existing path. A
``startswith("https")`` / ``replace`` pair gets an uppercase scheme wrong and a
proxied path wrong, and both failures surface to the user as "the portal is
down".

**Only ``revoked`` stops the loop.** A ``hello_err`` is the portal declining the
handshake, and three of the codes mean different things. ``revoked`` is a
*decision*: the credential has been thrown away and no amount of retrying will
bring it back, so the agent persists the fact and stops until somebody changes
the settings. ``bad_credentials`` and ``unsupported_version`` are *outcomes* —
a portal mid-deploy, reading a replica, or briefly rolled back can produce
either for a credential that is perfectly good — so they take the full backoff
and try again. Stopping on them would need a human to notice; reconnecting
costs one socket every few minutes and heals itself.

**A reconnect is a fresh start, not a resumption.** Every successful hello
clears the uplink's transient state and sends a new snapshot, because
everything the portal knew about this farm was told to it over a socket that no
longer exists. The order matters: reset, then build, then send — a frame left
over from the dead socket would otherwise arrive *after* the picture that
replaced it and overwrite a current reading with a stale one.

**The reader outlives what it dispatches.** A handler that raises costs one
command, never the link, and the frame it failed on is left unanswered on
purpose: the handler got far enough to raise, so the agent does not know
whether the work happened and ``ok=false`` would be a claim it cannot make. The
portal times that request out, which is the honest outcome, and the
``cmd:failed`` audit row is what an operator finds afterwards. A **post-action**
that raises is contained the same way and differs in one respect: its result
frame has already gone out saying ``ok=true``, so the audit row is not a
supplement to the answer, it is the only record the outcome has.

**A handshake is not a healthy link.** The reconnect backoff resets only once a
connection has SURVIVED one heartbeat interval, never at ``hello_ok``. A portal
that accepts the handshake and then drops the socket — a half-deployed
instance, a proxy terminating idle upgrades, a load balancer with one bad
member — would otherwise reset the counter on every attempt and pin the agent
at the base delay forever: roughly one connect audit, one config UPDATE, one
full snapshot build and one disconnect audit per second, for as long as the
fault lasted. That is precisely the stampede the jitter exists to prevent, and
it writes about 170 000 audit rows a day. See :meth:`CloudLinkClient._settle`.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import random
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Literal
from urllib.parse import urlsplit, urlunsplit

import aiohttp
from aiohttp import WSMsgType
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.core.config import APP_VERSION
from backend.app.services.cloud_link import snapshot
from backend.app.services.cloud_link.claims import collect
from backend.app.services.cloud_link.commands import (
    ALLOWED_COMMANDS,
    MAX_AUDITED_NAME,
    PER_CONNECTION_AUDIT_LIMIT,
    CommandContext,
    PostAction,
    dispatch,
)
from backend.app.services.cloud_link.remote_ops import REMOTE_OPS
from backend.app.services.cloud_link.schemas import (
    AnyFrame,
    Cmd,
    CmdResult,
    CmdResultData,
    Heartbeat,
    Hello,
    HelloData,
    HelloErr,
    HelloOk,
    PrinterClaim,
    PrinterClaims,
    PrinterClaimsData,
    PrinterSlots,
    TunnelState,
    TunnelStateData,
    frame_timestamp,
    make_frame,
    new_frame_id,
    parse_frame,
)
from backend.app.services.cloud_link.store import (
    SLOT_OK,
    forget_slots,
    get_config,
    get_secret,
    get_visible_set,
    mark_revoked,
    set_slots,
    write_audit,
)
from backend.app.services.cloud_link.uplink import Uplink

if TYPE_CHECKING:  # pragma: no cover
    from backend.app.services.remote_access.service import RemoteAccess, RemoteState

logger = logging.getLogger(__name__)

#: Appended below whatever path the configured portal URL already carries.
LINK_PATH = "/link/v1"

#: How a portal URL's scheme becomes a socket's. Anything not listed is passed
#: through untouched — an unknown scheme is a URL the user must fix, and
#: guessing at it would open a connection to something they did not ask for.
WS_SCHEMES = {"http": "ws", "https": "wss", "ws": "ws", "wss": "wss"}

#: The envelope version this agent speaks. A list on the wire, so a later agent
#: can offer two while the portal picks.
ENVELOPE_VERSION = 1

#: What this release offers beyond the envelope itself, announced in ``hello``
#: so the portal can hide a feature an older agent has never heard of instead
#: of inferring it from a version number.
#:
#: ⚠️ **A claim, not a grant.** Every name here must also be in
#: ``commands.ALLOWED_COMMANDS`` or ``remote_ops.REMOTE_OPS`` — a test pins
#: that — because a capability the portal can see but the agent will not run
#: is a button that fails on click. The reverse is fine and deliberate: those
#: two sets are what the agent *does*, and they stay the security artifact
#: whatever this tuple says.
#:
#: A tuple because the set is a fact about the release and not a collection
#: anything mutates — the same reason ``commands.ALLOWED_COMMANDS`` is frozen.
AGENT_CAPABILITIES = ("camera_snapshot", "inventory.list_spools", "inventory.edit_spool")

#: The farm says which printers it has open, by their serials, and takes the
#: portal's word for who has a place. Apart from :data:`AGENT_CAPABILITIES`: it
#: is no command, and it is offered only once a person has agreed.
PLACES_CAPABILITY = "printer_claims"

#: This farm can be opened from afar: it has the tunnel program and the page.
#: Said together with ``remote`` in ``hello``, and not whether a person has
#: turned the access on – that is :class:`TunnelState`'s.
REMOTE_CAPABILITY = "remote_access"

#: What a portal that opens farms names in ``accepts``.
TUNNEL_STATE = "tunnel_state"

#: How often the list of opened printers is looked at. It is sent only when it
#: differs from the last one; a change made on the settings page is not waited
#: for.
CLAIMS_CHECK_S = 15.0

#: Bounds establishing the TCP/TLS connection, and nothing else — the socket
#: itself is long-lived, so a total timeout would kill a healthy link.
CONNECT_TIMEOUT_S = 15.0

#: How long the portal has to answer ``hello``. Silence is not a refusal, so it
#: ends in a reconnect like any other failed attempt.
HANDSHAKE_TIMEOUT_S = 20.0

#: Used when ``hello_ok`` carries a nonsensical interval. A portal answering
#: ``0`` would otherwise turn the heartbeat task into a busy loop.
DEFAULT_HEARTBEAT_INTERVAL_S = 30.0

#: The shortest per-printer status interval this agent will accept from the
#: portal, whatever ``hello_ok`` asks for.
#:
#: ⚠️ **This is a safety floor, not a tuning knob.** ``throttle_min_interval_s``
#: is the one setting a portal can use to make this farm do more work: at ``0``
#: the throttle is off entirely and every MQTT push a printer produces — several
#: a second, per machine — becomes a frame on the wire. A portal that has been
#: taken over must not be able to turn a farm into its own uplink flood, and the
#: half-second it costs a legitimate portal is below what anybody watching a
#: progress bar can see.
MIN_THROTTLE_S = 0.5

#: The pump's tick interval — how often it asks the uplink what has changed.
#: The uplink has no "something arrived" signal — it is fed from a synchronous
#: broadcast callback — so this is a poll, and 1 s is imperceptible next to the
#: per-printer status throttle the portal sets, while staying well clear of a
#: busy-loop on a farm this pump does no other work for.
TICK_S = 1.0

#: Reconnection backoff: 1 s, doubling, capped at five minutes, ±20 % jitter so
#: a farm of agents does not return as one synchronised wave after a portal
#: restart.
BACKOFF_BASE_S = 1.0
BACKOFF_FACTOR = 2.0
BACKOFF_CAP_S = 300.0
BACKOFF_JITTER = 0.2

#: How many unknown commands may reach :func:`dispatch` — and therefore write an
#: audit row — on ONE connection. Past it the reader answers them itself. See
#: :meth:`CloudLinkClient._reader_loop`.
#:
#: An alias, not a second number: this and the camera-snapshot budget bound the
#: same thing — a portal that has been taken over filling the table an operator
#: reads — and there is nothing to be gained from letting one drift from the
#: other.
UNKNOWN_COMMAND_AUDIT_LIMIT = PER_CONNECTION_AUDIT_LIMIT

#: What the reader hands back to the connection when it ends.
_CLOSED = "closed"
_REVOKED = "revoked"
_ReaderOutcome = Literal["closed", "revoked"]


def ws_url(portal_url: str) -> str:
    """The link's WebSocket URL, derived from the configured portal URL.

    Only the scheme is rewritten; host, port and path prefix are the user's and
    are carried through. See the module docstring for why this is a parse.
    """
    parts = urlsplit(portal_url.strip())
    scheme = WS_SCHEMES.get(parts.scheme.lower(), parts.scheme.lower())
    path = parts.path.rstrip("/") + LINK_PATH
    # Query and fragment belong to a URL somebody pasted, not to this socket.
    return urlunsplit((scheme, parts.netloc, path, "", ""))


def refuse_unknown(cmd_frame: Cmd) -> CmdResult:
    """The answer to an unknown command, built without the dispatcher.

    ⚠️ **This must stay identical to what :func:`dispatch` returns for a name
    outside the allowlist** — it is what the portal gets once the per-connection
    audit cap is reached, and a divergence would be invisible until somebody
    compared their sixth refusal with their seventh. A test pins the two equal.
    """
    return CmdResult(
        v=1,
        id=new_frame_id(),
        ts=frame_timestamp(),
        type="cmd_result",
        re=cmd_frame.id,
        data=CmdResultData(ok=False, error="unknown_command"),
    )


def _utcnow() -> datetime:
    """Naive UTC, because ``cloud_link.last_connected_at`` is naive.

    Same reasoning as ``store._utcnow`` — an aware value works on the
    application engine and silently mis-sorts on one built without the
    offset-stripping listener.
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)


class CloudLinkClient:
    """The connection to one portal, from hello to reconnect.

    One instance per link, driven by exactly one :meth:`run`. Everything with a
    duration — the heartbeat, the backoff, the pump's tick, the two timeouts —
    is injectable, so the tests exercise the real loop at millisecond scale
    instead of mocking it away.
    """

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        uplink: Uplink,
        backoff_base_s: float = BACKOFF_BASE_S,
        backoff_cap_s: float = BACKOFF_CAP_S,
        tick_s: float = TICK_S,
        connect_timeout_s: float = CONNECT_TIMEOUT_S,
        handshake_timeout_s: float = HANDSHAKE_TIMEOUT_S,
        claims_check_s: float = CLAIMS_CHECK_S,
        unknown_command_limit: int = UNKNOWN_COMMAND_AUDIT_LIMIT,
        rng: Callable[[], float] = random.random,
        remote: RemoteAccess | None = None,
    ):
        """
        Args:
            session_factory: Opens a database session. A **factory**: this loop
                holds no session across an await it does not control, and the
                audit writes have to survive a failed statement elsewhere.
            uplink: The uplink for this link. Registering it as a broadcast
                listener is the service's job, not this one's — the client only
                drains it.
            rng: Source of the backoff jitter, injected so the sequence is
                pinnable.
            remote: The owner of the access from afar, which the portal opens
                and closes over this link.
        """
        self._session_factory = session_factory
        self._uplink = uplink
        self._ctx = CommandContext(session_factory=session_factory, uplink=uplink, remote=remote)
        self._remote = remote
        # Whether this portal wants to know how the access is, and what it was told last.
        #: The portal on the line can open farms from afar.
        self.opens_farms = False
        self._tells_state = False
        self._state_sent: RemoteState | None = None
        self._heartbeat_interval_s = DEFAULT_HEARTBEAT_INTERVAL_S
        self._backoff_base_s = backoff_base_s
        self._backoff_cap_s = backoff_cap_s
        self._tick_s = tick_s
        self._connect_timeout_s = connect_timeout_s
        self._handshake_timeout_s = handshake_timeout_s
        self._claims_check_s = claims_check_s
        self._unknown_command_limit = unknown_command_limit
        self._rng = rng
        self._attempt = 0
        # When the current connection entered its live phase, on the monotonic
        # clock. ``None`` between connections. See :meth:`_settle`.
        self._live_since: float | None = None
        # Serialises the three tasks that share one socket. aiohttp writes a
        # frame in one call today, but that is an implementation detail and
        # compression changes it — an interleaved write is a corrupt frame the
        # portal cannot parse and nothing on this side would notice.
        self._send_lock = asyncio.Lock()
        #: Whether the handshake currently holds. Read by the service for its
        #: status endpoint; never a decision input here.
        self.connected = False
        # Whether this connection speaks of places, the list it was last told and
        # when to look at it again. See :meth:`_tell_claims`.
        self._places = False
        self._claims_sent: list[PrinterClaim] | None = None
        self._claims_due = 0.0
        # Set by :meth:`request_snapshot`, honoured by the pump. An event
        # rather than a direct send, because the socket belongs to the three
        # tasks of one connection: a caller from outside has no ``ws`` and, if
        # it had one, would be a fourth writer racing them.
        self._snapshot_requested = asyncio.Event()

    def request_snapshot(self) -> None:
        """Ask the live connection to send a fresh snapshot. Synchronous.

        The service calls this when the publish set changes, so the portal
        learns about a printer that was just ticked without waiting for the
        next reconnect. Setting the flag costs nothing when the link is down —
        the pump exists only while a connection does, and a reconnect sends a
        snapshot of its own, which is why :meth:`_after_hello` clears the flag
        instead of letting it fire a redundant second one.

        Also the READER's own path for a ``resync`` command's post-action —
        see :meth:`_handle_cmd`. It asks rather than sends directly for the
        same reason an outside caller does: only the pump may build and send
        an act mid-connection, see the ⚠️ note on :meth:`_send_snapshot`.
        """
        self._snapshot_requested.set()

    # ---------------------------------------------------------------- the run

    async def run(self, stop_event: asyncio.Event) -> None:
        """Keep this farm connected until ``stop_event`` — or until revoked.

        Returns rather than raises on every failure it knows about: the caller
        is a long-lived service task, and a loop that ends on the first refused
        handshake would leave a farm offline until the next restart.
        """
        self._attempt = 0
        while not stop_event.is_set():
            try:
                reconnect = await self._connect_once(stop_event)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning("Cloud Link: connection attempt failed — %s: %s", type(e).__name__, e)
                await self._record_error(f"{type(e).__name__}: {e}")
                await self._audit("disconnect", f"connection attempt failed: {e}", ok=False)
                reconnect = True
            finally:
                self.connected = False
                self._live_since = None

            if not reconnect or stop_event.is_set():
                break
            await self._backoff_sleep(stop_event)

        logger.info("Cloud Link: client loop stopped")

    async def _connect_once(self, stop_event: asyncio.Event) -> bool:
        """One whole connection. Returns whether to try again after it.

        The credential is read fresh on every attempt rather than captured at
        start: a re-pair while the loop is backing off must be picked up by the
        next attempt, not by a restart.
        """
        async with self._session_factory() as session:
            config = await get_config(session)
            portal_url = config.portal_url
            instance_id = config.instance_id
            agreed = config.serials_agreed_at is not None
            secret = await get_secret(session)

        if not instance_id or not secret:
            # Not paired: there is nothing to say hello *with*. Retrying would
            # be one connection per backoff window for as long as the farm
            # stays unpaired, and pairing restarts this loop anyway.
            logger.info("Cloud Link: no credential stored — the client loop has nothing to connect with")
            await self._audit("disconnect", "not paired – nothing to connect with", ok=False)
            return False

        url = ws_url(portal_url)
        timeout = aiohttp.ClientTimeout(total=None, connect=self._connect_timeout_s)
        logger.info("Cloud Link: connecting to %s", url)
        # ⚠️ ``heartbeat=`` is what makes a dead path *fail* rather than hang.
        # Our own application heartbeat proves nothing about the return leg: a
        # NAT rebind or a hung proxy blackholes the connection while both ends
        # go on believing they are connected, and TCP retransmit takes minutes
        # to say otherwise. aiohttp's protocol-level ping/pong fails the reader
        # instead, which is a reconnect.
        #
        # The interval is whatever the LAST connection negotiated, or the
        # default on the first — the socket has to exist before ``hello_ok``
        # can tell us anything, so it cannot be the value this connection will
        # settle on. That asymmetry is harmless: this is a liveness probe, not
        # a contract, and the portal is not being promised a rate.
        async with (
            aiohttp.ClientSession(timeout=timeout) as http,
            http.ws_connect(url, heartbeat=self._heartbeat_interval_s) as ws,
        ):
            return await self._converse(ws, url, instance_id, secret, agreed, stop_event)

    async def _converse(
        self,
        ws: aiohttp.ClientWebSocketResponse,
        url: str,
        instance_id: str,
        secret: str,
        agreed: bool,
        stop_event: asyncio.Event,
    ) -> bool:
        """Handshake, then the live phase. Returns whether to reconnect."""
        offer = await self._remote.offer() if self._remote is not None else None
        await self._send(ws, self._hello(instance_id, secret, agreed, offer))
        greeting = await self._await_greeting(ws)

        if isinstance(greeting, HelloErr):
            code = greeting.data.code
            if code == "revoked":
                await self._teardown_revoked("the portal revoked this instance")
                return False
            # See the module docstring: an outcome, not a decision — retry.
            reason = f"the portal refused the handshake: {code}"
            logger.warning("Cloud Link: %s", reason)
            await self._record_error(reason)
            await self._audit("hello_err", reason, direction="down", ok=False)
            return True

        if not isinstance(greeting, HelloOk):
            reason = "the portal did not answer the handshake"
            logger.warning("Cloud Link: %s", reason)
            await self._record_error(reason)
            await self._audit("disconnect", reason, ok=False)
            return True

        self._places = agreed and PLACES_CAPABILITY in (greeting.data.accepts or [])
        self.opens_farms = TUNNEL_STATE in (greeting.data.accepts or [])
        self._tells_state = offer is not None and self.opens_farms
        self._state_sent = None
        await self._after_hello(ws, greeting, url)
        return await self._live(ws, stop_event)

    def _hello(self, instance_id: str, secret: str, agreed: bool = False, remote: dict | None = None) -> Hello:
        return Hello(
            v=1,
            id=new_frame_id(),
            ts=frame_timestamp(),
            type="hello",
            data=HelloData(
                instance_id=instance_id,
                secret=secret,
                agent_version=APP_VERSION,
                envelope_versions=[ENVELOPE_VERSION],
                capabilities=[
                    *AGENT_CAPABILITIES,
                    *([PLACES_CAPABILITY] if agreed else []),
                    *([REMOTE_CAPABILITY] if remote else []),
                ],
                remote=remote,
            ),
        )

    async def _await_greeting(self, ws: aiohttp.ClientWebSocketResponse) -> HelloOk | HelloErr | None:
        """The portal's answer to ``hello``, or ``None`` if there wasn't one.

        A timeout, a closed socket, a malformed frame and a well-formed frame
        of the wrong type all collapse to ``None`` — they differ only in the
        log line, and every one of them means the handshake did not complete.
        """
        try:
            msg = await asyncio.wait_for(ws.receive(), self._handshake_timeout_s)
        except TimeoutError:
            logger.warning("Cloud Link: the portal did not answer hello within %.1fs", self._handshake_timeout_s)
            return None

        if msg.type is not WSMsgType.TEXT:
            logger.warning("Cloud Link: the portal answered hello with %s, not a frame", msg.type)
            return None

        frame = self._parse(msg.data)
        if isinstance(frame, (HelloOk, HelloErr)):
            return frame
        logger.warning("Cloud Link: the portal answered hello with %s", getattr(frame, "type", "nothing parseable"))
        return None

    async def _after_hello(self, ws: aiohttp.ClientWebSocketResponse, hello_ok: HelloOk, url: str) -> None:
        """Everything a successful handshake settles, in the order it matters.

        The reset comes before the snapshot is *built*, not merely before it is
        sent — building it also reseeds the uplink's identity and connection
        caches, and a stale frame flushed between the two would be describing
        the world the snapshot is in the middle of replacing.
        """
        interval = hello_ok.data.heartbeat_interval_s
        if interval <= 0:
            logger.warning(
                "Cloud Link: the portal asked for a %.3fs heartbeat — using %.1fs instead",
                interval,
                DEFAULT_HEARTBEAT_INTERVAL_S,
            )
            interval = DEFAULT_HEARTBEAT_INTERVAL_S
        self._heartbeat_interval_s = interval

        throttle = hello_ok.data.throttle_min_interval_s
        if throttle < MIN_THROTTLE_S:
            logger.warning(
                "Cloud Link: the portal asked for a %.3fs status throttle — using %.1fs instead",
                throttle,
                MIN_THROTTLE_S,
            )
            throttle = MIN_THROTTLE_S
        self._uplink.min_interval_s = throttle

        # ⚠️ The backoff is NOT reset here — a handshake is not a healthy link.
        # :meth:`_settle` does it once this connection has lasted a heartbeat.
        self._live_since = time.monotonic()
        self.connected = True
        self._uplink.reset_transient()
        # A snapshot asked for while the link was down is about to be answered
        # by the connect snapshot below. Left standing it would send a second,
        # identical one a pump cycle later.
        self._snapshot_requested.clear()
        await self._record_connected()
        await self._audit("connect", f"connected to {url}")
        self._claims_sent = None
        if self._places:
            # First: the portal sifts the state by its answer to this.
            await self._tell_claims(ws)
        else:
            await self._forget_places()
        await self._send_snapshot(ws)

    async def _live(self, ws: aiohttp.ClientWebSocketResponse, stop_event: asyncio.Event) -> bool:
        """The three concurrent jobs, until the first of them ends.

        Whatever ends first, ALL of them are cancelled and awaited in the
        ``finally`` — the socket is about to close under them, and a task left
        running would either write to a dead connection or outlive
        :meth:`run` entirely.
        """
        stop_waiter = asyncio.create_task(stop_event.wait())
        reader = asyncio.create_task(self._reader_loop(ws))
        heartbeat = asyncio.create_task(self._heartbeat_loop(ws))
        pump = asyncio.create_task(self._pump_loop(ws))
        tasks = [reader, heartbeat, pump, stop_waiter]

        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)

            if stop_waiter.done():
                logger.info("Cloud Link: stopping — closing the link")
                await self._audit("disconnect", "the agent is shutting down")
                return False

            reason = "the link dropped"
            if reader.done() and not reader.cancelled():
                failure = reader.exception()
                if failure is None:
                    if reader.result() == _REVOKED:
                        await self._teardown_revoked("the portal revoked this instance")
                        return False
                    reason = "the portal closed the link"
                else:
                    reason = f"the reader failed – {type(failure).__name__}: {failure}"
            else:
                failure = next(
                    (t.exception() for t in (heartbeat, pump) if t.done() and not t.cancelled() and t.exception()),
                    None,
                )
                if failure is not None:
                    reason = f"the link failed while sending – {type(failure).__name__}: {failure}"

            logger.warning("Cloud Link: %s", reason)
            await self._record_error(reason)
            await self._audit("disconnect", reason, ok=False)
            return True
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    # ------------------------------------------------------------- the reader

    async def _reader_loop(self, ws: aiohttp.ClientWebSocketResponse) -> _ReaderOutcome:
        """Inbound frames, until the socket ends or a revoke tears it down.

        ⚠️ **The audit caps are write bounds, not rate limits.** Every audit row
        a portal can drive is bounded per connection, and there are three ways it
        can drive one. An unknown command — one in neither :data:`ALLOWED_COMMANDS`
        nor :data:`~backend.app.services.cloud_link.remote_ops.REMOTE_OPS` — is
        refused by :func:`dispatch`, which audits it — right for the handful an
        operator will ever see, wrong for a portal that has been taken over and
        is spraying names — so after :data:`UNKNOWN_COMMAND_AUDIT_LIMIT` refusals
        the reader answers them itself. A ``camera_snapshot`` *is* in the
        allowlist, so it reaches a handler however hostile the portal is, and the
        row it produces (bad arguments here, a refused printer or destination in
        :mod:`snapshot`, a failed upload in either) is bounded by the shared
        :class:`~backend.app.services.cloud_link.commands.CameraAuditBudget`
        instead. A name in :data:`~backend.app.services.cloud_link.remote_ops.
        REMOTE_OPS` is neither of those — it must clear this pre-filter (below)
        to reach :func:`~backend.app.services.cloud_link.remote_ops.
        dispatch_remote_op` at all, and once there its own refusals are bounded
        by the connection's :class:`~backend.app.services.cloud_link.remote_ops.
        RemoteOpAuditBudget`, lazily created on first dispatch and reset here
        exactly like ``camera_audit`` — see :attr:`CommandContext.remote_op_audit`.

        All three are per connection, because a reconnect is the natural place for
        an operator's mistyped command to be forgiven, and an attacker gains only
        one further row per socket. None changes what the portal is told: every
        request still gets its ``cmd_result``, and a capped op is still guarded,
        attempted and answered exactly as an uncapped one.
        """
        unknown = 0
        camera_audit = self._ctx.camera_audit
        camera_audit.reset()
        self._ctx.remote_audit.reset()
        # The remote-op budget is lazily created by ``dispatch_remote_op`` on
        # this connection's first remote op — ``None`` here means none has run
        # yet, not "no bound". Reset it too when it exists, so a budget filled
        # by a PREVIOUS connection on this reused ``self._ctx`` does not carry
        # its count into this one (see the module docstring: ``_ctx`` outlives
        # any one socket).
        if (remote_op_audit := self._ctx.remote_op_audit) is not None:
            remote_op_audit.reset()
        try:
            async for msg in ws:
                if msg.type is WSMsgType.ERROR:
                    logger.warning("Cloud Link: socket error: %s", ws.exception())
                    break
                if msg.type is not WSMsgType.TEXT:
                    continue

                frame = self._parse(msg.data)
                if frame is None:
                    continue
                if isinstance(frame, Heartbeat):
                    # The portal may beat back. Nothing to do, and certainly
                    # nothing to drop the link over.
                    continue
                if isinstance(frame, PrinterSlots) and self._places:
                    await self._take_slots(frame)
                    continue
                if not isinstance(frame, Cmd):
                    logger.debug("Cloud Link: ignoring an inbound %s frame", frame.type)
                    continue

                if frame.data.cmd not in ALLOWED_COMMANDS and frame.data.cmd not in REMOTE_OPS:
                    unknown += 1
                    if unknown > self._unknown_command_limit:
                        await self._send(ws, refuse_unknown(frame))
                        continue

                outcome = await self._handle_cmd(ws, frame)
                if outcome is not None:
                    return outcome
        finally:
            if unknown:
                logger.info(
                    "Cloud Link: %d unknown command(s) refused on this connection (%d audited)",
                    unknown,
                    min(unknown, self._unknown_command_limit),
                )
            if camera_audit.suppressed:
                # The one place the suppressed outcomes exist at all. An
                # operator looking at five rows must have a way to find out
                # there were fifty.
                logger.info(
                    "Cloud Link: %d camera snapshot outcome(s) went unaudited on this connection (cap %d)",
                    camera_audit.suppressed,
                    camera_audit.limit,
                )
            # Read fresh rather than reusing the entry-time local: a budget
            # that was ``None`` when this connection started (no remote op had
            # ever run) may have been lazily created and filled during it.
            remote_op_audit = self._ctx.remote_op_audit
            if remote_op_audit is not None and remote_op_audit.suppressed:
                logger.info(
                    "Cloud Link: %d remote op outcome(s) went unaudited on this connection (cap %d)",
                    remote_op_audit.suppressed,
                    remote_op_audit.limit,
                )
        return _CLOSED

    async def _handle_cmd(self, ws: aiohttp.ClientWebSocketResponse, frame: Cmd) -> _ReaderOutcome | None:
        """Dispatch one command, answer it, then run whatever it implied.

        The result goes out **before** the post-action, always: ``resync``
        would otherwise build a snapshot on the reader task while the portal
        waited for its acknowledgement, ``camera_snapshot`` would hold the
        request open for two round trips to a camera, and ``revoke`` would
        close the socket the acknowledgement had to leave through.
        """
        try:
            result, post_action = await dispatch(frame, self._ctx)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Deliberately unanswered — see the module docstring.
            logger.exception("Cloud Link: the '%s' command handler failed", frame.data.cmd)
            await self._audit(
                "cmd:failed",
                f"the {frame.data.cmd[:MAX_AUDITED_NAME]!r} command handler raised",
                direction="down",
                ok=False,
            )
            return None

        await self._send(ws, result)

        if post_action is None:
            return None
        if post_action.kind == "send_snapshot":
            # NOT ``await self._send_snapshot(ws)`` here — see the ⚠️ atomicity
            # note on ``_send_snapshot``. Mid-connection, only the pump task
            # may build and send an act; the reader only asks for one, exactly
            # like :meth:`request_snapshot` already does for an external caller.
            self.request_snapshot()
        elif post_action.kind == "teardown_revoked":
            return _REVOKED
        elif post_action.kind == "upload_snapshot":
            await self._upload_snapshot(post_action)
        else:
            # Unreachable while this chain and ``PostAction.kind`` agree — and a
            # silent no-op is the wrong way to discover that they don't. The
            # dispatcher decided work had to happen; dropping it without a line
            # in the log is the failure nobody would ever find.
            logger.error("Cloud Link: no follow-up is wired for the %r post-action", post_action.kind)
        return None

    async def _upload_snapshot(self, post_action: PostAction) -> None:
        """Push one camera frame to the portal's URL, at no risk to the link.

        ⚠️ **Nothing this raises may leave.** The capture reaches a camera that
        may be unplugged, a printer that may be offline and a portal that may
        be mid-deploy — on a print farm all three are ordinary — and this runs
        on the reader task, so an escaping exception would end the reader, drop
        the socket and take the whole link down over one bad snapshot. Contained
        exactly as a raising :func:`dispatch` is, one line up: log, audit
        ``ok=False``, keep reading.

        The ``cmd_result`` said ``ok=True`` before any of this started, which is
        why the audit row is the only place the outcome exists. That is the
        deliberate trade: the portal learns the command was *accepted*
        immediately, and an operator learns whether it *worked* from the row.

        ``CancelledError`` is re-raised: it is the loop shutting down and has to
        keep travelling.

        The row goes through the connection's budget rather than
        :meth:`_audit`, and it is the same budget the capture itself was handed
        — a portal can ask for a snapshot as often as it likes, so a bound that
        only covered the capture's own refusals would be no bound at all.
        """
        try:
            await snapshot.capture_and_upload(
                session_factory=self._session_factory,
                uplink=self._uplink,
                printer_id=post_action.data["printer_id"],
                upload_url=post_action.data["upload_url"],
                audit=self._ctx.camera_audit,
            )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.exception("Cloud Link: the camera snapshot upload failed")
            await self._ctx.camera_audit.write(
                f"the camera snapshot could not be delivered – {type(e).__name__}",
                ok=False,
            )

    def _parse(self, raw: str) -> AnyFrame | None:
        """One inbound text message → a frame, or ``None`` with a log line.

        Anything unparseable costs one frame and nothing else. The link is this
        farm's only channel to its portal, so dropping it over a malformed
        message would hand whatever could inject one a way to keep the farm
        offline for as long as it kept injecting.
        """
        try:
            payload = json.loads(raw)
        except ValueError as e:
            logger.debug("Cloud Link: ignoring a message that is not JSON: %s", e)
            return None
        if not isinstance(payload, dict):
            logger.debug("Cloud Link: ignoring a %s where a frame was expected", type(payload).__name__)
            return None
        try:
            return parse_frame(payload)
        except ValueError as e:
            logger.debug("Cloud Link: ignoring an invalid frame: %s", e)
            return None

    # ------------------------------------------------------------- the senders

    async def _heartbeat_loop(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        """Say we are still here, on the portal's interval.

        Sleeps first: the hello and the snapshot that just went out are better
        proof of liveness than a heartbeat sent on top of them. That first
        sleep is also what makes this the right place to :meth:`_settle` the
        backoff — reaching it *is* the connection having lasted an interval.
        """
        while True:
            await asyncio.sleep(self._heartbeat_interval_s)
            self._settle()
            await self._send(ws, Heartbeat(v=1, id=new_frame_id(), ts=frame_timestamp(), type="heartbeat"))

    async def _pump_loop(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        """One tick: send whatever the uplink has, send a requested snapshot,
        then wait for the next tick.

        ⚠️ **``flush()`` is the whole tick's work in one call.** It replaced a
        per-message ``drain`` that had to be polled until it returned ``None``
        — a connection edge's event and the status behind it now come back
        from the SAME call, in order, so one pass over what it returns is
        every frame this tick owes the wire. Calling it more than once per
        tick would only ever see an empty list the second time; the uplink has
        nothing left to say until the next broadcast lands in its dirty map.

        ⚠️ **A requested snapshot goes out AFTER the flush, never before.** The
        frames just sent were built from broadcasts the snapshot has already
        absorbed — it reads the live state, so it is newer than all of them.
        Sending it first would let this tick's frames land on top and replay
        readings the snapshot had just superseded: the same trap
        ``reset_transient`` exists to close on reconnect, preserved here by
        construction — flush happens first in the same iteration.
        """
        while True:
            for frame in self._uplink.flush():
                await self._send(ws, frame)
            await self._tell_state(ws)
            asked = self._snapshot_requested.is_set()
            if self._places and (asked or time.monotonic() >= self._claims_due):
                await self._tell_claims(ws)
            if asked:
                self._snapshot_requested.clear()
                await self._send_snapshot(ws)
            await asyncio.sleep(self._tick_s)

    async def _tell_state(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        """How the access from afar is, when that is not what was said last."""
        if not self._tells_state or (now := self._remote.state()) == self._state_sent:
            return
        data = TunnelStateData(state=now.state, reason=now.reason)
        await self._send(ws, TunnelState(v=1, id=new_frame_id(), ts=frame_timestamp(), type="tunnel_state", data=data))
        self._state_sent = now

    async def _tell_claims(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        """Say which printers are open, when that is not what was said last.

        Called where a snapshot is sent from, and by nobody else: the handshake,
        then the pump.

        ⚠️ A list that could not be made is made again at the next check, and
        only the KIND of the error is written down: its text holds what the
        statement was given, and that is a serial.
        """
        self._claims_due = time.monotonic() + self._claims_check_s
        try:
            async with self._session_factory() as session:
                claims = await collect(session, self._uplink.manager)
            frame = PrinterClaims(
                v=1,
                id=new_frame_id(),
                ts=frame_timestamp(),
                type="printer_claims",
                data=PrinterClaimsData(printers=claims),
            )
        except Exception as e:
            logger.warning("Cloud Link: could not list the opened printers – %s", type(e).__name__)
            return
        if claims == self._claims_sent:
            return
        await self._send(ws, frame)
        self._claims_sent = claims

    async def _take_slots(self, frame: PrinterSlots) -> None:
        """The portal's word for who has a place.

        A printer that lost its place is off the uplink here and now, one that
        got a place comes with the snapshot – the two halves of
        :meth:`.service.CloudLinkService.request_snapshot`, for the same reasons.

        An answer that could not be written down is asked for again: the portal
        answers every list, and says nothing more by itself while it is the same.
        """
        slots = frame.data.printers
        self._uplink.set_publish_set({pid for pid in self._uplink.published if slots.get(str(pid)) == SLOT_OK})
        try:
            async with self._session_factory() as session:
                before = await get_visible_set(session)
                await set_slots(session, slots, frame.data.places.model_dump())
                visible = await get_visible_set(session)
        except Exception as e:
            logger.warning("Cloud Link: could not write down who has a place – %s", type(e).__name__)
            self._claims_sent = None
            return
        if visible != before:
            self.request_snapshot()

    async def _forget_places(self) -> None:
        """With an older portal, or before a person agreed, everything opened is shown."""
        async with self._session_factory() as session:
            if (await get_config(session)).slots_at is not None:
                await forget_slots(session)

    async def _send_snapshot(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        """Build the farm's full picture, as one or more chunks sharing a
        ``sync_id``, and send every chunk in order. Its own session, held only
        for the read — the socket write is not the database's business.

        The local is ``frames``/``frame`` and not ``snapshot`` on purpose:
        :mod:`snapshot` is a module this file imports, and shadowing it inside
        the one method whose name matches is how a later edit here reaches for
        the camera module and gets a frame instead.

        ⚠️ **Chunks must go out back-to-back — this is load-bearing for the
        portal, not just tidy.** A ``status_batch`` wedged between two chunks
        of this same act is not dropped — it APPLIES, seq consecutive with
        whatever the portal already has. The damage lands when the act's LAST
        chunk arrives moments later: completion overwrites the printer set
        with that (now-stale) snapshot and rolls ``lastSeq`` back to
        ``base_seq``, so the farm's very next batch reads to the portal as a
        gap — a self-inflicted resync loop, not a lost message.

        ⚠️ **The atomicity this needs comes from single ownership, not from a
        lock.** A ``snapshot_chunk`` act is built and sent from exactly ONE
        place mid-connection — the pump's own tick (:meth:`_pump_loop`), which
        calls this only after that same tick's ``flush()`` has already fully
        returned. Nothing else may call this mid-connection: :meth:`_handle_cmd`
        answers a ``resync`` command's ``send_snapshot`` post-action with
        :meth:`request_snapshot`, never a direct call here — see that method's
        comment. (The one other caller, :meth:`_after_hello`, is fine calling
        this directly: it runs before ``_live`` starts the pump task, so there
        is no second sender to race yet.)

        That is not a style preference — this method used to be called
        straight from the READER task on ``resync``, concurrently with the
        pump's own ``flush()``, and a real per-frame ``_send_lock`` did NOT
        make that safe:

        1. Under WebSocket backpressure ``ws.send_str`` genuinely suspends
           (``_drain_helper``) — a chunk can be ~100 KB, past aiohttp's 64 KB
           write-buffer high-water mark — and the lock is FIFO, so a queued
           pump send got scheduled BETWEEN two chunks of the reader's act. The
           lock only ever serialised one SEND; it never serialised one ACT.
        2. Independent of backpressure: ``base_seq`` is read at the START of
           :meth:`Uplink.build_snapshot_chunks`, but this method's ``async
           with self._session_factory()`` block still has to EXIT — a real
           await — before the for-loop below sends a single chunk. A
           ``flush()`` landing in that window bumped ``self._seq`` and put a
           batch at ``base_seq + 1`` on the wire before the act's own chunks
           arrived — the identical rollback-to-``base_seq`` damage described
           above, arriving from the other direction.

        Making the pump the sole owner of both ``flush()`` and this method
        closes both: the next ``flush()`` cannot run until the ``await`` that
        calls this method returns, because they now live in the SAME task's
        sequential tick loop, not two tasks racing one lock. This is not a
        claim that one ``await self._send(ws, frame)`` below is itself atomic
        — it is not — only that nothing else is left standing that could
        start a SECOND act or a status batch while this one is mid-flight.
        ``test_no_status_batch_interleaves_the_chunks_of_one_snapshot_act``
        pins this end-to-end with a genuinely multi-chunk act sent alongside a
        continuously-dirty printer.

        ⚠️ **A resync's chunks can still carry one bounded-stale reading.** A
        printer that is dirty but still inside its throttle window survives
        ``flush()`` un-sent (coalescing, not dropping) — see
        :meth:`Uplink.flush`. If that printer is ALSO in the set this method
        reads from the database, the chunk it lands in can be up to
        ``min_interval_s`` older than what ``flush`` will send moments later
        on its own. This is deliberately NOT fixed by clearing the uplink's
        dirty map here: unlike the reconnect path, a resync is mid-connection,
        and zeroing ``_seq``/``_dirty`` there would restart the connection's
        sequence numbering under a live socket. The staleness is bounded (at
        most one throttle window), self-corrects on the very next flush, and a
        printer that goes offline mid-window still broadcasts that edge
        immediately — no throttle applies to it — so there is no phantom
        "still online" reading left standing. Leave this as is; do not clear
        ``_dirty`` on this path.
        """
        async with self._session_factory() as session:
            frames = await self._uplink.build_snapshot_chunks(session)
        for frame in frames:
            await self._send(ws, frame)

    async def _send(self, ws: aiohttp.ClientWebSocketResponse, frame: AnyFrame) -> None:
        async with self._send_lock:
            payload = json.dumps(make_frame(frame))
            # The portal's ws server hard-kills the whole link at 512 KiB
            # ("Max payload size exceeded", close 1009) and its gateway refuses
            # past 256 KiB — a fate this warning exists to make diagnosable: it
            # was exactly how a ~700 KB inventory cmd_result silently churned
            # the link for a day (2026-08-29) before one log line named it.
            # Every producer is expected to stay far below this (remote ops are
            # budget-checked in remote_ops.py; batches/chunks are count-capped),
            # so a line here means a NEW producer has outgrown the frame budget.
            if len(payload) > 245_760:  # remote_ops.MAX_RESULT_PAYLOAD_BYTES
                logger.warning(
                    "Cloud Link: outbound %s frame is %d bytes — over the portal frame budget, the link is at risk",
                    getattr(frame, "type", "?"),
                    len(payload),
                )
            await ws.send_str(payload)

    # -------------------------------------------------------------- the record

    async def _record_connected(self) -> None:
        """Stamp the link as working and clear whatever last broke it."""
        try:
            async with self._session_factory() as session:
                config = await get_config(session)
                config.last_connected_at = _utcnow()
                config.last_error = None
                await session.commit()
        except Exception as e:
            logger.warning("Cloud Link: could not record the connection: %s", e)

    async def _record_error(self, reason: str) -> None:
        """What the settings page shows when the link is not up."""
        try:
            async with self._session_factory() as session:
                config = await get_config(session)
                config.last_error = reason
                await session.commit()
        except Exception as e:
            logger.warning("Cloud Link: could not record '%s': %s", reason, e)

    async def _teardown_revoked(self, reason: str) -> None:
        """Persist the revocation. The caller stops; nothing reconnects.

        Both ways in — a ``hello_err {code:"revoked"}`` and a ``revoke``
        command — end here, so the two halves of one event cannot drift apart.
        The socket is closed by the ``async with`` the caller is inside; this
        function only writes, and swallows a failure to do so, because a
        database that cannot be written to must not turn a revocation into an
        exception that the outer loop would read as "retry".
        """
        logger.warning("Cloud Link: %s — the link is down until this instance is paired again", reason)
        try:
            async with self._session_factory() as session:
                await mark_revoked(session, reason)
        except Exception as e:
            logger.error("Cloud Link: could not persist the revocation: %s", e)
        if self._remote is not None:
            self._remote.close("revoked")
        await self._audit("revoked", reason, direction="down", ok=False)

    async def _audit(self, kind: str, summary: str, direction: str = "up", ok: bool = True) -> None:
        """One audit row, in its own session, failing silently.

        ``direction`` is "up" for things this agent did to the socket and
        "down" for things the portal did to us. A row is the operator's record
        and never a step of the protocol, so a busy or locked database must
        cost the record and not the connection.
        """
        try:
            async with self._session_factory() as session:
                await write_audit(session, direction=direction, kind=kind, summary=summary, ok=ok)
        except Exception as e:
            logger.warning("Cloud Link: could not write the '%s' audit row: %s", kind, e)

    # ------------------------------------------------------------- the backoff

    def _settle(self) -> None:
        """Forget the failed attempts — but only once this link has earned it.

        ⚠️ **The reset belongs here and NOT at ``hello_ok``.** A portal that
        completes the handshake and then drops the socket is a real and boring
        failure mode (a half-deployed instance, a proxy that terminates idle
        upgrades, a load balancer with one bad member). Resetting on the
        handshake would clear the counter on every one of those attempts, so
        the delay would never leave its 1 s base and the agent would spin at
        roughly 1 Hz — a connect audit, a config UPDATE, a full snapshot build
        and a disconnect audit each time, some 170 000 audit rows a day, which
        is the exact stampede the jitter exists to prevent.

        Surviving one heartbeat interval is the cheapest available proof that
        the connection is more than a successful upgrade: a link that dies
        sooner goes on escalating toward the 300 s cap, and a healthy one is
        forgiven at its first heartbeat.
        """
        if self._live_since is None:
            return
        if time.monotonic() - self._live_since >= self._heartbeat_interval_s:
            self._attempt = 0

    def _next_delay(self) -> float:
        """The next reconnect delay, and advance the sequence.

        Doubling from :data:`BACKOFF_BASE_S`, capped at :data:`BACKOFF_CAP_S`,
        then jittered by ±:data:`BACKOFF_JITTER`. The cap is applied *before*
        the jitter so the sequence is the documented one and the spread is a
        property of each delay rather than of the cap.
        """
        raw = min(self._backoff_base_s * (BACKOFF_FACTOR**self._attempt), self._backoff_cap_s)
        self._attempt += 1
        spread = 1.0 + BACKOFF_JITTER * (2.0 * self._rng() - 1.0)
        return max(0.0, raw * spread)

    async def _backoff_sleep(self, stop_event: asyncio.Event) -> None:
        """Wait out the backoff, but never past a stop.

        Waiting on the event rather than sleeping means a shutdown during a
        five-minute backoff returns immediately instead of five minutes later.
        """
        delay = self._next_delay()
        logger.info("Cloud Link: reconnecting in %.1fs", delay)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop_event.wait(), timeout=delay)
