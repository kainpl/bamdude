"""A calibration print's 3MF goes once its filament is charged and its session is over.

Step 6 of vault ``60-specs/calibration-print-not-an-archive-entry-spec`` (agreed r4, consilium
N1 / R3-1): two durable facts — the usage closed by the accounting side, the session terminal
through its one setter — and whichever is committed second prunes. The row stays;
``no_3mf_available`` is never set; a file another row references stays on disk.
"""

from __future__ import annotations

import pytest

from backend.app.core.config import settings
from backend.app.models.archive import PrintArchive
from backend.app.models.calibration_session import CalibrationSession
from backend.app.services import calibration_archive_prune

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


async def _session(db_session, printer_id: int, status: str) -> CalibrationSession:
    session = CalibrationSession(
        printer_id=printer_id,
        cali_mode="pa_line",
        method="manual",
        nozzle_diameter=0.4,
        nozzle_volume_type="standard",
        filaments_json="[]",
        status=status,
    )
    db_session.add(session)
    await db_session.commit()
    await db_session.refresh(session)
    return session


async def _calibration_row(db_session, archive_factory, printer_id, session_id, name="cali.gcode.3mf", **over):
    stored = f"archive/2026/{name.split('.')[0]}/{name}"
    path = settings.base_dir / stored
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"3mf")
    (path.parent / f"{name}.gcode.md5").write_text("x")
    archive = await archive_factory(
        printer_id,
        file_path=stored,
        is_calibration=True,
        calibration_session_id=session_id,
        **{"status": "completed", **over},
    )
    return archive, path


async def _row(db_session, archive_id) -> PrintArchive:
    return await db_session.get(PrintArchive, archive_id, populate_existing=True)


async def test_usage_first_then_the_session_end_prunes(db_session, archive_factory, printer_factory):
    from backend.app.services.calibration_service import _set_session_status

    printer = await printer_factory()
    session = await _session(db_session, printer.id, "awaiting_user_input")
    archive, path = await _calibration_row(db_session, archive_factory, printer.id, session.id)

    await calibration_archive_prune.usage_closed(archive.id)
    assert path.exists()  # the wizard still waits for the K

    await _set_session_status(db_session, session, "saved")
    row = await _row(db_session, archive.id)
    assert row.file_path == "" and not path.exists() and not path.parent.exists()
    assert not row.extra_data.get("no_3mf_available")  # set only after a failed download
    assert row.extra_data[calibration_archive_prune.USAGE_CLOSED] is True


async def test_session_end_first_then_the_usage_prunes(db_session, archive_factory, printer_factory):
    from backend.app.services.calibration_service import _set_session_status

    printer = await printer_factory()
    session = await _session(db_session, printer.id, "running")
    archive, path = await _calibration_row(db_session, archive_factory, printer.id, session.id)

    await _set_session_status(db_session, session, "saved")  # a tower: saved at the completion's reconcile
    assert path.exists()  # its filament is not charged yet

    await calibration_archive_prune.usage_closed(archive.id)
    assert (await _row(db_session, archive.id)).file_path == "" and not path.exists()


async def test_a_running_row_or_an_ordinary_row_keeps_its_3mf(db_session, archive_factory, printer_factory):
    printer = await printer_factory()
    session = await _session(db_session, printer.id, "cancelled")
    printing, path = await _calibration_row(
        db_session, archive_factory, printer.id, session.id, name="busy.gcode.3mf", status="printing"
    )
    ordinary = await archive_factory(printer.id, file_path="archive/2026/keep/keep.3mf")

    await calibration_archive_prune.usage_closed(printing.id)
    await calibration_archive_prune.usage_closed(ordinary.id)
    assert path.exists() and (await _row(db_session, printing.id)).file_path
    assert (await _row(db_session, ordinary.id)).file_path == "archive/2026/keep/keep.3mf"
    assert not (await _row(db_session, ordinary.id)).extra_data


async def test_a_shared_file_stays_on_disk(db_session, archive_factory, printer_factory):
    from backend.app.services.calibration_service import _set_session_status

    printer = await printer_factory()
    session = await _session(db_session, printer.id, "running")
    archive, path = await _calibration_row(db_session, archive_factory, printer.id, session.id)
    twin = await archive_factory(printer.id, file_path=archive.file_path, is_calibration=True)

    await calibration_archive_prune.usage_closed(archive.id)
    await _set_session_status(db_session, session, "printed")
    assert (await _row(db_session, archive.id)).file_path == ""
    assert path.exists()  # the twin still points at it
    assert (await _row(db_session, twin.id)).file_path


async def test_the_prune_holds_its_row_before_the_path_lock(db_session, archive_factory, printer_factory, monkeypatch):
    """A26 / L0(d): a taker of the file-path lock holds every row lock first (as the attach does), so its
    own archive row is ``FOR UPDATE`` before it enters the path lock."""
    from backend.app.core.lock_ledger import ledger
    from backend.app.services import archive_write_scope

    printer = await printer_factory()
    session = await _session(db_session, printer.id, "saved")
    archive, _ = await _calibration_row(
        db_session, archive_factory, printer.id, session.id, extra_data={calibration_archive_prune.USAGE_CLOSED: True}
    )
    real = archive_write_scope.archive_file_reference_scope
    held_on_entry = []

    def spy(db, file_path):
        held_on_entry.append(ledger(db).holds("print_archives", archive.id))
        return real(db, file_path)

    monkeypatch.setattr(archive_write_scope, "archive_file_reference_scope", spy)
    assert await calibration_archive_prune._prune_if_due(archive.id) is True
    assert held_on_entry[0] is True  # the prune's own row; the post-commit check holds none
