"""The owner of the access from afar: what has to be true for the farm to be open, and who is told of what."""

import asyncio
import contextlib
import json
import sys
from datetime import datetime, timedelta

import httpx
import psutil
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.app import i18n
from backend.app.core.database import Base, import_all_models
from backend.app.models.cloud_link import CLOUD_LINK_ROW_ID, CloudLink
from backend.app.models.notification_template import NotificationTemplate
from backend.app.models.settings import Settings
from backend.app.models.user import User
from backend.app.models.user_notification import UserNotification
from backend.app.services import locale_updater, notification_service
from backend.app.services.preview_protocol import PreviewError
from backend.app.services.remote_access import rules, service, tunnel
from backend.app.services.remote_access.groups import ACTIONS
from backend.app.services.remote_access.page import Page
from backend.app.services.remote_access.rules import Term
from backend.app.services.remote_access.service import OpenOrder, RemoteAccess, read_order, read_rules
from backend.tests.integration.test_remote_entrance import HOST, VISITOR, small_app
from backend.tests.unit.remote_access.test_tunnel import FAKE

pytestmark = pytest.mark.asyncio

KEY = "a-key-nobody-else-may-see"
DEFAULTS = {key: action.default for key, action in ACTIONS.items()}
TERM = Term(datetime(2027, 1, 1), datetime(2027, 2, 1))
MONTH = 31 * 86400.0


def order(key=KEY, host=HOST, actions=None, left=None, term=None) -> OpenOrder:
    return OpenOrder(key, host, actions if actions is not None else {}, left, term)


async def until(true, seconds: float = 20.0) -> None:
    async with asyncio.timeout(seconds):
        while not (true() if not asyncio.iscoroutinefunction(true) else await true()):
            await asyncio.sleep(0.01)


class Program:
    """Stands in for the tunnel program; the test says what becomes of it."""

    all: list["Program"] = []

    def __init__(self, on_event):
        self.say = on_event
        self.ready, self.exit = 0, None
        self.starts: list[tuple[str, int]] = []
        self.stops = 0
        self.runs = False
        self.connects = True
        self.stuck = False
        Program.all.append(self)

    async def start(self, key, port):
        await self.stop()
        self.starts.append((key, port))
        self.runs, self.exit = True, None
        if self.connects:
            self.line(1)

    async def stop(self):
        if self.stuck:
            raise PreviewError("unavailable")
        self.stops += self.runs
        self.runs, self.ready, self.exit = False, 0, None

    def line(self, ready):
        self.ready = ready
        self.say({"event": "line", "ready": ready})

    def end(self, how):
        self.ready, self.exit = 0, how
        self.say({"event": "ended", "exit": how})


class Check:
    """Stands in for the look from outside: says what the test puts in."""

    def __init__(self, host, page, online):
        self.host = host

    looks: asyncio.Queue

    def answer(self, nonce):
        return None

    async def watch(self, history):
        while True:
            yield await Check.looks.get()


class Farm:
    def __init__(self, sessions):
        self.sessions = sessions
        self.online = True
        self.access = RemoteAccess(session_factory=sessions, online=lambda: self.online)
        self.app = small_app()

    @property
    def program(self) -> Program:
        return self.access._program

    async def set(self, **values):
        async with self.sessions() as db:
            row = await db.get(CloudLink, CLOUD_LINK_ROW_ID)
            for name, value in values.items():
                setattr(row, name, value)
            await db.commit()
        self.access.look()

    async def row(self) -> CloudLink:
        async with self.sessions() as db:
            return await db.get(CloudLink, CLOUD_LINK_ROW_ID)

    async def told(self) -> list[tuple[str, str]]:
        async with self.sessions() as db:
            rows = (await db.execute(select(UserNotification).order_by(UserNotification.id))).scalars()
            return [(row.event_type, row.message) for row in rows]

    async def tells(self, *events) -> list[str]:
        """Waits until so much has been told, then a little for more; what each notice says."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(10):
                while len(await self.told()) < len(events):
                    await asyncio.sleep(0.02)
        await asyncio.sleep(0.2)
        told = await self.told()
        assert [event for event, _ in told] == list(events)
        return [message for _, message in told]

    async def comes(self, state, reason=None):
        await until(lambda: self.access.state() == (state, reason))

    async def open(self, **given) -> None:
        assert await self.access.open(order(**given)) is None
        await self.comes("open")

    def visitor(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{self.program.starts[-1][1]}",
            headers={"Host": HOST, "CF-Connecting-IP": VISITOR},
        )

    async def restarts(self):
        """As BamDude does: what was in memory alone is gone."""
        await self.access.stop()
        self.access = RemoteAccess(session_factory=self.sessions, online=lambda: self.online)
        await self.access.start(self.app)


@pytest.fixture
async def farm(tmp_path, monkeypatch):
    import_all_models()
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'farm.db'}")
    names = (
        *("cloud_link", "users", "groups", "user_groups", "auth_sessions", "auth_ephemeral_tokens"),
        *("user_notifications", "settings", "notification_templates"),
    )
    async with engine.begin() as conn:
        tables = [Base.metadata.tables[name] for name in names]
        await conn.run_sync(lambda sync: Base.metadata.create_all(sync, tables=tables))
    sessions = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(rules, "current", rules.RemoteRules())
    monkeypatch.setattr(service, "TunnelProgram", Program)
    monkeypatch.setattr(service, "SelfCheck", Check)
    monkeypatch.setattr(service, "tunnel_available", lambda: (True, "2026.12.2.1"))
    monkeypatch.setattr(Program, "all", [])
    monkeypatch.setattr(Check, "looks", asyncio.Queue(), raising=False)

    async def page():
        return Page({}, "f" * 64, ())

    monkeypatch.setattr(service, "own_page", page)
    monkeypatch.setattr(notification_service, "_internal_templates_ready", True)
    monkeypatch.setattr(i18n, "_current_language", "uk")
    async with sessions() as db:
        await locale_updater._update_notification_templates(db, "uk")
        db.add_all(
            [
                Settings(key="language", value="uk"),
                User(username="keeper", password_hash="x", role="admin", is_active=True),
                CloudLink(
                    id=CLOUD_LINK_ROW_ID, enabled=True, instance_id="farm", remote_enabled=True, remote_actions=DEFAULTS
                ),
            ]
        )
        await db.commit()
        assert await db.scalar(
            select(NotificationTemplate.id).where(NotificationTemplate.event_type == "remote_access_stopped")
        )
    farm = Farm(sessions)
    await farm.access.start(farm.app)
    yield farm
    for program in Program.all:
        program.stuck = False
    await farm.access.stop()
    await engine.dispose()


class TestWhatHasToBeTrue:
    async def test_nothing_opens_before_the_portal_gives_a_key(self, farm):
        await farm.comes("needs_key", "no_key")
        assert farm.program.starts == [] and farm.access.public_address() is None

    async def test_open_and_closed(self, farm):
        await farm.open()
        assert farm.access.public_address() == f"https://{HOST}"
        async with farm.visitor() as visitor:
            assert (await visitor.get("/api/v1/who")).json()["remote"] is True
            farm.access.close("package_ended")
            await farm.comes("needs_key", "package_ended")
            await until(lambda: not farm.program.runs)
            with pytest.raises(httpx.TransportError):
                while True:
                    answer = await visitor.get("/api/v1/who")
                    assert answer.status_code == 503
        assert farm.access.public_address() is None

    @pytest.mark.parametrize(
        ("change", "reason", "refusal"),
        [
            ({"remote_enabled": False}, "switched_off", "remote_off"),
            ({"remote_enabled": False, "remote_off_reason": "page_differs"}, "page_differs", "remote_off"),
            ({"instance_id": None}, "not_paired", "remote_off"),
            ({"revoked": True}, "not_paired", "remote_off"),
            ({"enabled": False}, "link_off", "remote_off"),
        ],
    )
    async def test_each_of_it_closes_the_farm_and_forgets_the_key(self, farm, change, reason, refusal):
        await farm.open()
        await farm.set(**change)
        await farm.comes("off", reason)
        await until(lambda: not farm.program.runs)
        assert not rules.current.open_now()
        assert await farm.access.open(order()) == refusal
        await farm.set(enabled=True, instance_id="farm", revoked=False, remote_enabled=True, remote_off_reason=None)
        await farm.comes("needs_key", "no_key")
        assert len(farm.program.starts) == 1

    async def test_without_an_administrator_the_first_one_could_be_anybody(self, farm):
        async with farm.sessions() as db:
            (await db.execute(select(User))).scalar_one().is_active = False
            await db.commit()
        farm.access.look()
        await farm.comes("off", "no_administrator")
        assert await farm.access.open(order()) == "no_administrator"

    async def test_the_switch_is_read_when_the_order_comes(self, farm):
        """Turned off a moment ago: the order that crosses it opens nothing, not for half a minute either."""
        await farm.comes("needs_key", "no_key")
        async with farm.sessions() as db:
            (await db.get(CloudLink, CLOUD_LINK_ROW_ID)).remote_enabled = False
            await db.commit()
        assert await farm.access.open(order()) == "remote_off"
        assert farm.program.starts == []

    async def test_a_computer_without_the_program(self, farm, monkeypatch):
        await farm.access.stop()
        monkeypatch.setattr(service, "tunnel_available", lambda: (False, "missing"))
        await farm.access.start(farm.app)
        assert farm.access.state() == ("off", "no_program")
        assert await farm.access.open(order()) == "no_program"
        assert await farm.access.offer() is None

    async def test_what_the_portal_is_offered(self, farm):
        offer = await farm.access.offer()
        assert (offer["page"], offer["tunnel"]) == ("f" * 64, "2026.12.2.1")
        assert offer["actions"][0] == {"key": "print", "default": "full", "states": ["full", "view"]}
        assert {"people", "backups", "integration_secrets", "pairing"}.isdisjoint(a["key"] for a in offer["actions"])

    async def test_stopped_leaves_nothing_behind(self, farm):
        await farm.open()
        port = farm.program.starts[0][1]
        await farm.access.stop()
        assert not farm.program.runs and farm.access.public_address() is None
        with pytest.raises(OSError):
            await asyncio.open_connection("127.0.0.1", port)


class TestTheKeyAndTheProgram:
    async def test_the_same_order_twice_is_one_program(self, farm):
        await asyncio.gather(farm.access.open(order()), farm.access.open(order()))
        await farm.comes("open")
        await farm.open()
        await asyncio.sleep(0.1)
        assert len(farm.program.starts) == 1

    async def test_another_key_replaces_the_program_and_keeps_the_entrance(self, farm):
        await farm.open()
        assert await farm.access.open(order(key="another")) is None
        await until(lambda: len(farm.program.starts) == 2)
        (_, before), (key, port) = farm.program.starts
        assert (key, port) == ("another", before)
        await farm.comes("open")

    async def test_another_address_opens_another_entrance(self, farm):
        await farm.open()
        await farm.open(host="other.bamdude.farm")
        await until(lambda: len(farm.program.starts) == 2)
        async with farm.visitor() as visitor:
            assert (await visitor.get("/api/v1/who")).status_code == 421
            assert (await visitor.get("/api/v1/who", headers={"Host": "other.bamdude.farm"})).status_code == 200

    async def test_a_key_cloudflare_refuses_is_asked_for_anew(self, farm):
        await farm.open()
        farm.program.end("refused")
        await farm.comes("needs_key", "refused")
        await until(lambda: not farm.program.runs)
        await farm.open(key="a-new-one")
        assert [key for key, _ in farm.program.starts] == [KEY, "a-new-one"]

    async def test_a_silent_tunnel_needs_a_key_only_while_the_portal_is_reached(self, farm, monkeypatch):
        monkeypatch.setattr(service, "SILENT_SECONDS", 0.2)
        farm.program.connects = False
        assert await farm.access.open(order()) is None
        await until(lambda: farm.program.starts)
        assert farm.access.state() == ("starting", None)
        await farm.comes("needs_key", "silent")
        farm.online = False
        assert farm.access.state() == ("unreachable", "no_internet")
        farm.program.end("crashed")
        await asyncio.sleep(0.25)
        assert farm.access.state() == ("unreachable", "program")
        farm.program.line(2)
        assert farm.access.state() == ("open", None)
        farm.program.line(0)
        assert farm.access.state() == ("starting", None)

    async def test_a_program_that_cannot_be_proven_gone_has_no_successor(self, farm):
        await farm.open()
        farm.program.stuck = True
        assert await farm.access.open(order(key="another")) is None
        await farm.comes("unreachable", "stuck")
        assert len(farm.program.starts) == 1
        farm.access.close("closed")
        port = farm.program.starts[0][1]
        with pytest.raises(OSError):  # and its entrance leads nowhere
            async with asyncio.timeout(10):
                while True:
                    _, writer = await asyncio.open_connection("127.0.0.1", port)
                    writer.close()
                    await asyncio.sleep(0.02)

    async def test_one_that_ended_by_itself_unproven_closes_the_entrance_and_says_what_helps(self, farm, monkeypatch):
        monkeypatch.setattr(service, "LOOK_SECONDS", 0.1)
        await farm.open()
        farm.program.stuck = True
        farm.program.end("unproven")
        await farm.comes("unreachable", "stuck")
        await until(lambda: farm.access._entrance is None)
        assert len(farm.program.starts) == 1
        farm.program.stuck = False  # it has gone after all, and that is proven now
        await farm.comes("open")
        assert len(farm.program.starts) == 2


class TestTheProgramItself:
    """The real owner of the program, with a stand-in only for what it starts."""

    async def test_its_end_is_proven_when_the_portal_closes_the_farm(self, farm, tmp_path, monkeypatch, caplog):
        caplog.set_level("DEBUG")
        monkeypatch.setattr(service, "TunnelProgram", tunnel.TunnelProgram)
        monkeypatch.setattr(tunnel, "_command", lambda: [sys.executable, str(FAKE), str(tmp_path)])
        (tmp_path / "acts").write_text("stay", "utf-8")
        await farm.restarts()
        assert await farm.access.open(order()) is None
        await until(lambda: farm.access.state() == ("open", None), 60)
        (start,) = (json.loads(line) for line in (tmp_path / "started").read_text("utf-8").splitlines())
        assert start["key"] == KEY
        port = int(start["arguments"][1].rpartition(":")[2])
        async with httpx.AsyncClient(headers={"Host": HOST, "CF-Connecting-IP": VISITOR}) as visitor:
            assert (await visitor.get(f"http://127.0.0.1:{port}/api/v1/who")).json()["remote"] is True
        farm.access.close("closed")
        await until(lambda: not psutil.pid_exists(start["pid"]), 30)
        await until(lambda: farm.access._entrance is None)
        assert KEY not in caplog.text


class TestTheTerm:
    async def test_at_the_end_everybody_is_out(self, farm):
        await farm.open(left=1.5)
        async with farm.visitor() as visitor, visitor.stream("GET", "/api/v1/endless") as stream:
            began = asyncio.get_running_loop().time()
            with pytest.raises(httpx.TransportError):
                async for _ in stream.aiter_bytes():
                    assert asyncio.get_running_loop().time() - began < 5
        await farm.comes("off", "term_ended")
        assert not farm.program.runs
        # The same key opens it again once the term goes on.
        assert farm.access.take_rules({}, 60.0, None) is None
        await farm.comes("open")
        assert [key for key, _ in farm.program.starts] == [KEY, KEY]

    async def test_a_term_made_longer_in_time_is_not_noticed(self, farm):
        await farm.open(left=4.0)
        async with farm.visitor() as visitor, visitor.stream("GET", "/api/v1/endless") as stream:
            ends = asyncio.get_running_loop().time() + rules.current.seconds_left() + 0.7
            await asyncio.sleep(rules.current.seconds_left() - 0.4)
            assert rules.current.open_now()
            assert farm.access.take_rules({"files": "view"}, 60.0, None) is None
            async for _ in stream.aiter_bytes():
                if asyncio.get_running_loop().time() > ends:
                    break
        assert farm.access.state() == ("open", None)
        assert (len(farm.program.starts), farm.program.stops) == (1, 0)
        assert rules.current.limits().states["files"] == "view"

    async def test_rules_for_a_farm_that_is_not_open(self, farm):
        await farm.comes("needs_key", "no_key")
        assert farm.access.take_rules({}, None, None) == "not_open"
        assert not rules.current.open_now()

    async def test_the_portal_gone_changes_nothing(self, farm):
        await farm.open(actions={"files": "view"}, left=MONTH, term=TERM)
        farm.online = False
        farm.access.look()
        await asyncio.sleep(0.1)
        assert farm.access.state() == ("open", None)
        assert rules.current.in_force().states["files"] == "view"


class TestTheAdministrators:
    async def test_what_a_new_list_widens_is_told_by_name_and_once(self, farm):
        await farm.open()
        assert (
            farm.access.take_rules({"settings": "full", "firmware": "full", "workshop": "hidden"}, None, None) is None
        )
        assert await farm.tells("remote_access_widened") == [
            "BamDude Cloud відкрив для роботи здалеку більше: налаштування, прошивка принтерів. Якщо ніхто з ваших "
            "про це не просив, вимкніть доступ у Налаштування → Мережа → BamDude Cloud."
        ]
        assert (await farm.row()).remote_actions == {
            **DEFAULTS,
            "settings": "full",
            "firmware": "full",
            "workshop": "hidden",
        }
        farm.access.take_rules({"settings": "full"}, None, None)
        assert "більше: майстерня." in (await farm.tells(*["remote_access_widened"] * 2))[1]
        farm.access.take_rules({"files": "view"}, None, None)
        await farm.tells(*["remote_access_widened"] * 2)

    async def test_what_was_widened_while_the_farm_was_off(self, farm):
        await farm.set(remote_actions={**DEFAULTS, "files": "view"})
        await farm.restarts()
        await farm.open()
        assert "більше: файли." in (await farm.tells("remote_access_widened"))[0]

    async def test_a_notice_that_could_not_be_written_is_written_later(self, farm, monkeypatch):
        monkeypatch.setattr(notification_service, "_internal_templates_ready", False)
        await farm.open(actions={"settings": "full"})
        await asyncio.sleep(0.2)
        assert await farm.told() == [] and (await farm.row()).remote_actions == DEFAULTS
        monkeypatch.setattr(notification_service, "_internal_templates_ready", True)
        farm.access.look()
        await farm.tells("remote_access_widened")

    async def test_what_this_version_does_not_know_is_a_line_in_the_log(self, farm, caplog):
        await farm.open(actions={"people": "full", "teleport": "full"})
        assert "people=full, teleport=full" in caplog.text
        await farm.tells()

    async def test_the_end_is_told_once_at_each_mark(self, farm):
        await farm.open(left=6 * 86400.0, term=TERM)

        async def times(count):
            return await farm.tells(*["remote_access_ending"] * count)

        assert "Відкривати ферму здалеку можна до 01.02.2027" in (await times(1))[0]
        farm.access.take_rules({}, 5 * 86400.0, TERM)
        await times(1)
        await farm.restarts()
        await farm.open(left=4 * 86400.0, term=TERM)
        await times(1)
        farm.access.take_rules({}, 3000.0, TERM)  # the day before passed unseen: one notice, not two
        await times(2)
        later = Term(TERM.since, TERM.until + timedelta(days=30))
        farm.access.take_rules({}, 36 * 86400.0, later)
        await times(2)
        farm.access.take_rules({}, 7 * 86400.0, later)
        await times(3)

    async def test_a_package_of_a_week_does_not_begin_with_a_week_left(self, farm):
        week = Term(datetime(2027, 1, 1), datetime(2027, 1, 8))
        await farm.open(left=7 * 86400.0, term=week)
        await farm.tells()
        farm.access.take_rules({}, 86000.0, week)
        await farm.tells("remote_access_ending")

    async def test_an_address_that_does_not_lead_here(self, farm):
        await farm.open()
        Check.looks.put_nowait(("not_arrived", "restart"))
        await until(lambda: len(farm.program.starts) == 2)
        await farm.comes("open")
        Check.looks.put_nowait(("not_arrived", "tell"))
        await farm.comes("unreachable", "not_arrived")
        assert f"https://{HOST} не веде" in (await farm.tells("remote_access_unreachable"))[0]
        Check.looks.put_nowait(("fine", "nothing"))
        await farm.comes("open")

    @pytest.mark.parametrize("seen", ["someone_else", "page_differs"])
    async def test_somebody_else_at_the_address_turns_the_access_off(self, farm, seen):
        await farm.open()
        Check.looks.put_nowait((seen, "stop"))
        await farm.comes("off", seen)
        await until(lambda: not farm.program.runs)
        assert await farm.access.open(order()) == "remote_off"
        (message,) = await farm.tells("remote_access_stopped")
        assert "Увімкнути його знову можна лише вдома" in message
        row = await farm.row()
        assert (row.remote_enabled, row.remote_off_reason) == (False, seen)
        await farm.restarts()
        await farm.comes("off", seen)

    async def test_it_stays_closed_when_that_could_not_be_written(self, farm, monkeypatch):
        await farm.open()
        sessions = farm.access._given_sessions
        broken = {"is": False}

        class Busy:
            def __call__(self):
                if broken["is"]:
                    raise RuntimeError("database is locked")
                return sessions()

        farm.access._given_sessions = Busy()
        broken["is"] = True
        Check.looks.put_nowait(("someone_else", "stop"))
        await until(lambda: not farm.program.runs)
        assert farm.access.state() == ("off", "someone_else")
        assert await farm.access.open(order()) == "remote_off"
        broken["is"] = False
        farm.access.look()

        async def written():
            return not (await farm.row()).remote_enabled

        await until(written)


@pytest.mark.parametrize(
    "args",
    [
        {},
        {"token": "a b", "host": HOST, "actions": {}, "seconds_left": None},
        {"token": "a\nb", "host": HOST, "actions": {}, "seconds_left": None},
        {"token": "", "host": HOST, "actions": {}, "seconds_left": None},
        {"token": KEY, "host": "127.0.0.1", "actions": {}, "seconds_left": None},
        {"token": KEY, "host": "farm", "actions": {}, "seconds_left": None},
        {"token": KEY, "host": HOST + ":80", "actions": {}, "seconds_left": None},
        {"token": KEY, "host": HOST + "/x", "actions": {}, "seconds_left": None},
        {"token": KEY, "host": HOST, "actions": None, "seconds_left": None},
        {"token": KEY, "host": HOST, "actions": {}},
        {"token": KEY, "host": HOST, "actions": {}, "seconds_left": "60"},
        {"token": KEY, "host": HOST, "actions": {}, "seconds_left": True},
        {"token": KEY, "host": HOST, "actions": {}, "seconds_left": 10**400},
    ],
)
async def test_an_order_that_is_none(args):
    with pytest.raises(ValueError):
        read_order(args)


async def test_an_order_is_read_and_its_key_is_never_shown():
    term = {"from": "2027-01-01T02:00:00+02:00", "until": "2027-02-01T00:00:00Z"}
    read = read_order({"token": KEY, "host": HOST.upper(), "actions": {}, "seconds_left": 60, "term": term})
    assert (read.key, read.host, read.seconds_left, read.term) == (KEY, HOST, 60.0, TERM)
    assert KEY not in repr(read)
    for odd in (None, [], {"until": "soon"}):
        _, _, said = read_rules({"actions": {}, "seconds_left": None, "term": odd})
        assert said is None or said == Term(None, None)
    with contextlib.suppress(ValueError):
        read_rules({"actions": {}, "seconds_left": None, "term": {"from": "0001-01-01T00:00:00+14:00"}})
