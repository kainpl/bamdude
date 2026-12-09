"""A spare part is its group, manufacturer and normalised values, decided in one function.

``services/spare_parts_catalog.identity_key`` is the only place two spellings of one part are
told apart or found the same: trimmed, inner spaces collapsed, Unicode case folded; on a
numeric characteristic the decimal comma is a point and the number is read as a number
(``0.40`` is ``0.4``). A text characteristic keeps its comma. The values are ordered by the
characteristic's id, so reordering the characteristics on the page never moves an identity.
"""

from __future__ import annotations

import ast
from pathlib import Path

from backend.app.services.spare_parts_catalog import identity_key, normalise_value

DIAMETER, KIND, MATERIAL = 11, 12, 13
NUMERIC = {DIAMETER}


def test_a_decimal_comma_is_a_point_on_a_numeric_characteristic_only():
    assert identity_key("Bambu Lab", {DIAMETER: "0,4 "}, NUMERIC) == identity_key(
        "Bambu Lab", {DIAMETER: "0.4"}, NUMERIC
    )
    assert identity_key("Bambu Lab", {KIND: "0,4"}, NUMERIC) != identity_key("Bambu Lab", {KIND: "0.4"}, NUMERIC)


def test_a_number_is_read_as_a_number():
    assert normalise_value("0.40", numeric=True) == normalise_value("0.4", numeric=True) == "0.4"
    assert normalise_value(" 1,0 ", numeric=True) == "1"
    assert normalise_value("10", numeric=True) == "10"
    assert normalise_value(".4", numeric=True) == "0.4"
    # Not a number: folded as text, the comma still a point.
    assert normalise_value("0,4 mm", numeric=True) == "0.4 mm"


def test_case_is_folded_unicode_aware():
    assert identity_key("", {MATERIAL: "ОРИГІНАЛ"}, NUMERIC) == identity_key("", {MATERIAL: "оригінал"}, NUMERIC)
    assert normalise_value("Straße", numeric=False) == normalise_value("STRASSE", numeric=False)


def test_spaces_are_collapsed_in_the_manufacturer_and_the_values():
    assert identity_key("Bambu  Lab", {KIND: " hardened   steel"}, NUMERIC) == identity_key(
        "bambu lab", {KIND: "Hardened steel"}, NUMERIC
    )


def test_the_order_of_the_characteristics_is_their_id_not_their_position():
    values = {DIAMETER: "0.4", KIND: "hardened", MATERIAL: "steel"}
    reordered = {MATERIAL: "steel", DIAMETER: "0.4", KIND: "hardened"}

    assert identity_key("BL", values, NUMERIC) == identity_key("BL", reordered, NUMERIC)


def test_a_missing_value_is_an_empty_one():
    assert identity_key("BL", {DIAMETER: "0.4", KIND: ""}, NUMERIC) == identity_key("BL", {DIAMETER: "0.4"}, NUMERIC)
    assert identity_key("BL", {DIAMETER: "0.4"}, NUMERIC) != identity_key("BL", {KIND: "0.4"}, NUMERIC)


def test_the_manufacturer_is_part_of_the_identity():
    assert identity_key("BL", {DIAMETER: "0.4"}, NUMERIC) != identity_key("Other", {DIAMETER: "0.4"}, NUMERIC)


def test_only_the_catalog_service_computes_an_identity():
    """``identity_key`` is assigned only in ``services/spare_parts_catalog.py``."""
    root = Path(__file__).resolve().parents[2] / "app"
    offenders = []
    for path in root.rglob("*.py"):
        if path.name == "spare_parts_catalog.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "identity_key" and isinstance(node.ctx, ast.Store):
                offenders.append(f"{path.relative_to(root)}:{node.lineno}")
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "SparePartItem":
                offenders.append(f"{path.relative_to(root)}:{node.lineno}")
    assert not offenders, offenders
