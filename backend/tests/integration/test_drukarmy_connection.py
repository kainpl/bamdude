"""A person's DrukArmy connection.

DrukArmy is an ``httpx.MockTransport`` that keeps its own rules, read from its code: the poll
interval is counted BEFORE the approval is looked at, and an early poll makes it longer and restarts
it; a refresh token is one-use, and a used one closes the whole connection; an access token closes
its own pair only. A BamDude that breaks one of them fails here the way it would there.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.models.user import User
from backend.app.services import cloud_credentials, drukarmy, drukarmy_connection as service

pytestmark = pytest.mark.asyncio

API = "/api/v1/drukarmy"


class Clock:
    """The service's clocks, moved together."""

    def __init__(self):
        self.now = datetime.now(timezone.utc)
        self.mono = 1000.0

    def forward(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)
        self.mono += seconds


class FakeDrukArmy:
    def __init__(self, clock: Clock):
        self.clock = clock
        self.requests: list[tuple[str, dict]] = []
        self.issued = 0
        self.interval = 5
        self.last_poll: float | None = None
        self.approved = False
        self.device_code: str | None = None
        self.user_code: str | None = None
        self.scopes: list[str] = []
        self.access: dict[str, datetime] = {}  # live access tokens
        self.refresh: str | None = None  # the live refresh token
        self.used: set[str] = set()
        self.user: dict | None = {"code": "ab12", "nickname": "Maker"}
        # Answers that replace the rules: path -> response, or an exception to raise.
        self.answers: dict[str, httpx.Response | Exception] = {}
        self.before: dict[str, object] = {}

    # --- what a test asks ---
    def sent(self, path: str, **form) -> list[dict]:
        return [f for p, f in self.requests if p == path and all(f.get(k) == v for k, v in form.items())]

    def close_connection(self) -> None:
        self.access.clear()
        self.refresh = None

    # --- the server ---
    async def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        self.requests.append((path, form))
        assert str(request.url).startswith("https://api.drukarmy.org.ua/")
        assert request.headers["User-Agent"].startswith("BamDude/")
        hook = self.before.get(path)
        if hook:
            await hook()
        answer = self.answers.get(path)
        if isinstance(answer, Exception):
            raise answer
        if answer is not None:
            return answer
        if path == "/api/verify":
            token = request.headers["Authorization"].removeprefix("Bearer ")
            until = self.access.get(token)
            if until is None or until <= self.clock.now:
                return self.error(401, "unauthorized")
            return httpx.Response(200, json={"scope": "app", "app_name": "BamDude", "user": self.user})
        assert form.get("client_id") == "4326d729-09fe-47c4-8661-41cff8ab73ac"
        if path == "/api/oauth/device/code":
            self.scopes.append(form["scope"])
            self.issued += 1
            self.device_code, self.user_code = f"DEVICE-SECRET-{self.issued}", f"ABCD-000{self.issued}"
            self.interval, self.last_poll, self.approved = 5, None, False
            return httpx.Response(
                200,
                json={
                    "device_code": self.device_code,
                    "user_code": self.user_code,
                    "verification_uri": "https://app.drukarmy.org.ua/device",
                    "verification_uri_complete": f"https://app.drukarmy.org.ua/device?user_code={self.user_code}",
                    "expires_in": 900,
                    "interval": 5,
                },
            )
        if path == "/api/oauth/revoke":
            if form["token"] == self.refresh:
                self.close_connection()
            self.access.pop(form["token"], None)
            return httpx.Response(200, json={"success": True})
        assert path == "/api/oauth/token"
        if form["grant_type"] == "refresh_token":
            if form["refresh_token"] in self.used:
                self.close_connection()
            if form["refresh_token"] != self.refresh:
                return self.error(400, "invalid_grant")
            self.used.add(form["refresh_token"])
            return self.pair()
        if form["device_code"] != self.device_code:
            return self.error(400, "invalid_grant")
        early = self.last_poll is not None and self.clock.mono - self.last_poll < self.interval
        self.last_poll = self.clock.mono
        if early:
            self.interval += 5
            return self.error(400, "slow_down")
        if not self.approved:
            return self.error(400, "authorization_pending")
        self.device_code = None
        return self.pair()

    def pair(self) -> httpx.Response:
        self.issued += 1
        access, self.refresh = f"ACCESS-SECRET-{self.issued}", f"REFRESH-SECRET-{self.issued}"
        self.access = {access: self.clock.now + timedelta(minutes=15)}
        return httpx.Response(
            200, json={"access_token": access, "refresh_token": self.refresh, "expires_in": 900, "scope": "user"}
        )

    @staticmethod
    def error(status: int, code: str, **extra) -> httpx.Response:
        return httpx.Response(status, json={"success": False, "error": {"code": code, "message": "no", **extra}})


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(service, "_now", lambda: clock.now)
    monkeypatch.setattr(service, "_monotonic", lambda: clock.mono)
    return clock


@pytest_asyncio.fixture
async def fake(clock):
    fake = FakeDrukArmy(clock)
    client = httpx.AsyncClient(transport=httpx.MockTransport(fake))
    drukarmy.set_shared_http_client(client)
    service._PACES.clear()
    yield fake
    drukarmy.set_shared_http_client(None)
    service._PACES.clear()
    await client.aclose()


@pytest_asyncio.fixture
async def sessions(test_engine):
    yield async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)


async def _me(sessions) -> User:
    async with sessions() as db:
        return (await db.execute(select(User).where(User.username == "test_admin"))).scalar_one()


async def _status(client) -> dict:
    resp = await client.get(f"{API}/status")
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _poll(client) -> str:
    resp = await client.post(f"{API}/device/poll")
    assert resp.status_code == 200, resp.text
    return resp.json()["status"]


async def _connect(client, fake, clock) -> None:
    assert (await client.post(f"{API}/device/start")).status_code == 200
    fake.approved = True
    clock.forward(7)
    assert await _poll(client) == "complete"


def _refused(resp, status: int, code: str) -> None:
    assert (resp.status_code, resp.json()["detail"]["error"]) == (status, code), resp.text


# --- the client ---------------------------------------------------------------


class TestTheClient:
    @pytest.mark.parametrize(
        ("code", "state"),
        [
            ("authorization_pending", "authorization_pending"),
            ("slow_down", "slow_down"),
            ("access_denied", "access_denied"),
            ("invalid_grant", "expired_token"),
            ("invalid_scope", "invalid_scope"),
        ],
    )
    async def test_the_poll_outcomes(self, fake, code, state):
        fake.answers["/api/oauth/token"] = fake.error(400, code)
        assert await drukarmy.poll("d") == (state, None)

    @pytest.mark.parametrize("status", [302, 429, 500, 503])
    async def test_any_other_answer_ends_nothing(self, fake, status):
        fake.answers["/api/oauth/token"] = httpx.Response(status, headers={"Location": "https://elsewhere.test/"})
        with pytest.raises(drukarmy.DrukArmyError) as poll:
            await drukarmy.poll("d")
        with pytest.raises(drukarmy.DrukArmyError) as refresh:
            await drukarmy.refresh("r")
        assert type(poll.value) is type(refresh.value) is drukarmy.DrukArmyError
        assert len(fake.requests) == 2  # a redirect is not followed with a secret in hand

    @pytest.mark.parametrize(
        "call", [drukarmy.request_pairing, lambda: drukarmy.poll("d"), lambda: drukarmy.refresh("r")]
    )
    async def test_a_client_drukarmy_switched_off_is_named(self, fake, call):
        answer = fake.error(422, "validation_error", fields={"client_id": ["is invalid"]})
        fake.answers.update({"/api/oauth/token": answer, "/api/oauth/device/code": answer})
        with pytest.raises(drukarmy.ClientRejected):
            await call()

    @pytest.mark.parametrize("status", [401, 404])
    async def test_both_answers_mean_not_with_this_token(self, fake, status):
        fake.answers["/api/verify"] = fake.error(status, "whatever")
        with pytest.raises(drukarmy.TokenRejected):
            await drukarmy.identity("t")

    @pytest.mark.parametrize(
        "body", [{}, {"access_token": "a"}, {"refresh_token": "r"}, {"access_token": "a" * 256, "refresh_token": "r"}]
    )
    async def test_half_a_pair_is_no_pair(self, fake, body):
        fake.answers["/api/oauth/token"] = httpx.Response(200, json=body)
        with pytest.raises(drukarmy.DrukArmyError):
            await drukarmy.refresh("r")

    @pytest.mark.parametrize("uri", [None, "", "http://app.drukarmy.org.ua/device", "javascript:alert(1)"])
    async def test_the_link_is_https_or_nothing(self, fake, uri):
        fake.answers["/api/oauth/device/code"] = httpx.Response(
            200, json={"device_code": "d", "user_code": "u", "verification_uri": uri}
        )
        with pytest.raises(drukarmy.DrukArmyError):
            await drukarmy.request_pairing()

    async def test_a_page_that_is_not_json(self, fake):
        fake.answers["/api/verify"] = httpx.Response(200, text="<html>")
        with pytest.raises(drukarmy.DrukArmyError):
            await drukarmy.identity("t")

    async def test_no_secret_is_printed(self, fake, caplog):
        caplog.set_level(logging.DEBUG)
        tokens = drukarmy.Tokens("ACCESS-SECRET", "REFRESH-SECRET", 900)
        pairing = drukarmy.Pairing("DEVICE-SECRET", "u", "https://x", 900, 5)
        fake.answers["/api/oauth/revoke"] = httpx.ConnectError("REFRESH-SECRET in the text")
        assert await drukarmy.revoke("REFRESH-SECRET") is False
        assert "SECRET" not in f"{tokens!r}{pairing!r}{caplog.text}"


# --- pairing --------------------------------------------------------------------


class TestPairing:
    async def test_the_whole_way(self, async_client, fake, clock, sessions):
        assert await _status(async_client) == {
            "connected": False,
            "ended": False,
            "name": None,
            "code": None,
            "connected_at": None,
            "valid_until": None,
            "pairing": None,
            "pairing_expired": False,
            "sync_held": False,
        }
        started = (await async_client.post(f"{API}/device/start")).json()
        assert started["pairing"]["user_code"] == "ABCD-0001"
        assert started["pairing"]["verification_uri"] == "https://app.drukarmy.org.ua/device?user_code=ABCD-0001"
        assert started["pairing"]["expires_in"] == 900
        assert fake.scopes == ["user read:requests manage:requests"]
        # A reload, or another page, still shows the code.
        assert await _status(async_client) == started

        clock.forward(7)
        assert await _poll(async_client) == "authorization_pending"
        fake.approved = True
        clock.forward(7)
        assert await _poll(async_client) == "complete"

        status = await _status(async_client)
        assert (status["connected"], status["name"], status["code"]) == (True, "Maker", "ab12")
        assert status["pairing"] is None
        connected_at = datetime.fromisoformat(status["connected_at"])
        assert datetime.fromisoformat(status["valid_until"]) - connected_at == timedelta(days=90)
        assert connected_at.tzinfo is not None
        me = await _me(sessions)
        assert me.drukarmy_refresh_token == fake.refresh
        assert me.drukarmy_pending_device_code is None

    async def test_no_answer_carries_a_secret(self, async_client, fake, clock, caplog):
        caplog.set_level(logging.DEBUG, logger="backend")
        answers = [(await async_client.post(f"{API}/device/start")).text]
        fake.approved = True
        clock.forward(7)
        answers += [(await async_client.post(f"{API}/device/poll")).text]
        for path in ("status", "account"):
            answers.append((await async_client.get(f"{API}/{path}")).text)
        answers.append((await async_client.post(f"{API}/disconnect")).text)
        assert "SECRET" not in "".join(answers)
        assert "SECRET" not in caplog.text

    async def test_a_second_press_returns_the_running_code(self, async_client, fake):
        first = (await async_client.post(f"{API}/device/start")).json()
        assert (await async_client.post(f"{API}/device/start")).json() == first
        assert len(fake.sent("/api/oauth/device/code")) == 1

    async def test_two_pages_polling_every_three_seconds_collect_the_approval(self, async_client, fake, clock):
        """On DrukArmy's rule two pages asking directly would never get it."""
        await async_client.post(f"{API}/device/start")
        answers = []
        for step in range(40):
            if step == 10:
                fake.approved = True
            clock.forward(1.5)
            answers.append(await _poll(async_client))
            if answers[-1] == "complete":
                break
        assert answers[-1] == "complete"
        assert set(answers[:-1]) == {"authorization_pending"}
        assert fake.interval == 5  # never once too early
        # The other page asks a moment later.
        assert await _poll(async_client) == "complete"

    async def test_after_a_restart_the_pace_catches_up(self, async_client, fake, clock):
        await async_client.post(f"{API}/device/start")
        fake.approved = True
        clock.forward(7)
        fake.last_poll = clock.mono - 1  # asked just before the restart
        fake.interval = 15
        service._PACES.clear()
        for _ in range(100):
            if await _poll(async_client) == "complete":
                break
            clock.forward(3)
        else:
            pytest.fail("the approval was never collected")

    async def test_a_slow_answer_does_not_make_the_next_poll_early(self, async_client, fake, clock):
        await async_client.post(f"{API}/device/start")
        clock.forward(7)

        async def slow():
            clock.forward(10)

        fake.before["/api/oauth/token"] = slow
        fake.answers["/api/oauth/token"] = httpx.ReadTimeout("")
        _refused(await async_client.post(f"{API}/device/poll"), 502, "drukarmy_unreachable")
        clock.forward(3)
        # DrukArmy is left alone while it struggles, and the page is not told that it answers again.
        _refused(await async_client.post(f"{API}/device/poll"), 502, "drukarmy_unreachable")
        assert len(fake.sent("/api/oauth/token")) == 1
        fake.answers.clear()
        clock.forward(4)
        assert await _poll(async_client) == "authorization_pending"
        clock.forward(1)
        assert await _poll(async_client) == "authorization_pending"

    @pytest.mark.parametrize(
        ("code", "state"),
        [("access_denied", "access_denied"), ("invalid_grant", "expired_token"), ("invalid_scope", "invalid_scope")],
    )
    async def test_an_end_removes_the_pairing(self, async_client, fake, clock, code, state):
        await async_client.post(f"{API}/device/start")
        fake.answers["/api/oauth/token"] = fake.error(400, code)
        clock.forward(7)
        assert await _poll(async_client) == state
        assert (await _status(async_client))["pairing"] is None
        _refused(await async_client.post(f"{API}/device/poll"), 409, "drukarmy_no_pairing")

    async def test_a_code_past_its_time_is_not_shown_nor_asked_about(self, async_client, fake, clock):
        await async_client.post(f"{API}/device/start")
        clock.forward(901)
        status = await _status(async_client)
        assert (status["pairing"], status["pairing_expired"]) == (None, True)
        assert await _poll(async_client) == "expired_token"
        assert (await _status(async_client))["pairing_expired"] is False
        assert not fake.sent("/api/oauth/token")
        assert (await async_client.post(f"{API}/device/start")).json()["pairing"]["user_code"] == "ABCD-0002"

    @pytest.mark.parametrize("answer", ["timeout", "client"])
    async def test_a_failed_poll_keeps_the_pairing(self, async_client, fake, clock, answer):
        await async_client.post(f"{API}/device/start")
        fake.answers["/api/oauth/token"] = (
            httpx.ReadTimeout("")
            if answer == "timeout"
            else fake.error(422, "validation_error", fields={"client_id": ["is invalid"]})
        )
        clock.forward(7)
        code = "drukarmy_unreachable" if answer == "timeout" else "drukarmy_client_rejected"
        _refused(await async_client.post(f"{API}/device/poll"), 502, code)
        assert (await _status(async_client))["pairing"]
        fake.answers.clear()
        fake.approved = True
        clock.forward(7)
        assert await _poll(async_client) == "complete"

    async def test_start_says_why_it_did_not(self, async_client, fake):
        fake.answers["/api/oauth/device/code"] = httpx.Response(500)
        _refused(await async_client.post(f"{API}/device/start"), 502, "drukarmy_unreachable")
        fake.answers["/api/oauth/device/code"] = fake.error(422, "validation_error", fields={"client_id": ["no"]})
        _refused(await async_client.post(f"{API}/device/start"), 502, "drukarmy_client_rejected")

    async def test_connected_does_not_start_again(self, async_client, fake, clock):
        await _connect(async_client, fake, clock)
        _refused(await async_client.post(f"{API}/device/start"), 409, "drukarmy_already_connected")

    async def test_cancel(self, async_client, fake):
        await async_client.post(f"{API}/device/start")
        assert (await async_client.post(f"{API}/device/cancel")).json()["pairing"] is None
        assert (await async_client.post(f"{API}/device/cancel")).status_code == 200

    async def test_the_pair_is_kept_before_the_name_is_asked(self, async_client, fake, clock, sessions):
        seen = []

        async def look():
            seen.append((await _me(sessions)).drukarmy_refresh_token)

        fake.before["/api/verify"] = look
        await _connect(async_client, fake, clock)
        assert seen == [fake.refresh]

    async def test_a_name_not_read_does_not_undo_the_connection_nor_leave_the_old_one(self, async_client, fake, clock):
        await _connect(async_client, fake, clock)
        fake.close_connection()
        clock.forward(3600)
        _refused(await async_client.get(f"{API}/account"), 409, "drukarmy_ended")
        fake.answers["/api/verify"] = httpx.Response(503)
        await _connect(async_client, fake, clock)
        status = await _status(async_client)
        assert (status["connected"], status["name"], status["code"]) == (True, None, None)
        fake.answers.clear()
        fake.user = {"code": "cd34", "nickname": None}
        assert (await async_client.get(f"{API}/account")).json()["name"] == "cd34"

    async def test_a_pair_that_cannot_be_kept_is_closed(self, async_client, fake, clock, sessions):
        await async_client.post(f"{API}/device/start")
        fake.approved = True
        clock.forward(7)

        async def meanwhile():
            async with sessions() as db:
                await db.execute(update(User).where(User.username == "test_admin").values(drukarmy_cloud_generation=99))
                await db.commit()

        fake.before["/api/oauth/token"] = meanwhile
        resp = await async_client.post(f"{API}/device/poll")
        _refused(resp, 409, "cloud_credentials_changed")
        assert [f["token"] for f in fake.sent("/api/oauth/revoke")] == ["ACCESS-SECRET-2"]
        assert not (await _status(async_client))["connected"]


# --- the working token -----------------------------------------------------------


class TestTheWorkingToken:
    @pytest_asyncio.fixture(autouse=True)
    async def _connected(self, async_client, fake, clock):
        await _connect(async_client, fake, clock)
        fake.requests.clear()

    async def test_a_fresh_token_is_used_as_it_is(self, async_client, fake, clock):
        clock.forward(12 * 60)
        assert (await async_client.get(f"{API}/account")).status_code == 200
        assert not fake.sent("/api/oauth/token")

    async def test_it_is_renewed_before_it_ends(self, async_client, fake, clock, sessions):
        clock.forward(13 * 60 + 1)
        assert (await async_client.get(f"{API}/account")).json()["name"] == "Maker"
        assert len(fake.sent("/api/oauth/token", grant_type="refresh_token")) == 1
        assert (await _me(sessions)).drukarmy_refresh_token == fake.refresh
        clock.forward(20 * 60)
        assert (await async_client.get(f"{API}/account")).status_code == 200

    async def test_two_requests_renew_it_once(self, async_client, fake, clock):
        clock.forward(3600)

        async def slow():
            await asyncio.sleep(0.05)

        fake.before["/api/oauth/token"] = slow
        answers = await asyncio.gather(*(async_client.get(f"{API}/account") for _ in range(3)))
        assert [a.status_code for a in answers] == [200, 200, 200]
        assert len(fake.sent("/api/oauth/token")) == 1
        assert not fake.used & {fake.refresh}

    async def test_revoked_there_reads_as_ended_with_the_name(self, async_client, fake, clock):
        fake.close_connection()
        _refused(await async_client.get(f"{API}/account"), 409, "drukarmy_ended")
        status = await _status(async_client)
        assert (status["connected"], status["ended"], status["name"]) == (False, True, "Maker")
        assert status["valid_until"] is None
        fake.requests.clear()
        _refused(await async_client.get(f"{API}/account"), 409, "drukarmy_ended")
        assert not fake.requests

    @pytest.mark.parametrize("answer", ["timeout", "500", "client", "half"])
    async def test_a_refresh_that_did_not_work_out_forgets_nothing(self, async_client, fake, clock, sessions, answer):
        clock.forward(3600)
        before = (await _me(sessions)).drukarmy_refresh_token
        fake.answers["/api/oauth/token"] = {
            "timeout": httpx.ReadTimeout(""),
            "500": httpx.Response(500),
            "client": fake.error(422, "validation_error", fields={"client_id": ["is invalid"]}),
            "half": httpx.Response(200, json={"access_token": "a"}),
        }[answer]
        code = "drukarmy_client_rejected" if answer == "client" else "drukarmy_unreachable"
        _refused(await async_client.get(f"{API}/account"), 502, code)
        assert (await _status(async_client))["connected"]
        assert (await _me(sessions)).drukarmy_refresh_token == before
        fake.answers.clear()
        assert (await async_client.get(f"{API}/account")).status_code == 200

    @pytest.mark.parametrize("committed", [False, True])
    async def test_a_database_busy_for_a_moment_does_not_end_the_connection(
        self, async_client, fake, clock, sessions, monkeypatch, committed
    ):
        """The key that bought the pair is used up: giving the pair up would lose the connection."""
        real, tries = service.write, []

        async def busy_once(*args, **kwargs):
            tries.append(1)
            if len(tries) > 1:
                return await real(*args, **kwargs)
            if committed:  # the answer to the commit was lost, not the commit
                await real(*args, **kwargs)
            raise OperationalError("UPDATE users", {}, Exception("database is locked"))

        monkeypatch.setattr(service, "write", busy_once)
        monkeypatch.setattr(service, "_STORE_RETRY_DELAY", 0)
        clock.forward(3600)
        assert (await async_client.get(f"{API}/account")).status_code == 200
        assert (await _me(sessions)).drukarmy_refresh_token == fake.refresh
        assert not fake.sent("/api/oauth/revoke")

    async def test_a_database_that_stays_away_closes_the_new_pair(self, async_client, fake, clock, monkeypatch):
        async def busy(*_args, **_kwargs):
            raise OperationalError("UPDATE users", {}, Exception("database is locked"))

        monkeypatch.setattr(service, "write", busy)
        monkeypatch.setattr(service, "_STORE_RETRY_DELAY", 0)
        clock.forward(3600)
        with pytest.raises(OperationalError):
            await async_client.get(f"{API}/account")
        assert len(fake.sent("/api/oauth/revoke")) == 1

    @pytest.mark.parametrize("status", [401, 404])
    async def test_a_refused_token_is_renewed_once_and_then_said(self, async_client, fake, status):
        fake.answers["/api/verify"] = fake.error(status, "no")
        _refused(await async_client.get(f"{API}/account"), 502, "drukarmy_refused")
        assert len(fake.sent("/api/oauth/token")) == 1
        assert (await _status(async_client))["connected"]

    async def test_a_token_ended_there_is_renewed(self, async_client, fake):
        fake.access.clear()
        assert (await async_client.get(f"{API}/account")).json()["name"] == "Maker"
        assert len(fake.sent("/api/oauth/token")) == 1

    async def test_the_name_read_with_an_old_token_does_not_spoil_a_refresh(self, async_client, fake, clock, sessions):
        """One request asks the name; before it is written another refreshes the pair."""
        fake.user = {"code": "ab12", "nickname": "Renamed"}

        async def meanwhile():
            fake.before.clear()
            async with sessions() as db:
                me = (await db.execute(select(User).where(User.username == "test_admin"))).scalar_one()
                await service.usable_token(db, me, rejected=me.drukarmy_token)

        fake.before["/api/verify"] = meanwhile
        fake.access["ACCESS-SECRET-2"] = clock.now + timedelta(days=1)

        real_pair = fake.pair

        def pair():
            kept = dict(fake.access)
            answer = real_pair()
            fake.access.update(kept)
            return answer

        fake.pair = pair
        assert (await async_client.get(f"{API}/account")).status_code == 200
        me = await _me(sessions)
        assert me.drukarmy_refresh_token == fake.refresh
        assert me.drukarmy_nickname == "Maker"  # the late name is dropped, the next ask brings it
        assert (await async_client.get(f"{API}/account")).json()["name"] == "Renamed"

    async def test_an_unchanged_name_writes_nothing(self, async_client, fake, sessions):
        before = (await _me(sessions)).drukarmy_cloud_generation
        assert (await async_client.get(f"{API}/account")).status_code == 200
        assert (await _me(sessions)).drukarmy_cloud_generation == before

    async def test_signing_out_during_a_refresh_keeps_the_pair(self, async_client, fake, clock, sessions, monkeypatch):
        """The seam refuses a write under a session that ended; the pair is the account's."""

        async def signed_out(*_args, **_kwargs):
            raise cloud_credentials.changed()

        monkeypatch.setattr(cloud_credentials, "validate_captured", signed_out)
        clock.forward(3600)
        await async_client.get(f"{API}/account")
        assert (await _me(sessions)).drukarmy_refresh_token == fake.refresh

    async def test_not_connected(self, async_client, fake):
        await async_client.post(f"{API}/disconnect")
        fake.requests.clear()
        _refused(await async_client.get(f"{API}/account"), 409, "drukarmy_not_connected")
        assert not fake.requests


# --- disconnecting -----------------------------------------------------------------


class TestDisconnecting:
    async def test_both_sides_forget(self, async_client, fake, clock, sessions):
        await _connect(async_client, fake, clock)
        token = fake.refresh
        assert (await async_client.post(f"{API}/disconnect")).json() == {"success": True, "revoked": True}
        assert [f["token"] for f in fake.sent("/api/oauth/revoke")] == [token]
        assert fake.refresh is None
        me = await _me(sessions)
        assert not [name for name in service._COLUMNS if getattr(me, name) is not None]
        status = await _status(async_client)
        assert (status["connected"], status["ended"]) == (False, False)

    @pytest.mark.parametrize("answer", [httpx.ConnectError(""), httpx.Response(503)])
    async def test_not_confirmed_is_said_and_forgotten_here(self, async_client, fake, clock, answer):
        await _connect(async_client, fake, clock)
        fake.answers["/api/oauth/revoke"] = answer
        assert (await async_client.post(f"{API}/disconnect")).json() == {"success": True, "revoked": False}
        assert not (await _status(async_client))["connected"]

    async def test_nothing_to_close(self, async_client, fake):
        assert (await async_client.post(f"{API}/disconnect")).json() == {"success": True, "revoked": True}
        assert not fake.requests


# --- who may -------------------------------------------------------------------------


class TestWhoMay:
    async def test_an_api_key_may_not(self, async_client, fake, sessions):
        from backend.app.core.auth import generate_api_key
        from backend.app.models.api_key import APIKey

        raw, hashed, prefix = generate_api_key()
        async with sessions() as db:
            me = (await db.execute(select(User).where(User.username == "test_admin"))).scalar_one()
            db.add(
                APIKey(
                    name="k",
                    key_hash=hashed,
                    key_prefix=prefix,
                    user_id=me.id,
                    owner_identity=me.account_identity,
                    contract_version=1,
                    can_access_cloud=True,
                    can_read_status=True,
                    can_control_printer=True,
                    enabled=True,
                )
            )
            await db.commit()
        for method, path in (
            ("GET", "status"),
            ("GET", "account"),
            ("POST", "device/start"),
            ("POST", "disconnect"),
            ("GET", "takes"),
            ("POST", "requests/7/take"),
            ("POST", "takes/7/order"),
        ):
            request = async_client.build_request(method, f"{API}/{path}")
            request.headers.pop("Authorization", None)
            request.headers["X-API-Key"] = raw
            assert (await async_client.send(request)).status_code == 403, path
        assert not fake.requests

    async def test_each_person_has_their_own(self, async_client, fake, clock, sessions):
        await _connect(async_client, fake, clock)
        async with sessions() as db:
            other = User(username="other", password_hash="x", role="admin", is_active=True)
            db.add(other)
            await db.commit()
            conn = await service.load(db, other)
            assert not conn.connected
            assert conn.name is None
            await service.disconnect(db, other)
        assert (await _status(async_client))["connected"]


# --- the schema ------------------------------------------------------------------------


class TestTheMigration:
    async def test_an_old_users_table_gets_the_columns_once(self, tmp_path):
        from sqlalchemy import text
        from sqlalchemy.ext.asyncio import create_async_engine

        from backend.app.migrations import m321_drukarmy_connection as m321

        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'old.db'}")
        try:
            async with engine.begin() as conn:
                await conn.exec_driver_sql("CREATE TABLE users (id INTEGER PRIMARY KEY)")
                await conn.execute(text("INSERT INTO users (id) VALUES (1)"))
                await m321.upgrade(conn)
                await m321.upgrade(conn)
                columns = {row[1] for row in (await conn.exec_driver_sql("PRAGMA table_info(users)")).all()}
                assert columns == {"id", "drukarmy_cloud_generation", *service._COLUMNS}
                assert (await conn.exec_driver_sql("SELECT drukarmy_cloud_generation FROM users")).scalar() == 0
        finally:
            await engine.dispose()

    async def test_the_widths_are_the_models(self):
        """PostgreSQL refuses a longer value: the migration, the model and the client agree."""
        import inspect
        import re

        from backend.app.migrations import m321_drukarmy_connection as m321

        declared = dict(re.findall(r'"(drukarmy_\w+) VARCHAR\((\d+)\)"', inspect.getsource(m321)))
        assert declared
        for name, width in declared.items():
            assert User.__table__.c[name].type.length == int(width), name
        assert drukarmy._MAX_SECRET == 255
        assert int(declared["drukarmy_pending_user_code"]) == drukarmy._MAX_USER_CODE
        assert int(declared["drukarmy_pending_uri"]) == drukarmy._MAX_URI

    async def test_seed_grants_administrators_and_operators_once(self, sessions):
        from backend.app.migrations import m321_drukarmy_connection as m321
        from backend.app.models.group import Group

        async with sessions() as db:
            db.add_all(
                [
                    Group(name="Administrators", description="", is_system=True, permissions=[]),
                    Group(name="Operators", description="", is_system=True, permissions=[]),
                    Group(name="Viewers", description="", is_system=True, permissions=[]),
                    Group(name="Shop", description="", is_system=False, permissions=["threedfp:auth"]),
                ]
            )
            await db.commit()
        await m321.seed(sessions)
        await m321.seed(sessions)
        async with sessions() as db:
            perms = {g.name: g.permissions for g in (await db.execute(select(Group))).scalars().all()}
        assert perms["Administrators"].count("drukarmy:auth") == 1
        assert perms["Operators"].count("drukarmy:auth") == 1
        assert "drukarmy:auth" not in perms["Viewers"]
        assert "drukarmy:auth" not in perms["Shop"]

    async def test_the_secrets_are_redacted(self):
        from backend.app.services.log_reader import USER_CREDENTIAL_FIELDS

        assert {"drukarmy_token", "drukarmy_refresh_token", "drukarmy_pending_device_code"} <= set(
            USER_CREDENTIAL_FIELDS
        )
