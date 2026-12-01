"""A stalled-plug episode remembers when it last warned (owner, 2026-12-01).

The plug meter watch sent one inbox warning per stall episode. An episode can
stay open for weeks, so the warning is now repeated every
``plug_stall_reminder_hours`` (24 by default, 0 = once per episode, as before)
while the episode is open. ``smart_plug_meter_incidents.notified_at``
(TIMESTAMP NULL, naive UTC like every timestamp here) is the moment of the last
warning. No data is written: an episode opened before this migration reads its
``opened_at`` as the moment of its first warning, which is when it was sent.
"""

from backend.app.migrations.helpers import add_column

version = 278
name = "meter_incident_notified_at"


async def upgrade(conn):
    await add_column(conn, "smart_plug_meter_incidents", "notified_at TIMESTAMP")


async def replay(conn):
    """Repeat-safe: ``add_column`` skips a column that exists."""
    await upgrade(conn)
