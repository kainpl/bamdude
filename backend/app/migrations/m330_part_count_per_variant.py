"""A part's own count beside one of its variants (spec drukarmy-orders, §3, owner 2026-12-28).

The same bushing can be needed ×4 in general and ×8 by «1200». The general count stays on the
part (``product_parts.qty_per_unit``): one part, one shelf, and every product written before
this migration counts as it did. The exception sits on the part's link to the option it is for.
NULL – the general count; an own count is 1 or more and is written by
``services/product_variants.set_part_options`` alone. Its one reader is
``services/line_composition.standard_per``.
"""

from backend.app.migrations.helpers import add_column

version = 330
name = "part_count_per_variant"


async def upgrade(conn):
    await add_column(conn, "product_part_options", "qty INTEGER")
