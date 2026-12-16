"""The 3D and G-code previews draw the bed the file was prepared for (upstream #3813).

The viewers fell back to a 256 x 256 mm bed for a printer file, and the archive and
library capabilities read the bed with ``int()`` from the far corner only, so a bed with
decimal corners or an origin below 0 stayed 256. The plates answers now carry the file's
``build_volume``, read by the same helper as the capabilities.
"""

import io
import json
import zipfile
from pathlib import Path

import pytest
from httpx import AsyncClient

from backend.app.api.routes import library as library_routes, printers as printers_route
from backend.app.models.archive import PrintArchive
from backend.app.models.library import LibraryFile
from backend.app.models.printer import Printer
from backend.app.utils.threemf_tools import extract_build_volume_from_3mf
from backend.tests.integration.queue_test_database import test_engine  # noqa: F401

H2D_AREA = ["0x0", "350x0", "350x320", "0x320"]
H2D = {"x": 350.0, "y": 320.0, "z": 325.0}


def _sliced_3mf(*, area=H2D_AREA, height="325", plates=1) -> bytes:
    config: dict = {}
    if area is not None:
        config["printable_area"] = area
    if height is not None:
        config["printable_height"] = height
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for n in range(1, plates + 1):
            zf.writestr(f"Metadata/plate_{n}.gcode", "G28\n")
        zf.writestr(
            "Metadata/slice_info.config",
            "<config>"
            + "".join(f'<plate><metadata key="index" value="{n}"/></plate>' for n in range(1, plates + 1))
            + "</config>",
        )
        zf.writestr("Metadata/project_settings.config", json.dumps(config))
    return buf.getvalue()


def _volume(data: bytes):
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return extract_build_volume_from_3mf(zf)


class TestExtractBuildVolume:
    def test_the_h2d_bed(self):
        assert _volume(_sliced_3mf()) == H2D

    def test_corners_with_decimals(self):
        assert _volume(_sliced_3mf(area=["0x0", "325.5x0", "325.5x320.25", "0x320.25"])) == {
            "x": 325.5,
            "y": 320.25,
            "z": 325.0,
        }

    def test_a_missing_height_is_the_default(self):
        assert _volume(_sliced_3mf(height=None))["z"] == 256.0
        assert _volume(_sliced_3mf(height="junk"))["z"] == 256.0

    def test_a_height_given_as_a_list(self):
        assert _volume(_sliced_3mf(height=["300"]))["z"] == 300.0

    def test_an_area_that_does_not_start_at_0_0(self):
        assert _volume(_sliced_3mf(area=["-10x-10", "246x-10", "246x246", "-10x246"]))["x"] == 256.0

    # The last case: corners each finite, their span past a float – no bed, not an infinite one.
    @pytest.mark.parametrize(
        "area",
        [None, [], ["junk"], ["0x0"], "350x320", ["nanxnan", "0x0"], ["-1e308x0", "1e308x0", "1e308x1", "-1e308x1"]],
    )
    def test_no_area_keeps_the_default_bed_with_the_height(self, area):
        assert _volume(_sliced_3mf(area=area)) == {"x": 256.0, "y": 256.0, "z": 325.0}

    def test_neither_is_no_answer(self):
        assert _volume(_sliced_3mf(area=None, height=None)) is None

    def test_no_settings_is_no_answer(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("Metadata/plate_1.gcode", "G28\n")
        assert _volume(buf.getvalue()) is None

    def test_settings_that_are_not_an_object_are_no_answer(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("Metadata/project_settings.config", "[1, 2]")
        assert _volume(buf.getvalue()) is None


async def _library_file(db_session, tmp_path: Path, monkeypatch, content: bytes, name: str) -> LibraryFile:
    monkeypatch.setattr(library_routes.app_settings, "base_dir", tmp_path)
    (tmp_path / "library").mkdir(exist_ok=True)
    (tmp_path / "library" / name).write_bytes(content)
    row = LibraryFile(filename=name, file_path=f"library/{name}", file_type="3mf", file_size=len(content))
    db_session.add(row)
    await db_session.commit()
    await db_session.refresh(row)
    return row


@pytest.fixture
def _base_dir(monkeypatch, tmp_path):
    from backend.app.core.config import settings

    monkeypatch.setattr(settings, "base_dir", tmp_path)
    return tmp_path


@pytest.mark.asyncio
@pytest.mark.integration
class TestPlatesCarryTheBed:
    async def test_library_file(self, async_client: AsyncClient, db_session, tmp_path, monkeypatch):
        row = await _library_file(db_session, tmp_path, monkeypatch, _sliced_3mf(), "h2d.gcode.3mf")

        response = await async_client.get(f"/api/v1/library/files/{row.id}/plates")

        assert response.status_code == 200, response.text
        assert response.json()["build_volume"] == H2D

    async def test_library_file_with_cached_plates(self, async_client: AsyncClient, db_session, tmp_path, monkeypatch):
        """The fast path reads its plates from the row, and still the bed from the file."""
        row = await _library_file(db_session, tmp_path, monkeypatch, _sliced_3mf(plates=2), "cached.gcode.3mf")
        row.file_metadata = {"plates": [{"index": 1, "has_thumbnail": False}, {"index": 2, "has_thumbnail": False}]}
        await db_session.commit()

        response = await async_client.get(f"/api/v1/library/files/{row.id}/plates")

        assert [p["index"] for p in response.json()["plates"]] == [1, 2]
        assert response.json()["build_volume"] == H2D

    async def test_library_file_that_does_not_say(self, async_client: AsyncClient, db_session, tmp_path, monkeypatch):
        row = await _library_file(
            db_session, tmp_path, monkeypatch, _sliced_3mf(area=None, height=None), "plain.gcode.3mf"
        )

        response = await async_client.get(f"/api/v1/library/files/{row.id}/plates")

        assert response.json()["build_volume"] is None

    async def test_library_file_that_is_no_3mf(self, async_client: AsyncClient, db_session, tmp_path, monkeypatch):
        row = await _library_file(db_session, tmp_path, monkeypatch, b"G28\n", "part.gcode")

        response = await async_client.get(f"/api/v1/library/files/{row.id}/plates")

        assert response.json()["build_volume"] is None

    async def test_archive(self, async_client: AsyncClient, archive_factory, printer_factory, _base_dir):
        (_base_dir / "h2d.3mf").write_bytes(_sliced_3mf(plates=2))
        printer = await printer_factory()
        archive = await archive_factory(printer.id, filename="h2d.3mf", file_path="h2d.3mf")

        plates = await async_client.get(f"/api/v1/archives/{archive.id}/plates")
        caps = await async_client.get(f"/api/v1/archives/{archive.id}/capabilities")

        assert plates.json()["build_volume"] == H2D
        assert caps.json()["build_volume"] == H2D

    async def test_archive_with_decimal_corners_below_zero(
        self, async_client: AsyncClient, archive_factory, printer_factory, _base_dir
    ):
        # int() refused these corners, and the far corner alone missed the origin, which left the grid at 256.
        (_base_dir / "odd.3mf").write_bytes(_sliced_3mf(area=["-2.5x0", "323x0", "323x320", "-2.5x320"]))
        printer = await printer_factory()
        archive = await archive_factory(printer.id, filename="odd.3mf", file_path="odd.3mf")

        caps = await async_client.get(f"/api/v1/archives/{archive.id}/capabilities")

        assert caps.json()["build_volume"] == {"x": 325.5, "y": 320.0, "z": 325.0}


class _Transport:
    def __init__(self, data: bytes | None):
        self.data, self.reads = data, 0

    async def read_bytes(self, path: str):
        self.reads += 1
        return self.data


@pytest.fixture
def transport(monkeypatch):
    t = _Transport(_sliced_3mf(plates=2))
    monkeypatch.setattr(printers_route, "transport_for", lambda printer, storage: t)
    monkeypatch.setattr(printers_route, "_resolve_storage", lambda storage, model, status: "internal")
    monkeypatch.setattr(printers_route, "_plates_cache", {})
    return t


async def _printer(db) -> Printer:
    p = Printer(name="p", ip_address="10.0.0.1", access_code="00000000", serial_number="BED3813", model="H2D")
    db.add(p)
    await db.commit()
    return p


@pytest.mark.asyncio
@pytest.mark.integration
class TestPrinterFilesCarryTheBed:
    async def test_a_file_read_from_the_printer(self, committing_client, db_session, transport):
        p = await _printer(db_session)

        response = await committing_client.get(f"/api/v1/printers/{p.id}/files/plates?path=/cache/h2d.gcode.3mf")

        assert response.status_code == 200, response.text
        assert response.json()["build_volume"] == H2D
        assert transport.reads == 1

    @pytest.mark.parametrize(
        "extra_data",
        [
            {"plates": [{"index": 1, "has_thumbnail": False}, {"index": 2, "has_thumbnail": False}]},
            None,  # no cached plates: the archive's 3MF is read once, plates and bed together
        ],
        ids=["cached-plates", "no-cached-plates"],
    )
    async def test_a_printed_file_answers_the_bed_from_its_archive(
        self, committing_client, db_session, transport, tmp_path, extra_data
    ):
        p = await _printer(db_session)
        (tmp_path / "archive/1").mkdir(parents=True)
        (tmp_path / "archive/1/H2D.gcode.3mf").write_bytes(_sliced_3mf(plates=2))
        db_session.add(
            PrintArchive(
                printer_id=p.id,
                filename="H2D.gcode.3mf",
                file_path="archive/1/H2D.gcode.3mf",
                file_size=1,
                print_name="H2D",
                source_content_hash="b" * 64,
                extra_data=extra_data,
            )
        )
        await db_session.commit()

        response = await committing_client.get(f"/api/v1/printers/{p.id}/files/plates?path=/cache/H2D.3mf")

        assert response.json()["archive_id"] is not None
        assert response.json()["build_volume"] == H2D
        assert transport.reads == 0

    async def test_a_gcode_file_has_none(self, committing_client, db_session, transport):
        p = await _printer(db_session)

        response = await committing_client.get(f"/api/v1/printers/{p.id}/files/plates?path=/cache/part.gcode")

        assert response.json()["build_volume"] is None
        assert transport.reads == 0
