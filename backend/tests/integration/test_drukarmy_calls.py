"""The calls that take a DrukArmy request and read a take.

``Takes`` is DrukArmy with its takes, read from its two apps (2026-12-27): the Rails one answers the
takes (401 for a token it does not know, 404 ``insufficient_scope`` for a missing right, 404 for a
request that is full or not shown), the other one the requests and their files.
"""

from __future__ import annotations

from urllib.parse import parse_qs

import httpx
import pytest
import pytest_asyncio

from backend.app.services import drukarmy, drukarmy_connection
from backend.app.services.drukarmy import AnswerLost, DrukArmyError, RefusedFor, RequestsRefused, TokenRejected
from backend.tests.integration.test_drukarmy_connection import _connect, clock  # noqa: F401
from backend.tests.integration.test_drukarmy_requests import STORAGE, Requests

pytestmark = pytest.mark.asyncio

TAKES = "/api/fulfillment_requests"
TOKEN = "ACCESS-SECRET-TEST"  # noqa: S105


def fulfillment(number: int, request: dict, quantity: int, **changes) -> dict:
    """A take as DrukArmy shows it."""
    return {
        "id": number,
        "state": "application",
        "archived": False,
        "created_at": "2026-12-28T10:00:00Z",
        "updated_at": "2026-12-28T10:00:00Z",
        "request": request,
        "fulfillment_reports": [],
        "print_details": {},
        "reserved": quantity,
        "printed": 0,
        "shipped": 0,
        **changes,
    }


class Takes(Requests):
    def __init__(self, clock):  # noqa: F811
        super().__init__(clock)
        self.scope = "user read:requests manage:requests"
        self.requests_by_id: dict[int, dict] = {}
        self.specs: dict[int, list[dict]] = {}
        self.takes: list[dict] = []
        self.next_take = 900
        self.posts: list[dict] = []
        self.refusals: list[int] = []
        # What the answer to the next take or refusal is instead; ``recorded`` says whether it was carried out.
        self.lost: httpx.Response | Exception | None = None
        self.recorded = True
        #: How many reads of the takes after the next POST get no answer either.
        self.unread = 0

    def live(self, request: httpx.Request) -> bool:
        return request.headers.get("Authorization", "").removeprefix("Bearer ") in self.access

    def page(self, request: httpx.Request, rows: list[dict]) -> httpx.Response:
        page, size = (int(request.url.params.get(name, default)) for name, default in (("page", 1), ("per_page", 50)))
        assert size <= 50
        return httpx.Response(
            200,
            json={
                "total_pages": -(-len(rows) // size),
                "total_count": len(rows),
                "results": rows[(page - 1) * size : page * size],
            },
        )

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.url.host != "api.drukarmy.org.ua":
            if hook := self.before.get(str(request.url).partition("?")[0]):
                await hook()
            return await super().__call__(request)
        if path.startswith(TAKES):
            if request.method == "POST" and (hook := self.before.get(path)):
                await hook()
            return self.fulfillment(request)
        parts = path.removeprefix("/api/requests/").split("/")
        if path.startswith("/api/requests/") and path not in self.answers:
            self.asked.append((path, dict(request.url.params)))
            if not self.live(request) or "requests" not in self.scope:
                return self.error(404, "not_found")
            if parts[1:] == ["print_specs"]:
                mine = any(take["request"]["id"] == int(parts[0]) for take in self.takes)
                return self.page(request, self.specs.get(int(parts[0]), [])) if mine else self.error(404, "not_found")
            for card in self.requests_by_id.values():
                if parts == [str(card["id"])] or parts == [card["request_key"]]:
                    return httpx.Response(200, json=card)
        return await super().__call__(request)

    def fulfillment(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.asked.append((path, dict(request.url.params)))
        if not self.live(request):
            return self.error(401, "unauthorized")
        needed = "manage:requests" if request.method == "POST" else "read:requests"
        if needed not in self.scope and "manage:requests" not in self.scope:
            return self.error(404, "insufficient_scope", required_scope=needed)
        if request.method == "POST" and path.endswith("/cancel"):
            return self.refused(int(path.split("/")[-2]))
        if request.method == "POST":
            return self.taken({k: int(v[0]) for k, v in parse_qs(request.content.decode()).items()})
        if path == TAKES:
            if self.posts and self.unread:
                self.unread -= 1
                return httpx.Response(502, text="<html>")
            wanted = request.url.params.get("request_id")
            rows = [t for t in reversed(self.takes) if wanted is None or str(t["request"]["id"]) == wanted]
            return self.page(request, rows)
        found = [take for take in self.takes if path == f"{TAKES}/{take['id']}"]
        return httpx.Response(200, json=found[0]) if found else self.error(404, "not_found")

    def taken(self, form: dict[str, int]) -> httpx.Response:
        self.posts.append(form)
        lost, self.lost = self.lost, None
        if lost is not None and not self.recorded:
            return self.give(lost)
        card = self.requests_by_id.get(form["request_id"])
        if card is None or card["reserved"] >= card["quantity"]:
            return self.error(404, "not_found")
        card["reserved"] += form["reserved_quantity"]
        self.next_take += 1
        self.takes.append(fulfillment(self.next_take, card, form["reserved_quantity"]))
        return self.give(lost) if lost is not None else httpx.Response(201, json=self.takes[-1])

    def refused(self, number: int) -> httpx.Response:
        """What is not shipped goes back; one that is over already is a 404 like one that is not there."""
        self.refusals.append(number)
        lost, self.lost = self.lost, None
        if lost is not None and not self.recorded:
            return self.give(lost)
        found = [t for t in self.takes if t["id"] == number and t["state"] in ("application", "accepted", "rejected")]
        if not found:
            return self.error(404, "not_found")
        found[0].update(state="cancelled", reserved=found[0]["shipped"], printed=found[0]["shipped"])
        return self.give(lost) if lost is not None else httpx.Response(201, json=found[0])

    @staticmethod
    def give(answer: httpx.Response | Exception) -> httpx.Response:
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest_asyncio.fixture
async def takes(clock):  # noqa: F811
    fake = Takes(clock)
    client = httpx.AsyncClient(transport=httpx.MockTransport(fake))
    drukarmy.set_shared_http_client(client)
    drukarmy_connection._PACES.clear()
    yield fake
    drukarmy.set_shared_http_client(None)
    drukarmy_connection._PACES.clear()
    await client.aclose()


@pytest.fixture
def signed_in(takes):
    """The fake with a token it knows and one request that can be taken."""
    takes.access[TOKEN] = takes.clock.now
    takes.requests_by_id[7] = {"id": 7, "request_key": "key7", "quantity": 100, "reserved": 40}
    return takes


# --- taking -----------------------------------------------------------------------


class TestTaking:
    async def test_a_take_is_its_number(self, signed_in):
        assert await drukarmy.take(TOKEN, 7, 12) == 901
        assert signed_in.posts == [{"request_id": 7, "reserved_quantity": 12}]

    @pytest.mark.parametrize(
        ("answer", "scope", "card", "refused"),
        [
            ((422, "total_fulfilled"), None, None, RefusedFor.FULL),
            ((422, "printer_size_error"), None, None, RefusedFor.PRINTER_SIZE),
            ((422, "validation_error"), None, None, RefusedFor.LIMIT),
            ((404, "insufficient_scope"), "user read:requests", None, RefusedFor.TAKE_SCOPE),
            ((404, "not_found"), None, {"reserved": 100}, RefusedFor.FULL),
            ((404, "not_found"), None, {"reserved": 40}, RefusedFor.NOT_ALLOWED),
            ((404, "not_found"), None, {}, RefusedFor.GONE),
        ],
    )
    async def test_every_refusal_has_its_reason(self, signed_in, answer, scope, card, refused):
        signed_in.lost, signed_in.recorded = signed_in.error(*answer), False
        signed_in.scope = scope or signed_in.scope
        if card is not None:
            signed_in.requests_by_id[7].update(card)
        if card == {}:
            signed_in.requests_by_id.clear()
        with pytest.raises(RequestsRefused) as e:
            await drukarmy.take(TOKEN, 7, 12)
        assert e.value.reason is refused
        assert [path for path, _ in signed_in.asked].count(TAKES) == 1  # sent once

    async def test_an_unknown_token_took_nothing(self, signed_in):
        with pytest.raises(TokenRejected):
            await drukarmy.take("another", 7, 12)
        assert not signed_in.takes

    @pytest.mark.parametrize(
        "answer",
        [
            httpx.ReadTimeout("SECRET"),
            httpx.RemoteProtocolError("SECRET"),
            httpx.Response(502, text="<html>"),
            httpx.Response(201, json={}),
            httpx.Response(200, json={"id": True}),
            httpx.Response(200, json={"id": "901"}),
        ],
    )
    async def test_a_lost_answer_is_told_from_an_unsent_one(self, signed_in, answer):
        signed_in.lost = answer
        with pytest.raises(AnswerLost) as e:
            await drukarmy.take(TOKEN, 7, 12)
        assert "SECRET" not in str(e.value)
        assert [take["id"] for take in signed_in.takes] == [901]

    @pytest.mark.parametrize(
        "answer", [httpx.ConnectError("no"), httpx.ConnectTimeout("no"), httpx.Response(302), httpx.Response(429)]
    )
    async def test_what_was_not_carried_out_is_no_lost_answer(self, signed_in, answer):
        signed_in.lost, signed_in.recorded = answer, False
        with pytest.raises(DrukArmyError) as e:
            await drukarmy.take(TOKEN, 7, 12)
        assert not isinstance(e.value, AnswerLost)

    async def test_a_refusal_whose_reason_was_not_read_is_no_lost_answer(self, signed_in):
        """PrintArmy refused, and did not answer when it was asked why: nothing was taken."""
        signed_in.requests_by_id[7]["reserved"] = 100
        signed_in.answers["/api/requests/7"] = httpx.ReadTimeout("SECRET")
        with pytest.raises(DrukArmyError) as e:
            await drukarmy.take(TOKEN, 7, 12)
        assert not isinstance(e.value, AnswerLost) and "SECRET" not in str(e.value)


# --- refusing one -----------------------------------------------------------------


class TestRefusing:
    async def test_the_rest_of_a_take_goes_back(self, signed_in):
        number = await drukarmy.take(TOKEN, 7, 12)
        assert await drukarmy.refuse(TOKEN, number) is None
        assert (signed_in.refusals, signed_in.takes[0]["state"]) == ([number], "cancelled")

    @pytest.mark.parametrize(
        ("answer", "scope", "reason"),
        [
            ((404, "not_found"), None, RefusedFor.GONE),
            ((404, "insufficient_scope"), "user read:requests", RefusedFor.TAKE_SCOPE),
        ],
    )
    async def test_a_refusal_has_its_reason(self, signed_in, answer, scope, reason):
        signed_in.scope = scope or signed_in.scope
        with pytest.raises(RequestsRefused) as e:
            await drukarmy.refuse(TOKEN, 5)
        assert e.value.reason is reason

    async def test_an_unknown_token_refused_nothing(self, signed_in):
        with pytest.raises(TokenRejected):
            await drukarmy.refuse("another", 5)
        assert signed_in.refusals == []

    @pytest.mark.parametrize("answer", [httpx.ReadTimeout("SECRET"), httpx.Response(502, text="<html>")])
    async def test_a_lost_answer_is_told(self, signed_in, answer):
        number = await drukarmy.take(TOKEN, 7, 12)
        signed_in.lost = answer
        with pytest.raises(AnswerLost) as e:
            await drukarmy.refuse(TOKEN, number)
        assert "SECRET" not in str(e.value)


# --- reading a take ----------------------------------------------------------------


class TestReading:
    async def test_the_takes_of_a_person(self, signed_in):
        first = await drukarmy.take(TOKEN, 7, 1)
        signed_in.takes[0]["archived"] = True
        second = await drukarmy.take(TOKEN, 7, 2)
        assert [take["id"] for take in await drukarmy.takes(TOKEN, request_id=7)] == [second, first]
        assert signed_in.asked[-1] == (TAKES, {"page": "1", "per_page": "50", "request_id": "7"})
        await drukarmy.takes(TOKEN, archived=False)
        assert signed_in.asked[-1] == (TAKES, {"page": "1", "per_page": "50", "archived": "false"})

    async def test_one_take(self, signed_in):
        number = await drukarmy.take(TOKEN, 7, 1)
        assert (await drukarmy.take_by_id(TOKEN, number))["reserved"] == 1
        with pytest.raises(RequestsRefused) as e:
            await drukarmy.take_by_id(TOKEN, 5)
        assert e.value.reason is RefusedFor.GONE

    async def test_all_pages_of_the_file_list_are_read(self, signed_in):
        await drukarmy.take(TOKEN, 7, 1)
        signed_in.specs[7] = [{"stl_filename": f"{n}.stl"} for n in range(120)]
        rows = await drukarmy.print_specs(TOKEN, 7)
        assert [row["stl_filename"] for row in rows] == [f"{n}.stl" for n in range(120)]
        assert len([path for path, _ in signed_in.asked if path.endswith("/print_specs")]) == 3

    async def test_a_file_list_that_never_ends(self, signed_in):
        """A page count is the other side's word."""
        await drukarmy.take(TOKEN, 7, 1)
        signed_in.answers["/api/requests/7/print_specs"] = httpx.Response(
            200, json={"total_pages": 10**9, "results": [{"name": "x"}, None]}
        )
        with pytest.raises(DrukArmyError):
            await drukarmy.print_specs(TOKEN, 7)
        signed_in.answers["/api/requests/7/print_specs"] = httpx.Response(200, json={"total_pages": 2, "results": {}})
        assert await drukarmy.print_specs(TOKEN, 7) == []

    async def test_a_card_by_its_key(self, signed_in):
        assert (await drukarmy.request_by_key(TOKEN, "key7"))["id"] == 7
        with pytest.raises(RequestsRefused):
            await drukarmy.request_by_key(TOKEN, "../oauth/me?x")
        assert signed_in.asked[-2][0] == "/api/requests/../oauth/me?x"  # one name in the path, not a way out

    @pytest.mark.parametrize("status", [403, 404])
    async def test_a_missing_right_is_told_from_a_missing_take(self, signed_in, status):
        signed_in.scope = "user"
        signed_in.answers["/api/requests/7/print_specs"] = signed_in.error(status, "insufficient_scope")
        with pytest.raises(RequestsRefused) as e:
            await drukarmy.print_specs(TOKEN, 7)
        assert e.value.reason is RefusedFor.SCOPE


# --- a file ---------------------------------------------------------------------------


class TestAFile:
    URL = f"{STORAGE}/file1?X-Amz-Signature=SECRET"

    async def test_a_file_is_written_as_it_comes(self, takes, tmp_path):
        content = bytes(range(256)) * 9000
        takes.files[f"{STORAGE}/file1"] = httpx.Response(200, content=content)
        path = tmp_path / "part.stl"
        assert await drukarmy.download_file(self.URL, path, limit=len(content)) == len(content)
        assert path.read_bytes() == content

    async def test_the_file_request_carries_no_token(self, takes, tmp_path):
        seen = []

        async def storage(request: httpx.Request) -> httpx.Response:
            seen.append({name.lower() for name in request.headers})
            return httpx.Response(200, content=b"solid")

        client = httpx.AsyncClient(transport=httpx.MockTransport(storage))
        drukarmy.set_shared_http_client(client)
        await drukarmy.download_file(self.URL, tmp_path / "part.stl", limit=100)
        await client.aclose()
        assert seen and not seen[0] & {"authorization", "cookie"}

    @pytest.mark.parametrize(
        ("url", "answer"),
        [
            ("https://elsewhere.test/file1", httpx.Response(200, content=b"solid")),
            ("http://ams3.digitaloceanspaces.com/file1", httpx.Response(200, content=b"solid")),
            (URL, httpx.Response(302, headers={"Location": "https://elsewhere.test/"})),
            (URL, httpx.Response(403)),
            (URL, httpx.Response(200, content=b"x" * 101)),
        ],
    )
    async def test_a_file_comes_only_from_the_storage(self, takes, tmp_path, url, answer):
        takes.files[url.partition("?")[0]] = answer
        path = tmp_path / "part.stl"
        with pytest.raises(DrukArmyError) as e:
            await drukarmy.download_file(url, path, limit=100)
        assert "SECRET" not in str(e.value)
        assert not path.exists()

    async def test_a_disk_that_refuses_is_no_answer_of_theirs(self, takes, tmp_path):
        takes.files[f"{STORAGE}/file1"] = httpx.Response(200, content=b"solid")
        with pytest.raises(OSError):
            await drukarmy.download_file(self.URL, tmp_path / "missing" / "part.stl", limit=100)
