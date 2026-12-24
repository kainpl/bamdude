"""m327 on PostgreSQL: the guessed vendor leaves the same rows as on SQLite."""

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from backend.tests import embedded_pg_cluster
from backend.tests.unit.test_m327_preset_vendor_guess import check_the_guess_is_cleared

pytestmark = [pytest.mark.integration, pytest.mark.slow]
pytest.importorskip("embedded_postgres")


async def test_only_a_guessed_vendor_is_cleared(monkeypatch):
    url, name = await embedded_pg_cluster.database_for_test(monkeypatch)
    engine = create_async_engine(url)
    try:
        await check_the_guess_is_cleared(engine)
    finally:
        await engine.dispose()
        await embedded_pg_cluster.drop_database(name)
