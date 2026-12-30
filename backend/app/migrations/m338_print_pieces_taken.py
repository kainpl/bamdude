"""The pieces of a print its order took, while the order exists (spec drukarmy-shipping, §6).

An order receives a print's parts, or gives them to free stock, and some of them turn out bad later. A person
writes those off where they are; taken off the order's prints as well, as many good pieces of its other prints
belonged to nobody. The order's books name a line and a part, never a print, so whether a bad piece had been
used could only be guessed. The number is written as the order takes them.

What was received or given before this stays at 0: nothing tells of which print it was, and the defects of such
a print count as they did.
"""

from backend.app.migrations.helpers import add_column

version = 338
name = "print_pieces_taken"


async def upgrade(conn):
    await add_column(conn, "print_archive_parts", "taken INTEGER NOT NULL DEFAULT 0")
