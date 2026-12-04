"""The "generate missing" selection on a disposable PostgreSQL as well as SQLite (Review Focus 5): a NULL
``view_mesh_identity`` is picked, a NULL ``file_hash`` is not — the concatenation ``file_hash || '|recipe'`` with NULL
neither drops a row nor adds an unusable one."""

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from backend.tests import embedded_pg_cluster
from backend.tests.integration.test_library_step_jobs_api import (
    jobs,  # noqa: F401 — the fixture
    test_all_missing_picks_missing_or_stale_mesh as assert_selection,
)

pytestmark = [pytest.mark.integration, pytest.mark.slow]
pytest.importorskip("embedded_postgres")


@pytest.fixture
async def test_engine(monkeypatch):
    """A database of this test's own on the process's bundled cluster (``embedded_pg_cluster``)."""
    url, name = await embedded_pg_cluster.database_for_test(monkeypatch)
    engine = create_async_engine(url)
    try:
        yield engine
    finally:
        await engine.dispose()
        await embedded_pg_cluster.drop_database(name)


async def test_all_missing_picks_missing_or_stale_mesh_on_postgres(async_client, db_session, jobs):  # noqa: F811
    await assert_selection(async_client, db_session, jobs)
