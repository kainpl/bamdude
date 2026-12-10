"""m290 on PostgreSQL: the waits table an upgraded PostgreSQL gets, and the one-open rule.

A SQLite→PostgreSQL move resumes the chain at the file's level, so m290's own DDL — not
``create_all`` — builds the table on an upgraded PostgreSQL. It builds the indexes ``create_all``
builds, and on a fresh install it changes nothing.
"""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from backend.app.migrations import m290_downtime_waits as m290
from backend.app.models.printer import Printer
from backend.tests import embedded_pg_cluster

pytestmark = [pytest.mark.integration, pytest.mark.slow]
pytest.importorskip("embedded_postgres")


@pytest.fixture
async def pg_engine(monkeypatch):
    url, name = await embedded_pg_cluster.database_for_test(monkeypatch)
    monkeypatch.setattr("backend.app.migrations.helpers.is_postgres", lambda: True)
    engine = create_async_engine(url)
    try:
        yield engine
    finally:
        await engine.dispose()
        await embedded_pg_cluster.drop_database(name)


async def _indexes(conn) -> set[str]:
    rows = await conn.execute(
        text("SELECT indexname FROM pg_indexes WHERE schemaname = 'public' AND tablename = 'downtime_waits'")
    )
    return set(rows.scalars().all())


async def test_upgrade_builds_what_create_all_builds(pg_engine):
    async with pg_engine.begin() as conn:
        expected = await _indexes(conn)
        assert {
            "ix_downtime_waits_one_open",
            "ix_downtime_waits_printer_id",
            "ix_downtime_waits_started_at",
        } <= expected
        await m290.upgrade(conn)
        assert await _indexes(conn) == expected
    async with pg_engine.begin() as conn:
        await conn.exec_driver_sql("DROP TABLE downtime_waits")
    async with pg_engine.begin() as conn:
        await m290.upgrade(conn)
        await m290.replay(conn)
        assert await _indexes(conn) == expected


async def test_one_open_wait_per_printer_on_postgres(pg_engine):
    async with AsyncSession(pg_engine, expire_on_commit=False) as db:
        printer = Printer(name="X1C", serial_number="S1", ip_address="10.0.0.1", access_code="12345678")
        db.add(printer)
        await db.commit()
        printer_id = printer.id
    insert = text(
        "INSERT INTO downtime_waits (printer_id, printer_name, started_at, ended_at, reason, created_at, updated_at)"
        " VALUES (:printer, 'X1C', now(), :ended, 'person_pause', now(), now())"
    )
    async with pg_engine.begin() as conn:
        await conn.execute(insert, {"printer": printer_id, "ended": None})
        await conn.execute(insert, {"printer": None, "ended": None})
        await conn.execute(insert, {"printer": None, "ended": None})
    with pytest.raises(IntegrityError):
        async with pg_engine.begin() as conn:
            await conn.execute(insert, {"printer": printer_id, "ended": None})
