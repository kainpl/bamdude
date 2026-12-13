"""Personal access codes for the virtual printers (upstream d1d0e2f98, #1430).

``users.slicer_access_code`` -- the eight digits a person types into their slicer instead of a
virtual printer's own code. The sign-in is the same for the slicer, and the virtual printer knows
whose upload it is: the File Manager file and the queue jobs become that person's
(``services/virtual_printer/user_codes.py``). NULL until the person first opens their code.
UNIQUE: a code names one person. Kept readable, as printers' and virtual printers' codes are.
"""

from sqlalchemy import text

from backend.app.migrations.helpers import add_column

version = 299
name = "user_slicer_access_code"


async def upgrade(conn):
    await add_column(conn, "users", "slicer_access_code VARCHAR(8)")
    await conn.execute(
        text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_slicer_access_code ON users (slicer_access_code)")
    )
