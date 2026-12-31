"""Whose the pieces were that an order took of a print (spec drukarmy-shipping, §6).

``print_archive_parts.taken`` (m338) says how many pieces of a print its order received or gave to free stock, and
the product was read off the file's plates of today. A file taken out of its product after that left the pieces
nobody's: deleting the order, or a line of it, forgot them, and they were there once more when the file came back.
Guessing the product by the object's name was tried and rejected: of two products with a part of one name it was
the wrong one as often as not.

``taken_for`` – the products of the order whose plate the print's was, written as the goods are taken.

Seed: the finished prints of the orders that have taken goods get it from the plates of today. Of what was taken
before m338 nothing says which print it was, so all of them do. A file that left its product before this stays
unknown.
"""

from collections import defaultdict

from sqlalchemy import JSON, Integer, String, column, or_, select, table, update

from backend.app.migrations.helpers import add_column

version = 340
name = "print_pieces_taken_for"

_BATCH = 500
#: Movements of parts that say an order's line took what its prints made.
_TAKEN = ("surplus_banked", "made_for_order")

_rows = table(
    "print_archive_parts",
    column("archive_id", Integer),
    column("taken", Integer),
    column("taken_for", JSON(none_as_null=True)),
)
_prints = table(
    "print_archives",
    column("id", Integer),
    column("project_id", Integer),
    column("library_file_id", Integer),
    column("plate_index", Integer),
    column("status", String),
)
_lines = table(
    "project_lines",
    column("id", Integer),
    column("project_id", Integer),
    column("product_id", Integer),
    column("received", Integer),
)
_counters = table("project_line_part_stock", column("line_id", Integer), column("received", Integer))
_moves = table("product_part_stock_movements", column("project_line_id", Integer), column("reason", String))
_plates = table(
    "product_plates", column("product_id", Integer), column("library_file_id", Integer), column("plate_index", Integer)
)


async def upgrade(conn):
    await add_column(conn, "print_archive_parts", "taken_for JSON")


async def seed(session_factory):
    async with session_factory() as db:
        took = select(_lines.c.project_id).where(
            or_(
                _lines.c.received > 0,
                _lines.c.id.in_(select(_counters.c.line_id).where(_counters.c.received > 0)),
                _lines.c.id.in_(select(_moves.c.project_line_id).where(_moves.c.reason.in_(_TAKEN))),
            )
        )
        written = select(_prints.c.project_id).join_from(_prints, _rows, _rows.c.archive_id == _prints.c.id)
        orders = took.union(written.where(_rows.c.taken > 0, _prints.c.project_id.is_not(None))).subquery()

        sold: dict[int, set[int]] = defaultdict(set)
        lines = select(_lines.c.project_id, _lines.c.product_id).where(_lines.c.project_id.in_(select(orders)))
        for order_id, product_id in await db.execute(lines):
            sold[order_id].add(product_id)
        plates: dict[tuple[int, int], set[int]] = defaultdict(set)
        for product_id, file_id, plate in await db.execute(
            select(_plates.c.product_id, _plates.c.library_file_id, _plates.c.plate_index)
        ):
            plates[(file_id, plate or 0)].add(product_id)

        whose: dict[tuple[int, ...], list[int]] = defaultdict(list)
        prints = select(_prints.c.id, _prints.c.project_id, _prints.c.library_file_id, _prints.c.plate_index)
        prints = prints.where(_prints.c.status == "completed", _prints.c.library_file_id.is_not(None))
        for print_id, order_id, file_id, plate in await db.execute(
            prints.where(_prints.c.project_id.in_(select(orders)))
        ):
            # Its own plate before the whole file's (0), as the order reads them.
            of_plate = plates.get((file_id, plate or 0), set()) & sold[order_id]
            if theirs := of_plate or plates.get((file_id, 0), set()) & sold[order_id]:
                whose[tuple(sorted(theirs))].append(print_id)
        for products, ids in whose.items():
            for start in range(0, len(ids), _BATCH):
                await db.execute(
                    update(_rows)
                    .where(_rows.c.archive_id.in_(ids[start : start + _BATCH]), _rows.c.taken_for.is_(None))
                    .values(taken_for=list(products))
                )
        await db.commit()
