"""What the slice dialog learns of a printer profile's extruders and of a file's plates (G01·П1 §11).

``GET /slicer/preset-values?slot=printer`` already flattens the picked printer profile on the slice's
sidecar; it now also says what the nozzle plan's profile reader (§5) reads there: how many extruders,
on which side each one sits, the flow classes each has a variant for and its default, and whether
one of them is a rack. A profile the reader cannot read says nothing (``extruders: null``).

The plate lists of a library file and of an archive mark each plate that keeps its own (Manual)
filament map, so the dialog can say before its first preview that a map sent for every plate
overrides it.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.app.services import slicer_api
from backend.tests.integration.test_slice_nozzle_plan_route import source_3mf
from backend.tests.unit.services.test_slice_nozzle_plan_flow import (
    H2C_VALUES,
    H2D_VALUES,
    H3C_VALUES,
    X2D_VALUES,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


async def _values(async_client, db_session, values: dict, *, slot="printer") -> dict:
    from backend.app.api.routes import slicer_presets
    from backend.app.api.routes.settings import set_setting
    from backend.app.services.slicer_api import ResolvedProfile

    await set_setting(db_session, "preferred_slicer", "bambu_studio")
    await set_setting(db_session, "bambu_studio_api_url", "http://bambu-sidecar:3001")
    await db_session.commit()

    def service(*_args, **_kwargs):
        svc = MagicMock()
        svc.resolve_profile = AsyncMock(return_value=ResolvedProfile(values, "ok"))
        svc.close = AsyncMock()
        return svc

    async def preset(_db, _user, ref, _slot, **_kwargs) -> str:
        return json.dumps({"name": ref.id, "inherits": ref.id, "from": "system"})

    with (
        patch.object(slicer_presets, "resolve_preset_ref", new=AsyncMock(side_effect=preset)),
        patch.object(slicer_api, "SlicerApiService", side_effect=service),
    ):
        r = await async_client.get(
            "/api/v1/slicer/preset-values", params={"source": "standard", "id": "Bambu Lab H2D 0.4", "slot": slot}
        )
    assert r.status_code == 200, r.text
    return r.json()


class TestTheProfilesExtruders:
    async def test_h2d_has_a_left_and_a_right_extruder(self, async_client, db_session):
        body = await _values(async_client, db_session, H2D_VALUES)
        assert body["extruders"] == {
            "count": 2,
            "sides": [
                {
                    "extruder": 1,
                    "side": "left",
                    "classes": ["Standard", "High Flow", "E3D High Flow"],
                    "default": "Standard",
                },
                {
                    "extruder": 2,
                    "side": "right",
                    "classes": ["Standard", "High Flow", "TPU High Flow", "E3D High Flow"],
                    "default": "Standard",
                },
            ],
            "rack": False,
            "direct_rack": False,
        }
        assert body["values"] == H2D_VALUES

    async def test_x2d_offers_its_bowden_extruders_classes(self, async_client, db_session):
        body = await _values(async_client, db_session, X2D_VALUES)
        assert body["extruders"]["sides"][1]["classes"] == ["Standard", "High Flow", "E3D High Flow"]

    async def test_h2c_names_its_rack(self, async_client, db_session):
        body = await _values(async_client, db_session, H2C_VALUES)
        assert [s["side"] for s in body["extruders"]["sides"]] == ["left", "rack"]
        assert (body["extruders"]["rack"], body["extruders"]["direct_rack"]) == (True, False)

    async def test_h3c_is_a_direct_rack(self, async_client, db_session):
        body = await _values(async_client, db_session, H3C_VALUES)
        extruders = body["extruders"]
        assert extruders["count"] == 1 and [s["side"] for s in extruders["sides"]] == ["rack"]
        assert extruders["sides"][0]["classes"] == ["Standard", "High Flow", "TPU285"]
        assert (extruders["rack"], extruders["direct_rack"]) == (True, True)

    async def test_a_single_extruder_is_single(self, async_client, db_session):
        body = await _values(async_client, db_session, {"nozzle_diameter": ["0.4"], "printer_model": "Bambu Lab P1S"})
        assert [s["side"] for s in body["extruders"]["sides"]] == ["single"]

    async def test_a_profile_the_reader_cannot_read_says_nothing(self, async_client, db_session):
        body = await _values(async_client, db_session, {"wall_loops": "3"})
        assert body["extruders"] is None

    async def test_a_process_preset_has_no_extruders(self, async_client, db_session):
        body = await _values(async_client, db_session, {"wall_loops": "3"}, slot="process")
        assert "extruders" not in body


@pytest.fixture
def base_dir(monkeypatch, tmp_path):
    from backend.app.core.config import settings

    monkeypatch.setattr(settings, "base_dir", tmp_path)
    (tmp_path / "library").mkdir()
    return tmp_path


CACHED = [{"index": 1, "name": "", "has_thumbnail": False}, {"index": 2, "name": "", "has_thumbnail": False}]


async def _library_file(db, base_dir, content: bytes, *, metadata=None):
    from backend.app.models.library import LibraryFile

    path = base_dir / "library" / "m.3mf"
    path.write_bytes(content)
    row = LibraryFile(
        filename="m.3mf",
        file_path="library/m.3mf",
        file_type="3mf",
        file_size=path.stat().st_size,
        file_metadata=metadata,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


class TestThePlatesSayWhichKeepTheirOwnMap:
    async def test_a_library_files_manual_plate(self, async_client, db_session, base_dir):
        row = await _library_file(
            db_session, base_dir, source_3mf(plates={1: None, 2: "2 1"}, filaments=2), metadata={"plates": CACHED}
        )
        plates = (await async_client.get(f"/api/v1/library/files/{row.id}/plates")).json()["plates"]
        assert [p["manual_filament_map"] for p in plates] == [False, True]

    async def test_a_library_file_read_without_its_cache(self, async_client, db_session, base_dir):
        from backend.app.services import archive as archive_service

        row = await _library_file(db_session, base_dir, source_3mf(plates={1: None, 2: "2 1"}, filaments=2))
        with patch.object(archive_service, "parse_plates_from_3mf", return_value=[dict(p) for p in CACHED]):
            plates = (await async_client.get(f"/api/v1/library/files/{row.id}/plates")).json()["plates"]
        assert [p["manual_filament_map"] for p in plates] == [False, True]

    async def test_an_unreadable_file_keeps_no_map(self, async_client, db_session, base_dir):
        row = await _library_file(db_session, base_dir, b"not a zip", metadata={"plates": CACHED})
        response = await async_client.get(f"/api/v1/library/files/{row.id}/plates")
        assert response.status_code == 200
        assert [p["manual_filament_map"] for p in response.json()["plates"]] == [False, False]

    async def test_an_archives_manual_plate(self, async_client, base_dir, printer_factory, archive_factory):
        printer = await printer_factory(name="P", model="H2D")
        (base_dir / "a.3mf").write_bytes(source_3mf(plates={1: "1 2", 2: None}, filaments=2))
        archive = await archive_factory(printer.id, filename="a.3mf", file_path="a.3mf", extra_data={"plates": CACHED})
        plates = (await async_client.get(f"/api/v1/archives/{archive.id}/plates")).json()["plates"]
        assert [p["manual_filament_map"] for p in plates] == [True, False]

    async def test_an_archive_read_without_its_cache(self, async_client, base_dir, printer_factory, archive_factory):
        from backend.app.services import archive as archive_service

        printer = await printer_factory(name="P", model="H2D")
        (base_dir / "a.3mf").write_bytes(source_3mf(plates={1: "1 2", 2: None}, filaments=2))
        archive = await archive_factory(printer.id, filename="a.3mf", file_path="a.3mf")
        with patch.object(archive_service, "parse_plates_from_3mf", return_value=[dict(p) for p in CACHED]):
            plates = (await async_client.get(f"/api/v1/archives/{archive.id}/plates")).json()["plates"]
        assert [p["manual_filament_map"] for p in plates] == [True, False]
