"""What is another thing from afar: a camera, the addresses BamDude gives out, a forgotten password."""

from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import func, select
from starlette.responses import Response

from backend.app.api.routes import camera, mfa
from backend.app.core.remote_arrival import arriving_from_afar
from backend.app.models.cloud_link import CloudLinkPrinter
from backend.app.models.oidc_provider import OIDCProvider, UserOIDCLink
from backend.app.models.settings import Settings
from backend.app.models.user import User
from backend.app.services import ldap_service
from backend.app.services.live_media import MEDIA_ROUTES
from backend.app.services.remote_access.page import own_page
from backend.app.services.remote_access.routes import LIVE_VIDEO
from backend.tests.integration.test_g01_f_oidc import oidc_flow, signing_key  # noqa: F401
from backend.tests.remote_fixtures import FARM, client_from_afar, remote_rules, sign_in  # noqa: F401

pytestmark = [pytest.mark.asyncio, pytest.mark.integration, pytest.mark.usefixtures("remote_rules")]


@pytest.fixture
async def admin(async_client, db_session):
    return (await db_session.execute(select(User).where(User.username == "test_admin"))).scalar_one()


@pytest.fixture
async def far(db_session, admin):
    async with client_from_afar((await sign_in(db_session, admin, remote=True)).access_token) as client:
        yield client


# -- the camera ----------------------------------------------------------------------


@pytest.mark.parametrize("path", sorted(LIVE_VIDEO))
async def test_live_video_is_refused_before_the_camera_is_asked(async_client, far, path):
    url = "/api/v1" + path.format(printer_id=999, camera_id=999)
    answer = await far.get(url)
    assert (answer.status_code, answer.json()["detail"]["error"]) == (403, "remote_snapshot_only")
    assert (await async_client.get(url)).status_code == 404


async def test_every_live_video_is_named():
    assert {path for path in MEDIA_ROUTES if path.endswith("/stream")} == LIVE_VIDEO


async def test_a_camera_that_is_hidden_says_no_more_than_that(far, remote_rules):  # noqa: F811
    remote_rules.take({"camera": "hidden"}, None, None)
    answer = await far.get("/api/v1/printers/999/camera/stream")
    assert (answer.status_code, answer.json()["detail"]["error"]) == (403, "remote_not_allowed")


async def test_a_picture_of_the_camera_comes_from_afar(far, db_session, printer_factory, monkeypatch):
    printer = await printer_factory()
    db_session.add(CloudLinkPrinter(printer_id=printer.id))
    await db_session.commit()

    async def picture(asked, poll=None):
        return Response(b"picture of %d" % asked.id, media_type="image/jpeg")

    monkeypatch.setattr(camera, "take_snapshot", picture)
    answer = await far.get(f"/api/v1/printers/{printer.id}/camera/snapshot")
    assert (answer.status_code, answer.content) == (200, b"picture of %d" % printer.id)


# -- signing in through a provider ---------------------------------------------------


async def test_a_sign_in_through_a_provider_stays_on_the_address_it_began_at(
    async_client,
    db_session,
    oidc_flow,  # noqa: F811
    monkeypatch,
):
    db_session.add(Settings(key="external_url", value="http://farm.lan:8000"))
    await db_session.commit()
    start, _ = oidc_flow
    idp = type(mfa.httpx.AsyncClient())
    exchange, told, sent = idp.post, [], []

    async def post(self, url, **kwargs):
        told.append(kwargs["data"]["redirect_uri"])
        return await exchange(self, url, **kwargs)

    async def keep(response):
        if response.request.url.path.endswith("/oidc/callback"):
            sent.append(response.headers["location"].split("#")[0])

    monkeypatch.setattr(idp, "post", post)
    async_client.event_hooks["response"].append(keep)
    async_client.base_url = FARM
    provider = (await async_client.get("/api/v1/auth/oidc/providers")).json()[0]["id"]

    async def asked():
        answer = await async_client.get(f"/api/v1/auth/oidc/authorize/{provider}")
        return parse_qs(urlsplit(answer.json()["auth_url"]).query)["redirect_uri"]

    with arriving_from_afar():
        assert await asked() == [f"{FARM}/api/v1/auth/oidc/callback"]
        _, token = await start()
        signed_in = await async_client.post("/api/v1/auth/oidc/exchange", json={"oidc_token": token})
        assert signed_in.status_code == 200, signed_in.text
        headers = {"Authorization": f"Bearer {signed_in.json()['access_token']}"}
        assert (await async_client.get("/api/v1/auth/me", headers=headers)).json()["is_admin"] is False
    assert (await async_client.get("/api/v1/auth/me", headers=headers)).status_code == 401
    assert await asked() == ["http://farm.lan:8000/api/v1/auth/oidc/callback"]
    await start()
    assert told == [f"{FARM}/api/v1/auth/oidc/callback", "http://farm.lan:8000/api/v1/auth/oidc/callback"]
    assert sent == [f"{FARM}/login", "http://farm.lan:8000/login"]


# -- nobody gets an account from afar ------------------------------------------------


@pytest.fixture
def nobody_here(async_client, db_session, oidc_flow, monkeypatch):  # noqa: F811
    """A person whom the provider knows and the farm does not; what the callback sends them back with."""
    start, user = oidc_flow

    async def come(known_here: bool, **provider):
        row = await db_session.scalar(select(OIDCProvider))
        for name, value in provider.items():
            setattr(row, name, value)
        for link in (await db_session.scalars(select(UserOIDCLink))).all():
            await db_session.delete(link)
        user.auth_source, user.email = "local", "f@example.com" if known_here else None
        await db_session.commit()
        monkeypatch.setattr(mfa, "_resolve_provider_email", lambda *_: "f@example.com")
        try:
            await start()
        except AssertionError as left:  # ``start`` looks for the token of a sign-in
            return parse_qs(urlsplit(str(left).splitlines()[0]).query).get("oidc_error", [""])[0]
        return "signed in"

    return come


async def people(db_session) -> tuple[int, int]:
    return await db_session.scalar(select(func.count(User.id))), await db_session.scalar(
        select(func.count(UserOIDCLink.id))
    )


@pytest.mark.parametrize("how", ["created", "linked"])
async def test_a_provider_makes_no_account_and_no_link_from_afar(db_session, nobody_here, how):
    known = how == "linked"
    allowed = {"known_here": known, "auto_create_users": not known, "auto_link_existing_accounts": known}
    before = await db_session.scalar(select(func.count(User.id)))
    with arriving_from_afar():
        assert await nobody_here(**allowed) == "first_sign_in_at_home"
    assert await people(db_session) == (before, 0)
    assert await nobody_here(**allowed) == "signed in"
    assert await people(db_session) == (before + (not known), 1)


async def test_a_directory_makes_no_account_from_afar(async_client, db_session, monkeypatch):
    values = {
        "ldap_enabled": "true",
        "ldap_server_url": "ldap://dc.example.com",
        "ldap_search_base": "DC=example,DC=com",
        "ldap_auto_provision": "true",
    }
    db_session.add_all([Settings(key=key, value=value) for key, value in values.items()])
    await db_session.commit()
    person = ldap_service.LDAPUserInfo("newcomer", "n@example.com", "N", [])
    monkeypatch.setattr(ldap_service, "authenticate_ldap_user", lambda *_: person)
    body = {"username": "newcomer", "password": "right"}
    async with client_from_afar() as stranger:
        refused = await stranger.post("/api/v1/auth/login", json=body)
        assert (refused.status_code, refused.json()["detail"]["error"]) == (403, "first_sign_in_at_home")
        assert await db_session.scalar(select(User.id).where(User.username == "newcomer")) is None
        assert (await async_client.post("/api/v1/auth/login", json=body)).status_code == 200
        assert (await stranger.post("/api/v1/auth/login", json=body)).status_code == 200


# -- who guesses from afar -----------------------------------------------------------


async def test_guessing_from_afar_shuts_nobody_out_at_home(async_client, db_session, admin):
    from backend.app.core.auth import get_password_hash
    from backend.app.core.rate_limit import MAX_LOGIN_ATTEMPTS_PER_USERNAME

    admin.password_hash = get_password_hash("Right-1-password")
    await db_session.commit()
    right = {"username": admin.username, "password": "Right-1-password"}
    async with client_from_afar() as stranger:
        for _ in range(MAX_LOGIN_ATTEMPTS_PER_USERNAME):
            answer = await stranger.post("/api/v1/auth/login", json={**right, "password": "guess"})
            assert answer.status_code == 401, answer.text
        assert (await stranger.post("/api/v1/auth/login", json=right)).status_code == 429
        assert (await async_client.post("/api/v1/auth/login", json=right)).status_code == 200
        # Nor does a sign-in at home give whoever guesses another ten.
        assert (await stranger.post("/api/v1/auth/login", json=right)).status_code == 429


async def test_every_limit_of_a_sign_in_counts_each_side_by_itself(db_session):
    from fastapi import HTTPException

    from backend.app.core import rate_limit
    from backend.app.models.auth_ephemeral import AuthRateLimitEvent, EventType

    assert mfa.check_rate_limit is rate_limit.check_rate_limit
    assert mfa.record_failed_attempt is rate_limit.record_failed_attempt
    longest = AuthRateLimitEvent.__table__.c.event_type.type.length
    with arriving_from_afar():
        for event in EventType:
            assert len(rate_limit.event_here(event)) <= longest
        for _ in range(rate_limit.MAX_2FA_ATTEMPTS):
            await rate_limit.record_failed_attempt(db_session, "Person")
        for _ in range(mfa.MAX_EMAIL_OTP_SENDS):
            await mfa.record_email_otp_send(db_session, "Person")
        with pytest.raises(HTTPException):
            await rate_limit.check_rate_limit(db_session, "person")
        with pytest.raises(HTTPException):
            await mfa.check_email_otp_send_rate(db_session, "person")
    await rate_limit.check_rate_limit(db_session, "person")
    await mfa.check_email_otp_send_rate(db_session, "person")


# -- labels --------------------------------------------------------------------------


@pytest.fixture
async def label(async_client):
    spool = await async_client.post("/api/v1/inventory/spools", json={"material": "PLA", "label_weight": 1000})
    assert spool.status_code in (200, 201), spool.text
    return {"spools": [{"id": spool.json()["id"]}], "template": "box_62x29"}


async def test_a_label_printed_from_afar_does_not_lead_to_the_tunnel(async_client, far, db_session, label, monkeypatch):
    monkeypatch.delenv("APP_URL", raising=False)
    refused = await far.post("/api/v1/inventory/labels", json=label)
    assert (refused.status_code, refused.json()["detail"]["error"]) == (409, "external_url_needed"), refused.text
    assert (await async_client.post("/api/v1/inventory/labels", json=label)).status_code == 200
    db_session.add(Settings(key="external_url", value="http://farm.lan:8000"))
    await db_session.commit()
    assert (await far.post("/api/v1/inventory/labels", json=label)).status_code == 200


# -- the page ------------------------------------------------------------------------


async def test_only_a_page_opened_from_afar_is_told_so_and_which_files_it_should_be(async_client, far):
    home = (await async_client.get("/api/v1/auth/status")).json()
    assert home == {"auth_enabled": True, "requires_setup": False}
    told = (await far.get("/api/v1/auth/status")).json()
    assert told == {**home, "remote": True, "page_entry": list((await own_page()).entry)}
    assert told["page_entry"]


# -- a forgotten password ------------------------------------------------------------


async def test_a_forgotten_password_is_a_matter_for_home(async_client, far, monkeypatch):
    from backend.app.api.routes import auth

    async def smtp(db):
        return object()

    monkeypatch.setattr(auth, "get_smtp_settings", smtp)
    path = "/api/v1/auth/advanced-auth/status"
    assert (await async_client.get(path)).json()["password_reset_available"] is True
    assert (await far.get(path)).json()["password_reset_available"] is False
    asked = await far.post("/api/v1/auth/forgot-password", json={"email": "a@example.com"})
    assert (asked.status_code, asked.json()["detail"]["error"]) == (403, "remote_not_allowed")
