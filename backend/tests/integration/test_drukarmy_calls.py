"""The calls that take a DrukArmy request, read a take and report what was shipped.

``Takes`` is DrukArmy with its takes, read from its two apps (2026-12-27): the Rails one answers the
takes (401 for a token it does not know, 404 ``insufficient_scope`` for a missing right, 404 for a
request that is full or not shown), the other one the requests and their files. What becomes of a take
there -- shipped, rated, cancelled, restored, a number typed on its page -- moves its numbers as their
``FulfillmentRequest`` and ``FulfillmentReport`` do. A waybill lives in two places of a report there: its
own ``ttn`` and a list of numbers, and a number in either is taken for every report of the request.

A test print (read 2027-01-01) is files added to a take one by one. A new one sends the take back to its
curator, an accepted one too, and then the passed check is gone: that one is the person's for the product,
not the take's.
"""

from __future__ import annotations

import logging
import math
import re
from datetime import datetime, timedelta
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
REPORTS = "/api/fulfillment_reports"
FILES = "/api/attachments"
_ACTIVE = ("application", "accepted")
TOKEN = "ACCESS-SECRET-TEST"  # noqa: S105


#: What their server takes as a file of a test print: its kind, and how large it may be.
_SHOWN = ("image/jpeg", "image/png", "video/mp4", "video/quicktime", "video/webm")
SHOWN_BYTES = 100 * 1024 * 1024


def _typed(name: str, value: str) -> int | bool | str:
    if name == "quality_check_comment":
        return value
    return value == "true" if value in ("true", "false") else int(value)


def parcel_form(request: httpx.Request) -> tuple[dict[str, str], list[tuple[str, str, bytes]]]:
    """The fields and the files of a multipart form."""
    kind, _, boundary = request.headers["Content-Type"].partition("; boundary=")
    assert kind == "multipart/form-data"
    fields: dict[str, str] = {}
    files: list[tuple[str, str, bytes]] = []
    for part in request.content.split(b"--" + boundary.encode())[1:-1]:
        head, _, value = part.removeprefix(b"\r\n").removesuffix(b"\r\n").partition(b"\r\n\r\n")
        name = re.search(rb'name="([^"]*)"', head)[1].decode()
        if named := re.search(rb'filename="([^"]*)"', head):
            files.append((name, named[1].decode(), value))
        else:
            fields[name] = value.decode()
    return fields, files


def normal(number: str, method: str) -> str:
    """What their ``TTNCleaner`` keeps of a number."""
    if method == "np":
        number = re.sub("[ .-]", "", number)
    number = number.strip()
    return number.upper() if re.fullmatch("[A-Za-z0-9]+", number) else number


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
        self.puts: list[dict] = []
        #: What the maker sent, by report: kept once a rating changed it, else 0. Only the report itself says it.
        self.sent_by: dict[int, int] = {}
        self.hidden: set[int] = set()  # reports it does not show
        self.unlisted: set[int] = set()  # hidden on the site: out of their take, and read by their number
        #: The list of numbers of each report: entry → number. The report's own ``ttn`` is beside it.
        self.lists: dict[int, dict[str, str]] = {}
        #: Every report that was sent: its fields and its files.
        self.report_posts: list[tuple[dict[str, str], list[tuple[str, str, bytes]]]] = []
        #: What the answers to the next reports are instead, each with whether the report was recorded.
        self.report_answers: list[tuple[httpx.Response | Exception, bool]] = []
        self.report_puts: list[tuple[int, str]] = []
        self.restored: list[int] = []
        self.warned: list[int] = []
        #: Every file of a test print that was sent: its take, its name, its kind and its bytes.
        self.file_posts: list[tuple[int, str, str, bytes]] = []
        #: What the answers to the next of them are instead, each with whether the file was kept.
        self.file_answers: list[tuple[httpx.Response | Exception, bool]] = []
        #: The products whose check the person has passed.
        self.passed: set[str] = set()
        # What the answer to the next take, refusal or change is instead; ``recorded`` says whether it was carried out.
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
        if path.startswith((TAKES, REPORTS, FILES)):
            if (hook := self.before.get(path)) and (request.method == "POST" or path.startswith(REPORTS)):
                await hook()
            if hook := self.before.get(f"{request.method} {path}"):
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
        needed = "read:requests" if request.method == "GET" else "manage:requests"
        if needed not in self.scope and "manage:requests" not in self.scope:
            return self.error(404, "insufficient_scope", required_scope=needed)
        if request.method == "POST" and path.endswith("/cancel"):
            form = parse_qs(request.content.decode())
            return self.refused(int(path.split("/")[-2]), archived=form.get("archived") == ["true"])
        if request.method == "POST" and path.endswith("/restore"):
            return self.brought_back(int(path.split("/")[-2]))
        if path == FILES:
            return self.shown(request)
        if path.startswith(REPORTS) and (request.method != "GET" or path.endswith("/trackings")):
            return self.parcel(request, path.removeprefix(REPORTS).strip("/").split("/"))
        if request.method == "PUT":
            said = parse_qs(request.content.decode(), keep_blank_values=True)
            form = {name: _typed(name, values[0]) for name, values in said.items()}
            return self.changed(int(path.split("/")[-1]), form)
        if path.startswith(REPORTS):
            return self.reported(int(path.split("/")[-1]))
        if request.method == "POST":
            return self.taken({k: int(v[0]) for k, v in parse_qs(request.content.decode()).items()})
        if path == TAKES:
            if self.posts and self.unread:
                self.unread -= 1
                return httpx.Response(502, text="<html>")
            wanted = request.url.params.get("request_id")
            rows = [t for t in reversed(self.takes) if wanted is None or str(t["request"]["id"]) == wanted]
            return self.page(request, [self.listing(take) for take in rows])
        found = [self.listing(take) for take in self.takes if path == f"{TAKES}/{take['id']}"]
        return httpx.Response(200, json=found[0]) if found else self.error(404, "not_found")

    def listing(self, take: dict) -> dict:
        shown = [row for row in take["fulfillment_reports"] if row["id"] not in self.unlisted]
        passed = take["state"] in ("accepted", "fulfilled") or self.product(take) in self.passed
        checked = {"quality_check_passed": passed, "has_accepted_before": passed}
        return {**checked, **take, "fulfillment_reports": shown}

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
        made = fulfillment(self.next_take, card, form["reserved_quantity"], updated_at=self.clock.now.isoformat())
        if self.product(made) in self.passed:
            words = "Auto-accepted because the quality check for this product passed."
            made.update(state="accepted", curator_comment=words)
        self.takes.append(made)
        return self.give(lost) if lost is not None else httpx.Response(201, json=self.takes[-1])

    def refused(self, number: int, *, archived: bool = False) -> httpx.Response:
        """What is not shipped goes back; one that is over already is a 404 like one that is not there."""
        self.refusals.append(number)
        lost, self.lost = self.lost, None
        if lost is not None and not self.recorded:
            return self.give(lost)
        found = [t for t in self.takes if t["id"] == number and t["state"] in ("application", "accepted", "rejected")]
        if not found:
            return self.error(404, "not_found")
        shipped = found[0]["shipped"]
        found[0].update(state="cancelled", reserved=shipped, printed=shipped, archived=archived)
        return self.give(lost) if lost is not None else httpx.Response(201, json=found[0])

    def changed(self, number: int, form: dict) -> httpx.Response:
        self.puts.append(form)
        lost, self.lost = self.lost, None
        if lost is not None and not self.recorded:
            return self.give(lost)
        if not any(take["id"] == number for take in self.takes):
            return self.error(404, "not_found")
        if (
            any(form.get(name, 0) < 0 for name in ("reserved", "printed"))
            or len(form.get("quality_check_comment", "")) > 2000
        ):
            return self.error(422, "validation_error")
        self.put(number, **form)
        return self.give(lost) if lost is not None else httpx.Response(200, json=self.one(number))

    def reported(self, number: int) -> httpx.Response:
        if answer := self.answers.get(f"{REPORTS}/{number}"):
            return self.give(answer)
        found = [r for take in self.takes for r in take["fulfillment_reports"] if r["id"] == number]
        if not found or number in self.hidden:
            return self.error(404, "not_found")
        entries = [{"id": entry, "number": number} for entry, number in self.lists[number].items()]
        sent = {"pressman_quantity_sent": self.sent_by.get(number, 0), "tracking_entries": entries}
        return httpx.Response(200, json={**found[0], **sent})

    # --- parcels ---
    def reports(self) -> list[dict]:
        return [row for take in self.takes for row in take["fulfillment_reports"]]

    def refused_field(self, field: str, code: str, message: str) -> httpx.Response:
        entry = {"code": code, "message": message}
        return httpx.Response(422, json={"success": False, "error": {"fields": {field: [entry]}, field: [message]}})

    def taken_number(self, take: dict, number: str, but: int | None = None) -> bool:
        """A number belongs to one report of a request, whoever's take it is of."""
        return any(
            number == row["ttn"] or number in self.lists[row["id"]].values()
            for other in self.takes
            if other["request"]["id"] == take["request"]["id"]
            for row in other["fulfillment_reports"]
            if row["id"] != but
        )

    def parcel(self, request: httpx.Request, parts: list[str]) -> httpx.Response:
        if request.method == "POST" and parts == [""]:
            return self.posted(*parcel_form(request))
        found = [r for r in self.reports() if str(r["id"]) == parts[0]]
        if not found:
            return self.error(404, "not_found")
        numbers = self.lists[found[0]["id"]]
        if request.method == "GET":
            return self.page(request, [{"id": entry, "number": number} for entry, number in numbers.items()])
        if request.method == "DELETE":
            gone = numbers.pop(parts[2], None)
            return self.error(404, "not_found") if gone is None else httpx.Response(200, json={"success": True})
        form = parse_qs(request.content.decode(), keep_blank_values=True)
        assert set(form) == {"ttn"}
        self.report_puts.append((found[0]["id"], form["ttn"][0]))
        return (
            self.give(self.report_answers.pop(0)[0]) if self.report_answers else self.waybill(found[0], form["ttn"][0])
        )

    def waybill(self, row: dict, number: str) -> httpx.Response:
        take = next(t for t in self.takes if row in t["fulfillment_reports"])
        number = normal(number, row["shipping_method"])
        if number and row["shipping_method"] in ("np", "datn") and self.taken_number(take, number, row["id"]):
            return self.refused_field("ttn", "taken_for_shipment", "Ви вже додали цю ТТН до цього запиту")
        row["ttn"] = number
        self.listed(row)
        return httpx.Response(200, json=row)

    def listed(self, row: dict) -> None:
        """A saved number of a report comes (back) into its list."""
        numbers = self.lists[row["id"]]
        if row["ttn"] and row["ttn"] not in numbers.values():
            self.entries += 1
            numbers[f"entry-{self.entries}"] = row["ttn"]

    entries = 0

    def posted(self, fields: dict[str, str], files: list[tuple[str, str, bytes]]) -> httpx.Response:
        self.report_posts.append((fields, files))
        answer, recorded = self.report_answers.pop(0) if self.report_answers else (None, True)
        if answer is not None and not recorded:
            return self.give(answer)
        found = [t for t in self.takes if str(t["id"]) == fields["fulfillment_request_id"]]
        if not found:
            return self.error(404, "not_found")
        method = fields.get("shipping_method", "np")
        number = normal(fields.get("ttn", ""), method)
        if number and method in ("np", "datn") and self.taken_number(found[0], number):
            return self.refused_field("ttn", "taken_for_shipment", "Ви вже додали цю ТТН до цього запиту")
        if int(fields["quantity_sent"]) <= 0:
            return self.refused_field("quantity_sent", "greater_than", "має бути більше 0")
        report = self.ship(
            found[0]["id"],
            int(fields["quantity_sent"]),
            ttn=number,
            method=method,
            comment=fields.get("fulfillment_request_comment"),
            images=len(files),
        )
        return self.give(answer) if answer is not None else httpx.Response(201, json=self.report_of(report))

    def brought_back(self, number: int) -> httpx.Response:
        self.restored.append(number)
        lost, self.lost = self.lost, None
        if lost is not None and not self.recorded:
            return self.give(lost)
        found = [t for t in self.takes if t["id"] == number and t["state"] == "cancelled"]
        if not found:
            return self.error(404, "not_found")
        shipped = found[0]["shipped"]
        found[0].update(state="accepted", reserved=shipped, printed=shipped, archived=False)
        self.settled(found[0])
        return self.give(lost) if lost is not None else httpx.Response(201, json=found[0])

    # --- a test print ---
    @staticmethod
    def product(take: dict) -> str | None:
        return (take["request"].get("product") or {}).get("code")

    def shown(self, request: httpx.Request) -> httpx.Response:
        fields, ((field, name, content),) = parcel_form(request)
        assert (fields["record_type"], fields["name"], field) == ("FulfillmentRequest", "quality_checks", "file")
        number = int(fields["record_id"])
        kind = re.search(rb"Content-Type: ([^\r\n]+)", request.content)[1].decode()
        self.file_posts.append((number, name, kind, content))
        answer, kept = self.file_answers.pop(0) if self.file_answers else (None, True)
        if answer is not None and not kept:
            return self.give(answer)
        if not any(take["id"] == number for take in self.takes):
            return self.error(404, "not_found")
        if kind not in _SHOWN or len(content) >= SHOWN_BYTES:
            return self.refused_field("quality_checks", "invalid", "має неправильний формат")
        row = self.hand_in(number, name, kind)
        return self.give(answer) if answer is not None else httpx.Response(201, json=row)

    files_there = 0

    def hand_in(self, number: int, name: str, kind: str = "image/jpeg") -> dict:
        """One more file of a test print, sent by us or added on the site: it is kept first, and then the take
        goes back to the curator."""
        self.files_there += 1
        row = {
            "id": self.files_there,
            "filename": name,
            "content_type": kind,
            "byte_size": 5,
            "url": f"{STORAGE}/check{self.files_there}?X-Amz-Signature=SECRET",
            "created_at": self.clock.now.isoformat(),
        }
        take = self.one(number)
        take.setdefault("quality_checks", []).append(row)
        if take["state"] == "accepted":
            self.passed.discard(self.product(take))
        if take["state"] in ("accepted", "rejected"):
            take["state"] = "application"
        take["updated_at"] = self.clock.now.isoformat()
        return row

    def answer(self, number: int, verdict: str, *, reasons: list[dict] | None = None, words: str | None = None) -> None:
        """The curator. What they accept is the product, so every take of it that waits is in work as well; one
        they have returned stays returned. Words are only ever replaced by new ones."""
        take = self.one(number)
        take["state"] = verdict
        if verdict == "accepted":
            self.passed.add(self.product(take))
            take["curator_comment"] = f"<div>{words or 'Approved by Somebody'}</div>"
            return
        self.passed.discard(self.product(take))
        take["reject_reasons"] = reasons or [{"id": 1, "value": "Слабкі шари", "locale": "uk"}]
        if words:
            take["curator_comment"] = f"<div>{words}</div>"

    def names(self, number: int) -> list[str]:
        """The files of a test print that are there."""
        return [row["filename"] for row in self.one(number).get("quality_checks", [])]

    # --- what becomes of a take there ---
    def one(self, number: int) -> dict:
        return next(take for take in self.takes if take["id"] == number)

    def put(self, number: int, touch: bool = False, **form) -> None:
        """Their ``PUT``: a cancelled take only moves in and out of the archive."""
        take = self.one(number)
        if take["state"] == "cancelled":
            form = {name: value for name, value in form.items() if name == "archived"}
        if take["state"] == "fulfilled" and form.get("reserved", take["reserved"]) != take["reserved"]:
            if take["request"].get("state") == "confirmed":
                take["state"] = "accepted"
        if touch or any(take.get(name) != value for name, value in form.items()):
            take["updated_at"] = self.clock.now.isoformat()
        take.update(form)
        self.settled(take)

    @staticmethod
    def settled(take: dict) -> None:
        """What a write there always ends with."""
        shipped = take["shipped"]
        if take["state"] in _ACTIVE and shipped >= take["reserved"] > 0:
            take.update(state="fulfilled", reserved=shipped, printed=shipped)
        elif take["state"] in _ACTIVE and take["archived"]:
            take.update(state="cancelled", reserved=shipped, printed=shipped)

    def ship(
        self,
        number: int,
        quantity: int,
        *,
        ttn: str = "",
        method: str = "np",
        comment: str | None = None,
        images: int = 1,
    ) -> int:
        report = len(self.sent_by) + 7001
        self.sent_by[report] = 0
        self.lists[report] = {}
        code = f"DA2612{report}"
        row = {
            "id": report,
            "quality": "unknown",
            "quality_notes": None,
            "quantity_sent": quantity,
            "code": code,
            "ttn": ttn or (code if method == "datn" else None),
            "ttn_status": "untracked",
            "shipping_method": method,
            "fulfillment_request_comment": comment,
            "created_at": self.clock.now.isoformat(),
            "images_count": images,
        }
        self.one(number)["fulfillment_reports"].append(row)
        self.listed(row)
        self.recalculated(report)
        return report

    def erased(self, report: int) -> None:
        """Deleted by its maker."""
        take = self.take_of(report)
        take["fulfillment_reports"] = [row for row in take["fulfillment_reports"] if row["id"] != report]
        del self.lists[report]
        self.recounted(take)

    def corrected(self, report: int, quantity: int) -> None:
        """The maker's own typo in a report."""
        self.report_of(report)["quantity_sent"] = quantity
        self.recalculated(report)

    def rate(self, report: int, quality: str, accepted: int | None = None) -> None:
        """A recipient's rating, with how many of the parcel are good; trash leaves none of them."""
        row = self.report_of(report)
        before = row["quantity_sent"]
        row.update(quality=quality, quality_notes="SECRET")
        if accepted is not None and accepted != before:
            self.sent_by[report] = self.sent_by[report] or before
            row["quantity_sent"] = accepted
        if quality == "trash" and row["quantity_sent"] > 0:
            self.sent_by[report], row["quantity_sent"] = row["quantity_sent"], 0
        counts = self.sent_by[report] > 0 or quality == "trash"
        self.recalculated(report, max(0, before - row["quantity_sent"]) if counts else 0)

    def report_of(self, report: int) -> dict:
        return next(r for take in self.takes for r in take["fulfillment_reports"] if r["id"] == report)

    def take_of(self, report: int) -> dict:
        return next(t for t in self.takes if any(r["id"] == report for r in t["fulfillment_reports"]))

    def recalculated(self, report: int, defective: int = 0) -> None:
        self.recounted(self.take_of(report), defective)

    def recounted(self, take: dict, defective: int = 0) -> None:
        shipped = sum(row["quantity_sent"] for row in take["fulfillment_reports"])
        if take["state"] == "cancelled":
            take.update(reserved=shipped, printed=shipped, shipped=shipped)
            return
        left = {name: max(take[name] - defective, shipped) for name in ("reserved", "printed")}
        take.update(shipped=shipped, updated_at=self.clock.now.isoformat(), **left)
        self.settled(take)

    def restore(self, number: int, batch: int) -> None:
        """«Відновити»: the route, and the site's own call after it, for one more batch."""
        take = self.one(number)
        assert take["state"] == "cancelled"
        shipped = take["shipped"]
        take.update(state="accepted", reserved=shipped, printed=shipped, archived=False)
        self.settled(take)
        self.put(number, reserved=shipped + batch)

    def daily(self) -> None:
        """Their check at 12:20: whoever let a take stand still is warned, and a day later it is taken back."""
        for take in self.takes:
            if take["state"] not in _ACTIVE or take["reserved"] <= 0 or take["updated_at"] is None:
                continue
            weight = take["print_details"].get("print_weight") or 0
            days = math.ceil(weight / 333) if weight > 0 else 6
            idle = self.clock.now - datetime.fromisoformat(take["updated_at"])
            if idle > timedelta(days=days + 1):
                take.update(state="cancelled", reserved=take["shipped"], printed=take["shipped"])
            elif idle > timedelta(days=days):
                self.warned.append(take["id"])

    def type_printed(self, number: int, printed: int, page: int) -> None:
        """A printed number typed on the site: its page sends the taken one it was opened with beside it."""
        self.put(number, printed=printed, reserved=page)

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


# --- changing one -----------------------------------------------------------------


class TestChanging:
    @pytest.mark.parametrize(
        ("what", "form"),
        [
            ({"reserved": 25}, {"reserved": 25}),
            ({"reserved": 25, "printed": 12}, {"reserved": 25, "printed": 12}),
            ({"reserved": 25, "archived": False}, {"reserved": 25, "archived": False}),
            ({"printed": 0}, {"printed": 0}),
            ({"touch": True}, {"touch": True}),
        ],
    )
    async def test_only_what_changes_is_sent(self, signed_in, what, form):
        number = await drukarmy.take(TOKEN, 7, 12)
        assert await drukarmy.change(TOKEN, number, **what) is None
        assert signed_in.puts == [form]

    @pytest.mark.parametrize(
        ("answer", "scope", "reason"),
        [
            ((404, "not_found"), None, RefusedFor.GONE),
            ((404, "insufficient_scope"), "user read:requests", RefusedFor.TAKE_SCOPE),
            ((422, "validation_error"), None, RefusedFor.CHANGE),
        ],
    )
    async def test_a_refusal_has_its_reason(self, signed_in, answer, scope, reason):
        number = await drukarmy.take(TOKEN, 7, 12)
        signed_in.scope = scope or signed_in.scope
        signed_in.lost, signed_in.recorded = signed_in.error(*answer), False
        with pytest.raises(RequestsRefused) as e:
            await drukarmy.change(TOKEN, number, reserved=25)
        assert (e.value.reason, signed_in.takes[0]["reserved"]) == (reason, 12)

    async def test_an_unknown_token_changed_nothing(self, signed_in):
        with pytest.raises(TokenRejected):
            await drukarmy.change("another", 901, reserved=25)
        assert signed_in.puts == []

    @pytest.mark.parametrize("answer", [httpx.ReadTimeout("SECRET"), httpx.Response(502, text="<html>")])
    async def test_a_lost_answer_is_told(self, signed_in, answer):
        number = await drukarmy.take(TOKEN, 7, 12)
        signed_in.lost = answer
        with pytest.raises(AnswerLost) as e:
            await drukarmy.change(TOKEN, number, reserved=25)
        assert "SECRET" not in str(e.value) and signed_in.takes[0]["reserved"] == 25

    async def test_the_time_and_the_comment(self, signed_in):
        """What the maker says of a test print. An empty comment takes away the one that is there."""
        number = await drukarmy.take(TOKEN, 7, 12)
        await drukarmy.change(TOKEN, number, minutes=95, comment="Принтер: P1S\nдругий рядок")
        await drukarmy.change(TOKEN, number, comment="")
        await drukarmy.change(TOKEN, number, minutes=None, comment=None, touch=True)
        assert signed_in.puts == [
            {"time_to_print": 95, "quality_check_comment": "Принтер: P1S\nдругий рядок"},
            {"quality_check_comment": ""},
            {"touch": True},
        ]
        assert (signed_in.takes[0]["time_to_print"], signed_in.takes[0]["quality_check_comment"]) == (95, "")
        signed_in.lost, signed_in.recorded = signed_in.refused_field("x", "too_long", "занадто довгий"), False
        with pytest.raises(RequestsRefused) as e:
            await drukarmy.change(TOKEN, number, comment="ще")
        assert (e.value.reason, e.value.said) == (RefusedFor.SAMPLE, "занадто довгий")


# --- a test print -----------------------------------------------------------------


@pytest.fixture
def sample(signed_in, tmp_path):
    """A take of twelve and a picture of the first one made of it."""
    signed_in.taken({"request_id": 7, "reserved_quantity": 12})
    signed_in.photo = tmp_path / f"{'a' * 32}.jpg"
    signed_in.photo.write_bytes(b"\xff\xd8--\r\n" + bytes(range(256)) * 700)
    return signed_in


class TestShowing:
    async def test_a_file_goes_under_its_own_name(self, sample, tmp_path):
        """The name is what it is found by afterwards."""
        video = tmp_path / f"{'b' * 32}.mp4"
        video.write_bytes(b"ftyp")
        assert await drukarmy.attach(TOKEN, 901, sample.photo, content_type="image/jpeg") is None
        await drukarmy.attach(TOKEN, 901, video, content_type="video/mp4")
        assert sample.file_posts == [
            (901, sample.photo.name, "image/jpeg", sample.photo.read_bytes()),
            (901, video.name, "video/mp4", b"ftyp"),
        ]
        assert sample.names(901) == [sample.photo.name, video.name]

    @pytest.mark.parametrize(
        "answer",
        [
            httpx.ReadTimeout("SECRET"),
            httpx.WriteTimeout("SECRET"),
            httpx.Response(502, text="<html>"),
            httpx.Response(408),
        ],
    )
    async def test_a_lost_file_says_so(self, sample, answer):
        sample.file_answers = [(answer, True)]
        with pytest.raises(AnswerLost) as e:
            await drukarmy.attach(TOKEN, 901, sample.photo, content_type="image/jpeg")
        assert "SECRET" not in str(e.value) and sample.names(901) == [sample.photo.name]

    async def test_a_refused_file_keeps_their_words(self, sample):
        with pytest.raises(RequestsRefused) as e:
            await drukarmy.attach(TOKEN, 901, sample.photo, content_type="text/plain")
        assert (e.value.reason, e.value.said) == (RefusedFor.SAMPLE, "має неправильний формат")
        assert "формат" not in str(e.value)  # the message is what goes to the log
        sample.file_answers = [(httpx.Response(413, text="<html>"), False)]
        with pytest.raises(RequestsRefused) as e:
            await drukarmy.attach(TOKEN, 901, sample.photo, content_type="image/jpeg")
        assert (e.value.reason, e.value.said) == (RefusedFor.SAMPLE, None)

    @pytest.mark.parametrize(
        ("answer", "scope", "reason"),
        [
            ((404, "not_found"), None, RefusedFor.GONE),
            ((404, "insufficient_scope"), "user read:requests", RefusedFor.TAKE_SCOPE),
            ((403, "forbidden"), None, RefusedFor.NO_ACCESS),
        ],
    )
    async def test_a_missing_right_is_no_fault_of_the_file(self, sample, answer, scope, reason):
        sample.scope = scope or sample.scope
        sample.file_answers = [(sample.error(*answer), False)]
        with pytest.raises(RequestsRefused) as e:
            await drukarmy.attach(TOKEN, 901, sample.photo, content_type="image/jpeg")
        assert e.value.reason is reason

    @pytest.mark.parametrize(
        "answer",
        [httpx.Response(429), httpx.Response(403, text="<html>"), httpx.Response(302), httpx.ConnectError("no")],
    )
    async def test_what_only_waits(self, sample, answer):
        sample.file_answers = [(answer, False)]
        with pytest.raises(DrukArmyError) as e:
            await drukarmy.attach(TOKEN, 901, sample.photo, content_type="image/jpeg")
        assert not isinstance(e.value, AnswerLost | RequestsRefused)

    async def test_what_is_not_sent(self, sample):
        """An unknown token, and a file that is not there any more."""
        with pytest.raises(TokenRejected):
            await drukarmy.attach("another", 901, sample.photo, content_type="image/jpeg")
        sample.photo.unlink()
        with pytest.raises(FileNotFoundError):
            await drukarmy.attach(TOKEN, 901, sample.photo, content_type="image/jpeg")
        assert sample.file_posts == []


# --- a parcel ---------------------------------------------------------------------


@pytest.fixture
def parcel(signed_in, tmp_path):
    """A take of twelve and two pictures of what was made of it."""
    photos = [tmp_path / "one.jpg", tmp_path / "two.jpg"]
    photos[0].write_bytes(b"\xff\xd8--\r\n" + bytes(range(256)) * 700)
    photos[1].write_bytes(b"\xff\xd8two")

    async def send(**changes) -> int:
        said = {"quantity": 12, "method": "np", "waybill": None, "comment": None, "photos": photos, **changes}
        return await drukarmy.send_report(TOKEN, 901, **said)

    signed_in.taken({"request_id": 7, "reserved_quantity": 12})
    signed_in.photos, signed_in.send = photos, send
    return signed_in


class TestReporting:
    async def test_a_report_goes_whole_with_its_photos(self, parcel):
        number = await parcel.send(waybill="20 4500 1234", comment="Дякую")
        ((fields, files),) = parcel.report_posts
        assert fields == {
            "fulfillment_request_id": "901",
            "quantity_sent": "12",
            "shipping_method": "np",
            "ttn": "20 4500 1234",
            "fulfillment_request_comment": "Дякую",
        }
        assert files == [("images[][file]", path.name, path.read_bytes()) for path in parcel.photos]
        assert (number, parcel.report_of(number)["ttn"]) == (7001, "2045001234")

    async def test_what_is_not_known_is_not_said(self, parcel):
        number = await parcel.send(method="datn")
        ((fields, _),) = parcel.report_posts
        assert set(fields) == {"fulfillment_request_id", "quantity_sent", "shipping_method"}
        assert parcel.report_of(number)["ttn"] == parcel.report_of(number)["code"]

    @pytest.mark.parametrize(
        "answer",
        [
            httpx.ReadTimeout("SECRET"),
            httpx.WriteTimeout("SECRET"),
            httpx.Response(502, text="<html>"),
            httpx.Response(408),
            httpx.Response(201, json={}),
            httpx.Response(201, json={"id": "7001"}),
        ],
    )
    async def test_a_lost_report_says_so(self, parcel, answer):
        parcel.report_answers = [(answer, True)]
        with pytest.raises(AnswerLost) as e:
            await parcel.send()
        assert "SECRET" not in str(e.value) and len(parcel.reports()) == 1

    async def test_a_number_already_there(self, parcel):
        await parcel.send(waybill="2045001234")
        with pytest.raises(RequestsRefused) as e:
            await parcel.send(waybill="20-4500-1234")
        assert e.value.reason is RefusedFor.WAYBILL_TAKEN
        assert e.value.said == "Ви вже додали цю ТТН до цього запиту"

    @pytest.mark.parametrize(
        ("answer", "said"),
        [
            (
                httpx.Response(422, json={"error": {"fields": {"images": [{"code": "x", "message": "Не те фото"}]}}}),
                "Не те фото",
            ),
            (httpx.Response(422, json={"error": {"code": "x", "message": "слово " * 100}}), ("слово " * 100)[:300]),
            (httpx.Response(413, text="<html>"), None),
            (httpx.Response(400, json={"error": "no"}), None),
        ],
    )
    async def test_any_other_refusal_keeps_their_words(self, parcel, answer, said):
        parcel.report_answers = [(answer, False)]
        with pytest.raises(RequestsRefused) as e:
            await parcel.send()
        assert (e.value.reason, e.value.said) == (RefusedFor.REPORT, said)
        assert said is None or said[:5] not in str(e.value)  # the message is what goes to the log

    @pytest.mark.parametrize(
        "answer",
        [httpx.Response(429), httpx.Response(403, text="<html>"), httpx.Response(302), httpx.ConnectError("no")],
    )
    async def test_what_only_waits(self, parcel, answer):
        parcel.report_answers = [(answer, False)]
        with pytest.raises(DrukArmyError) as e:
            await parcel.send()
        assert not isinstance(e.value, AnswerLost | RequestsRefused)

    @pytest.mark.parametrize(
        ("answer", "scope", "reason"),
        [
            ((404, "not_found"), None, RefusedFor.GONE),
            ((404, "insufficient_scope"), "user read:requests", RefusedFor.TAKE_SCOPE),
            ((403, "forbidden"), None, RefusedFor.NO_ACCESS),
        ],
    )
    async def test_a_missing_right_is_no_fault_of_the_report(self, parcel, answer, scope, reason):
        parcel.scope = scope or parcel.scope
        parcel.report_answers = [(parcel.error(*answer), False)]
        with pytest.raises(RequestsRefused) as e:
            await parcel.send()
        assert e.value.reason is reason

    async def test_an_unknown_token_reports_nothing(self, parcel):
        parcel.access.clear()
        with pytest.raises(TokenRejected):
            await parcel.send()
        assert parcel.report_posts == []

    async def test_a_photo_that_is_not_there(self, parcel):
        parcel.photos[1].unlink()
        with pytest.raises(FileNotFoundError):
            await parcel.send()
        assert parcel.report_posts == []

    async def test_nothing_of_a_report_is_logged(self, parcel, caplog):
        with caplog.at_level(logging.DEBUG):
            await parcel.send(waybill="2045001234", comment="SECRET words")
            parcel.report_answers = [(httpx.Response(422, json={"error": {"message": "SECRET 2045001234"}}), False)]
            with pytest.raises(RequestsRefused) as e:
                await parcel.send(waybill="2045009999", comment="SECRET words")
            assert "SECRET" not in str(e.value)
        assert not re.search("SECRET|20450", caplog.text)


class TestWaybills:
    async def test_a_new_number_leaves_the_old_one_in_the_list(self, parcel):
        number = await parcel.send(waybill="2045001234")
        await drukarmy.change_report(TOKEN, number, waybill="2045005678")
        assert parcel.report_puts == [(number, "2045005678")]
        rows = await drukarmy.waybills(TOKEN, number)
        assert [row.number for row in rows] == ["2045001234", "2045005678"]

    async def test_the_list_of_numbers(self, parcel):
        number = await parcel.send(waybill="2045001234")
        (row,) = await drukarmy.waybills(TOKEN, number)
        assert (row.number, parcel.asked[-1][1]) == ("2045001234", {"page": "1", "per_page": "50"})
        for _ in range(2):  # one that is gone already is dropped
            await drukarmy.drop_waybill(TOKEN, number, row.entry)
        assert await drukarmy.waybills(TOKEN, number) == []

    async def test_a_number_is_cleared(self, parcel):
        number = await parcel.send(waybill="2045001234")
        await drukarmy.change_report(TOKEN, number, waybill="")
        assert parcel.report_puts == [(number, "")] and not parcel.report_of(number)["ttn"]

    async def test_a_number_of_another_parcel(self, parcel):
        await parcel.send(waybill="2045001234", quantity=5)
        other = await parcel.send(quantity=5)
        with pytest.raises(RequestsRefused) as e:
            await drukarmy.change_report(TOKEN, other, waybill="2045001234")
        assert e.value.reason is RefusedFor.WAYBILL_TAKEN

    async def test_a_report_that_is_gone(self, parcel):
        for call in (
            drukarmy.change_report(TOKEN, 5, waybill="1"),
            drukarmy.waybills(TOKEN, 5),
        ):
            with pytest.raises(RequestsRefused) as e:
                await call
            assert e.value.reason is RefusedFor.GONE
        await drukarmy.drop_waybill(TOKEN, 5, "entry")

    async def test_a_lost_change_is_told(self, parcel):
        number = await parcel.send()
        parcel.report_answers = [(httpx.ReadTimeout("SECRET"), True)]
        with pytest.raises(AnswerLost) as e:
            await drukarmy.change_report(TOKEN, number, waybill="2045001234")
        assert "SECRET" not in str(e.value)


class TestRestoring:
    async def test_restore(self, signed_in):
        number = await drukarmy.take(TOKEN, 7, 12)
        with pytest.raises(RequestsRefused) as e:
            await drukarmy.restore(TOKEN, number)
        assert e.value.reason is RefusedFor.GONE
        await drukarmy.refuse(TOKEN, number)
        await drukarmy.restore(TOKEN, number)
        assert (signed_in.takes[0]["state"], signed_in.takes[0]["reserved"]) == ("accepted", 0)

    async def test_a_lost_answer_is_told(self, signed_in):
        number = await drukarmy.take(TOKEN, 7, 12)
        await drukarmy.refuse(TOKEN, number)
        signed_in.lost = httpx.Response(502, text="<html>")
        with pytest.raises(AnswerLost):
            await drukarmy.restore(TOKEN, number)
        assert signed_in.takes[0]["state"] == "accepted"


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

    async def test_a_report_says_what_was_sent(self, signed_in):
        report = signed_in.ship(await drukarmy.take(TOKEN, 7, 12), 10)
        signed_in.rate(report, "mediocre", 8)
        said = await drukarmy.report(TOKEN, report)
        assert (said["pressman_quantity_sent"], said["quantity_sent"], said["quality"]) == (10, 8, "mediocre")
        with pytest.raises(RequestsRefused) as e:
            await drukarmy.report(TOKEN, 5)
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
