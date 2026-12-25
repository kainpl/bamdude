"""m328 adds the tag a Spoolman slot row was bound to -- nullable, no backfill, idempotent.

A row from before it keeps NULL: the first idle reading of its slot fills it
(``services/spoolman_slot_tags``), so nothing is judged by a tag nobody recorded.
"""

from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.migrations import m328_spoolman_slot_tray_tag as m328


async def check_the_column_is_added_and_left_empty(engine):
    async with engine.begin() as conn:
        await conn.exec_driver_sql(
            "CREATE TABLE spoolman_slot_assignments (id INTEGER PRIMARY KEY, spoolman_spool_id INTEGER)"
        )
        await conn.exec_driver_sql("INSERT INTO spoolman_slot_assignments (id, spoolman_spool_id) VALUES (1, 12)")
    async with engine.begin() as conn:
        await m328.upgrade(conn)
        await m328.upgrade(conn)  # a re-run (DEBUG=true) must not fail
        rows = (await conn.exec_driver_sql("SELECT spoolman_spool_id, tray_tag FROM spoolman_slot_assignments")).all()
    assert [tuple(row) for row in rows] == [(12, None)]


async def test_the_column_is_added_and_left_empty(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/m328.db")
    try:
        await check_the_column_is_added_and_left_empty(engine)
    finally:
        await engine.dispose()
    assert (m328.version, m328.name) == (328, "spoolman_slot_tray_tag")
