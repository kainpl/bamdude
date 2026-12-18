"""A slicer CLI refusal is said by a sentence of ours, chosen by the number's NAME.

``services/slicer_cli_refusals`` holds one English sentence per constant of
either slicer's CLI table (``data/slicer_cli_errors.json``) and the four forms
that put a plate in front and the slicer's own words behind. The boundary
translates the form and the sentence inside it (one level); the slicer's words
are quoted, so they stay as the slicer wrote them.
"""

import json
import sys
from pathlib import Path

import pytest

from backend.app.i18n.api_errors import translate_sentence
from backend.app.services.slicer_cli_refusals import (
    SLICER_CLI_REFUSAL_FORMS,
    SLICER_CLI_REFUSAL_MESSAGES,
    compose_refusal,
    constant_name,
    table_text,
)

ROOT = Path(__file__).resolve().parents[4]
MIRROR = json.loads((ROOT / "backend" / "app" / "data" / "slicer_cli_errors.json").read_text(encoding="utf-8"))
UK = json.loads((ROOT / "backend" / "app" / "data" / "api_errors_uk.json").read_text(encoding="utf-8"))

sys.path.insert(0, str(ROOT / "scripts"))

import api_error_catalog as catalog_tool  # noqa: E402

FORMS = {
    "plate": "Plate {}: {}",
    "says": '{} The slicer says: "{}"',
    "plate_says": 'Plate {}: {} The slicer says: "{}"',
    "unknown": "The slicer refused the slice with error {}.",
}
UK_FORMS = {
    "plate": "Плита {}: {}",
    "says": "{} Слайсер каже: «{}»",
    "plate_says": "Плита {}: {} Слайсер каже: «{}»",
    "unknown": "Слайсер відмовився нарізати з помилкою {}.",
}
COOL_PLATE = "Plate 1: Cool Plate does not support filament 1"


def _names() -> set[str]:
    return {entry["name"] for table in MIRROR.values() for entry in table["errors"].values()} - {"CLI_SUCCESS"}


def test_every_name_of_both_tables_has_a_sentence():
    assert set(SLICER_CLI_REFUSAL_MESSAGES) == _names()
    assert len(SLICER_CLI_REFUSAL_MESSAGES) == 52


def test_the_forms_are_exactly_the_specs():
    assert SLICER_CLI_REFUSAL_FORMS == FORMS


@pytest.mark.parametrize("name", sorted(_names()))
def test_a_sentence_is_ours_and_has_its_ukrainian(name):
    sentence = SLICER_CLI_REFUSAL_MESSAGES[name]
    assert sentence.strip() == sentence and sentence.endswith(".")
    assert not sentence.startswith("Plate ")
    for banned in ("—", "before uploading", "MakerWorld", "Bambu Studio"):
        assert banned not in sentence
    assert UK.get(sentence), f"no Ukrainian for {name}"
    assert "—" not in UK[sentence]


def test_every_form_has_its_ukrainian():
    for form in FORMS.values():
        assert UK.get(form) == UK_FORMS[next(k for k, v in FORMS.items() if v == form)]


@pytest.mark.parametrize("name", sorted(_names()))
def test_each_form_says_the_sentence_in_ukrainian(name):
    sentence = SLICER_CLI_REFUSAL_MESSAGES[name]
    uk = UK[sentence]
    assert translate_sentence(sentence, "uk") == uk
    assert translate_sentence(FORMS["plate"].format(2, sentence), "uk") == f"Плита 2: {uk}"
    assert translate_sentence(FORMS["says"].format(sentence, "words"), "uk") == f"{uk} Слайсер каже: «words»"
    assert translate_sentence(FORMS["plate_says"].format(2, sentence, "words"), "uk") == (
        f"Плита 2: {uk} Слайсер каже: «words»"
    )


@pytest.mark.parametrize("slicer", ["bambu", "orca"])
def test_a_bed_plate_refusal_keeps_the_slicers_words_whole(slicer):
    text = compose_refusal(
        slicer=slicer,
        code=-61,
        plate=None,
        slicer_text=table_text(slicer, -61),
        diagnostic=COOL_PLATE,
    )
    sentence = SLICER_CLI_REFUSAL_MESSAGES["CLI_FILAMENT_NOT_MATCH_BED_TYPE"]
    assert text == f'{sentence} The slicer says: "{COOL_PLATE}"'
    uk = translate_sentence(text, "uk")
    assert uk.startswith(UK[sentence])
    assert f"«{COOL_PLATE}»" in uk


def test_words_with_double_quotes_inside_stay_whole():
    words = '[system:2]: "system"'
    text = compose_refusal(slicer="orca", code=-5, plate=3, slicer_text="x", diagnostic=words)
    uk = translate_sentence(text, "uk")
    assert uk == f"Плита 3: {UK[SLICER_CLI_REFUSAL_MESSAGES['CLI_CONFIG_FILE_ERROR']]} Слайсер каже: «{words}»"


def test_the_diagnostic_comes_before_the_slicers_own_text():
    text = compose_refusal(slicer="orca", code=-50, plate=None, slicer_text="own text", diagnostic="the reason")
    assert text.endswith(' The slicer says: "the reason"')


@pytest.mark.parametrize(
    ("slicer", "code", "name"),
    [("bambu", -61, "CLI_FILAMENT_NOT_MATCH_BED_TYPE"), ("orca", -101, "CLI_GCODE_PATH_CONFLICTS")],
)
def test_the_table_text_alone_adds_no_words(slicer, code, name):
    assert table_text(slicer, code).startswith(" ") == (code == -101)
    text = compose_refusal(slicer=slicer, code=code, plate=None, slicer_text=table_text(slicer, code), diagnostic=None)
    assert text == SLICER_CLI_REFUSAL_MESSAGES[name]


def test_a_diagnostic_equal_to_the_table_text_adds_no_words():
    table = table_text("bambu", -101)
    text = compose_refusal(slicer="bambu", code=-101, plate=2, slicer_text=table, diagnostic=table.strip() + " ")
    assert text == f"Plate 2: {SLICER_CLI_REFUSAL_MESSAGES['CLI_GCODE_PATH_CONFLICTS']}"


def test_the_slicers_own_text_is_said():
    own = "The plate has nothing to slice: it is empty, or no object on it is printable."
    text = compose_refusal(slicer="orca", code=-50, plate=None, slicer_text=own, diagnostic=None)
    assert text == f'{SLICER_CLI_REFUSAL_MESSAGES["CLI_NO_SUITABLE_OBJECTS"]} The slicer says: "{own}"'


def test_blank_words_add_nothing():
    sentence = SLICER_CLI_REFUSAL_MESSAGES["CLI_INVALID_PARAMS"]
    assert compose_refusal(slicer="bambu", code=-2, plate=None, slicer_text="  \n", diagnostic=" ") == sentence


def test_long_words_keep_their_end():
    words = "x" * 795 + " END."
    text = compose_refusal(slicer="bambu", code=-2, plate=None, slicer_text="", diagnostic=words)
    tail = text.split(' The slicer says: "', 1)[1][:-1]
    assert len(tail) == 500
    assert tail.startswith("…") and tail.endswith(" END.")


@pytest.mark.parametrize(("slicer", "code"), [("bambu", -999), ("cura", -61)])
def test_a_number_the_mirror_does_not_know(slicer, code):
    assert constant_name(slicer, code) is None
    text = compose_refusal(slicer=slicer, code=code, plate=None, slicer_text="Its text.", diagnostic="The reason")
    assert text == f'The slicer refused the slice with error {code}. The slicer says: "Its text. The reason"'
    assert translate_sentence(text, "uk") == (
        f"Слайсер відмовився нарізати з помилкою {code}. Слайсер каже: «Its text. The reason»"
    )


def test_an_unknown_number_says_a_diagnostic_equal_to_its_text_once():
    text = compose_refusal(slicer="orca", code=-999, plate=4, slicer_text="Same.", diagnostic=" Same.")
    assert text == 'Plate 4: The slicer refused the slice with error -999. The slicer says: "Same."'
    assert translate_sentence(text, "uk") == (
        "Плита 4: Слайсер відмовився нарізати з помилкою -999. Слайсер каже: «Same.»"
    )


def test_minus_25_is_two_things():
    assert constant_name("bambu", -25) == "CLI_3MF_FEATURE_NOT_SUPPORTED"
    assert constant_name("orca", -25) == "CLI_EXPORT_STATISTICS_ERROR"
    bambu = compose_refusal(slicer="bambu", code=-25, plate=None, slicer_text="", diagnostic=None)
    orca = compose_refusal(slicer="orca", code=-25, plate=None, slicer_text="", diagnostic=None)
    assert bambu != orca
    assert table_text("cura", -25) is None


def test_the_catalog_scanner_finds_every_sentence_and_form():
    found = catalog_tool.scan()
    for text in [*SLICER_CLI_REFUSAL_MESSAGES.values(), *FORMS.values()]:
        assert text in found, text
