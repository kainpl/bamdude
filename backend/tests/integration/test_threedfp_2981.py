"""3D Filament Profiles (upstream #2981, G04 N25).

The connection is a person's, written only through ``services/cloud_credentials``; a token
is sent only to the base that issued it; no 3DFP answer is ever a 401; a spool's link to a
3DFP filament is judged by the Spoolman binding identity (m266) and leaves with its spool.

3DFP itself is an ``httpx.MockTransport`` behind the shared client, so the real client code
runs: what is sent where, with which client id and user agent.
"""

from __future__ import annotations

import json
from urllib.parse import parse_qs

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.models.spool import Spool
from backend.app.models.threedfp_spool_link import ThreeDfpSpoolLink
from backend.app.models.user import User
from backend.app.services import threedfp as service

pytestmark = pytest.mark.asyncio

BASE = "https://3dfp.test/api/v1"
OTHER_BASE = "https://elsewhere.test/api/v1"
FILAMENT = {
    "id": 42,
    "brand_name": "Bambu Lab",
    "material": "PLA",
    "material_type": "Basic",
    "color": "Jade White",
    "rgb": "f5f5f0",
    "bambu_filament_id": "GFA00",
    "url": "https://3dfilamentprofiles.com/filament/details/42",
    "nominal_weight": 1000,
    "spool_weight": 250,
    "temp_min": 190,
    "temp_max": 230,
    "stores": [
        {"region": "EU", "price": 19.99, "currency": "EUR", "url": "https://3dfp.to/abc"},
        {"region": "US", "price": 18, "currency": "USD", "url": "http://3dfp.to/plain"},
        {"region": "XX", "url": "javascript:alert(1)"},
    ],
}


class Fake3dfp:
    """What 3DFP answers; records every request it saw."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.token_reply: tuple[int, dict] = (200, {"access_token": "tok-1", "token_type": "Bearer"})
        self.device_reply: tuple[int, dict] = (
            200,
            {
                "device_code": "DEV-SECRET",
                "user_code": "WXYZ-1234",
                "verification_uri": "https://3dfilamentprofiles.com/device",
                "verification_uri_complete": "https://3dfilamentprofiles.com/device?code=WXYZ-1234",
                "expires_in": 600,
                "interval": 5,
            },
        )
        self.me_reply: tuple[int, dict] = (
            200,
            {
                "account": {"email": "maker@example.com"},
                "plan": "free",
                "active_scopes": ["filaments:read"],
                "quota": {"limit": 100, "remaining": 97, "resets_at": "2027-01-01T00:00:00Z"},
                "upgrade_url": "https://3dfilamentprofiles.com/pricing",
            },
        )
        self.api_reply: tuple[int, dict, dict] | None = None
        self.on_token = None
        self.on_me = None

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path.endswith("/oauth/device/code"):
            return httpx.Response(self.device_reply[0], json=self.device_reply[1])
        if path.endswith("/oauth/token"):
            if self.on_token:
                await self.on_token()
            return httpx.Response(self.token_reply[0], json=self.token_reply[1])
        if path.endswith("/oauth/revoke"):
            return httpx.Response(200, json={})
        if self.api_reply is not None:
            status, body, headers = self.api_reply
            return httpx.Response(status, json=body, headers=headers)
        if path.endswith("/me"):
            if self.on_me:
                await self.on_me()
            return httpx.Response(self.me_reply[0], json=self.me_reply[1])
        if path.endswith("/filaments") and request.url.params.get("gtin"):
            return httpx.Response(200, json={"data": [{"id": 42, "brand_name": "Bambu Lab", "material": "PLA"}]})
        if "/filaments/" in path:
            return httpx.Response(200, json={**FILAMENT, "id": int(path.rsplit("/", 1)[1])})
        return httpx.Response(404, json={"error": {"code": "not_found", "message": "nope"}})

    def sent(self, suffix: str) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.path.endswith(suffix)]


@pytest_asyncio.fixture
async def fake(monkeypatch):
    monkeypatch.setenv("THREEDFP_BASE_URL", BASE)
    monkeypatch.delenv("THREEDFP_CLIENT_ID", raising=False)
    service.clear_filament_cache()
    fake = Fake3dfp()
    client = httpx.AsyncClient(transport=httpx.MockTransport(fake))
    service.set_shared_http_client(client)
    yield fake
    service.set_shared_http_client(None)
    service.clear_filament_cache()
    await client.aclose()


@pytest_asyncio.fixture
async def sessions(test_engine):
    yield async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)


async def _admin(sessions) -> User:
    async with sessions() as db:
        return (await db.execute(select(User).where(User.username == "test_admin"))).scalar_one()


async def _connect(async_client) -> None:
    assert (await async_client.post("/api/v1/threedfp/device/start")).status_code == 200
    resp = await async_client.post("/api/v1/threedfp/device/poll")
    assert resp.json() == {"status": "complete", "connected": True}, resp.text


# --- the client -------------------------------------------------------------


class TestTheClient:
    async def test_bamdude_asks_as_itself(self, fake):
        async with service.ThreeDfpClient() as client:
            await client.request_device_code("BamDude on farm")
        sent = fake.sent("/oauth/device/code")[0]
        form = parse_qs(sent.content.decode())
        assert form["client_id"] == ["bamdude"]
        assert form["scope"] == ["filaments:read spools:read spools:write"]
        assert sent.headers["User-Agent"].startswith("BamDude/")
        assert str(sent.url).startswith(BASE)

    async def test_the_client_id_comes_from_the_environment(self, fake, monkeypatch):
        monkeypatch.setenv("THREEDFP_CLIENT_ID", "bamdude-registered")
        async with service.ThreeDfpClient() as client:
            await client.request_device_code("x")
        assert parse_qs(fake.sent("/oauth/device/code")[0].content.decode())["client_id"] == ["bamdude-registered"]

    async def test_an_unknown_client_is_named(self, fake):
        fake.device_reply = (401, {"error": "invalid_client"})
        with pytest.raises(service.ThreeDfpError) as raised:
            async with service.ThreeDfpClient() as client:
                await client.request_device_code("x")
        assert raised.value.client_rejected

    @pytest.mark.parametrize(
        ("status", "body", "expected"),
        [
            (400, {"error": "authorization_pending"}, "authorization_pending"),
            (400, {"error": "slow_down"}, "slow_down"),
            (400, {"error": "access_denied"}, "access_denied"),
            (400, {"error": "expired_token"}, "expired_token"),
        ],
    )
    async def test_the_poll_outcomes(self, fake, status, body, expected):
        fake.token_reply = (status, body)
        async with service.ThreeDfpClient() as client:
            assert await client.poll_token("d") == expected
            assert client.token is None

    async def test_a_strange_poll_reply_raises_rather_than_ending_the_pairing(self, fake):
        fake.token_reply = (500, {"error": "server_error"})
        with pytest.raises(service.ThreeDfpError):
            async with service.ThreeDfpClient() as client:
                await client.poll_token("d")

    async def test_only_invalid_key_is_a_dead_token(self, fake):
        fake.api_reply = (401, {"error": {"code": "invalid_key", "message": "gone"}}, {})
        with pytest.raises(service.ThreeDfpError) as dead:
            async with service.ThreeDfpClient("t") as client:
                await client.me()
        assert dead.value.token_is_dead
        fake.api_reply = (401, {"error": {"code": "proxy", "message": "?"}}, {})
        with pytest.raises(service.ThreeDfpError) as other:
            async with service.ThreeDfpClient("t") as client:
                await client.me()
        assert not other.value.token_is_dead

    async def test_a_filament_is_cached_per_base_under_its_surviving_id(self, fake):
        async with service.ThreeDfpClient("t") as client:
            first = await client.get_filament(7)
            again = await client.get_filament(7)
        assert first is again
        assert len(fake.sent("/filaments/7")) == 1
        async with service.ThreeDfpClient("t", base=OTHER_BASE) as client:
            await client.get_filament(7)
        assert len(fake.sent("/filaments/7")) == 2


# --- the routes -------------------------------------------------------------


class TestConnecting:
    async def test_start_keeps_the_device_code_and_its_base(self, async_client, fake, sessions):
        resp = await async_client.post("/api/v1/threedfp/device/start")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["user_code"] == "WXYZ-1234"
        assert "device_code" not in body
        admin = await _admin(sessions)
        assert admin.threedfp_pending_device_code == "DEV-SECRET"
        assert admin.threedfp_pending_base == BASE
        assert admin.threedfp_token is None

    async def test_the_pairing_stores_the_token_with_its_base(self, async_client, fake, sessions):
        before = (await _admin(sessions)).threedfp_cloud_generation
        await _connect(async_client)
        admin = await _admin(sessions)
        assert (admin.threedfp_token, admin.threedfp_token_base, admin.threedfp_email) == (
            "tok-1",
            BASE,
            "maker@example.com",
        )
        assert admin.threedfp_pending_device_code is None and admin.threedfp_pending_base is None
        assert admin.threedfp_cloud_generation > before
        status = (await async_client.get("/api/v1/threedfp/status")).json()
        assert status == {"connected": True, "email": "maker@example.com", "reconnect": False}
        assert "tok-1" not in json.dumps(status)
        # The /me after the token went to the issuing base with the token.
        me = fake.sent("/me")[0]
        assert me.headers["Authorization"] == "Bearer tok-1" and str(me.url).startswith(BASE)

    async def test_a_pending_poll_stores_nothing(self, async_client, fake, sessions):
        await async_client.post("/api/v1/threedfp/device/start")
        fake.token_reply = (400, {"error": "authorization_pending"})
        resp = await async_client.post("/api/v1/threedfp/device/poll")
        assert resp.json() == {"status": "authorization_pending", "connected": False}
        assert (await _admin(sessions)).threedfp_pending_device_code == "DEV-SECRET"

    async def test_a_denied_pairing_ends_the_attempt(self, async_client, fake, sessions):
        await async_client.post("/api/v1/threedfp/device/start")
        fake.token_reply = (400, {"error": "access_denied"})
        assert (await async_client.post("/api/v1/threedfp/device/poll")).json()["status"] == "access_denied"
        assert (await _admin(sessions)).threedfp_pending_device_code is None

    async def test_a_poll_without_a_start_is_400(self, async_client, fake):
        assert (await async_client.post("/api/v1/threedfp/device/poll")).status_code == 400

    async def test_a_refused_client_is_a_named_502_and_stores_nothing(self, async_client, fake, sessions):
        fake.device_reply = (401, {"error": "invalid_client"})
        resp = await async_client.post("/api/v1/threedfp/device/start")
        assert resp.status_code == 502
        assert resp.json()["detail"]["error"] == "threedfp_client_rejected"
        assert (await _admin(sessions)).threedfp_pending_device_code is None

    async def test_a_pairing_overtaken_by_a_change_revokes_its_token(self, async_client, fake, sessions):
        await async_client.post("/api/v1/threedfp/device/start")

        async def disconnect_meanwhile():
            async with sessions() as db:
                await db.execute(
                    update(User)
                    .where(User.username == "test_admin")
                    .values(threedfp_cloud_generation=User.threedfp_cloud_generation + 1)
                )
                await db.commit()

        fake.on_token = disconnect_meanwhile
        resp = await async_client.post("/api/v1/threedfp/device/poll")
        assert resp.status_code == 409
        assert resp.json()["detail"]["error"] == "cloud_credentials_changed"
        assert (await _admin(sessions)).threedfp_token is None
        revoke = fake.sent("/oauth/revoke")
        assert revoke and parse_qs(revoke[0].content.decode())["token"] == ["tok-1"]


class TestTheBase:
    async def test_a_token_of_another_base_is_not_sent_there(self, async_client, fake, monkeypatch):
        await _connect(async_client)
        monkeypatch.setenv("THREEDFP_BASE_URL", OTHER_BASE)
        status = (await async_client.get("/api/v1/threedfp/status")).json()
        assert status == {"connected": False, "email": None, "reconnect": True}
        fake.requests.clear()
        resp = await async_client.get("/api/v1/threedfp/lookup", params={"q": "42"})
        assert resp.status_code == 409
        assert resp.json()["detail"]["error"] == "threedfp_not_connected"
        assert fake.requests == []

    async def test_a_pending_code_of_another_base_is_no_pairing(self, async_client, fake, monkeypatch):
        await async_client.post("/api/v1/threedfp/device/start")
        monkeypatch.setenv("THREEDFP_BASE_URL", OTHER_BASE)
        fake.requests.clear()
        assert (await async_client.post("/api/v1/threedfp/device/poll")).status_code == 400
        assert fake.requests == []

    async def test_disconnect_revokes_at_the_issuing_base(self, async_client, fake, sessions, monkeypatch):
        await _connect(async_client)
        monkeypatch.setenv("THREEDFP_BASE_URL", OTHER_BASE)
        assert (await async_client.post("/api/v1/threedfp/disconnect")).json() == {"success": True}
        admin = await _admin(sessions)
        assert admin.threedfp_token is None and admin.threedfp_token_base is None
        assert str(fake.sent("/oauth/revoke")[0].url).startswith(BASE)


class TestTheAnswers:
    async def test_the_account(self, async_client, fake):
        await _connect(async_client)
        body = (await async_client.get("/api/v1/threedfp/account")).json()
        assert body["plan"] == "free"
        assert body["quota"]["remaining"] == 97
        assert body["upgrade_url"] == "https://3dfilamentprofiles.com/pricing"

    async def test_an_account_of_a_changed_connection_is_not_shown(self, async_client, fake, sessions):
        await _connect(async_client)

        async def reconnected_meanwhile():
            async with sessions() as db:
                await db.execute(
                    update(User)
                    .where(User.username == "test_admin")
                    .values(threedfp_cloud_generation=User.threedfp_cloud_generation + 1)
                )
                await db.commit()

        fake.on_me = reconnected_meanwhile
        resp = await async_client.get("/api/v1/threedfp/account")
        assert resp.status_code == 409
        assert resp.json()["detail"]["error"] == "cloud_credentials_changed"

    async def test_lookups(self, async_client, fake):
        await _connect(async_client)
        by_code = (await async_client.get("/api/v1/threedfp/lookup", params={"q": "6975337033322"})).json()
        assert [r["id"] for r in by_code["results"]] == [42]
        by_link = (
            await async_client.get(
                "/api/v1/threedfp/lookup", params={"q": "https://3dfilamentprofiles.com/filament/details/9"}
            )
        ).json()
        assert by_link["results"][0]["id"] == 9
        record = (await async_client.get("/api/v1/threedfp/filaments/42")).json()
        assert record["rgb"] == "#F5F5F0"
        # Only https store links survive: the url ends up in an href.
        assert [s["url"] for s in record["stores"]] == ["https://3dfp.to/abc"]
        bad = await async_client.get("/api/v1/threedfp/lookup", params={"q": "PLA"})
        assert bad.status_code == 400

    async def test_a_lookup_that_finds_nothing_is_empty(self, async_client, fake):
        await _connect(async_client)
        fake.api_reply = (404, {"error": {"code": "not_found", "message": "no"}}, {})
        assert (await async_client.get("/api/v1/threedfp/lookup", params={"q": "42"})).json() == {"results": []}

    @pytest.mark.parametrize(
        ("status", "code", "headers", "answer", "error"),
        [
            (402, "plan", {}, 402, "threedfp_plan"),
            (429, "rate", {"Retry-After": "60"}, 429, "threedfp_rate_limited"),
            (500, "boom", {}, 502, "threedfp_unreachable"),
            (401, "proxy", {}, 502, "threedfp_unreachable"),
        ],
    )
    async def test_3dfp_refusals_are_never_401(
        self, async_client, fake, sessions, status, code, headers, answer, error
    ):
        await _connect(async_client)
        fake.api_reply = (status, {"error": {"code": code, "message": "x"}}, headers)
        resp = await async_client.get("/api/v1/threedfp/filaments/5")
        assert resp.status_code == answer
        assert resp.json()["detail"]["error"] == error
        if headers:
            assert resp.headers["Retry-After"] == "60"
        # Only 3DFP's own invalid_key forgets the token.
        assert (await _admin(sessions)).threedfp_token == "tok-1"

    async def test_a_dead_token_is_forgotten_and_said(self, async_client, fake, sessions):
        await _connect(async_client)
        fake.api_reply = (401, {"error": {"code": "invalid_key", "message": "revoked"}}, {})
        resp = await async_client.get("/api/v1/threedfp/account")
        assert resp.status_code == 409
        assert resp.json()["detail"]["error"] == "threedfp_disconnected"
        assert (await _admin(sessions)).threedfp_token is None

    async def test_a_refusal_reads_in_ukrainian(self, async_client, fake):
        resp = await async_client.get("/api/v1/threedfp/account", headers={"X-BamDude-Language": "uk"})
        assert resp.status_code == 409
        assert (
            resp.json()["detail"]["message"] == "3D Filament Profiles не підключено. Підключіть його в Налаштуваннях."
        )


class TestKeys:
    async def test_an_ownerless_caller_is_403_not_401(self):
        from fastapi import HTTPException

        from backend.app.api.routes.threedfp import _owner

        with pytest.raises(HTTPException) as refused:
            _owner(None, None)
        assert refused.value.status_code == 403
        assert refused.value.detail["error"] == "cloud_owner_required"

    async def test_a_key_needs_the_cloud_scope(self, async_client, fake):
        plain = (await async_client.post("/api/v1/api-keys/", json={"name": "plain"})).json()["key"]
        cloud = (await async_client.post("/api/v1/api-keys/", json={"name": "cloud", "can_access_cloud": True})).json()[
            "key"
        ]
        await _connect(async_client)
        auth = async_client.headers.pop("Authorization")
        try:
            refused = await async_client.get("/api/v1/threedfp/status", headers={"X-API-Key": plain})
            owned = await async_client.get("/api/v1/threedfp/status", headers={"X-API-Key": cloud})
        finally:
            async_client.headers["Authorization"] = auth
        assert refused.status_code == 403
        assert owned.status_code == 200 and owned.json()["connected"] is True


# --- spool links --------------------------------------------------------------


async def _spool(sessions) -> int:
    async with sessions() as db:
        spool = Spool(material="PLA")
        db.add(spool)
        await db.commit()
        return spool.id


async def _links(sessions) -> list[tuple]:
    async with sessions() as db:
        rows = (await db.execute(select(ThreeDfpSpoolLink).order_by(ThreeDfpSpoolLink.id))).scalars().all()
        return [(r.spool_id, r.spoolman_spool_id, r.spoolman_registered, r.filament_id) for r in rows]


class TestBuiltInLinks:
    async def test_link_relink_unlink(self, async_client, sessions):
        spool_id = await _spool(sessions)
        url = f"/api/v1/threedfp/spool-links/inventory/{spool_id}"
        assert (await async_client.get(url)).json() == {"filament_id": None}
        assert (await async_client.put(url, json={"filament_id": 42})).json() == {"filament_id": 42}
        assert (await async_client.put(url, json={"filament_id": 43})).json() == {"filament_id": 43}
        assert (await async_client.get(url)).json() == {"filament_id": 43}
        assert await _links(sessions) == [(spool_id, None, None, 43)]
        assert (await async_client.put(url, json={"filament_id": None})).json() == {"filament_id": None}
        assert await _links(sessions) == []

    async def test_a_missing_spool_is_404(self, async_client):
        resp = await async_client.put("/api/v1/threedfp/spool-links/inventory/999999", json={"filament_id": 1})
        assert resp.status_code == 404

    async def test_a_deleted_spool_takes_its_link(self, async_client, sessions):
        single, first, second = await _spool(sessions), await _spool(sessions), await _spool(sessions)
        for spool_id in (single, first, second):
            await async_client.put(f"/api/v1/threedfp/spool-links/inventory/{spool_id}", json={"filament_id": 7})
        assert (await async_client.delete(f"/api/v1/inventory/spools/{single}")).status_code == 200
        bulk = await async_client.post("/api/v1/inventory/spools/bulk-delete", json={"spool_ids": [first]})
        assert bulk.json()["deleted"] == 1
        assert await _links(sessions) == [(second, None, None, 7)]


class _Spoolman:
    """A Spoolman with one spool and its ``registered`` stamp."""

    def __init__(self, registered: str | None = "2026-01-02T03:04:05Z"):
        self.registered = registered
        self.gone = False
        self.down = False
        self.on_read = None

    async def get_spool(self, number):
        from backend.app.services.spoolman import SpoolmanNotFoundError, SpoolmanUnavailableError

        if self.on_read:
            self.on_read()
        if self.down:
            raise SpoolmanUnavailableError("down")
        if self.gone:
            raise SpoolmanNotFoundError("no")
        return {"id": number, "registered": self.registered}


@pytest_asyncio.fixture
async def spoolman(monkeypatch):
    from backend.app.api.routes import spoolman_inventory
    from backend.app.services import spoolman_source, spoolman_source_changes

    fake = _Spoolman()

    async def settled():
        return spoolman_source_changes.SourceSnapshot(
            generation=spoolman_source.generation(),
            base_generation=spoolman_source.base_generation(),
            enabled=True,
            url="http://spoolman.lan:7912",
        )

    async def client_for(enabled, url):
        return fake

    monkeypatch.setattr(spoolman_source_changes, "settled_snapshot", settled)
    monkeypatch.setattr(spoolman_inventory, "_client_for", client_for)
    yield fake


class TestSpoolmanLinks:
    URL = "/api/v1/threedfp/spool-links/spoolman/12"

    async def test_a_link_keeps_the_spools_stamp(self, async_client, sessions, spoolman):
        assert (await async_client.put(self.URL, json={"filament_id": 42})).status_code == 200
        assert await _links(sessions) == [(None, 12, "2026-01-02T03:04:05Z", 42)]
        assert (await async_client.get(self.URL)).json() == {"filament_id": 42}

    async def test_another_spool_under_the_number_loses_the_link(self, async_client, sessions, spoolman):
        await async_client.put(self.URL, json={"filament_id": 42})
        spoolman.registered = "2026-05-05T00:00:00Z"
        assert (await async_client.get(self.URL)).json() == {"filament_id": None}
        assert await _links(sessions) == []

    async def test_a_gone_spool_loses_the_link(self, async_client, sessions, spoolman):
        await async_client.put(self.URL, json={"filament_id": 42})
        spoolman.gone = True
        assert (await async_client.get(self.URL)).json() == {"filament_id": None}
        assert await _links(sessions) == []

    async def test_an_unstamped_link_adopts_the_stamp(self, async_client, sessions, spoolman):
        async with sessions() as db:
            db.add(ThreeDfpSpoolLink(spoolman_spool_id=12, filament_id=42))
            await db.commit()
        assert (await async_client.get(self.URL)).json() == {"filament_id": 42}
        assert await _links(sessions) == [(None, 12, "2026-01-02T03:04:05Z", 42)]

    async def test_an_unreachable_spoolman_keeps_and_shows_the_link(self, async_client, sessions, spoolman):
        await async_client.put(self.URL, json={"filament_id": 42})
        spoolman.down, spoolman.registered = True, "2026-05-05T00:00:00Z"
        assert (await async_client.get(self.URL)).json() == {"filament_id": 42}
        assert len(await _links(sessions)) == 1

    async def test_a_missing_spool_cannot_be_linked(self, async_client, sessions, spoolman):
        spoolman.gone = True
        assert (await async_client.put(self.URL, json={"filament_id": 42})).status_code == 404
        assert await _links(sessions) == []

    async def test_a_source_change_during_the_read_refuses_the_link(self, async_client, sessions, spoolman):
        from backend.app.services import spoolman_source

        def changed():
            spoolman_source._rt.generation += 1

        spoolman.on_read = changed
        resp = await async_client.put(self.URL, json={"filament_id": 42})
        assert resp.status_code == 409
        assert await _links(sessions) == []

    async def test_a_deleted_spoolman_spool_takes_its_link(self, async_client, sessions, spoolman):
        from backend.app.services import spoolman_delete, spoolman_source

        await async_client.put(self.URL, json={"filament_id": 42})
        source = spoolman_delete._Source(spoolman_source.generation(), True, "http://spoolman.lan:7912", None)
        outcome = await spoolman_delete._clean_up(12, source)
        assert outcome.warning is None
        assert await _links(sessions) == []

    async def test_a_new_spoolman_database_takes_every_spoolman_link(self, async_client, sessions, spoolman):
        from backend.app.services import spoolman_spool_identity

        built_in = await _spool(sessions)
        await async_client.put(f"/api/v1/threedfp/spool-links/inventory/{built_in}", json={"filament_id": 7})
        await async_client.put(self.URL, json={"filament_id": 42})
        async with sessions() as db:
            assert await spoolman_spool_identity.binding_counts(db) == (0, 0, 1)
            assert await spoolman_spool_identity.clear_all(db) == (0, 0, 1)
            await db.commit()
        assert await _links(sessions) == [(built_in, None, None, 7)]


class TestTheMigration:
    async def test_upgrade_adds_the_columns_and_the_table_twice_safely(self):
        from sqlalchemy import text
        from sqlalchemy.exc import IntegrityError
        from sqlalchemy.ext.asyncio import create_async_engine

        from backend.app.migrations import m304_threedfp_profiles as m304

        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        try:
            async with engine.begin() as conn:
                await conn.exec_driver_sql("CREATE TABLE users (id INTEGER PRIMARY KEY)")
                await conn.exec_driver_sql("CREATE TABLE spool (id INTEGER PRIMARY KEY)")
                await m304.upgrade(conn)
                await m304.upgrade(conn)
                columns = {row[1] for row in (await conn.exec_driver_sql("PRAGMA table_info(users)")).all()}
                assert {
                    "threedfp_token",
                    "threedfp_token_base",
                    "threedfp_email",
                    "threedfp_pending_device_code",
                    "threedfp_pending_interval",
                    "threedfp_pending_at",
                    "threedfp_pending_base",
                    "threedfp_cloud_generation",
                } <= columns
                await conn.execute(text("INSERT INTO users (id) VALUES (1)"))
                assert (await conn.exec_driver_sql("SELECT threedfp_cloud_generation FROM users")).scalar() == 0
            with pytest.raises(IntegrityError):
                async with engine.begin() as conn:
                    await conn.exec_driver_sql("INSERT INTO threedfp_spool_links (filament_id) VALUES (1)")
            # The model's shape: unique indexes of its names, no extra column constraint.
            async with engine.begin() as conn:
                indexes = {
                    row[1]: row[2]
                    for row in (await conn.exec_driver_sql("PRAGMA index_list(threedfp_spool_links)")).all()
                }
                assert indexes == {
                    "ix_threedfp_spool_links_spool_id": 1,
                    "ix_threedfp_spool_links_spoolman_spool_id": 1,
                }
                await conn.exec_driver_sql("INSERT INTO spool (id) VALUES (7)")
                await conn.exec_driver_sql("INSERT INTO threedfp_spool_links (spool_id, filament_id) VALUES (7, 1)")
            with pytest.raises(IntegrityError):
                async with engine.begin() as conn:
                    await conn.exec_driver_sql("INSERT INTO threedfp_spool_links (spool_id, filament_id) VALUES (7, 2)")
        finally:
            await engine.dispose()

    async def test_seed_grants_administrators_and_operators_once(self, sessions):
        from backend.app.migrations import m304_threedfp_profiles as m304
        from backend.app.models.group import Group

        async with sessions() as db:
            db.add_all(
                [
                    Group(name="Administrators", description="", is_system=True, permissions=[]),
                    Group(name="Operators", description="", is_system=True, permissions=[]),
                    Group(name="Viewers", description="", is_system=True, permissions=[]),
                    Group(name="Shop", description="", is_system=False, permissions=["orca_cloud:auth"]),
                ]
            )
            await db.commit()
        await m304.seed(sessions)
        await m304.seed(sessions)
        async with sessions() as db:
            perms = {g.name: g.permissions for g in (await db.execute(select(Group))).scalars().all()}
        assert perms["Administrators"].count("threedfp:auth") == 1
        assert perms["Operators"].count("threedfp:auth") == 1
        assert "threedfp:auth" not in perms["Viewers"]
        assert "threedfp:auth" not in perms["Shop"]
