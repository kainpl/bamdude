"""m328 on PostgreSQL: the column, and the slot ledger's statements that write it."""

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.app.core.database import Base, import_all_models
from backend.app.migrations import helpers
from backend.app.models.printer import Printer
from backend.app.models.spoolman_slot_assignment import SpoolmanSlotAssignment as Row
from backend.app.services import spoolman_slot_ledger
from backend.tests import embedded_pg_cluster
from backend.tests.unit.test_migration_m328 import check_the_column_is_added_and_left_empty

pytestmark = [pytest.mark.integration, pytest.mark.slow]
pytest.importorskip("embedded_postgres")


async def test_the_column_is_added_and_left_empty(monkeypatch):
    url, name = await embedded_pg_cluster.database_for_test(monkeypatch)
    monkeypatch.setattr(helpers, "is_postgres", lambda: True)
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:  # the prepared database has today's table
            await conn.exec_driver_sql("DROP TABLE spoolman_slot_assignments")
        await check_the_column_is_added_and_left_empty(engine)
    finally:
        await engine.dispose()
        await embedded_pg_cluster.drop_database(name)


async def test_every_statement_writes_the_reel(monkeypatch):
    url, name = await embedded_pg_cluster.database_for_test(monkeypatch)
    engine = create_async_engine(url)
    import_all_models()
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all, tables=[Printer.__table__, Row.__table__])
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            printer = Printer(name="P", serial_number="01P00A000000001", ip_address="192.0.2.1", access_code="0")
            db.add(printer)
            await db.commit()
            slot = {"printer_id": printer.id, "ams_id": 0, "tray_id": 1, "spool_id": 4, "stamp": None}
            seen = []
            for sql, values in (
                (spoolman_slot_ledger.UPSERT_SLOT, {"tray_tag": "AB"}),
                (spoolman_slot_ledger.UPSERT_SLOT, {"tray_tag": None}),
                (spoolman_slot_ledger.ASSIGN_SLOT, {"tray_tag": "", "pending": True}),
                (spoolman_slot_ledger.ASSIGN_SLOT, {"tray_tag": "CD", "pending": False}),
            ):
                await db.execute(text(sql), {**slot, **values})
                seen.append((await db.execute(select(Row.tray_tag, Row.pending_config))).one())
            await db.execute(
                spoolman_slot_ledger._REPOINT_IF_UNCHANGED,
                {**slot, "spool_id": 5, "read": 4, "tray_tag": None},
            )
            seen.append((await db.execute(select(Row.tray_tag, Row.pending_config))).one())
            await db.rollback()
            await db.execute(spoolman_slot_ledger._INSERT_IF_STILL_EMPTY, {**slot, "tray_tag": "EF"})
            seen.append((await db.execute(select(Row.tray_tag, Row.pending_config))).one())
    finally:
        await engine.dispose()
        await embedded_pg_cluster.drop_database(name)
    assert [tuple(row) for row in seen] == [
        ("AB", False),
        (None, False),
        ("", True),
        ("CD", False),
        (None, False),
        ("EF", False),
    ]
