"""The fleet snapshot queries run on a disposable PostgreSQL as well as SQLite."""

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from backend.tests import embedded_pg_cluster
from backend.tests.integration.test_printer_status_batch import (
    test_fifty_statuses_match_single_reads_with_bounded_sql as assert_fleet_parity,
)

pytestmark = [pytest.mark.integration, pytest.mark.slow]
pytest.importorskip("embedded_postgres")


@pytest.fixture
async def test_engine(monkeypatch):
    """A database of this test's own on the process's bundled cluster, as a fresh cluster's with create_all
    (``embedded_pg_cluster``)."""
    url, name = await embedded_pg_cluster.database_for_test(monkeypatch)
    engine = create_async_engine(url)
    try:
        yield engine
    finally:
        await engine.dispose()
        await embedded_pg_cluster.drop_database(name)


async def test_fifty_printer_snapshot_on_postgres(printer_factory, archive_factory, db_session):
    await assert_fleet_parity(printer_factory, archive_factory, db_session)
