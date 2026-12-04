"""«N jobs on the previous version» (spec library-file-new-version r3, §5).

A waiting job is on the previous version when its own captured copy has a hash other than the file's current one;
a job without its own copy prints the current file and is counted apart. Only waiting jobs inside the caller's
printers count; a file on a share whose stored hash may be stale has no lag at all. One query per page.
"""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest
from sqlalchemy import event

from backend.app.api.routes.library import to_absolute_path
from backend.app.models.product import Product
from backend.app.services import version_lag
from backend.tests.integration.test_swap_library_ingest import clean_spool_state, sessions  # noqa: F401
from backend.tests.integration.test_version_migration_apply import (
    NEW,
    OLD,
    a_file,
    a_printer,
    auto_row,
    old_source,
    printer_row,
)

pytestmark = pytest.mark.integration

NO_COPY = SimpleNamespace(id=None)


async def test_lag_counts_only_pending_in_scope(db_session, printer_factory):
    file = await a_file(db_session, NEW)
    old = await old_source(db_session, OLD)
    current = await old_source(db_session, NEW)
    mine = await a_printer(printer_factory, db_session)
    theirs = await a_printer(printer_factory, db_session)
    printing = printer_row(mine, file, old, position=2)
    printing.status = "printing"
    db_session.add_all(
        [
            printer_row(mine, file, old, position=1),
            printer_row(theirs, file, old, position=1),
            printing,
            printer_row(mine, file, current, position=3),
            printer_row(mine, file, NO_COPY, position=4),
            auto_row(file, old, position=1),
            auto_row(file, old, position=2, status="completed"),
        ]
    )
    await db_session.flush()

    lags = await version_lag.lag_for_files(db_session, [file.id], frozenset({mine.id}))
    everything = await version_lag.lag_for_files(db_session, [file.id], None)

    assert lags[file.id] == version_lag.VersionLag(pending_on_previous=2, prints_current_file=1)
    assert everything[file.id] == version_lag.VersionLag(pending_on_previous=3, prints_current_file=1)


async def test_file_without_waiting_work_has_zero_lag(db_session):
    file = await a_file(db_session, NEW)
    await db_session.flush()

    lags = await version_lag.lag_for_files(db_session, [file.id], None)

    assert lags[file.id] == version_lag.VersionLag(pending_on_previous=0, prints_current_file=0)


async def test_lag_absent_while_share_hash_is_stale(db_session):
    file = await a_file(db_session, NEW)
    old = await old_source(db_session, OLD)
    db_session.add(auto_row(file, old))
    file.is_external = True
    path = to_absolute_path(file.file_path)
    stat = os.stat(path)
    file.file_size = stat.st_size
    from backend.app.api.routes.library import _mtime_to_utc

    file.fs_modified_at = _mtime_to_utc(stat.st_mtime_ns / 1e9)
    await db_session.flush()

    fresh = await version_lag.lag_for_files(db_session, [file.id], None)
    path.write_bytes(OLD)  # the share changed under it; no scan has hashed it yet
    stale = await version_lag.lag_for_files(db_session, [file.id], None)

    assert fresh[file.id] == version_lag.VersionLag(pending_on_previous=1, prints_current_file=0)
    assert stale[file.id] is None


async def test_lag_reader_is_one_query_per_page(db_session):
    files = [await a_file(db_session, NEW) for _ in range(5)]
    old = await old_source(db_session, OLD)
    db_session.add_all([auto_row(f, old) for f in files])
    await db_session.flush()
    statements: list[str] = []

    def count(conn, cursor, statement, *_args):
        statements.append(statement)

    engine = db_session.bind.sync_engine
    event.listen(engine, "before_cursor_execute", count)
    try:
        lags = await version_lag.lag_for_files(db_session, [f.id for f in files], None)
    finally:
        event.remove(engine, "before_cursor_execute", count)

    assert [lags[f.id].pending_on_previous for f in files] == [1] * 5
    assert len(statements) == 1


async def test_queue_item_flags_previous_version(async_client, db_session, printer_factory):
    file = await a_file(db_session, NEW)
    old = await old_source(db_session, OLD)
    current = await old_source(db_session, NEW)
    printer = await a_printer(printer_factory, db_session)
    stale_job = printer_row(printer, file, old, position=1)
    fresh_job = printer_row(printer, file, current, position=2)
    stale_auto = auto_row(file, old)
    db_session.add_all([stale_job, fresh_job, stale_auto])
    await db_session.commit()

    queue = {item["id"]: item for item in (await async_client.get("/api/v1/queue/")).json()}
    auto = {item["id"]: item for item in (await async_client.get("/api/v1/auto-queue/")).json()}

    assert queue[stale_job.id]["on_previous_version"] is True
    assert queue[fresh_job.id]["on_previous_version"] is False
    assert auto[stale_auto.id]["on_previous_version"] is True


async def test_library_file_carries_its_lag(async_client, db_session):
    file = await a_file(db_session, NEW)
    old = await old_source(db_session, OLD)
    db_session.add(auto_row(file, old))
    await db_session.commit()

    card = (await async_client.get(f"/api/v1/library/files/{file.id}")).json()
    listed = (await async_client.get("/api/v1/library/files")).json()
    rows = listed["items"] if isinstance(listed, dict) else listed

    assert card["version_lag"] == {"pending_on_previous": 1, "prints_current_file": 0}
    assert next(r for r in rows if r["id"] == file.id)["version_lag"]["pending_on_previous"] == 1


async def test_product_notice_cleared_by_operator(committing_client, db_session):
    product = Product(name="Box", version_notice={"kind": "parts_changed", "library_file_id": 1, "at": "2026-12-04"})
    db_session.add(product)
    await db_session.commit()

    before = (await committing_client.get(f"/api/v1/products/{product.id}")).json()
    cleared = await committing_client.delete(f"/api/v1/products/{product.id}/version-notice")
    after = (await committing_client.get(f"/api/v1/products/{product.id}")).json()

    assert before["version_notice"]["kind"] == "parts_changed"
    assert cleared.status_code == 204, cleared.text
    assert after["version_notice"] is None


async def test_product_shows_its_files_lag(async_client, db_session):
    from sqlalchemy import insert

    from backend.app.models.product import product_files

    file = await a_file(db_session, NEW)
    old = await old_source(db_session, OLD)
    product = Product(name="Box")
    db_session.add(product)
    await db_session.flush()
    await db_session.execute(insert(product_files).values(product_id=product.id, library_file_id=file.id))
    db_session.add_all([auto_row(file, old, position=1), auto_row(file, old, position=2)])
    await db_session.commit()

    detail = (await async_client.get(f"/api/v1/products/{product.id}")).json()
    files = (await async_client.get(f"/api/v1/products/{product.id}/files")).json()

    assert detail["version_lag"]["pending_on_previous"] == 2
    assert files["files"][0]["version_lag"]["pending_on_previous"] == 2


async def test_order_line_shows_its_products_notice_and_lag(async_client, db_session):
    from backend.tests.integration.test_version_migration_apply import a_line

    file = await a_file(db_session, NEW)
    old = await old_source(db_session, OLD)
    line = await a_line(db_session, file, 4)
    product = await db_session.get(Product, line.product_id)
    product.version_notice = {"kind": "pairing_needed", "library_file_id": file.id, "at": "2026-12-04"}
    db_session.add(auto_row(file, old, line=line))
    await db_session.commit()

    order = (await async_client.get(f"/api/v1/projects/{line.project_id}")).json()
    shown = next(row for row in order["lines"] if row["id"] == line.id)

    assert shown["version_notice"]["kind"] == "pairing_needed"
    assert shown["version_lag"] == {"pending_on_previous": 1, "prints_current_file": 0}
