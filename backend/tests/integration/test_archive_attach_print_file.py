"""``POST /archives/{id}/print-file``: a person completes an archive whose 3MF was never found (upstream #4024).

A print saved on the card under a name other than its project's leaves an archive without a file. The sliced
3MF a person gives fills it in through the one door a recovered file takes, from the plate the print ran.
"""

from __future__ import annotations

import zipfile
from io import BytesIO
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.models.archive import PrintArchive
from backend.app.services import archive_download_retry as retry_module, model_import
from backend.tests.integration.test_workshop_library_rights import _jwt, _user

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

GRAMS = {1: 12.5, 2: 99.0}


def _sliced(plates=(1, 2), *, gcode=True) -> bytes:
    body = "".join(
        f'<plate><metadata key="index" value="{n}"/><metadata key="prediction" value="3600"/>'
        f'<metadata key="weight" value="{GRAMS[n]}"/></plate>'
        for n in plates
    )
    out = BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        zf.writestr("Metadata/slice_info.config", f"<config>{body}</config>")
        if gcode:
            for n in plates:
                zf.writestr(f"Metadata/plate_{n}.gcode", "G28\n")
                zf.writestr(f"Metadata/plate_{n}.png", f"picture {n}")
    return out.getvalue()


@pytest.fixture(autouse=True)
def _farm(monkeypatch, tmp_path, test_engine):
    from backend.app.core.config import settings

    monkeypatch.setattr(settings, "base_dir", tmp_path)
    monkeypatch.setattr(settings, "archive_dir", tmp_path / "archive")
    monkeypatch.setattr(retry_module, "async_session", async_sessionmaker(test_engine, class_=AsyncSession))
    monkeypatch.setattr(retry_module.ws_manager, "send_archive_updated", AsyncMock())


@pytest.fixture
async def lost(db_session, printer_factory):
    async def make(**values) -> PrintArchive:
        printer = await printer_factory()
        row = PrintArchive(
            **{
                "printer_id": printer.id,
                "filename": "/data/Metadata/plate_2.gcode",
                "file_path": "",
                "file_size": 0,
                "print_name": "HP & MP",
                "status": "completed",
                "plate_index": 2,
                "extra_data": {"no_3mf_available": True, "no_3mf_reason": "not_found", "_print_data": {"a": 1}},
                **values,
            }
        )
        db_session.add(row)
        await db_session.commit()
        return row

    return make


async def _attach(client, archive_id: int, content: bytes, name: str = "HP and MP.gcode.3mf", headers=None):
    return await client.post(
        f"/api/v1/archives/{archive_id}/print-file",
        files={"file": (name, content, "application/octet-stream")},
        headers=headers,
    )


async def _row(db_session, archive_id: int) -> PrintArchive:
    db_session.expire_all()
    return await db_session.get(PrintArchive, archive_id)


async def test_the_file_fills_the_archive_from_the_plate_that_ran(async_client, db_session, lost, tmp_path):
    archive_id = (await lost()).id
    given = _sliced()  # once: a ZIP carries the time it was made

    response = await _attach(async_client, archive_id, given)

    assert response.status_code == 200, response.text
    assert response.json() == {"status": "attached", "filename": "HP and MP.gcode.3mf"}
    row = await _row(db_session, archive_id)
    assert (tmp_path / row.file_path).read_bytes() == given
    assert (row.plate_index, row.filament_used_grams, row.status) == (2, 99.0, "completed")
    assert "no_3mf_available" not in row.extra_data and row.extra_data["_print_data"] == {"a": 1}
    retry_module.ws_manager.send_archive_updated.assert_awaited_once()
    assert list(model_import.staging_dir().iterdir()) == []


async def test_an_archive_that_has_its_file_keeps_it(async_client, db_session, lost):
    archive_id = (await lost(file_path="archive/1/x/x.3mf")).id
    response = await _attach(async_client, archive_id, _sliced())
    assert response.status_code == 409
    assert (await _row(db_session, archive_id)).file_path == "archive/1/x/x.3mf"


async def test_the_file_the_printer_gave_meanwhile_wins(async_client, db_session, lost, monkeypatch):
    """The print start's own download may land while the upload is on its way."""
    archive_id = (await lost()).id
    maker = async_sessionmaker(db_session.bind, class_=AsyncSession)

    async def arrived(*args, **kwargs):
        async with maker() as other:
            (await other.get(PrintArchive, archive_id)).file_path = "archive/1/y/y.3mf"
            await other.commit()
        return await attach(*args, **kwargs)

    attach = retry_module.archive_download_retry.attach_given_file
    monkeypatch.setattr(retry_module.archive_download_retry, "attach_given_file", arrived)
    response = await _attach(async_client, archive_id, _sliced())
    assert response.status_code == 409, response.text
    assert (await _row(db_session, archive_id)).file_path == "archive/1/y/y.3mf"


@pytest.mark.parametrize(
    ("content", "name", "plate", "said"),
    [
        (_sliced(gcode=False), "a.3mf", 2, "no G-code"),
        (b"PK\x03\x04 broken", "a.3mf", 2, "not a readable 3MF"),
        (_sliced((1,)), "a.3mf", 2, "plate 2"),
        (_sliced(), "a.3mf", None, "several sliced plates"),
        (_sliced(), "a.stl", 2, ".3mf"),
    ],
)
async def test_a_file_that_is_not_this_print_is_refused(async_client, db_session, lost, content, name, plate, said):
    archive_id = (await lost(plate_index=plate)).id
    response = await _attach(async_client, archive_id, content, name)
    assert response.status_code == 400, response.text
    assert said in response.json()["detail"]
    row = await _row(db_session, archive_id)
    assert (row.file_path, row.extra_data["no_3mf_reason"]) == ("", "not_found")


async def test_one_sliced_plate_needs_no_known_plate(async_client, db_session, lost):
    archive_id = (await lost(plate_index=None)).id
    response = await _attach(async_client, archive_id, _sliced((1,)))
    assert response.status_code == 200, response.text
    row = await _row(db_session, archive_id)
    assert (row.plate_index, row.filament_used_grams) == (1, 12.5)


async def test_an_archive_of_a_deleted_printer_can_be_completed(async_client, db_session, lost):
    archive_id = (await lost(printer_id=None)).id
    response = await _attach(async_client, archive_id, _sliced())
    assert response.status_code == 200, response.text
    assert (await _row(db_session, archive_id)).filament_used_grams == 99.0


async def test_while_the_printer_is_being_asked_the_person_waits(async_client, lost, monkeypatch):
    archive_id = (await lost()).id
    monkeypatch.setattr(retry_module.archive_download_retry, "_in_progress", {archive_id})
    assert (await _attach(async_client, archive_id, _sliced())).status_code == 409


async def test_somebody_elses_archive_is_not_found(async_client, db_session, lost):
    owner = await _user(db_session, "owner", ["archives:update_own"])
    other = await _user(db_session, "other", ["archives:update_own"])
    archive_id = (await lost(created_by_id=owner.id)).id
    assert (await _attach(async_client, archive_id, _sliced(), headers=await _jwt(other.username))).status_code == 404
    assert (await _attach(async_client, archive_id, _sliced(), headers=await _jwt(owner.username))).status_code == 200


@pytest.mark.parametrize(("status", "loaded"), [("completed", 0), ("printing", 1), ("paused", 1)])
async def test_only_a_running_prints_objects_reach_the_printer(async_client, lost, monkeypatch, status, loaded):
    """The live object list is the current print's: an earlier print's file must not replace it."""
    seen = []
    monkeypatch.setattr(
        "backend.app.services.archive.load_objects_from_archive_into_state", lambda row, _printer: seen.append(row.id)
    )
    archive_id = (await lost(status=status)).id
    assert (await _attach(async_client, archive_id, _sliced())).status_code == 200
    assert seen == [archive_id] * loaded


async def test_a_running_print_stays_recognised_under_the_printers_name(async_client, db_session, lost):
    """The given file has its own name; the run is known by the one the printer reported."""
    from datetime import datetime, timedelta, timezone

    from backend.app.services.print_reconciliation import _reconcile

    began = datetime.now(timezone.utc) - timedelta(hours=2)
    row = await lost(
        status="printing",
        created_at=began,
        started_at=began,
        subtask_id="777",
        extra_data={"original_subtask": "HP &amp; MP", "_print_data": {"filename": "/data/Metadata/plate_2.gcode"}},
    )
    archive_id, printer_id = row.id, row.printer_id
    assert (await _attach(async_client, archive_id, _sliced(), "my own export.gcode.3mf")).status_code == 200
    await _row(db_session, archive_id)

    await _reconcile(db_session, printer_id, "RUNNING", "/data/Metadata/plate_2.gcode", "777", "HP &amp; MP")
    await db_session.commit()
    row = await _row(db_session, archive_id)
    assert (row.status, row.filename) == ("printing", "my own export.gcode.3mf")

    # Another job on the printer still closes it.
    await _reconcile(db_session, printer_id, "RUNNING", "/data/Metadata/plate_2.gcode", "778", "Another")
    await db_session.commit()
    assert (await _row(db_session, archive_id)).status == "cancelled"


async def test_a_file_removed_by_retention_comes_back_only_as_itself(async_client, db_session, lost, tmp_path):
    """The archive knows its bytes: later prints of the design share the file through that hash."""
    import hashlib

    mine = _sliced()
    digest = hashlib.sha256(mine).hexdigest()
    archive_id = (
        await lost(
            status="failed",
            filename="design.gcode.3mf",
            print_name="Named by a person",
            stopped_progress=50.0,
            filament_used_grams=20.0,
            filament_type="PETG",
            cost=1.0,
            content_hash="b" * 64,  # what a patched dispatch sent
            source_content_hash=digest,
            extra_data={"kept": 1},
        )
    ).id

    refused = await _attach(async_client, archive_id, _sliced((2,)))
    assert refused.status_code == 400 and "same file" in refused.json()["detail"], refused.text
    assert (await _row(db_session, archive_id)).file_path == ""

    response = await _attach(async_client, archive_id, mine, "renamed.3mf")
    assert response.status_code == 200, response.text
    row = await _row(db_session, archive_id)
    assert (tmp_path / row.file_path).read_bytes() == mine
    assert (row.print_name, row.filename, row.filament_used_grams, row.filament_type, row.cost) == (
        "Named by a person",
        "design.gcode.3mf",
        20.0,
        "PETG",
        1.0,
    )
    assert (row.content_hash, row.source_content_hash, row.extra_data["kept"]) == ("b" * 64, digest, 1)
    assert [plate["index"] for plate in row.extra_data["plates"]] == [1, 2]


async def test_the_retry_does_not_store_other_bytes_either(db_session, lost, tmp_path):
    from backend.app.services.archive import ArchiveService

    archive_id = (await lost(content_hash="a" * 64, source_content_hash="a" * 64)).id
    found = tmp_path / "found.3mf"
    found.write_bytes(_sliced())
    assert not await ArchiveService(db_session).attach_3mf_to_archive(archive_id, found, "found.3mf")
    assert (await _row(db_session, archive_id)).file_path == ""


@pytest.mark.parametrize("plates, plate", [((1, 2), None), ((2,), 2)])
async def test_the_same_file_comes_back_when_the_plate_is_not_known(
    async_client, db_session, lost, tmp_path, plates, plate
):
    """Older rows and older Git backups name no plate: the bytes are proof enough, and the plate is not guessed."""
    import hashlib

    mine = _sliced(plates)
    digest = hashlib.sha256(mine).hexdigest()
    known = {"plate_index": None, "content_hash": digest, "source_content_hash": digest, "extra_data": None}
    archive_id = (await lost(filament_used_grams=99.0, **known)).id
    response = await _attach(async_client, archive_id, mine)
    assert response.status_code == 200, response.text
    row = await _row(db_session, archive_id)
    assert (tmp_path / row.file_path).read_bytes() == mine
    assert (row.plate_index, row.filament_used_grams) == (plate, 99.0)
    assert [p["index"] for p in row.extra_data["plates"]] == list(plates)
    # No picture of a plate nobody named, on the row or on the disk.
    pictures = list((tmp_path / row.file_path).parent.glob("thumbnail*"))
    assert bool(row.thumbnail_path) == bool(pictures) == (plate is not None)


async def test_a_name_every_print_has_recognises_none(db_session, lost):
    from datetime import datetime, timedelta, timezone

    from backend.app.services.print_reconciliation import _reconcile

    began = datetime.now(timezone.utc) - timedelta(hours=2)
    generic = "/data/Metadata/plate_2.gcode"
    row = await lost(
        status="printing",
        created_at=began,
        started_at=began,
        filename="found.gcode.3mf",
        extra_data={"original_subtask": "Lamp", "_print_data": {"filename": generic}},
    )
    archive_id, printer_id = row.id, row.printer_id
    await _reconcile(db_session, printer_id, "FINISH", generic, "", "")
    await db_session.commit()
    assert (await _row(db_session, archive_id)).status == "cancelled"


async def test_a_running_print_reported_without_a_title_stays_recognised(async_client, db_session, lost):
    from datetime import datetime, timedelta, timezone

    from backend.app.services.print_reconciliation import _reconcile

    began = datetime.now(timezone.utc) - timedelta(hours=2)
    reported = "/sdcard/job.gcode.3mf"
    row = await lost(
        status="printing",
        created_at=began,
        started_at=began,
        subtask_id="777",
        filename=reported,
        extra_data={"original_subtask": "", "_print_data": {"filename": reported}},
    )
    archive_id, printer_id = row.id, row.printer_id
    assert (await _attach(async_client, archive_id, _sliced(), "my own export.gcode.3mf")).status_code == 200
    await _row(db_session, archive_id)

    await _reconcile(db_session, printer_id, "RUNNING", reported, "777", "")
    await db_session.commit()
    assert (await _row(db_session, archive_id)).status == "printing"

    await _reconcile(db_session, printer_id, "RUNNING", "/sdcard/other.gcode.3mf", "778", "")
    await db_session.commit()
    assert (await _row(db_session, archive_id)).status == "cancelled"
