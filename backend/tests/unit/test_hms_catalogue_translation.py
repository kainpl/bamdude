"""Ukrainian descriptions, and the deduplication that makes them affordable.

⚠️ **Deduplicate for TRANSLATION, never for storage.** The stored files stay
per-model and un-deduplicated — 1 271 codes carry different text on different
machines, so a merged catalogue would describe the wrong mechanism. But the same
sentence repeats across models: 65 927 stored strings are only 8 411
distinct ones, so translating the distinct set and expanding it back is an eighth
of the work for an identical result.

BambuStudio ships sixteen languages and Ukrainian is not among them, so this one
is ours to make.
"""

from __future__ import annotations

import json
import sys

from scripts import translate_hms_catalogue
from scripts.translate_hms_catalogue import distinct_strings, expand


class TestCollectingWhatNeedsTranslating:
    def test_each_distinct_string_appears_once(self) -> None:
        catalogues = {
            "20P": {"AAAA": "Nozzle clogged", "BBBB": "Bed not level"},
            "31B": {"CCCC": "Nozzle clogged"},
        }

        assert distinct_strings(catalogues) == {"Bed not level", "Nozzle clogged"}

    def test_nothing_to_translate_is_an_empty_set_not_an_error(self) -> None:
        assert distinct_strings({}) == set()
        assert distinct_strings({"20P": {}}) == set()


class TestPuttingThemBack:
    def test_a_translation_lands_under_every_code_that_used_it(self) -> None:
        """The expansion half of the trade: one translation, seven models."""
        catalogues = {"20P": {"AAAA": "Nozzle clogged"}, "31B": {"CCCC": "Nozzle clogged"}}
        translations = {"Nozzle clogged": "Сопло забите"}

        assert expand(catalogues, translations) == {
            "20P": {"AAAA": "Сопло забите"},
            "31B": {"CCCC": "Сопло забите"},
        }

    def test_an_untranslated_string_is_left_out_rather_than_left_in_english(self) -> None:
        """⚠️ The lookup already falls back to English, so an untranslated code
        resolves there anyway. Copying English into the uk file would hide which
        strings still need work — and make a half-finished translation look
        complete."""
        catalogues = {"20P": {"AAAA": "Nozzle clogged", "BBBB": "Bed not level"}}
        translations = {"Nozzle clogged": "Сопло забите"}

        assert expand(catalogues, translations) == {"20P": {"AAAA": "Сопло забите"}}

    def test_a_model_with_nothing_translated_yields_no_file_at_all(self) -> None:
        """An empty uk file would be indistinguishable from a translated one
        with no matches — and would be loaded and cached for nothing."""
        catalogues = {"20P": {"AAAA": "Nozzle clogged"}, "31B": {"CCCC": "Bed not level"}}
        translations = {"Nozzle clogged": "Сопло забите"}

        assert expand(catalogues, translations) == {"20P": {"AAAA": "Сопло забите"}}

    def test_a_blank_translation_is_not_a_translation(self) -> None:
        """The work file starts as every string mapped to "". A half-filled one
        must not write blanks over the English fallback."""
        catalogues = {"20P": {"AAAA": "Nozzle clogged", "BBBB": "Bed not level"}}
        translations = {"Nozzle clogged": "Сопло забите", "Bed not level": "   "}

        assert expand(catalogues, translations) == {"20P": {"AAAA": "Сопло забите"}}


def test_an_import_of_the_new_sentences_keeps_the_old_translations(tmp_path, monkeypatch) -> None:
    """A work file with only what a refresh added used to erase everything translated before it."""
    (tmp_path / "uk").mkdir()
    (tmp_path / "20P.json").write_text(
        json.dumps({"AAAA": "Nozzle clogged", "BBBB": "Bed not level"}), encoding="utf-8"
    )
    (tmp_path / "uk" / "20P.json").write_text(json.dumps({"AAAA": "Сопло забите"}), encoding="utf-8")
    work = tmp_path / "work.json"
    work.write_text(json.dumps({"Bed not level": "Стіл не рівний"}), encoding="utf-8")
    monkeypatch.setattr(translate_hms_catalogue, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(translate_hms_catalogue, "EN_DIR", tmp_path)
    monkeypatch.setattr(translate_hms_catalogue, "UK_DIR", tmp_path / "uk")
    monkeypatch.setattr(translate_hms_catalogue, "WORK_FILE", work)
    monkeypatch.setattr(sys, "argv", ["translate", "--import"])

    translate_hms_catalogue.main()

    assert json.loads((tmp_path / "uk" / "20P.json").read_text(encoding="utf-8")) == {
        "AAAA": "Сопло забите",
        "BBBB": "Стіл не рівний",
    }
