"""A notification channel can leave the camera photo out of some events (upstream 9a6089400, #2877).

``notification_providers.photo_skip_events`` -- the event types (``print_progress``, ...) a channel
sends without its camera frame although ``attach_photo`` (m239) is on. An opt-out list: NULL or empty
keeps every event's photo, so every existing channel sends exactly what it sent before, and an event
that starts carrying a photo later gets it here too. Like ``attach_photo`` it is a transport option of
the channel, never an event toggle: a Telegram chat still decides its own events.
"""

from backend.app.migrations.helpers import add_column, table_exists

version = 296
name = "notification_photo_skip_events"


async def upgrade(conn):
    if await table_exists(conn, "notification_providers"):
        await add_column(conn, "notification_providers", "photo_skip_events JSON")
