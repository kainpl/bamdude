"""The slice dialog previews the nozzle plan the slice will send (G01·П1 §11).

The preview asks the same plan as the slice, with the same body, the same rights and the
same file; a refusal of the plan is said in the reader's language with a 200, a door's
refusal is the door's.
"""

from __future__ import annotations

import pytest

from backend.app.services.slice_nozzle_plan import SIDECAR_OUTDATED_REFUSAL
from backend.app.services.slicer_api import SidecarVersion
from backend.tests.integration.test_slice_nozzle_plan_route import (
    RIGHT_SPOOL,
    Sidecar,
    run,
    slice_request,
    slicer_patched,
    source_3mf,
)
from backend.tests.unit.services.test_slice_nozzle_plan_build import Manager

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

BODY = {
    "printer_preset": {"source": "local", "id": "1"},
    "process_preset": {"source": "local", "id": "2"},
    "filament_presets": [{"source": "local", "id": "3"}],
    "filament_colours": ["#FF0000"],
    "plate": 1,
}


@pytest.fixture
def base_dir(monkeypatch, tmp_path):
    from backend.app.core.config import settings

    monkeypatch.setattr(settings, "base_dir", tmp_path)
    (tmp_path / "library").mkdir()
    return tmp_path


async def library_file(db, base_dir, *, owner_id=None, source=None):
    from backend.app.models.library import LibraryFile

    path = base_dir / "library" / "m.3mf"
    path.write_bytes(source if source is not None else source_3mf())
    row = LibraryFile(
        filename="m.3mf",
        file_path="library/m.3mf",
        file_type="3mf",
        file_size=path.stat().st_size,
        created_by_id=owner_id,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


@pytest.fixture
async def two_printers(printer_factory):
    """#1 is on and holds no red PLA; #2 is off, its state known, with red PLA on the right."""
    first = await printer_factory(name="first", model="H2D")
    second = await printer_factory(name="second", model="H2D")
    manager = Manager()
    manager.add(first.id, right=(0.4, "high_flow"))
    manager.add(second.id, right=(0.4, "high_flow"), sources=[RIGHT_SPOOL], connected=False)
    return first, second, manager


#: No direct rack: no filament is cut for one of its hotends.
NO_RACK = {"hotend": None, "hotend_flow": None}


async def test_preview_names_what_the_slice_sends(async_client, db_session, base_dir, two_printers):
    first, _second, manager = two_printers
    lib = await library_file(db_session, base_dir)
    with slicer_patched(Sidecar(), manager):
        response = await async_client.post(f"/api/v1/library/files/{lib.id}/slice-plan", json=BODY)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["refusal"] is None
    # The spool decided and a retry without a map is allowed: a typed setting goes to any side.
    assert preview["filaments"] == [{"index": 1, "side": 2, "reason": "spool", "sides": None, **NO_RACK}]
    assert preview["extruders"] == [
        {
            "extruder": 1,
            "side": "left",
            "flow": "Standard",
            "source": "printer",
            "printer_id": first.id,
            "printer_name": "first",
        },
        {
            "extruder": 2,
            "side": "right",
            "flow": "High Flow",
            "source": "printer",
            "printer_id": first.id,
            "printer_name": "first",
        },
    ]
    assert preview["closed_sides"] == [] and preview["all_plates_note"] is False

    sidecar = Sidecar()
    await run(db_session, slice_request(plate=1), sidecar, manager=manager)
    [call] = sidecar.calls
    assert call["filament_map"] == [f["side"] for f in preview["filaments"]]
    assert call["nozzle_volume_type"] == [e["flow"] for e in preview["extruders"]]


async def test_an_arranged_all_plates_preview_plans_each_plate_as_the_slice(
    async_client, db_session, base_dir, two_printers
):
    # An X1C project on an H2D is arranged, so all plates slice one by one, each by its own map.
    _first, _second, manager = two_printers
    source = source_3mf(model="Bambu Lab X1 Carbon", plates={1: "2", 2: "1"})
    lib = await library_file(db_session, base_dir, source=source)
    with slicer_patched(Sidecar(), manager):
        response = await async_client.post(f"/api/v1/library/files/{lib.id}/slice-plan", json={**BODY, "plate": 0})
    assert response.status_code == 200, response.text
    preview = response.json()
    # Each plate its own map: a typed setting goes to the sides of all of them.
    assert preview["filaments"] == [{"index": 1, "side": None, "reason": "plate", "sides": [1, 2], **NO_RACK}]
    assert preview["all_plates_note"] is False

    sidecar = Sidecar()
    await run(db_session, slice_request(plate=0), sidecar, source=source, manager=manager)
    assert [(c["plate"], c["filament_map"]) for c in sidecar.calls] == [(1, [2]), (2, [1])]


async def test_a_key_reads_only_its_printers(async_client, db_session, base_dir, two_printers):
    from backend.tests.integration.test_workshop_library_rights import _key, _user

    _first, second, manager = two_printers
    owner = await _user(db_session, "key_owner", ["library:upload", "library:read_all", "printers:read"])
    raw = await _key(db_session, owner, can_manage_library=True, can_read_status=True, printer_ids=[second.id])
    lib = await library_file(db_session, base_dir)
    async_client.headers.pop("Authorization", None)
    with slicer_patched(Sidecar(), manager):
        response = await async_client.post(
            f"/api/v1/library/files/{lib.id}/slice-plan", json=BODY, headers={"X-API-Key": raw}
        )
    assert response.status_code == 200, response.text
    assert {e["printer_id"] for e in response.json()["extruders"]} == {second.id}


async def test_the_preview_needs_the_right_to_read_printers(
    async_client, db_session, base_dir, two_printers, archive_factory
):
    # The answer is printer facts (names, nozzles, where a spool sits), as /slicer/loaded-filaments'.
    from backend.tests.integration.test_workshop_library_rights import _jwt, _key, _user

    _first, second, manager = two_printers
    lib = await library_file(db_session, base_dir)
    (base_dir / "a.3mf").write_bytes(source_3mf())
    archive = await archive_factory(second.id, filename="a.3mf", file_path="a.3mf")
    await _user(db_session, "slicer_only", ["library:upload", "library:read_all", "archives:read"])
    owner = await _user(db_session, "key_owner", ["library:upload", "library:read_all", "printers:read"])
    raw = await _key(db_session, owner, can_manage_library=True, can_read_status=False)
    person = await _jwt("slicer_only")
    async_client.headers.pop("Authorization", None)
    with slicer_patched(Sidecar(), manager):
        for headers in (person, {"X-API-Key": raw}):
            for url in (f"/api/v1/library/files/{lib.id}/slice-plan", f"/api/v1/archives/{archive.id}/slice-plan"):
                response = await async_client.post(url, json=BODY, headers=headers)
                assert response.status_code == 403, (url, response.text)


async def test_old_sidecar_with_a_persons_side_is_a_refusal(async_client, db_session, base_dir, two_printers):
    *_, manager = two_printers
    lib = await library_file(db_session, base_dir)
    body = {**BODY, "filament_map": [2]}
    with slicer_patched(Sidecar(health=(True, SidecarVersion(1, 2))), manager):
        response = await async_client.post(f"/api/v1/library/files/{lib.id}/slice-plan", json=body)
        uk = await async_client.post(
            f"/api/v1/library/files/{lib.id}/slice-plan", json=body, headers={"X-BamDude-Language": "uk"}
        )
    assert response.status_code == 200 and response.json()["refusal"] == SIDECAR_OUTDATED_REFUSAL
    assert uk.status_code == 200 and uk.json()["refusal"].startswith("Сайдкар слайсера застарий")


async def test_a_file_the_caller_may_not_read_is_404(async_client, db_session, base_dir):
    from backend.tests.integration.test_workshop_library_rights import _jwt, _user

    other = await _user(db_session, "owner", ["library:upload", "library:read_own"])
    await _user(db_session, "reader", ["library:upload", "library:read_own", "printers:read"])
    lib = await library_file(db_session, base_dir, owner_id=other.id)
    response = await async_client.post(
        f"/api/v1/library/files/{lib.id}/slice-plan", json=BODY, headers=await _jwt("reader")
    )
    assert response.status_code == 404, response.text


async def test_a_slice_with_the_files_own_settings_previews_nothing(async_client, db_session, base_dir, two_printers):
    *_, manager = two_printers
    lib = await library_file(db_session, base_dir)
    with slicer_patched(Sidecar(), manager):
        response = await async_client.post(
            f"/api/v1/library/files/{lib.id}/slice-plan", json={**BODY, "use_embedded_settings": True}
        )
    assert response.status_code == 200, response.text
    assert response.json() == {
        "extruders": [],
        "filaments": [],
        "closed_sides": [],
        "all_plates_note": False,
        "refusal": None,
    }


async def test_a_door_refusal_stays_the_doors(async_client, db_session, base_dir):
    lib = await library_file(db_session, base_dir)
    response = await async_client.post(
        f"/api/v1/library/files/{lib.id}/slice-plan", json={**BODY, "filament_map": [1, 2]}
    )
    assert response.status_code == 422


async def test_archive_preview_plans_from_its_printer(
    async_client, db_session, base_dir, two_printers, archive_factory
):
    _first, second, manager = two_printers
    (base_dir / "a.3mf").write_bytes(source_3mf())
    archive = await archive_factory(second.id, filename="a.3mf", file_path="a.3mf")
    with slicer_patched(Sidecar(), manager):
        response = await async_client.post(f"/api/v1/archives/{archive.id}/slice-plan", json=BODY)
    assert response.status_code == 200, response.text
    assert {e["printer_id"] for e in response.json()["extruders"]} == {second.id}


async def test_an_h2cs_one_filament_shows_the_side_it_was_put_on():
    from types import SimpleNamespace

    from backend.app.api.routes.library import _plan_preview
    from backend.app.services.slice_nozzle_plan import MapDecision, profile_extruders
    from backend.tests.unit.services.test_slice_nozzle_plan_flow import H2C_VALUES

    decision = MapDecision((1, 2), frozenset({"spool"}), frozenset(), None, True, True, (), (None, "spool"))
    plan = SimpleNamespace(
        profile=profile_extruders(H2C_VALUES),
        flow=None,
        flow_sources=(),
        rack=None,
        printer_names={},
        maps={1: decision},
        explicit_flow=False,
    )
    preview = _plan_preview(plan)
    assert [(f.side, f.reason) for f in preview.filaments] == [(1, None), (2, "spool")]
    assert preview.closed_sides == [] and preview.all_plates_note is False


async def test_the_answer_takes_every_source_the_plan_names():
    from backend.app.schemas.slicer import SlicePlanExtruder

    for source in ("person", "printer", "rack", "project", "profile", "standard", "unread", "outdated", "none"):
        SlicePlanExtruder(extruder=1, side=None, flow="Standard", source=source)
