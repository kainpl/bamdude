"""The records follow the printer and the database they describe (spec reprint-from-printer-storage §10)."""

from __future__ import annotations

import inspect
import sqlite3

from httpx import AsyncClient
from sqlalchemy import func, select

from backend.app.models.printer_file_record import PrinterFileRecord
from backend.app.services import printer_file_reuse as reuse


async def _a_record(printer_id: int, path: str = "/job.3mf") -> int:
    return await reuse.write_upload_obligation(
        printer_id,
        "external",
        path,
        archive_id=5,
        archive_identity="id-5",
        source_hash="s" * 64,
        content_hash="c" * 64,
    )


async def test_deleting_a_printer_removes_its_records(async_client: AsyncClient, printer_factory, db_session):
    doomed, keeper = await printer_factory(), await printer_factory()
    doomed_id, keeper_id = doomed.id, keeper.id
    await _a_record(doomed_id)
    await _a_record(doomed_id, "/cache/old.3mf")
    kept = await _a_record(keeper_id)

    response = await async_client.delete(f"/api/v1/printers/{doomed_id}?delete_archives=true")

    assert response.status_code == 200, response.text
    db_session.expire_all()
    rows = (await db_session.execute(select(PrinterFileRecord.id, PrinterFileRecord.printer_id))).all()
    assert [tuple(r) for r in rows] == [(kept, keeper_id)]


def _copy(tmp_path, *, with_table: bool):
    path = tmp_path / "prepared.db"
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        if with_table:
            conn.execute("CREATE TABLE printer_file_records (id INTEGER PRIMARY KEY, printer_id INTEGER, path TEXT)")
            conn.executemany(
                "INSERT INTO printer_file_records (printer_id, path) VALUES (?, ?)", [(1, "/a.3mf"), (2, "/b.3mf")]
            )
        conn.commit()
    finally:
        conn.close()
    return path


def _count(path) -> int:
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT COUNT(*) FROM printer_file_records").fetchone()[0]
    finally:
        conn.close()


def test_a_restore_clears_the_records(tmp_path):
    """A restored database knows nothing of what lies on the printers now: its records go before it is used."""
    path = _copy(tmp_path, with_table=True)
    reuse.clear_in_prepared_copy(path)
    assert _count(path) == 0


def test_a_restore_of_a_copy_without_the_table_changes_nothing(tmp_path):
    path = _copy(tmp_path, with_table=False)
    reuse.clear_in_prepared_copy(path)
    conn = sqlite3.connect(path)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    finally:
        conn.close()
    assert tables == {"settings"}


def test_the_restore_route_clears_the_prepared_copy():
    from backend.app.api.routes import settings as settings_routes

    source = inspect.getsource(settings_routes._restore_backup)
    assert "_file_work(clear_in_prepared_copy, prepared.path)" in source.replace("printer_file_reuse.", "")


def test_the_archive_id_has_a_numeric_reference_policy():
    import json
    from pathlib import Path

    policies = json.loads(
        (Path(reuse.__file__).resolve().parents[1] / "data" / "content_delete_numeric_reference_policy.json").read_text(
            encoding="utf-8"
        )
    )
    flat = json.dumps(policies)
    assert "printer_file_records.archive_id" in flat


async def test_forget_printer_runs_in_the_callers_transaction(db_session, printer_factory):
    printer_id = (await printer_factory()).id
    await _a_record(printer_id)
    await reuse.forget_printer(db_session, printer_id)
    await db_session.rollback()
    assert await db_session.scalar(select(func.count()).select_from(PrinterFileRecord)) == 1
    await reuse.forget_printer(db_session, printer_id)
    await db_session.commit()
    assert await db_session.scalar(select(func.count()).select_from(PrinterFileRecord)) == 0
