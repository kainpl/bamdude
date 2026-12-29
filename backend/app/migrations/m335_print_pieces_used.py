"""The pieces of a print an order used, once the order or its line is gone (spec drukarmy-shipping, §6).

An order receives its prints' parts, or gives them to free stock. While it exists, its lines and the ledger say
how many; deleted, it takes that with it, and the print looks like one nobody has counted: it could be filed
under a new order, or counted into stock, and its parts would be there twice. The number says they are not free.

Prints of orders and lines deleted before this start at 0: nothing is left to tell them by.
"""

from backend.app.migrations.helpers import add_column

version = 335
name = "print_pieces_used"


async def upgrade(conn):
    await add_column(conn, "print_archive_parts", "used INTEGER NOT NULL DEFAULT 0")
