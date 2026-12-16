"""The slots a slice's process settings print with (upstream #3736).

The slice route read the support slots from the source 3MF only, so a support
slot picked in the slice dialog looked unused and was overwritten with the
plate's other filament before the slice; one the dialog switched off still
counted. The route now reads them from the settings the slice runs with: the
file's values under the picked preset, the design picks and the dialog's own.
A slice with no plate is plate 1 (the sidecar slices ``--slice 1``); a
slice-all (plate 0) rewrites nothing.
"""

import contextlib
import json
import zipfile
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.app.api.routes.library import _process_filament_slots, _run_slicer_with_fallback
from backend.app.schemas.slicer import PresetRef, SliceRequest
from backend.app.services import slicer_3mf_convert
from backend.app.utils.threemf_tools import process_slots_in_config


def _source(project_settings: dict | None) -> bytes:
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("3D/3dmodel.model", "<model/>")
        if project_settings is not None:
            zf.writestr("Metadata/project_settings.config", json.dumps(project_settings))
    return buf.getvalue()


FILE_NO_SUPPORT_SLOT = {"enable_support": "1", "support_filament": "0", "support_interface_filament": "0"}
FILE_PVA_SUPPORT = {"enable_support": "1", "support_filament": "2", "support_interface_filament": "2"}
# What Bambu Studio up to 2.3 wrote into every project: its own region pickers at
# "1", a default the part's filament overrode, and not among the changed keys.
FILE_OLD_BAMBU_STUDIO = {
    "enable_support": "0",
    "wall_filament": "1",
    "sparse_infill_filament": "1",
    "solid_infill_filament": "1",
    "different_settings_to_system": ["enable_support;wall_loops", "", ""],
}


class TestProcessFilamentSlots:
    def test_a_slot_picked_in_the_dialog_counts(self):
        process = json.dumps({"inherits": "0.20mm Standard", "support_interface_filament": "3"})

        assert _process_filament_slots(process, _source(FILE_NO_SUPPORT_SLOT)) == {3}

    def test_a_standard_preset_stub_keeps_the_files_support_slots(self):
        """A standard preset is an ``inherits`` stub without the support keys."""
        process = json.dumps({"inherits": "0.20mm Standard", "from": "system"})

        assert _process_filament_slots(process, _source(FILE_PVA_SUPPORT)) == {2}

    def test_supports_switched_off_in_the_dialog_drop_the_files_slot(self):
        process = json.dumps({"inherits": "0.20mm Standard", "enable_support": "0"})

        assert _process_filament_slots(process, _source(FILE_PVA_SUPPORT)) == set()

    def test_a_slot_set_back_to_zero_in_the_dialog_drops_it(self):
        process = json.dumps({"support_filament": "0", "support_interface_filament": "0"})

        assert _process_filament_slots(process, _source(FILE_PVA_SUPPORT)) == set()

    def test_supports_on_in_the_preset_without_a_file_config(self):
        process = json.dumps({"enable_support": "1", "support_filament": "4"})

        assert _process_filament_slots(process, _source(None)) == {4}

    def test_a_raft_in_the_file_keeps_its_support_slot_under_a_standard_preset(self):
        """The stub does not set the raft, so the file's raft counts its support slot.

        This slice may not print it: the resolved standard preset has no raft, and
        the #1881 carry takes supports, not a raft. The count errs on the side that
        keeps the slot's own profile.
        """
        process = json.dumps({"inherits": "0.20mm Standard", "from": "system"})
        source = _source({"enable_support": "0", "raft_layers": "2", "support_filament": "2"})

        assert _process_filament_slots(process, source) == {2}

    def test_a_raft_taken_off_in_the_dialog_drops_the_files_slot(self):
        process = json.dumps({"raft_layers": "0"})
        source = _source({"enable_support": "0", "raft_layers": "2", "support_filament": "2"})

        assert _process_filament_slots(process, source) == set()

    def test_unreadable_process_json_falls_back_to_the_file(self):
        assert _process_filament_slots("not json", _source(FILE_PVA_SUPPORT)) is None

    def test_an_old_bambu_studio_default_names_no_slot(self):
        """Bambu Studio before 2.4 wrote "1" into its region pickers; the resolved preset's "0" replaces it."""
        process = json.dumps({"inherits": "0.20mm Standard", "from": "system"})

        assert _process_filament_slots(process, _source(FILE_OLD_BAMBU_STUDIO)) == set()

    def test_a_region_picker_the_designer_picked_counts(self):
        process = json.dumps({"inherits": "0.20mm Standard", "from": "system"})
        picked = {"wall_filament": "3", "different_settings_to_system": ["wall_filament;wall_loops", ""]}

        assert _process_filament_slots(process, _source({**FILE_OLD_BAMBU_STUDIO, **picked})) == {3}


class TestProcessSlotsInConfig:
    def test_region_pickers_count_without_supports(self):
        cfg = {"enable_support": "0", "sparse_infill_filament_id": "2", "outer_wall_filament_id": 3}

        assert process_slots_in_config(cfg) == {2, 3}

    def test_support_slots_need_supports_on(self):
        assert process_slots_in_config({"enable_support": "0", "support_filament": "2"}) == set()
        assert process_slots_in_config({"support_filament": "2"}) == set()
        assert process_slots_in_config({"enable_support": "1", "support_filament": "2"}) == {2}

    def test_one_element_lists_are_read(self):
        cfg = {"enable_support": ["1"], "support_interface_filament": ["3"]}

        assert process_slots_in_config(cfg) == {3}

    def test_zero_and_junk_are_no_slot(self):
        cfg = {"enable_support": "1", "support_filament": "0", "support_interface_filament": "x"}

        assert process_slots_in_config(cfg) == set()

    @pytest.mark.parametrize("key", ["wall_filament", "sparse_infill_filament", "solid_infill_filament"])
    def test_bambu_studios_own_region_pickers_count(self, key):
        """Bambu Studio writes its own keys; OrcaSlicer's are the ``*_filament_id`` ones."""
        assert process_slots_in_config({"enable_support": "0", key: "2"}) == {2}

    @pytest.mark.parametrize(
        "support",
        [{"raft_layers": "3"}, {"raft_layers": [2]}, {"enforce_support_layers": "5"}],
    )
    def test_a_raft_or_enforced_layers_print_the_support_slots(self, support):
        """Bambu Studio's ``has_support_material()``: support material prints with supports off."""
        cfg = {"enable_support": "0", "support_filament": "2", "support_interface_filament": "3", **support}

        assert process_slots_in_config(cfg) == {2, 3}

    def test_no_raft_and_no_enforced_layers_keep_the_support_slots_out(self):
        cfg = {"enable_support": "0", "raft_layers": "0", "enforce_support_layers": "x", "support_filament": "2"}

        assert process_slots_in_config(cfg) == set()


# --- The slice route: which filament profiles reach the slicer ---------------

PLA, PLA_2, PETG = "Bambu PLA Basic @BBL A1M", "Bambu PLA Matte @BBL A1M", "Bambu PETG HF @BBL A1M"


def _plate_uses_slot_1(project_settings: dict) -> bytes:
    return _plate_on_slot(1, project_settings)


def _plate_on_slot(slot: int, project_settings: dict) -> bytes:
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("3D/3dmodel.model", "<model/>")
        zf.writestr("Metadata/project_settings.config", json.dumps(project_settings))
        zf.writestr(
            "Metadata/model_settings.config",
            '<?xml version="1.0" encoding="UTF-8"?>\n<config>'
            f'<object id="1"><metadata key="extruder" value="{slot}"/></object>'
            '<plate><metadata key="plater_id" value="1"/><model_instance>'
            '<metadata key="object_id" value="1"/><metadata key="instance_id" value="0"/>'
            '<metadata key="identify_id" value="1"/></model_instance></plate></config>',
        )
    return buf.getvalue()


class _Stop(Exception):
    """Ends the slice once the filament list is decided."""


async def _resolve(_db, _user, ref, slot, **_kwargs) -> str:
    if slot == "printer":
        return json.dumps({"name": ref.id, "inherits": ref.id, "from": "system"})
    if slot == "process":
        # A standard preset: an ``inherits`` stub without the support keys.
        return json.dumps({"name": ref.id, "inherits": ref.id, "from": "system"})
    return json.dumps({"name": ref.id, "inherits": ref.id, "from": "system"})


async def _slice(source: bytes, plate: int | None = 1, **request_fields) -> dict:
    """What the unused-slot substitution was given and gave, and whether the slice reached the sidecar."""
    from backend.app.services import preset_resolver, slicer_api, slicer_routing

    request = SliceRequest(
        printer_preset=PresetRef(source="standard", id="Bambu Lab A1 mini 0.4 nozzle"),
        process_preset=PresetRef(source="standard", id="0.20mm Standard @BBL A1M"),
        filament_presets=[PresetRef(source="standard", id=name) for name in (PLA, PLA_2, PETG)],
        plate=plate,
        **request_fields,
    )
    real = slicer_3mf_convert.substitute_unused_plate_filaments
    seen: dict = {}

    def spy(source_bytes, plate_id, items, support_slots=None):
        seen.update(plate=plate_id, support_slots=support_slots)
        seen["sent"] = [json.loads(item)["name"] for item in real(source_bytes, plate_id, items, support_slots)]
        raise _Stop

    def reached_the_sidecar(*_args, **_kwargs):
        seen["sliced"] = True
        raise _Stop

    service = MagicMock()
    service.close = AsyncMock()
    service.slice_with_profiles = AsyncMock(side_effect=reached_the_sidecar)
    service.slice_without_profiles = AsyncMock(side_effect=reached_the_sidecar)
    with (
        patch.object(preset_resolver, "resolve_preset_ref", new=AsyncMock(side_effect=_resolve)),
        patch.object(slicer_routing, "resolve_sidecar_url", new=AsyncMock(return_value=("bambu_studio", "http://x"))),
        patch.object(slicer_api, "SlicerApiService", return_value=service),
        patch.object(slicer_api, "get_stall_timeout_seconds", new=AsyncMock(return_value=60.0)),
        patch.object(slicer_3mf_convert, "substitute_unused_plate_filaments", new=spy),
        contextlib.suppress(Exception),
    ):
        await _run_slicer_with_fallback(
            SimpleNamespace(get=AsyncMock(return_value=None)),
            model_bytes=source,
            model_filename="part.3mf",
            request=request,
        )
    return seen


@pytest.mark.asyncio
class TestTheSlice:
    async def test_the_reporters_interface_slot_reaches_the_slicer(self):
        seen = await _slice(
            _plate_uses_slot_1(FILE_NO_SUPPORT_SLOT), process_overrides={"support_interface_filament": "3"}
        )

        assert seen["sent"] == [PLA, PLA, PETG]

    async def test_without_the_pick_the_unused_slots_are_substituted(self):
        assert (await _slice(_plate_uses_slot_1(FILE_NO_SUPPORT_SLOT)))["sent"] == [PLA, PLA, PLA]

    async def test_supports_switched_off_in_the_dialog_substitute_the_files_slot(self):
        source = _plate_uses_slot_1({"enable_support": "1", "support_filament": "3", "support_interface_filament": "3"})

        assert (await _slice(source))["sent"] == [PLA, PLA, PETG]
        assert (await _slice(source, process_overrides={"enable_support": "0"}))["sent"] == [PLA, PLA, PLA]

    async def test_the_embedded_settings_slice_with_the_files_own_slots(self):
        seen = await _slice(
            _plate_uses_slot_1(FILE_PVA_SUPPORT),
            use_embedded_settings=True,
            process_overrides={"enable_support": "0"},
        )

        assert seen["support_slots"] is None  # the file decides
        assert seen["sent"] == [PLA, PLA_2, PLA]

    async def test_no_plate_is_plate_one(self):
        """The sidecar slices plate 1 when none is named (``--slice 1``)."""
        seen = await _slice(_plate_uses_slot_1(FILE_NO_SUPPORT_SLOT), plate=None)

        assert (seen["plate"], seen["sent"]) == (1, [PLA, PLA, PLA])

    async def test_slice_all_rewrites_nothing(self):
        assert await _slice(_plate_uses_slot_1(FILE_NO_SUPPORT_SLOT), plate=0) == {"sliced": True}

    async def test_an_old_bambu_studio_default_keeps_slot_one_unused(self):
        """The plate prints with slot 2 only: slot 1 takes slot 2's profile, as the other unused slot does."""
        assert (await _slice(_plate_on_slot(2, FILE_OLD_BAMBU_STUDIO)))["sent"] == [PLA_2, PLA_2, PLA_2]


def test_the_dialog_reads_an_old_bambu_studio_default_as_no_slot():
    """The Slice dialog's slots come from the file alone (``plate_used_slots`` without process slots)."""
    assert slicer_3mf_convert.plate_used_slots(_plate_on_slot(2, FILE_OLD_BAMBU_STUDIO), 1) == {2}


def test_the_dialog_opens_a_region_picker_the_designer_picked():
    """The dialog and the slice read a file's picker by the same rule."""
    picked = {"wall_filament": "3", "different_settings_to_system": ["wall_filament;wall_loops", ""]}

    assert slicer_3mf_convert.plate_used_slots(_plate_on_slot(2, {**FILE_OLD_BAMBU_STUDIO, **picked}), 1) == {2, 3}
