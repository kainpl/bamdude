"""m282 on a disposable embedded PostgreSQL: the product SKU moves into ``product_skus`` and
the columns go (spec workshop-variant-skus, rule 4)."""

import pytest
from sqlalchemy import text

from backend.app.core.config import settings
from backend.app.migrations import m282_product_skus as m282
from backend.tests.integration.test_embedded_postgres_live import live_settings  # noqa: F401
from backend.tests.integration.test_g01_a_postgres import test_engine  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]
pytest.importorskip("embedded_postgres")


async def test_m282_builds_its_tables_on_postgres(test_engine, monkeypatch):  # noqa: F811
    # The migration helpers read the dialect from the configured database.
    monkeypatch.setattr(settings, "database_url", test_engine.url.render_as_string(hide_password=False))
    async with test_engine.begin() as conn:
        # The schema before m282: no SKU tables, the SKU on the product.
        await conn.exec_driver_sql("DROP TABLE product_sku_options")
        await conn.exec_driver_sql("DROP TABLE product_skus")
        await conn.exec_driver_sql("ALTER TABLE products ADD COLUMN sku VARCHAR(64)")
        await conn.exec_driver_sql("ALTER TABLE products ADD COLUMN sku_key VARCHAR(255)")
        await conn.exec_driver_sql("CREATE UNIQUE INDEX ix_products_sku_key ON products (sku_key)")
        await conn.exec_driver_sql(
            "INSERT INTO products (id, name, sku, sku_key, is_active, origin, status)"
            " VALUES (1, 'Lamp', 'LMP-1', 'lmp-1', true, 'catalog', 'draft'),"
            " (2, 'Vase', NULL, NULL, true, 'catalog', 'draft')"
        )
        await m282.upgrade(conn)
        await m282.upgrade(conn)
        await m282.replay(conn)
        rows = (
            await conn.execute(text("SELECT product_id, sku, sku_key, set_key FROM product_skus ORDER BY id"))
        ).all()
        columns = set(
            (
                await conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns"
                        " WHERE table_schema = current_schema() AND table_name = 'products'"
                    )
                )
            ).scalars()
        )
    assert [tuple(r) for r in rows] == [(1, "LMP-1", "lmp-1", "")]
    assert not {"sku", "sku_key"} & columns
