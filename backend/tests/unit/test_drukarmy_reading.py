"""DrukArmy's answers read into facts: a take, its variant, its files and their print parameters.

The shapes are their own (Rails ``FulfillmentRequest::Single`` and ``drar-api``'s ``print_specs``,
2026-12-27).
"""

from __future__ import annotations

import dataclasses
import json
import logging
from datetime import date, datetime

import pytest

from backend.app.schemas.drukarmy import DrukArmyOption, DrukArmyText
from backend.app.services.drukarmy import DrukArmyError, RefusedFor, RequestsRefused
from backend.app.services.drukarmy_reading import (
    Check,
    CheckFile,
    Reason,
    SpecFile,
    TakeFacts,
    card_infill,
    card_pictures,
    discarded,
    kept_check,
    read_check,
    recipient,
    set_key,
    shared_material,
    spec_files,
    take_facts,
    variant_name,
)

STORAGE = "https://ams3.digitaloceanspaces.com/drar-storage"
SIGNED = f"{STORAGE}/a.stl?X-Amz-Expires=3600&X-Amz-Signature=SECRET"


def option(uk: str, value: str, en: str | None = None, value_en: str | None = None) -> DrukArmyOption:
    return DrukArmyOption(name=DrukArmyText(uk=uk, en=en), value=DrukArmyText(uk=value, en=value_en or value))


def size(value: str) -> DrukArmyOption:
    return option("Розмір", value, "Size")


def colour(value: str) -> DrukArmyOption:
    return option("Колір", value, "Colour", "black")


def magnet(value: str) -> DrukArmyOption:
    return option("Магніт", value, "Magnet")


def raw_option(name: str, value: str, kind: str = "string", **more) -> dict:
    return {"variant": name, "variant_uk": name, "variant_en": None, "value_type": kind, "value": value, **more}


def take(options: list[dict] | None = None, product: dict | None = None, **request) -> dict:
    return {
        "id": 901,
        "state": "accepted",
        "archived": False,
        "reserved": 20,
        "printed": 5,
        "shipped": 2,
        "request": {
            "id": 61719,
            "type": "print",
            "request_key": "abc",
            "state": "confirmed",
            "priority": "high",
            "minimal_fulfillment_quantity": 4,
            "deadline_date": "2026-12-27T22:00:00Z",
            "product_variant": {"sku": "W1-600", "options": options} if options is not None else None,
            "product": {
                "code": "W02453",
                "name_uk": "Корпус",
                "name_en": "Case",
                "description_uk": "<h1>Корпус&nbsp;дрона</h1><ul><li>міцний</li><li>легкий &amp; дешевий</li></ul>",
                "description_en": '<div class="trix-content">\n  \n</div>',
                "filament_types": [{"id": 1, "name": "PLA"}, {"id": 2, "name": "PETG"}, {"id": None, "name": "?"}],
                "product_infill_type_id": 7,
                **(product or {}),
            },
            **request,
        },
    }


FACTS = take_facts(take())


def row(name: str = "корпус.stl", **changes) -> dict:
    return {
        "name": "Корпус",
        "name_uk": "Корпус",
        "name_en": "Case",
        "stl_filename": name,
        "stl_file_url": SIGNED,
        "stl_file_byte_size": 84,
        "stl_file_updated_at": "2026-05-02T10:00:00Z",
        "images": [{"url": f"{STORAGE}/p.png?X-Amz-Signature=SECRET"}],
        "created_at": "2026-05-01T10:00:00.123456Z",
        "updated_at": "2026-06-01T10:00:00Z",
        "discarded_at": None,
        "description_uk": f'<p>Без кайми</p><img src="{SIGNED}">',
        "order_index": 0,
        "quantity": 1,
        **changes,
    }


def walk(value: object):
    if isinstance(value, dict):
        for entry in value.values():
            yield from walk(entry)
    elif isinstance(value, list):
        for entry in value:
            yield from walk(entry)
    else:
        yield value


# --- a take ------------------------------------------------------------------------


def test_a_take_is_read_into_facts():
    facts = take_facts(take(options=[raw_option("Розмір", "600")]))
    assert (facts.take_id, facts.state, facts.archived) == (901, "accepted", False)
    assert (facts.request_id, facts.request_key, facts.priority) == (61719, "abc", "high")
    assert (facts.reserved, facts.printed, facts.shipped, facts.minimum) == (20, 5, 2, 4)
    assert facts.deadline == date(2026, 12, 28)  # its midnight in Kyiv
    assert (facts.code, facts.name) == ("W02453", DrukArmyText(uk="Корпус", en="Case"))
    assert facts.variant_sku == "W1-600"
    assert facts.materials == {1: "PLA", 2: "PETG"}
    assert facts.infill_type_id == 7


def test_a_description_keeps_its_lines_and_no_markup():
    assert FACTS.description == DrukArmyText(uk="Корпус дрона\nміцний\nлегкий & дешевий", en=None)


def test_the_address_is_not_read():
    raw = take(address="Львів, SECRET", customer_address={"phone": "SECRET"}, location={"locality": "SECRET"})
    assert "SECRET" not in repr(dataclasses.asdict(take_facts(raw)))


@pytest.mark.parametrize(
    "options",
    [
        None,
        [],
        [raw_option("Default", "true", "boolean")],
        [raw_option("Default", "true", "boolean", value_uk="Так")],
    ],
)
def test_the_service_variant_is_no_variant(options):
    facts = take_facts(take(options=options))
    assert facts.options == ()
    assert set_key(facts.options) == ""


def test_a_yes_or_no_value_is_kept_as_one():
    facts = take_facts(
        take(options=[raw_option("Магніт", "true", "boolean", variant_en="Magnet", value_uk="Так", value_en="Yes")])
    )
    assert variant_name(facts.options, "uk") == "Магніт: так"
    assert variant_name(facts.options, "en") == "Magnet: yes"


@pytest.mark.parametrize("kind", ["soldering", "SolderingRequest"])
def test_a_request_to_solder_is_not_one_of_these(kind):
    with pytest.raises(RequestsRefused) as e:
        take_facts(take(type=kind))
    assert e.value.reason is RefusedFor.GONE


@pytest.mark.parametrize("raw", [{}, {"id": 5}, {**take(), "reserved": None}, take(product={"code": " "})])
def test_what_is_no_take_is_said_so(raw):
    with pytest.raises(DrukArmyError):
        take_facts(raw)


# --- a variant -----------------------------------------------------------------------


def test_a_variant_is_named_by_its_values():
    assert variant_name([size("600"), colour("чорний")], "uk") == "600, чорний"
    assert variant_name([size("600"), colour("чорний")], "en") == "600, black"
    assert variant_name([size("600"), magnet("true")], "uk") == "600, Магніт: так"
    assert variant_name([size("600"), magnet("false")], "en") == "600, Magnet: no"
    assert len(variant_name([size("6" * 300)], "uk")) == 128


def test_a_variant_is_known_by_its_set_of_values():
    assert set_key([size("600"), colour("чорний")]) == set_key([colour("Чорний"), size("600")])
    assert set_key([size("600")]) != set_key([size("1200")])
    assert set_key([size("600")]) != set_key([colour("600")])
    assert len(set_key([size("600")])) == 64
    # A translation somebody added later does not make another variant.
    assert set_key([option("Розмір", "600")]) == set_key([option("Розмір", "600", "Size", "600 mm")])


# --- files --------------------------------------------------------------------------


def test_a_checked_maker_is_in_work_as_their_site_says():
    # Another take of the product passed: theirs then calls the waiting one accepted.
    assert take_facts({**take(), "state": "application"}).state == "application"
    assert take_facts({**take(), "state": "application", "has_accepted_before": True}).state == "accepted"
    assert take_facts({**take(), "state": "rejected", "has_accepted_before": True}).state == "rejected"


def test_a_report_says_what_was_accepted_once_it_is_rated():
    sent = {"id": 1, "quality": "unknown", "quality_notes": None, "quantity_sent": 10}
    rated = {**sent, "id": 2, "quality": "mediocre", "quality_notes": "SECRET", "quantity_sent": 8}
    reports = take_facts({**take(), "fulfillment_reports": [sent, rated, {"quality": "good"}, None]}).reports
    assert {number: accepted for number, (accepted, _) in reports.items()} == {1: None, 2: 8}
    assert "SECRET" not in repr(reports)
    assert take_facts(take()).reports == {}


@pytest.mark.parametrize("change", [{"quality": "good"}, {"quantity_sent": 9}, {"quality_notes": "інше"}])
def test_a_report_that_changed_is_another_one(change):
    sent = {"id": 1, "quality": "bad", "quality_notes": "так", "quantity_sent": 10}
    before, after = (take_facts({**take(), "fulfillment_reports": [r]}).reports for r in (sent, {**sent, **change}))
    assert before != after and before == take_facts({**take(), "fulfillment_reports": [dict(sent)]}).reports


@pytest.mark.parametrize(
    ("details", "days"),
    [
        ({"print_weight": 400.0}, 2),  # 333 g a day
        ({"print_weight": 333}, 1),
        ({"print_weight": 5}, 1),
        (None, 6),
        ({}, 6),
        ({"print_weight": 0}, 6),
        ({"print_weight": -5}, 6),
        ({"print_weight": "400"}, 6),
    ],
)
def test_how_long_a_take_may_stand_still(details, days):
    assert take_facts({**take(), "print_details": details}).days == days


@pytest.mark.parametrize(
    ("said", "moment"),
    [("2026-12-28T12:30:00.5+02:00", datetime(2026, 12, 28, 10, 30)), (None, None), ("yesterday", None)],
)
def test_when_a_take_last_changed(said, moment):
    assert take_facts({**take(), "updated_at": said}).updated_at == moment


def test_photos_and_the_state_of_the_request():
    facts = take_facts({**take(), "quality_checks": [{"id": 1, "url": SIGNED}]})
    assert (facts.photos, facts.request_state) == (True, "confirmed")
    assert "SECRET" not in repr(facts)
    assert take_facts(take(state=None)).request_state is None
    assert (FACTS.photos, take_facts({**take(), "quality_checks": []}).photos) == (False, False)


@pytest.mark.parametrize(
    ("reasons", "comment", "uk", "en"),
    [
        (
            [{"reason_uk": "Шари", "reason_en": "Layers"}, {"value": "Інше"}, {}],
            "<div>Перевірте <b>стіни</b></div>",
            "Шари; Інше. Перевірте стіни",
            "Layers; Інше. Перевірте стіни",
        ),
        ([{"value": "Шари."}], "Стіни", "Шари. Стіни", "Шари. Стіни"),
        ([{"value": "Шари"}, "рядок"], None, "Шари", "Шари"),
        (None, "<div>Стіни</div>", "Стіни", "Стіни"),
        (None, "<div> </div>", None, None),
    ],
)
def test_why_a_curator_refused(reasons, comment, uk, en):
    facts = take_facts({**take(), "reject_reasons": reasons, "curator_comment": comment})
    assert facts.verdict == DrukArmyText(uk=uk, en=en)


def test_what_a_take_says_of_its_check():
    raw = {
        **take(),
        "quality_checks": [
            {"id": 5, "filename": "a.jpg", "content_type": "image/jpeg", "url": SIGNED},
            {"id": 6, "filename": "b.mp4", "content_type": "video/mp4"},
            {"id": "7", "filename": "c.jpg"},
            {"id": 8},
            "рядок",
        ],
        "quality_check_passed": True,
        "product_has_check_video": True,
        "reject_reasons": [
            {
                "value": "Шари",
                "reason_uk": "Шари",
                "reason_en": "Layers",
                "article_uk_url": "/school/shary",
                "article_en_url": "https://app.drukarmy.org.ua/school/layers",
            },
            {
                "value": "Інше",
                "article_uk_url": "http://app.drukarmy.org.ua/school/x",
                "article_en_url": "//evil.test/",
            },
            {},
        ],
        "curator_comment": "<div>Зніміть <b>ще раз</b></div>",
        "quality_check_comment": "  Принтер: P1S\nдругий рядок ",
        "time_to_print": 95,
    }
    check = take_facts(raw).check
    assert check.files == (CheckFile(5, "a.jpg", False), CheckFile(6, "b.mp4", True), CheckFile(8, "", False))
    assert (check.passed, check.has_video, check.minutes) == (True, True, 95)
    assert check.reasons == (
        Reason(
            DrukArmyText(uk="Шари", en="Layers"),
            DrukArmyText(uk="https://app.drukarmy.org.ua/school/shary", en="https://app.drukarmy.org.ua/school/layers"),
        ),
        Reason(DrukArmyText(uk="Інше", en="Інше"), DrukArmyText()),
    )
    assert (check.words, check.comment) == ("Зніміть ще раз", "Принтер: P1S\nдругий рядок")
    assert "SECRET" not in repr(check)


def test_a_check_is_kept_and_read_again():
    raw = {
        **take(),
        "quality_checks": [{"id": 5, "filename": "a.jpg", "content_type": "image/jpeg", "url": SIGNED}],
        "reject_reasons": [{"reason_uk": "Шари", "reason_en": "Layers", "article_uk_url": "/school/shary"}],
        "curator_comment": "Ще раз",
        "time_to_print": 95,
    }
    check = take_facts(raw).check
    kept = json.loads(json.dumps(kept_check(check)))
    assert kept == {
        "files": [[5, "a.jpg", False]],
        "passed": False,
        "reasons": [
            {
                "text": {"uk": "Шари", "en": "Layers"},
                "article": {"uk": "https://app.drukarmy.org.ua/school/shary", "en": None},
            }
        ],
        "words": "Ще раз",
        "comment": None,
        "minutes": 95,
        "has_video": False,
    }
    assert read_check({**kept, "words_before": "Раніше"}) == check
    assert read_check(None) is None


def test_a_take_without_a_check():
    check = take_facts({**take(), "time_to_print": 0, "quality_check_comment": ""}).check
    assert check == Check((), False, (), None, None, None, False)


@pytest.mark.parametrize(
    ("said", "words"),
    [
        ("<div>Approved by Somebody One</div>", None),
        ("Auto-accepted because the user is a curator.", None),
        ("  ", None),
        (None, None),
        ("Approved, дякую", "Approved, дякую"),
        ("Чудово. Approved by me", "Чудово. Approved by me"),
    ],
)
def test_service_phrases_are_nobodys_words(said, words):
    """PrintArmy writes them itself when the curator writes nothing."""
    facts = take_facts({**take(), "curator_comment": said})
    assert (facts.check.words, facts.verdict) == (words, DrukArmyText(uk=words, en=words))


def test_a_file():
    file = spec_files([row(quantity=4)], FACTS, None)[0]
    assert (file.da_name, file.title, file.size, file.qty) == (
        "корпус.stl",
        DrukArmyText(uk="Корпус", en="Case"),
        84,
        4,
    )
    assert file.url == SIGNED
    assert "SECRET" not in repr(file)
    # What a file is known by: whole seconds of UTC, as the database gives them back.
    assert file.created_at == datetime(2026, 5, 1, 10, 0, 0)
    assert file.updated_at == datetime(2026, 5, 2, 10, 0, 0)  # when the file changed, not its description


@pytest.mark.parametrize("quantity", [None, 0, -2, "4"])
def test_no_quantity_is_one(quantity):
    assert spec_files([row(quantity=quantity)], FACTS, None)[0].qty == 1


def test_files_come_in_their_own_order():
    rows = [
        row("c.stl", order_index=2),
        row("b.stl", order_index=1, created_at="2026-05-02T10:00:00Z"),
        row("a.stl", order_index=1, created_at="2026-05-01T10:00:00Z"),
        row("d.stl", order_index=None),
    ]
    assert [file.da_name for file in spec_files(rows, FACTS, None)] == ["d.stl", "a.stl", "b.stl", "c.stl"]


def test_a_row_without_a_file_is_left_out_and_logged(caplog):
    caplog.set_level(logging.INFO)
    rows = [row(stl_filename=None), row(created_at=None), row(created_at="soon"), row("ok.stl")]
    assert [file.da_name for file in spec_files(rows, FACTS, None)] == ["ok.stl"]
    assert "3 of 4" in caplog.text


def test_a_discarded_row_is_no_file(caplog):
    caplog.set_level(logging.INFO)
    rows = [row("ok.stl"), row("old.stl", discarded_at="2026-05-03T10:00:00Z", stl_file_url=None)]
    assert [file.da_name for file in spec_files(rows, FACTS, None)] == ["ok.stl"]
    assert "say no name" not in caplog.text
    assert discarded(rows) == {(datetime(2026, 5, 1, 10, 0, 0), "old.stl")}


def test_the_version_falls_back_to_when_it_was_made():
    silent = {"stl_file_updated_at": None, "updated_at": None}
    assert spec_files([row(**silent)], FACTS, None)[0].updated_at == datetime(2026, 5, 1, 10, 0, 0)


def test_a_link_that_is_not_their_storage_is_no_link():
    assert spec_files([row(stl_file_url="https://elsewhere.test/a.stl")], FACTS, None)[0].url is None
    assert spec_files([row(stl_file_url=None)], FACTS, None)[0].url is None


@pytest.mark.parametrize(
    ("name", "printable"),
    [
        ("a.stl", True),
        ("a.OBJ", True),
        ("a.step", True),
        ("a.stp", True),
        ("a.3mf", True),
        ("a.gcode.3mf", False),
        ("a.gcode", False),
        ("a.zip", False),
        ("a.pdf", False),
        ("a", False),
    ],
)
def test_what_can_be_printed(name, printable):
    assert spec_files([row(name)], FACTS, None)[0].printable is printable


def test_a_name_no_table_holds_keeps_its_ending():
    name = spec_files([row("я" * 300 + ".stl")], FACTS, None)[0].da_name
    assert len(name) == 255 and name.endswith("я.stl")


# --- print parameters -----------------------------------------------------------------


def params(infill_name: str | None = None, /, **changes) -> dict:
    return spec_files([row(**changes)], FACTS, infill_name)[0].params


def test_print_parameters_are_read_and_the_rest_is_kept():
    read = params(
        layer_height="0.2",
        wall_lines_count="3-4",
        top_layers="5",
        bottom_layers=4,
        infill="15",
        supports=False,
        nozzle_diameters=["0.4"],
        filament_type_ids=[2],
        color="black",
        print_time=95,
        print_weight="42.5",
        supports_weight=0.0,
    )
    source = read.pop("source")
    assert read == {
        "layer_height": 0.2,
        "top_layers": 5,
        "bottom_layers": 4,
        "infill_percent": 15,
        "supports": False,
        "materials": ["PETG"],
        "nozzles": ["0.4"],
        "color": "black",
        "print_minutes": 95,
        "weight_g": 42.5,
        "supports_g": 0,
        "notes": "Без кайми",
        "unread": {"wall_loops": "3-4"},
    }
    assert (source["from"], source["updated_at"]) == ("drukarmy", "2026-06-01T10:00:00Z")
    assert source["raw"]["wall_lines_count"] == "3-4"
    assert source["raw"]["description_uk"] == f'<p>Без кайми</p><img src="{STORAGE}/a.stl">'
    assert not any("Signature" in str(value) for value in walk([read, source]))


@pytest.mark.parametrize(
    ("sent", "height"), [("0,2", 0.2), (" 0.28 ", 0.28), (0.3, 0.3), ("0.2 мм", None), ("", None), (True, None)]
)
def test_only_a_whole_number_is_read(sent, height):
    read = params(layer_height=sent)
    assert read.get("layer_height") == height
    # What was said and is no number is shown as it came; nothing said is nothing.
    assert read.get("unread") == ({"layer_height": sent} if sent == "0.2 мм" else None)


@pytest.mark.parametrize(("sent", "loops"), [("3", 3), ("3.0", 3), ("3.5", None), ("0", 0), (None, None)])
def test_a_count_is_whole(sent, loops):
    assert params(wall_lines_count=sent).get("wall_loops") == loops


def test_the_infill_is_named_only_when_it_is_the_products():
    assert params("gyroid", product_infill_type_id=7)["infill_type"] == "gyroid"
    assert "infill_type" not in params("gyroid", product_infill_type_id=8)
    assert "infill_type" not in params(None, product_infill_type_id=7)
    unknown = dataclasses.replace(FACTS, infill_type_id=None)
    assert "infill_type" not in spec_files([row(product_infill_type_id=None)], unknown, "gyroid")[0].params


def test_an_unknown_material_is_not_guessed():
    """And not shown: a number says nothing to a person."""
    assert params(filament_type_ids=[2, 99])["materials"] == ["PETG"]
    assert "unread" not in params(filament_type_ids=[99], product_infill_type_id=8)
    assert "materials" not in params(filament_type_ids=[99])
    assert params(filament_type_ids=[99])["source"]["raw"]["filament_type_ids"] == [99]


def test_a_row_of_nonsense_gives_a_file_all_the_same():
    odd = {"stl_filename": "a.stl", "created_at": "2026-05-01T10:00:00Z", "images": 5, "nozzle_diameters": "0.4"}
    read = spec_files([odd], FACTS, None)[0]
    assert (read.qty, read.url, set(read.params)) == (1, None, {"source"})


# --- the material of a line ---------------------------------------------------------------


def files(*materials: list[str] | None) -> list[SpecFile]:
    base = spec_files([row()], FACTS, None)[0]
    return [dataclasses.replace(base, params={"materials": names} if names else {}) for names in materials]


@pytest.mark.parametrize(
    ("materials", "chosen", "shared"),
    [
        (([["PETG", "PLA"], ["PETG"]]), "PETG", "PETG"),
        (([["PETG"], ["TPU"]]), "PETG", None),
        (([["PETG"], None]), "PETG", "PETG"),
        (([None]), "PETG", "PETG"),
        (([["PETG"]]), None, None),
        (([]), "PETG", "PETG"),
    ],
)
def test_a_line_has_one_material_only_when_all_its_files_do(materials, chosen, shared):
    assert shared_material(files(*materials), chosen) == shared


def test_what_is_not_printed_asks_for_no_material():
    model, archive = files(["PETG"], ["TPU"])
    assert shared_material([model, dataclasses.replace(archive, printable=False)], "PETG") == "PETG"


# --- the card ---------------------------------------------------------------------------------


def test_the_pictures_of_a_card():
    picture = {"content_type": "image/png", "medium_url": f"{STORAGE}/m?sig=1", "url": f"{STORAGE}/full?sig=1"}
    card = {
        "product": {
            "pressman_main_image": {"url": f"{STORAGE}/main?sig=1"},
            "pressman_images": [
                {"url": f"{STORAGE}/main?sig=2"},  # the main one again, signed anew
                picture,
                {"content_type": "video/mp4", "url": f"{STORAGE}/film"},
                {"url": "https://api.drukarmy.org.ua/rails/p.png"},
                *({"url": f"{STORAGE}/{n}"} for n in range(20)),
            ],
        }
    }
    found = card_pictures(card)
    assert found[:2] == (f"{STORAGE}/main?sig=1", f"{STORAGE}/full?sig=1")
    assert len(found) == 10
    assert card_pictures({}) == ()


@pytest.mark.parametrize(
    ("name", "word"), [("Гіроїд - Gyroid", "gyroid"), ("Гіроїд", "гіроїд"), (None, None), (5, None)]
)
def test_the_infill_of_a_card(name, word):
    assert card_infill({"product": {"product_infill_type": {"name": name}}}) == word


def test_facts_hold_no_link_and_no_picture():
    assert not {field.name for field in dataclasses.fields(TakeFacts)} & {"pictures", "address"}


# --- who the parcel goes to ----------------------------------------------------------------------------


def goes_to(line: object = None, /, **details) -> dict | None:
    request = {"address": line, "customer_address": details or None}
    found = recipient({"id": 901, "request": request})
    return found and found.model_dump(exclude_none=True)


NOVA_POST = {
    "recipient_first_name": " Іван ",
    "recipient_last_name": "Петренко",
    "phone_number": "+380501234567",
    "delivery_method": "np",
    "address": "Петренко Іван +380501234567 Львівська Стрий Відділення №1",
    "locality": "Стрий",
    "settlement": "Стрий",
    "settlement_type": "місто",
    "region": "Львівська",
    "np_branch": "Відділення №1: вул. Шевченка, 5",
    "pickup_point": None,
    "postal_code": None,
    "comment": None,
}


def test_a_branch_of_nova_post():
    assert goes_to("Петренко Іван …", **NOVA_POST) == {
        "name": "Петренко Іван",
        "phone": "+380501234567",
        "delivery_method": "np",
        "delivery_details": "Стрий, Львівська, Відділення №1: вул. Шевченка, 5",
    }


def test_the_post_and_another_way():
    said = {**NOVA_POST, "np_branch": None}
    post = goes_to(**{**said, "delivery_method": "up", "postal_code": "82400"})
    assert (post["delivery_method"], post["delivery_details"]) == ("up", "Стрий, Львівська, 82400")
    other = goes_to(**{**said, "delivery_method": "other", "pickup_point": "Автовокзал"})
    assert (other.get("delivery_method"), other["delivery_details"]) == (None, "Стрий, Львівська, Автовокзал")


def test_an_address_of_one_line():
    line = "Київ, відділення 5,  Іван 050 123 45 67"
    assert goes_to(line) == {"delivery_details": "Київ, відділення 5, Іван 050 123 45 67"}
    assert goes_to(None, address=line, delivery_method=None) == {
        "delivery_details": "Київ, відділення 5, Іван 050 123 45 67"
    }


@pytest.mark.parametrize("nothing", [None, "", "  ", "<hidden>", 5, []])
def test_no_address(nothing):
    """Hidden until the test print is accepted."""
    assert goes_to(nothing) is None
    assert goes_to(nothing, delivery_method="np", phone_number="") is None


def test_what_a_field_cannot_hold_is_whole_beside_it():
    line = "Дуже довга адреса " * 20
    assert goes_to(line) == {"rest": line.strip()}
    said = goes_to(**{**NOVA_POST, "np_branch": "В" * 300, "comment": "Дзвонити\nпісля 18"})
    assert said["name"] == "Петренко Іван" and "delivery_details" not in said
    assert said["rest"] == f"Стрий, Львівська, {'В' * 300}\nДзвонити після 18"


@pytest.mark.parametrize("raw", [{}, {"request": None}, {"request": {"customer_address": 7, "address": 7}}])
def test_an_answer_without_an_address_is_no_failure(raw):
    assert recipient(raw) is None
