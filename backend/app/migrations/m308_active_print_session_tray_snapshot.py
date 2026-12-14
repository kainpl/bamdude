"""Keep what stood in each tray when a print started (G03 §H8).

``active_print_sessions.tray_snapshot_start`` (JSON) holds, per tray, the AMS sensor's presence bit, the
declared type, colour and preset, and the tray's feed path, with ``start_seen`` -- whether the start
boundary saw the print begin before any layer. ``usage_tracker.on_print_start`` writes it once, for both
inventory writers; the Spoolman writer reads it from the row stamped with the execution it books.

Existing rows stay NULL: a session persisted before this knows no feed path, and the accounting that needs
one keeps today's attribution. Nothing to backfill -- the trays a running print started with are gone.
"""

from backend.app.migrations.helpers import add_column

version = 308
name = "active_print_session_tray_snapshot"


async def upgrade(conn):
    await add_column(conn, "active_print_sessions", "tray_snapshot_start JSON")
