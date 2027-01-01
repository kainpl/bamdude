"""A session from afar is another session, and its person has fewer rights."""

import asyncio
import time

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from backend.app.core import auth, database
from backend.app.core.auth_lifetime import VerifiedOutcome, capture_account, guard_accounts, stage_session, utcnow
from backend.app.core.permissions import Permission
from backend.app.core.remote_arrival import arrived_remote, arriving_from_afar
from backend.app.models.api_key import APIKey
from backend.app.models.auth_ephemeral import TokenType
from backend.app.models.auth_session import AuthSession
from backend.app.models.group import Group
from backend.app.models.user import User
from backend.app.services import domain_authority, live_authority, long_lived_tokens
from backend.app.services.remote_access.groups import NEEDS, NEVER
from backend.tests.auth_helpers import bind_test_key
from backend.tests.remote_fixtures import client_from_afar, remote_rules, sign_in  # noqa: F401

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("remote_rules")]

SETTINGS_RIGHTS = {right.value for right, needs in NEEDS.items() if any(n.group == "settings" for n in needs)}
NEVER_RIGHTS = {right.value for right, needs in NEEDS.items() if any(n.group in NEVER for n in needs)}


@pytest.fixture
async def admin(async_client, db_session):
    return (await db_session.execute(select(User).where(User.username == "test_admin"))).scalar_one()


@pytest.fixture
async def worker(async_client, db_session):
    group = Group(name="Three rights", permissions=["printers:read", "orders:update", "users:update"], is_system=False)
    user = User(username="worker", email="w@example.com", password_hash="x", is_active=True, groups=[group])
    db_session.add(user)
    await db_session.commit()
    return user


# -- the sides ------------------------------------------------------------------------


@pytest.mark.parametrize("remote", [False, True])
async def test_a_session_opens_only_the_side_it_was_made_on(async_client, db_session, admin, remote):
    issued = await sign_in(db_session, admin, remote=remote)
    at_home = await async_client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {issued.access_token}"})
    async with client_from_afar(issued.access_token) as far:
        from_afar = await far.get("/api/v1/auth/me")
    assert (at_home.status_code, from_afar.status_code) == ((401, 200) if remote else (200, 401))


@pytest.mark.parametrize("remote", [False, True])
async def test_a_refresh_cookie_opens_only_its_own_side(async_client, db_session, admin, remote):
    wrong = await sign_in(db_session, admin, remote=remote, issue_refresh=True)
    right = await sign_in(db_session, admin, remote=remote, issue_refresh=True)

    async def refresh(raw, far: bool):
        cookie = {"Cookie": f"{auth.REFRESH_TOKEN_COOKIE_NAME}={raw}"}
        if not far:
            return await async_client.post("/api/v1/auth/refresh", headers=cookie)
        async with client_from_afar() as client:
            return await client.post("/api/v1/auth/refresh", headers=cookie)

    assert (await refresh(wrong.raw_refresh, not remote)).status_code == 401
    answer = await refresh(right.raw_refresh, remote)
    assert answer.status_code == 200
    renewed = (await db_session.execute(select(AuthSession).where(AuthSession.sid == right.sid))).scalar_one()
    assert renewed.remote is remote
    # A wrong side is a refusal, not a theft: the session goes on where it belongs.
    assert (await refresh(wrong.raw_refresh, remote)).status_code == 200


@pytest.mark.parametrize("remote", [False, True])
async def test_a_session_is_not_continued_for_the_other_side(async_client, db_session, admin, remote):
    issued = await sign_in(db_session, admin, remote=remote)
    verified = VerifiedOutcome(capture_account(admin), admin.auth_source)
    with pytest.raises(HTTPException) as refusal:
        await stage_session(db_session, verified, remember_me=False, existing_sid=issued.sid, remote=not remote)
    assert refusal.value.status_code == 401


# A short-lived token of a session goes with its session. The rest are steps of a sign-in: they open nothing by
# themselves, and the session belongs to the side where the sign-in ends.
OF_A_SESSION = {
    TokenType.SLICER_DOWNLOAD,
    TokenType.CAMERA_STREAM,
    TokenType.WEBSOCKET,
    TokenType.MEDIA,
    TokenType.MEDIA_DOWNLOAD,
    TokenType.REFRESH,
}
OF_A_SIGN_IN = {
    TokenType.PRE_AUTH,
    TokenType.OIDC_STATE,
    TokenType.OIDC_EXCHANGE,
    TokenType.PASSWORD_RESET,
    TokenType.EMAIL_OTP_SETUP,
    TokenType.REVOKED_JTI,
}


async def test_every_kind_of_token_has_been_thought_of():
    assert set(TokenType) == OF_A_SESSION | OF_A_SIGN_IN


async def _opens(call) -> bool:
    try:
        return await call() is not False
    except HTTPException as exc:
        assert exc.status_code == 401
        return False


@pytest.mark.parametrize("remote", [False, True])
@pytest.mark.parametrize("kind", ["slicer", "camera", "media", "download", "websocket"])
async def test_a_short_lived_token_opens_only_its_sessions_side(async_client, db_session, admin, kind, remote):
    capture = (await sign_in(db_session, admin, remote=remote)).capture

    async def mint():
        match kind:
            case "slicer":
                return await auth.create_slicer_download_token("library", 7, authority=capture)
            case "camera":
                return await auth.create_camera_stream_token(authority=capture)
            case "media":
                return await auth.create_media_token(authority=capture)
            case "download":
                return await auth.create_media_download_grant(authority=capture, bound_to="job")
            case "websocket":
                return await auth.create_websocket_token(authority=capture)

    async def redeem(token):
        match kind:
            case "slicer":
                return await auth.verify_slicer_download_token(token, "library", 7)
            case "camera":
                return await auth.verify_camera_stream_token(token)
            case "media":
                return await auth._media_token_authority(token)
            case "download":
                return await auth.redeem_media_download_grant(token, lambda bound_to, captured: ((), None))
            case "websocket":
                return await auth.authenticate_websocket_authority(token) or False

    token = await mint()
    at_home, from_afar = lambda: redeem(token), None

    async def far():
        with arriving_from_afar():
            return await redeem(token)

    from_afar = far
    wrong, right = (at_home, from_afar) if remote else (from_afar, at_home)
    assert not await _opens(wrong)
    assert await _opens(right)


async def test_an_api_key_opens_nothing_from_afar(async_client, db_session, admin):
    raw, hashed, prefix = auth.generate_api_key()
    key = APIKey(name="program", key_hash=hashed, key_prefix=prefix, enabled=True, can_read_status=True)
    await bind_test_key(db_session, key, admin)
    db_session.add(key)
    await db_session.commit()
    for headers in ({"X-API-Key": raw}, {"Authorization": f"Bearer {raw}"}):
        assert (await async_client.get("/api/v1/printers/", headers=headers)).status_code == 200
        async with client_from_afar() as far:
            assert (await far.get("/api/v1/printers/", headers=headers)).status_code == 401
            assert (await far.get("/api/v1/auth/me", headers=headers)).status_code == 401


@pytest.mark.parametrize("scope", ["camera_stream", "camwall", "overlay", "monitor"])
async def test_a_long_lived_token_opens_nothing_from_afar(async_client, db_session, admin, scope):
    capture = (await sign_in(db_session, admin, remote=False)).capture
    created = await long_lived_tokens.create_token(
        db_session, user_id=admin.id, authority=capture, name="kiosk", scope=scope, expires_in_days=5
    )
    raw = created.plaintext
    async with database.async_session() as db:
        assert await long_lived_tokens.verify_token(db, raw, scope=scope) is not None
        with arriving_from_afar():
            assert await long_lived_tokens.verify_token(db, raw, scope=scope) is None


# -- the rights -----------------------------------------------------------------------


async def test_an_administrator_from_afar_is_a_person_with_fewer_rights(async_client, db_session, admin):
    far_token = (await sign_in(db_session, admin, remote=True)).access_token
    at_home = (await async_client.get("/api/v1/auth/me")).json()
    async with client_from_afar(far_token) as far:
        from_afar = (await far.get("/api/v1/auth/me")).json()
    assert at_home["is_admin"] is True
    assert from_afar["is_admin"] is False
    rights = set(from_afar["permissions"])
    assert {"queue:create", "printers:control", "orders:update", "users:read"} <= rights
    assert not rights & SETTINGS_RIGHTS  # closed by default
    assert not rights & NEVER_RIGHTS
    assert "updates:apply" not in rights


async def test_a_person_from_afar_has_no_right_they_lack_at_home(async_client, db_session, worker):
    async with client_from_afar((await sign_in(db_session, worker, remote=True)).access_token) as far:
        assert (await far.get("/api/v1/auth/me")).json()["permissions"] == ["orders:update", "printers:read"]


async def test_the_gates_refuse_what_the_list_closes(async_client, db_session, admin, remote_rules):  # noqa: F811
    async with client_from_afar((await sign_in(db_session, admin, remote=True)).access_token) as far:
        assert (await far.get("/api/v1/customers/")).status_code == 200
        remote_rules.take({"workshop": "hidden"}, None, None)
        assert (await far.get("/api/v1/customers/")).status_code == 403
    assert (await async_client.get("/api/v1/customers/")).status_code == 200


async def test_what_asks_for_an_administrator_refuses_from_afar(async_client, db_session, admin, worker):
    async with client_from_afar((await sign_in(db_session, admin, remote=True)).access_token) as far:
        body = {"username": "another", "password": "Str0ng!Passw0rd"}
        assert (await far.post("/api/v1/users/", json=body)).status_code == 403
        # This one reads the person again in its own transaction before it asks.
        assert (await far.post("/api/v1/auth/advanced-auth/disable")).status_code == 403


async def test_any_record_of_a_person_read_from_afar_is_limited(async_client, db_session, admin):
    async with database.async_session() as db:
        with arriving_from_afar():
            person = await db.get(User, admin.id)
            assert arrived_remote()
            assert person.is_administrator and not person.is_admin
            assert person.has_permission("queue:create") and not person.has_permission("settings:update")
        assert person.is_admin and person.has_permission("settings:update")


async def test_the_accounts_own_facts_stay_true_from_afar(async_client, db_session, admin, worker):
    async with client_from_afar((await sign_in(db_session, admin, remote=True)).access_token) as far:
        people = {p["username"]: p for p in (await far.get("/api/v1/users/")).json()}
    at_home = {p["username"]: p for p in (await async_client.get("/api/v1/users/")).json()}
    assert people == at_home
    assert people["test_admin"]["is_admin"] is True


async def test_administrators_are_told_whichever_side_the_news_comes_from(async_client, db_session, admin):
    from backend.app.services.notification_inbox import stage_admin_event

    with arriving_from_afar():
        batch = await stage_admin_event(
            db_session,
            event_type="equipment_needs_action",
            episode_id="remote",
            title="x",
            message="y",
            extra_data=None,
            mandatory=True,
        )
    assert admin.id in {row.user_id for row in batch.items}


# -- what goes on ---------------------------------------------------------------------


@pytest.fixture
async def live(async_client, monkeypatch):
    runtime = live_authority.LiveAuthority()
    monkeypatch.setattr(live_authority, "live_authority", runtime)
    yield runtime
    assert await runtime.shutdown(timeout=2)


async def test_two_sockets_of_one_administrator_keep_their_own_rights(
    live,
    db_session,
    admin,
    remote_rules,  # noqa: F811
):
    home = (await sign_in(db_session, admin, remote=False)).capture
    with arriving_from_afar():
        far = (await sign_in(db_session, admin, remote=True)).capture

    def descriptor(capture):
        return live_authority.LiveDescriptor(capture, ("websocket:connect",), expires=time.monotonic() + 60)

    for order in ([home, far], [far, home]):
        handles = [live.register(descriptor(capture)) for capture in order]
        try:
            outcomes, _ = await live._read(handles)
            by_side = {h.descriptor.capture.sid: outcomes[h][0].permissions for h in handles}
            assert "settings:update" in by_side[home.sid]
            assert "settings:update" not in by_side[far.sid]
            assert "orders:read" in by_side[far.sid]
            # A narrower list reaches an open socket, whatever its door was asked under.
            remote_rules.take({"workshop": "hidden"}, None, None)
            outcomes, _ = await live._read(handles)
            by_side = {h.descriptor.capture.sid: outcomes[h][0].permissions for h in handles}
            assert "orders:read" in by_side[home.sid]
            assert "orders:read" not in by_side[far.sid]
            remote_rules.take({}, None, None)
        finally:
            for handle in handles:
                live.release(handle)


async def test_work_begun_from_afar_is_finished_by_the_list_it_began_under(
    async_client,
    db_session,
    admin,
    remote_rules,  # noqa: F811
):
    """A slice takes minutes: its result is written though the list has narrowed or the term has ended since."""
    token = (await sign_in(db_session, admin, remote=True)).access_token
    with arriving_from_afar():
        begun = (await auth.resolve_jwt_authority(None, token)).capture
    remote_rules.take({"files": "view"}, None, None)
    remote_rules.close()
    async with database.async_session() as db:
        principal = await domain_authority.fresh(db, begun, permissions=("library:upload",))
        assert principal.remote is True
        with pytest.raises(HTTPException) as never:
            await domain_authority.fresh(db, begun, permissions=("settings:backup",))
        assert never.value.status_code == 403
    # A new one is refused.
    with arriving_from_afar():
        again = (await auth.resolve_jwt_authority(None, token)).capture
    async with database.async_session() as db:
        with pytest.raises(HTTPException):
            await domain_authority.fresh(db, again, permissions=("library:upload",))


async def test_work_begun_at_home_never_meets_the_list(async_client, db_session, admin):
    capture = (await sign_in(db_session, admin, remote=False)).capture
    with arriving_from_afar():  # a helper started by a request from afar also serves what began at home
        async with database.async_session() as db:
            principal = await domain_authority.fresh(db, capture, permissions=("settings:update",))
            assert principal.user.is_admin


async def test_the_printers_and_filaments_of_an_administrator_are_not_cut_by_groups_from_afar(
    async_client, db_session, admin
):
    from backend.app.core import filament_scope, printer_scope

    narrow = Group(name="Narrow", permissions=[], is_system=False, restrict_printers=True, restrict_filaments=True)
    db_session.add(narrow)
    person = (
        await db_session.execute(select(User).where(User.id == admin.id).options(selectinload(User.groups)))
    ).scalar_one()
    person.groups.append(narrow)
    await db_session.commit()
    async with database.async_session() as db:
        with arriving_from_afar():
            person = await db.get(User, admin.id)
            assert await printer_scope.user_scope(db, person) is None
            assert (await filament_scope.user_filament_scope(db, person)).unrestricted
            assert not printer_scope.user_restricted(person)
