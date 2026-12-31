"""What stands on the plates of a 3MF (spec drukarmy-files, §2 «Що в ньому»)."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from backend.app.services.library_file_preparation import Held, plate_objects, prepare_file
from backend.app.services.product_composition import plate_key_counts
from backend.tests.fixtures.part_render_3mf import write_3mf

PLAIN = b"G1 X1 Y1\n"  # no object marks: a plate holds what its settings name


def project(
    path: Path,
    plates: list[list[str]],
    *,
    beside: tuple[str, ...] = (),
    off: tuple[str, ...] = (),
    settings: dict | None = None,
) -> Path:
    """An unsliced project as Bambu Studio writes it. ``plates`` – object names, one per instance; ``beside`` stands
    on no plate; ``off`` – names whose every instance is switched off; ``settings`` – the project's own."""
    names = [*dict.fromkeys(name for plate in plates for name in plate), *beside]
    number = {name: place + 1 for place, name in enumerate(names)}
    seen: dict[str, int] = {}
    listed = []
    for place, plate in enumerate(plates, 1):
        instances = ""
        for name in plate:
            instance = seen[name] = seen.get(name, -1) + 1
            instances += (
                f'<model_instance><metadata key="object_id" value="{number[name]}"/>'
                f'<metadata key="instance_id" value="{instance}"/><metadata key="identify_id" value="9{instance}"/>'
                "</model_instance>"
            )
        listed.append(f'<plate><metadata key="plater_id" value="{place}"/>{instances}</plate>')
    objects = "".join(f'<object id="{number[n]}"><metadata key="name" value="{n}"/></object>' for n in names)
    items = "".join(
        f'<item objectid="{number[name]}" p:UUID="0" transform="1 0 0" printable="{0 if name in off else 1}"/>'
        for name in names
        for _ in range(max(1, seen.get(name, 0) + 1))
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("3D/3dmodel.model", f"<model><resources/><build p:UUID='1'>{items}</build></model>")
        archive.writestr("Metadata/model_settings.config", f"<config>{objects}{''.join(listed)}</config>")
        archive.writestr("Metadata/project_settings.config", json.dumps(settings or {}))
        for place in range(1, len(plates) + 1):
            archive.writestr(f"Metadata/plate_{place}.png", b"")
    return path


def told(path: Path) -> dict[str, int] | None:
    held = plate_objects(path)
    return None if held is None else {entry.key: entry.copies for entry in held}


def test_two_plates_add_up(tmp_path):
    path = project(tmp_path / "set.3mf", [["Кришка.stl", "корпус.stl"], ["Кришка.stl_2", "Кришка.stl_3"]])
    assert plate_objects(path) == [Held("кришка.stl", "Кришка.stl", 3), Held("корпус.stl", "корпус.stl", 1)]


def test_copies_of_one_object_are_copies(tmp_path):
    assert told(project(tmp_path / "a.3mf", [["lid", "lid", "lid"], ["lid"]])) == {"lid": 4}


def test_off_the_plates_or_not_printable_is_not_there(tmp_path):
    path = project(tmp_path / "a.3mf", [["lid", "brim"]], beside=("spare",), off=("brim",))
    assert told(path) == {"lid": 1}


def test_a_sliced_3mf_is_read_by_its_plates(tmp_path):
    path = write_3mf(
        tmp_path / "sliced.3mf",
        {1: PLAIN, 2: PLAIN},
        objects={1: {1: "lid.stl", 2: "lid.stl_2"}, 2: {3: "lid.stl"}},
    )
    assert told(path) == {"lid.stl": 3}


def test_nothing_on_the_plates_is_nothing(tmp_path):
    assert plate_objects(project(tmp_path / "empty.3mf", [[]])) == []


def test_no_plates_a_broken_file_and_no_3mf(tmp_path):
    plain = tmp_path / "plain.3mf"
    with zipfile.ZipFile(plain, "w") as archive:
        archive.writestr("3D/3dmodel.model", '<model><build><item objectid="1"/></build></model>')
    broken = tmp_path / "broken.3mf"
    broken.write_bytes(project(tmp_path / "whole.3mf", [["lid"]]).read_bytes()[:200])
    bad = tmp_path / "bad.3mf"
    with zipfile.ZipFile(bad, "w") as archive:
        archive.writestr("Metadata/model_settings.config", "<config><plate>")
    text = tmp_path / "note.3mf"
    text.write_text("hello")
    assert [plate_objects(path) for path in (plain, broken, bad, text)] == [None] * 4


def test_an_object_without_a_name_cannot_be_told(tmp_path):
    path = tmp_path / "nameless.3mf"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Metadata/model_settings.config",
            '<config><object id="1"/><plate><metadata key="plater_id" value="1"/>'
            '<model_instance><metadata key="object_id" value="1"/></model_instance></plate></config>',
        )
    assert plate_objects(path) is None


def test_a_disk_that_does_not_answer_is_said(tmp_path):
    with pytest.raises(OSError):
        plate_objects(tmp_path / "away.3mf")


@pytest.mark.parametrize("plate", [["lid_1", "lid_2", "Body"], ["v2_bracket_3"], ["a (2)", "a"], ["x.STL 3"]])
def test_the_copies_of_a_plate_are_named_as_a_print_names_them(tmp_path, plate):
    """The part's key is the one its sliced copy will be counted by."""
    sliced = write_3mf(tmp_path / "s.3mf", {1: PLAIN}, objects={1: dict(enumerate(plate, 1))})
    counts, _ = plate_key_counts(prepare_file(sliced, root=tmp_path).metadata, 0)
    assert told(project(tmp_path / "p.3mf", [plate])) == dict(counts)
