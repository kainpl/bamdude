"""3D Filament Profiles: a person's connection, the spool links and the right (upstream #2981).

- ``users.threedfp_*`` -- the device-flow token with the base that issued it (it is never sent
  to another), the account's email, the device-code attempt with its base, and
  ``threedfp_cloud_generation``, the credential generation ``services/cloud_credentials``
  compares as it does Bambu's and Orca's (m222).
- ``threedfp_spool_links`` -- the 3DFP filament a spool is linked to: one inventory per row,
  ``spoolman_registered`` beside a Spoolman number (m266).
- ``threedfp:auth`` -- seeded the m286 way to Administrators and to the system Operators
  group, as upstream; fresh installs get it from ``core.permissions.DEFAULT_GROUPS``.
"""

import logging

from sqlalchemy import JSON, Boolean, Integer, String, column, select, table, update

from backend.app.migrations.helpers import add_column, table_exists

logger = logging.getLogger(__name__)

version = 304
name = "threedfp_profiles"

NEW_PERMISSION = "threedfp:auth"

_groups = table(
    "groups",
    column("id", Integer),
    column("name", String),
    column("is_system", Boolean),
    column("permissions", JSON),
)


async def upgrade(conn):
    if await table_exists(conn, "users"):
        for definition in (
            "threedfp_cloud_generation BIGINT NOT NULL DEFAULT 0",
            "threedfp_token VARCHAR(255)",
            "threedfp_token_base VARCHAR(255)",
            "threedfp_email VARCHAR(255)",
            "threedfp_pending_device_code VARCHAR(255)",
            "threedfp_pending_interval INTEGER",
            "threedfp_pending_at TIMESTAMP",
            "threedfp_pending_base VARCHAR(255)",
        ):
            await add_column(conn, "users", definition)

    if not await table_exists(conn, "threedfp_spool_links"):
        sqlite = conn.dialect.name == "sqlite"
        pk = "INTEGER PRIMARY KEY" if sqlite else "SERIAL PRIMARY KEY"
        ts = "DATETIME" if sqlite else "TIMESTAMP"
        await conn.exec_driver_sql(
            f"""CREATE TABLE threedfp_spool_links (
            id {pk},
            spool_id INTEGER REFERENCES spool(id) ON DELETE CASCADE,
            spoolman_spool_id INTEGER,
            spoolman_registered VARCHAR(40),
            filament_id INTEGER NOT NULL,
            created_at {ts} DEFAULT CURRENT_TIMESTAMP,
            updated_at {ts} DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT ck_threedfp_spool_links_one_inventory CHECK ((spool_id IS NULL) <> (spoolman_spool_id IS NULL))
            )"""
        )
    # Unique indexes of the model's names (``unique=True, index=True``), so a database
    # this migration builds -- the PostgreSQL import of an older file -- has the shape
    # ``create_all`` gives.
    for ddl in (
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_threedfp_spool_links_spool_id ON threedfp_spool_links (spool_id)",
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_threedfp_spool_links_spoolman_spool_id"
        " ON threedfp_spool_links (spoolman_spool_id)",
    ):
        await conn.exec_driver_sql(ddl)


async def seed(session_factory):
    """Grant ``threedfp:auth`` to Administrators and the system Operators group, once."""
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
            logger.info("m304: seeded threedfp:auth into %d group(s)", dirty)
