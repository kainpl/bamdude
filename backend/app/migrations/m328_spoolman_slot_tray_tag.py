"""A Spoolman slot assignment remembers the reel it was made for (upstream #4005).

``spoolman_slot_assignments.tray_tag`` -- the RFID tags the slot read when the spool was given to
it, ``''`` when it held a reel without one. A reel without a tag taken out and one with a tag put
straight in never read empty, so the row stayed and the new reel's prints were charged to the
spool before it. Upstream drops the row of any slot whose tag no Spoolman spool has, which also
drops a spool a person gave to such a reel on purpose; with the tag on file the two are told
apart (``services/spoolman_slot_tags``).

NULL is a row from before this migration, or one made while the printer was away: no backfill --
what the slot read at the time is not known -- and the first reading outside a print fills it.
"""

from backend.app.migrations.helpers import add_column

version = 328
name = "spoolman_slot_tray_tag"


async def upgrade(conn):
    await add_column(conn, "spoolman_slot_assignments", "tray_tag VARCHAR(64)")
