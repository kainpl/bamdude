"""The Slice dialog's mix preview, and a broken mix refused at the slice door (G01·Н §9, §11).

The preview walks the slice's preparation for its path and stops before the
nozzle plan: no printer state, no CLI. Its answer is per sliced plate – the
mixes the plate prints with the colour of the path, the broken-mix check, the
sublayer value and the variable layer height. The slice doors of the library
and the archive ask it before a job is queued and refuse 422 with a JSON body.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import pytest

from backend.app.services.mix_colour import mix_colour
from backend.tests._fixtures.mixed_3mf import MixSpec, build, project_settings
from backend.tests.integration.test_slice_nozzle_plan_route import Sidecar, slicer_patched
from backend.tests.unit.services.test_slice_nozzle_plan_build import Manager

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

COLOURS = ["#0086D6", "#EC008C", "#965E9E"]
BODY = {
    "printer_preset": {"source": "local", "id": "1"},
    "process_preset": {"source": "local", "id": "2"},
    "filament_presets": [{"source": "local", "id": "3"}, {"source": "local", "id": "4"}],
    "filament_colours": ["#0090DA", "#E24585"],
    "plate": 1,
}


def mix_source(*, components: str = "1,2", objects=None, plates=None, extra=None) -> bytes:
    """Two physical PLA slots and mix 3 (20/80); plate 1 prints the mix."""
    project = project_settings(
        slots=3,
        mixes=[MixSpec(slot=3, components=components, ratios="0.2000,0.8000")],
        colours=COLOURS,
        extra={"printer_model": "Bambu Lab H2D", **(extra or {})},
    )
    return build(project=project, objects=objects or {1: 3}, plates=plates)


@pytest.fixture
def base_dir(monkeypatch, tmp_path):
    from backend.app.core.config import settings

    monkeypatch.setattr(settings, "base_dir", tmp_path)
    (tmp_path / "library").mkdir()
    return tmp_path


async def library_file(db, base_dir, source: bytes):
    from backend.app.models.library import LibraryFile

    path = base_dir / "library" / "m.3mf"
    path.write_bytes(source)
    row = LibraryFile(filename="m.3mf", file_path="library/m.3mf", file_type="3mf", file_size=path.stat().st_size)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


async def test_preview_needs_no_printers_read(async_client, db_session, base_dir):
    from backend.tests.integration.test_workshop_library_rights import _jwt, _user

    lib = await library_file(db_session, base_dir, mix_source())
    await _user(db_session, "slicer_only", ["library:upload", "library:read_all"])
    headers = await _jwt("slicer_only")
    async_client.headers.pop("Authorization", None)
    with slicer_patched(Sidecar()):
        response = await async_client.post(f"/api/v1/library/files/{lib.id}/slice-mixes", json=BODY, headers=headers)
    assert response.status_code == 200, response.text
    [plate] = response.json()["plates"]
    [mix] = plate["mixes"]
    assert (mix["slot"], mix["components"], mix["broken"]) == (3, [1, 2], None)
    assert mix["colour"] == mix_colour(["#0090DA", "#E24585"], [0.2, 0.8])
    assert plate["variable_layer_height"] is False


async def test_preview_answers_as_designed(async_client, db_session, base_dir):
    lib = await library_file(db_session, base_dir, mix_source(extra={"enable_mixed_color_sublayer": "1"}))
    body = {**BODY, "use_embedded_settings": True, "mix_edits": [{"slot": 3, "ratios": [50, 50]}]}
    with slicer_patched(Sidecar()):
        response = await async_client.post(f"/api/v1/library/files/{lib.id}/slice-mixes", json=body)
    assert response.status_code == 200, response.text
    [plate] = response.json()["plates"]
    [mix] = plate["mixes"]
    assert mix["ratios"] == [0.5, 0.5]
    assert mix["colour"] == mix_colour(COLOURS[:2], [0.5, 0.5])
    assert plate["sublayer"] is True


async def test_preview_answers_every_plate_of_slice_all(async_client, db_session, base_dir):
    source = mix_source(objects={1: 3, 2: 1}, plates={1: [1], 2: [2]})
    lib = await library_file(db_session, base_dir, source)
    with slicer_patched(Sidecar()):
        response = await async_client.post(f"/api/v1/library/files/{lib.id}/slice-mixes", json={**BODY, "plate": 0})
    assert response.status_code == 200, response.text
    plates = {plate["plate"]: [mix["slot"] for mix in plate["mixes"]] for plate in response.json()["plates"]}
    assert plates == {1: [3], 2: []}


async def test_an_empty_plate_prints_no_mix_in_the_preview(async_client, db_session, base_dir):
    """A plate with no object prints nothing: a broken mix no object prints is not judged there, on one plate
    or on all, so the preview does not hold the slice for it – nor does the door, which refuses from the
    same facts (``refuse_mix_problems``) (review r4, F1)."""
    lib = await library_file(db_session, base_dir, mix_source(components="1,9", objects={1: 1}, plates={1: [1], 2: []}))
    with slicer_patched(Sidecar()):
        for plate, expected in ((0, {1: [], 2: []}), (2, {2: []})):
            response = await async_client.post(
                f"/api/v1/library/files/{lib.id}/slice-mixes", json={**BODY, "plate": plate}
            )
            assert response.status_code == 200, response.text
            plates = {entry["plate"]: [mix["slot"] for mix in entry["mixes"]] for entry in response.json()["plates"]}
            assert plates == expected


async def test_preview_calls_no_cli(async_client, db_session, base_dir):
    lib = await library_file(db_session, base_dir, mix_source())
    sidecar = Sidecar()
    sidecar.remap_filaments = AsyncMock()
    with slicer_patched(sidecar):
        response = await async_client.post(f"/api/v1/library/files/{lib.id}/slice-mixes", json=BODY)
    assert response.status_code == 200, response.text
    assert sidecar.calls == [] and sidecar.embedded == []
    sidecar.remap_filaments.assert_not_awaited()


async def test_preview_reads_no_printer_state(async_client, db_session, base_dir):
    lib = await library_file(db_session, base_dir, mix_source())
    plan = AsyncMock()
    with slicer_patched(Sidecar()), patch("backend.app.services.slice_nozzle_plan.build_plan", new=plan):
        response = await async_client.post(f"/api/v1/library/files/{lib.id}/slice-mixes", json=BODY)
    assert response.status_code == 200, response.text
    plan.assert_not_awaited()


async def test_preview_names_a_broken_mix(async_client, db_session, base_dir):
    lib = await library_file(db_session, base_dir, mix_source(components="1,9"))
    with slicer_patched(Sidecar()):
        response = await async_client.post(f"/api/v1/library/files/{lib.id}/slice-mixes", json=BODY)
    assert response.status_code == 200, response.text
    assert response.json()["plates"][0]["mixes"][0]["broken"] == "component_missing"


async def test_door_refuses_broken_mix_before_queueing(
    async_client, db_session, base_dir, archive_factory, printer_factory
):
    from backend.app.services.slice_dispatch import slice_dispatch

    lib = await library_file(db_session, base_dir, mix_source(components="1,9"))
    printer = await printer_factory(name="h2d", model="H2D")
    (base_dir / "a.3mf").write_bytes(mix_source(components="1,9"))
    archive = await archive_factory(printer.id, filename="a.3mf", file_path="a.3mf")
    before = len(slice_dispatch._jobs)
    with slicer_patched(Sidecar(), Manager()):
        for url in (f"/api/v1/library/files/{lib.id}/slice", f"/api/v1/archives/{archive.id}/slice"):
            response = await async_client.post(url, json=BODY)
            assert response.status_code == 422, (url, response.text)
            detail = response.json()["detail"]
            assert (detail["error"], detail["slot"], detail["reason"]) == (
                "mixed_filament_broken",
                3,
                "component_missing",
            )
            assert "slot 3" in detail["message"]
    assert len(slice_dispatch._jobs) == before


async def test_door_refuses_a_physical_slot_after_a_mix(async_client, db_session, base_dir):
    project = project_settings(
        slots=3,
        mixes=[MixSpec(slot=2, components="1,3", ratios="0.5000,0.5000")],
        extra={"printer_model": "Bambu Lab H2D"},
    )
    lib = await library_file(db_session, base_dir, build(project=project, objects={1: 2}))
    with slicer_patched(Sidecar(), Manager()):
        response = await async_client.post(f"/api/v1/library/files/{lib.id}/slice", json=BODY)
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["error"] == "mixed_filament_order"


async def test_plan_preview_still_answers(async_client, db_session, base_dir):
    lib = await library_file(db_session, base_dir, mix_source())
    with slicer_patched(Sidecar(), Manager()):
        response = await async_client.post(f"/api/v1/library/files/{lib.id}/slice-plan", json=BODY)
    assert response.status_code == 200, response.text
    assert response.json()["refusal"] is None
    assert [f["index"] for f in response.json()["filaments"]] == [1, 2]


async def test_archive_preview_answers(async_client, db_session, base_dir, archive_factory, printer_factory):
    printer = await printer_factory(name="h2d", model="H2D")
    (base_dir / "a.3mf").write_bytes(mix_source())
    archive = await archive_factory(printer.id, filename="a.3mf", file_path="a.3mf")
    with slicer_patched(Sidecar()):
        response = await async_client.post(f"/api/v1/archives/{archive.id}/slice-mixes", json=BODY)
    assert response.status_code == 200, response.text
    assert json.dumps(response.json()["plates"][0]["mixes"][0]["slot"]) == "3"


async def test_preview_refusal_of_a_mix_carries_its_code_and_facts(async_client, db_session, base_dir):
    """The dialog says a mix's refusal again with the number it shows (§10), so the preview hands it the code
    and the facts beside the sentence, which names the slot in the file."""
    lib = await library_file(db_session, base_dir, mix_source())
    body = {**BODY, "mix_edits": [{"slot": 3, "ratios": [5, 95]}]}
    with slicer_patched(Sidecar()):
        response = await async_client.post(f"/api/v1/library/files/{lib.id}/slice-mixes", json=body)
    assert response.status_code == 200, response.text
    answer = response.json()
    assert answer["refusal_code"] == "mixed_filament_edit_invalid"
    assert answer["refusal_facts"] == {"slot": 3, "field": "ratios"}
    assert "3" in answer["refusal"]


async def test_preview_refusal_of_the_order_carries_its_code(async_client, db_session, base_dir):
    project = project_settings(
        slots=3,
        mixes=[MixSpec(slot=2, components="1,3", ratios="0.5000,0.5000")],
        extra={"printer_model": "Bambu Lab H2D"},
    )
    lib = await library_file(db_session, base_dir, build(project=project, objects={1: 2}))
    with slicer_patched(Sidecar()):
        response = await async_client.post(f"/api/v1/library/files/{lib.id}/slice-mixes", json=BODY)
    assert response.status_code == 200, response.text
    assert (response.json()["refusal_code"], response.json()["refusal_facts"]) == ("mixed_filament_order", {})


async def test_preview_refusal_of_anything_else_has_no_code(async_client, db_session, base_dir):
    lib = await library_file(db_session, base_dir, mix_source())
    # An added filament the request names no profile for: a plain sentence, no mix of the file in it.
    body = {**BODY, "added_slots": 1}
    with slicer_patched(Sidecar()):
        response = await async_client.post(f"/api/v1/library/files/{lib.id}/slice-mixes", json=body)
    assert response.status_code == 200, response.text
    answer = response.json()
    assert answer["refusal"] and answer["refusal_code"] is None and answer["refusal_facts"] == {}
