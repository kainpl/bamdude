"""What BamDude has to remember to keep a DrukArmy take in step (spec drukarmy-progress).

``drukarmy_takes``: the number BamDude sent and has not seen there yet (``sent_reserved``, ``sent_at``),
the taken number before its last change (``reserved_before``: a page of their site opened before it
sends the old one again), the printed number sent last, whether the take is in their archive and what
state its request is in, its reports as last read, what its person was told, why the last change was
not taken, and when its files were last looked at.

``reports`` replaces ``rated`` (m332): one flag could not say how many were found defective. NULL --
a take read before this; its defects so far are not guessed.

``drukarmy_file_copies.newest_at``: the newest version of a file DrukArmy was seen to have. What is
loaded was the newest of its day, so it starts as ``da_updated_at``.
"""

from sqlalchemy import DateTime, column, table, update

from backend.app.migrations.helpers import add_column, drop_column, json_column_type

version = 333
name = "drukarmy_progress"

_copies = table("drukarmy_file_copies", column("da_updated_at", DateTime), column("newest_at", DateTime))


async def upgrade(conn):
    json = json_column_type()
    for definition in (
        "sent_reserved INTEGER",
        "sent_at DATETIME",
        "reserved_before INTEGER",
        "sent_printed INTEGER",
        "archived BOOLEAN",
        "request_state VARCHAR(32)",
        f"reports {json}",
        f"told {json}",
        "trouble VARCHAR(500)",
        "files_checked_at DATETIME",
    ):
        await add_column(conn, "drukarmy_takes", definition)
    await drop_column(conn, "drukarmy_takes", "rated")
    await add_column(conn, "drukarmy_file_copies", "newest_at DATETIME")


async def seed(session_factory):
    async with session_factory() as db:
        await db.execute(update(_copies).where(_copies.c.newest_at.is_(None)).values(newest_at=_copies.c.da_updated_at))
        await db.commit()
