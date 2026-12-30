"""The assembly dialog's batch fields offer what the server takes, and Studio's refusals are its own enums.

`AssemblyProcessOverrides` is the server's word on the portable choices and bounds;
`frontend/src/components/library/assembleForm.ts` mirrors them (`BATCH_CHOICES`,
`BATCH_NUMERIC_BOUNDS`) so the dialog offers nothing the server refuses as invalid.
For a Bambu Studio assembly the server refuses the portable choices Studio has no
way to slice (`_STUDIO_UNSUPPORTED`); that table is read here against Studio's own
enums, as the panel extracts them from its sources at the sidecar's release, so a
regeneration that changes what Studio offers fails until the table follows.
"""

import json
import re
import types
import typing
from pathlib import Path

import annotated_types

from backend.app.schemas.assembly_process import AssemblyProcessOverrides
from backend.app.services.assembly.settings import _STUDIO_FULL_INFILL, _STUDIO_UNSUPPORTED

ROOT = Path(__file__).resolve().parents[3]
FORM = (ROOT / "frontend/src/components/library/assembleForm.ts").read_text(encoding="utf-8")
DATA = ROOT / "frontend/src/data/slicer"
# Studio's own value under its portable name (assembleForm's BATCH_PORTABLE, settings.py's write-back).
STUDIO_PORTABLE = {"zig-zag": "rectilinear"}
PATTERN_FIELDS = {"sparse_infill_pattern", "top_surface_pattern", "bottom_surface_pattern"}


def _object_literal(name: str) -> str:
    start = FORM.index(f"export const {name}")
    body = FORM[FORM.index("= {", start) + 3 :]
    depth = 1
    for i, char in enumerate(body):
        depth += {"{": 1, "}": -1}.get(char, 0)
        if depth == 0:
            return body[:i]
    raise AssertionError(f"{name} is not closed")


def _entries(name: str) -> dict[str, str]:
    return {m.group(1): m.group(2) for m in re.finditer(r"(\w+):\s*\[([^\]]*)\]", _object_literal(name))}


def _literal_choices() -> dict[str, tuple[str, ...]]:
    out = {}
    for name, field in AssemblyProcessOverrides.model_fields.items():
        for arg in typing.get_args(field.annotation):
            if typing.get_origin(arg) is typing.Literal:
                out[name] = typing.get_args(arg)
    return out


def _numeric_bounds() -> dict[str, tuple[float, float, bool]]:
    out = {}
    for name, field in AssemblyProcessOverrides.model_fields.items():
        kinds = {a for a in typing.get_args(field.annotation) if a is not types.NoneType}
        if kinds & {int, float}:
            ge = next(m.ge for m in field.metadata if isinstance(m, annotated_types.Ge))
            le = next(m.le for m in field.metadata if isinstance(m, annotated_types.Le))
            out[name] = (ge, le, int in kinds)
    return out


def _schema(slicer: str) -> dict:
    return json.loads((DATA / slicer / "process-schema.json").read_text(encoding="utf-8"))


def test_the_dialog_offers_the_servers_choices():
    mirror = {key: tuple(re.findall(r"'([^']*)'", text)) for key, text in _entries("BATCH_CHOICES").items()}
    assert mirror == _literal_choices()


def test_the_dialog_bounds_are_the_servers():
    mirror = {}
    for key, text in _entries("BATCH_NUMERIC_BOUNDS").items():
        parts = [p.strip() for p in text.split(",") if p.strip()]
        mirror[key] = (float(parts[0]), float(parts[1]), parts[2:] == ["true"])
    assert mirror == {key: (float(ge), float(le), integer) for key, (ge, le, integer) in _numeric_bounds().items()}


def test_studio_refuses_exactly_the_choices_its_own_enums_lack():
    studio = _schema("bambu_studio")
    lacking = {}
    for key, choices in _literal_choices().items():
        option = studio[key]
        offered = {
            (STUDIO_PORTABLE.get(value, value) if key in PATTERN_FIELDS else value)
            for value, label in zip(option["enum_values"], option["enum_labels"], strict=True)
            # A choice Studio labels "Painted" needs painting on a model; an assembly has none.
            if label != "Painted"
        }
        missing = set(choices) - offered
        if missing:
            lacking[key] = missing
    assert lacking == {key: set(values) for key, values in _STUDIO_UNSUPPORTED.items()}


def test_full_infill_is_studios_own_rule():
    """`compose_project_settings` writes the pattern Studio's own tab turns to at 100 %, for those it refuses."""

    def checks(slicer: str) -> list[dict]:
        rules = json.loads((DATA / slicer / "process-toggle-rules.json").read_text(encoding="utf-8"))
        return [check for check in rules["validate"] if check["kind"] == "full_density_pattern"]

    (check,) = checks("bambu_studio")
    assert (check["density"], check["pattern"]) == ("sparse_infill_density", "sparse_infill_pattern")
    assert (check["at"], check["fix"]) == (100, "zig-zag")
    assert set(_schema("bambu_studio")[check["patterns_of"]]["enum_values"]) == _STUDIO_FULL_INFILL
    assert checks("orcaslicer") == []


def test_orcaslicer_has_every_portable_choice():
    orca = _schema("orcaslicer")
    for key, choices in _literal_choices().items():
        assert set(choices) <= set(orca[key]["enum_values"]), key
