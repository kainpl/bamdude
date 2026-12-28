"""Whether a recipient has rated a shipment of a DrukArmy take (owner, 2026-12-28).

When a recipient finds a part of a parcel defective, DrukArmy takes it off the take's own numbers --
taken, printed and shipped. The maker owes nothing for it: what was shipped was shipped. A smaller
number then must not read as the maker's own correction, and only the rating tells the two apart:
without one there are no defects. NULL -- not read since this column came.
"""

from backend.app.migrations.helpers import add_column

version = 332
name = "drukarmy_take_rated"


async def upgrade(conn):
    await add_column(conn, "drukarmy_takes", "rated BOOLEAN")
