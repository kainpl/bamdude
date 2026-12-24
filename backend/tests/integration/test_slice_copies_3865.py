"""Copies of a plate from the Slice dialog (upstream #3865).

The slicer gets the plate repeated in the file and lays the copies out itself, so such a slice is always
arranged, its failure is the copies' (never a slice of the original layout, where they are stacked), and
the picture of the plate is drawn anew.
"""

from __future__ import annotations

import io
import zipfile
from unittest.mock import patch

import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from backend.app.api.routes import library as library_routes
from backend.app.models.library import LibraryFile
from backend.tests._fixtures.project_3mf import make_project_3mf
from backend.tests.integration.test_slice_api import (  # noqa: F401
    _install_mock_sidecar,
    _wait_for_job,
    slice_test_setup,
)
from backend.tests.integration.test_slice_nozzle_plan_route import Sidecar, slice_request, slicer_patched
from backend.tests.integration.test_slice_one_file_per_plate_2818 import _plate_of, presets, sliced  # noqa: F401

pytestmark = pytest.mark.integration


def eyes() -> bytes:
    """Plate 1: a body. Plate 2: one object placed twice."""
    return make_project_3mf(
        [
            {"id": 2, "name": "Body.stl", "items": [(120, 120)]},
            {"id": 4, "name": "Eye.stl", "items": [(400, 100), (420, 100)]},
        ],
        [[(2, 0)], [(4, 0), (4, 1)]],
    )


# What both slicers answer when the copies do not fit on the bed (sidecar 7).
NO_ROOM = {
    "message": "Slicing failed with error from slicer: An error occurred when auto-arranging object(s).",
    "details": "Slicer process failed (exit code 235)\nstdout: run found error, return -21, exit...",
    "return_code": "-21",
    "plate_index": "0",
    "slicer": "bambu",
    "error_string": "An error occurred when auto-arranging object(s).",
    "diagnostic": None,
    "error": "cli_refused",
}


@pytest.fixture
def sidecar():
    """The slice requests' bodies, in order; ``answer`` replaces the successful one."""

    class Fake:
        bodies: list[bytes]
        answer: httpx.Response | None = None

    fake = Fake()
    fake.bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        if not request.url.path.endswith("/slice"):
            return httpx.Response(404)
        fake.bodies.append(bytes(request.content))
        return fake.answer or httpx.Response(
            200,
            content=sliced(_plate_of(request) or 1),
            headers={"x-print-time-seconds": "600", "x-filament-used-g": "5.0", "x-filament-used-mm": "1600.0"},
        )

    _install_mock_sidecar(handler)
    return fake


@pytest.fixture
def slice_eyes(async_client, db_session, slice_test_setup, presets):  # noqa: F811
    async def run(**fields) -> dict:
        path = slice_test_setup["tmp_path"] / "library" / "files" / "eyes.3mf"
        path.write_bytes(eyes())
        row = LibraryFile(
            filename="eyes.3mf",
            file_path=str(path.relative_to(slice_test_setup["tmp_path"])),
            file_type="3mf",
            file_size=path.stat().st_size,
        )
        db_session.add(row)
        await db_session.commit()
        answer = await async_client.post(f"/api/v1/library/files/{row.id}/slice", json={**presets, **fields})
        assert answer.status_code == 202, answer.text
        return await _wait_for_job(async_client, answer.json()["job_id"])

    return run


def model_sent(body: bytes) -> tuple[str, str]:
    """The model and the plates of the 3MF in a multipart body."""
    held = body[body.index(b"PK\x03\x04") : body.rindex(b"PK\x05\x06") + 22]
    with zipfile.ZipFile(io.BytesIO(held)) as zf:
        return zf.read("3D/3dmodel.model").decode(), zf.read("Metadata/model_settings.config").decode()


async def test_the_slicer_gets_the_repeated_plate_and_arranges_it(sidecar, slice_eyes):
    """``auto_arrange`` off, as the dialog sends it by default: stacked copies are arranged all the same."""
    final = await slice_eyes(plate=2, copies=3, auto_arrange=False)

    assert final["status"] == "completed", final
    (body,) = sidecar.bodies
    assert b'name="arrange"' in body
    model, settings = model_sent(body)
    assert (model.count('<item objectid="4"'), model.count('<item objectid="2"')) == (6, 1)
    assert settings[settings.index('key="plater_id" value="2"') :].count("<model_instance>") == 6


async def test_one_copy_leaves_the_file_as_it_is(sidecar, slice_eyes):
    await slice_eyes(plate=2)

    (body,) = sidecar.bodies
    assert b'name="arrange"' not in body
    assert model_sent(body)[0].count("<item ") == 3


async def test_a_plate_the_file_does_not_have_is_refused_before_the_slicer(sidecar, slice_eyes):
    final = await slice_eyes(plate=5, copies=2)

    assert final["status"] == "failed"
    assert "no plate 5" in final["error_detail"]
    assert sidecar.bodies == []


@pytest.mark.parametrize(
    "answer",
    [NO_ROOM, {key: NO_ROOM[key] for key in ("message", "details")}],
    ids=["a numbered refusal", "an older sidecar's text"],
)
async def test_copies_that_do_not_fit_say_to_try_fewer(sidecar, slice_eyes, answer):
    sidecar.answer = httpx.Response(500, json=answer)

    final = await slice_eyes(plate=2, copies=40)

    assert (final["status"], final["error_status"]) == ("failed", 400)
    assert final["error_detail"] == (
        "The slicer could not arrange 40 copies on the plate: they may not all fit. Try fewer copies."
    )
    assert len(sidecar.bodies) == 1, "neither the original layout nor the file's own settings are tried"


async def test_copies_across_nozzle_classes_never_fall_back_to_the_stacked_layout(db_session):
    """The arrange such a slice forces gives way to the original layout (#3945) – where copies are stacked."""
    from backend.app.services.slicer_api import SlicerApiServerError

    asked: list[bool] = []

    class NoRoom(Sidecar):
        async def slice_with_profiles(self, **kwargs):
            asked.append(kwargs["arrange"])
            raise SlicerApiServerError(NO_ROOM["message"])

    with (
        slicer_patched(NoRoom()),
        patch("backend.app.services.slicer_3mf_convert.extract_source_printer_model", return_value="Bambu Lab A1"),
        pytest.raises(HTTPException) as refused,
    ):
        await library_routes._run_slicer_with_fallback(
            db_session, model_bytes=eyes(), model_filename="eyes.3mf", request=slice_request(plate=2, copies=2)
        )

    assert asked == [True]
    assert "could not arrange 2 copies" in refused.value.detail


async def test_copies_of_an_stl_point_to_assembling(async_client, slice_test_setup, presets, sidecar):  # noqa: F811
    answer = await async_client.post(
        f"/api/v1/library/files/{slice_test_setup['src_file_id']}/slice", json={**presets, "copies": 2}
    )
    final = await _wait_for_job(async_client, answer.json()["job_id"])

    assert final["status"] == "failed"
    assert "Assemble project" in final["error_detail"]
    assert sidecar.bodies == []


@pytest.mark.parametrize("fields", [{"copies": 0}, {"copies": 101}, {"copies": 2, "plate": 0}])
def test_what_cannot_be_copied_is_refused_up_front(fields):
    with pytest.raises(ValidationError):
        slice_request(**fields)


@pytest.mark.parametrize("copies, drawn", [(1, []), (3, [2])])
async def test_the_plates_picture_is_drawn_anew(sidecar, slice_eyes, monkeypatch, copies, drawn):
    """The source's picture shows one of what the file now prints several of."""
    asked = []

    async def preview(db, content, *, redraw=(), **_):
        asked.append(sorted(redraw))
        return content

    monkeypatch.setattr(library_routes, "sliced_preview", preview)
    monkeypatch.setattr(library_routes, "recoloured_plates", lambda *_: [])

    await slice_eyes(plate=2, copies=copies)

    assert asked == [drawn]


async def test_every_refusal_has_its_ukrainian():
    from backend.app.i18n.api_errors import translate_sentence
    from backend.app.services.plate_copies import PlateCopiesError, repeat_plate

    said = ["The slicer could not arrange 40 copies on the plate: they may not all fit. Try fewer copies."]
    empty = make_project_3mf([{"id": 2, "name": "Body.stl", "items": [(1, 1)]}], [[(2, 0)], []])
    for source, plate, copies in ((eyes(), 7, 2), (empty, 2, 2), (eyes(), 1, 101), (b"solid", 1, 2)):
        with pytest.raises(PlateCopiesError) as refused:
            repeat_plate(source, plate, copies)
        said.append(str(refused.value))
    for sentence in said:
        assert translate_sentence(sentence, "uk") != sentence, sentence
