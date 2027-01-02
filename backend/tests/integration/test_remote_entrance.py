"""The entrance for the tunnel, over a real socket."""

import asyncio
import contextlib
import logging
import signal
import socket
import time

import httpx
import psutil
import pytest
import websockets
from fastapi import FastAPI, Request, WebSocket
from sqlalchemy import select
from starlette.responses import JSONResponse, StreamingResponse

from backend.app.core.remote_arrival import arrived_remote
from backend.app.models.user import User
from backend.app.services.remote_access.entrance import RemoteEntrance, kept_by_the_browser_alone
from backend.tests.remote_fixtures import remote_rules, sign_in  # noqa: F401

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("remote_rules")]

HOST = "abcdefghij.bamdude.farm"
VISITOR = "203.0.113.7"


def small_app():
    app = FastAPI()
    app.state.events = []

    @app.get("/api/v1/who")
    async def who(request: Request):
        return {
            "remote": arrived_remote(),
            "client": request.client.host,
            "url": str(request.url),
            "headers": sorted(request.headers.keys()),
        }

    @app.get("/api/v1/kept")
    async def kept(value: str | None = None):
        return JSONResponse({}, headers={"Cache-Control": value} if value else None)

    @app.get("/api/v1/endless")
    async def endless():
        async def body():
            try:
                while True:
                    yield b"x" * 1000
                    await asyncio.sleep(0.02)
            finally:
                app.state.events.append("stream ended")

        return StreamingResponse(body())

    @app.post("/api/v1/work")
    async def work(seconds: float):
        app.state.events.append("begun")
        await asyncio.sleep(seconds)
        app.state.events.append("finished")
        return {}

    @app.websocket("/api/v1/ws")
    async def ws(socket: WebSocket):
        await socket.accept()
        await socket.send_json({"remote": arrived_remote(), "url": str(socket.url), "client": socket.client.host})
        with contextlib.suppress(Exception):
            await socket.receive_text()
        app.state.events.append("socket ended")

    @app.api_route("/{path:path}", methods=["GET", "POST"])
    async def rest(path: str):
        return {"page": path}

    return app


def unasked(nonce: str) -> None:
    return None


@contextlib.asynccontextmanager
async def opened(app, probe=unasked):
    entrance = RemoteEntrance(app, probe=probe)
    port = await entrance.open(HOST)
    headers = {"Host": HOST, "CF-Connecting-IP": VISITOR}
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", headers=headers) as client:
            client.port = port
            yield entrance, client
    finally:
        await entrance.close()


def listening() -> set[int]:
    return {c.laddr.port for c in psutil.Process().net_connections("tcp") if c.status == psutil.CONN_LISTEN}


async def test_who_came_is_said_by_cloudflare_alone():
    async with opened(small_app()) as (_, client):
        forged = {
            "X-Forwarded-For": "1.2.3.4",
            "X-Forwarded-Proto": "http",
            "X-Forwarded-Host": "evil.example",
            "X-Real-IP": "1.2.3.4",
            "Forwarded": "for=1.2.3.4",
            "True-Client-IP": "1.2.3.4",
        }
        said = (await client.get("/api/v1/who?a=1", headers=forged)).json()
    assert said["remote"] is True
    assert said["client"] == VISITOR
    assert said["url"] == f"https://{HOST}/api/v1/who?a=1"
    assert not [
        name for name in said["headers"] if name.startswith("x-forwarded") or name in ("forwarded", "x-real-ip")
    ]


@pytest.mark.parametrize(
    ("headers", "code"),
    [
        ({"Host": "another.bamdude.farm"}, 421),
        ({"Host": "127.0.0.1"}, 421),
        ({"CF-Connecting-IP": ""}, 400),
        ({"CF-Connecting-IP": "not an address"}, 400),
        ({"CF-Connecting-IP": "1.2.3.4, 5.6.7.8"}, 400),
        ({"X-API-Key": "bd_0123456789"}, 401),
        ({"Authorization": "Bearer bd_0123456789"}, 401),
        ({"Authorization": "bearer bb_0123456789"}, 401),
        ({"Host": HOST.upper() + ":443"}, 200),
        ({"CF-Connecting-IP": "2001:DB8::1"}, 200),
        ({"Authorization": "Bearer eyJ.a.b"}, 200),
    ],
)
async def test_what_is_turned_away_at_the_door(headers, code):
    async with opened(small_app()) as (_, client):
        answer = await client.get("/api/v1/who", headers=headers)
    assert answer.status_code == code, answer.text
    if headers.get("CF-Connecting-IP") == "2001:DB8::1":
        assert answer.json()["client"] == "2001:db8::1"


async def test_a_second_visitor_header_is_no_visitor():
    async with opened(small_app()) as (_, client):
        twice = [("Host", HOST), ("CF-Connecting-IP", VISITOR), ("CF-Connecting-IP", "1.2.3.4")]
        request = httpx.Request("GET", f"http://127.0.0.1:{client.port}/api/v1/who", headers=twice)
        async with httpx.AsyncClient() as bare:
            assert (await bare.send(request)).status_code == 400


async def test_when_the_time_is_out_the_door_says_so(remote_rules):  # noqa: F811
    async with opened(small_app()) as (_, client):
        remote_rules.take({}, 0, None)
        answer = await client.get("/api/v1/who", headers={"X-BamDude-Language": "uk"})
        assert (answer.status_code, answer.json()["detail"]["error"]) == (503, "remote_closed")
        assert "Ферму" in answer.json()["detail"]["message"]
        remote_rules.take({}, 60, None)
        assert (await client.get("/api/v1/who")).status_code == 200


@pytest.mark.parametrize(
    "path", ["/mcp", "/docs", "/openapi.json", "/health", "/monitor", "/camwall/x", "/printers", "/metrics"]
)
async def test_an_address_that_is_not_the_api_is_the_page(path):
    async with opened(small_app()) as (_, client):
        assert (await client.get(path)).json() == {"page": ""}
        assert (await client.post(path)).status_code == 405
        for own in ("/", "/sw.js", "/assets/App-12345678.js", "/fonts/inter.woff2"):
            assert (await client.get(own)).json() == {"page": own[1:]}


async def test_no_spelling_of_an_address_leads_around_the_door(async_client):
    from backend.app.main import app

    async with opened(app) as (_, client):
        for raw in (
            "/api/../mcp",
            "/api/%2e%2e/mcp",
            "/api/v1/%2E%2E/%2E%2E/openapi.json",
            "//mcp",
            "/%6dcp",
            "/api//mcp",
        ):
            reader, writer = await asyncio.open_connection("127.0.0.1", client.port)
            writer.write(
                f"GET {raw} HTTP/1.1\r\nHost: {HOST}\r\nCF-Connecting-IP: {VISITOR}\r\nConnection: close\r\n\r\n".encode()
            )
            answer = (await asyncio.wait_for(reader.read(), 20)).decode("latin-1")
            writer.close()
            status, body = answer.split(" ", 2)[1], answer.partition("\r\n\r\n")[2]
            assert status in ("401", "404") or '<div id="root">' in body, (raw, answer[:300])


@pytest.mark.parametrize(
    ("said", "kept"),
    [
        (None, "private"),
        ("no-store", "no-store"),
        ("max-age=3600", "private, max-age=3600"),
        ("public, max-age=86400, immutable", "private, max-age=86400, immutable"),
        ("public, s-maxage=60, max-age=1", "private, max-age=1"),
        ("private, max-age=300", "private, max-age=300"),
        ("no-cache, must-revalidate", "private, no-cache, must-revalidate"),
        ("private, no-store", "private, no-store"),
        ("PUBLIC,max-age=5", "private, max-age=5"),
    ],
)
async def test_nothing_of_the_api_may_be_kept_on_the_way(said, kept):
    assert kept_by_the_browser_alone(said) == kept
    async with opened(small_app()) as (_, client):
        answer = await client.get("/api/v1/kept", params={"value": said} if said else None)
        assert answer.headers.get_list("cache-control") == [kept]


async def test_the_page_is_kept_as_at_home(async_client):
    from backend.app.main import app

    async with opened(app) as (_, client):
        page = await client.get("/printers")
        assert page.status_code == 200, page.text
        assert page.headers["cache-control"] == "no-cache, must-revalidate"
        script = page.text.split('src="/assets/')[1].split('"')[0]
        assert "public" in (await client.get(f"/assets/{script}")).headers["cache-control"]


async def test_the_farm_answers_its_own_question_at_the_door():
    async with opened(small_app(), probe=lambda nonce: "here" if nonce == "42" else None) as (_, client):
        right = await client.get("/api/v1/remote/probe/42")
        assert (right.status_code, right.text, right.headers["cache-control"]) == (200, "here", "no-store")
        assert (await client.get("/api/v1/remote/probe/43")).status_code == 404
        assert (await client.post("/api/v1/remote/probe/42")).status_code == 404


async def test_a_socket_comes_through_and_ends_with_the_entrance(remote_rules):  # noqa: F811
    app = small_app()
    entrance = RemoteEntrance(app, probe=unasked)
    port = await entrance.open(HOST)
    url = f"ws://{HOST}/api/v1/ws"
    headers = {"CF-Connecting-IP": VISITOR}
    held = await websockets.connect(url, additional_headers=headers, host="127.0.0.1", port=port)
    assert "true" in (said := await held.recv()) and f"wss://{HOST}/api/v1/ws" in said and VISITOR in said
    for bad_url, bad in ((f"ws://{HOST}/other", headers), (url, {}), (url, {**headers, "X-API-Key": "bd_1"})):
        with pytest.raises(websockets.InvalidStatus):
            await websockets.connect(bad_url, additional_headers=bad, host="127.0.0.1", port=port)
    await entrance.close()
    with pytest.raises(websockets.ConnectionClosed):
        await asyncio.wait_for(held.recv(), 2)
    assert app.state.events == ["socket ended"]


async def test_closing_cuts_a_download_and_lets_a_change_finish(caplog):
    app = small_app()
    async with opened(app) as (entrance, client):
        async with client.stream("GET", "/api/v1/endless") as download:
            await anext(download.aiter_bytes())
            change = asyncio.create_task(client.post("/api/v1/work", params={"seconds": 0.5}))
            while "begun" not in app.state.events:
                await asyncio.sleep(0.01)
            caplog.clear()
            began = time.monotonic()
            with caplog.at_level(logging.INFO):
                await entrance.close()
            assert time.monotonic() - began < 2
        with pytest.raises(httpx.HTTPError):
            await change
        assert sorted(app.state.events) == ["begun", "finished", "stream ended"]
        with pytest.raises(httpx.ConnectError):
            await client.get("/api/v1/who")
    assert [record.getMessage() for record in caplog.records if record.name.startswith("uvicorn")] == []


async def test_what_does_not_end_is_stopped_within_five_seconds(caplog):
    app = small_app()
    async with opened(app) as (entrance, client):
        change = asyncio.create_task(client.post("/api/v1/work", params={"seconds": 60}))
        while "begun" not in app.state.events:
            await asyncio.sleep(0.01)
        began = time.monotonic()
        await entrance.close()
        assert 2.5 < time.monotonic() - began < 5.5
        with pytest.raises(httpx.HTTPError):
            await change
    assert app.state.events == ["begun"]
    assert [record for record in caplog.records if record.levelno >= logging.ERROR] == []


async def test_an_update_begun_from_afar_goes_on_when_the_access_closes(
    async_client,
    db_session,
    monkeypatch,
    remote_rules,  # noqa: F811
):
    from backend.app.api.routes import updates
    from backend.app.main import app

    done = []

    async def perform(ref):
        done.append("code replaced")
        await asyncio.sleep(4)
        done.append("packages installed")

    monkeypatch.setattr(updates, "_update_status", dict(updates._update_status))
    monkeypatch.setattr(updates, "_is_docker_environment", lambda: False)
    monkeypatch.setattr(updates, "_perform_update", perform)
    person = (await db_session.execute(select(User).where(User.username == "test_admin"))).scalar_one()
    session = await sign_in(db_session, person, remote=True)
    remote_rules.take({"update": "full"}, None, None)
    async with opened(app) as (entrance, client):
        answer = await client.post(
            "/api/v1/updates/apply",
            json={"tag_name": "v9.9.9"},
            headers={"Authorization": f"Bearer {session.access_token}"},
        )
        assert answer.json()["success"] is True, answer.text
        await entrance.close()
    async with asyncio.timeout(10):
        while len(done) < 2:
            await asyncio.sleep(0.05)


async def test_the_entrance_is_one_port_of_this_computer_alone_and_goes_with_it():
    before = listening()
    handlers = signal.getsignal(signal.SIGINT)
    async with opened(small_app()) as (entrance, client):
        assert listening() - before == {client.port}
        assert signal.getsignal(signal.SIGINT) is handlers
        own = [c for c in psutil.Process().net_connections("tcp") if c.laddr and c.laddr.port == client.port]
        assert {c.laddr.ip for c in own} == {"127.0.0.1"}
        with pytest.raises(OSError), socket.socket() as other:
            other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            other.bind(("127.0.0.1", client.port))
            other.listen()
        again = RemoteEntrance(small_app(), probe=unasked)
        assert await again.open(HOST) != client.port
        await again.close()
    assert listening() == before
    await entrance.close()


async def test_the_farms_own_access_log_goes_on():
    log = logging.getLogger("uvicorn.access")
    handler = logging.NullHandler()
    log.addHandler(handler)
    try:
        async with opened(small_app()):
            assert handler in log.handlers and log.propagate
    finally:
        log.removeHandler(handler)


# --- With the farm itself behind the door -----------------------------------------------------------------------


async def test_a_sign_in_from_afar_has_a_cookie_for_https_alone(async_client, db_session):
    from backend.app.core.auth import get_password_hash
    from backend.app.main import app

    db_session.add(User(username="far", email="f@example.com", password_hash=get_password_hash("Str0ng!Passw0rd")))
    await db_session.commit()
    async with opened(app) as (_, client):
        answer = await client.post("/api/v1/auth/login", json={"username": "far", "password": "Str0ng!Passw0rd"})
        assert answer.status_code == 200, answer.text
        # The page knows at once where its person is, without another question.
        assert answer.json()["user"]["remote"]["groups"]["settings"] == "view"
        cookie = answer.headers["set-cookie"]
        assert "secure" in cookie.lower() and "httponly" in cookie.lower()
        token = {"Authorization": f"Bearer {answer.json()['access_token']}"}
        assert (await client.get("/api/v1/auth/me", headers=token)).status_code == 200
    assert (await async_client.get("/api/v1/auth/me", headers=token)).status_code == 401


@pytest.mark.parametrize("visitor", ["198.51.100.9", "2001:db8::9"])
async def test_a_visitor_who_guesses_is_stopped_and_the_others_are_not(async_client, db_session, visitor):
    from backend.app.core.rate_limit import MAX_LOGIN_ATTEMPTS_PER_IP
    from backend.app.main import app

    async with opened(app) as (_, client):

        async def guess(number, ip):
            body = {"username": f"nobody{number}", "password": "x"}
            return (await client.post("/api/v1/auth/login", json=body, headers={"CF-Connecting-IP": ip})).status_code

        codes = [await guess(number, visitor) for number in range(MAX_LOGIN_ATTEMPTS_PER_IP + 1)]
        assert codes[0] == 401 and codes[-1] == 429
        assert await guess(99, "198.51.100.10") == 401


async def test_the_live_socket_of_the_farm_opens_from_afar(async_client, db_session):
    from backend.app.main import app

    admin = (await db_session.execute(select(User).where(User.username == "test_admin"))).scalar_one()
    issued = await sign_in(db_session, admin, remote=True)
    async with opened(app) as (_, client):
        headers = {"Authorization": f"Bearer {issued.access_token}"}
        token = (await client.post("/api/v1/auth/ws-token", headers=headers)).json()["token"]
        url = f"ws://{HOST}/api/v1/ws?token={token}"
        async with websockets.connect(
            url, additional_headers={"CF-Connecting-IP": VISITOR}, host="127.0.0.1", port=client.port
        ) as live:
            assert await asyncio.wait_for(live.recv(), 10)
