"""A fault's text that is stored or sent to everyone is in the system language.

The catalogue held the Ukrainian text, and the callers forgot to ask for it: the
lookup's language defaulted to English. It has no default now.
"""

from __future__ import annotations

import inspect
from types import SimpleNamespace

import pytest

from backend.app import i18n, main
from backend.app.i18n.api_errors import translate_sentence
from backend.app.services import background_dispatch, downtime_hms, downtime_waits, hms_catalogue
from backend.app.services.bambu_mqtt import HMSError

SLICE_INCOMPLETE = HMSError(code="0x4014", attr=0x05024014, module=0x05, severity=1, full_code="05024014")
ENGLISH = "The slice file is incomplete."


@pytest.fixture(autouse=True)
def _an_h3c_and_the_language_put_back(monkeypatch):
    before = i18n.current_language()
    monkeypatch.setattr(hms_catalogue, "device_of", lambda _printer_id: "32X")
    monkeypatch.setattr(main, "hms_device_of", lambda _printer_id: "32X")
    yield
    i18n.set_language_cache(before)


def _refused_start() -> str:
    return background_dispatch._start_failure_message(7, SimpleNamespace(hms_errors=[SLICE_INCOMPLETE]))


def _failed_job() -> str:
    return main._format_hms_error_summary([{"code": "0x4014", "attr": 0x05024014, "full_code": "05024014"}], "32X")


def _downtime_record() -> str:
    return main._downtime_hms_errors(7, [SLICE_INCOMPLETE])[0][1]


def _downtime_wait() -> str:
    return downtime_waits.code_and_text(7, "0502_4014", None, "")[1]


@pytest.mark.parametrize("text_of", [_refused_start, _failed_job, _downtime_record, _downtime_wait])
def test_the_text_follows_the_system_language(text_of):
    ukrainian = hms_catalogue.describe("32X", "05024014", None, "uk")
    assert ukrainian and ENGLISH not in ukrainian

    i18n.set_language_cache("uk")
    assert ukrainian in text_of() and ENGLISH not in text_of()
    i18n.set_language_cache("en")
    assert ENGLISH in text_of()


def test_a_refused_start_is_read_whole_in_ukrainian():
    """The sentence is translated where it is shown, the quote inside it when it is raised."""
    i18n.set_language_cache("uk")

    shown = translate_sentence(_refused_start(), "uk")

    assert shown.startswith("Принтер відмовився починати друк (HMS 0502-4014: ")
    assert "refused" not in shown and ENGLISH not in shown


@pytest.mark.parametrize(
    "lookup", [hms_catalogue.describe, hms_catalogue.descriptions_for, downtime_hms.catalogue_text]
)
def test_no_lookup_picks_a_language_by_itself(lookup):
    assert inspect.signature(lookup).parameters["lang"].default is inspect.Parameter.empty
