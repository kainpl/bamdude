"""The filament type a preset's name states (upstream #4006): PETG-CF is not PETG.

A type read from a name is a fallback, for a preset whose own settings name none. It used a short list of
base materials and a word boundary, and a hyphen is one: "Eryone PETG-CF Matte" was filed as PETG.
"""

import json
from pathlib import Path

import pytest

from backend.app.utils.filament_name_type import filament_type_in_name

LISTS = Path(__file__).resolve().parents[2] / "app" / "data" / "slicer_filament_types.json"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Eryone PETG-CF Matte @Bambu Lab H2D", "PETG-CF"),
        ("eSUN PLA-CF", "PLA-CF"),
        ("Polymaker PA6-CF @BBL X1C", "PA6-CF"),
        ("Bambu ASA-CF @BBL H2D", "ASA-CF"),
        ("Bambu PAHT-CF", "PAHT-CF"),
        # No slicer lists it, and it is still another material than its base.
        ("Sunlu PLA-GF", "PLA-GF"),
        # Two adjacent words are the type a hyphen would make.
        ("Bambu PLA Aero", "PLA-AERO"),
        ("Overture PETG CF Black", "PETG-CF"),
        ("Bambu TPU for AMS", "TPU"),
        # A word that is no type stays out of it.
        ("eSUN PLA-Matte", "PLA"),
        ("eSUN PLA+ @BBL X1C", "PLA"),
        ("Overture PLA Matte", "PLA"),
        ("Taulman Nylon 230", "PA"),
        # The type is what the support is FOR.
        ("PLA Support for PETG-CF Basic", "PETG-CF"),
        ("PLA Support for PETG PETG Basic @Bambu Lab H2D 0.4 nozzle", "PETG"),
        # What follows the @ is a printer.
        ("My filament @PLA-CF bench", None),
        ("Fiberlogy PA12+CF15", None),
        ("# 0.20mm Standard @BBL X1C", None),
        ("", None),
    ],
)
def test_the_type_a_name_states(name, expected):
    assert filament_type_in_name(name) == expected


def test_every_compound_type_a_slicer_lists_is_read_whole():
    lists = json.loads(LISTS.read_text(encoding="utf-8"))
    compounds = {
        value for slicer in ("bambu_studio", "orcaslicer") for value in lists[slicer]["values"] if "-" in value
    }
    assert compounds
    assert {value: filament_type_in_name(f"Brand {value} Black") for value in compounds} == {v: v for v in compounds}
