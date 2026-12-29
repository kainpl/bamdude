"""The slots a slice's process settings print with (upstream #3736).

The slice route read the support slots from the source 3MF only, so a support
slot picked in the slice dialog looked unused and was overwritten with the
plate's other filament before the slice; one the dialog switched off still
counted. The route now reads them from the settings the slice runs with: the
file's values under the picked preset, the design picks and the dialog's own.
A slice with no plate is plate 1 (the sidecar slices ``--slice 1``); a
slice-all (plate 0) rewrites nothing, and neither does a slice as designed,
which loads no filament profile.

What an object on the plate, or one of its parts, sets for itself in
``model_settings.config`` counts too, laid over the project's settings as the
slicer lays it; upstream reads only the project's. The route reads the file in
a worker thread.
"""

import contextlib
import json
import threading
import zipfile
import zlib
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.app.api.routes import library as library_routes
from backend.app.api.routes.library import _process_filament_slots, _run_slicer_with_fallback
from backend.app.schemas.slicer import PresetRef, SliceRequest
from backend.app.services import slicer_3mf_convert
from backend.app.utils.threemf_tools import plate_object_slot_settings, process_slots_in_config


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

    def test_the_dialog_switches_off_the_projects_supports_not_an_objects(self):
        """The dialog's settings replace the project's; an object's own stay over them in the slice."""
        process = json.dumps({"inherits": "0.20mm Standard", "enable_support": "0"})
        source = _plate_with_objects(FILE_PVA_SUPPORT, _meta(enable_support="1"))

        assert _process_filament_slots(process, source) == {2}

    def test_an_objects_supports_take_the_dialogs_support_slot(self):
        process = json.dumps({"inherits": "0.20mm Standard", "support_filament": "3"})
        source = _plate_with_objects({"enable_support": "0"}, _meta(enable_support="1"))

        assert _process_filament_slots(process, source) == {3}

    def test_the_sliced_plate_decides_whose_settings_count(self):
        process = json.dumps({"inherits": "0.20mm Standard", "from": "system"})
        source = _plate_with_objects({"enable_support": "0"}, other=_meta(enable_support="1", support_filament="3"))

        assert _process_filament_slots(process, source) == set()
        assert _process_filament_slots(process, source, 2) == {3}

    def test_a_model_settings_the_reader_refuses_names_no_object_setting(self):
        """A DOCTYPE with entities is refused by the safe parser: the project's settings decide alone."""
        process = json.dumps({"inherits": "0.20mm Standard", "from": "system"})
        source = _plate_with_objects(FILE_PVA_SUPPORT, _meta(support_filament="3"), doctype=True)

        with zipfile.ZipFile(BytesIO(source)) as zf:
            assert plate_object_slot_settings(zf, 1) == []
        assert _process_filament_slots(process, source) == {2}


def _plate_with_objects(
    project_settings: dict, own: str = "", *, other: str = "", doctype: bool = False, together: bool = False
) -> bytes:
    """Object 1 on plate 1 and object 2 on plate 2 (``together``: both on plate 1), both printing slot 1,
    with ``own`` and ``other`` inside them."""
    instances = {n: f'<model_instance><metadata key="object_id" value="{n}"/></model_instance>' for n in (1, 2)}
    if together:
        plates = f'<plate><metadata key="plater_id" value="1"/>{instances[1]}{instances[2]}</plate>'
    else:
        plates = "".join(f'<plate><metadata key="plater_id" value="{n}"/>{instances[n]}</plate>' for n in (1, 2))
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("3D/3dmodel.model", "<model/>")
        zf.writestr("Metadata/project_settings.config", json.dumps(project_settings))
        zf.writestr(
            "Metadata/model_settings.config",
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            + ('<!DOCTYPE config [<!ENTITY x "y">]>' if doctype else "")
            + f'<config><object id="1"><metadata key="extruder" value="1"/>{own}</object>'
            f'<object id="2"><metadata key="extruder" value="1"/>{other}</object>{plates}</config>',
        )
    return buf.getvalue()


def _deflated(source: bytes) -> bytes:
    """``source`` with every entry deflated."""
    buf = BytesIO()
    with zipfile.ZipFile(BytesIO(source)) as src, zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as dst:
        for name in src.namelist():
            dst.writestr(name, src.read(name))
    return buf.getvalue()


def _meta(**settings: str) -> str:
    return "".join(f'<metadata key="{key}" value="{value}"/>' for key, value in settings.items())


def _part(**settings: str) -> str:
    return f'<part id="1" subtype="normal_part">{_meta(**settings)}</part>'


class TestAnObjectsOwnSettings:
    """What the Slice dialog opens: the file's slots, an object's and a part's own settings included."""

    def test_an_objects_own_supports_print_its_support_slot(self):
        source = _plate_with_objects({"enable_support": "0"}, _meta(enable_support="1", support_filament="3"))

        assert slicer_3mf_convert.plate_used_slots(source, 1) == {1, 3}

    def test_an_object_with_supports_on_takes_the_projects_support_slot(self):
        source = _plate_with_objects({"enable_support": "0", "support_filament": "2"}, _meta(enable_support="1"))

        assert slicer_3mf_convert.plate_used_slots(source, 1) == {1, 2}

    def test_an_objects_raft_prints_the_support_slots(self):
        source = _plate_with_objects({"enable_support": "0", "support_interface_filament": "2"}, _meta(raft_layers="3"))

        assert slicer_3mf_convert.plate_used_slots(source, 1) == {1, 2}

    def test_another_plates_object_counts_on_its_own_plate(self):
        source = _plate_with_objects({"enable_support": "0"}, other=_meta(enable_support="1", support_filament="3"))

        assert slicer_3mf_convert.plate_used_slots(source, 1) == {1}
        assert slicer_3mf_convert.plate_used_slots(source, 2) == {1, 3}

    @pytest.mark.parametrize("key", ["wall_filament", "sparse_infill_filament_id"])
    def test_a_parts_region_picker_prints_its_slot(self, key):
        source = _plate_with_objects({"enable_support": "0"}, _part(**{key: "2"}))

        assert slicer_3mf_convert.plate_used_slots(source, 1) == {1, 2}

    def test_an_objects_bambu_studio_picker_counts_unlisted(self):
        """A value set on one object was set on purpose: the project's rule for these pickers is not asked."""
        source = _plate_with_objects(FILE_OLD_BAMBU_STUDIO, _meta(wall_filament="2"))

        assert slicer_3mf_convert.plate_used_slots(source, 1) == {1, 2}

    def test_a_damaged_entry_names_no_object_setting_for_the_dialog(self):
        """The dialog's other answers are read after this one, in the same request: a damaged entry is no setting."""
        source = bytearray(
            _deflated(_plate_with_objects({"enable_support": "0"}, _meta(enable_support="1") + " " * 2000))
        )
        # The entry's deflated bytes follow its name in the local header: damage them.
        start = source.find(b"Metadata/model_settings.config") + len("Metadata/model_settings.config")
        source[start : start + 10] = b"\xff" * 10
        with zipfile.ZipFile(BytesIO(source)) as zf, pytest.raises(zlib.error):
            zf.read("Metadata/model_settings.config")

        with zipfile.ZipFile(BytesIO(bytes(source))) as zf:
            assert plate_object_slot_settings(zf, 1) == []

    def test_support_is_the_objects_not_a_parts(self):
        """Support material is generated for the whole object: a part's support keys print nothing."""
        source = _plate_with_objects({"enable_support": "0"}, _part(enable_support="1", support_filament="3"))

        assert slicer_3mf_convert.plate_used_slots(source, 1) == {1}

    def test_a_parts_pick_is_laid_over_its_objects(self):
        """The object's pick counts too (a part without one of its own prints it); the part's own wins for the part."""
        source = _plate_with_objects({"enable_support": "0"}, _meta(wall_filament="2") + _part(wall_filament="3"))

        assert slicer_3mf_convert.plate_used_slots(source, 1) == {1, 2, 3}

    def test_every_object_on_the_plate_counts(self):
        source = _plate_with_objects(
            {"enable_support": "0"}, other=_meta(enable_support="1", support_filament="3"), together=True
        )

        assert slicer_3mf_convert.plate_used_slots(source, 1) == {1, 3}

    def test_the_slices_own_slots_count_beside_the_objects(self):
        """Every object on the plate switches supports off and the slice's support slot still counts: an
        over-count only leaves a person's pick alone, where an under-count would replace it."""
        source = _plate_with_objects({"enable_support": "1", "support_filament": "3"}, _meta(enable_support="0"))

        assert slicer_3mf_convert.plate_used_slots(source, 1) == {1, 3}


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


async def _slice(source: bytes, plate: int | None = 1, resolved=None, **request_fields) -> dict:
    """What the unused-slot substitution was given and gave, and whether the slice reached the sidecar.

    ``resolved``: what the process preset resolves to on the sidecar (a dict), an
    exception it raises, or ``None`` – a sidecar that cannot say.
    """
    from backend.app.services import preset_resolver, slicer_api, slicer_routing

    request = SliceRequest(
        printer_preset=PresetRef(source="standard", id="Bambu Lab A1 mini 0.4 nozzle"),
        process_preset=PresetRef(source="standard", id="0.20mm Standard @BBL A1M"),
        filament_presets=[PresetRef(source="standard", id=name) for name in (PLA, PLA_2, PETG)],
        plate=plate,
        **request_fields,
    )
    real = slicer_3mf_convert.substitute_unused_plate_filaments
    real_slots = library_routes._process_filament_slots
    seen: dict = {}

    def slots_spy(*args):
        seen["slots_thread"] = threading.get_ident()
        return real_slots(*args)

    def spy(source_bytes, plate_id, items, support_slots=None, slot_map=None):
        seen.update(plate=plate_id, support_slots=support_slots, thread=threading.get_ident())
        sent = real(source_bytes, plate_id, items, support_slots, slot_map=slot_map)
        seen["sent"] = [json.loads(item)["name"] for item in sent]
        raise _Stop

    def reached_the_sidecar(*_args, **_kwargs):
        seen["sliced"] = True
        raise _Stop

    service = MagicMock()
    service.close = AsyncMock()
    service.slice_with_profiles = AsyncMock(side_effect=reached_the_sidecar)
    service.slice_without_profiles = AsyncMock(side_effect=reached_the_sidecar)
    if isinstance(resolved, Exception):
        service.resolve_profile = AsyncMock(side_effect=resolved)
    else:
        reason = "sidecar_outdated" if resolved is None else "ok"
        service.resolve_profile = AsyncMock(return_value=slicer_api.ResolvedProfile(resolved, reason))
    with (
        patch.object(preset_resolver, "resolve_preset_ref", new=AsyncMock(side_effect=_resolve)),
        patch.object(
            slicer_routing,
            "resolve_slicer",
            new=AsyncMock(return_value=slicer_routing.SlicerTarget("bambu_studio", base_url="http://x")),
        ),
        patch.object(slicer_api, "SlicerApiService", return_value=service),
        patch.object(slicer_api, "get_stall_timeout_seconds", new=AsyncMock(return_value=60.0)),
        patch.object(slicer_3mf_convert, "substitute_unused_plate_filaments", new=spy),
        patch.object(library_routes, "_process_filament_slots", new=slots_spy),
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

    async def test_the_slice_as_designed_loads_no_profile_to_replace(self):
        """No ``--load-settings`` and no filament profiles: the file's own settings slice it."""
        seen = await _slice(
            _plate_uses_slot_1(FILE_PVA_SUPPORT),
            use_embedded_settings=True,
            process_overrides={"enable_support": "0"},
        )

        assert seen == {"sliced": True}

    async def test_the_file_is_read_off_the_event_loop(self):
        seen = await _slice(_plate_uses_slot_1(FILE_NO_SUPPORT_SLOT))

        assert seen["sent"] == [PLA, PLA, PLA]
        assert threading.get_ident() not in (seen["slots_thread"], seen["thread"])

    async def test_an_objects_own_support_slot_reaches_the_slicer(self):
        source = _plate_with_objects({"enable_support": "0"}, _meta(enable_support="1", support_filament="3"))

        assert (await _slice(source))["sent"] == [PLA, PLA, PETG]

    async def test_the_sliced_plates_objects_decide(self):
        """Plate 2's object switches its own supports on: slicing plate 2 keeps the support slot's profile."""
        source = _plate_with_objects({"enable_support": "0"}, other=_meta(enable_support="1", support_filament="3"))

        assert (await _slice(source))["sent"] == [PLA, PLA, PLA]
        assert (await _slice(source, plate=2))["sent"] == [PLA, PLA, PETG]

    async def test_no_plate_is_plate_one(self):
        """The sidecar slices plate 1 when none is named (``--slice 1``)."""
        seen = await _slice(_plate_uses_slot_1(FILE_NO_SUPPORT_SLOT), plate=None)

        assert (seen["plate"], seen["sent"]) == (1, [PLA, PLA, PLA])

    async def test_slice_all_rewrites_nothing(self):
        assert await _slice(_plate_uses_slot_1(FILE_NO_SUPPORT_SLOT), plate=0) == {"sliced": True}

    async def test_an_old_bambu_studio_default_keeps_slot_one_unused(self):
        """The plate prints with slot 2 only: slot 1 takes slot 2's profile, as the other unused slot does."""
        assert (await _slice(_plate_on_slot(2, FILE_OLD_BAMBU_STUDIO)))["sent"] == [PLA_2, PLA_2, PLA_2]


SUPPORT_ON_SLOT_3 = {"enable_support": "1", "support_filament": "3", "support_interface_filament": "3"}


@pytest.mark.asyncio
class TestThePicksPreset:
    """The slice runs with the picked preset, not the file's process settings: its slots are the preset's."""

    async def test_a_support_slot_the_preset_names_keeps_its_profile(self):
        """The file has supports off and carries nothing; the preset's own supports print with slot 3."""
        seen = await _slice(_plate_uses_slot_1({"enable_support": "0"}), resolved=SUPPORT_ON_SLOT_3)

        assert seen["sent"] == [PLA, PLA, PETG]

    async def test_a_region_slot_of_the_file_is_not_the_presets(self):
        """The file's own outer walls on slot 3 are replaced by the preset, which names none."""
        source = _plate_uses_slot_1({"enable_support": "0", "outer_wall_filament_id": "3"})

        assert (await _slice(source))["sent"] == [PLA, PLA, PETG]
        assert (await _slice(source, resolved={"outer_wall_filament_id": "0"}))["sent"] == [PLA, PLA, PLA]

    async def test_the_files_supports_are_carried_over_the_preset(self):
        """#1881: a file with supports on keeps them, and their slot, over a preset that has them off."""
        seen = await _slice(
            _plate_uses_slot_1(SUPPORT_ON_SLOT_3), resolved={"enable_support": "0", "support_filament": "0"}
        )

        assert seen["sent"] == [PLA, PLA, PETG]

    async def test_supports_unticked_among_the_designers_are_not_carried(self):
        """#2942: the person turned the file's supports down; the preset's own settings stand."""
        source = _plate_uses_slot_1(
            {**SUPPORT_ON_SLOT_3, "different_settings_to_system": ["enable_support;support_filament", "", ""]}
        )

        seen = await _slice(source, resolved={"enable_support": "0", "support_filament": "0"}, design_overrides=[])

        assert seen["sent"] == [PLA, PLA, PLA]

    async def test_the_dialogs_own_settings_win_over_the_preset(self):
        seen = await _slice(
            _plate_uses_slot_1(FILE_NO_SUPPORT_SLOT),
            resolved={"enable_support": "0", "support_filament": "0"},
            process_overrides={"enable_support": "1", "support_filament": "3"},
        )

        assert seen["sent"] == [PLA, PLA, PETG]

    async def test_a_sidecar_that_does_not_answer_counts_the_files_settings(self):
        from backend.app.services.slicer_api import SlicerApiUnavailableError

        seen = await _slice(_plate_uses_slot_1(SUPPORT_ON_SLOT_3), resolved=SlicerApiUnavailableError("down"))

        assert seen["sent"] == [PLA, PLA, PETG]

    async def test_an_objects_own_setting_stays_over_the_preset(self):
        source = _plate_with_objects({"enable_support": "0"}, _meta(enable_support="1", support_filament="3"))

        seen = await _slice(source, resolved={"enable_support": "0", "support_filament": "0"})

        assert seen["sent"] == [PLA, PLA, PETG]


@pytest.mark.asyncio
class TestOlderNamesAndThePrimeTower:
    async def test_an_older_support_key_counts_under_its_current_name(self):
        source = _plate_uses_slot_1({"enable_support": "1", "support_material_extruder": "3"})

        assert (await _slice(source))["sent"] == [PLA, PLA, PETG]

    async def test_the_prime_tower_slot_counts_while_the_tower_prints(self):
        tower = {"enable_prime_tower": "1", "wipe_tower_filament": "3"}

        assert (await _slice(_plate_uses_slot_1(tower)))["sent"] == [PLA, PLA, PETG]
        assert (await _slice(_plate_uses_slot_1({**tower, "enable_prime_tower": "0"})))["sent"] == [PLA, PLA, PLA]

    async def test_an_older_tower_key_counts_too(self):
        source = _plate_uses_slot_1({"enable_wipe_tower": "1", "wipe_tower_extruder": "3"})

        assert (await _slice(source))["sent"] == [PLA, PLA, PETG]


def test_the_dialog_reads_an_old_bambu_studio_default_as_no_slot():
    """The Slice dialog's slots come from the file alone (``plate_used_slots`` without process slots)."""
    assert slicer_3mf_convert.plate_used_slots(_plate_on_slot(2, FILE_OLD_BAMBU_STUDIO), 1) == {2}


def test_the_dialog_opens_a_region_picker_the_designer_picked():
    """The dialog and the slice read a file's picker by the same rule."""
    picked = {"wall_filament": "3", "different_settings_to_system": ["wall_filament;wall_loops", ""]}

    assert slicer_3mf_convert.plate_used_slots(_plate_on_slot(2, {**FILE_OLD_BAMBU_STUDIO, **picked}), 1) == {2, 3}
