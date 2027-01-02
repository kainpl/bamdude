"""The switch of the access from afar, the sessions made through it, and what a restore leaves of both."""

import asyncio
import json
import sqlite3
import time
from datetime import datetime
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from backend.app.api.routes import cloud_link as routes
from backend.app.core import auth
from backend.app.core.remote_arrival import arriving_from_afar
from backend.app.main import app
from backend.app.models.auth_session import AuthSession
from backend.app.models.cloud_link import CloudLinkAudit
from backend.app.models.group import Group
from backend.app.models.settings import Settings
from backend.app.models.user import User
from backend.app.models.user_totp import UserTOTP
from backend.app.services import live_authority, remote_access_restore as restore
from backend.app.services.cloud_link import store
from backend.app.services.remote_access import service
from backend.app.services.remote_access.groups import ACTIONS, NEVER
from backend.app.services.remote_access.rules import Term
from backend.tests.integration.test_g01_c_restore_lifecycle import restore_database_bytes  # noqa: F401
from backend.tests.integration.test_remote_entrance import HOST, VISITOR
from backend.tests.integration.test_remote_service import Check, Program, order, until
from backend.tests.remote_fixtures import client_from_afar, remote_rules, sign_in  # noqa: F401

pytestmark = pytest.mark.asyncio

LINK = "/api/v1/cloud-link"


@pytest.fixture
async def admin(async_client, db_session):
    return (await db_session.execute(select(User).where(User.username == "test_admin"))).scalar_one()


@pytest.fixture
async def people(async_client, db_session):
    """One who may manage the link, and one who may not."""
    keepers = Group(name="Keepers", permissions=["cloud_link:manage", "printers:read"], is_system=False)
    workers = Group(name="Workers", permissions=["printers:read"], is_system=False)
    made = [
        User(username=name, email=f"{name}@example.com", password_hash="x", is_active=True, groups=[group])
        for name, group in (("keeper", keepers), ("worker", workers))
    ]
    db_session.add_all(made)
    await db_session.commit()
    return made


@pytest.fixture
async def access(async_client, monkeypatch, remote_rules):  # noqa: F811
    """The owner of the access, with stand-ins for the program and for the look from outside."""
    monkeypatch.setattr(service, "TunnelProgram", Program)
    monkeypatch.setattr(service, "SelfCheck", Check)
    monkeypatch.setattr(service, "tunnel_available", lambda: (True, "2026.12.2.1"))
    monkeypatch.setattr(routes, "tunnel_available", lambda: (True, "2026.12.2.1"))
    monkeypatch.setattr(Program, "all", [])
    monkeypatch.setattr(Check, "looks", asyncio.Queue(), raising=False)
    remote_rules.close()
    access = service.RemoteAccess(online=lambda: True)
    monkeypatch.setattr(routes, "remote_access", access)
    await access.start(app)
    yield access
    await access.stop()


@pytest.fixture
async def paired(access, db_session):
    await store.save_credentials(db_session, "farm", "secret")
    row = await store.get_config(db_session)
    row.enabled = True
    await db_session.commit()
    return row


async def remote_of(client) -> dict:
    return (await client.get(f"{LINK}/status")).json()["remote"]


async def live_sids(db_session) -> set[str]:
    await db_session.rollback()
    rows = await db_session.execute(select(AuthSession.sid).where(AuthSession.revoked_at.is_(None)))
    return set(rows.scalars())


class TestTheSwitch:
    async def test_a_farm_that_was_never_opened(self, access, async_client):
        said = await remote_of(async_client)
        assert (said["enabled"], said["state"], said["reason"]) == (False, "off", "switched_off")
        assert (said["address"], said["until"], said["seconds_left"], said["oidc_return"]) == (None,) * 4
        assert said["sessions"] == 0
        assert [(g["key"], g["state"], g["default"]) for g in said["groups"]] == [
            (key, action.default, action.default) for key, action in ACTIONS.items()
        ]
        assert said["never"] == list(NEVER)

    async def test_the_page_offers_it_when_the_portal_on_the_line_can(self, paired, async_client, monkeypatch):
        link = routes.cloud_link_service
        assert (await remote_of(async_client))["offered"] is False
        monkeypatch.setattr(type(link), "connected", True)
        for can in (True, False):
            monkeypatch.setattr(link, "_client", SimpleNamespace(opens_farms=can, connected=True))
            assert (await remote_of(async_client))["offered"] is can

    async def test_on_and_off_at_home(self, paired, access, async_client, db_session):
        on = await async_client.post(f"{LINK}/remote/enable")
        assert on.status_code == 200, on.text
        assert (on.json()["remote"]["enabled"], on.json()["remote"]["reason"]) == (True, "no_key")
        assert await access.open(order(actions={"files": "view"}, left=3600, term=TERM)) is None
        await until(lambda: access.state().state == "open")
        said = await remote_of(async_client)
        assert (said["state"], said["address"]) == ("open", f"https://{HOST}")
        assert {g["key"]: g["state"] for g in said["groups"]}["files"] == "view"
        assert said["until"].startswith("2027-02-01T00:00:00") and 3590 < said["seconds_left"] <= 3600
        off = await async_client.post(f"{LINK}/remote/disable")
        assert (off.status_code, off.json()["remote"]["enabled"]) == (200, False)
        assert (off.json()["remote"]["state"], off.json()["remote"]["reason"]) == ("off", "switched_off")
        await until(lambda: not access._program.runs)
        again = await async_client.post(f"{LINK}/remote/disable")
        assert again.status_code == 200
        told = (await db_session.execute(select(CloudLinkAudit.kind, CloudLinkAudit.summary))).all()
        assert [row for row in told if row.kind.startswith("remote")] == [
            ("remote_on", "test_admin turned on the access from afar"),
            ("remote_off", "test_admin turned off the access from afar"),
        ]

    async def test_a_farm_without_a_pairing_is_not_opened(self, access, async_client):
        answer = await async_client.post(f"{LINK}/remote/enable")
        assert (answer.status_code, answer.json()["detail"]["error"]) == (409, "remote_not_paired")
        assert (await remote_of(async_client))["enabled"] is False

    async def test_a_computer_without_the_program_is_not_opened(self, paired, async_client, monkeypatch):
        monkeypatch.setattr(routes, "tunnel_available", lambda: (False, "missing"))
        answer = await async_client.post(f"{LINK}/remote/enable")
        assert (answer.status_code, answer.json()["detail"]["error"]) == (409, "remote_no_program")

    async def test_after_somebody_else_answered_a_person_at_home_opens_it(
        self, paired, access, async_client, db_session
    ):
        paired.remote_off_reason = "someone_else"
        await db_session.commit()
        access.look()
        await until(lambda: access.state() == ("off", "someone_else"))
        assert (await async_client.post(f"{LINK}/remote/enable")).json()["remote"]["reason"] == "no_key"
        await db_session.refresh(paired)
        assert (paired.remote_enabled, paired.remote_off_reason) == (True, None)

    @pytest.mark.parametrize("how", ["unpair", "pair_again"])
    async def test_a_pairing_takes_the_access_with_it(self, paired, access, async_client, db_session, admin, how):
        await async_client.post(f"{LINK}/remote/enable")
        await sign_in(db_session, admin, remote=True)
        assert await access.open(order()) is None
        if how == "unpair":
            assert (await async_client.post(f"{LINK}/unpair")).status_code == 200
        else:
            await store.save_credentials(db_session, "another", "secret")
            access.look()
        await until(lambda: access.state().state == "off" and not access._program.runs)
        said = await remote_of(async_client)
        assert (said["enabled"], said["address"], said["sessions"]) == (False, None, 0)

    async def test_the_link_switched_off_is_noticed_at_once(self, paired, access, async_client):
        await async_client.post(f"{LINK}/remote/enable")
        answer = await async_client.put(f"{LINK}/enabled", json={"enabled": False})
        assert (answer.json()["remote"]["enabled"], answer.json()["remote"]["reason"]) == (True, "link_off")


class TestFromAfar:
    async def test_only_the_way_out_is_open(self, paired, access, async_client, db_session, admin, remote_rules):  # noqa: F811
        remote_rules.take({}, None, None)
        token = (await sign_in(db_session, admin, remote=True)).access_token
        async with client_from_afar(token) as far:
            for method, path in (
                ("GET", "/status"),
                ("GET", "/audit"),
                ("POST", "/remote/enable"),
                ("POST", "/pair"),
                ("POST", "/unpair"),
                ("PUT", "/enabled"),
                ("PUT", "/publish-set"),
            ):
                answer = await far.request(method, LINK + path, json={})
                assert (answer.status_code, answer.json()["detail"]["error"]) == (403, "remote_not_allowed"), path
            answer = await far.post(f"{LINK}/remote/disable")
            assert (answer.status_code, answer.json()["remote"]["enabled"]) == (200, False)

    @pytest.mark.parametrize("path", ["/remote/disable", "/remote/end-sessions"])
    async def test_whoever_may_at_home_may_from_afar(
        self, paired, access, async_client, db_session, people, remote_rules, path
    ):  # noqa: F811
        remote_rules.take({}, None, None)
        for person, expected in zip(people, (200, 403), strict=True):
            for remote in (True, False):
                token = (await sign_in(db_session, person, remote=remote)).access_token
                headers = {"Authorization": f"Bearer {token}"}
                if remote:
                    async with client_from_afar(token) as far:
                        answer = await far.post(LINK + path)
                else:
                    answer = await async_client.post(LINK + path, headers=headers)
                assert answer.status_code == expected, (person.username, remote, answer.text)

    async def test_the_answer_comes_before_the_farm_closes(self, paired, access, async_client, db_session, admin):
        await async_client.post(f"{LINK}/remote/enable")
        assert await access.open(order()) is None
        await until(lambda: access.state().state == "open")
        issued = await sign_in(db_session, admin, remote=True)
        port = access._program.starts[-1][1]
        headers = {"Host": HOST, "CF-Connecting-IP": VISITOR, "Authorization": f"Bearer {issued.access_token}"}
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", headers=headers) as far:
            me = (await far.get("/api/v1/auth/me")).json()["remote"]
            assert me["may_close"] is True
            answer = await far.post(f"{LINK}/remote/disable")
            assert (answer.status_code, answer.json()["remote"]["reason"]) == (200, "switched_off")
            await until(lambda: not access._program.runs)
            with pytest.raises(httpx.TransportError):
                while True:
                    assert (await far.get("/api/v1/auth/me")).status_code in (401, 503)
        assert issued.sid not in await live_sids(db_session)

    async def test_the_page_is_told_what_is_left(self, paired, access, async_client, db_session, people, remote_rules):  # noqa: F811
        remote_rules.take({"camera": "hidden"}, 100.0, TERM)
        keeper, worker = people
        for person in people:
            async with client_from_afar((await sign_in(db_session, person, remote=True)).access_token) as far:
                said = (await far.get("/api/v1/auth/me")).json()["remote"]
            assert said["groups"]["camera"] == "hidden" and said["groups"]["print"] == "full"
            assert said["until"].startswith("2027-02-01T00:00:00") and 90 < said["seconds_left"] <= 100
            assert said["may_close"] is (person is keeper)
        assert (await async_client.get("/api/v1/auth/me")).json()["remote"] is None


class TestTheSessions:
    async def test_all_of_them_end_and_none_at_home(
        self, access, async_client, db_session, admin, people, monkeypatch, remote_rules
    ):  # noqa: F811
        live = live_authority.LiveAuthority()
        monkeypatch.setattr(live_authority, "live_authority", live)
        keeper, worker = people
        remote_rules.take({}, None, None)
        home = [await sign_in(db_session, person, remote=False, issue_refresh=True) for person in (admin, worker)]
        far = [await sign_in(db_session, person, remote=True, issue_refresh=True) for person in (admin, keeper, worker)]
        handles = [
            live.register(live_authority.LiveDescriptor(issued.capture, (), expires=time.monotonic() + 60))
            for issued in (home[1], far[2])
        ]
        assert (await remote_of(async_client))["sessions"] == 3
        answer = await async_client.post(f"{LINK}/remote/end-sessions")
        assert (answer.status_code, answer.json()["remote"]["sessions"]) == (200, 0)
        sids = await live_sids(db_session)
        assert {issued.sid for issued in home} <= sids and not {issued.sid for issued in far} & sids

        async def refreshed(raw):
            return await client.post(
                "/api/v1/auth/refresh", headers={"Cookie": f"{auth.REFRESH_TOKEN_COOKIE_NAME}={raw}"}
            )

        for issued in far:
            async with client_from_afar(issued.access_token) as client:
                assert (await client.get("/api/v1/auth/me")).status_code == 401
            async with client_from_afar() as client:
                assert (await refreshed(issued.raw_refresh)).status_code == 401
        client = async_client
        assert (await refreshed(home[1].raw_refresh)).status_code == 200
        # An open socket is asked again at once: the one from afar is over, the one at home is not.
        outcomes, _ = await live._read(handles)
        assert outcomes[handles[0]][0] is not None and outcomes[handles[1]] == 4401
        for handle in handles:
            live.release(handle)
        assert await live.shutdown(timeout=2)

    async def test_who_signs_in_by_a_password_alone(self, access, async_client, db_session, admin):
        def person(name, **given):
            values = {"role": "admin", "is_active": True, "password_hash": "x", **given}
            return User(username=name, email=f"{name}@example.com", **values)

        made = [
            person("plain"),
            person("with_app"),
            person("with_letter"),
            person("directory", auth_source="ldap", password_hash=None),
            person("provider", auth_source="oidc", password_hash=None),
            person("gone", is_active=False),
            person("worker", role="user"),
        ]
        db_session.add_all(made)
        await db_session.flush()
        db_session.add(UserTOTP(user_id=made[1].id, secret="s", is_enabled=True))
        db_session.add(Settings(key=f"user_{made[2].id}_email_2fa_enabled", value="true"))
        await db_session.commit()
        assert (await remote_of(async_client))["password_only"] == ["directory", "plain", "test_admin"]


TERM = Term(datetime(2027, 1, 1), datetime(2027, 2, 1))


# ---- a restore -----------------------------------------------------------------------


def _copy(tmp_path, enabled: int | None):
    path = tmp_path / "bamdude.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
    if enabled is not None:
        conn.execute("CREATE TABLE cloud_link (id INTEGER PRIMARY KEY, remote_enabled BOOLEAN, remote_off_reason TEXT)")
        conn.execute("INSERT INTO cloud_link VALUES (1, ?, NULL)", (enabled,))
    else:
        conn.execute("CREATE TABLE cloud_link (id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()
    return path


def _read(path):
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT * FROM cloud_link").fetchall(), dict(conn.execute("SELECT * FROM settings"))
    finally:
        conn.close()


async def test_a_restored_farm_is_closed_from_afar(tmp_path):
    path = _copy(tmp_path, 1)
    operation = restore.close_in_prepared_copy(path)
    (row,), settings = _read(path)
    assert row == (1, 0, None)
    assert json.loads(settings[restore.MARKER]) == {"operation": operation}


@pytest.mark.parametrize("enabled", [0, None])
async def test_a_copy_that_was_closed_or_is_older_stays_as_it_is(tmp_path, enabled):
    path = _copy(tmp_path, enabled)
    before = _read(path)
    assert restore.close_in_prepared_copy(path) is None
    assert _read(path) == before


async def test_a_copy_from_before_cloud_link(tmp_path):
    sqlite3.connect(tmp_path / "old.db").close()
    assert restore.close_in_prepared_copy(tmp_path / "old.db") is None


async def test_the_first_start_tells_the_administrators(db_session, monkeypatch):
    from backend.app import i18n
    from backend.app.core import database
    from backend.app.models.user_notification import UserNotification
    from backend.app.services import locale_updater, notification_service

    monkeypatch.setattr(notification_service, "_internal_templates_ready", True)
    monkeypatch.setattr(i18n, "_current_language", "uk")
    await locale_updater._update_notification_templates(db_session, "uk")
    db_session.add(User(username="boss", password_hash="x", role="admin", is_active=True, inbox_events=[]))
    db_session.add(Settings(key="language", value="uk"))
    db_session.add(Settings(key=restore.MARKER, value=json.dumps({"operation": "op"})))
    await db_session.commit()
    assert await restore.deliver_restore_notice(database.async_session, wait=1)
    row = (await db_session.execute(select(UserNotification))).scalars().one()
    assert row.event_type == "remote_access_restore_off" and "доступ здалеку вимкнено" in row.message
    assert not await restore.deliver_restore_notice(database.async_session, wait=1)


async def test_the_entrance_closes_before_any_other_door(async_client, monkeypatch, restore_database_bytes):  # noqa: F811
    from io import BytesIO
    from zipfile import ZipFile

    from backend.app.core.auth_runtime import auth_runtime
    from backend.app.services import backup_files, cloud_credentials, obico_history_files

    order_of = []

    class Files:
        committed = False

        def __init__(self, *args):
            pass

        def finish(self):
            pass

    async def stop():
        order_of.append("entrance")

    def latch():
        order_of.append("sign-in")
        raise HTTPException(409, "test stop")

    monkeypatch.setattr(backup_files, "FileRestore", Files)
    monkeypatch.setattr(backup_files, "validate_staged_queue_spool", lambda *a: None)
    monkeypatch.setattr(obico_history_files, "validate_history", lambda *a: None)
    monkeypatch.setattr(service.remote_access, "stop", stop)
    monkeypatch.setattr(auth_runtime, "close_admission", latch)
    monkeypatch.setattr(cloud_credentials, "close_admission", lambda: order_of.append("cloud"))
    body = BytesIO()
    with ZipFile(body, "w") as backup:
        backup.writestr("bamdude.db", restore_database_bytes)
    answer = await async_client.post(
        "/api/v1/settings/restore", files={"file": ("backup.zip", body.getvalue(), "application/zip")}
    )
    assert (answer.status_code, order_of) == (409, ["entrance", "sign-in"]), answer.text


async def test_work_from_afar_has_no_right_to_a_restore(async_client, db_session, admin, remote_rules):  # noqa: F811
    with arriving_from_afar():
        token = (await sign_in(db_session, admin, remote=True)).access_token
    async with client_from_afar(token) as far:
        answer = await far.post("/api/v1/settings/restore", files={"file": ("b.zip", b"", "application/zip")})
    assert (answer.status_code, answer.json()["detail"]["error"]) == (403, "remote_not_allowed")
