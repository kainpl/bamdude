"""The farm's own preset walker applies ``include`` templates as the slicer's loader does (G01·П1 §6).

A filament preset names templates in ``include``; OrcaSlicer's loader builds it as its
parent, then each template's keys in the listed order (a later one over an earlier),
then the preset's own keys (``PresetBundle.cpp`` 7849-7860). The slicer sidecar resolves
them so; a walker that only followed ``inherits`` handed «Assemble project» and the
filament authoring a different preset under the same name.
"""

from __future__ import annotations

import pytest

from backend.app.services import orca_profiles

TREE = {
    "fdm_filament_common": {"name": "fdm_filament_common", "x": ["1"], "min_temperature_when_ec": ["5"]},
    "tpl_a": {"name": "tpl_a", "instantiation": "false", "x": ["2", "2"], "y": ["4", "4"]},
    "tpl_b": {"name": "tpl_b", "instantiation": "false", "x": ["7", "7"]},
    "tpl_ec": {"name": "tpl_ec", "instantiation": "false", "min_temperature_when_ec": ["0"]},
    "Stock PLA": {
        "name": "Stock PLA",
        "inherits": "fdm_filament_common",
        "instantiation": "true",
        "include": ["tpl_a"],
        "z": ["9", "9"],
    },
}


@pytest.fixture
def tree(monkeypatch):
    asked: list[str] = []

    async def fake_fetch(name, profile_type, db):
        asked.append(name)
        found = TREE.get(name)
        return dict(found) if found is not None else None

    monkeypatch.setattr(orca_profiles, "fetch_and_cache_base_profile", fake_fetch)
    return asked


async def resolve(preset: dict, *, strict: bool = False) -> dict:
    return await orca_profiles.resolve_preset(preset, "filament", None, strict=strict)


async def test_own_key_beats_template_beats_parent(tree):
    flat = await resolve({"name": "own", "inherits": "fdm_filament_common", "include": ["tpl_a"], "y": ["3", "3"]})
    assert flat["x"] == ["2", "2"]
    assert flat["y"] == ["3", "3"]
    assert "include" not in flat


async def test_later_template_wins(tree):
    flat = await resolve({"name": "two", "inherits": "fdm_filament_common", "include": ["tpl_a", "tpl_b"]})
    assert flat["x"] == ["7", "7"]
    assert flat["y"] == ["4", "4"]


async def test_parent_level_template_applies_under_the_child(tree):
    flat = await resolve({"name": "My PLA", "inherits": "Stock PLA", "y": ["8", "8"]})
    assert flat["x"] == ["2", "2"]
    assert flat["y"] == ["8", "8"]
    assert flat["z"] == ["9", "9"]
    assert "include" not in flat


async def test_a_key_orcaslicer_does_not_know_is_not_applied(tree):
    flat = await resolve({"name": "ec", "inherits": "fdm_filament_common", "include": "tpl_ec"})
    assert flat["min_temperature_when_ec"] == ["5"]


async def test_missing_template_is_skipped(tree, caplog):
    flat = await resolve({"name": "gone", "inherits": "fdm_filament_common", "include": ["no_such", "tpl_b"]})
    assert flat["x"] == ["7", "7"]
    assert "no_such" in caplog.text


async def test_missing_template_refuses_a_strict_walk(tree):
    with pytest.raises(orca_profiles.MissingBaseProfile):
        await resolve({"name": "gone", "inherits": "fdm_filament_common", "include": ["no_such"]}, strict=True)


async def test_a_preset_without_include_is_resolved_as_before(tree):
    flat = await resolve({"name": "plain", "inherits": "fdm_filament_common", "x": ["3"]})
    assert flat == {"name": "plain", "inherits": "fdm_filament_common", "x": ["3"], "min_temperature_when_ec": ["5"]}
