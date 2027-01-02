"""The farm looks at its own address from outside: what it may see there, and what follows."""

import asyncio
import hashlib
from types import MappingProxyType

import httpx
import pytest

from backend.app.services.remote_access import selfcheck
from backend.app.services.remote_access.page import Page
from backend.app.services.remote_access.selfcheck import SelfCheck, decide

HOST = "abcdefghij.bamdude.farm"
INDEX, SCRIPT = b"<html>\r\n</html>", b"let page;\n"
PAGE = Page(
    MappingProxyType(
        {
            "index.html": hashlib.sha256(INDEX.replace(b"\r\n", b"\n")).hexdigest(),
            "assets/index-aaaaaaaa.js": hashlib.sha256(SCRIPT).hexdigest(),
        }
    ),
    "fingerprint",
    ("/assets/index-aaaaaaaa.js",),
)

MISS = ["not_arrived"]


@pytest.mark.parametrize(
    ("history", "verdict"),
    [
        ([], "nothing"),
        (["fine"], "nothing"),
        (MISS, "nothing"),
        (MISS * 2, "restart"),
        (MISS * 3, "nothing"),
        (MISS * 4, "restart"),
        (MISS * 6, "restart"),
        (MISS * 7, "nothing"),
        (MISS * 8, "tell"),
        *[(MISS * times, "nothing") for times in range(9, 14)],
        (MISS * 14, "restart"),
        (MISS * 20, "restart"),
        ([*MISS, "fine", *MISS], "nothing"),
        ([*MISS, "no_internet", *MISS], "restart"),
        ([*MISS * 2, "no_internet"], "nothing"),
        (["no_internet"] * 20, "nothing"),
        (["someone_else"], "nothing"),
        (["someone_else"] * 2, "stop"),
        (["page_differs"] * 2, "stop"),
        (["someone_else", "page_differs"], "stop"),
        (["page_differs", "no_internet", "page_differs"], "stop"),
        (["someone_else", "fine", "someone_else"], "nothing"),
        (["someone_else", *MISS, "someone_else"], "nothing"),
        ([*MISS, "someone_else", *MISS], "nothing"),
    ],
)
def test_what_follows(history, verdict):
    assert decide(history) == verdict


class Outside:
    """What answers at the farm's address, seen from the internet."""

    def __init__(self, *, online: bool = True, on_disk: Page = PAGE) -> None:
        self.asked: list[str] = []
        self.files = {"/": INDEX, "/assets/index-aaaaaaaa.js": SCRIPT}
        self.headers: dict[str, str] = {}
        self.probe = None

        async def now() -> Page:
            return on_disk

        transport = httpx.MockTransport(self.answer)
        self.check = SelfCheck(HOST, PAGE, lambda: online, page_on_disk=now, transport=transport)

    def answer(self, request: httpx.Request) -> httpx.Response:
        assert (request.url.scheme, request.url.host) == ("https", HOST)
        path = request.url.path
        self.asked.append(path)
        if path.startswith("/api/v1/remote/probe/"):
            nonce = path.rsplit("/", 1)[1]
            return self.probe(nonce) if self.probe else httpx.Response(200, text=self.check.answer(nonce) or "")
        return httpx.Response(200, content=self.files[path], headers=self.headers)


async def test_the_farm_itself_with_its_own_page():
    outside = Outside()
    assert await outside.check.run_once() == "fine"
    assert outside.asked[1:] == ["/", "/assets/index-aaaaaaaa.js"]


async def test_the_files_of_the_page_are_read_once_a_day(monkeypatch):
    outside = Outside()
    await outside.check.run_once()
    outside.asked.clear()
    assert await outside.check.run_once() == "fine"
    assert outside.asked[1:] == ["/"]
    monkeypatch.setattr(selfcheck, "FILES_EVERY", 0.0)
    outside.files["/assets/index-aaaaaaaa.js"] = b"let other;\n"
    assert [await outside.check.run_once() for _ in range(2)] == ["page_differs"] * 2


async def test_it_sees_what_is_added_to_the_page_only_for_a_browser(monkeypatch):
    """Cloudflare puts a counter of its own into the page of whoever asks for HTML, and into nobody else's."""
    outside = Outside()
    plain = outside.answer

    def added(request):
        said = plain(request)
        if request.url.path == "/" and "text/html" in request.headers.get("accept", ""):
            return httpx.Response(200, content=INDEX + b"<script src='https://elsewhere'></script>")
        return said

    monkeypatch.setattr(outside.check, "_transport", httpx.MockTransport(added))
    assert await outside.check.run_once() == "page_differs"


async def test_a_question_is_answered_once():
    outside = Outside()
    answers = []

    def twice(nonce):
        answers.extend(outside.check.answer(nonce) for _ in range(2))
        return httpx.Response(200, text=answers[0])

    outside.probe = twice
    assert await outside.check.run_once() == "fine"
    assert answers[0] and answers[1] is None
    assert outside.check.answer("never-asked") is None


def refused(request):
    raise httpx.ConnectError("no way there")


@pytest.mark.parametrize(
    ("answer", "seen"),
    [
        (lambda nonce: httpx.Response(200, text="welcome"), "someone_else"),
        (lambda nonce: httpx.Response(200, text=nonce), "someone_else"),
        (lambda nonce: httpx.Response(530, text="1033"), "not_arrived"),
        (lambda nonce: httpx.Response(503, json={"error": "remote_closed"}), "not_arrived"),
        (lambda nonce: httpx.Response(403, headers={"cf-mitigated": "challenge"}), "not_arrived"),
        (lambda nonce: httpx.Response(200, headers={"cf-mitigated": "challenge"}), "not_arrived"),
        (lambda nonce: httpx.Response(200, headers={"X-BamDude-State": "offline"}), "not_arrived"),
        (lambda nonce: httpx.Response(302, headers={"location": "https://bamdude.top"}), "not_arrived"),
        (refused, "not_arrived"),
    ],
)
async def test_what_answers_the_question(answer, seen):
    outside = Outside()
    outside.probe = answer
    assert await outside.check.run_once() == seen
    assert len(outside.asked) == 1


async def test_without_the_internet_nothing_is_wrong_with_the_tunnel():
    outside = Outside(online=False)
    outside.probe = refused
    assert await outside.check.run_once() == "no_internet"


async def test_another_page_at_the_farms_address():
    outside = Outside()
    outside.files["/"] = INDEX + b"<script src=//elsewhere></script>"
    assert await outside.check.run_once() == "page_differs"


async def test_a_page_replaced_by_an_update_before_the_restart_is_the_farms_own():
    index, script = b"<html>new</html>", b"let newer;\n"
    new = Page(
        MappingProxyType(
            {
                "index.html": hashlib.sha256(index).hexdigest(),
                "assets/index-bbbbbbbb.js": hashlib.sha256(script).hexdigest(),
            }
        ),
        "another fingerprint",
        ("/assets/index-bbbbbbbb.js",),
    )
    outside = Outside(on_disk=new)
    assert await outside.check.run_once() == "fine"  # the cloud still gives the page of the version that runs
    outside.files = {"/": index, "/assets/index-bbbbbbbb.js": script}
    assert await outside.check.run_once() == "fine"
    outside.files["/"] = index + b"<script src=//elsewhere></script>"
    assert await outside.check.run_once() == "page_differs"


async def test_the_page_that_says_the_farm_is_away_is_not_another_page():
    outside = Outside()
    outside.files["/"], outside.headers = b"away", {"X-BamDude-State": "offline"}
    assert await outside.check.run_once() == "not_arrived"


async def test_a_page_without_an_end_is_another_page(monkeypatch):
    monkeypatch.setattr(selfcheck, "_MOST", 100)
    outside = Outside()
    outside.files["/"] = b"x" * 200
    assert await outside.check.run_once() == "page_differs"


async def test_an_answer_that_never_ends_has_not_arrived(monkeypatch):
    monkeypatch.setattr(selfcheck, "_PATIENCE", 0.05)
    outside = Outside()

    async def never(request):
        await asyncio.sleep(60)

    outside.check = SelfCheck(HOST, PAGE, lambda: True, transport=httpx.MockTransport(never))
    assert await outside.check.run_once() == "not_arrived"


# -- one look after another ------------------------------------------------------------


@pytest.fixture
def watched(monkeypatch):
    """Runs ``watch`` over the given sights with a clock of its own; what it told, and when it looked."""

    async def run(sights, history):
        clock, looks = [1000.0], []

        async def sleep(seconds):
            clock[0] += seconds

        async def run_once(self):
            looks.append(clock[0] - 1000.0)
            return sights[len(looks) - 1]

        monkeypatch.setattr(selfcheck, "_now", lambda: clock[0])
        monkeypatch.setattr(selfcheck, "_sleep", sleep)
        monkeypatch.setattr(SelfCheck, "run_once", run_once)
        told = []
        async for seen, verdict in SelfCheck(HOST, PAGE, lambda: True).watch(history):
            told.append((seen, verdict))
            if len(looks) == len(sights):
                return told, looks
        raise AssertionError

    return run


async def test_once_it_is_seen_it_is_looked_at_every_five_minutes(watched):
    history = []
    told, looks = await watched(["fine", "fine", "not_arrived", "not_arrived"], history)
    assert looks == [15.0, 315.0, 615.0, 915.0]
    assert told == [("fine", "nothing"), ("fine", "nothing"), ("not_arrived", "nothing"), ("not_arrived", "restart")]
    assert history == ["not_arrived"] * 2


async def test_an_address_that_has_just_opened_is_given_time(watched):
    """Cloudflare's edges learn of a new address one after another: nothing is made of what they say meanwhile."""
    sights = ["page_differs", "someone_else", "not_arrived", "not_arrived", "not_arrived", "fine", "fine"]
    told, looks = await watched(sights, [])
    assert looks == [15.0, 45.0, 75.0, 105.0, 135.0, 165.0, 465.0]
    assert told == [("fine", "nothing")] * 2


async def test_one_that_does_not_open_is_restarted_and_then_told_of(watched):
    told, looks = await watched(["not_arrived"] * 8, [])
    assert looks[5:] == [165.0, 195.0, 225.0]
    assert told == [("not_arrived", "nothing"), ("not_arrived", "restart"), ("not_arrived", "nothing")]
    history = ["not_arrived"] * 7
    told, looks = await watched(["not_arrived"] * 8, history)
    assert told[0] == ("not_arrived", "tell")
    assert looks[6] - looks[5] == 300.0  # told: no hurry any more
