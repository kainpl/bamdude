"""A filament slot added to a project with mixes, through the slicer's own renumbering (G01·Н §13, §14).

The new physical slots go in before the mixes, and the mixes move up: Bambu Studio's
``--old-to-new-filament-map`` (sidecar 6, ``noSlice``) renumbers the copy the slicer cuts, and the
farm reads every slot number from the ORIGINAL file and puts it through the same map
(``SlotMap``: a slot up to the file's physical ones stays, a later one moves up by the added count).

The fixtures in ``_fixtures/mixed_remap/`` are a project and the copy sidecar 6 made of it for one
added slot (old → new 1, 2, 4, 5); the script that made them is in the package's evidence
(``make_mixed_remap_fixtures.py``). The route tests run against a recording fake sidecar whose
remap does what the CLI does to the project's filament lists and leaves the plate maps alone.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from backend.app.schemas.slicer import MixEdit, PresetRef, SliceRequest
from backend.app.services.slicer_api import ResolvedProfile, SidecarVersion
from backend.app.utils.mixed_filaments import SlotMap
from backend.app.utils.threemf_tools import _painted_states
from backend.tests._fixtures.filament_padding_3826 import load_config, make_3mf
from backend.tests.integration.test_slice_nozzle_plan_route import CRASHED, RIGHT_SPOOL, Sidecar
from backend.tests.unit.services.test_slice_nozzle_plan_build import Manager
from backend.tests.unit.services.test_slice_nozzle_plan_flow import H2D_VALUES

FIXTURES = Path(__file__).resolve().parents[1] / "_fixtures" / "mixed_remap"
ORIGINAL = (FIXTURES / "original.3mf").read_bytes()
REMAPPED = (FIXTURES / "remapped.3mf").read_bytes()
#: The fixtures' project: slots 1, 2 physical, 3 and 4 mixes of them; one slot added.
ONE_ADDED = SlotMap(physical=2, added=1)
RED = "#FF0000"
P3C_PRINTER = {"name": "Bambu Lab P3C 0.4 nozzle", "printer_model": "Bambu Lab P3C", "from": "User"}
BBL_SLOT_KEYS = {
    "support_filament": "0",
    "support_interface_filament": "0",
    "wall_filament": "0",
    "sparse_infill_filament": "0",
    "solid_infill_filament": "0",
}
FIVE = tuple(BBL_SLOT_KEYS)


# --- reading a project ----------------------------------------------------------------------------


def _member(data: bytes, name: str) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return zf.read(name).decode("utf-8")


def _project(data: bytes) -> dict:
    return json.loads(_member(data, "Metadata/project_settings.config"))


def _plate_maps(data: bytes) -> list[str]:
    return re.findall(r'key="filament_maps" value="([^"]*)"', _member(data, "Metadata/model_settings.config"))


def _with_project(data: bytes, **changes) -> bytes:
    """``data`` with its project settings changed; ``None`` removes a key."""
    project = _project(data)
    for key, value in changes.items():
        if value is None:
            project.pop(key, None)
        else:
            project[key] = value
    return _with_member(data, "Metadata/project_settings.config", json.dumps(project, indent=4))


def _with_member(data: bytes, name: str, text: str) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            dst.writestr(info.filename, text if info.filename == name else src.read(info.filename))
    return out.getvalue()


def _geometry(data: bytes) -> dict[str, list]:
    """Every slot the project's geometry names, in the order the file writes them: objects, parts, height
    ranges, painted states per triangle, tool changes."""
    settings = _member(data, "Metadata/model_settings.config")
    objects, parts = [], []
    for block in re.finditer(r"<object id=\"\d+\">(.*?)</object>", settings, re.S):
        body = block.group(1)
        own = re.sub(r"<part .*?</part>", "", body, flags=re.S)
        objects.append(dict(re.findall(r'key="(extruder|wall_filament)" value="(\d+)"', own)))
        parts.extend(re.findall(r'<part .*?key="extruder" value="(\d+)".*?</part>', body, re.S))
    ranges = [
        dict(re.findall(r'<option opt_key="(extruder|\w+_filament)">(\d+)</option>', band))
        for band in re.findall(r"<range [^>]*>(.*?)</range>", _member(data, "Metadata/layer_config_ranges.xml"), re.S)
    ]
    paint = [
        sorted(_painted_states(code.encode()))
        for code in re.findall(r'paint_color="([^"]*)"', _member(data, "3D/Objects/object_1.model"))
    ]
    tools = re.findall(r'<layer [^>]*extruder="(\d+)"', _member(data, "Metadata/custom_gcode_per_layer.xml"))
    return {"objects": objects, "parts": parts, "ranges": ranges, "paint": paint, "tools": tools}


def _mapped(geometry: dict[str, list], slot_map: SlotMap, slots: int) -> dict[str, list]:
    """``geometry`` through the map; a reference past the project's ``slots`` is left out."""

    def new(value: str) -> str | None:
        number = int(value)
        return str(slot_map.new(number)) if 1 <= number <= slots else None

    def mapped_dict(entries: dict[str, str]) -> dict[str, str]:
        return {key: mapped for key, value in entries.items() if (mapped := new(value)) is not None}

    return {
        "objects": [mapped_dict(o) for o in geometry["objects"]],
        "parts": [new(p) for p in geometry["parts"]],
        "ranges": [mapped_dict(r) for r in geometry["ranges"]],
        "paint": [sorted(slot_map.new(s) for s in states) for states in geometry["paint"]],
        "tools": [m for t in geometry["tools"] if (m := new(t)) is not None],
    }


# --- what the CLI renumbers is what the map says ---------------------------------------------------


def test_cli_remap_equals_the_map_on_geometry():
    """Objects, parts, height ranges, painted states and tool changes: sidecar 6's copy names the slots
    the farm's map gives for the original. A reference past the project is the known divergence below."""
    original, remapped = _geometry(ORIGINAL), _geometry(REMAPPED)
    assert original["objects"] == [{"extruder": "3", "wall_filament": "4"}]
    assert original["parts"] == ["2", "4"] and original["paint"] == [[2], [3], [4], [3]]
    in_project = _mapped(original, ONE_ADDED, slots=4)
    assert remapped["objects"] == in_project["objects"]
    assert remapped["parts"] == in_project["parts"]
    assert remapped["paint"] == in_project["paint"]
    assert remapped["ranges"][0] == in_project["ranges"][0]
    assert remapped["tools"][:2] == in_project["tools"]


def test_out_of_project_reference_is_a_known_divergence():
    """A slot past the project (a damaged file): the CLI drops it from a height range and sends a tool
    change to slot 1, where the map moves it up like any slot past the physical ones."""
    original, remapped = _geometry(ORIGINAL), _geometry(REMAPPED)
    assert original["ranges"][1] == {"extruder": "9"} and original["tools"][2] == "9"
    assert remapped["ranges"][1] == {}
    assert remapped["tools"][2] == "1"
    assert ONE_ADDED.new(9) == 10


def test_the_copy_keeps_the_plate_maps_and_drops_the_global_slots():
    """What the farm must not read from the copy: the CLI leaves the plate maps as the file had them, and
    the copy's global slot keys are the process preset's, not the file's renumbered."""
    assert _plate_maps(REMAPPED) == _plate_maps(ORIGINAL) == ["1 1 1 1"]
    original, copy = _project(ORIGINAL), _project(REMAPPED)
    assert (original["support_filament"], original["wall_filament"]) == ("3", "4")
    assert {key: copy[key] for key in FIVE} == BBL_SLOT_KEYS


# --- the farm's own steps over the map -------------------------------------------------------------


def test_designer_values_shift_once():
    from backend.app.services.design_settings import DesignOverride, shift_design_overrides

    overrides = [
        DesignOverride("support_filament", "4", False),
        DesignOverride("wall_filament", 3, False),
        DesignOverride("sparse_infill_filament", "2", False),
        DesignOverride("wall_loops", "3", False),
    ]
    shifted = shift_design_overrides(overrides, ONE_ADDED)
    assert [o.value for o in shifted] == ["5", 4, "2", "3"]
    assert shift_design_overrides(overrides, None) == overrides


@pytest.mark.parametrize(
    ("maps", "expected"),
    [
        ("1 2", "1 2 1"),  # one entry per physical slot (M6)
        ("2 1 2 1", "2 1 1 2 1"),  # one per slot, the mixes' after the physical (M1)
    ],
)
def test_plate_maps_grow_by_the_map(maps, expected):
    from backend.app.services.slicer_3mf_convert import plate_manual_maps, renumbered_plate_maps

    settings = (
        '<config><plate><metadata key="plater_id" value="1"/><metadata key="filament_map_mode" value="Manual"/>'
        f'<metadata key="filament_maps" value="{maps}"/></plate></config>'
    )
    assert f'value="{expected}"' in renumbered_plate_maps(settings, ONE_ADDED)
    source = _with_member(make_3mf("h2d_dual"), "Metadata/model_settings.config", settings)
    assert plate_manual_maps(source, ONE_ADDED) == {1: [int(v) for v in expected.split()]}
    assert plate_manual_maps(source) == {1: [int(v) for v in maps.split()]}


# --- the slice route ----------------------------------------------------------------------------


def cli_remap(source: bytes, remap) -> bytes:
    """What the CLI's remap does to a project's filament lists (``FilamentRemapper.cpp``): each list
    rebuilt for the new slots, the colours and mix lists as sent, the colour types "2", a mix's gradient
    per part off, the filament map reset. Geometry and plate maps are left as they are."""
    project = _project(source)
    slots = len(remap.colours)
    new_of = {new: old for old, new in enumerate(remap.old_to_new, start=1)}

    def rebuilt(values: list) -> list:
        return [
            values[new_of[n] - 1] if n in new_of and new_of[n] <= len(values) else values[0]
            for n in range(1, slots + 1)
        ]

    for key in ("filament_settings_id", "filament_type", "filament_ids"):
        if isinstance(project.get(key), list):
            project[key] = rebuilt(project[key])
    project.update(
        filament_colour=list(remap.colours),
        filament_is_mixed=["1" if m else "0" for m in remap.is_mixed],
        filament_mixed_components=list(remap.components),
        filament_mixed_sublayer_ratios=list(remap.ratios),
        filament_mixed_gradient=["1" if g else "0" for g in remap.gradient],
        filament_mixed_gradient_range=list(remap.gradient_range),
        filament_mixed_gradient_curve=list(remap.gradient_curve),
        filament_mixed_gradient_per_part=["0"] * slots,
        filament_colour_type=["2"] * slots,
        filament_map=["1"] * slots,
    )
    return _with_member(source, "Metadata/project_settings.config", json.dumps(project))


class RemapSidecar(Sidecar):
    """A sidecar of version 6 that renumbers like the CLI; ``process`` is what the process preset resolves
    to (``None``: the sidecar cannot say), ``machine`` the printer profile's values."""

    def __init__(
        self, *, process=BBL_SLOT_KEYS, machine=None, health=(True, SidecarVersion(1, 6)), remap_result=None, **kwargs
    ):
        super().__init__(health=health, **kwargs)
        self.process, self.machine, self.remap_result = process, machine, remap_result
        self.remaps: list[dict] = []

    async def resolve_profile(self, profile_json, category):
        if category == "process":
            return ResolvedProfile(dict(self.process) if self.process is not None else None, "ok")
        if category == "machine":
            return ResolvedProfile(self.machine, "ok" if self.machine else "sidecar_outdated")
        return await super().resolve_profile(profile_json, category)

    async def remap_filaments(self, model_bytes, filename, *, printer_json, process_json, filament_jsons, remap):
        self.remaps.append(
            {"model_bytes": model_bytes, "process": process_json, "filaments": list(filament_jsons), "remap": remap}
        )
        return self.remap_result if self.remap_result is not None else cli_remap(model_bytes, remap)


@contextmanager
def _patched(sidecar, *, printer=P3C_PRINTER, manager=None, slicer="bambu_studio"):
    from backend.app.services import preset_resolver, printer_manager, slicer_api, slicer_routing

    async def resolve(_db, _user, ref, slot, **_kwargs) -> str:
        if slot == "printer":
            return json.dumps(printer)
        if slot == "filament":
            return json.dumps({"name": "Bambu PLA Basic", "filament_type": ["PLA"], "filament_id": "GFA00"})
        return json.dumps({"name": "0.20mm Standard", "inherits": "0.20mm Standard", "from": "system"})

    with (
        patch.object(preset_resolver, "resolve_preset_ref", new=AsyncMock(side_effect=resolve)),
        patch.object(
            slicer_routing,
            "resolve_slicer",
            new=AsyncMock(return_value=slicer_routing.SlicerTarget(slicer, base_url="http://x")),
        ),
        patch.object(slicer_api, "SlicerApiService", return_value=sidecar),
        patch.object(slicer_api, "get_stall_timeout_seconds", new=AsyncMock(return_value=60.0)),
        patch.object(printer_manager, "printer_manager", manager or Manager()),
    ):
        yield


def _request(count: int = 3, added: int = 1, **fields) -> SliceRequest:
    fields.setdefault("filament_colours", [RED] * count)
    return SliceRequest(
        printer_preset=PresetRef(source="local", id="1"),
        process_preset=PresetRef(source="local", id="2"),
        filament_presets=[PresetRef(source="local", id="3")] * count,
        export_3mf=True,
        plate=1,
        added_slots=added,
        **fields,
    )


async def _slice(db, request, sidecar, *, source=ORIGINAL, stop=None, **patched):
    from backend.app.api.routes.library import _run_slicer_with_fallback

    with _patched(sidecar, **patched):
        return await _run_slicer_with_fallback(
            db, model_bytes=source, model_filename="m.3mf", request=request, stop=stop
        )


def _process(call: dict) -> dict:
    return json.loads(call["process_profile_json"])


async def test_support_carry_on_mix_shifts_once(db_session):
    """The file prints its support with mix 3 and its interface with mix 4; with one slot added they are
    slots 4 and 5 – shifted once, by the farm, and sent as such to the slice that cuts the copy."""
    sidecar = RemapSidecar()
    await _slice(db_session, _request(), sidecar)
    [call] = sidecar.calls
    process = _process(call)
    assert (process["support_filament"], process["support_interface_filament"]) == ("4", "5")
    assert call["model_bytes"] != ORIGINAL and len(_project(call["model_bytes"])["filament_colour"]) == 5


async def test_designer_wall_and_support_on_mix_shift_once(db_session):
    """The designer's walls on mix 3 and support on mix 4; the support carry names the same key: each value
    is read from the file and shifted once, the designer's last."""
    source = _with_project(
        ORIGINAL,
        different_settings_to_system=["wall_filament;support_filament", "", "", "", "", ""],
        support_filament="4",
        wall_filament="3",
    )
    request = _request(design_overrides=["wall_filament", "support_filament"])
    sidecar = RemapSidecar()
    await _slice(db_session, request, sidecar, source=source)
    process = _process(sidecar.calls[0])
    assert (process["wall_filament"], process["support_filament"]) == ("4", "5")


async def test_five_global_slot_keys_written(db_session):
    """Every global slot key goes into the slice's process JSON: the copy's are dead (the CLI renumbered
    only the support pair, after laying the process JSON over them)."""
    sidecar = RemapSidecar()
    request = _request(process_overrides={"wall_filament": "4", "sparse_infill_filament": "3"})
    await _slice(db_session, request, sidecar)
    process = _process(sidecar.calls[0])
    assert {key: process.get(key) for key in FIVE} == {
        "support_filament": "4",
        "support_interface_filament": "5",
        "wall_filament": "4",  # typed in the slice's numbering: not shifted
        "sparse_infill_filament": "3",  # the added slot
        "solid_infill_filament": "0",
    }


async def test_five_global_slot_keys_without_a_resolved_preset(db_session):
    """A sidecar that cannot resolve the process preset: the file's own values, through the map."""
    source = _with_project(
        ORIGINAL, different_settings_to_system=["wall_filament;sparse_infill_filament", "", "", "", "", ""]
    )
    sidecar = RemapSidecar(process=None)
    await _slice(db_session, _request(), sidecar, source=source)
    process = _process(sidecar.calls[0])
    assert {key: process.get(key) for key in FIVE} == {
        "support_filament": "4",
        "support_interface_filament": "5",
        "wall_filament": "5",
        "sparse_infill_filament": "4",
        "solid_infill_filament": "0",
    }


async def test_the_remap_sends_the_slots_and_the_mixes_after_them(db_session):
    source = _with_project(
        ORIGINAL,
        filament_mixed_gradient=["0", "0", "0", "1"],
        filament_mixed_gradient_range=["", "", "", "0.9,0.1"],
        filament_mixed_gradient_per_part=["0", "0", "0", "1"],
    )
    sidecar = RemapSidecar()
    request = _request(filament_colours=["#00AEEF", "#EC008C", "#AABBCC"])
    await _slice(db_session, request, sidecar, source=source)
    [remap] = sidecar.remaps
    sent = remap["remap"]
    assert sent.old_to_new == (1, 2, 4, 5)
    assert sent.colours[:3] == ("#00AEEF", "#EC008C", "#AABBCC")
    assert sent.is_mixed == (False, False, False, True, True)
    assert sent.components == ("", "", "", "1,2", "1,2")
    assert sent.ratios[3:] == ("0.5000,0.5000", "0.7000,0.3000")
    assert sent.gradient == (False, False, False, False, True) and sent.gradient_range[4] == "0.9,0.1"
    assert len(remap["filaments"]) == 3
    copy = _project(sidecar.calls[0]["model_bytes"])
    # The two keys the remap resets come back as the file had them; the added slot takes the defaults.
    assert copy["filament_mixed_gradient_per_part"] == ["0", "0", "0", "0", "1"]
    assert copy["filament_colour_type"] == ["2", "2", "1", "2", "2"]
    assert _plate_maps(sidecar.calls[0]["model_bytes"]) == ["1 1 1 1 1"]


async def test_an_added_slot_takes_no_colour_of_the_file(db_session):
    """The file's slot 3 is a mix: an added slot without a colour of its own is white, never the mix's."""
    sidecar = RemapSidecar()
    await _slice(db_session, _request(filament_colours=[RED, RED]), sidecar)
    assert sidecar.remaps[0]["remap"].colours[2] == "#FFFFFF"
    assert json.loads(sidecar.calls[0]["filament_profile_jsons"][2])["filament_colour"] == ["#FFFFFF"]


async def test_unused_added_slot_is_kept(db_session):
    """R3-2: in a project with mixes an added slot nothing prints with stays – the map the dialog numbered
    by never changes under it."""
    sidecar = RemapSidecar()
    await _slice(db_session, _request(), sidecar)
    [call] = sidecar.calls
    assert len(call["filament_profile_jsons"]) == 3
    assert sidecar.remaps[0]["remap"].old_to_new == (1, 2, 4, 5)


async def test_two_mixes_edit_the_first_after_adding(db_session):
    """R3-1: the edit names the mix by its slot in the file (3); after adding it is slot 4, and the
    second mix (file 4, slot 5) keeps its shares."""
    sidecar = RemapSidecar()
    await _slice(db_session, _request(mix_edits=[MixEdit(slot=3, ratios=[60, 40])]), sidecar)
    sent = sidecar.remaps[0]["remap"]
    assert sent.ratios[3:] == ("0.6000,0.4000", "0.7000,0.3000")


async def test_the_mix_preview_names_the_mixes_by_the_file(db_session):
    sidecar = RemapSidecar()
    facts = await _slice(db_session, _request(), sidecar, stop="mixes")
    [plate] = facts.plates
    assert [mix.slot for mix, _broken in plate.mixes] == [3, 4]
    assert sidecar.remaps == [] and sidecar.calls == []


async def test_manual_h2d_plate_through_the_map(db_session, printer_factory):
    """An H2D project (1, 2 physical, 3 a mix) whose plate map is Manual for every slot: the plan pins the
    file's two slots by it, the added interface slot goes where its spool sits, and the copy's plate map
    gains the added slot's entry after the physical ones."""
    project = load_config("h2d_dual")
    project.update(
        filament_settings_id=[*project["filament_settings_id"], project["filament_settings_id"][0]],
        filament_type=[*project["filament_type"], project["filament_type"][0]],
        filament_colour=["#00AE42", "#FF0000", "#7F57BD"],  # the capture lists one colour for its two slots
        filament_is_mixed=["0", "0", "1"],
        filament_mixed_components=["", "", "1,2"],
        filament_mixed_sublayer_ratios=["", "", "0.5000,0.5000"],
        filament_mixed_gradient=["0", "0", "0"],
        filament_mixed_gradient_range=["", "", ""],
        filament_mixed_gradient_curve=["", "", ""],
        filament_mixed_gradient_per_part=["0", "0", "0"],
    )
    settings = make_3mf("h2d_dual")
    model_settings = (
        _member(settings, "Metadata/model_settings.config")
        .replace('key="filament_map_mode" value="Auto For Flush"', 'key="filament_map_mode" value="Manual"')
        .replace('key="filament_maps" value="1 2"', 'key="filament_maps" value="2 1 1"')
        .replace('<metadata key="extruder" value="1"/>', '<metadata key="extruder" value="3"/>', 1)
    )
    source = make_3mf(
        "h2d_dual",
        extra={
            "Metadata/project_settings.config": json.dumps(project).encode(),
            "Metadata/model_settings.config": model_settings.encode(),
        },
    )
    h2d = await printer_factory(name="h2d", model="H2D")
    manager = Manager()
    manager.add(h2d.id, sources=[RIGHT_SPOOL])
    sidecar = RemapSidecar(machine=H2D_VALUES)
    printer = {"name": "Bambu Lab H2D 0.4 nozzle", "printer_model": "Bambu Lab H2D", "from": "User"}
    request = _request(process_overrides={"support_interface_filament": "3", "enable_support": "1"})
    await _slice(db_session, request, sidecar, source=source, printer=printer, manager=manager)
    [call] = sidecar.calls
    assert call["filament_map"] == [2, 1, 2]
    assert sidecar.remaps[0]["remap"].old_to_new == (1, 2, 4)
    assert _plate_maps(call["model_bytes"]) == ["2 1 1 1"]


async def test_short_filament_colour_refused(db_session):
    """The CLI counts a project's slots by its colours: a project whose colour list is short of its slots
    would be renumbered wrong, so it is refused with the reason."""
    source = _with_project(ORIGINAL, filament_colour=["#00AEEF", "#EC008C", "#7F57BD"])
    sidecar = RemapSidecar()
    with pytest.raises(HTTPException) as refused:
        await _slice(db_session, _request(), sidecar, source=source)
    assert refused.value.status_code == 422
    assert (refused.value.code, refused.value.facts["reason"]) == ("mixed_filament_remap_unavailable", "colour_count")
    assert sidecar.remaps == [] and sidecar.calls == []


async def test_orca_refused(db_session):
    sidecar = RemapSidecar()
    with pytest.raises(HTTPException) as refused:
        await _slice(db_session, _request(), sidecar, slicer="orcaslicer")
    assert refused.value.code == "mixed_filament_remap_unavailable" and refused.value.facts["reason"] == "orca"
    assert sidecar.remaps == [] and sidecar.calls == []


async def test_old_sidecar_refused(db_session):
    """A sidecar that says it is older than the renumbering is refused before anything is sent; one that
    does not say, and slices instead of renumbering, is caught by the slot count of what came back."""
    sidecar = RemapSidecar(health=(True, SidecarVersion(1, 5)))
    with pytest.raises(HTTPException) as refused:
        await _slice(db_session, _request(), sidecar)
    assert refused.value.facts["reason"] == "sidecar_outdated"
    assert sidecar.remaps == [] and sidecar.calls == []

    sidecar = RemapSidecar(health=(False, None), remap_result=ORIGINAL)
    with pytest.raises(HTTPException) as refused:
        await _slice(db_session, _request(), sidecar)
    assert refused.value.facts["reason"] == "remap_result"
    assert sidecar.calls == []


async def test_no_crash_fallback_after_remap(db_session):
    """After a renumbering the file's own settings are no fallback: its wall and infill keys would name
    the added slot in the copy. The failure is reported."""
    sidecar = RemapSidecar(failures=[CRASHED])
    with pytest.raises(HTTPException) as failed:
        await _slice(db_session, _request(), sidecar)
    assert failed.value.status_code == 502
    assert sidecar.embedded == []


async def test_a_request_short_of_its_added_slots_is_refused(db_session):
    sidecar = RemapSidecar()
    with pytest.raises(HTTPException) as refused:
        await _slice(db_session, _request(count=2, added=1), sidecar)
    assert refused.value.status_code == 422
    assert sidecar.remaps == [] and sidecar.calls == []
