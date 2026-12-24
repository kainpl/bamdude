"""The Slice dialog's exact preview (upstream #3971): the slicer's own answer, with nothing kept of it."""

from __future__ import annotations

import asyncio

import httpx
import pytest
from fastapi import HTTPException, Request
from sqlalchemy import func, select

from backend.app.api.routes import library as library_routes
from backend.app.models.archive import PrintArchive
from backend.app.models.library import LibraryFile
from backend.app.services import slicer_api
from backend.app.services.geometry_preview import geometry_preview_cache
from backend.app.services.slice_dispatch import slice_dispatch
from backend.tests.integration.test_slice_api import slice_test_setup  # noqa: F401
from backend.tests.integration.test_slice_nozzle_plan_route import slice_request
from backend.tests.integration.test_slice_object_placement_3971 import placed, project
from backend.tests.integration.test_slice_one_file_per_plate_2818 import (  # noqa: F401
    archive_source,
    presets,
    sliced,
)

pytestmark = pytest.mark.integration

MOVED = [{"instance_index": 0, "translate_x_mm": 5}]


@pytest.fixture(autouse=True)
def fresh_previews():
    geometry_preview_cache.clear()
    geometry_preview_cache._open = True
    yield
    geometry_preview_cache.clear()
    geometry_preview_cache._open = True


@pytest.fixture
def sidecar():
    class Fake:
        bodies: list[bytes]
        answer: httpx.Response | None = None

    fake = Fake()
    fake.bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/profiles/resolve"):
            return httpx.Response(200, json={"profile": {"printable_area": ["0x0", "350x0", "350x350", "0x350"]}})
        if not request.url.path.endswith("/slice"):
            return httpx.Response(404)
        fake.bodies.append(bytes(request.content))
        return fake.answer or httpx.Response(200, content=sliced(1), headers={"x-print-time-seconds": "1"})

    # Not ``_install_mock_sidecar``: its sidecar cannot say what a printer preset resolves to, and the
    # placement is checked against that printer's bed.
    slicer_api.set_shared_http_client(httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    yield fake
    slicer_api.set_shared_http_client(None)


@pytest.fixture
async def eyes_id(db_session, slice_test_setup):  # noqa: F811
    path = slice_test_setup["tmp_path"] / "library" / "files" / "eyes.3mf"
    path.write_bytes(project(model="Bambu Lab A1"))
    row = LibraryFile(
        filename="eyes.3mf",
        file_path=str(path.relative_to(slice_test_setup["tmp_path"])),
        file_type="3mf",
        file_size=path.stat().st_size,
    )
    db_session.add(row)
    await db_session.commit()
    return row.id


def sent(body: bytes) -> bytes:
    return body[body.index(b"PK\x03\x04") : body.rindex(b"PK\x05\x06") + 22]


async def rows(db) -> tuple[int, int, int]:
    files = (await db.execute(select(func.count(LibraryFile.id)))).scalar_one()
    archives = (await db.execute(select(func.count(PrintArchive.id)))).scalar_one()
    return files, archives, len(slice_dispatch._jobs)


async def test_a_library_files_preview_is_the_slicers_answer_and_keeps_nothing(
    async_client,
    db_session,
    eyes_id,
    presets,  # noqa: F811
    sidecar,
):
    before = await rows(db_session)

    answer = await async_client.post(
        f"/api/v1/library/files/{eyes_id}/geometry-preview", json={**presets, "plate": 1, "object_rotations": MOVED}
    )

    assert answer.status_code == 200, answer.text
    assert answer.content.startswith(b"PK")
    assert answer.headers["content-type"].startswith("application/vnd.ms-package.3dmanufacturing-3dmodel")
    [body] = sidecar.bodies
    assert b'name="exportType"\r\n\r\n3mf' in body
    assert placed(sent(body))[0][9:] == [55, 50, 0]
    assert await rows(db_session) == before


async def test_an_archives_preview_reads_its_source(async_client, db_session, archive_source, presets, sidecar):  # noqa: F811
    archive_id = await archive_source({1: True, 2: True})
    before = await rows(db_session)

    answer = await async_client.post(
        f"/api/v1/archives/{archive_id}/geometry-preview", json={**presets, "plate": 1, "auto_orient": True}
    )

    assert answer.status_code == 200, answer.text
    assert b'name="orient"' in sidecar.bodies[0]
    assert await rows(db_session) == before


async def test_all_plates_as_files_of_their_own_are_one_preview(async_client, eyes_id, presets, sidecar):  # noqa: F811
    answer = await async_client.post(
        f"/api/v1/library/files/{eyes_id}/geometry-preview",
        json={**presets, "plate": 0, "one_file_per_plate": True},
    )

    assert answer.status_code == 200, answer.text
    assert len(sidecar.bodies) == 1


async def test_a_refused_placement_is_the_previews_answer_too(async_client, eyes_id, presets, sidecar):  # noqa: F811
    answer = await async_client.post(
        f"/api/v1/library/files/{eyes_id}/geometry-preview",
        json={**presets, "plate": 1, "object_rotations": [{"instance_index": 0, "translate_x_mm": 900}]},
        headers={"X-BamDude-Language": "uk"},
    )

    assert answer.status_code == 400
    assert "виходить за стіл" in answer.json()["detail"]
    assert sidecar.bodies == []


async def test_the_door_is_the_slice_doors(async_client, eyes_id, presets):  # noqa: F811
    missing = await async_client.post("/api/v1/library/files/999999/geometry-preview", json=presets)
    unread = await async_client.post(f"/api/v1/library/files/{eyes_id}/geometry-preview", json={"plate": -1})

    assert (missing.status_code, unread.status_code) == (404, 422)


async def test_a_restore_closes_the_previews_and_says_so(async_client, eyes_id, presets, sidecar):  # noqa: F811
    assert await geometry_preview_cache.quiesce_for_restore()

    answer = await async_client.post(f"/api/v1/library/files/{eyes_id}/geometry-preview", json=presets)

    assert answer.status_code == 503
    assert "during restore" in answer.json()["detail"]
    assert sidecar.bodies == []


# --- Who waits: the page may be closed while the slicer works --------------------------------------


def page(left: asyncio.Event | None = None) -> Request:
    async def receive():
        await (left or asyncio.Event()).wait()
        return {"type": "http.disconnect"}

    return Request({"type": "http", "method": "POST", "headers": []}, receive)


@pytest.fixture
def slow_slicer(monkeypatch):
    class Slow:
        started = 0
        stopped = 0
        release = asyncio.Event()

    slow = Slow()
    slow.release = asyncio.Event()

    async def run(_db, **_kwargs):
        slow.started += 1
        try:
            await slow.release.wait()
        except asyncio.CancelledError:
            slow.stopped += 1
            raise
        return type("Result", (), {"content": b"PK"})(), False

    monkeypatch.setattr(library_routes, "_run_slicer_with_fallback", run)
    return slow


def ask(request: Request, *, who="one", **fields):
    return asyncio.create_task(
        library_routes.slice_geometry_preview(
            request,
            source=("library_file", 1),
            model_bytes=b"x",
            model_filename="x.3mf",
            request=slice_request(**fields),
            current_user_id=1,
            ingest_authority=who,
        )
    )


async def until(condition) -> None:
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.01)


async def test_a_page_that_leaves_stops_the_slice(slow_slicer):
    leaves = asyncio.Event()
    waiting = ask(page(leaves))
    await until(lambda: slow_slicer.started)

    leaves.set()

    assert (await waiting).status_code == 499
    await until(lambda: slow_slicer.stopped)


async def test_a_page_that_leaves_keeps_the_slice_another_waits_for(slow_slicer):
    leaves = asyncio.Event()
    first, second = ask(page(leaves)), ask(page())
    await until(lambda: any(job.waiters == 2 for job in geometry_preview_cache._pending.values()))

    leaves.set()
    await first
    slow_slicer.release.set()

    assert (await second).body == b"PK"
    assert (slow_slicer.started, slow_slicer.stopped) == (1, 0)


async def test_two_people_never_share_an_answer(slow_slicer):
    """The presets and printers a slice reads are its asker's."""
    slow_slicer.release.set()
    await asyncio.gather(ask(page(), who="one"), ask(page(), who="two"))

    assert slow_slicer.started == 2


async def test_a_restore_stops_a_running_preview(slow_slicer):
    waiting = ask(page())
    await until(lambda: slow_slicer.started)

    assert await geometry_preview_cache.quiesce_for_restore()

    with pytest.raises(HTTPException) as refused:
        await waiting
    assert refused.value.status_code == 503
    assert slow_slicer.stopped == 1


async def test_a_full_queue_asks_to_try_again(slow_slicer, monkeypatch):
    monkeypatch.setattr(geometry_preview_cache, "_max_pending", 1)
    ask(page())
    await until(lambda: slow_slicer.started)

    with pytest.raises(HTTPException) as refused:
        await ask(page(), who="another")

    assert refused.value.status_code == 503
    assert refused.value.headers == {"Retry-After": "1"}
