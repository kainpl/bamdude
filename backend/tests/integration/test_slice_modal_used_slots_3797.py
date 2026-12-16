"""The slice modal offers the slots the slice job keeps (upstream #3797).

For an unsliced project the modal asked a preview slice, on the file's own
settings, which slots the plate prints with, and disabled the rest. The slice
job decides from the file instead (``plate_used_slots``) and copies its lowest
used slot over every other one. A MakerWorld X1C project with its only object
on extruder 4 previewed as slot 1: the modal disabled slot 4, the job anchored
on it, and the user's PLA for slot 1 gave way to the ABS baked into slot 4.

Enabling both slots would not have been enough: slot 4 is auto-picked by its
declared type (ABS), and the job would still overwrite the pick for slot 1.
The preview slice now answers only a file that does not say.
"""

from __future__ import annotations

import io
import json
import zipfile
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient

from backend.app.models.library import LibraryFile

pytestmark = pytest.mark.integration

MODEL_SETTINGS = """<?xml version="1.0" encoding="UTF-8"?>
<config>
  <object id="2">
    <metadata key="name" value="UFO"/>
    <metadata key="extruder" value="4"/>
  </object>
  <plate>
    <metadata key="plater_id" value="1"/>
    <model_instance>
      <metadata key="object_id" value="2"/>
      <metadata key="instance_id" value="0"/>
    </model_instance>
  </plate>
</config>"""

# What the preview slice answered for the reporter's file.
PREVIEW_SLOT_1 = [{"slot_id": 1, "type": "PLA", "color": "#5F6367", "used_grams": 71.8}]


def _unsliced_object_on_extruder_4(model_settings: str | None = MODEL_SETTINGS) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("3D/3dmodel.model", "<model/>")
        zf.writestr(
            "Metadata/project_settings.config",
            json.dumps(
                {
                    "filament_type": ["PLA", "PLA", "PC", "ABS", "PLA"],
                    "filament_colour": ["#5F6367", "#FFFFFF", "#000000", "#898989", "#FFFFFF"],
                }
            ),
        )
        if model_settings is not None:
            zf.writestr("Metadata/model_settings.config", model_settings)
    return buf.getvalue()


def _enabled(filaments: list[dict]) -> list[int]:
    return [f["slot_id"] for f in filaments if f["used_in_plate"]]


async def _library_file(db_session, tmp_path, content: bytes) -> int:
    src = tmp_path / "library" / "files" / "ufo.3mf"
    src.parent.mkdir(parents=True)
    src.write_bytes(content)
    lib = LibraryFile(
        filename="ufo.3mf", file_path=str(src.relative_to(tmp_path)), file_type="3mf", file_size=src.stat().st_size
    )
    db_session.add(lib)
    await db_session.commit()
    await db_session.refresh(lib)
    return lib.id


async def _library_requirements(async_client: AsyncClient, tmp_path, file_id: int, preview: AsyncMock) -> list[dict]:
    from backend.app.core.config import settings

    with (
        patch.object(settings, "base_dir", tmp_path),
        patch("backend.app.api.routes.library._try_preview_slice_filaments", preview),
    ):
        r = await async_client.get(f"/api/v1/library/files/{file_id}/filament-requirements?plate_id=1&full_slots=true")
    assert r.status_code == 200, r.text
    return r.json()["filaments"]


async def test_library_modal_offers_the_slot_the_job_keeps(async_client: AsyncClient, db_session, tmp_path):
    file_id = await _library_file(db_session, tmp_path, _unsliced_object_on_extruder_4())
    preview = AsyncMock(return_value=PREVIEW_SLOT_1)

    filaments = await _library_requirements(async_client, tmp_path, file_id, preview)

    assert [f["slot_id"] for f in filaments] == [1, 2, 3, 4, 5]
    # Only slot 4: a pick for slot 1 would be overwritten by the job.
    assert _enabled(filaments) == [4]
    # The file answered, so no preview slice was run for it.
    preview.assert_not_awaited()


async def test_library_modal_asks_the_preview_when_the_file_does_not_say(
    async_client: AsyncClient, db_session, tmp_path
):
    file_id = await _library_file(db_session, tmp_path, _unsliced_object_on_extruder_4(model_settings=None))
    preview = AsyncMock(return_value=PREVIEW_SLOT_1)

    filaments = await _library_requirements(async_client, tmp_path, file_id, preview)

    assert _enabled(filaments) == [1]
    preview.assert_awaited_once()


async def test_archive_modal_offers_the_slot_the_job_keeps(
    async_client: AsyncClient, printer_factory, archive_factory, tmp_path
):
    from backend.app.core.config import settings

    (tmp_path / "ufo.3mf").write_bytes(_unsliced_object_on_extruder_4())
    printer = await printer_factory(model="P2S")
    archive = await archive_factory(printer.id, file_path="ufo.3mf")

    preview = AsyncMock(return_value=PREVIEW_SLOT_1)
    with (
        patch.object(settings, "base_dir", tmp_path),
        patch("backend.app.api.routes.archives._try_preview_slice_filaments", preview),
    ):
        r = await async_client.get(f"/api/v1/archives/{archive.id}/filament-requirements", params={"plate_id": 1})
    assert r.status_code == 200, r.text
    assert _enabled(r.json()["filaments"]) == [4]
    preview.assert_not_awaited()


# Object 2 switches its own supports on and one of its parts picks slot 2 for its walls.
MODEL_SETTINGS_OWN = MODEL_SETTINGS.replace(
    '<metadata key="extruder" value="4"/>',
    '<metadata key="extruder" value="4"/>\n    <metadata key="enable_support" value="1"/>\n'
    '    <part id="1" subtype="normal_part"><metadata key="wall_filament" value="2"/></part>',
)
OWN = [{"own": {"enable_support": "1"}, "parts": [{"wall_filament": "2"}]}]


async def test_library_modal_gets_what_the_plates_objects_set_for_themselves(
    async_client: AsyncClient, db_session, tmp_path
):
    """The dialog lays them over its own settings, as the slice route does.

    The rows name what the plate's objects are made of; the slots their own
    settings print with come in ``object_slot_settings``, and the dialog counts
    them over its own settings (``plateProcessFilamentSlots``) – the slot 2 a
    part picks for its walls included.
    """
    from backend.app.core.config import settings

    file_id = await _library_file(db_session, tmp_path, _unsliced_object_on_extruder_4(MODEL_SETTINGS_OWN))
    with patch.object(settings, "base_dir", tmp_path):
        r = await async_client.get(f"/api/v1/library/files/{file_id}/filament-requirements?plate_id=1&full_slots=true")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["object_slot_settings"] == OWN
    assert _enabled(body["filaments"]) == [4]


async def test_archive_modal_gets_what_the_plates_objects_set_for_themselves(
    async_client: AsyncClient, printer_factory, archive_factory, tmp_path
):
    from backend.app.core.config import settings

    (tmp_path / "ufo.3mf").write_bytes(_unsliced_object_on_extruder_4(MODEL_SETTINGS_OWN))
    printer = await printer_factory(model="P2S")
    archive = await archive_factory(printer.id, file_path="ufo.3mf")
    with patch.object(settings, "base_dir", tmp_path):
        r = await async_client.get(f"/api/v1/archives/{archive.id}/filament-requirements", params={"plate_id": 1})
    assert r.status_code == 200, r.text
    assert r.json()["object_slot_settings"] == OWN


# The same project saved after a slice: its slice_info names what the plate printed with.
SLICE_INFO_SLOT_4 = """<?xml version="1.0" encoding="UTF-8"?>
<config>
  <plate>
    <metadata key="index" value="1"/>
    <filament id="4" type="ABS" color="#898989" used_m="1.20" used_g="3.60"/>
  </plate>
</config>"""


def _sliced_object_on_extruder_4(model_settings: str) -> bytes:
    buf = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(_unsliced_object_on_extruder_4(model_settings))) as src,
        zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf,
    ):
        for name in src.namelist():
            zf.writestr(name, src.read(name))
        zf.writestr("Metadata/slice_info.config", SLICE_INFO_SLOT_4)
    return buf.getvalue()


async def test_a_sliced_library_file_gets_what_the_plates_objects_set_for_themselves(
    async_client: AsyncClient, db_session, tmp_path
):
    """slice_info answers the plate's slots; the slice still lays the objects' own settings, so the dialog gets them."""
    from backend.app.core.config import settings

    file_id = await _library_file(db_session, tmp_path, _sliced_object_on_extruder_4(MODEL_SETTINGS_OWN))
    with patch.object(settings, "base_dir", tmp_path):
        r = await async_client.get(f"/api/v1/library/files/{file_id}/filament-requirements?plate_id=1&full_slots=true")
    assert r.status_code == 200, r.text
    body = r.json()
    # The file's own answer stands; the dialog opens the objects' slots from object_slot_settings.
    assert _enabled(body["filaments"]) == [4]
    assert body["object_slot_settings"] == OWN


async def test_a_sliced_archive_gets_what_the_plates_objects_set_for_themselves(
    async_client: AsyncClient, printer_factory, archive_factory, tmp_path
):
    from backend.app.core.config import settings

    (tmp_path / "ufo.3mf").write_bytes(_sliced_object_on_extruder_4(MODEL_SETTINGS_OWN))
    printer = await printer_factory(model="P2S")
    archive = await archive_factory(printer.id, file_path="ufo.3mf")
    with patch.object(settings, "base_dir", tmp_path):
        r = await async_client.get(f"/api/v1/archives/{archive.id}/filament-requirements", params={"plate_id": 1})
    assert r.status_code == 200, r.text
    body = r.json()
    assert _enabled(body["filaments"]) == [4]
    assert body["object_slot_settings"] == OWN


def test_a_slice_without_a_plate_is_logged_as_plate_one(caplog):
    """The sidecar slices plate 1 when none is named (``--slice 1``), so the log says so, not "all"."""
    import logging

    from backend.app.services.slicer_api import _log_slice_request

    with caplog.at_level(logging.INFO, logger="backend.app.services.slicer_api"):
        _log_slice_request("ufo.3mf", b"x", plate=None, profiles=3)
        _log_slice_request("ufo.3mf", b"x", plate=0, profiles=3)

    assert [r.getMessage().split(" plate=")[1].split(" with")[0] for r in caplog.records] == ["default (1)", "0"]


@pytest.mark.parametrize("door", ["library", "archive"])
async def test_the_file_is_read_off_the_event_loop(
    door, async_client: AsyncClient, db_session, printer_factory, archive_factory, tmp_path
):
    """Both halves of the answer run in worker threads: a large project takes real time to inflate and parse."""
    import threading

    from backend.app.core.config import settings
    from backend.app.services import dialog_filaments

    threads: dict[str, int] = {}
    real_read, real_finish = dialog_filaments.read_plate_filaments, dialog_filaments.finish_plate_filaments

    def read(*args):
        threads["read"] = threading.get_ident()
        return real_read(*args)

    def finish(*args):
        threads["finish"] = threading.get_ident()
        return real_finish(*args)

    if door == "library":
        file_id = await _library_file(db_session, tmp_path, _unsliced_object_on_extruder_4())
        url, params = f"/api/v1/library/files/{file_id}/filament-requirements", {"plate_id": 1, "full_slots": "true"}
    else:
        (tmp_path / "ufo.3mf").write_bytes(_unsliced_object_on_extruder_4())
        archive = await archive_factory((await printer_factory(model="P2S")).id, file_path="ufo.3mf")
        url, params = f"/api/v1/archives/{archive.id}/filament-requirements", {"plate_id": 1}
    with (
        patch.object(settings, "base_dir", tmp_path),
        patch.object(dialog_filaments, "read_plate_filaments", read),
        patch.object(dialog_filaments, "finish_plate_filaments", finish),
    ):
        r = await async_client.get(url, params=params)
    assert r.status_code == 200, r.text
    assert _enabled(r.json()["filaments"]) == [4]
    assert set(threads) == {"read", "finish"}
    assert threading.get_ident() not in threads.values()
