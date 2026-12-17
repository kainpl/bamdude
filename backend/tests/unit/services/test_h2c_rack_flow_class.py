"""An H2C rack slot's flow class is read from its nozzle code, every class BambuStudio knows (G01·П1 §14).

The slot check compared only "High Flow or not" by ``startswith("HH")``: an E3D High
Flow or TPU nozzle (``HB01``, ``HU01``) counted as Standard, and a plain High Flow
``HE01`` as Standard too. The class is now the code's (``_parse_nozzle_type``) against
the slice's volume type; a code that gives no class is not compared.
"""

from __future__ import annotations

import pytest

from backend.app.services.bambu_mqtt import _rack_slot_is_eligible


@pytest.mark.parametrize(
    "code,volume,ok",
    [
        ("HE01", "High Flow", True),
        ("HB01", "E3D High Flow", True),
        ("HU01", "TPU High Flow", True),
        ("HT01", "TPU285", True),
        ("HS00", "High Flow", False),
        ("HH01", "Standard", False),
        ("HB01", "High Flow", False),
        ("N/A", "High Flow", True),
        ("HS", "High Flow", True),
        ("HQ01", "High Flow", True),
        ("CS01", "High Flow", True),
    ],
)
def test_h2c_rack_slot_class_follows_the_nozzle_code(code, volume, ok):
    assert _rack_slot_is_eligible({"diameter": "0.4", "type": code}, "0.4", volume) is ok


@pytest.mark.parametrize("volume", ["", "Hybrid"])
def test_no_single_class_asked_compares_nothing(volume):
    assert _rack_slot_is_eligible({"diameter": "0.4", "type": "HH01"}, "0.4", volume) is True


def test_diameter_still_decides():
    assert _rack_slot_is_eligible({"diameter": "0.6", "type": "HH01"}, "0.4", "High Flow") is False
