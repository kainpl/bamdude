"""Integration tests for the Kotushkin connection and price lookups.

A fake Kotushkin (``httpx.MockTransport``) answers the OAuth device flow and
the catalogue the way kotushkin.com does: one-use refresh tokens (a reused one
is recorded — it would disconnect a real installation), 401 for an unknown
access token, the 5-kind item limit.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select

from backend.app.core.sensitive_settings import is_sensitive_setting
from backend.app.models.settings import Settings
from backend.app.services import kotushkin as kt


class FakeKotushkin:
    def __init__(self) -> None:
        self.approved = False
        self.denied = False
        self.access: set[str] = set()
        self.refresh: set[str] = set()
        self.used_refresh: set[str] = set()
        self.reused: list[str] = []
        self.revoked: list[str] = []
        self.calls: list[str] = []
        self.issued = 0
        self.items_opened: set[int] = set()
        self.lose_refresh_answer = False
        self.refresh_delay = 0.0
        self.blocked = False
        self.user_agents: list[str] = []
        self.item_fails = False

    def _pair(self) -> dict:
        self.issued += 1
        at, rt = f"kt_at_{self.issued}", f"kt_rt_{self.issued}"
        self.access.add(at)
        self.refresh.add(rt)
        return {"access_token": at, "refresh_token": rt, "token_type": "Bearer", "expires_in": 3600}

    async def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append(path)
        self.user_agents.append(request.headers.get("User-Agent", ""))
        if request.method == "POST":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            assert form.get("client_id") == "bamdude"
            if path == "/oauth/device/code":
                return httpx.Response(
                    200,
                    json={
                        "device_code": "DEVICE-SECRET",
                        "user_code": "K7MQ-4XHT-9RPB-2WZC",
                        "verification_uri": "https://kotushkin.com/connect",
                        "verification_uri_complete": "https://kotushkin.com/connect?code=K7MQ-4XHT-9RPB-2WZC",
                        "expires_in": 900,
                        "interval": 5,
                    },
                )
            if path == "/oauth/token":
                if form["grant_type"].endswith("device_code"):
                    assert form["device_code"] == "DEVICE-SECRET"
                    if self.denied:
                        return httpx.Response(400, json={"error": "access_denied"})
                    if not self.approved:
                        return httpx.Response(400, json={"error": "authorization_pending"})
                    self.approved = False  # a device code is redeemed once
                    return httpx.Response(200, json=self._pair())
                rt = form["refresh_token"]
                if rt in self.used_refresh:
                    self.reused.append(rt)
                    return httpx.Response(400, json={"error": "invalid_grant"})
                if rt not in self.refresh:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                if self.refresh_delay:
                    await asyncio.sleep(self.refresh_delay)
                self.refresh.discard(rt)
                self.used_refresh.add(rt)
                self.access.clear()
                if self.lose_refresh_answer:
                    raise httpx.ReadTimeout("lost", request=request)
                return httpx.Response(200, json=self._pair())
            if path == "/oauth/revoke":
                self.revoked.append(form["token"])
                return httpx.Response(200, json={})
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer ") or auth[7:] not in self.access:
            return httpx.Response(401, json={"ok": False, "code": "invalid_token"})
        if self.blocked:
            return httpx.Response(403, json={"ok": False, "code": "blocked", "error": "Доступ заблоковано"})
        if path == "/api/v1/products":
            return httpx.Response(
                200,
                json={
                    "grouped": True,
                    "total": 1,
                    "page": 0,
                    "size": 20,
                    "items": [
                        {
                            "title": "Bambu PLA Basic Black 1 kg",
                            "path": "/p/8548-bambu-pla-basic-black",
                            "brand": "Bambu Lab",
                            "material": "PLA",
                            "color_label": "⚫ Чорний",
                            "weight_g": 1000,
                            "diameter": "1.75",
                            "grouped": 3,
                            "image": "/img/8548.webp",
                        }
                    ],
                },
            )
        if path == "/api/v1/item":
            if self.item_fails:
                return httpx.Response(500, json={})
            item_id = int(request.url.params["id"])
            if item_id not in self.items_opened and len(self.items_opened) >= 5:
                return httpx.Response(403, json={"ok": False, "error": "Ліміт: до 5 видів філаменту."})
            self.items_opened.add(item_id)
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "item": {
                        "title": "Bambu PLA Basic Black 1 kg",
                        "path": f"/p/{item_id}-slug",
                        "brand": "Bambu Lab",
                        "material": "PLA",
                        "color_label": "Чорний",
                        "weight_g": 1000,
                        "price": 899,
                        "per_kg": 899,
                        "in_stock": True,
                    },
                    "offers": [
                        {"shop": "B", "price": 950, "in_stock": True, "buy": f"/go/{item_id}?s=api&ref=bamdude"},
                        {"shop": "C", "price": 700, "in_stock": False, "buy": "/go/2"},
                        {"shop": "A", "price": 899, "in_stock": True, "buy": "javascript:alert(1)"},
                    ],
                    "history_stats": {"min": 850, "max": 990, "points": 30},
                },
            )
        return httpx.Response(404, json={})


@pytest.fixture
async def fake():
    server = FakeKotushkin()
    client = httpx.AsyncClient(transport=httpx.MockTransport(server.handler), follow_redirects=False)
    kt.set_shared_http_client(client)
    kt.reset_cache()
    yield server
    kt.set_shared_http_client(None)
    kt.reset_cache()
    await client.aclose()


async def _connect(client: AsyncClient, fake: FakeKotushkin) -> None:
    resp = await client.post("/api/v1/kotushkin/device/start")
    assert resp.status_code == 200, resp.text
    fake.approved = True
    resp = await client.post("/api/v1/kotushkin/device/poll")
    assert resp.json() == {"status": "complete", "connected": True, "interval": None}


async def _stored(db_session) -> dict[str, str]:
    rows = await db_session.execute(
        select(Settings.key, Settings.value)
        .where(Settings.key.like("kotushkin_%"))
        .execution_options(populate_existing=True)
    )
    result = dict(rows.all())
    await db_session.rollback()
    return result


async def _expire_access(db_session) -> None:
    row = await db_session.scalar(select(Settings).where(Settings.key == kt.K_EXPIRES))
    row.value = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    await db_session.commit()


@pytest.mark.asyncio
async def test_pairing_keeps_the_device_code_and_tokens_server_side(async_client, fake, db_session):
    resp = await async_client.post("/api/v1/kotushkin/device/start")
    assert resp.status_code == 200
    body = resp.json()
    assert body["user_code"] == "K7MQ-4XHT-9RPB-2WZC"
    assert body["verification_uri_complete"].endswith("code=K7MQ-4XHT-9RPB-2WZC")
    assert "DEVICE-SECRET" not in resp.text

    status = (await async_client.get("/api/v1/kotushkin/status")).json()
    assert status["connected"] is False and status["pairing_in_progress"] is True
    assert status["pairing"]["user_code"] == "K7MQ-4XHT-9RPB-2WZC"

    pending = await async_client.post("/api/v1/kotushkin/device/poll")
    assert pending.json()["status"] == "authorization_pending"

    fake.approved = True
    done = await async_client.post("/api/v1/kotushkin/device/poll")
    assert done.json()["connected"] is True
    assert fake.user_agents[0].startswith("BamDude/")

    status = await async_client.get("/api/v1/kotushkin/status")
    assert status.json()["connected"] is True and status.json()["pairing"] is None
    settings = await async_client.get("/api/v1/settings")
    for text in (status.text, settings.text):
        assert "kt_at_" not in text and "kt_rt_" not in text and "DEVICE-SECRET" not in text
    stored = await _stored(db_session)
    assert stored[kt.K_ACCESS] == "kt_at_1" and stored[kt.K_REFRESH] == "kt_rt_1"
    assert kt.K_DEVICE not in stored


@pytest.mark.asyncio
async def test_denied_pairing_is_forgotten(async_client, fake, db_session):
    await async_client.post("/api/v1/kotushkin/device/start")
    fake.denied = True
    resp = await async_client.post("/api/v1/kotushkin/device/poll")
    assert resp.json() == {"status": "access_denied", "connected": False, "interval": None}
    assert kt.K_DEVICE not in await _stored(db_session)
    again = await async_client.post("/api/v1/kotushkin/device/poll")
    assert again.status_code == 409 and again.json()["detail"]["error"] == "kotushkin_no_pairing"


@pytest.mark.asyncio
async def test_reading_before_connecting_is_refused_with_a_code(async_client, fake):
    resp = await async_client.get("/api/v1/kotushkin/search", params={"q": "PLA"})
    assert resp.status_code == 409
    assert resp.json()["detail"]["error"] == "kotushkin_not_connected"
    assert fake.calls == []


@pytest.mark.asyncio
async def test_search_and_item_prices(async_client, fake):
    await _connect(async_client, fake)
    resp = await async_client.get("/api/v1/kotushkin/search", params={"q": "PLA black"})
    assert resp.status_code == 200, resp.text
    item = resp.json()["items"][0]
    assert item["id"] == 8548 and item["shops"] == 3
    assert item["color"] == "Чорний"
    assert item["url"] == "https://kotushkin.com/p/8548-bambu-pla-basic-black"

    calls = len(fake.calls)
    await async_client.get("/api/v1/kotushkin/search", params={"q": "PLA black"})
    assert len(fake.calls) == calls  # cached

    resp = await async_client.get("/api/v1/kotushkin/items/8548")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    # In stock first, cheapest first; a non-http link is dropped.
    assert [o["shop"] for o in body["offers"]] == ["A", "B", "C"]
    assert body["offers"][0]["url"] is None
    assert body["offers"][1]["url"] == "https://kotushkin.com/go/8548?s=api&ref=bamdude"
    assert body["price_min"] == 850

    status = (await async_client.get("/api/v1/kotushkin/status")).json()
    assert status["items"]["used"] == 1 and status["items"]["ids"] == [8548]


@pytest.mark.asyncio
async def test_a_sixth_kind_is_refused_before_any_request(async_client, fake):
    await _connect(async_client, fake)
    for item_id in range(1, 6):
        assert (await async_client.get(f"/api/v1/kotushkin/items/{item_id}")).status_code == 200
    calls = len(fake.calls)
    resp = await async_client.get("/api/v1/kotushkin/items/6")
    assert resp.status_code == 403
    assert resp.json()["detail"]["error"] == "kotushkin_items_limit"
    assert len(fake.calls) == calls  # Kotushkin was not asked
    kt.reset_cache()
    assert (await async_client.get("/api/v1/kotushkin/items/3")).status_code == 200  # a known kind still opens


@pytest.mark.asyncio
async def test_kotushkin_limit_refusal_stops_further_new_kinds(async_client, fake):
    await _connect(async_client, fake)
    fake.items_opened = {101, 102, 103, 104, 105}  # used from elsewhere on the same account
    resp = await async_client.get("/api/v1/kotushkin/items/7")
    assert resp.status_code == 403 and resp.json()["detail"]["error"] == "kotushkin_items_limit"
    calls = len(fake.calls)
    resp = await async_client.get("/api/v1/kotushkin/items/8")
    assert resp.status_code == 403
    assert len(fake.calls) == calls  # backed off locally


@pytest.mark.asyncio
async def test_concurrent_reads_refresh_once(async_client, fake, db_session):
    await _connect(async_client, fake)
    await _expire_access(db_session)
    fake.refresh_delay = 0.05
    answers = await asyncio.gather(*(async_client.get(f"/api/v1/kotushkin/items/{i}") for i in (11, 12, 13)))
    assert [a.status_code for a in answers] == [200, 200, 200]
    assert fake.calls.count("/oauth/token") == 2  # the pairing + exactly one refresh
    assert fake.reused == []
    stored = await _stored(db_session)
    assert stored[kt.K_REFRESH] == "kt_rt_2" and kt.K_REFRESH_CLAIMED not in stored


@pytest.mark.asyncio
async def test_a_401_refreshes_and_repeats_once(async_client, fake):
    await _connect(async_client, fake)
    fake.access.clear()  # Kotushkin no longer knows the access token
    resp = await async_client.get("/api/v1/kotushkin/search", params={"q": "PETG"})
    assert resp.status_code == 200
    assert fake.reused == []


@pytest.mark.asyncio
async def test_a_lost_refresh_answer_ends_the_connection_without_resending(async_client, fake, db_session):
    await _connect(async_client, fake)
    await _expire_access(db_session)
    fake.lose_refresh_answer = True
    resp = await async_client.get("/api/v1/kotushkin/search", params={"q": "PLA"})
    assert resp.status_code == 401
    assert resp.json()["detail"]["error"] == "kotushkin_reconnect"
    resp = await async_client.get("/api/v1/kotushkin/search", params={"q": "ABS"})
    assert resp.json()["detail"]["error"] == "kotushkin_not_connected"
    assert fake.reused == []
    assert kt.K_REFRESH not in await _stored(db_session)


@pytest.mark.asyncio
async def test_blocked_is_reported_with_its_code(async_client, fake):
    await _connect(async_client, fake)
    fake.blocked = True
    resp = await async_client.get("/api/v1/kotushkin/search", params={"q": "PLA"})
    assert resp.status_code == 403 and resp.json()["detail"]["error"] == "kotushkin_blocked"


@pytest.mark.asyncio
async def test_disconnect_forgets_and_revokes(async_client, fake, db_session):
    await _connect(async_client, fake)
    resp = await async_client.post("/api/v1/kotushkin/disconnect")
    assert resp.status_code == 200
    assert fake.revoked == ["kt_rt_1"]
    stored = await _stored(db_session)
    assert kt.K_ACCESS not in stored and kt.K_REFRESH not in stored
    assert (await async_client.get("/api/v1/kotushkin/status")).json()["connected"] is False


@pytest.mark.asyncio
async def test_status_shows_no_code_to_a_reader_without_settings_update(async_client, fake, monkeypatch):
    await async_client.post("/api/v1/kotushkin/device/start")
    from backend.app.models.user import User

    real = User.has_permission
    monkeypatch.setattr(User, "has_permission", lambda self, p: False if p == "settings:update" else real(self, p))
    status = (await async_client.get("/api/v1/kotushkin/status")).json()
    assert status["pairing_in_progress"] is True and status["pairing"] is None


def test_every_secret_key_is_covered_by_the_support_and_log_policy():
    for key in kt.SECRET_KEYS:
        assert is_sensitive_setting(key), key


def test_item_id_comes_only_from_a_product_path():
    assert kt.item_id_from_path("/p/8548-bambu-pla") == 8548
    assert kt.item_id_from_path("/p/8548") == 8548
    assert kt.item_id_from_path("https://evil/p/1") is None
    assert kt.item_id_from_path("/p/1/../x") is None
    assert json.dumps(kt.items_usage(kt.Stored({})), default=str)


@pytest.mark.asyncio
async def test_a_pair_of_another_base_is_never_sent_there(async_client, fake, monkeypatch):
    """A retained credential belongs to the base that issued it: under another ``KOTUSHKIN_API_BASE`` the stored
    pair counts as absent and nothing is sent, and back under its own base it works again."""
    await _connect(async_client, fake)
    monkeypatch.setenv("KOTUSHKIN_API_BASE", "https://other.example")
    calls = len(fake.calls)
    assert (await async_client.get("/api/v1/kotushkin/status")).json()["connected"] is False
    resp = await async_client.get("/api/v1/kotushkin/search", params={"q": "PLA"})
    assert resp.json()["detail"]["error"] == "kotushkin_not_connected"
    assert (await async_client.post("/api/v1/kotushkin/disconnect")).status_code == 200
    assert len(fake.calls) == calls and fake.revoked == []  # no token, not even a revoke, left for the other base


@pytest.mark.asyncio
async def test_back_under_its_own_base_the_pair_works_again(async_client, fake, monkeypatch):
    await _connect(async_client, fake)
    monkeypatch.setenv("KOTUSHKIN_API_BASE", "https://other.example")
    assert (await async_client.get("/api/v1/kotushkin/status")).json()["connected"] is False
    monkeypatch.delenv("KOTUSHKIN_API_BASE")
    assert (await async_client.get("/api/v1/kotushkin/search", params={"q": "PLA"})).status_code == 200


@pytest.mark.asyncio
async def test_a_new_pairing_under_another_base_forgets_the_old_pair(async_client, fake, db_session, monkeypatch):
    await _connect(async_client, fake)
    monkeypatch.setenv("KOTUSHKIN_API_BASE", "https://other.example")
    assert (await async_client.post("/api/v1/kotushkin/device/start")).status_code == 200
    stored = await _stored(db_session)
    assert kt.K_ACCESS not in stored and kt.K_REFRESH not in stored and kt.K_CONNECTED_AT not in stored
    assert stored[kt.K_BASE] == "https://other.example"
    assert fake.revoked == []


@pytest.mark.asyncio
async def test_two_new_kinds_at_once_never_send_a_sixth(async_client, fake):
    """The place is taken under the installation anchor before the request: with four kinds open, two people
    opening two new kinds at once send Kotushkin one request, and the other is refused here."""
    await _connect(async_client, fake)
    for item_id in (11, 12, 13, 14):
        assert (await async_client.get(f"/api/v1/kotushkin/items/{item_id}")).status_code == 200
    answers = await asyncio.gather(*(async_client.get(f"/api/v1/kotushkin/items/{i}") for i in (15, 16)))
    assert sorted(a.status_code for a in answers) == [200, 403]
    refused = next(a for a in answers if a.status_code == 403)
    assert refused.json()["detail"]["error"] == "kotushkin_items_limit"
    assert fake.calls.count("/api/v1/item") == 5 and len(fake.items_opened) == 5


@pytest.mark.asyncio
async def test_a_failed_price_read_gives_its_place_back(async_client, fake):
    await _connect(async_client, fake)
    fake.item_fails = True
    resp = await async_client.get("/api/v1/kotushkin/items/21")
    assert resp.json()["detail"]["error"] == "kotushkin_unreachable"
    assert (await async_client.get("/api/v1/kotushkin/status")).json()["items"]["used"] == 0
    fake.item_fails = False
    assert (await async_client.get("/api/v1/kotushkin/items/21")).status_code == 200
    assert (await async_client.get("/api/v1/kotushkin/status")).json()["items"]["used"] == 1


@pytest.mark.asyncio
async def test_no_kotushkin_key_reaches_the_git_backup(async_client, fake, db_session):
    """The connection is this installation's: its tokens, the pending code and the state that goes with them stay
    out of ``settings/app_settings.json`` (a Git restore takes none of them back either)."""
    from backend.app.services.git_backup import GitBackupService

    await _connect(async_client, fake)
    assert (await async_client.get("/api/v1/kotushkin/items/31")).status_code == 200
    assert {kt.K_ACCESS, kt.K_REFRESH, kt.K_ITEMS, kt.K_BASE} <= set(await _stored(db_session))
    files: dict = {}
    await GitBackupService()._collect_settings(db_session, files)
    exported = files["settings/app_settings.json"]["settings"]
    assert [key for key in exported if key.startswith("kotushkin_")] == []


@pytest.mark.asyncio
async def test_the_weeks_bookkeeping_is_no_change_of_the_connection(async_client, fake, db_session):
    """Opening a filament writes the week's places, never the connection's generation: a refresh in flight that
    compares the generation would otherwise drop its new pair and disconnect a farm nobody disconnected."""
    await _connect(async_client, fake)
    before = (await kt.load(db_session)).generation
    await db_session.rollback()
    assert (await async_client.get("/api/v1/kotushkin/items/51")).status_code == 200
    assert (await kt.load(db_session)).generation == before
    await db_session.rollback()
