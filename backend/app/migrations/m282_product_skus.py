"""A product's SKUs in their own table (spec workshop-variant-skus, rules 1–4).

A product sometimes sells under several SKUs, one per combination of its variants (owner,
2026-12-04). A SKU is now a row: the product plus a set of variant options the user chose.
The product's own SKU is the row with the EMPTY set, so every SKU — the product's and its
combinations' — has one home and one unique index on its fold (decision 4).

- ``product_skus`` — ``sku``, ``sku_key`` (Python's ``casefold``, unique across the whole
  database), ``set_key`` (the option ids ascending, joined by ``,``; ``''`` for the product's
  own SKU), unique per ``(product_id, set_key)``. AUTOINCREMENT on SQLite: a deleted SKU's
  id is not given to the next one while a page still holds it.
- ``product_sku_options`` — the set's options, one row each; ``group_id`` is the option's
  own group, stored so the resolver needs no join (as ``product_part_options``).

Data: every non-blank ``products.sku`` becomes a row with the empty set, ``sku_key`` as it
was. Then ``ix_products_sku_key``, ``products.sku_key`` and ``products.sku`` are dropped —
the index first, because SQLite refuses to drop an indexed column. ``drop_column`` is
``ALTER TABLE … DROP COLUMN``: no rebuild, so no child row of ``products`` is touched.
A fresh install still has the columns here: m191 added them on the way.
"""

from backend.app.migrations.helpers import column_exists, drop_column, table_exists

version = 282
name = "product_skus"


async def upgrade(conn):
    sqlite = conn.dialect.name == "sqlite"
    pk = "INTEGER PRIMARY KEY AUTOINCREMENT" if sqlite else "SERIAL PRIMARY KEY"

    if not await table_exists(conn, "product_skus"):
        await conn.exec_driver_sql(
            f"""
            CREATE TABLE product_skus (
                id {pk},
                product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
                sku VARCHAR(64) NOT NULL,
                sku_key VARCHAR(255) NOT NULL,
                set_key VARCHAR(255) NOT NULL DEFAULT '',
                CONSTRAINT uq_product_skus_product_set UNIQUE (product_id, set_key)
            )
            """
        )
    await conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_product_skus_product_id ON product_skus (product_id)")
    await conn.exec_driver_sql("CREATE UNIQUE INDEX IF NOT EXISTS ix_product_skus_sku_key ON product_skus (sku_key)")
    if not await table_exists(conn, "product_sku_options"):
        await conn.exec_driver_sql(
            """
            CREATE TABLE product_sku_options (
                sku_id INTEGER NOT NULL REFERENCES product_skus(id) ON DELETE CASCADE,
                option_id INTEGER NOT NULL REFERENCES product_variant_options(id) ON DELETE CASCADE,
                group_id INTEGER NOT NULL REFERENCES product_variant_groups(id) ON DELETE CASCADE,
                PRIMARY KEY (sku_id, option_id)
            )
            """
        )
    await conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_product_sku_options_group_id ON product_sku_options (group_id)"
    )

    if await column_exists(conn, "products", "sku"):
        await conn.exec_driver_sql(
            "INSERT INTO product_skus (product_id, sku, sku_key, set_key)"
            " SELECT p.id, p.sku, p.sku_key, '' FROM products p"
            " WHERE p.sku IS NOT NULL AND TRIM(p.sku) <> '' AND p.sku_key IS NOT NULL"
            " AND NOT EXISTS (SELECT 1 FROM product_skus s WHERE s.product_id = p.id AND s.set_key = '')"
        )
    await conn.exec_driver_sql("DROP INDEX IF EXISTS ix_products_sku_key")
    await drop_column(conn, "products", "sku_key")
    await drop_column(conn, "products", "sku")


async def replay(conn):
    """Repeat-safe: tables and indexes only when missing; the copy skips a product that has its row."""
    await upgrade(conn)
