"""HMS codes that are not a downtime (``services/downtime_hms``) and the list m287 seeds.

A filament runout, a «device busy» refusal or a command the printer would not verify is part
of a working day, not a stop: none of them opens a downtime record. A pattern is 8 or 16
characters of ``0-9A-F?``; ``?`` stands for any one character. The seeded patterns are checked
against the whole HMS catalogue, so a real fault never slips into the list.
"""

from __future__ import annotations

import glob
import json
import re
from pathlib import Path

import pytest

from backend.app.migrations.m287_downtime_and_spare_parts import SEED_PATTERNS
from backend.app.services.downtime_hms import matches, normalise_pattern

HMS_DIR = Path(__file__).parents[2] / "app" / "data" / "hms"
ROUTINE = re.compile(r"run out|is empty|busy|verification failed", re.I)
FAULT = re.compile(r"abnormal|broken|error|cylinder|calibrat|failed to|may be|stuck|jam", re.I)


def _catalogue() -> dict[str, set[str]]:
    codes: dict[str, set[str]] = {}
    for path in glob.glob(str(HMS_DIR / "*.json")):
        for code, text in json.loads(Path(path).read_text(encoding="utf-8")).items():
            codes.setdefault(code.upper(), set()).add(text)
    return codes


def test_a_pattern_is_normalised():
    assert normalise_pattern("0700_2000_0002_0001") == "0700200000020001"
    assert normalise_pattern(" 07??_2?00 0002 0001 ") == "07??2?0000020001"
    assert normalise_pattern("0500c07f") == "0500C07F"


@pytest.mark.parametrize("raw", ["", "0700", "07002000000200011", "0700Z00000020001", "0700-2000-0002-0001"])
def test_a_malformed_pattern_is_refused(raw):
    with pytest.raises(ValueError):
        normalise_pattern(raw)


def test_a_wildcard_stands_for_one_character():
    assert matches("07??2?0000020001", "0701230000020001") is True
    assert matches("07??2?0000020001", "0700200000020003") is False
    assert matches("07??2?0000020001", "07012300") is False
    assert matches("05004004", "05004004") is True
    assert matches("05004004", "0500400400000000") is False


def test_seed_patterns_are_routine():
    catalogue = _catalogue()
    for pattern in SEED_PATTERNS:
        assert normalise_pattern(pattern) == pattern
        hit = [code for code in catalogue if matches(pattern, code)]
        assert hit, f"{pattern} matches no catalogue code"
        for code in hit:
            for text in catalogue[code]:
                assert ROUTINE.search(text) and not FAULT.search(text), (pattern, code, text)


def test_the_seed_covers_the_runouts_and_the_routine_refusals():
    for code in ("0700200000020001", "0701230000020002", "05004004", "0500C07F", "0500050000010007"):
        assert any(matches(pattern, code) for pattern in SEED_PATTERNS), code
    # A real fault stays a downtime.
    for code in ("0700200000020003", "0700200000020005", "0C00010000010011", "0300D50000020005"):
        assert not any(matches(pattern, code) for pattern in SEED_PATTERNS), code
