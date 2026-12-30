"""«Slice all plates» saves one file per plate when asked (upstream #2818, #3542).

The slicer is asked for the plates one after another, each answer is stored on its own under the
source's name with the plate's number, a plate with nothing on it is left out, and a plate that
fails names itself and says how many files before it are kept.
"""

from __future__ import annotations

import io
import zipfile

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select

from backend.app.api.routes import library as library_routes
from backend.app.models.archive import PrintArchive
from backend.app.models.library import LibraryFile
from backend.app.services import slicer_routing
from backend.app.services.slice_dispatch import slice_dispatch
from backend.app.services.slice_per_plate import slice_each_plate, split_by_plate
from backend.app.services.slicer_api import SlicerApiService
from backend.app.services.slicer_routing import SlicerTarget
from backend.app.utils.filename import MAX_FILENAME_BYTES
from backend.tests.integration.test_slice_api import (  # noqa: F401
    _install_mock_sidecar,
    _wait_for_job,
    slice_test_setup,
)
from backend.tests.integration.test_slice_nozzle_plan_route import Sidecar, slice_request, slicer_patched, source_3mf

pytestmark = pytest.mark.integration

ALL = {"plate": 0, "one_file_per_plate": True}


def project(objects: dict[int, bool]) -> bytes:
    """A project of the given plates: ``{plate: has an object}``."""
    plates = "".join(
        f'<plate><metadata key="plater_id" value="{n}"/>'
        + (f'<model_instance><metadata key="object_id" value="{n}"/></model_instance>' if has else "")
        + "</plate>"
        for n, has in objects.items()
    )
    held = "".join(f'<object id="{n}"/>' for n, has in objects.items() if has)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("3D/3dmodel.model", "<model/>")
        zf.writestr("Metadata/project_settings.config", "{}")
        zf.writestr("Metadata/model_settings.config", f"<config>{held}{plates}</config>")
    return buf.getvalue()


def sliced(plate: int) -> bytes:
    """The same bytes every time: ``ZipInfo`` takes no time of the clock."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(zipfile.ZipInfo("3D/3dmodel.model"), "<model/>")
        zf.writestr(zipfile.ZipInfo(f"Metadata/plate_{plate}.gcode"), f"; plate {plate}\nG0\n")
        zf.writestr(
            zipfile.ZipInfo("Metadata/slice_info.config"),
            f'<config><plate><metadata key="index" value="{plate}"/><metadata key="prediction" value="600"/>'
            f'<metadata key="weight" value="5"/><filament id="1" type="PLA" color="#FF0000" used_g="5" used_m="1.6"/>'
            "</plate></config>",
        )
    return buf.getvalue()


def _plate_of(request: httpx.Request) -> int | None:
    marker = b'name="plate"\r\n\r\n'
    at = request.content.find(marker)
    if at < 0:
        return None
    start = at + len(marker)
    return int(request.content[start : request.content.index(b"\r\n", start)])


@pytest.fixture
def sidecar():
    """The plates the slicer is asked for, in order; ``fail`` names the one it refuses."""

    class Fake:
        calls: list[int | None] = []
        fail: int | None = None

    fake = Fake()
    fake.calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        if not request.url.path.endswith("/slice"):
            return httpx.Response(404)
        plate = _plate_of(request)
        fake.calls.append(plate)
        if plate is not None and plate == fake.fail:
            return httpx.Response(500, json={"message": "slicer exploded"})
        return httpx.Response(
            200,
            content=sliced(plate or 1),
            headers={"x-print-time-seconds": "600", "x-filament-used-g": "5.0", "x-filament-used-mm": "1600.0"},
        )

    _install_mock_sidecar(handler)
    return fake


@pytest.fixture
def presets(slice_test_setup):  # noqa: F811
    return {
        "printer_preset_id": slice_test_setup["printer_id"],
        "process_preset_id": slice_test_setup["process_id"],
        "filament_preset_id": slice_test_setup["filament_id"],
    }


@pytest.fixture
def library_source(db_session, slice_test_setup):  # noqa: F811
    async def make(objects: dict[int, bool], name: str = "Multi.3mf", **fields) -> int:
        path = slice_test_setup["tmp_path"] / "library" / "files" / "source.3mf"
        path.write_bytes(project(objects))
        row = LibraryFile(
            filename=name,
            file_path=str(path.relative_to(slice_test_setup["tmp_path"])),
            file_type="3mf",
            file_size=path.stat().st_size,
            **fields,
        )
        db_session.add(row)
        await db_session.commit()
        return row.id

    return make


@pytest.fixture
def archive_source(db_session, slice_test_setup, printer_factory):  # noqa: F811
    async def make(objects: dict[int, bool], **fields) -> int:
        printer = await printer_factory()
        path = slice_test_setup["tmp_path"] / "archive" / str(printer.id) / "src" / "multi.3mf"
        path.parent.mkdir(parents=True)
        path.write_bytes(project(objects))
        row = PrintArchive(
            printer_id=printer.id,
            filename="multi.3mf",
            file_path=str(path.relative_to(slice_test_setup["tmp_path"])),
            file_size=path.stat().st_size,
            content_hash="x" * 64,
            source_content_hash="x" * 64,
            **fields,
        )
        db_session.add(row)
        await db_session.commit()
        return row.id

    return make


async def run(client: AsyncClient, url: str, body: dict) -> dict:
    answer = await client.post(url, json=body)
    assert answer.status_code == 202, answer.text
    return await _wait_for_job(client, answer.json()["job_id"])


async def test_each_plate_becomes_its_own_file(
    async_client, db_session, presets, sidecar, library_source, slice_test_setup
):  # noqa: F811
    file_id = await library_source({1: True, 2: True, 3: True})

    final = await run(async_client, f"/api/v1/library/files/{file_id}/slice", {**presets, **ALL})

    assert final["status"] == "completed", final
    assert sidecar.calls == [1, 2, 3]
    ids = final["result"]["library_file_ids"]
    assert final["result"]["library_file_id"] == ids[0]
    rows = [await db_session.get(LibraryFile, made) for made in ids]
    assert [row.filename for row in rows] == [f"Multi - plate {n}.gcode.3mf" for n in (1, 2, 3)]
    for number, row in enumerate(rows, start=1):
        with zipfile.ZipFile(slice_test_setup["tmp_path"] / row.file_path) as zf:
            assert [n for n in zf.namelist() if n.endswith(".gcode")] == [f"Metadata/plate_{number}.gcode"]


@pytest.mark.parametrize(
    "objects, body, plates",
    [
        ({1: True, 2: True}, {"plate": 0}, [0]),
        ({1: True, 2: True}, {"plate": 2, "one_file_per_plate": True}, [2]),
        ({1: True}, ALL, [0]),
    ],
    ids=["not asked for", "one plate asked for", "a single plate"],
)
async def test_otherwise_it_stays_one_file(
    async_client, db_session, presets, sidecar, library_source, objects, body, plates
):
    file_id = await library_source(objects)

    final = await run(async_client, f"/api/v1/library/files/{file_id}/slice", {**presets, **body})

    assert final["status"] == "completed", final
    assert sidecar.calls == plates
    assert final["result"]["library_file_ids"] is None
    assert (await db_session.get(LibraryFile, final["result"]["library_file_id"])).filename == "Multi.gcode.3mf"


async def test_an_empty_plate_is_left_out(async_client, db_session, presets, sidecar, library_source):
    """The slicer refuses a plate with nothing on it; the plates around it still come out."""
    file_id = await library_source({1: True, 2: False, 3: True})

    final = await run(async_client, f"/api/v1/library/files/{file_id}/slice", {**presets, **ALL})

    assert sidecar.calls == [1, 3]
    names = [(await db_session.get(LibraryFile, made)).filename for made in final["result"]["library_file_ids"]]
    assert names == ["Multi - plate 1.gcode.3mf", "Multi - plate 3.gcode.3mf"]


@pytest.mark.parametrize("fail, kept", [(1, 0), (2, 1)])
async def test_a_failing_plate_is_named_and_the_earlier_files_stay(
    async_client, db_session, presets, sidecar, library_source, fail, kept
):
    file_id = await library_source({1: True, 2: True, 3: True})
    sidecar.fail = fail

    final = await run(async_client, f"/api/v1/library/files/{file_id}/slice", {**presets, **ALL})

    assert final["status"] == "failed", final
    assert sidecar.calls == list(range(1, fail + 1))
    said = f" (files already saved: {kept})" if kept else ""
    assert final["error_detail"].startswith(f"Plate {fail} of 3 could not be sliced{said}: ")
    assert "slicer exploded" in final["error_detail"]
    made = (await db_session.execute(select(LibraryFile.id).where(LibraryFile.source_type == "sliced"))).all()
    assert len(made) == kept


async def test_a_failure_no_door_foresaw_names_the_plate_too(
    async_client, presets, sidecar, library_source, monkeypatch
):
    file_id = await library_source({1: True, 2: True})
    slice_it = library_routes._run_slicer_with_fallback

    async def broken(*args, request, **kwargs):
        if request.plate == 2:
            raise OSError("disk full")
        return await slice_it(*args, request=request, **kwargs)

    monkeypatch.setattr(library_routes, "_run_slicer_with_fallback", broken)
    final = await run(async_client, f"/api/v1/library/files/{file_id}/slice", {**presets, **ALL})

    assert final["error_detail"] == (
        "Plate 2 of 2 could not be sliced (files already saved: 1): Slicing failed unexpectedly: disk full"
    )


def test_the_failure_is_said_in_ukrainian_with_its_reason():
    from backend.app.i18n.api_errors import translate_sentence

    reason = "Source file must be STL or 3MF"
    ukrainian = translate_sentence(reason, "uk")
    assert ukrainian != reason
    for said, saved in (("", None), (" (files already saved: 2)", "2")):
        text = translate_sentence(f"Plate 3 of 5 could not be sliced{said}: {reason}", "uk")
        assert "Plate" not in text and "3" in text and "5" in text and text.endswith(ukrainian)
        assert saved is None or saved in text


async def test_the_progress_names_the_plate(async_client, presets, sidecar, library_source, monkeypatch):
    """Each plate's progress runs from nothing to the end again."""
    original = SlicerApiService.slice_with_profiles
    seen: list[dict] = []
    record = slice_dispatch.set_progress

    async def reporting(self, *args, **kwargs):
        kwargs["on_progress"]({"stage": "Generating G-code", "total_percent": 50})
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(SlicerApiService, "slice_with_profiles", reporting)
    monkeypatch.setattr(slice_dispatch, "set_progress", lambda job, snap: (seen.append(snap), record(job, snap)))
    file_id = await library_source({1: True, 2: False, 3: True})

    final = await run(async_client, f"/api/v1/library/files/{file_id}/slice", {**presets, **ALL})

    assert final["status"] == "completed", final
    assert [(s["multi_plate_index"], s["multi_plate_count"], s["stage"]) for s in seen if s] == [
        (1, 3, "Generating G-code"),
        (3, 3, "Generating G-code"),
    ]


@pytest.mark.parametrize("print_name, stem", [("Statue", "Statue"), (None, "multi")])
async def test_an_archive_makes_one_archive_per_plate(
    async_client, db_session, presets, sidecar, archive_source, print_name, stem
):
    archive_id = await archive_source({1: True, 2: True}, print_name=print_name)

    final = await run(async_client, f"/api/v1/archives/{archive_id}/slice", {**presets, **ALL})

    assert final["status"] == "completed", final
    assert sidecar.calls == [1, 2]
    ids = final["result"]["archive_ids"]
    assert final["result"]["archive_id"] == ids[0]
    rows = [await db_session.get(PrintArchive, made) for made in ids]
    assert [row.print_name for row in rows] == [f"{stem} - plate {n} (re-sliced)" for n in (1, 2)]
    assert len({row.file_path for row in rows}) == 2


async def test_a_later_plate_stored_elsewhere_is_reported(async_client, presets, sidecar, library_source, monkeypatch):
    """The job's result is the first file's: a share that fails for plate 2 only still warns."""
    real = library_routes._resolve_slice_destination
    asked = []

    def resolve(folder, name, **kwargs):
        path, external, _reason = real(folder, name, **kwargs)
        asked.append(name)
        return path, external, "not_writable" if len(asked) == 2 else None

    monkeypatch.setattr(library_routes, "_resolve_slice_destination", resolve)
    file_id = await library_source({1: True, 2: True})

    final = await run(async_client, f"/api/v1/library/files/{file_id}/slice", {**presets, **ALL})

    assert final["result"]["external_write_fallback"] == "not_writable"


def test_a_long_name_keeps_the_plate():
    """The file's name is cut to what one path component holds: the cut never takes the plate's number."""
    parts = split_by_plate(project({1: True, 2: True}), "ї" * 200 + ".3mf", slice_request(**ALL))

    assert [part.name.endswith(f" - plate {n}.3mf") for n, part in enumerate(parts, start=1)] == [True, True]
    # What the two doors wrap around the name: a timestamp, "_sliced" and the extension.
    assert all(len(part.name.encode()) <= MAX_FILENAME_BYTES - 24 for part in parts)


def test_a_model_without_plates_stays_whole():
    request = slice_request(**ALL)
    for source, name in ((b"solid Cube\nendsolid\n", "Cube.stl"), (b"not a zip", "Broken.3mf")):
        (part,) = split_by_plate(source, name, request)
        assert (part.name, part.request, part.plate_of) == (name, request, None)


async def test_the_nozzle_preview_plans_each_plate_on_its_own(db_session):
    """Sliced one by one, a plate keeps its own filament map: the preview says so, as for an arranged slice."""
    source = source_3mf(plates={1: "1 2", 2: "2 1"}, filaments=2)

    async def preview(**fields):
        with slicer_patched(Sidecar()):
            return await library_routes.slice_plan_preview(
                db_session,
                model_bytes=source,
                model_filename="p.3mf",
                request=slice_request(plate=0, filaments=2, **fields),
                current_user_id=None,
                ingest_authority=None,
            )

    together, apart = await preview(), await preview(one_file_per_plate=True)

    assert together.refusal is None and apart.refusal is None
    assert together.all_plates_note is True
    assert apart.all_plates_note is False


@pytest.fixture
def places(monkeypatch):
    """Where each new asking for the slicer leads: another place every time, as after a switch in Settings."""
    asked = []

    async def resolve(_db, *, slicer_override=None, wait=True):
        asked.append(slicer_override)
        return SlicerTarget("orcaslicer", base_url=f"http://place-{len(asked)}:3000")

    monkeypatch.setattr(slicer_routing, "resolve_slicer", resolve)
    return asked


@pytest.mark.parametrize("door", ["library", "archive"])
async def test_every_plate_is_cut_where_the_first_one_was(
    async_client, presets, places, library_source, archive_source, monkeypatch, door
):
    """A switch, or an update of the installed slicer, during the job left its other plates to another slicer."""
    hosts = []

    def handler(request: httpx.Request) -> httpx.Response:
        if not request.url.path.endswith("/slice"):
            return httpx.Response(404)
        hosts.append(request.url.host)
        return httpx.Response(200, content=sliced(_plate_of(request)))

    _install_mock_sidecar(handler)
    make = library_source if door == "library" else archive_source
    source_id = await make({1: True, 2: True, 3: True})
    url = f"/api/v1/library/files/{source_id}/slice" if door == "library" else f"/api/v1/archives/{source_id}/slice"

    asked_by_the_door = None

    async def first(*args, **kwargs):
        nonlocal asked_by_the_door
        asked_by_the_door = len(places)
        return await each(*args, **kwargs)

    from backend.app.services import slice_per_plate

    each = slice_per_plate.slice_each_plate
    monkeypatch.setattr(slice_per_plate, "slice_each_plate", first)
    monkeypatch.setattr(library_routes, "slice_each_plate", first)

    final = await run(async_client, url, {**presets, **ALL})

    assert final["status"] == "completed", final
    assert hosts == [f"place-{asked_by_the_door + 1}"] * 3


async def test_a_plate_whose_service_is_gone_asks_again(places, monkeypatch):
    """A crash of the installed slicer's service takes one plate's place with it, not the rest of the job's."""
    clients = [httpx.AsyncClient() for _ in range(2)]

    async def resolve(_db, *, slicer_override=None, wait=True):
        places.append(slicer_override)
        return SlicerTarget("orcaslicer", "installed", "http://127.0.0.1:1", client=clients[len(places) - 1])

    monkeypatch.setattr(slicer_routing, "resolve_slicer", resolve)
    used = []

    async def slice_one(part):
        used.append(part.target.client)
        if len(used) == 2:
            await part.target.client.aclose()

    request = slice_request(**ALL, slicer="orcaslicer")
    await slice_each_plate(slice_one, project({1: True, 2: True, 3: True}), "Multi.3mf", request, None)
    assert used == [clients[0], clients[0], clients[1]]
    assert places == ["orcaslicer", "orcaslicer"]
    await clients[1].aclose()


async def test_every_plate_of_an_assembled_project_joins_its_product(
    async_client, db_session, presets, sidecar, library_source
):
    """And the one that was somebody else's file already is said, though the first plate's was not."""
    from backend.app.models.product import Product, product_files
    from backend.app.models.user import User

    product, colleague = Product(name="Рукоятка"), User(username="colleague", password_hash="x", role="user")
    db_session.add_all([product, colleague])
    await db_session.flush()
    file_id = await library_source({1: True, 2: True}, file_metadata={"assembled": True})
    await db_session.execute(product_files.insert().values(product_id=product.id, library_file_id=file_id))
    await db_session.commit()

    async def slice_it() -> tuple[bool, list[int], list[set[int]]]:
        final = await run(async_client, f"/api/v1/library/files/{file_id}/slice", {**presets, **ALL})
        ids = final["result"]["library_file_ids"]
        rows = await db_session.execute(select(product_files).where(product_files.c.library_file_id.in_(ids)))
        links = [(row.library_file_id, row.product_id) for row in rows]
        return final["result"]["not_joined"], ids, [{p for f, p in links if f == made} for made in ids]

    said, ids, links = await slice_it()
    assert said is False and links == [{product.id}, {product.id}]

    await db_session.execute(product_files.delete().where(product_files.c.library_file_id.in_(ids)))
    second = await db_session.get(LibraryFile, ids[1], populate_existing=True)
    second.created_by_id = colleague.id
    await db_session.commit()
    said, again, links = await slice_it()
    assert again == ids and said is True and links == [{product.id}, set()]
