"""m291 gives an app's sidebar count its level – once; a count already reported is info."""

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.migrations import m267_external_link_badges as m267, m291_external_link_badge_level as m291


@pytest.mark.asyncio
async def test_adds_the_level_once_and_keeps_old_counts_as_info(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/m291.db")
    async with engine.begin() as conn:
        await conn.exec_driver_sql("CREATE TABLE external_links (id INTEGER PRIMARY KEY, url VARCHAR(500))")
        await m267.upgrade(conn)
        await conn.exec_driver_sql("INSERT INTO external_links (id, url) VALUES (1, 'http://orders.lan')")
        await conn.exec_driver_sql(
            "INSERT INTO external_link_badges (link_id, count, updated_at) VALUES (1, 4, '2026-12-11 10:00:00')"
        )
    async with engine.begin() as conn:
        await m291.upgrade(conn)
        await m291.upgrade(conn)  # a re-run (DEBUG=true) must not fail
        cols = {row[1] for row in (await conn.exec_driver_sql("PRAGMA table_info(external_link_badges)")).all()}
        level = (await conn.exec_driver_sql("SELECT level FROM external_link_badges")).scalar_one()
    await engine.dispose()
    assert cols == {"link_id", "count", "updated_at", "level"}
    assert level == "info"
    assert (m291.version, m291.name) == (291, "external_link_badge_level")
