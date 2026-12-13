"""Tests for Virtual Printer MQTT server."""

import ast
import asyncio
import inspect
import socket
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.app.services.virtual_printer.mqtt_server import SimpleMQTTServer


def _build_connect_payload(
    keep_alive: int,
    access_code: str = "deadbeef",
    username: str = "bblp",
    client_id: str = "orca",
) -> bytes:
    """Build an MQTT CONNECT variable-header + payload (without the fixed header).

    Layout matches the parser in ``_handle_connect``:
    proto_name_len(2) + "MQTT"(4) + level(1) + flags(1) + keepalive(2) +
    client_id_len(2) + client_id + username_len(2) + username +
    password_len(2) + password.
    """
    proto = b"MQTT"
    parts = bytearray()
    parts += len(proto).to_bytes(2, "big") + proto
    parts += bytes([0x04, 0xC2])  # protocol level 4 (MQTT 3.1.1), flags: user+pass+clean
    parts += keep_alive.to_bytes(2, "big")
    cid = client_id.encode("utf-8")
    parts += len(cid).to_bytes(2, "big") + cid
    user = username.encode("utf-8")
    parts += len(user).to_bytes(2, "big") + user
    pw = access_code.encode("utf-8")
    parts += len(pw).to_bytes(2, "big") + pw
    return bytes(parts)


def _make_server(serial: str = "01P00A391800001") -> SimpleMQTTServer:
    """Build a SimpleMQTTServer with dummy cert paths (start() is never called)."""
    return SimpleMQTTServer(
        serial=serial,
        access_code="deadbeef",
        cert_path=Path("/tmp/unused.crt"),  # nosec B108
        key_path=Path("/tmp/unused.key"),  # nosec B108
        model="C12",
    )


class TestMQTTServerNoGlobalState:
    """Ensure MQTT server doesn't set global asyncio state."""

    def test_no_global_exception_handler(self):
        """MQTT server must not call set_exception_handler().

        set_exception_handler() is global to the event loop. When multiple
        VP instances run, each would overwrite the previous handler,
        causing lost error context and spurious 'Unhandled exception in
        client_connected_cb' messages.
        """
        source = inspect.getsource(SimpleMQTTServer)
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "set_exception_handler":
                raise AssertionError(
                    "SimpleMQTTServer must not call set_exception_handler(). "
                    "It overwrites the global asyncio exception handler, "
                    "breaking multi-VP setups."
                )


class TestHandlePublishNullTerminatorTolerance:
    """Regression for #927 — OrcaSlicer Linux appends \\x00 to MQTT payloads."""

    def test_handle_publish_tolerates_null_terminated_payload(self):
        """The handler must parse and respond rather than silently dropping.

        Real bytes captured from a #927 support log: the JSON ends with an
        extra \\x00 that strict json.loads rejects. Before this fix, every
        pushall/get_version/project_file from OrcaSlicer on Linux was
        discarded with no log line.
        """
        server = _make_server(serial="01P00A391800001")
        server._client_serials["c1"] = server.serial

        writer = MagicMock()
        writer.write = MagicMock()
        writer.drain = AsyncMock()
        server._own_code_connections.add(writer)  # signed in with the virtual printer's own code

        topic = "device/01P00A391800001/request"
        topic_bytes = topic.encode("utf-8")
        message_bytes = b'{"pushing":{"command":"pushall","sequence_id":"7"}}\x00'
        payload = len(topic_bytes).to_bytes(2, "big") + topic_bytes + message_bytes

        asyncio.run(server._handle_publish(0x30, payload, writer, "c1"))

        all_bytes = b"".join(call.args[0] for call in writer.write.call_args_list)
        assert b"device/01P00A391800001/report" in all_bytes
        assert b'"command": "push_status"' in all_bytes


class TestStalePrepareReporting:
    """A ``PREPARE`` left by a ``project_file`` whose upload never completed
    must not advertise the VP as busy forever. BambuStudio and OrcaSlicer both
    map gcode_state → print_status and treat PREPARE as in-printing, so a stale
    PREPARE makes every pre-flight read "busy with another print job"."""

    def test_reported_state_downgrades_stale_prepare_to_idle(self):
        server = _make_server()
        server._gcode_state = "PREPARE"
        assert server._active_uploads == 0
        assert server._reported_gcode_state() == "IDLE"

    def test_reported_state_keeps_prepare_during_active_upload(self):
        server = _make_server()
        server._gcode_state = "PREPARE"
        server.upload_started()
        assert server._reported_gcode_state() == "PREPARE"
        # Once the upload ends (success or failure) the leftover PREPARE is stale.
        server.upload_finished()
        assert server._reported_gcode_state() == "IDLE"

    def test_upload_counter_never_goes_negative(self):
        server = _make_server()
        server.upload_finished()
        assert server._active_uploads == 0
        # And two concurrent uploads need both ends before we report idle.
        server.upload_started()
        server.upload_started()
        server._gcode_state = "PREPARE"
        server.upload_finished()
        assert server._reported_gcode_state() == "PREPARE"
        server.upload_finished()
        assert server._reported_gcode_state() == "IDLE"

    def test_non_prepare_states_pass_through(self):
        server = _make_server()
        for st in ("IDLE", "FINISH", "RUNNING", "FAILED"):
            server._gcode_state = st
            assert server._reported_gcode_state() == st

    def test_resolve_stale_prepare_clears_to_idle(self):
        server = _make_server()
        server._gcode_state = "PREPARE"
        server._current_file = "x.3mf"
        server._prepare_percent = "0"
        server.resolve_stale_prepare()
        assert server._gcode_state == "IDLE"
        assert server._current_file == ""
        # Non-PREPARE states are left untouched.
        server._gcode_state = "FINISH"
        server.resolve_stale_prepare()
        assert server._gcode_state == "FINISH"

    def test_status_push_advertises_idle_for_stale_prepare(self):
        """End-to-end: the actual push_status bytes carry IDLE, not PREPARE."""
        server = _make_server()
        server._gcode_state = "PREPARE"  # no upload in flight

        writer = MagicMock()
        writer.write = MagicMock()
        writer.drain = AsyncMock()

        asyncio.run(server._send_status_report(writer, serial=server.serial))

        pushed = b"".join(call.args[0] for call in writer.write.call_args_list)
        assert b'"gcode_state": "IDLE"' in pushed
        assert b'"gcode_state": "PREPARE"' not in pushed

    def test_recent_prepare_within_grace_reports_prepare(self):
        """The window between project_file and the FTP STOR: PREPARE is live."""
        import time

        server = _make_server()
        server._gcode_state = "PREPARE"
        server._prepare_set_monotonic = time.monotonic()  # just now, no upload yet
        assert server._active_uploads == 0
        assert server._reported_gcode_state() == "PREPARE"

    def test_prepare_past_grace_reports_idle(self):
        """A project_file with no upload after the grace elapses is stale → IDLE."""
        import time

        from backend.app.services.virtual_printer.mqtt_server import PREPARE_GRACE_SECONDS

        server = _make_server()
        server._gcode_state = "PREPARE"
        server._prepare_set_monotonic = time.monotonic() - (PREPARE_GRACE_SECONDS + 60)
        assert server._reported_gcode_state() == "IDLE"

    def test_project_file_response_stamps_prepare_and_reports_prepare(self):
        """``project_file`` sets PREPARE and stamps the grace clock, so the gap
        before the upload starts reports PREPARE rather than a premature IDLE."""
        server = _make_server()
        writer = MagicMock()
        writer.write = MagicMock()
        writer.drain = AsyncMock()

        asyncio.run(server._send_print_response(writer, "1", "foo.3mf"))

        assert server._gcode_state == "PREPARE"
        assert server._active_uploads == 0
        assert server._reported_gcode_state() == "PREPARE"  # within grace


class TestAuthRateLimit:
    """The per-IP brute-force guard (upstream Bambuddy v0.2.4.5), one count for every VP (#1430)."""

    def test_under_limit_admits(self):
        from backend.app.services.virtual_printer.sign_in_limit import MAX_ATTEMPTS, SignInLimiter

        limiter = SignInLimiter()
        for _ in range(MAX_ATTEMPTS - 1):
            assert limiter.admit("1.2.3.4") is True
        assert limiter.is_limited("1.2.3.4") is False

    def test_at_limit_refuses_without_counting(self):
        from backend.app.services.virtual_printer.sign_in_limit import MAX_ATTEMPTS, SignInLimiter

        limiter = SignInLimiter()
        for _ in range(MAX_ATTEMPTS):
            assert limiter.admit("1.2.3.4") is True
        assert limiter.admit("1.2.3.4") is False
        assert len(limiter._attempts["1.2.3.4"]) == MAX_ATTEMPTS

    def test_window_recovery_prunes_stale_attempts(self):
        import time

        from backend.app.services.virtual_printer.sign_in_limit import MAX_ATTEMPTS, WINDOW_SECONDS, SignInLimiter

        limiter = SignInLimiter()
        # All attempts older than the window → pruned, no longer limited.
        limiter._attempts["1.2.3.4"] = [time.monotonic() - (WINDOW_SECONDS + 5)] * MAX_ATTEMPTS
        assert limiter.is_limited("1.2.3.4") is False
        assert "1.2.3.4" not in limiter._attempts  # the map stays bounded

    def test_attempts_are_per_ip(self):
        from backend.app.services.virtual_printer.sign_in_limit import MAX_ATTEMPTS, SignInLimiter

        limiter = SignInLimiter()
        for _ in range(MAX_ATTEMPTS):
            limiter.admit("1.1.1.1")
        assert limiter.is_limited("1.1.1.1") is True
        assert limiter.is_limited("2.2.2.2") is False

    def test_a_success_takes_back_only_its_own_attempt(self):
        """A person with a code of their own must not get four fresh guesses after each sign-in."""
        from backend.app.services.virtual_printer.sign_in_limit import MAX_ATTEMPTS, SignInLimiter

        limiter = SignInLimiter()
        for _ in range(MAX_ATTEMPTS - 1):
            limiter.admit("1.2.3.4")  # four failures
        assert limiter.admit("1.2.3.4") is True  # the fifth succeeds ...
        limiter.release("1.2.3.4")  # ... and takes back that attempt only
        assert len(limiter._attempts["1.2.3.4"]) == MAX_ATTEMPTS - 1
        assert limiter.admit("1.2.3.4") is True
        assert limiter.admit("1.2.3.4") is False

    def test_every_vp_server_counts_in_one_place(self):
        """FTP and MQTT of every virtual printer share the process's limiter by default."""
        from backend.app.services.virtual_printer.ftp_server import VirtualPrinterFTPServer
        from backend.app.services.virtual_printer.sign_in_limit import SIGN_IN_LIMIT

        assert _make_server()._limiter is SIGN_IN_LIMIT
        assert _make_server(serial="01P00A391800002")._limiter is SIGN_IN_LIMIT
        ftp = VirtualPrinterFTPServer(
            upload_dir=Path("/tmp/unused"),  # nosec B108
            access_code="deadbeef",
            cert_path=Path("/tmp/unused.crt"),  # nosec B108
            key_path=Path("/tmp/unused.key"),  # nosec B108
        )
        assert ftp.limiter is None  # its sessions then take SIGN_IN_LIMIT
        from backend.app.services.virtual_printer.ftp_server import FTPSession

        session = FTPSession(
            reader=MagicMock(),
            writer=MagicMock(),
            upload_dir=Path("/tmp/unused"),  # nosec B108
            access_code="deadbeef",
            ssl_context=MagicMock(),
            on_file_received=None,
        )
        assert session.limiter is SIGN_IN_LIMIT

    @pytest.mark.asyncio
    async def test_a_limited_address_is_refused_even_with_the_right_code(self):
        from backend.app.services.virtual_printer.sign_in_limit import MAX_ATTEMPTS, SignInLimiter

        limiter = SignInLimiter()
        for _ in range(MAX_ATTEMPTS):
            limiter.admit("1.2.3.4")
        server = SimpleMQTTServer(
            serial="01P00A391800001",
            access_code="deadbeef",
            cert_path=Path("/tmp/unused.crt"),  # nosec B108
            key_path=Path("/tmp/unused.key"),  # nosec B108
            model="C12",
            limiter=limiter,
        )
        server._running = True
        reader = asyncio.StreamReader()
        payload = _build_connect_payload(keep_alive=60)
        reader.feed_data(bytes([0x10, len(payload)]) + payload)
        writer = MagicMock()
        writer.write = MagicMock()
        writer.drain = AsyncMock()
        writer.close = MagicMock()
        writer.wait_closed = AsyncMock()
        writer.get_extra_info = MagicMock(side_effect=lambda name: ("1.2.3.4", 1) if name == "peername" else None)
        server._send_status_report = AsyncMock()

        await asyncio.wait_for(server._handle_client(reader, writer), timeout=5)

        writer.write.assert_any_call(bytes([0x20, 0x02, 0x00, 0x05]))
        server._send_status_report.assert_not_awaited()


class TestPendingRequestRouting:
    """Per-slicer response routing (upstream Bambuddy v0.2.4.5)."""

    def test_record_captures_seq_from_nested_block(self):
        server = _make_server()
        server._record_pending_request({"print": {"sequence_id": "42", "command": "x"}}, "clientA")
        assert server._pending_requests == {"42": "clientA"}

    def test_lookup_routes_to_originating_client_and_pops(self):
        import json

        server = _make_server()
        server._record_pending_request({"info": {"sequence_id": "7"}}, "clientA")
        payload = json.dumps({"info": {"sequence_id": "7", "result": "ok"}}).encode()
        assert server._lookup_pending_request_client(payload) == "clientA"
        # One-shot: the entry is popped so a later push falls through to broadcast.
        assert server._lookup_pending_request_client(payload) is None

    def test_fifo_eviction_at_cap(self):
        from backend.app.services.virtual_printer.mqtt_server import _PENDING_REQUEST_MAX_ENTRIES

        server = _make_server()
        for i in range(_PENDING_REQUEST_MAX_ENTRIES + 10):
            server._record_pending_request({"print": {"sequence_id": str(i)}}, f"c{i}")
        assert len(server._pending_requests) == _PENDING_REQUEST_MAX_ENTRIES
        # The oldest keys were evicted; the newest survive.
        assert "0" not in server._pending_requests
        assert str(_PENDING_REQUEST_MAX_ENTRIES + 9) in server._pending_requests

    def test_malformed_payload_falls_back_to_broadcast(self):
        server = _make_server()
        assert server._lookup_pending_request_client(b"not json{{{") is None

    def test_unrecorded_seq_falls_back_to_broadcast(self):
        import json

        server = _make_server()
        payload = json.dumps({"print": {"sequence_id": "999"}}).encode()
        assert server._lookup_pending_request_client(payload) is None


class TestHandleClientIdleConnection:
    """``_handle_client`` must NOT close idle authenticated clients on a
    keepalive boundary (#1548 round 2).

    Round 1 shipped the keepalive parser + 1.5× read timeout per MQTT spec
    §4.4. The reporter then confirmed that the same OrcaSlicer install which
    stays connected to a real Bambu P1S indefinitely was being disconnected
    at exactly ``keep_alive × 1.5`` — pcap showed Orca sends zero MQTT packets
    after the initial burst (no PINGREQ at all). Real Bambu firmware does not
    enforce §4.4; we now match that and rely on TCP keepalive (SO_KEEPALIVE)
    for dead-connection detection.
    """

    @pytest.mark.asyncio
    async def test_idle_client_stays_open_past_one_and_a_half_times_keepalive(self):
        """Round-2 regression guard: a client negotiates keepalive=2 and then
        sits idle. Round 1 would have closed at ~3 s (1.5×). Now the handler
        must still be running well past that boundary — the only thing that
        ends the loop is a DISCONNECT, peer close, or server shutdown."""
        server = _make_server()
        server._running = True

        reader = asyncio.StreamReader()
        connect_payload = _build_connect_payload(keep_alive=2)
        rl = len(connect_payload)
        assert rl < 128
        reader.feed_data(bytes([0x10, rl]) + connect_payload)

        writer = MagicMock()
        writer.write = MagicMock()
        writer.drain = AsyncMock()
        writer.close = MagicMock()
        writer.wait_closed = AsyncMock()
        writer.get_extra_info = MagicMock(side_effect=lambda name: ("1.2.3.4", 12345) if name == "peername" else None)
        server._send_status_report = AsyncMock()

        task = asyncio.create_task(server._handle_client(reader, writer))

        # 4 s is well past round-1's 3 s (1.5×2) timeout and any conceivable
        # async-scheduler drift.
        await asyncio.sleep(4.0)

        assert not task.done(), "handler must still be waiting on idle reader"
        assert not writer.close.called, "connection must not be closed by keepalive timeout"

        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    @pytest.mark.asyncio
    async def test_so_keepalive_set_on_socket_after_connect(self):
        """The application-level read timeout was removed; TCP keepalive
        replaces it for dead-connection detection. Verify the handler sets
        SO_KEEPALIVE on the underlying socket the moment auth succeeds."""
        server = _make_server()
        server._running = True

        reader = asyncio.StreamReader()
        connect_payload = _build_connect_payload(keep_alive=60)
        rl = len(connect_payload)
        assert rl < 128
        reader.feed_data(bytes([0x10, rl]) + connect_payload)

        sock = MagicMock()
        writer = MagicMock()
        writer.write = MagicMock()
        writer.drain = AsyncMock()
        writer.close = MagicMock()
        writer.wait_closed = AsyncMock()

        def _get_extra_info(name):
            if name == "socket":
                return sock
            if name == "peername":
                return ("1.2.3.4", 12345)
            return None

        writer.get_extra_info = MagicMock(side_effect=_get_extra_info)
        server._send_status_report = AsyncMock()

        task = asyncio.create_task(server._handle_client(reader, writer))
        await asyncio.sleep(0.2)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

        sock.setsockopt.assert_any_call(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)


class TestSendPublishDrainTimeoutEviction:
    """#1872: a slicer client that stops draining (e.g. macOS sleeps the
    machine mid-session) used to keep its writer in `self._clients` for
    hours — drain timed out at DEBUG, returned silently, and the push loop
    kept spending 5 s per iteration on the zombie until SO_KEEPALIVE
    detected the dead peer.

    `_publish_to_report` now closes the writer and raises
    `BrokenPipeError` on drain timeout so the push loop's existing
    `except OSError` branch evicts the client on the same tick.
    """

    @pytest.mark.asyncio
    async def test_drain_timeout_raises_broken_pipe_and_closes_writer(self):
        """The core contract — drain > 5 s must raise BrokenPipeError AND
        close the writer, not swallow the timeout."""
        server = _make_server()

        # Writer whose drain never completes — asyncio.wait_for should
        # hit its 5 s ceiling. Use an unresolved future so the coroutine
        # returned by drain() blocks indefinitely.
        writer = MagicMock()
        writer.write = MagicMock(return_value=None)
        never = asyncio.Future()  # deliberately never resolved
        writer.drain = MagicMock(return_value=never)
        writer.close = MagicMock()

        # Patch wait_for to raise TimeoutError immediately instead of
        # actually waiting 5 s — we're testing our handler, not asyncio.
        with pytest.MonkeyPatch.context() as mp:

            async def fake_wait_for(coro, timeout):
                # Cancel the pending drain future so it doesn't leak.
                if not never.done():
                    never.cancel()
                raise TimeoutError()

            mp.setattr(asyncio, "wait_for", fake_wait_for)

            with pytest.raises(BrokenPipeError, match="drain timeout"):
                await server._publish_to_report(writer, {"x": 1}, serial="01P00A391800001")

        writer.close.assert_called_once()

    @pytest.mark.asyncio
    async def test_drain_timeout_still_closes_writer_when_close_fails(self):
        """Best-effort close: if the writer is already broken and
        `.close()` raises, `_publish_to_report` must still raise
        BrokenPipeError so the push loop evicts the client. Silent
        swallowing here would put us right back to the #1872 zombie."""
        server = _make_server()

        writer = MagicMock()
        writer.write = MagicMock(return_value=None)
        never = asyncio.Future()
        writer.drain = MagicMock(return_value=never)
        writer.close = MagicMock(side_effect=OSError("already broken"))

        with pytest.MonkeyPatch.context() as mp:

            async def fake_wait_for(coro, timeout):
                if not never.done():
                    never.cancel()
                raise TimeoutError()

            mp.setattr(asyncio, "wait_for", fake_wait_for)

            with pytest.raises(BrokenPipeError):
                await server._publish_to_report(writer, {"x": 1}, serial="01P00A391800001")


class TestHandleClientTCPKeepaliveTuning:
    """#1872: without tightening Linux TCP keepalive knobs, dead-peer
    detection defaults to ~2 h. A macOS sleep leaves the pre-sleep socket
    in `self._clients` until then. Tighten to detect within ~2 min.
    """

    def test_handle_client_source_names_the_tuning_constants(self):
        """The tuning code needs the three TCP_KEEP* constants to be
        referenced by name so a socket-module regression / a stripped-down
        platform can be diagnosed from a support bundle. Inspecting the
        source keeps this pinned without spinning up a real socket in
        the unit test (that's covered separately by integration)."""
        source = inspect.getsource(SimpleMQTTServer._owned_handle_client)
        for name in ("TCP_KEEPIDLE", "TCP_KEEPINTVL", "TCP_KEEPCNT"):
            assert name in source, (
                f"_handle_client must reference {name} so the Linux "
                "keepalive schedule is tightened (#1872). Without this "
                "a macOS sleep leaves the pre-sleep socket in _clients "
                "for ~2 h until the default SO_KEEPALIVE probes fire."
            )
