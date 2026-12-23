"""DrukArmy: a person's own connection and the right to make one.

- ``users.drukarmy_*`` -- the 15-minute access token and the one-use refresh token, when the
  connection was made, whose account it is, and the pairing in flight with the code and the
  link the person approves it by (stored, so the card shows them after a reload).
  ``drukarmy_cloud_generation`` is the credential generation ``services/cloud_credentials``
  compares, as it does Bambu's, Orca's (m222) and 3D Filament Profiles' (m304).
- ``drukarmy:auth`` -- seeded the m304 way to Administrators and to the system Operators
  group; fresh installs get it from ``core.permissions.DEFAULT_GROUPS``.
"""

import logging

from sqlalchemy import JSON, Boolean, Integer, String, column, select, table, update

from backend.app.migrations.helpers import add_column, table_exists

logger = logging.getLogger(__name__)

version = 321
name = "drukarmy_connection"

NEW_PERMISSION = "drukarmy:auth"

_groups = table(
    "groups",
    column("id", Integer),
    column("name", String),
    column("is_system", Boolean),
    column("permissions", JSON),
)


async def upgrade(conn):
    if not await table_exists(conn, "users"):
        return
    for definition in (
        "drukarmy_cloud_generation BIGINT NOT NULL DEFAULT 0",
        "drukarmy_token VARCHAR(255)",
        "drukarmy_refresh_token VARCHAR(255)",
        "drukarmy_token_expires_at TIMESTAMP",
        "drukarmy_connected_at TIMESTAMP",
        "drukarmy_nickname VARCHAR(255)",
        "drukarmy_code VARCHAR(255)",
        "drukarmy_pending_device_code VARCHAR(255)",
        "drukarmy_pending_user_code VARCHAR(64)",
        "drukarmy_pending_uri VARCHAR(500)",
        "drukarmy_pending_expires_at TIMESTAMP",
    ):
        await add_column(conn, "users", definition)


async def seed(session_factory):
    """Grant ``drukarmy:auth`` to Administrators and the system Operators group, once."""
    async with session_factory() as db:
        result = await db.execute(select(_groups.c.id, _groups.c.name, _groups.c.is_system, _groups.c.permissions))
        dirty = 0
        for row in result.all():
            current = list(row.permissions or [])
            wanted = bool(row.is_system) and row.name in ("Administrators", "Operators")
            if NEW_PERMISSION in current or not wanted:
                continue
            await db.execute(
                update(_groups).where(_groups.c.id == row.id).values(permissions=[*current, NEW_PERMISSION])
            )
            dirty += 1
        if dirty:
            await db.commit()
            logger.info("m321: seeded drukarmy:auth into %d group(s)", dirty)
