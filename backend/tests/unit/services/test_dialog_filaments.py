"""The rows the filament-requirements endpoints answer the Slice dialog with (``services/dialog_filaments``).

A project saved after a slice keeps that slice's ``slice_info.config``. The
dialog marked a row used when that slice had used its slot, so a slot printed
only for supports since switched off – or an object moved to another filament
since – kept or lost its picker by an old slice, while the slice job's
filament substitution goes by the plate's objects. The rows now follow the
same function the job starts from (``plate_model_slots``), and the dialog adds
the process slots of its own settings.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from backend.app.services.dialog_filaments import finish_plate_filaments, mark_used, read_plate_filaments

PROJECT = {
    "filament_type": ["PLA", "PETG", "PVA"],
    "filament_colour": ["#FFFFFF", "#000000", "#00FF00"],
    "enable_support": "1",
    "support_filament": "3",
}
# The last slice printed the object with slot 1 and its supports with slot 3.
SLICE_INFO = """<config><plate><metadata key="index" value="1"/>
<filament id="1" type="PLA" color="#FFFFFF" used_g="10.0" used_m="3.3"/>
<filament id="3" type="PVA" color="#00FF00" used_g="2.0" used_m="0.7"/>
</plate></config>"""


def _model_settings(slot: int) -> str:
    return (
        f'<config><object id="2"><metadata key="extruder" value="{slot}"/>'
        '<metadata key="enable_support" value="0"/></object>'
        '<plate><metadata key="plater_id" value="1"/>'
        '<model_instance><metadata key="object_id" value="2"/></model_instance></plate></config>'
    )


def _file(tmp_path: Path, *, slice_info: str | None = None, object_slot: int | None = 2) -> Path:
    path = tmp_path / "project.3mf"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("3D/3dmodel.model", '<model><build><item objectid="2"/></build></model>')
        zf.writestr("Metadata/project_settings.config", json.dumps(PROJECT))
        if object_slot is not None:
            zf.writestr("Metadata/model_settings.config", _model_settings(object_slot))
        if slice_info is not None:
            zf.writestr("Metadata/slice_info.config", slice_info)
    return path


def _used(filaments: list[dict]) -> list[int]:
    return sorted(f["slot_id"] for f in filaments if f["used_in_plate"])


class TestASlicedProject:
    def test_the_dialogs_rows_follow_the_plates_objects_not_the_old_slice(self, tmp_path):
        """The object is on slot 2 now; the old slice's slots 1 and 3 are not the plate's."""
        plate = read_plate_filaments(_file(tmp_path, slice_info=SLICE_INFO), 1, full_slots=True)

        assert [f["slot_id"] for f in plate.filaments] == [1, 2, 3]
        assert _used(plate.filaments) == [2]
        assert plate.needs_preview is False

    def test_print_matching_keeps_what_the_slice_used(self, tmp_path):
        """Without ``full_slots`` the rows are the used-only list a print's AMS matching depends on."""
        plate = read_plate_filaments(_file(tmp_path, slice_info=SLICE_INFO), 1, full_slots=False)

        assert [(f["slot_id"], f["used_in_plate"]) for f in plate.filaments] == [(1, True), (3, True)]

    def test_without_objects_the_old_slice_still_answers(self, tmp_path):
        plate = read_plate_filaments(_file(tmp_path, slice_info=SLICE_INFO, object_slot=None), 1, full_slots=True)

        assert _used(plate.filaments) == [1, 3]


class TestAnUnslicedProject:
    def test_the_plates_objects_mark_the_rows(self, tmp_path):
        plate = read_plate_filaments(_file(tmp_path), 1, full_slots=True)

        assert _used(plate.filaments) == [2]
        assert plate.needs_preview is False

    def test_a_plate_the_file_does_not_describe_asks_a_preview(self, tmp_path):
        plate = read_plate_filaments(_file(tmp_path, object_slot=None), 1, full_slots=True)

        assert plate.needs_preview is True
        assert _used(plate.filaments) == [1, 2, 3], "every row stays open until the preview says"

    def test_no_plate_asks_no_preview(self, tmp_path):
        assert read_plate_filaments(_file(tmp_path, object_slot=None), None, full_slots=False).needs_preview is False


def test_the_settings_the_dialog_counts_with_come_along(tmp_path):
    plate = read_plate_filaments(_file(tmp_path), 1, full_slots=True)

    assert plate.object_slot_settings == [{"own": {"enable_support": "0"}, "parts": []}]
    assert plate.project_slot_settings["support_carry"] == {"enable_support": "1", "support_filament": "3"}
    assert plate.project_slot_settings["designer"]["support_filament"] == "3"


def test_a_preview_marks_what_it_used_and_an_empty_one_marks_every_row():
    rows = [{"slot_id": 1}, {"slot_id": 2}]

    mark_used(rows, {2})
    assert _used(rows) == [2]
    mark_used(rows, set())
    assert _used(rows) == [1, 2]


def test_the_second_half_sorts_the_rows(tmp_path):
    rows = [{"slot_id": 3}, {"slot_id": 1}]

    assert finish_plate_filaments(_file(tmp_path), rows, 1, 1) is None
    assert [f["slot_id"] for f in rows] == [1, 3]
