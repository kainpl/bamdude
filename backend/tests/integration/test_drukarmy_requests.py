"""DrukArmy's print requests: what is asked for, what is shown, what never leaves the server.

The answers are DrukArmy's own shapes (``drar-api`` master, 2026-12-23), cut to the fields that
matter and with the ones that must not get out.
"""

from __future__ import annotations

import logging

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select

from backend.app.core.auth import create_media_token, generate_api_key
from backend.app.models.api_key import APIKey
from backend.app.models.drukarmy import DrukArmyTake
from backend.app.models.project import Project
from backend.app.models.user import User
from backend.app.services import drukarmy, drukarmy_connection, drukarmy_requests as service
from backend.tests.auth_helpers import mint_test_authority
from backend.tests.integration.test_drukarmy_connection import (  # noqa: F401
    API,
    FakeDrukArmy,
    _connect,
    _refused,
    clock,
)
from backend.tests.integration.test_library_folder_ownership import _make_user
from backend.tests.integration.test_media_token import _raw_get

pytestmark = pytest.mark.asyncio

STORAGE = "https://ams3.digitaloceanspaces.com/drar-storage"
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 40
LIST, FILTERS, COUNTS = "/api/requests", "/api/requests/available_params/print", "/api/requests/scope_counts/print"
ONE = "/api/requests/61719"

REQUEST = {
    "id": 61719,
    "type": "print",
    "priority": "high",
    "request_key": "abc",
    "quantity": 390,
    "minimal_fulfillment_quantity": 130,
    "product": {
        "code": "W02453",
        "name_uk": "Корпус",
        "name_en": "Case",
        "product_category": "Cases",
        "post_processing_enabled": False,
        "pressman_main_image": {
            "medium_url": f"{STORAGE}/medium1?X-Amz-Signature=one",
            "thumb_url": f"{STORAGE}/thumb1?X-Amz-Signature=one",
            "url": f"{STORAGE}/full1?X-Amz-Signature=one",
        },
        "optimized": True,
        "for_experienced": True,
        "has_check_video": False,
        "model_height": 146,
        "model_length": 75,
        "model_width": 78,
        "difficulty": "easy",
        "filament_types": [
            {"id": 1, "name": "PLA", "printer_type": "FDM"},
            {"id": 2, "name": "PETG", "printer_type": "FDM"},
            {"id": 3, "name": "ABS", "printer_type": "FDM"},
        ],
    },
    "product_variant": {
        "sku": "W02453-1",
        "options": [{"variant_uk": "Колір", "variant_en": "Colour", "value_uk": "Чорний", "value_en": "Black"}],
        "pressman_images": [],
    },
    "description_uk": "<h1>УФ&nbsp;1800</h1><p>390 шт</p>",
    "description_en": None,
    "highlighted": "orange",
    "deadline_date": "2026-12-23T22:00:00Z",
    "location": {"locality": "Билбасівка", "region": "Донецька область"},
    "created_at": "2026-12-01T10:00:00Z",
    "print_details": {
        "product_print_weight": 99.0,
        "product_supports_weight": 0.0,
        "supports": False,
        "colors": ["any"],
        "filament_type_ids": [1, 2],
        "nozzle_diameters": ["0.4", "0.6"],
    },
    "plastic_return": False,
    "reserved": 130,
    "printed": 85,
    "shipped": 0,
    "country": "ua",
}

DETAIL = {
    **REQUEST,
    "type": "PrintRequest",
    "address": "SECRET-ADDRESS, 5",
    "address_id": 777,
    "product": {
        **REQUEST["product"],
        "description_uk": "<b>Опис</b>",
        "victory_contribution_uk": "<div>Внесок</div>",
        "post_processing_uk": "<div>Зняти кайму</div>",
        "post_processing_en": '<div class="trix-content">\n  \n</div>',  # how a blank text comes
        "pressman_images": [
            {
                "content_type": "image/png",
                "url": f"{STORAGE}/full1?sig=two",
                "medium_url": f"{STORAGE}/medium1?sig=two",
            },
            {
                "content_type": "image/png",
                "url": "https://api.drukarmy.org.ua/rails/active_storage/blobs/redirect/x/p.png",
                "thumb_url": f"{STORAGE}/thumb2",
                "medium_url": None,
            },
            {"content_type": "video/mp4", "url": f"{STORAGE}/film"},
        ],
        "pressman_instruction_files": [
            {
                "filename": "how.pdf",
                "content_type": "application/pdf",
                "byte_size": 1200,
                "url": "https://api.drukarmy.org.ua/rails/active_storage/blobs/redirect/y/how.pdf",
            },
            {"filename": "bad.pdf", "url": "javascript:alert(1)"},
            {"filename": "elsewhere.pdf", "url": "https://elsewhere.test/a.pdf"},
        ],
        "infill": "20",
        "layer_height": "0.2",
        "wall_lines_count": 4,
        "top_layers": None,
        "product_infill_type": {"name": "Гіроїд - Gyroid"},
    },
}


class Requests(FakeDrukArmy):
    """DrukArmy with its requests: 404 for everything it refuses, as its ``authorize_access`` does."""

    def __init__(self, clock):  # noqa: F811
        super().__init__(clock)
        self.asked: list[tuple[str, dict]] = []
        self.scope = "user read:requests"  # a connection made before BamDude could take one
        self.maker = True
        self.files: dict[str, httpx.Response] = {}

    def params(self, path: str = LIST) -> dict:
        return [params for asked, params in self.asked if asked == path][-1]

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        assert request.headers["User-Agent"].startswith("BamDude/")
        if request.url.host != "api.drukarmy.org.ua" or path.startswith("/rails/"):
            assert "Authorization" not in request.headers
            self.asked.append((str(request.url), {}))
            return self.files.get(str(request.url).partition("?")[0], httpx.Response(404))
        if not path.startswith("/api/requests") and path != "/api/oauth/me":
            return await super().__call__(request)
        self.asked.append((path, dict(request.url.params)))
        until = self.access.get(request.headers["Authorization"].removeprefix("Bearer "))
        if until is None:
            return self.error(401 if path == "/api/oauth/me" else 404, "not_found")
        if path == "/api/oauth/me":
            return httpx.Response(200, json={"user_id": "1", "scope": self.scope})
        answer = self.answers.get(path)
        if isinstance(answer, Exception):
            raise answer
        if "read:requests" not in self.scope or not self.maker or answer is None:
            return self.error(404, "not_found")
        return answer


@pytest_asyncio.fixture
async def drar(clock):  # noqa: F811
    fake = Requests(clock)
    fake.answers = {
        LIST: httpx.Response(200, json={"total_pages": 11, "total_count": 250, "results": [REQUEST]}),
        ONE: httpx.Response(200, json=DETAIL),
        FILTERS: httpx.Response(
            200,
            json={
                "filament_type": [{"items_count": 157, "item": {"id": 3, "name": "ABS", "printer_type": None}}],
                "printer_type": [
                    {"name": "FDM", "count": 200, "available": True},
                    {"name": "SLA", "count": None, "available": False},
                ],
                "regions": ["Донецька область", "Bavaria, DE"],  # the second cannot be asked for
            },
        ),
        COUNTS: httpx.Response(
            200,
            json={"scope_counts": {"engineering": 250, "dummy": 9, "international": 18, "medical": 0, "veteran": 3}},
        ),
    }
    client = httpx.AsyncClient(transport=httpx.MockTransport(fake))
    drukarmy.set_shared_http_client(client)
    drukarmy_connection._PACES.clear()
    service._pictures.clear()
    yield fake
    drukarmy.set_shared_http_client(None)
    drukarmy_connection._PACES.clear()
    service._pictures.clear()
    await client.aclose()


@pytest_asyncio.fixture
async def connected(async_client, drar, clock):  # noqa: F811
    await _connect(async_client, drar, clock)
    return drar


async def _list(client, **params) -> dict:
    resp = await client.get(f"{API}/requests", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


# --- the list -------------------------------------------------------------------


class TestTheList:
    async def test_a_request(self, async_client, connected):
        page = await _list(async_client)
        assert (page["total"], page["page"], page["pages"]) == (250, 1, 11)
        item = page["items"][0]
        assert item["name"] == {"uk": "Корпус", "en": "Case"}
        assert (item["code"], item["priority"], item["highlight"], item["difficulty"]) == (
            "W02453",
            "high",
            "orange",
            "easy",
        )
        assert (item["quantity"], item["minimum"]) == (390, 130)
        assert (item["reserved"], item["printed"], item["shipped"]) == (130, 85, 0)
        assert (item["width"], item["length"], item["height"], item["weight"]) == (78, 75, 146, 99.0)
        assert (item["region"], item["locality"]) == ("Донецька область", "Билбасівка")
        assert item["for_experienced"] is item["optimized"] is True
        assert item["supports"] is False
        # Of the product's three materials, the two this request may be printed in.
        assert item["materials"] == ["PLA", "PETG"]
        assert item["nozzles"] == ["0.4", "0.6"]
        assert item["options"] == [{"name": {"uk": "Колір", "en": "Colour"}, "value": {"uk": "Чорний", "en": "Black"}}]
        assert item["note"] == {"uk": "УФ 1800 390 шт", "en": None}

    @pytest.mark.parametrize(
        ("section", "scope", "skip_dummy", "quality"),
        [
            ("engineering", "engineering", "true", "false"),
            ("medical", "medical", None, "false"),
            ("mockups", "dummy", "false", "false"),
            ("international", "international", None, "false"),
            ("quality", "engineering", None, "true"),
        ],
    )
    async def test_the_sections_of_their_site(self, async_client, connected, section, scope, skip_dummy, quality):
        await _list(async_client, section=section)
        sent = connected.params()
        assert (sent["scope"], sent.get("skip_dummy"), sent["quality_control"]) == (scope, skip_dummy, quality)
        assert (sent["type"], sent["special"], sent["sort"], sent["page"], sent["per_page"]) == (
            "print",
            "false",
            "priority desc",
            "1",
            "24",
        )
        assert sent["printer_type"] == "FDM"
        assert "query" not in sent

    @pytest.mark.parametrize(
        ("wanted", "sent"),
        [
            ({"printer_model": ["A1 Mini"]}, "180"),
            ({"printer_model": ["A1 mini", "P1S"]}, "256"),  # the largest of them
            ({"printer_model": ["H2D"]}, "320"),  # a bed of 350 × 320
            ({"printer_model": ["P1S"], "size_max": 100}, "100"),  # the stricter of the two
            ({"printer_model": ["P1S"], "size_max": 300}, "256"),
            ({"printer_model": ["Something else"]}, None),
        ],
    )
    async def test_what_fits_a_printer(self, async_client, connected, wanted, sent):
        await _list(async_client, **wanted)
        assert connected.params().get("max_product_size") == sent

    async def test_every_filter(self, async_client, connected):
        await _list(
            async_client,
            page=3,
            q="  корпус ",
            sort="deadline_date",
            descending=False,
            for_me=True,
            material=[1, 2],
            difficulty=["easy", "normal"],
            nozzle=["0.4"],
            color=["light_blue", "gray"],
            region=["Донецька область", "a,b"],
            quality_passed=True,
            no_post_processing=True,
            size_min=0,
            size_max=250,
            batch_weight_max=700,
        )
        sent = connected.params()
        assert sent == {
            "type": "print",
            "special": "false",
            "scope": "engineering",
            "skip_dummy": "true",
            "quality_control": "false",
            "page": "3",
            "per_page": "50",  # the ones meant for this person: the largest page there is
            "sort": "deadline_date asc",
            "query": "корпус",
            "filament_type": "1,2",
            "printer_type": "FDM",
            "difficulty": "easy,normal",
            "nozzle_diameter": "0.4",
            "color": "light_blue,gray",
            "region": "Донецька область",
            "special_for_user": "true",
            "quality_check_passed": "true",
            "post_processing_enabled": "false",
            "min_product_size": "0",
            "max_product_size": "250",
            "max_minimal_fulfillment_weight": "700",
        }

    @pytest.mark.parametrize(
        "params",
        [
            {"section": "all"},
            {"sort": "id; drop"},
            {"color": "pink"},
            {"page": 0},
            {"size_max": -1},
            {"batch_weight_max": 0},
        ],
    )
    async def test_nothing_else_is_sent_on(self, async_client, connected, params):
        assert (await async_client.get(f"{API}/requests", params=params)).status_code == 422
        assert not connected.asked

    async def test_an_odd_entry_empties_a_field_not_the_page(self, async_client, connected):
        odd = {
            "id": 5,
            "product": {"name_uk": 7, "model_width": "wide", "filament_types": [None, {"id": 1}]},
            "product_variant": None,
            "print_details": None,
            "location": None,
            "deadline_date": "soon",
            "quantity": True,
            "reserved": None,
        }
        connected.answers[LIST] = httpx.Response(200, json={"results": [None, {"id": "x"}, odd], "total_count": None})
        page = await _list(async_client)
        assert (page["total"], page["pages"], len(page["items"])) == (1, 1, 1)
        item = page["items"][0]
        assert item["name"] == {"uk": None, "en": None}
        assert item["quantity"] is item["deadline"] is item["picture"] is item["weight"] is None
        assert (item["reserved"], item["materials"]) == (0, [])

    async def test_the_filters_and_the_numbers(self, async_client, connected):
        resp = await async_client.get(f"{API}/requests/filters", params={"section": "international"})
        assert resp.json() == {
            "materials": [{"id": 3, "name": "ABS", "count": 157}],
            "regions": ["Донецька область"],
            "counts": {"engineering": 250, "medical": 0, "mockups": 9, "international": 18},
        }
        assert connected.params(FILTERS) == {"special": "false", "quality_control": "false", "international": "true"}
        assert connected.params(COUNTS) == {"printer_type": "FDM"}

    async def test_the_medical_section_shows_no_borrowed_numbers(self, async_client, connected):
        """DrukArmy counts materials over every section there."""
        body = (await async_client.get(f"{API}/requests/filters", params={"section": "medical"})).json()
        assert body["materials"] == [{"id": 3, "name": "ABS", "count": None}]


# --- one request ------------------------------------------------------------------


class TestOneRequest:
    async def test_the_details(self, async_client, connected):
        body = (await async_client.get(f"{API}/requests/61719")).json()
        assert body["description_html"]["uk"] == "<h1>УФ 1800</h1><p>390 шт</p>"
        assert body["product_html"]["uk"] == "<b>Опис</b>"
        assert body["contribution_html"]["uk"] == "<div>Внесок</div>"
        assert body["post_processing_html"] == {"uk": "<div>Зняти кайму</div>", "en": None}
        assert (body["infill"], body["infill_type"], body["layer_height"], body["walls"]) == (
            "20",
            {"uk": "Гіроїд", "en": "Gyroid"},
            "0.2",
            "4",
        )
        # Links of DrukArmy's own only: they become something the person clicks.
        assert [file["name"] for file in body["files"]] == ["how.pdf"]
        # The main picture is one of the product's too, signed anew; the film is no picture.
        assert len(body["pictures"]) == 2
        assert body["pictures"][0]["large"] == body["picture"]

    @pytest.mark.parametrize(
        ("sent", "day"),
        [
            ("2026-12-27T22:00:00Z", "2026-12-28"),  # midnight in Kyiv, winter
            ("2026-07-29T21:00:00Z", "2026-07-30"),  # and summer
            ("2026-12-28T09:36:42Z", "2026-12-28"),
            ("2026-12-28", "2026-12-28"),
            ("9999-12-31T23:00:00Z", None),
        ],
    )
    async def test_the_deadline_is_a_day_in_kyiv(self, async_client, connected, sent, day):
        connected.answers[ONE] = httpx.Response(200, json={**DETAIL, "deadline_date": sent})
        assert (await async_client.get(f"{API}/requests/61719")).json()["deadline"] == day

    async def test_hard_spaces_become_plain_ones(self, async_client, connected):
        """A text with no other spaces would break inside its words."""
        connected.answers[ONE] = httpx.Response(
            200, json={**DETAIL, "description_uk": "<p>Дякую&nbsp;за\u00a0увагу</p>"}
        )
        body = (await async_client.get(f"{API}/requests/61719")).json()
        assert body["description_html"]["uk"] == "<p>Дякую за увагу</p>"

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("Спіраль Архимеда — Archimedean chords", {"uk": "Спіраль Архимеда", "en": "Archimedean chords"}),
            ("Tri-hexagon", {"uk": "Tri-hexagon", "en": None}),
            (None, {"uk": None, "en": None}),
        ],
    )
    async def test_an_infill_is_named_in_two_languages(self, async_client, connected, name, expected):
        product = {**DETAIL["product"], "product_infill_type": {"name": name}}
        connected.answers[ONE] = httpx.Response(200, json={**DETAIL, "product": product})
        assert (await async_client.get(f"{API}/requests/61719")).json()["infill_type"] == expected

    async def test_a_request_to_solder_is_not_one_of_these(self, async_client, connected):
        connected.answers[ONE] = httpx.Response(200, json={**DETAIL, "type": "SolderingRequest"})
        _refused(await async_client.get(f"{API}/requests/61719"), 404, "drukarmy_request_gone")

    async def test_the_address_stays_here(self, async_client, connected, caplog):
        caplog.set_level(logging.DEBUG)
        resp = await async_client.get(f"{API}/requests/61719")
        assert resp.status_code == 200
        assert "address" not in resp.text
        assert "SECRET" not in resp.text + caplog.text

    @pytest.mark.parametrize("number", ["0", "abc", "-1", "61719/print_specs"])
    async def test_a_request_is_asked_for_by_its_number_only(self, async_client, connected, number):
        assert (await async_client.get(f"{API}/requests/{number}")).status_code in (404, 422)
        assert not connected.asked


# --- the request an order was made of ------------------------------------------------

BY_KEY = "/api/requests/abc"


@pytest_asyncio.fixture
async def order(async_client, db_session, connected):
    """An order of a request that recruits no more: DrukArmy shows it by its key alone. A colleague took it."""
    _, colleague = await _make_user(async_client, username="colleague", permissions=["orders:read"])
    made = Project(name="Корпус")
    db_session.add(made)
    await db_session.flush()
    db_session.add(
        DrukArmyTake(da_id=900, request_id=61719, request_key="abc", user_id=colleague, project_id=made.id, asked=20)
    )
    await db_session.commit()
    connected.answers[ONE] = None
    connected.answers[BY_KEY] = httpx.Response(200, json=DETAIL)
    connected.asked.clear()
    return made.id


class TestTheRequestOfAnOrder:
    async def test_it_is_shown_when_it_no_longer_recruits(self, async_client, connected, order):
        _refused(await async_client.get(f"{API}/requests/61719"), 404, "drukarmy_request_gone")
        resp = await async_client.get(f"{API}/orders/{order}/request")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert (body["id"], body["code"], body["infill"]) == (61719, "W02453", "20")
        assert body["description_html"]["uk"] == "<h1>УФ 1800</h1><p>390 шт</p>"

    async def test_a_take_without_a_key_is_read_by_the_number(self, async_client, connected, order, db_session):
        (await db_session.scalar(select(DrukArmyTake))).request_key = None
        await db_session.commit()
        connected.answers[ONE] = httpx.Response(200, json=DETAIL)
        assert (await async_client.get(f"{API}/orders/{order}/request")).json()["id"] == 61719
        assert [path for path, _ in connected.asked if "requests" in path] == [ONE]

    async def test_it_is_read_with_the_readers_connection(self, async_client, connected, order, db_session):
        """Who took it has no connection at all here; who has none reads nothing."""
        assert (await async_client.get(f"{API}/orders/{order}/request")).status_code == 200
        headers, _ = await _make_user(async_client, username="reader", permissions=["orders:read", "drukarmy:auth"])
        connected.asked.clear()
        _refused(
            await async_client.get(f"{API}/orders/{order}/request", headers=headers), 409, "drukarmy_not_connected"
        )
        assert not connected.asked

    async def test_what_drukarmy_does_not_show_is_said(self, async_client, connected, order):
        connected.answers[BY_KEY] = None
        _refused(await async_client.get(f"{API}/orders/{order}/request"), 404, "drukarmy_request_gone")
        connected.answers[BY_KEY] = httpx.ConnectError("x")
        _refused(await async_client.get(f"{API}/orders/{order}/request"), 502, "drukarmy_unreachable")

    async def test_the_address_is_left_behind(self, async_client, connected, order, caplog):
        caplog.set_level(logging.DEBUG)
        connected.answers[BY_KEY] = httpx.Response(200, json={**DETAIL, "customer_address": {"phone": "SECRET-PHONE"}})
        resp = await async_client.get(f"{API}/orders/{order}/request")
        assert resp.status_code == 200
        assert "address" not in resp.text
        assert "SECRET" not in resp.text + caplog.text

    async def test_an_ordinary_order_has_none(self, async_client, connected, order, db_session):
        db_session.add(plain := Project(name="Звичайне"))
        await db_session.commit()
        connected.asked.clear()
        assert (await async_client.get(f"{API}/orders/{plain.id}/request")).status_code == 404
        assert (await async_client.get(f"{API}/orders/{order + 100}/request")).status_code == 404
        assert not connected.asked

    @pytest.mark.parametrize("rights", [["orders:read"], ["drukarmy:auth"]])
    async def test_both_rights_are_needed(self, async_client, connected, order, db_session, rights):
        headers, _ = await _make_user(async_client, username="reader", permissions=rights)
        assert (await async_client.get(f"{API}/orders/{order}/request", headers=headers)).status_code == 403
        assert not connected.asked

    async def test_a_key_is_refused(self, async_client, connected, order, db_session):
        owner = await db_session.scalar(select(User).where(User.username == "test_admin"))
        raw, hashed, prefix = generate_api_key()
        db_session.add(
            APIKey(
                name="k",
                key_hash=hashed,
                key_prefix=prefix,
                enabled=True,
                user_id=owner.id,
                owner_identity=owner.account_identity,
                contract_version=1,
                can_access_cloud=True,
                can_read_status=True,
                can_control_printer=True,
            )
        )
        await db_session.commit()
        request = async_client.build_request("GET", f"{API}/orders/{order}/request")
        request.headers.pop("Authorization", None)
        request.headers["X-API-Key"] = raw
        assert (await async_client.send(request)).status_code == 403
        assert not connected.asked


# --- what DrukArmy refuses ----------------------------------------------------------


class TestRefusals:
    @pytest.mark.parametrize("path", ["requests", "requests/filters", "requests/61719"])
    async def test_a_connection_made_before_the_right(self, async_client, connected, path):
        connected.scope = "user"
        _refused(await async_client.get(f"{API}/{path}"), 409, "drukarmy_scope_missing")

    async def test_an_account_that_is_no_maker(self, async_client, connected):
        connected.maker = False
        _refused(await async_client.get(f"{API}/requests"), 409, "drukarmy_no_access")
        _refused(await async_client.get(f"{API}/requests/filters"), 409, "drukarmy_no_access")

    async def test_a_request_that_is_gone(self, async_client, connected):
        _refused(await async_client.get(f"{API}/requests/5"), 404, "drukarmy_request_gone")

    @pytest.mark.parametrize(
        ("code", "refusal"),
        [("user_printer_missing", "drukarmy_printer_missing"), ("user_country_missing", "drukarmy_country_missing")],
    )
    async def test_a_profile_that_is_not_filled_in(self, async_client, connected, code, refusal):
        fields = {"base": [{"code": code, "message": code}]}
        connected.answers[LIST] = connected.error(422, "validation_error", fields=fields)
        _refused(await async_client.get(f"{API}/requests"), 409, refusal)

    async def test_not_connected(self, async_client, drar):
        _refused(await async_client.get(f"{API}/requests"), 409, "drukarmy_not_connected")

    @pytest.mark.parametrize(
        "answer",
        [
            httpx.ConnectError("x"),
            httpx.Response(500),
            httpx.Response(200, text="<html>"),
            httpx.Response(200, json={"a": 1}),
        ],
    )
    async def test_no_usable_answer(self, async_client, connected, answer):
        connected.answers[LIST] = answer
        _refused(await async_client.get(f"{API}/requests"), 502, "drukarmy_unreachable")

    async def test_a_token_that_died_early_is_refreshed_once(self, async_client, connected):
        """DrukArmy answers 404 to a token it does not know: that is not yet "no such request"."""
        connected.access.clear()
        assert (await _list(async_client))["total"] == 250
        assert len(connected.sent("/api/oauth/token", grant_type="refresh_token")) == 1

    async def test_a_revoked_connection_says_so(self, async_client, connected):
        connected.close_connection()
        _refused(await async_client.get(f"{API}/requests"), 409, "drukarmy_ended")


# --- pictures -----------------------------------------------------------------------


class TestPictures:
    async def test_the_picture_of_a_request(self, async_client, connected):
        key = (await _list(async_client))["items"][0]["picture"]
        connected.files[f"{STORAGE}/medium1"] = httpx.Response(200, content=PNG, headers={"Content-Type": "text/html"})
        resp = await async_client.get(f"{API}/pictures/{key}")
        assert (resp.status_code, resp.content) == (200, PNG)
        assert resp.headers["Content-Type"] == "image/png"
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert resp.headers["Cache-Control"].startswith("private")

    async def test_the_key_outlives_the_signature(self, async_client, connected):
        key = (await _list(async_client))["items"][0]["picture"]
        product = {**REQUEST["product"], "pressman_main_image": {"medium_url": f"{STORAGE}/medium1?X-Amz-Signature=2"}}
        connected.answers[LIST] = httpx.Response(200, json={"results": [{**REQUEST, "product": product}]})
        assert (await _list(async_client))["items"][0]["picture"] == key
        await async_client.get(f"{API}/pictures/{key}")
        assert connected.asked[-1][0] == f"{STORAGE}/medium1?X-Amz-Signature=2"

    async def test_a_key_nobody_was_given(self, async_client, connected):
        _refused(await async_client.get(f"{API}/pictures/{'0' * 64}"), 404, "drukarmy_picture_unknown")
        assert not connected.asked

    @pytest.mark.parametrize(
        "url",
        [
            "http://ams3.digitaloceanspaces.com/x",
            "https://digitaloceanspaces.com.elsewhere.test/x",
            "https://user@ams3.digitaloceanspaces.com/x",
            "https://ams3.digitaloceanspaces.com:8443/x",
            "https://127.0.0.1/x",
            "https://api.drukarmy.org.ua/rails/active_storage/blobs/redirect/x/p.png",
            "https://[bad/x",
            "file:///etc/passwd",
            None,
        ],
    )
    async def test_only_their_own_addresses_get_a_key(self, url):
        assert service._picture_key(url) is None

    async def test_a_picture_behind_their_sign_in_gives_way_to_one_that_opens(self):
        # A preview not made yet, and every gallery original, is an address of their file door.
        door = "https://api.drukarmy.org.ua/rails/active_storage/representations/redirect/x/p.png"
        found = service._picture({"thumb_url": door, "medium_url": door, "url": f"{STORAGE}/full"})
        assert found.small == found.large == service._picture_key(f"{STORAGE}/full")
        assert service._picture({"thumb_url": door, "url": door}) is None

    async def test_a_redirect_is_not_followed(self, async_client, connected):
        key = service._picture_key(f"{STORAGE}/p")
        connected.files[f"{STORAGE}/p"] = httpx.Response(302, headers={"Location": "http://169.254.169.254/latest"})
        _refused(await async_client.get(f"{API}/pictures/{key}"), 502, "drukarmy_unreachable")
        assert [url for url, _ in connected.asked] == [f"{STORAGE}/p"]

    @pytest.mark.parametrize(
        "answer",
        [
            httpx.Response(200, content=b"<svg onload=alert(1)>"),
            httpx.Response(403),
            httpx.Response(200, content=PNG + b"\0" * 100),
        ],
    )
    async def test_what_is_not_a_picture(self, async_client, connected, answer, monkeypatch):
        monkeypatch.setattr(drukarmy, "MAX_PICTURE_BYTES", 100)
        key = service._picture_key(f"{STORAGE}/p?sig=SECRET")
        connected.files[f"{STORAGE}/p"] = answer
        _refused(await async_client.get(f"{API}/pictures/{key}"), 502, "drukarmy_unreachable")

    async def test_an_img_brings_a_media_token(self, async_client, connected):
        key = service._picture_key(f"{STORAGE}/p")
        connected.files[f"{STORAGE}/p"] = httpx.Response(200, content=PNG)
        assert (await _raw_get(async_client, f"{API}/pictures/{key}")).status_code == 401
        token = await create_media_token(authority=await mint_test_authority(username="test_admin"))
        assert (await _raw_get(async_client, f"{API}/pictures/{key}?token={token}")).status_code == 200

    async def test_the_memory_of_pictures_is_bounded(self, monkeypatch):
        monkeypatch.setattr(service, "_MAX_PICTURES", 2)
        service._pictures.clear()
        keys = [service._picture_key(f"{STORAGE}/{n}") for n in ("a", "b", "a", "c")]
        assert list(service._pictures) == [keys[0], keys[3]]
        service._pictures.clear()
