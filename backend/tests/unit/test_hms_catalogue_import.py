"""The importer takes both halves of BambuStudio's catalogue.

⚠️ The halves are keyed differently, and that is the whole reason the previous
import missed almost everything: ``device_hms`` rows carry a 16-character full
code, ``device_error`` rows an 8-character short code. BamDude's hardcoded table
was keyed on short codes, so it intersected ``device_error`` in 692 places and
``device_hms`` in **zero** — while ``device_hms`` is the half printers actually
report.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from scripts import import_hms_catalogue
from scripts.import_hms_catalogue import (
    build_catalogue,
    carry_translations,
    known_device_types,
    known_translations,
    merge_catalogue,
)

_DATA_DIR = Path(__file__).resolve().parents[2] / "app" / "data" / "hms"


class TestFlatteningOneFile:
    def test_both_halves_are_taken(self) -> None:
        source = {
            "data": {
                "device_hms": {"en": [{"ecode": "050002000002000B", "intro": "Long form"}]},
                "device_error": {"en": [{"ecode": "0580409C", "intro": "Short form"}]},
            }
        }

        assert build_catalogue(source, "en") == {
            "050002000002000B": "Long form",
            "0580409C": "Short form",
        }

    def test_a_missing_half_is_not_an_error(self) -> None:
        """Not every prefix ships both sections."""
        source = {"data": {"device_hms": {"en": [{"ecode": "AAAA", "intro": "Only half"}]}}}

        assert build_catalogue(source, "en") == {"AAAA": "Only half"}

    def test_an_entry_without_text_is_dropped(self) -> None:
        """An empty description is worse than none: it renders as a blank line
        where the "unrecognised code" fallback would have told the operator
        something."""
        source = {
            "data": {
                "device_hms": {
                    "en": [
                        {"ecode": "AAAA", "intro": ""},
                        {"ecode": "BBBB", "intro": "   "},
                        {"ecode": "CCCC", "intro": "Real"},
                    ]
                }
            }
        }

        assert build_catalogue(source, "en") == {"CCCC": "Real"}

    def test_a_file_with_neither_section_yields_nothing_rather_than_raising(self) -> None:
        assert build_catalogue({"data": {}}, "en") == {}
        assert build_catalogue({}, "en") == {}

    def test_a_language_the_file_does_not_carry_yields_nothing(self) -> None:
        """BS ships 16 languages and `uk` is not among them. Asking for one that
        is absent must be empty, not a crash and not English mislabelled."""
        source = {"data": {"device_hms": {"en": [{"ecode": "AAAA", "intro": "English"}]}}}

        assert build_catalogue(source, "uk") == {}


class TestARefresh:
    """Bambu's live answer over what we ship: it adds and rewords, it never takes a text away."""

    def test_the_live_text_wins_and_a_retired_code_stays(self) -> None:
        merged = merge_catalogue(
            {"PACK": "packaged", "BOTH": "packaged"},
            {"BOTH": "shipped", "GONE": "retired by Bambu", "WORD": "old wording"},
            {"WORD": "new wording", "NEW": "a new code"},
        )

        assert merged == {
            "PACK": "packaged",
            "BOTH": "shipped",
            "GONE": "retired by Bambu",
            "WORD": "new wording",
            "NEW": "a new code",
        }

    def test_a_reworded_code_loses_the_ukrainian_of_its_old_sentence(self) -> None:
        known = known_translations(
            {"20P": {"KEEP": "Bed  not level", "WORD": "Old"}}, {"20P": {"KEEP": "Стіл не рівний", "WORD": "Старе"}}
        )

        assert carry_translations({"KEEP": "Bed not level", "WORD": "New"}, known) == {"KEEP": "Стіл не рівний"}

    def test_a_new_code_takes_the_ukrainian_its_sentence_has_on_another_model(self) -> None:
        known = known_translations({"20P": {"AAAA": "Nozzle clogged"}}, {"20P": {"AAAA": "Сопло забите"}})

        assert carry_translations({"BBBB": "Nozzle clogged"}, known) == {"BBBB": "Сопло забите"}

    def test_a_run_asks_bambu_for_a_packaged_model_too_and_writes_both_languages(self, tmp_path, monkeypatch) -> None:
        def answer(*rows):
            return {"data": {"device_hms": {"en": [{"ecode": code, "intro": text} for code, text in rows]}}}

        out, hms = tmp_path / "out", tmp_path / "bs" / "resources" / "hms"
        (out / "uk").mkdir(parents=True)
        hms.mkdir(parents=True)
        (hms / "hms_en_20P.json").write_text(json.dumps(answer(("PACK", "Packaged"))), encoding="utf-8")
        (out / "20P.json").write_text(json.dumps({"GONE": "Retired", "WORD": "Old"}), encoding="utf-8")
        (out / "uk" / "20P.json").write_text(json.dumps({"GONE": "Знято", "WORD": "Старе"}), encoding="utf-8")
        monkeypatch.setattr(import_hms_catalogue, "OUT_DIR", out)
        monkeypatch.setattr(import_hms_catalogue, "UK_DIR", out / "uk")
        monkeypatch.setattr(import_hms_catalogue, "known_device_types", lambda: ["20P"])
        monkeypatch.setattr(import_hms_catalogue, "fetch_catalogue", lambda _device, _lang: answer(("WORD", "New")))
        monkeypatch.setattr(sys, "argv", ["import", "--bs-checkout", str(tmp_path / "bs")])

        import_hms_catalogue.main()

        assert json.loads((out / "20P.json").read_text(encoding="utf-8")) == {
            "GONE": "Retired",
            "PACK": "Packaged",
            "WORD": "New",
        }
        assert json.loads((out / "uk" / "20P.json").read_text(encoding="utf-8")) == {"GONE": "Знято"}


class TestTheGeneratedFiles:
    """Guards the generator's output, not just its function — a script that
    silently wrote ``{}`` would pass every test above."""

    def test_every_model_has_a_file_with_a_plausible_number_of_entries(self) -> None:
        for prefix in known_device_types():
            path = _DATA_DIR / f"{prefix}.json"
            assert path.exists(), f"{prefix}.json missing – run scripts/import_hms_catalogue.py"
            entries = json.loads(path.read_text(encoding="utf-8"))
            # ⚠️ One floor for two populations. The seven BambuStudio packages
            # carry ~5 000 codes each; the ones fetched from Bambu for the
            # older machines (00M, 01P, 030, …) carry ~2 500, because those
            # printers have fewer things to report. The threshold is here to
            # catch an import that produced a stub or nothing at all, not to
            # assert they are the same size.
            assert len(entries) > 1500, f"{prefix}.json has only {len(entries)} entries"

    def test_no_entry_is_blank(self) -> None:
        for prefix in known_device_types():
            entries = json.loads((_DATA_DIR / f"{prefix}.json").read_text(encoding="utf-8"))
            blank = [code for code, text in entries.items() if not text.strip()]
            assert not blank, f"{prefix}.json has blank descriptions: {blank[:5]}"

    def test_both_key_shapes_are_present(self) -> None:
        """⚠️ The check that would have caught the original mistake. Importing
        only the 8-character half is exactly what BamDude did for years."""
        entries = json.loads((_DATA_DIR / "20P.json").read_text(encoding="utf-8"))

        assert any(len(code) == 16 for code in entries), "no device_hms rows – the half printers report"
        assert any(len(code) == 8 for code in entries), "no device_error rows"

    def test_the_code_that_started_this_is_present(self) -> None:
        """X2D, "not enough space on the USB flash drive". Reported by the
        printer, shown by BambuStudio, invisible in BamDude."""
        entries = json.loads((_DATA_DIR / "20P.json").read_text(encoding="utf-8"))

        assert "0500010000030004" in entries
        assert "space" in entries["0500010000030004"].lower()
