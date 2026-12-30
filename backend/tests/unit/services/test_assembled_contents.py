"""An assembled project says what is on its plates, though nothing sliced it yet (spec drukarmy-prepare §2)."""

from __future__ import annotations

import io
import zipfile

import pytest

from backend.app.services.library_file_preparation import prepare_file
from backend.app.services.product_composition import is_assembled, plate_instance_names, plate_key_counts
from backend.app.services.product_sync import wanted_plate_indices
from backend.tests.assembled_project import assembled_bytes

SETTINGS = "Metadata/model_settings.config"


@pytest.fixture
def read(tmp_path):
    def of(data: bytes) -> dict:
        path = tmp_path / "file.3mf"
        path.write_bytes(data)
        return prepare_file(path, root=tmp_path).metadata

    return of


def with_member(data: bytes, member: str, change) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(out, "w") as target:
        for info in source.infolist():
            content = source.read(info.filename)
            if info.filename == member and (content := change(content)) is None:
                continue
            target.writestr(info, content)
    return out.getvalue()


def test_a_project_of_two_plates_counts_both(read):
    meta = read(assembled_bytes([{"body.stl": 2, "lid.stl": 1}, {"body.stl": 1}]))
    assert meta["assembly_objects"] == {"body.stl": 3, "lid.stl": 1}
    assert meta["plates"] == [] and wanted_plate_indices(meta) == {0}
    assert plate_key_counts(meta, 0)[0] == {"body.stl": 3, "lid.stl": 1}
    assert plate_instance_names(meta, 1) == []
    assert is_assembled(meta)


def test_a_file_per_plate_counts_its_own_plate_only(read):
    whole = [{"body.stl": 4}, {"body.stl": 1, "lid.stl": 2}]
    each = [read(assembled_bytes([plate], whole_set=whole))["assembly_objects"] for plate in whole]
    assert each == [{"body.stl": 4}, {"body.stl": 1, "lid.stl": 2}]


def test_a_name_with_everything_in_it_is_the_name(read):
    name = 'Гак <20°> & "лівий" (2).stl'
    assert read(assembled_bytes([{name: 1}]))["assembly_objects"] == {name: 1}


def test_a_project_saved_in_a_slicer_stays_as_it_was(read):
    saved = with_member(assembled_bytes([{"body.stl": 2}]), "Metadata/platenest.json", lambda _content: None)
    meta = read(saved)
    assert "assembly_objects" not in meta and plate_instance_names(meta, 0) == [] and not is_assembled(meta)


@pytest.mark.parametrize(
    "damage",
    [lambda _content: None, lambda _content: b"<config><object", lambda _content: b"<config/>"],
    ids=["none", "broken", "empty"],
)
def test_a_damaged_list_is_no_list(read, damage):
    meta = read(with_member(assembled_bytes([{"body.stl": 2}]), SETTINGS, damage))
    assert meta["assembled"] is True and meta["assembly_objects"] == {} and plate_instance_names(meta, 0) == []


def test_an_instance_of_an_unknown_object_is_no_list(read):
    data = with_member(
        assembled_bytes([{"body.stl": 2}]), SETTINGS, lambda c: c.replace(b'<object id="4">', b'<object id="44">')
    )
    assert read(data)["assembly_objects"] == {}


def test_its_material_and_layer_are_known(read):
    meta = read(assembled_bytes([{"body.stl": 1}], material="PETG", layer="0.28"))
    assert (meta["filament_type"], meta["layer_height"]) == ("PETG", 0.28)


def test_a_sliced_copy_is_a_plate_like_any_other():
    meta = {"assembled": True, "assembly_objects": {"body.stl": 2}, "has_sliced_gcode": True}
    assert not is_assembled(meta)
    meta["plates"] = [{"index": 1, "printable_objects": {"1": "body.stl"}, "print_time_seconds": 60}]
    assert plate_instance_names(meta, 0) == ["body.stl"]
