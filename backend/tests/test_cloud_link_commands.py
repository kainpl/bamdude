"""Cloud Link downlink — what the portal is allowed to ask this farm to do.

This is the half of the link where the portal talks and the farm listens, so
the tests here are less about shapes than about refusal. The central threat in
the spec (§5) is a compromised portal: whatever it sends, the agent may only do
one of the handful of things a BamDude release was built with. That is why
``ALLOWED_COMMANDS`` is a literal in the module and why the tests below spend
more lines on the names that are NOT in it than on the ones that are.

Three structural facts the tests pin, because they are invisible in a passing
happy path:

* **A result answers exactly one request.** ``re`` carries the ``cmd`` frame's
  id and the result carries a fresh id of its own. Reusing the request's id, or
  forgetting ``re``, both leave the portal unable to match an answer — and both
  would pass a test that only looked at ``ok``.
* **The dispatcher decides, the client loop acts.** ``resync`` and ``revoke``
  return a post-action instead of doing the work, so the ``cmd_result`` is on
  the wire before the socket is torn down. A dispatcher that revoked in place
  would answer a portal it had already disconnected from.
* **A refusal leaves no work behind it.** ``camera_snapshot`` is the first
  command whose post-action carries portal-supplied data, so "``ok=False``" and
  "nothing queued" became two separate claims. Both are asserted on every bad
  shape below: a handler that refused the request and still handed back a
  ``PostAction`` would upload to an address it had just called unusable.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.models.cloud_link import CloudLinkAudit
from backend.app.services.cloud_link import commands
from backend.app.services.cloud_link.client import AGENT_CAPABILITIES
from backend.app.services.cloud_link.commands import (
    ALLOWED_COMMANDS,
    CommandContext,
    PostAction,
    dispatch,
)
from backend.app.services.cloud_link.remote_ops import REMOTE_OPS
from backend.app.services.cloud_link.schemas import Cmd, CmdData, make_frame
from backend.app.services.cloud_link.uplink import Uplink

# ---------------------------------------------------------------- the fixtures


def cmd_frame(name: str, args: dict | None = None, frame_id: str = "cmd-1") -> Cmd:
    """One downlink ``cmd`` frame, as the reader in the client loop parses it."""
    return Cmd(
        v=1,
        id=frame_id,
        ts="2026-08-24T12:00:00Z",
        type="cmd",
        data=CmdData(cmd=name, args=args or {}),
    )


@pytest.fixture
def session_factory(test_engine):
    """The same shape ``core/database.async_session`` has — the dispatcher opens
    its own session per audit row and owns closing it."""
    return async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)


@pytest.fixture
def ctx(session_factory) -> CommandContext:
    return CommandContext(session_factory=session_factory, uplink=Uplink())


async def audit_rows(session_factory) -> list[CloudLinkAudit]:
    async with session_factory() as session:
        return list((await session.execute(select(CloudLinkAudit).order_by(CloudLinkAudit.id))).scalars())


# ---------------------------------------------------------------- the allowlist


def test_the_allowlist_is_the_commands_this_release_was_built_with():
    """The literal is the security artifact.

    Spec §5: the allowlist is hardcoded in the release, never configurable over
    the channel. Anything that made this set grow at runtime — a settings row, a
    field in ``hello_ok``, an entry in ``args`` — would hand a compromised
    portal the ability to widen its own reach, which is the one thing the typed
    envelope exists to prevent.

    ⚠️ Growing this literal in a release is the *sanctioned* mechanism and this
    assertion is the review gate for it: a new name here has to be argued for
    in a diff, which is exactly what "hardcoded" was ever meant to buy.
    """
    assert set(ALLOWED_COMMANDS) == {
        "ping",
        "resync",
        "revoke",
        "camera_snapshot",
        "tunnel_open",
        "remote_rules",
        "tunnel_close",
    }


def test_the_handler_table_is_exactly_the_allowlist():
    """Drift guard: the set a reader audits and the table that runs are one.

    A name in the allowlist with no handler would be a command that is
    *permitted* and does nothing; a handler outside the allowlist would be a
    command that runs without ever having been listed.
    """
    assert set(commands._HANDLERS) == set(ALLOWED_COMMANDS)


# ------------------------------------------------------------------- the three


async def test_ping_answers_pong_and_asks_for_nothing(ctx, session_factory):
    result, post = await dispatch(cmd_frame("ping"), ctx)

    assert result.data.ok is True
    assert result.data.payload == {"pong": True}
    assert result.data.error is None
    assert post is None
    assert await audit_rows(session_factory) == [], "a liveness probe is not a notable event"


async def test_resync_asks_the_loop_for_a_fresh_snapshot(ctx, session_factory):
    """The dispatcher does NOT build the snapshot.

    Building it here would put a full database read on the reader task and send
    the snapshot before the ``cmd_result`` that acknowledges the request. The
    post-action hands both decisions to the client loop, which is the only place
    that knows how to write to the socket.
    """
    result, post = await dispatch(cmd_frame("resync"), ctx)

    assert result.data.ok is True
    assert result.data.payload is None
    assert post == PostAction("send_snapshot")
    assert post.data == {}, "a snapshot is built from live state – there is nothing to carry"
    assert await audit_rows(session_factory) == [], "a resync is routine – the snapshot that follows is the record"


async def test_revoke_is_acknowledged_then_torn_down(ctx, session_factory):
    """``ok=True`` on a command that ends the link.

    ``ok`` reports whether the agent accepted the instruction, not whether the
    link survived it. Answering ``false`` would tell the portal the revoke
    failed and invite it to retry against a farm that had already unlinked.
    """
    result, post = await dispatch(cmd_frame("revoke"), ctx)

    assert result.data.ok is True
    assert post == PostAction("teardown_revoked")

    rows = await audit_rows(session_factory)
    assert len(rows) == 1
    assert rows[0].direction == "down"
    assert rows[0].kind == "cmd:revoke"
    assert rows[0].ok is True
    assert rows[0].summary, "the operator's only record of who ended the link"


async def test_camera_snapshot_hands_the_upload_to_the_client_loop(ctx, session_factory):
    """The dispatcher validates and delegates — it never touches a camera.

    Grabbing the frame here would block the reader task on a camera that is
    slow, unreachable or mid-reconnect, and it would do so *before* the
    ``cmd_result`` the portal is waiting for. The post-action carries the two
    arguments forward so the client loop, which owns the socket, runs the work
    after the answer is on the wire.
    """
    result, post = await dispatch(
        cmd_frame("camera_snapshot", args={"printer_id": "7", "upload_url": "https://portal.test/put/abc"}),
        ctx,
    )

    assert result.data.ok is True
    assert result.data.error is None
    assert post == PostAction("upload_snapshot", {"printer_id": "7", "upload_url": "https://portal.test/put/abc"})
    assert await audit_rows(session_factory) == [], (
        "the upload audits its own outcome – a row here would claim success before anything was captured"
    )


async def test_camera_snapshot_carries_the_arguments_verbatim(ctx):
    """No normalising, no coercion, no defaults.

    ``printer_id`` is a string because that is what the contract calls a
    printer (``UplinkPrinter.id``), and ``upload_url`` is the portal's own
    one-shot URL. Reshaping either here would put a second, weaker opinion
    about them between the portal and the code that has to use them.
    """
    args = {"printer_id": "0042", "upload_url": "https://portal.test/put/abc?sig=%2Fx#frag"}

    _result, post = await dispatch(cmd_frame("camera_snapshot", args=dict(args)), ctx)

    assert post.data == args


@pytest.mark.parametrize(
    "args",
    [
        pytest.param({}, id="nothing at all"),
        pytest.param({"upload_url": "https://portal.test/put/abc"}, id="no printer"),
        pytest.param({"printer_id": "7"}, id="no url"),
        pytest.param({"printer_id": "", "upload_url": "https://portal.test/put/abc"}, id="empty printer"),
        pytest.param({"printer_id": "7", "upload_url": ""}, id="empty url"),
        pytest.param({"printer_id": 7, "upload_url": "https://portal.test/put/abc"}, id="printer as a number"),
        pytest.param({"printer_id": None, "upload_url": "https://portal.test/put/abc"}, id="printer as null"),
        pytest.param({"printer_id": "7", "upload_url": ["https://portal.test"]}, id="url as a list"),
        pytest.param({"printer_id": ["7"], "upload_url": {"href": "x"}}, id="both the wrong shape"),
    ],
)
async def test_camera_snapshot_refuses_arguments_it_cannot_use(ctx, session_factory, args):
    """``bad_args`` is refused at the door, with nothing queued behind it.

    The post-action is what makes the client loop act, so an unusable command
    must not produce one: a handler that answered ``ok=False`` and still handed
    back work would have the agent uploading to whatever the portal put in
    ``upload_url`` while telling it the request was rejected.
    """
    result, post = await dispatch(cmd_frame("camera_snapshot", args=args), ctx)

    assert result.data.ok is False
    assert result.data.error == "bad_args"
    assert post is None, "a refused command must leave no work behind it"

    rows = await audit_rows(session_factory)
    assert len(rows) == 1
    assert rows[0].direction == "down"
    assert rows[0].kind == "cmd:camera_snapshot"
    assert rows[0].ok is False


async def test_a_refused_camera_snapshot_says_nothing_the_portal_did_not_ask(ctx):
    """``bad_args`` and no payload — the contract's ``.optional()`` rule again."""
    result, _post = await dispatch(cmd_frame("camera_snapshot", args={}), ctx)

    assert make_frame(result)["data"] == {"ok": False, "error": "bad_args"}


# -------------------------------------------------------------- the remote ops


def test_capabilities_are_within_the_release_pinned_reach():
    """The ``hello`` claim never outruns what the agent can actually run.

    ``AGENT_CAPABILITIES`` is announced to the portal; ``ALLOWED_COMMANDS`` and
    ``REMOTE_OPS`` are the two release-pinned sets ``dispatch`` will actually
    route a name to. A capability outside their union would be a button the
    portal can offer that fails the moment somebody clicks it.
    """
    assert set(AGENT_CAPABILITIES) <= (ALLOWED_COMMANDS | set(REMOTE_OPS))


async def test_dispatch_routes_a_remote_op(ctx):
    """A name in ``REMOTE_OPS`` — not the built-in allowlist — still gets a
    correlated ``cmd_result``, via :func:`~backend.app.services.cloud_link.
    remote_ops.dispatch_remote_op` rather than the ``_HANDLERS`` table."""
    frame = cmd_frame("inventory.list_spools", {})

    result, post = await dispatch(frame, ctx)

    assert result.type == "cmd_result" and post is None
    assert result.re == frame.id, "correlated to the request it answers"
    assert result.data.ok is True


async def test_dispatch_still_refuses_an_unknown_name(ctx):
    """A name that is in neither ``ALLOWED_COMMANDS`` nor ``REMOTE_OPS`` falls
    all the way through to the same refusal an unrecognised built-in gets —
    the extra lookup does not turn a miss into anything but ``unknown_command``.
    """
    result, post = await dispatch(cmd_frame("inventory.nope"), ctx)

    assert result.data.ok is False
    assert result.data.error == "unknown_command"
    assert post is None


# ----------------------------------------------------------------- the refusals


async def test_an_unknown_command_is_refused(ctx, session_factory):
    result, post = await dispatch(cmd_frame("reboot_printer"), ctx)

    assert result.data.ok is False
    assert result.data.error == "unknown_command"
    assert result.data.payload is None
    assert post is None, "a refusal changes nothing about this farm"

    rows = await audit_rows(session_factory)
    assert len(rows) == 1
    assert rows[0].direction == "down"
    assert rows[0].kind == "cmd:unknown"
    assert rows[0].ok is False, "the audit's ok is the outcome, and this one was refused"
    assert "reboot_printer" in rows[0].summary, "the operator needs to know WHAT was attempted"


async def test_arguments_cannot_talk_the_dispatcher_into_a_command(ctx):
    """``args`` is data for a handler, never part of choosing one.

    The name is matched against the allowlist and nothing else is consulted —
    no flag, no capability the portal claims, no override in the payload.
    """
    result, post = await dispatch(cmd_frame("reboot_printer", args={"allow": True, "cmd": "ping", "force": "yes"}), ctx)

    assert result.data.ok is False
    assert result.data.error == "unknown_command"
    assert post is None


async def test_the_allowlist_is_matched_exactly(ctx):
    """No case folding, no trimming, no aliases.

    Normalising the name would silently add spellings nobody listed, and the
    set of things a compromised portal may say would stop being the set a
    reader can see in the module.
    """
    for near_miss in ("Ping", "PING", " ping", "ping ", "ping\n", "re-sync", ""):
        result, post = await dispatch(cmd_frame(near_miss), ctx)
        assert result.data.ok is False, f"{near_miss!r} is not on the allowlist"
        assert result.data.error == "unknown_command"
        assert post is None


async def test_a_hostile_command_name_cannot_flood_the_audit(ctx, session_factory):
    """The summary is bounded before it reaches the row.

    ``summary`` is TEXT, so an unbounded name is not a database error — it is a
    megabyte of attacker-chosen text in the table an operator reads, once per
    frame, for as long as the retention window holds it.
    """
    result, _post = await dispatch(cmd_frame("x" * 10_000), ctx)

    assert result.data.error == "unknown_command"
    rows = await audit_rows(session_factory)
    assert len(rows) == 1
    assert len(rows[0].summary) < 200


async def test_control_characters_in_a_name_do_not_reach_the_audit_verbatim(ctx, session_factory):
    """A name with newlines would forge extra lines in a log or a CSV export."""
    await dispatch(cmd_frame("reboot\nOK: everything is fine"), ctx)

    rows = await audit_rows(session_factory)
    assert "\n" not in rows[0].summary


# ---------------------------------------------------------------- the envelope


@pytest.mark.parametrize("name", ["ping", "resync", "revoke", "camera_snapshot", "reboot_printer"])
async def test_every_result_answers_the_frame_it_was_given(ctx, name):
    frame = cmd_frame(name, frame_id=f"portal-{name}-42")

    result, _post = await dispatch(frame, ctx)

    assert result.re == frame.id
    assert result.type == "cmd_result"
    assert result.v == 1
    assert result.id and result.id != frame.id, "a result is its own frame, with its own id"
    assert result.ts, "stamped by the agent, not copied from the request"


async def test_two_results_do_not_share_an_id(ctx):
    first, _ = await dispatch(cmd_frame("ping", frame_id="a"), ctx)
    second, _ = await dispatch(cmd_frame("ping", frame_id="b"), ctx)

    assert first.id != second.id


async def test_a_result_serializes_without_the_keys_it_has_nothing_to_say_about(ctx):
    """``error`` and ``payload`` are zod ``.optional()`` — absent, never null.

    Pinned here as well as in the contract tests because this is the only place
    that builds a ``cmd_result``: a handler that filled ``error=None`` on the
    happy path would put an explicit null on the wire and be rejected by the
    portal's parser.
    """
    ok_result, _ = await dispatch(cmd_frame("resync"), ctx)
    refused, _ = await dispatch(cmd_frame("nope"), ctx)

    assert make_frame(ok_result)["data"] == {"ok": True}
    assert make_frame(refused)["data"] == {"ok": False, "error": "unknown_command"}

    ping_result, _ = await dispatch(cmd_frame("ping"), ctx)
    assert make_frame(ping_result)["data"] == {"ok": True, "payload": {"pong": True}}


# -------------------------------------------------------------------- the audit


async def test_each_audit_row_gets_its_own_session(ctx, monkeypatch):
    """Carry-over ruling: an audit on a failure path needs a fresh session.

    A session that has already seen a failed statement raises
    ``PendingRollbackError`` on the next commit, so a shared one would lose the
    row exactly when the row matters most. The context therefore carries a
    factory and never a session.
    """
    seen: list[AsyncSession] = []

    async def capturing_write_audit(session, *args, **kwargs):
        seen.append(session)

    monkeypatch.setattr(commands, "write_audit", capturing_write_audit)

    await dispatch(cmd_frame("revoke"), ctx)
    await dispatch(cmd_frame("revoke"), ctx)

    assert len(seen) == 2
    assert seen[0] is not seen[1]


async def test_a_failing_audit_write_does_not_break_dispatch(ctx, monkeypatch):
    """The portal still gets its answer.

    Losing the record of a revoke is bad; leaving the portal without a
    ``cmd_result`` and the link half torn down is worse.
    """

    async def exploding_write_audit(*args, **kwargs):
        raise RuntimeError("audit table is gone")

    monkeypatch.setattr(commands, "write_audit", exploding_write_audit)

    result, post = await dispatch(cmd_frame("revoke"), ctx)

    assert result.data.ok is True
    assert post == PostAction("teardown_revoked")


async def test_an_unreachable_database_does_not_break_dispatch():
    """Same guarantee one layer out — the session never even opens."""

    def exploding_factory():
        raise RuntimeError("no database today")

    ctx = CommandContext(session_factory=exploding_factory, uplink=Uplink())

    result, post = await dispatch(cmd_frame("reboot_printer"), ctx)

    assert result.data.ok is False
    assert result.data.error == "unknown_command"
    assert post is None


# ------------------------------------------------------- the access from afar

OPEN = {"token": "the-key", "host": "abc.bamdude.farm", "actions": {"files": "view"}, "seconds_left": 60, "term": None}


class Access:
    """``RemoteAccess`` narrowed to what the commands ask of it."""

    def __init__(self, refusal=None):
        self.refusal = refusal
        self.asked = []

    async def open(self, order):
        self.asked.append(("open", order.key, order.host, order.actions, order.seconds_left))
        return self.refusal

    def take_rules(self, actions, seconds_left, term):
        self.asked.append(("rules", actions, seconds_left, term))
        return self.refusal

    def close(self, reason):
        self.asked.append(("close", reason))


def remote_ctx(session_factory, refusal=None) -> CommandContext:
    return CommandContext(session_factory=session_factory, uplink=Uplink(), remote=Access(refusal))


async def test_the_three_commands_reach_the_owner_of_the_access(session_factory):
    ctx = remote_ctx(session_factory)
    for name, args in (
        ("tunnel_open", OPEN),
        ("remote_rules", {"actions": {"files": "full"}, "seconds_left": None}),
        ("tunnel_close", {"reason": "package_ended"}),
    ):
        result, post = await dispatch(cmd_frame(name, args), ctx)
        assert (result.data.ok, result.data.error, post) == (True, None, None)
    assert ctx.remote.asked == [
        ("open", "the-key", "abc.bamdude.farm", {"files": "view"}, 60.0),
        ("rules", {"files": "full"}, None, None),
        ("close", "package_ended"),
    ]
    rows = await audit_rows(session_factory)
    assert [(row.kind, row.ok) for row in rows] == [("cmd:remote_access", True)] * 3
    assert "abc.bamdude.farm" in rows[0].summary
    assert "the-key" not in " ".join(row.summary for row in rows)


@pytest.mark.parametrize("name", ["tunnel_open", "remote_rules"])
async def test_what_the_access_refuses_is_the_portals_answer(session_factory, name):
    ctx = remote_ctx(session_factory, "remote_off")
    result, _ = await dispatch(cmd_frame(name, OPEN), ctx)
    assert (result.data.ok, result.data.error) == (False, "remote_off")
    (row,) = await audit_rows(session_factory)
    assert not row.ok and "remote_off" in row.summary


@pytest.mark.parametrize("name", ["tunnel_open", "remote_rules"])
async def test_unusable_arguments_reach_nobody(session_factory, name):
    ctx = remote_ctx(session_factory)
    result, _ = await dispatch(cmd_frame(name, {**OPEN, "actions": "the-key"}), ctx)
    assert (result.data.ok, result.data.error) == (False, "bad_args")
    assert ctx.remote.asked == []
    (row,) = await audit_rows(session_factory)
    assert "the-key" not in row.summary


async def test_a_link_without_the_access_opens_nothing(ctx):
    for name, error in (("tunnel_open", "remote_off"), ("remote_rules", "not_open"), ("tunnel_close", None)):
        result, _ = await dispatch(cmd_frame(name, OPEN), ctx)
        assert result.data.error == error


async def test_the_rows_of_the_access_are_bounded_per_connection(session_factory):
    ctx = remote_ctx(session_factory)
    for _ in range(25):
        result, _ = await dispatch(cmd_frame("remote_rules", {"actions": {}, "seconds_left": None}), ctx)
        assert result.data.ok
    assert len(await audit_rows(session_factory)) == commands.REMOTE_ACCESS_AUDIT_LIMIT == 20
    assert ctx.remote_audit.suppressed == 5
