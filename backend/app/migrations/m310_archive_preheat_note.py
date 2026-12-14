"""A print's preheat that ran out of time (upstream #3839, G02 N10).

- ``print_archives.preheat_note`` -- JSON: the preheat stage's max wait ended before the bed or the
  chamber reached its target and the print went anyway; what it waited (``waited_seconds``) and
  what it reached against what it wanted (``bed`` / ``bed_target``, ``chamber`` /
  ``chamber_target``, ``kind`` "max_wait").

Upstream keeps it on the queue job; here a finished job's row is gone with its success, so the
print's archive keeps it (owner, 2026-12-14). Written once, by the dispatch that ran the stage.
Nullable, no default -- the rows that exist have none.
"""

from backend.app.migrations.helpers import add_column

version = 310
name = "archive_preheat_note"


async def upgrade(conn):
    await add_column(conn, "print_archives", "preheat_note TEXT")
