"""Of which of DrukArmy's products a take is (spec drukarmy-progress, §3).

``drukarmy_takes.da_product_id``: the row of ``drukarmy_products`` its order was made of. Until now it was worked
out from the take's files or its variant, and with neither known – DrukArmy shows the files of a closed request no
more, and most products have no variants – from its line in the order. That line gone, any other product of
DrukArmy's in the same order was taken for the take's, and its quantity went there.

The takes there are get it from what they know: their files, their variant, or the product of their line, when it
has one code. The rest stay NULL and are worked out as before.
"""

from sqlalchemy import JSON, Integer, column, select, table, update

from backend.app.migrations.helpers import add_column

version = 339
name = "drukarmy_take_product"

_takes = table(
    "drukarmy_takes",
    column("id", Integer),
    column("files", JSON),
    column("da_variant_id", Integer),
    column("line_id", Integer),
    column("da_product_id", Integer),
)
_files = table("drukarmy_files", column("id", Integer), column("da_product_id", Integer))
_variants = table("drukarmy_variants", column("id", Integer), column("da_product_id", Integer))
_products = table("drukarmy_products", column("id", Integer), column("product_id", Integer))
_lines = table("project_lines", column("id", Integer), column("product_id", Integer))


async def upgrade(conn):
    await add_column(
        conn, "drukarmy_takes", "da_product_id INTEGER REFERENCES drukarmy_products(id) ON DELETE SET NULL"
    )


async def seed(session_factory):
    async with session_factory() as db:
        of_file = dict((await db.execute(select(_files.c.id, _files.c.da_product_id))).all())
        of_variant = dict((await db.execute(select(_variants.c.id, _variants.c.da_product_id))).all())
        codes: dict[int, list[int]] = {}
        for da_id, product_id in (await db.execute(select(_products.c.id, _products.c.product_id))).all():
            codes.setdefault(product_id, []).append(da_id)
        unknown = select(_takes.c.id, _takes.c.files, _takes.c.da_variant_id, _lines.c.product_id)
        unknown = unknown.outerjoin_from(_takes, _lines, _lines.c.id == _takes.c.line_id)
        for take_id, files, variant_id, product_id in (
            await db.execute(unknown.where(_takes.c.da_product_id.is_(None)))
        ).all():
            theirs = of_file.get(files[0][0]) if files else of_variant.get(variant_id)
            if theirs is None and product_id is not None and len(codes.get(product_id, ())) == 1:
                (theirs,) = codes[product_id]
            if theirs is not None:
                await db.execute(update(_takes).where(_takes.c.id == take_id).values(da_product_id=theirs))
        await db.commit()
