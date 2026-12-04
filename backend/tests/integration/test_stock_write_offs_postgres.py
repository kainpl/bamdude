"""Write-off acts and the batch windows on a disposable embedded PostgreSQL.

m280 builds its tables on PostgreSQL as well as from the models, and the picker's grouped,
unioned query, the batch door's locks and an act's sealing run on PostgreSQL as they do on
SQLite (final review: the SQLite suite alone did not cover them).
"""

import pytest
from sqlalchemy import text

from backend.app.core.config import settings
from backend.app.migrations import m280_stock_write_offs as m280
from backend.tests.integration.test_embedded_postgres_live import live_settings  # noqa: F401
from backend.tests.integration.test_g01_a_postgres import test_engine  # noqa: F401
from backend.tests.integration.test_stock_batches import (  # noqa: F401 — fixtures
    customer,
    test_a_changed_row_refuses_the_whole_batch,
    test_issue_from_manual_reserve_compares_the_reserve,
    test_write_off_batch_one_act,
    user,
)
from backend.tests.integration.test_stock_pickable import (  # noqa: F401 — the fixture
    shelves,
    test_manual_reserve_rows_only_for_issue,
    test_pages_by_product,
    test_search_by_part_name,
)
from backend.tests.integration.test_stock_write_offs import lamp, test_act_survives_product_delete  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]
pytest.importorskip("embedded_postgres")


async def test_m280_builds_its_tables_on_postgres(test_engine, monkeypatch):  # noqa: F811
    # The migration helpers read the dialect from the configured database.
    monkeypatch.setattr(settings, "database_url", test_engine.url.render_as_string(hide_password=False))
    async with test_engine.begin() as conn:
        # The schema before m280: no act tables, no movement column naming an act.
        for table in ("stock_item_movements", "product_part_stock_movements"):
            await conn.exec_driver_sql(f"ALTER TABLE {table} DROP COLUMN write_off_id")
        await conn.exec_driver_sql("DROP TABLE stock_write_off_lines")
        await conn.exec_driver_sql("DROP TABLE stock_write_offs")
        await m280.upgrade(conn)
        await m280.upgrade(conn)
        await m280.replay(conn)
        columns = {
            (row[0], row[1])
            for row in await conn.execute(
                text(
                    "SELECT table_name, column_name FROM information_schema.columns"
                    " WHERE table_schema = current_schema() AND table_name IN"
                    " ('stock_write_offs', 'stock_write_off_lines', 'stock_item_movements',"
                    " 'product_part_stock_movements')"
                )
            )
        }
    assert {
        ("stock_write_offs", "note"),
        ("stock_write_offs", "supplier"),
        ("stock_write_off_lines", "configuration"),
        ("stock_item_movements", "write_off_id"),
        ("product_part_stock_movements", "write_off_id"),
    } <= columns
