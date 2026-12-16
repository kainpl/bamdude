"""Tests for slicer_3mf_convert helpers (cross-printer / multi-plate re-slice)."""

from __future__ import annotations

import json
import zipfile
from io import BytesIO

from backend.app.services.slicer_3mf_convert import (
    count_plates_in_3mf,
    extract_source_printer_model,
    merge_plate_3mfs,
    plate_used_slots,
    substitute_unused_plate_filaments,
)


def _zip(entries: dict[str, bytes]) -> bytes:
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


# ── count_plates_in_3mf ─────────────────────────────────────────────────────


def test_count_plates_counts_plater_ids():
    model_settings = (
        b'<config><plate><metadata key="plater_id" value="1"/></plate>'
        b'<plate><metadata key="plater_id" value="2"/></plate></config>'
    )
    z = _zip({"Metadata/model_settings.config": model_settings})
    assert count_plates_in_3mf(z) == 2


def test_count_plates_no_metadata_returns_zero():
    assert count_plates_in_3mf(_zip({"3D/3dmodel.model": b"<model/>"})) == 0
    assert count_plates_in_3mf(b"not a zip") == 0


# ── extract_source_printer_model ────────────────────────────────────────────


def test_extract_source_printer_model_canonicalises():
    z = _zip({"Metadata/project_settings.config": b'{"printer_model": "Bambu Lab X1 Carbon"}'})
    assert extract_source_printer_model(z) == "X1C"


def test_extract_source_printer_model_missing():
    assert extract_source_printer_model(_zip({"Metadata/project_settings.config": b"{}"})) is None
    assert extract_source_printer_model(b"not a zip") is None


# ── substitute_unused_plate_filaments ───────────────────────────────────────


def test_substitute_noop_when_plate_none_or_short():
    assert substitute_unused_plate_filaments(b"", None, ["a", "b"]) == ["a", "b"]
    assert substitute_unused_plate_filaments(b"", 0, ["only"]) == ["only"]


def test_substitute_noop_when_no_plate_extruder_metadata():
    # A 3MF with no model_settings → extract returns empty set → fail-open.
    z = _zip({"3D/3dmodel.model": b"<model/>"})
    assert substitute_unused_plate_filaments(z, 0, ["pla", "abs", "petg"]) == ["pla", "abs", "petg"]


def test_substitute_replaces_unused_slots_with_slot1():
    # Plate 1 uses only extruder 1; slots 2 and 3 are unused → become slot 1's.
    model_settings = (
        b"<config>"
        b'<object id="1"><metadata key="extruder" value="1"/></object>'
        b'<plate><metadata key="plater_id" value="1"/>'
        b'<model_instance><metadata key="object_id" value="1"/></model_instance></plate>'
        b"</config>"
    )
    z = _zip({"Metadata/model_settings.config": model_settings})
    out = substitute_unused_plate_filaments(z, 1, ["pla", "abs", "petg"])
    assert out == ["pla", "pla", "pla"]
    # Plate 0 is slice-all: every slot of every plate is used, nothing is rewritten.
    assert substitute_unused_plate_filaments(z, 0, ["pla", "abs", "petg"]) == ["pla", "abs", "petg"]


def test_substitute_support_material_slot_preserved():
    # #1881 regression: object geometry references only slot 1 (PLA), but
    # slot 2 (PVA) is configured as the support material in
    # project_settings.config. Without the support-slot union, slot 2's
    # user-picked PVA profile would be overwritten with slot 1's PLA and
    # the print would come out single-material with PLA supports.
    model_settings = (
        b"<config>"
        b'<object id="1"><metadata key="extruder" value="1"/></object>'
        b'<plate><metadata key="plater_id" value="1"/>'
        b'<model_instance><metadata key="object_id" value="1"/></model_instance></plate>'
        b"</config>"
    )
    project_settings = json.dumps(
        {
            "enable_support": "1",
            "support_filament": "2",
            "support_interface_filament": "2",
            "filament_type": ["PLA", "PVA"],
        }
    ).encode()
    z = _zip(
        {
            "Metadata/model_settings.config": model_settings,
            "Metadata/project_settings.config": project_settings,
        }
    )
    out = substitute_unused_plate_filaments(z, 1, ["pla.json", "pva_support.json"])
    assert out == ["pla.json", "pva_support.json"]


def test_substitute_support_disabled_still_substitutes_unused():
    # When supports are off, slot 2 is genuinely unused — the slicer's
    # loaded-filament compatibility check still reads its profile.
    model_settings = (
        b"<config>"
        b'<object id="1"><metadata key="extruder" value="1"/></object>'
        b'<plate><metadata key="plater_id" value="1"/>'
        b'<model_instance><metadata key="object_id" value="1"/></model_instance></plate>'
        b"</config>"
    )
    project_settings = json.dumps(
        {
            "enable_support": "0",
            "support_filament": "2",
        }
    ).encode()
    z = _zip(
        {
            "Metadata/model_settings.config": model_settings,
            "Metadata/project_settings.config": project_settings,
        }
    )
    out = substitute_unused_plate_filaments(z, 1, ["pla.json", "abs_never_used.json"])
    assert out == ["pla.json", "pla.json"]


# ── merge_plate_3mfs ────────────────────────────────────────────────────────


def test_merge_single_plate_passthrough():
    blob = _zip({"Metadata/plate_1.gcode": b"G1"})
    assert merge_plate_3mfs([(1, blob)]) == blob


def test_merge_empty_raises():
    import pytest

    with pytest.raises(ValueError):
        merge_plate_3mfs([])


def test_merge_overlays_per_plate_artifacts():
    base = _zip(
        {
            "Metadata/slice_info.config": b"<config><plate>P1</plate></config>",
            "Metadata/plate_1.gcode": b"G1",
            "3D/3dmodel.model": b"<model/>",
        }
    )
    second = _zip(
        {
            "Metadata/slice_info.config": b"<config><plate>P2</plate></config>",
            "Metadata/plate_2.gcode": b"G2",
        }
    )
    merged = merge_plate_3mfs([(1, base), (2, second)])
    with zipfile.ZipFile(BytesIO(merged), "r") as zf:
        names = set(zf.namelist())
        assert "Metadata/plate_1.gcode" in names
        assert "Metadata/plate_2.gcode" in names  # overlaid from the second plate
        info = zf.read("Metadata/slice_info.config").decode()
        assert "P1" in info and "P2" in info  # both blocks reassembled


# ── the slots the slice settings print with (upstream #3736) ───────────────


_PLATE_1_SLOT_1 = (
    b"<config>"
    b'<object id="1"><metadata key="extruder" value="1"/></object>'
    b'<plate><metadata key="plater_id" value="1"/>'
    b'<model_instance><metadata key="object_id" value="1"/></model_instance></plate>'
    b"</config>"
)


def _source(project_settings: dict | None = None, geometry: bool = True) -> bytes:
    entries: dict[str, bytes] = {}
    if geometry:
        entries["Metadata/model_settings.config"] = _PLATE_1_SLOT_1
    if project_settings is not None:
        entries["Metadata/project_settings.config"] = json.dumps(project_settings).encode()
    return _zip(entries)


def test_a_support_slot_picked_in_the_dialog_is_kept():
    """The report: supports on but both slots 0 in the file, interface on slot 3 in the dialog."""
    source = _source({"enable_support": "1", "support_filament": "0", "support_interface_filament": "0"})
    items = ["pla.json", "pla_unused.json", "petg_interface.json"]

    result = substitute_unused_plate_filaments(source, plate_id=1, items=items, support_slots={3})

    assert result == ["pla.json", "pla.json", "petg_interface.json"]
    assert plate_used_slots(source, 1, {3}) == {1, 3}


def test_a_support_slot_the_dialog_switched_off_is_substituted():
    source = _source({"enable_support": "1", "support_filament": "2", "support_interface_filament": "2"})

    assert substitute_unused_plate_filaments(
        source, plate_id=1, items=["pla.json", "pva.json"], support_slots=set()
    ) == [
        "pla.json",
        "pla.json",
    ]


def test_without_given_slots_the_file_still_decides():
    source = _source({"enable_support": "1", "support_filament": "2", "support_interface_filament": "2"})

    assert plate_used_slots(source, 1) == {1, 2}


def test_a_region_picker_slot_in_the_file_counts():
    source = _source({"enable_support": "0", "sparse_infill_filament_id": "3"})

    assert plate_used_slots(source, 1) == {1, 3}


def test_support_slots_without_geometry_rewrite_nothing():
    """No plate metadata means every slot is used; a support slot must not make it
    "only the support slot", which would print the model in PVA."""
    source = _source({"enable_support": "1", "support_filament": "2"}, geometry=False)
    items = ["pla.json", "pva.json"]

    assert plate_used_slots(source, 1, {2}) is None
    assert plate_used_slots(source, 1) is None
    assert substitute_unused_plate_filaments(source, plate_id=1, items=items, support_slots={2}) == items


def test_the_slots_are_read_from_a_path_too(tmp_path):
    path = tmp_path / "project.3mf"
    path.write_bytes(_source({"enable_support": "1", "support_filament": "2"}))

    assert plate_used_slots(path, 1) == {1, 2}
    assert plate_used_slots(path, 0) is None  # slice-all
    assert plate_used_slots(path, None) is None


# ── merge keeps each plate's own metadata (upstream #3898) ─────────────────


def _plate_settings_block(plate_num: int, gcode: str, maps: str, objects: tuple[int, ...] = ()) -> str:
    instances = "".join(
        f'    <model_instance>\n      <metadata key="object_id" value="{object_id}"/>\n    </model_instance>\n'
        for object_id in objects
    )
    return (
        "  <plate>\n"
        f'    <metadata key="plater_id" value="{plate_num}"/>\n'
        f'    <metadata key="plater_name" value="Plate {plate_num}"/>\n'
        f'    <metadata key="filament_maps" value="{maps}"/>\n'
        f'    <metadata key="gcode_file" value="{gcode}"/>\n' + instances + "  </plate>\n"
    )


def _sliced_plate_3mf(plate_num: int, plates: int = 2, object_line: str = "") -> bytes:
    """One plate of a project sliced on its own, as the Bambu Studio CLI writes it.

    Only its own plate is filled in (G-code file, map, the objects it numbers
    itself); the project's other plates stay empty.
    """
    blocks = "".join(
        _plate_settings_block(n, f"Metadata/plate_{n}.gcode", "2 1", (100 + plate_num,))
        if n == plate_num
        else _plate_settings_block(n, "", "1 1", (2,) if n == 1 else ())
        for n in range(1, plates + 1)
    )
    model_settings = f'<?xml version="1.0" encoding="UTF-8"?>\n<config>\n{object_line}{blocks}</config>\n'
    sequence = {
        f"plate_{n}": ({"nozzle_sequence": [8], "sequence": [plate_num]} if n == plate_num else {"sequence": []})
        for n in range(1, plates + 1)
    }
    return _zip(
        {
            "3D/3dmodel.model": b"<model/>",
            "Metadata/model_settings.config": model_settings.encode(),
            "Metadata/filament_sequence.json": json.dumps(sequence).encode(),
            "Metadata/_rels/model_settings.config.rels": (
                '<?xml version="1.0" encoding="UTF-8"?>\n<Relationships>\n'
                f' <Relationship Target="/Metadata/plate_{plate_num}.gcode" Id="rel-1"/>\n</Relationships>'
            ).encode(),
            "Metadata/slice_info.config": (
                '<?xml version="1.0" encoding="UTF-8"?>\n<config>\n  <header>\n'
                '    <header_item key="X-BBL-Client-Version" value="02.09.02.62"/>\n  </header>\n'
                f'  <plate>\n    <metadata key="index" value="{plate_num}"/>\n  </plate>\n</config>\n'
            ).encode(),
            f"Metadata/plate_{plate_num}.gcode": f"G{plate_num}".encode(),
        }
    )


def _plates_by_id(model_settings: bytes) -> dict[str, dict[str, object]]:
    import defusedxml.ElementTree as ET

    plates = {}
    for plate in ET.fromstring(model_settings).iter("plate"):
        values: dict[str, object] = {m.get("key"): m.get("value") for m in plate.findall("metadata")}
        values["objects"] = [
            m.get("value") for inst in plate.findall("model_instance") for m in inst.findall("metadata")
        ]
        plates[str(values["plater_id"])] = values
    return plates


class TestMergeKeepsEachPlatesMetadata:
    """Each plate's metadata comes from its own slice, not plate 1's (upstream #3898)."""

    def _merged(self, **kwargs) -> zipfile.ZipFile:
        merged = merge_plate_3mfs([(1, _sliced_plate_3mf(1, **kwargs)), (2, _sliced_plate_3mf(2, **kwargs))])
        return zipfile.ZipFile(BytesIO(merged))

    def test_every_plate_names_its_gcode_and_map(self):
        plates = _plates_by_id(self._merged().read("Metadata/model_settings.config"))
        assert plates["1"]["gcode_file"] == "Metadata/plate_1.gcode"
        assert plates["2"]["gcode_file"] == "Metadata/plate_2.gcode"
        assert plates["2"]["filament_maps"] == "2 1"

    def test_the_objects_on_a_plate_stay_the_bases(self):
        plates = _plates_by_id(self._merged().read("Metadata/model_settings.config"))
        assert plates["1"]["objects"] == ["101"]
        # Plate 2's own output numbers its objects itself; those ids do not
        # exist in the base, so the base's (none) stay.
        assert plates["2"]["objects"] == []

    def test_every_plate_has_its_filament_sequence(self):
        sequence = json.loads(self._merged().read("Metadata/filament_sequence.json"))
        assert sequence["plate_1"] == {"nozzle_sequence": [8], "sequence": [1]}
        assert sequence["plate_2"] == {"nozzle_sequence": [8], "sequence": [2]}

    def test_the_rels_list_every_plates_gcode(self):
        rels = self._merged().read("Metadata/_rels/model_settings.config.rels").decode()
        assert 'Target="/Metadata/plate_1.gcode" Id="rel-1"' in rels
        assert 'Target="/Metadata/plate_2.gcode" Id="rel-2"' in rels

    def test_slice_info_keeps_the_slicers_version(self):
        info = self._merged().read("Metadata/slice_info.config").decode()
        assert 'value="02.09.02.62"' in info
        assert "02.06.00.51" not in info

    def test_unescaped_quotes_from_the_slicer_are_repaired(self):
        broken = (
            '  <object id="2">\n    <metadata key="compatible_printers" value=""Bambu Lab H3C 0.4 nozzle""/>\n'
            "  </object>\n"
        )
        plates = _plates_by_id(self._merged(object_line=broken).read("Metadata/model_settings.config"))
        assert plates["2"]["gcode_file"] == "Metadata/plate_2.gcode"
