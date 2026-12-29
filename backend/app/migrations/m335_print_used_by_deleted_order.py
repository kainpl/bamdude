"""A print whose parts an order used, and the order is gone (spec drukarmy-shipping, §6).

An order receives its prints' parts, or gives them to free stock. While it exists, its lines and the ledger say
how many; deleted, it takes that with it, and the print looks like one nobody has counted: it could be filed
under a new order, or counted into stock, and its parts would be there twice. The mark says they are not free.

Prints of orders deleted before this start without it: nothing is left to tell them by.
"""

from backend.app.migrations.helpers import add_column

version = 335
name = "print_used_by_deleted_order"


async def upgrade(conn):
    await add_column(conn, "print_archives", "used_by_deleted_order BOOLEAN NOT NULL DEFAULT FALSE")
