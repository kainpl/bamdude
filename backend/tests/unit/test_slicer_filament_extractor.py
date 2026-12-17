"""The slicers' Filament tab as `scripts/extract_slicer_filament_schema.py` reads it (N03, #3878).

The committed data is what the Slice dialog's Filament tab renders: every option it shows is in its schema, the
options the server never takes are marked read-only, the override page offers the third state («not overridden»),
and a rerun on the slicer's release gives the same files. The rerun needs the slicer's checkout beside this one
(``references/BambuStudio``, ``references/OrcaSlicer``, as the maintainer's machine has them) and is skipped without.
"""

from __future__ import annotations

import io
import json
import subprocess
import tarfile
from pathlib import Path

import pytest

from backend.app.services.filament_overrides import NULLABLE_KEYS, READ_ONLY_KEYS
from scripts.extract_slicer_filament_schema import _first_arguments, extract, simplify

ROOT = Path(__file__).resolve().parents[3]
DATA = ROOT / "frontend" / "src" / "data" / "slicer"
SLICERS = {
    # data folder: (checkout under references/, release tag the sidecar runs)
    "bambu_studio": ("BambuStudio", "v02.09.02.65"),
    "orcaslicer": ("OrcaSlicer", "v2.5.4"),
}
SOURCES = ("src/libslic3r", "src/slic3r/GUI/Tab.cpp")


def _load(slicer: str, name: str):
    return json.loads((DATA / slicer / f"filament-{name}.json").read_text(encoding="utf-8"))


def _tree_keys(tree: list[dict]) -> set[str]:
    keys = set()
    for page in tree:
        for group in page["groups"]:
            keys.update(group["options"])
            for line in group.get("lines", []):
                keys.update(line["options"])
    return keys


@pytest.mark.parametrize("slicer", sorted(SLICERS))
def test_every_option_the_tab_shows_is_in_its_schema(slicer):
    schema, tree = _load(slicer, "schema"), _load(slicer, "ui-tree")
    shown = _tree_keys(tree)
    assert shown, "the tab shows no option"
    assert shown <= set(schema)
    for page in tree:
        for group in page["groups"]:
            for line in group.get("lines", []):
                assert set(line["options"]) <= set(group["options"]), (group["group"], line["label"])
                assert set(line.get("labels", {})) <= set(line["options"])
                assert set(line.get("sidetexts", {})) <= set(line["options"])


@pytest.mark.parametrize("slicer", sorted(SLICERS))
def test_options_the_server_never_takes_are_read_only(slicer):
    schema = _load(slicer, "schema")
    for key in ("filament_type", "filament_vendor", "impact_strength_z"):
        if key in schema or key in ("filament_type", "filament_vendor"):
            assert schema[key].get("read_only") is True, key
    marked = {key for key, option in schema.items() if option.get("read_only")}
    assert marked <= READ_ONLY_KEYS


def test_studio_greys_out_impact_strength():
    """Bambu Studio's tab greys out `impact_strength_z` with the type and the vendor; the server never takes it."""
    assert _load("bambu_studio", "schema")["impact_strength_z"]["read_only"] is True


@pytest.mark.parametrize("slicer", sorted(SLICERS))
def test_the_override_page_offers_the_third_state(slicer):
    schema, tree = _load(slicer, "schema"), _load(slicer, "ui-tree")
    (page,) = [page for page in tree if page["page"] == "Setting Overrides"]
    (retraction,) = [group for group in page["groups"] if group["group"] == "Retraction"]
    assert "filament_retraction_length" in retraction["options"]
    for key in retraction["options"]:
        assert schema[key].get("nullable") is True, key
    nullable = {key for key, option in schema.items() if option.get("nullable")}
    assert nullable <= NULLABLE_KEYS
    assert not any(option.get("nullable") for key, option in schema.items() if key in _tree_keys(tree) - nullable)


@pytest.mark.parametrize("slicer", sorted(SLICERS))
def test_the_tab_has_no_dependencies_page_and_no_gcode(slicer):
    shown = _tree_keys(_load(slicer, "ui-tree"))
    assert not {key for key in shown if key.startswith("compatible_")}
    assert not shown & {"filament_start_gcode", "filament_end_gcode", "filament_notes"}


@pytest.mark.parametrize("slicer", sorted(SLICERS))
def test_rules_name_known_fields_facts_and_groups(slicer):
    schema, tree, rules = _load(slicer, "schema"), _load(slicer, "ui-tree"), _load(slicer, "toggle-rules")
    for rule in rules["rules"]:
        assert set(rule["fields"]) <= set(schema), rule
        assert rule["enable_if"] not in ("(true)", "true"), rule
    groups = {group["group"] for page in tree for group in page["groups"]}
    assert set(rules["titles"]) <= groups
    for name, fact in rules["facts"].items():
        assert fact["source"] in ("printer", "project")
        assert name.split(".")[:2] == [fact["source"], fact["key"]]
        assert f'"{name}"' in json.dumps(rules), name
    assert "is_BBL_printer" not in json.dumps(rules["rules"])  # held: BamDude slices for Bambu Lab printers


def test_studio_reads_the_printer_and_project_facts_the_tab_asks():
    facts = set(_load("bambu_studio", "toggle-rules")["facts"])
    assert {
        "printer.nozzle_diameter.size",
        "printer.support_air_filtration",
        "printer.support_chamber_temp_control",
        "printer.handle_hotend_as_extruder",
        "printer.auxiliary_fan",
        "printer.enable_pre_heating",
        "printer.support_fast_purge_mode",
        "project.prime_volume_mode",
    } <= facts


def test_studio_names_the_auxiliary_fans_by_their_side():
    titles = _load("bambu_studio", "toggle-rules")["titles"]
    standard = [entry["title"] for entry in titles["Auxiliary part cooling fan"]]
    assert standard[-1] == "Auxiliary part cooling fan"
    assert {"Auxiliary part cooling fan (left)", "Auxiliary part cooling fan (right)"} <= set(standard)


@pytest.mark.parametrize("slicer", sorted(SLICERS))
def test_every_text_the_tab_shows_has_ukrainian(slicer):
    tree, schema = _load(slicer, "ui-tree"), _load(slicer, "schema")
    uk = _load(slicer, "uk")
    texts = set()
    for page in tree:
        texts.add(page["page"])
        for group in page["groups"]:
            texts.add(group["group"])
            for key in group["options"]:
                texts.update(schema[key].get(field) for field in ("label", "tooltip", "sidetext"))
            for line in group.get("lines", []):
                texts.update([line["label"], line.get("tooltip"), *line.get("labels", {}).values()])
                texts.update(line.get("sidetexts", {}).values())
    for entries in _load(slicer, "toggle-rules")["titles"].values():
        texts.update(entry["title"] for entry in entries)
    missing = sorted(text for text in texts if text and text.strip() and text not in uk)
    assert not missing


def test_simplify_folds_known_parts():
    assert simplify("((true) && (cooling)) || (!(true) && (true))") == "cooling"
    assert simplify("(false) && x || y") == "y"
    assert simplify("!(true) || a && !(false)") == "a"
    assert simplify('a == "nil" || b > 0') == '(a == "nil") || (b > 0)'


def test_an_index_argument_is_no_part_of_a_rule():
    rule = 'config->opt_bool("pa", variant_index) && config->option<ConfigOptionInt>("printer.x")->value == 2'
    assert (
        _first_arguments(rule) == 'config->opt_bool("pa") && config->option<ConfigOptionInt>("printer.x")->value == 2'
    )


def _references(checkout: str) -> Path | None:
    for parent in ROOT.parents:
        candidate = parent / "references" / checkout
        if (candidate / ".git").exists():
            return candidate
    return None


@pytest.mark.parametrize("slicer", sorted(SLICERS))
def test_a_rerun_on_the_release_gives_the_committed_files(slicer, tmp_path):
    checkout, tag = SLICERS[slicer]
    clone = _references(checkout)
    if clone is None:
        pytest.skip(f"no references/{checkout} checkout beside this one")
    archive = subprocess.run(
        ["git", "-C", str(clone), "-c", "core.autocrlf=false", "-c", "core.eol=lf", "archive", tag, *SOURCES],
        capture_output=True,
        check=False,
    )
    if archive.returncode:
        pytest.skip(f"references/{checkout} has no {tag}")
    with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
        tar.extractall(tmp_path, filter="data")
    schema, tree, rules, _notes = extract(tmp_path)
    assert schema == _load(slicer, "schema")
    assert tree == _load(slicer, "ui-tree")
    assert rules == _load(slicer, "toggle-rules")
