"""The plate and filament-requirement answers list a plate's mixes apart (G01·Н spec §8).

Library, archive and a printer's file alike: ``mixed_filaments`` per plate,
never a filament row; the Slice dialog's requirements (``full_slots``) also
carry the project's mixes, the physical slot count, the order check and the
variable layer height.
"""

from __future__ import annotations

import pytest

from backend.app.api.routes import library as library_routes, printers as printers_route
from backend.app.models.library import LibraryFile
from backend.app.models.printer import Printer
from backend.tests._fixtures.mixed_3mf import MixSpec, SlicedPlate, build, project_settings

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


def _two_plates() -> bytes:
    """Plate 1 prints slot 1 only; plate 2 prints mix 3 of slots 1 and 2."""
    return build(
        project=project_settings(
            slots=3,
            mixes=[MixSpec(slot=3, components="1,2", ratios="0.2,0.8")],
            colours=["#00AEEF", "#EC008C", "#7F57BD"],
        ),
        sliced=[
            SlicedPlate(index=1, filaments=[(1, 2.0)]),
            SlicedPlate(index=2, filaments=[(1, 0.7), (2, 2.9)], mixes=[(3, "PLA", "#7F57BD", "1,2")]),
        ],
    )


async def _library_file(db_session, tmp_path, monkeypatch, content: bytes, metadata: dict | None = None):
    monkeypatch.setattr(library_routes.app_settings, "base_dir", tmp_path)
    (tmp_path / "library").mkdir(exist_ok=True)
    (tmp_path / "library" / "mix.3mf").write_bytes(content)
    row = LibraryFile(
        filename="mix.3mf",
        file_path="library/mix.3mf",
        file_type="3mf",
        file_size=len(content),
        file_metadata=metadata,
    )
    db_session.add(row)
    await db_session.commit()
    await db_session.refresh(row)
    return row


def _by_index(body: dict) -> dict[int, list[int]]:
    return {plate["index"]: [mix["slot"] for mix in plate["mixed_filaments"]] for plate in body["plates"]}


async def test_library_plates_list_each_plates_mixes(async_client, db_session, tmp_path, monkeypatch):
    row = await _library_file(db_session, tmp_path, monkeypatch, _two_plates())
    response = await async_client.get(f"/api/v1/library/files/{row.id}/plates")
    assert response.status_code == 200, response.text
    assert _by_index(response.json()) == {1: [], 2: [3]}


async def test_library_cached_plates_get_their_mixes_too(async_client, db_session, tmp_path, monkeypatch):
    cached = [{"index": 1, "has_thumbnail": False, "filaments": []}, {"index": 2, "has_thumbnail": False}]
    row = await _library_file(db_session, tmp_path, monkeypatch, _two_plates(), metadata={"plates": cached})
    response = await async_client.get(f"/api/v1/library/files/{row.id}/plates")
    assert response.status_code == 200, response.text
    assert _by_index(response.json()) == {1: [], 2: [3]}


async def test_library_requirements_answer_the_mixes(async_client, db_session, tmp_path, monkeypatch):
    row = await _library_file(db_session, tmp_path, monkeypatch, _two_plates())

    printing = await async_client.get(f"/api/v1/library/files/{row.id}/filament-requirements?plate_id=2")
    assert printing.status_code == 200, printing.text
    body = printing.json()
    assert [f["slot_id"] for f in body["filaments"]] == [1, 2]
    assert [mix["slot"] for mix in body["mixed_filaments"]] == [3]
    assert "project_mixes" not in body

    slicing = await async_client.get(f"/api/v1/library/files/{row.id}/filament-requirements?plate_id=2&full_slots=true")
    assert slicing.status_code == 200, slicing.text
    body = slicing.json()
    assert [mix["slot"] for mix in body["project_mixes"]] == [3]
    assert body["physical_slots"] == 2
    assert body["mixes_follow_physical"] is True
    assert body["variable_layer_height"] is False


async def test_slice_dialog_requirements_open_a_geometry_mixs_filaments(
    async_client, db_session, tmp_path, monkeypatch
):
    """An object on mix 4 of slots 2 and 3: the Slice dialog's rows 2 and 3 are the plate's, row 1 is not."""
    content = build(project=project_settings(slots=4, mixes=[MixSpec(slot=4, components="2,3")]), objects={1: 4})
    row = await _library_file(db_session, tmp_path, monkeypatch, content)
    response = await async_client.get(
        f"/api/v1/library/files/{row.id}/filament-requirements?plate_id=1&full_slots=true"
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert [(f["slot_id"], f["used_in_plate"]) for f in body["filaments"]] == [(1, False), (2, True), (3, True)]
    assert [mix["slot"] for mix in body["mixed_filaments"]] == [4]
    assert body["model_mixes"] == {"1": [4]}

    printing = await async_client.get(f"/api/v1/library/files/{row.id}/filament-requirements?plate_id=1")
    assert printing.status_code == 200, printing.text
    assert "model_mixes" not in printing.json()


async def test_archive_plates_and_requirements_list_mixes(
    async_client, archive_factory, printer_factory, monkeypatch, tmp_path
):
    from backend.app.core.config import settings

    monkeypatch.setattr(settings, "base_dir", tmp_path)
    (tmp_path / "mix.3mf").write_bytes(_two_plates())
    printer = await printer_factory()
    archive = await archive_factory(printer.id, filename="mix.3mf", file_path="mix.3mf")

    plates = await async_client.get(f"/api/v1/archives/{archive.id}/plates")
    assert plates.status_code == 200, plates.text
    assert _by_index(plates.json()) == {1: [], 2: [3]}

    requirements = await async_client.get(f"/api/v1/archives/{archive.id}/filament-requirements?plate_id=1")
    assert requirements.status_code == 200, requirements.text
    assert requirements.json()["mixed_filaments"] == []


class _Transport:
    def __init__(self, data: bytes):
        self.data = data

    async def read_bytes(self, path: str):
        return self.data


async def test_printer_file_plates_list_mixes(committing_client, db_session, monkeypatch):
    monkeypatch.setattr(printers_route, "transport_for", lambda printer, storage: _Transport(_two_plates()))
    monkeypatch.setattr(printers_route, "_resolve_storage", lambda storage, model, status: "internal")
    monkeypatch.setattr(printers_route, "_plates_cache", {})
    printer = Printer(name="p", ip_address="10.0.0.1", access_code="00000000", serial_number="MIXES1", model="X1C")
    db_session.add(printer)
    await db_session.commit()

    response = await committing_client.get(f"/api/v1/printers/{printer.id}/files/plates?path=/cache/mix.3mf")
    assert response.status_code == 200, response.text
    assert _by_index(response.json()) == {1: [], 2: [3]}
