"""A print file with no 3D model is refused before it reaches the slicer (upstream #4065).

Bambu Studio's print files, and those downloaded from a printer, keep the
plate G-code but empty ``3D/3dmodel.model``. The sidecar answered "the
supplied file couldn't be read because it's empty", so an archive without a
source project failed with a message that pointed nowhere.
"""

from __future__ import annotations

import io
import threading
import zipfile

import httpx
import pytest
from httpx import AsyncClient

from backend.app.api.routes import archives as archive_routes, library as library_routes
from backend.app.models.library import LibraryFile
from backend.app.services.threemf_capabilities import (
    PRINTED_3MF_WITHOUT_MODEL_DETAIL,
    PRINTED_ARCHIVE_WITHOUT_MODEL_DETAIL,
    printed_3mf_without_model,
)
from backend.tests.integration.test_slice_api import (  # noqa: F401
    _install_mock_sidecar,
    _make_3mf_with_settings,
    _wait_for_job,
    slice_test_setup,
)

pytestmark = pytest.mark.integration

# What Studio writes into a print file: metadata, no objects, empty build.
_EMPTY_MODEL = (
    '<model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
    '<metadata name="Application">BambuStudio-02.05.00.66</metadata>'
    "<resources>\n </resources>\n <build/>\n</model>"
)
_MESH_MODEL = (
    '<model xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"><resources>'
    '<object id="1" type="model"><mesh><vertices><vertex x="0" y="0" z="0"/></vertices>'
    '</mesh></object></resources><build><item objectid="1"/></build></model>'
)
_DOORS = ["slice", "slice-plan", "slice-mixes"]


def _zip(entries: dict[str, str | bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _entries(blob: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def _png(colour: tuple[int, int, int]) -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (8, 8), colour).save(out, "PNG")
    return out.getvalue()


def _printed(model: str = _EMPTY_MODEL) -> bytes:
    return _zip({"3D/3dmodel.model": model, "Metadata/plate_1.gcode": b"G28\n"})


class TestDetection:
    def test_a_print_file_without_a_mesh(self):
        assert printed_3mf_without_model(_printed()) is True

    def test_a_print_file_that_kept_its_mesh(self):
        assert printed_3mf_without_model(_printed(_MESH_MODEL)) is False

    def test_a_mesh_in_a_sub_model_counts(self):
        blob = _zip(
            {
                "3D/3dmodel.model": _EMPTY_MODEL,
                "3D/Objects/object_1.model": _MESH_MODEL,
                "Metadata/plate_1.gcode": b"G28\n",
            }
        )
        assert printed_3mf_without_model(blob) is False

    def test_an_unsliced_file_is_never_called_printed(self):
        assert printed_3mf_without_model(_zip({"3D/3dmodel.model": _EMPTY_MODEL})) is False

    def test_not_a_zip(self):
        assert printed_3mf_without_model(b"solid Cube\nendsolid\n") is False

    def test_a_mesh_beside_a_model_part_nobody_can_read(self):
        """A damaged entry proves nothing: the slicer decides, as it always did."""
        blob = bytearray(_printed())
        start = blob.index(b"<metadata name")
        blob[start : start + 9] = b"XXXXXXXXX"  # the entry's checksum no longer matches
        assert printed_3mf_without_model(bytes(blob)) is False


def _body(setup) -> dict:
    return {
        "printer_preset_id": setup["printer_id"],
        "process_preset_id": setup["process_id"],
        "filament_preset_id": setup["filament_id"],
    }


def _recording_sidecar() -> list[httpx.Request]:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            content=_make_3mf_with_settings(),
            headers={"x-print-time-seconds": "0", "x-filament-used-g": "0", "x-filament-used-mm": "0"},
        )

    _install_mock_sidecar(handler)
    return calls


async def _archive(setup, archive_factory, printer_factory, *, printed: bytes | None = None, source=None):
    tmp = setup["tmp_path"]
    folder = tmp / "archives" / "printed"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "Cube.gcode.3mf"
    path.write_bytes(printed or _printed())
    source_rel = None
    if source is not None:
        src = folder / "Cube.3mf"
        src.write_bytes(source)
        source_rel = str(src.relative_to(tmp))
    printer = await printer_factory()
    return await archive_factory(
        printer.id, filename="Cube.gcode.3mf", file_path=str(path.relative_to(tmp)), source_3mf_path=source_rel
    )


async def _library_file(db_session, setup, name: str, data: bytes) -> LibraryFile:
    tmp = setup["tmp_path"]
    path = tmp / "library" / "files" / name
    path.write_bytes(data)
    lib = LibraryFile(filename=name, file_path=str(path.relative_to(tmp)), file_type="3mf", file_size=len(data))
    db_session.add(lib)
    await db_session.commit()
    await db_session.refresh(lib)
    return lib


@pytest.mark.asyncio
@pytest.mark.parametrize("door", _DOORS)
async def test_archive_without_source_is_refused_before_the_slicer(
    async_client: AsyncClient,
    slice_test_setup,  # noqa: F811
    archive_factory,
    printer_factory,
    door,
):
    calls = _recording_sidecar()
    archive = await _archive(slice_test_setup, archive_factory, printer_factory)

    response = await async_client.post(f"/api/v1/archives/{archive.id}/{door}", json=_body(slice_test_setup))

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == PRINTED_ARCHIVE_WITHOUT_MODEL_DETAIL
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("door", _DOORS)
async def test_library_print_file_without_model_is_refused(
    async_client: AsyncClient,
    db_session,
    slice_test_setup,  # noqa: F811
    door,
):
    calls = _recording_sidecar()
    lib = await _library_file(db_session, slice_test_setup, "Cube.gcode.3mf", _printed())

    response = await async_client.post(f"/api/v1/library/files/{lib.id}/{door}", json=_body(slice_test_setup))

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == PRINTED_3MF_WITHOUT_MODEL_DETAIL
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("printed", "source", "sliceable"),
    [
        (_printed(), None, False),
        (_printed(_MESH_MODEL), None, True),
        (_printed(), _zip({"3D/3dmodel.model": _MESH_MODEL}), True),
        # The file a slice would take is the source, whatever the printed file still holds.
        (_printed(_MESH_MODEL), _printed(), False),
    ],
    ids=["no-model", "mesh-in-the-print", "source-attached", "a-print-attached-as-source"],
)
async def test_the_archives_capabilities_say_whether_it_can_be_sliced(
    async_client: AsyncClient,
    slice_test_setup,  # noqa: F811
    archive_factory,
    printer_factory,
    printed,
    source,
    sliceable,
):
    """The Slice dialog reads it to say so before anything is chosen; the doors refuse by the same test."""
    archive = await _archive(slice_test_setup, archive_factory, printer_factory, printed=printed, source=source)
    answer = (await async_client.get(f"/api/v1/archives/{archive.id}/capabilities")).json()
    assert answer["sliceable"] is sliceable

    _recording_sidecar()
    response = await async_client.post(f"/api/v1/archives/{archive.id}/slice-mixes", json=_body(slice_test_setup))
    assert (response.status_code == 400) is (not sliceable), response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["library", "archive"])
async def test_a_slice_in_another_colour_redraws_the_plates_picture(
    async_client: AsyncClient,
    db_session,
    slice_test_setup,  # noqa: F811
    archive_factory,
    printer_factory,
    monkeypatch,
    kind,
):
    """The picture the slicer carried over shows the old colour, on the plate and on the new archive's card."""
    from sqlalchemy import select

    from backend.app.api.routes import library as library_route
    from backend.app.core.config import settings as app_settings
    from backend.app.models.archive import PrintArchive

    old, new = _png((0, 128, 48)), _png((0, 86, 184))
    seen: list[list[int]] = []

    async def record(_db, content, *, redraw=(), **_kw):
        seen.append(list(redraw))
        return _zip({**_entries(content), "Metadata/plate_1.png": new})

    monkeypatch.setattr(library_route, "sliced_preview", record)
    source = {
        "3D/3dmodel.model": _MESH_MODEL,
        "Metadata/project_settings.config": '{"filament_colour": ["#008030"]}',
        "Metadata/plate_1.png": old,
    }
    info = (
        '<config><plate><metadata key="index" value="1"/>'
        '<filament id="1" type="PLA" color="#0056B8" used_m="1" used_g="3"/></plate></config>'
    )
    sliced = _zip({**source, "Metadata/plate_1.gcode": b"G28\n", "Metadata/slice_info.config": info})
    _install_mock_sidecar(
        lambda _r: httpx.Response(
            200,
            content=sliced,
            headers={"x-print-time-seconds": "0", "x-filament-used-g": "3", "x-filament-used-mm": "0"},
        )
    )

    if kind == "archive":
        archive = await _archive(slice_test_setup, archive_factory, printer_factory, source=_zip(source))
        url = f"/api/v1/archives/{archive.id}/slice"
    else:
        lib = await _library_file(db_session, slice_test_setup, "Cube.3mf", _zip(source))
        url = f"/api/v1/library/files/{lib.id}/slice"

    response = await async_client.post(url, json=_body(slice_test_setup))
    assert response.status_code == 202, response.text
    final = await _wait_for_job(async_client, response.json()["job_id"])
    assert final["status"] == "completed", final.get("error_detail", final)
    assert seen == [[1]]
    if kind == "archive":
        made = await db_session.scalar(
            select(PrintArchive.thumbnail_path).where(PrintArchive.id == final["result"]["archive_id"])
        )
        assert (app_settings.base_dir / made).read_bytes() == new


@pytest.mark.asyncio
async def test_the_model_check_runs_off_the_event_loop(
    async_client: AsyncClient,
    db_session,
    slice_test_setup,  # noqa: F811
    archive_factory,
    printer_factory,
    monkeypatch,
):
    """It can inflate a large object model; on the loop that stalls every request (upstream #3135)."""
    loop_thread = threading.get_ident()
    threads: list[int] = []

    def record(model_bytes):
        threads.append(threading.get_ident())
        return printed_3mf_without_model(model_bytes)

    for module in (archive_routes, library_routes):
        monkeypatch.setattr(module, "printed_3mf_without_model", record)
    _recording_sidecar()
    archive = await _archive(slice_test_setup, archive_factory, printer_factory)
    lib = await _library_file(db_session, slice_test_setup, "Cube.gcode.3mf", _printed())

    for url in (f"/api/v1/archives/{archive.id}/slice", f"/api/v1/library/files/{lib.id}/slice"):
        assert (await async_client.post(url, json=_body(slice_test_setup))).status_code == 400
    assert len(threads) == 2 and loop_thread not in threads
