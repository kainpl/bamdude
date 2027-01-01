"""What is another thing from afar: a camera, the addresses BamDude gives out, a forgotten password."""

from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import select
from starlette.responses import Response

from backend.app.api.routes import camera, mfa
from backend.app.core.remote_arrival import arriving_from_afar
from backend.app.models.cloud_link import CloudLinkPrinter
from backend.app.models.settings import Settings
from backend.app.models.user import User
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
