"""Whether a DrukArmy product and its variants were here before a take (spec drukarmy-orders, «Виріб, який уже є»).

A take of a product whose code is already a SKU goes into the product that has it. Such a product, and a
variant its person had made themselves, are not brought up to date the way BamDude's own are: a difference
goes into the order's line. That has to be known at the next take as well, and nothing else tells it.
Nor does anything tell which options the code stands on, once its SKU has been renamed or removed.

Everything taken before this was made by BamDude, so both start as false.
"""

from backend.app.migrations.helpers import add_column, json_column_type

version = 334
name = "drukarmy_known_product"


async def upgrade(conn):
    for made in ("drukarmy_products", "drukarmy_variants"):
        await add_column(conn, made, "adopted BOOLEAN NOT NULL DEFAULT FALSE")
    await add_column(conn, "drukarmy_products", f"sku_options {json_column_type()}")
