"""What a plate's slot count reads besides an object's filament, its parts and its paint.

- An object's height ranges (``Metadata/layer_config_ranges.xml``): a band
  printed with a filament of its own, or with its own wall or infill filament.
  Both slicers count them among the slots a print uses (Bambu Studio's
  ``Print::extruders``); the file names an object there by its place in the
  build, counted from 1.
- Older names of the slot keys, which both slicers read as the current ones
  (``handle_legacy``), and OrcaSlicer's prime tower filament.
- An entry that cannot be read – a damaged deflate stream, a compression
  method Python does not know – names nothing from that source; the others
  still count.
"""

from __future__ import annotations

import json
import zipfile
import zlib
from io import BytesIO

import pytest

from backend.app.utils.threemf_tools import (
    ZIP_READ_ERRORS,
    extract_plate_extruder_set_from_3mf,
    normalise_slot_keys,
    plate_model_slots,
    process_slots_in_config,
    project_slot_settings,
    read_project_settings,
    support_carry,
)

MODEL_SETTINGS = "Metadata/model_settings.config"
RANGES = "Metadata/layer_config_ranges.xml"


def _model(build: tuple[str, ...], objects: tuple[str, ...]) -> str:
    resources = "".join(f'<object id="{oid}" type="model"/>' for oid in objects)
    items = "".join(f'<item objectid="{oid}"/>' for oid in build)
    return f'<model unit="millimeter"><resources>{resources}</resources><build>{items}</build></model>'


def _model_settings(objects: dict[str, int], plate: tuple[str, ...]) -> str:
    entries = "".join(
        f'<object id="{oid}"><metadata key="extruder" value="{slot}"/></object>' for oid, slot in objects.items()
    )
    instances = "".join(f'<model_instance><metadata key="object_id" value="{oid}"/></model_instance>' for oid in plate)
    return f'<config>{entries}<plate><metadata key="plater_id" value="1"/>{instances}</plate></config>'


def _ranges(*objects: tuple[str, dict[str, str]]) -> str:
    body = "".join(
        f'<object id="{index}"><range min_z="0" max_z="5">'
        + "".join(f'<option opt_key="{key}">{value}</option>' for key, value in options.items())
        + "</range></object>"
        for index, options in objects
    )
    return f"<objects>{body}</objects>"


def _file(entries: dict[str, str | bytes], compression: int = zipfile.ZIP_STORED) -> bytes:
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", compression) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buf.getvalue()


def _plate(ranges: str | None = None, *, build=("2",), objects=None, plate=("2",)) -> dict[str, str]:
    objects = objects or {"2": 1}
    entries = {
        "3D/3dmodel.model": _model(build, tuple(objects)),
        MODEL_SETTINGS: _model_settings(objects, plate),
    }
    if ranges is not None:
        entries[RANGES] = ranges
    return entries


def _slots(entries: dict[str, str | bytes], compression: int = zipfile.ZIP_STORED) -> set[int]:
    with zipfile.ZipFile(BytesIO(_file(entries, compression))) as zf:
        return extract_plate_extruder_set_from_3mf(zf, 1)


def _damaged(entries: dict[str, str | bytes], name: str) -> bytes:
    """The file with ``name``'s deflated bytes overwritten: reading it raises ``zlib.error``."""
    data = bytearray(_file({k: (v + " " * 2000 if k == name else v) for k, v in entries.items()}, zipfile.ZIP_DEFLATED))
    start = data.find(name.encode()) + len(name)
    data[start : start + 10] = b"\xff" * 10
    return bytes(data)


def _unknown_method(entries: dict[str, str | bytes], name: str) -> bytes:
    """The file with ``name`` stored under a compression method zipfile does not implement."""
    data = bytearray(_file(entries))
    for header in (b"PK\x03\x04", b"PK\x01\x02"):
        at = 0
        while (at := data.find(header, at)) != -1:
            # The method field: 8 bytes into a local header, 10 into a central directory entry.
            name_at = at + (30 if header == b"PK\x03\x04" else 46)
            if data[name_at : name_at + len(name)] == name.encode():
                method_at = at + (8 if header == b"PK\x03\x04" else 10)
                data[method_at : method_at + 2] = (99).to_bytes(2, "little")
            at += 4
    return bytes(data)


class TestHeightRanges:
    def test_a_bands_own_filament_counts(self):
        assert _slots(_plate(_ranges(("1", {"extruder": "3"})))) == {1, 3}

    def test_a_bands_wall_and_infill_filaments_count(self):
        ranges = _ranges(("1", {"wall_filament": "4", "sparse_infill_filament": "5", "solid_infill_filament": "0"}))

        assert _slots(_plate(ranges)) == {1, 4, 5}

    def test_the_object_is_named_by_its_place_in_the_build(self):
        """Object 2 is the build's second object: index 2 is its band, index 1 is object 5's."""
        two_objects = {"build": ("5", "2"), "objects": {"5": 1, "2": 1}, "plate": ("2",)}

        assert _slots(_plate(_ranges(("2", {"extruder": "3"})), **two_objects)) == {1, 3}
        assert _slots(_plate(_ranges(("1", {"extruder": "3"})), **two_objects)) == {1}

    def test_an_object_with_two_instances_has_one_place(self):
        """The build names object 2 twice before object 5: object 5 is the second object."""
        layout = {"build": ("2", "2", "5"), "objects": {"2": 1, "5": 1}, "plate": ("5",)}

        assert _slots(_plate(_ranges(("2", {"extruder": "3"})), **layout)) == {1, 3}

    def test_the_first_entry_for_an_object_counts(self):
        assert _slots(_plate(_ranges(("1", {"extruder": "3"}), ("1", {"extruder": "4"})))) == {1, 3}

    def test_a_place_past_the_build_names_nothing(self):
        assert _slots(_plate(_ranges(("9", {"extruder": "3"})))) == {1}

    def test_an_older_key_name_counts_under_its_current_one(self):
        assert _slots(_plate(_ranges(("1", {"perimeter_extruder": "4", "infill_extruder": "5"})))) == {1, 4, 5}

    @pytest.mark.parametrize(
        "ranges",
        [
            "<objects><object id='1'>",
            '<!DOCTYPE x [<!ENTITY e "3">]><objects><object id="1"><range><option opt_key="extruder">&e;</option>'
            "</range></object></objects>",
        ],
        ids=["malformed", "entity"],
    )
    def test_a_ranges_file_that_cannot_be_read_names_nothing(self, ranges):
        assert _slots(_plate(ranges)) == {1}


class TestEntriesThatCannotBeRead:
    def test_the_error_family_covers_what_zipfile_raises(self):
        assert {zipfile.BadZipFile, OSError, EOFError, zlib.error, NotImplementedError} <= set(ZIP_READ_ERRORS)

    @pytest.mark.parametrize("damage", [_damaged, _unknown_method], ids=["deflate", "method"])
    def test_a_damaged_model_settings_names_no_slot(self, damage):
        with zipfile.ZipFile(BytesIO(damage(_plate(), MODEL_SETTINGS))) as zf:
            assert extract_plate_extruder_set_from_3mf(zf, 1) == set()

    @pytest.mark.parametrize("damage", [_damaged, _unknown_method], ids=["deflate", "method"])
    def test_a_damaged_ranges_file_leaves_the_objects_own(self, damage):
        entries = _plate(_ranges(("1", {"extruder": "3"})), objects={"2": 2})

        with zipfile.ZipFile(BytesIO(damage(entries, RANGES))) as zf:
            assert extract_plate_extruder_set_from_3mf(zf, 1) == {2}

    @pytest.mark.parametrize("damage", [_damaged, _unknown_method], ids=["deflate", "method"])
    def test_a_damaged_model_leaves_the_objects_own(self, damage):
        entries = _plate(objects={"2": 2})

        with zipfile.ZipFile(BytesIO(damage(entries, "3D/3dmodel.model"))) as zf:
            assert extract_plate_extruder_set_from_3mf(zf, 1) == {2}

    @pytest.mark.parametrize("damage", [_damaged, _unknown_method], ids=["deflate", "method"])
    def test_damaged_project_settings_are_none(self, damage):
        entries = {"Metadata/project_settings.config": json.dumps({"enable_support": "1"})}

        with zipfile.ZipFile(BytesIO(damage(entries, "Metadata/project_settings.config"))) as zf:
            assert read_project_settings(zf) == {}

    @pytest.mark.parametrize(
        "error",
        [EOFError(), NotImplementedError("method"), zlib.error("data")],
        ids=["eof", "method", "zlib"],
    )
    def test_the_slice_leaves_the_picks_alone_on_any_read_error(self, error, monkeypatch):
        """Whatever a reader lets through, ``plate_used_slots`` answers "every slot is used", never a crash.

        The readers above treat a damaged entry as missing by themselves; this
        pins the slice's own net for one that does not.
        """
        from backend.app.services import slicer_3mf_convert
        from backend.app.utils import threemf_tools

        def unreadable(*_args):
            raise error

        monkeypatch.setattr(threemf_tools, "plate_model_slots", unreadable)
        assert slicer_3mf_convert.plate_used_slots(_file(_plate()), 1) is None


SLICE_INFO = """<config><plate><metadata key="index" value="1"/>
<filament id="2" type="PLA" color="#FFFFFF" used_g="3.5" used_m="1.1"/>
</plate></config>"""


class TestThePlatesModelSlots:
    def test_the_geometry_answers_first(self):
        entries = {**_plate(objects={"2": 3}), "Metadata/slice_info.config": SLICE_INFO}

        with zipfile.ZipFile(BytesIO(_file(entries))) as zf:
            assert plate_model_slots(zf, 1) == {3}

    def test_without_geometry_what_its_slice_used(self):
        with zipfile.ZipFile(BytesIO(_file({"Metadata/slice_info.config": SLICE_INFO}))) as zf:
            assert plate_model_slots(zf, 1) == {2}

    def test_a_file_that_says_neither_is_unknown(self):
        with zipfile.ZipFile(BytesIO(_file({"3D/3dmodel.model": "<model/>"}))) as zf:
            assert plate_model_slots(zf, 1) is None


class TestOlderNamesAndThePrimeTower:
    def test_older_names_take_their_current_ones(self):
        assert normalise_slot_keys(
            {"support_material_extruder": "3", "enable_wipe_tower": "1", "wipe_tower_extruder": "4"}
        ) == {"support_filament": "3", "enable_prime_tower": "1", "wipe_tower_filament": "4"}

    def test_a_current_name_wins_over_an_older_one(self):
        assert normalise_slot_keys({"support_material_extruder": "3", "support_filament": "2"}) == {
            "support_filament": "2"
        }

    def test_orcas_own_older_region_names_read_one_as_the_objects_filament(self):
        assert normalise_slot_keys({"outer_wall_filament": "1", "inner_wall_filament": "4"}) == {
            "outer_wall_filament_id": "0",
            "inner_wall_filament_id": "4",
        }

    def test_bambu_studios_older_region_names_keep_their_value(self):
        assert normalise_slot_keys({"perimeter_extruder": "1"}) == {"wall_filament": "1"}

    def test_the_prime_tower_slot_counts_while_the_tower_prints(self):
        tower = {"enable_prime_tower": "1", "wipe_tower_filament": ["3"]}

        assert process_slots_in_config(tower) == {3}
        assert process_slots_in_config({**tower, "enable_prime_tower": "0"}) == set()

    def test_an_older_support_key_counts(self):
        assert process_slots_in_config({"enable_support": "1", "support_material_interface_extruder": "4"}) == {4}


class TestWhatTheSliceCarriesFromTheFile:
    def test_a_file_with_supports_on_carries_them(self):
        cfg = {"enable_support": "1", "support_filament": "3", "support_type": "tree(auto)", "wall_loops": "4"}

        assert support_carry(cfg) == {"enable_support": "1", "support_filament": "3", "support_type": "tree(auto)"}

    def test_a_file_with_supports_off_carries_nothing(self):
        assert support_carry({"enable_support": "0", "support_filament": "3"}) == {}

    def test_an_older_support_key_is_carried_under_its_current_name(self):
        assert support_carry({"enable_support": "1", "support_material_extruder": "3"}) == {
            "enable_support": "1",
            "support_filament": "3",
        }


OLD_BAMBU_STUDIO = {
    "enable_support": "1",
    "support_filament": "3",
    "wall_filament": "1",
    "sparse_infill_filament": "2",
    "enable_prime_tower": "1",
    "wipe_tower_filament": "4",
    "different_settings_to_system": ["enable_support;sparse_infill_filament", "", ""],
}


class TestTheProjectsOwnSlotSettings:
    def _settings(self, cfg: dict) -> dict:
        entries = {"Metadata/project_settings.config": json.dumps(cfg)}
        with zipfile.ZipFile(BytesIO(_file(entries))) as zf:
            return project_slot_settings(zf)

    def test_the_designers_picks_only_for_a_slice_with_profiles(self):
        """Bambu Studio's unpicked "1" is no pick; the one the designer changed is."""
        designer = self._settings(OLD_BAMBU_STUDIO)["designer"]

        assert "wall_filament" not in designer
        assert designer["sparse_infill_filament"] == "2"
        assert designer["support_filament"] == "3"

    def test_bambu_studio_as_designed_prints_its_pickers_and_has_no_tower_slot(self):
        bambu = self._settings(OLD_BAMBU_STUDIO)["as_designed"]["bambu_studio"]

        assert bambu["wall_filament"] == "1"
        assert "wipe_tower_filament" not in bambu

    def test_orcaslicer_as_designed_reads_a_bambu_one_as_the_objects_filament(self):
        orca = self._settings(OLD_BAMBU_STUDIO)["as_designed"]["orcaslicer"]

        assert orca["wall_filament"] == "0"
        assert orca["sparse_infill_filament"] == "2"
        assert orca["wipe_tower_filament"] == "4"

    def test_what_the_slice_carries_is_said(self):
        assert self._settings(OLD_BAMBU_STUDIO)["support_carry"] == {"enable_support": "1", "support_filament": "3"}

    def test_a_file_without_settings_says_nothing(self):
        with zipfile.ZipFile(BytesIO(_file({"3D/3dmodel.model": "<model/>"}))) as zf:
            assert project_slot_settings(zf) == {
                "designer": {},
                "support_carry": {},
                "as_designed": {"bambu_studio": {}, "orcaslicer": {}},
            }
