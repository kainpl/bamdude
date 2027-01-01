"""Opening the farm from afar (spec farm-remote-access): what the farm remembers about it.

- ``auth_sessions.remote`` -- on which side the session was made. A session opens only its own side, so every
  session there is stays a home one.
- ``cloud_link.remote_enabled`` -- a person's own switch, off until they turn it on; ``remote_off_reason`` -- why
  BamDude turned it off by itself; ``remote_actions`` -- the portal's last list of what may be done from afar, to say
  what a new one widens; ``remote_end_told`` -- which notice of the package's end was the last.
- ``updates:apply`` -- installing an update of BamDude gets a right of its own, because from afar it is a group of
  actions of its own. It was under ``settings:update``, so every group that has that one gets it.
"""

import logging

from sqlalchemy import JSON, Integer, column, select, table, update

from backend.app.migrations.helpers import add_column, json_column_type, table_exists

logger = logging.getLogger(__name__)

version = 345
name = "remote_access"

NEW_PERMISSION = "updates:apply"
OLD_PERMISSION = "settings:update"

_groups = table("groups", column("id", Integer), column("permissions", JSON))


async def upgrade(conn):
    if await table_exists(conn, "auth_sessions"):
        await add_column(conn, "auth_sessions", "remote BOOLEAN NOT NULL DEFAULT FALSE")
    if await table_exists(conn, "cloud_link"):
        await add_column(conn, "cloud_link", "remote_enabled BOOLEAN NOT NULL DEFAULT FALSE")
        await add_column(conn, "cloud_link", "remote_off_reason VARCHAR(20)")
        await add_column(conn, "cloud_link", f"remote_actions {json_column_type()}")
        await add_column(conn, "cloud_link", "remote_end_told VARCHAR(40)")


async def seed(session_factory):
    async with session_factory() as db:
        given = 0
        for row in (await db.execute(select(_groups.c.id, _groups.c.permissions))).all():
            current = list(row.permissions or [])
            if OLD_PERMISSION not in current or NEW_PERMISSION in current:
                continue
            await db.execute(
                update(_groups).where(_groups.c.id == row.id).values(permissions=[*current, NEW_PERMISSION])
            )
            given += 1
        if given:
            await db.commit()
            logger.info("m345: gave updates:apply to %d group(s)", given)
