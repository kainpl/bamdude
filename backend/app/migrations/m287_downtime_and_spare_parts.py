"""«Extended maintenance»: the downtime journal and the spare-parts catalog (spec
maintenance-downtime-and-spare-parts, stage A).

An opt-in module beside the maintenance a farm has (owner, 2026-12-09). Its tables:

- ``downtime_causes`` — why a printer stood; ten seeded by ``cause_code`` (named through
  ``downtime_causes_{lang}.json``), the farm adds its own. A cause in use is archived.
- ``downtime_hms_exclusions`` — HMS codes that are no downtime (runouts, routine notices).
- ``downtime_records`` — one stretch a printer could not print; at most one OPEN per printer
  (the partial unique index ``ix_downtime_records_one_open``); a record outlives its printer
  under the name it had.
- ``downtime_events``, ``downtime_photos``, ``downtime_record_parts`` — what the triggers saw,
  the record's photos (their own store) and the spare parts used (a count, no money).
- ``spare_part_groups``, ``spare_part_characteristics``, ``spare_part_items`` (+ values and
  printer models) — the catalog; an item is its group, manufacturer and normalised values.
- ``maintenance_history.downtime_record_id`` — the record a task reset was done in.

The rights ``spare_parts:read`` / ``update`` / ``manage`` are seeded the m286 way: Administrators
all three; a group holding ``maintenance:update`` read + update; one holding ``maintenance:read``
read. The causes are inserted by code, once — an archived one is not brought back.

The HMS list is seeded with the routine codes (``SEED_PATTERNS``), derived once from the HMS
catalogue of this step: every fatal / serious filament runout («filament … has run out», «Slot N
is empty») whose every catalogue match reads as a runout and nothing else (no «abnormal»,
«broken», «may be», …), collapsed by ``?`` on the unit index and, where no fault shares the
shape, on the slot digit; plus «device is busy» (``05004004``, ``0500C07F``) and «MQTT command
verification failed» (``0500050000010007``). A runout that also reports a fault (``…0005``,
purging went abnormally) stays a downtime. The farm may remove any of them; this step never
brings one back. A seeded row has no note: the list shows the catalogue's own text of the codes
it matches, in the system language.
"""

import logging

from sqlalchemy import JSON, Boolean, DateTime, Integer, String, column, insert, select, table, update

from backend.app.migrations.helpers import add_column, table_exists

logger = logging.getLogger(__name__)

version = 287
name = "downtime_and_spare_parts"

READ, UPDATE, MANAGE = "spare_parts:read", "spare_parts:update", "spare_parts:manage"

#: (cause_code, English name, category, planned) — the names as written by this step; readers
#: name a seeded cause through ``downtime_causes_{lang}.json``.
SEEDED_CAUSES = (
    ("nozzle_clog", "Nozzle clog", "hotend", False),
    ("hotend_replacement", "Hotend replacement", "hotend", False),
    ("extruder_grinding", "Extruder grinding filament", "extruder", False),
    ("belt_or_rod", "Belt or rod problem", "motion", False),
    ("bed_adhesion", "Bed adhesion", "bed", False),
    ("ams_feed", "AMS feed problem", "ams", False),
    ("electrical_fault", "Electrical fault", "electrics", False),
    ("firmware_or_network", "Firmware or network", "firmware", False),
    ("operator_error", "Operator error", "operator", False),
    ("planned_maintenance", "Planned maintenance", "planned", True),
)

#: The routine HMS codes (see the docstring); frozen with this step, never re-derived.
SEED_PATTERNS = (
    "0700200000020002",
    "0701200000020002",
    "0702200000020002",
    "0703200000020002",
    "0704200000020002",
    "0705200000020002",
    "0706200000020002",
    "0707200000020002",
    "07??200000020001",
    "07??210000020001",
    "07??210000020002",
    "07??220000020001",
    "07??220000020002",
    "07??230000020001",
    "07??230000020002",
    "12??2?0000020001",
    "12??2?0000020002",
    "1800200000020002",
    "1801200000020002",
    "1802200000020002",
    "1803200000020002",
    "1804200000020002",
    "1805200000020002",
    "1806200000020002",
    "1807200000020002",
    "18??200000020001",
    "18??210000020001",
    "18??210000020002",
    "18??220000020001",
    "18??220000020002",
    "18??230000020001",
    "18??230000020002",
    "2A??7?0000020007",
    "05004004",
    "0500C07F",
    "0500050000010007",
)

# The columns as they are at this step — never the ORM model, which inherits later ones.
_groups = table(
    "groups",
    column("id", Integer),
    column("name", String),
    column("is_system", Boolean),
    column("permissions", JSON),
)
_causes = table(
    "downtime_causes",
    column("id", Integer),
    column("cause_code", String),
    column("name", String),
    column("category", String),
    column("planned", Boolean),
    column("sort_order", Integer),
    column("is_archived", Boolean),
    column("created_at", DateTime),
)
_exclusions = table(
    "downtime_hms_exclusions",
    column("id", Integer),
    column("pattern", String),
    column("note", String),
    column("seeded", Boolean),
    column("created_at", DateTime),
)


async def upgrade(conn):
    sqlite = conn.dialect.name == "sqlite"
    pk = "INTEGER PRIMARY KEY" if sqlite else "SERIAL PRIMARY KEY"
    ts = "DATETIME" if sqlite else "TIMESTAMP"
    real = "FLOAT"

    tables = (
        (
            "downtime_causes",
            f"""
            id {pk},
            cause_code VARCHAR(64) UNIQUE,
            name VARCHAR(120) NOT NULL,
            category VARCHAR(24) NOT NULL,
            planned BOOLEAN NOT NULL DEFAULT FALSE,
            sort_order INTEGER NOT NULL DEFAULT 0,
            is_archived BOOLEAN NOT NULL DEFAULT FALSE,
            created_at {ts} NOT NULL
            """,
        ),
        (
            "downtime_hms_exclusions",
            f"""
            id {pk},
            pattern VARCHAR(16) NOT NULL UNIQUE,
            note VARCHAR(255),
            seeded BOOLEAN NOT NULL DEFAULT FALSE,
            created_at {ts} NOT NULL
            """,
        ),
        (
            "downtime_records",
            f"""
            id {pk},
            printer_id INTEGER REFERENCES printers(id) ON DELETE SET NULL,
            printer_name VARCHAR(255) NOT NULL DEFAULT '',
            started_at {ts} NOT NULL,
            ended_at {ts},
            auto_started_at {ts},
            auto_ended_at {ts},
            hours_at_start {real},
            hours_at_end {real},
            cause_id INTEGER REFERENCES downtime_causes(id),
            description TEXT,
            not_downtime BOOLEAN NOT NULL DEFAULT FALSE,
            opened_by VARCHAR(8) NOT NULL DEFAULT 'system',
            opened_by_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
            handled_by_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
            handled_by_chat_id INTEGER REFERENCES telegram_chats(id) ON DELETE SET NULL,
            handled_by_name VARCHAR(100),
            created_at {ts} NOT NULL,
            updated_at {ts} NOT NULL
            """,
        ),
        (
            "downtime_photos",
            f"""
            id {pk},
            record_id INTEGER NOT NULL REFERENCES downtime_records(id) ON DELETE CASCADE,
            stored_name VARCHAR(64) NOT NULL,
            original_name VARCHAR(255),
            caption VARCHAR(500),
            width INTEGER,
            height INTEGER,
            size_bytes INTEGER,
            uploaded_by_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
            created_at {ts} NOT NULL
            """,
        ),
        (
            "downtime_events",
            f"""
            id {pk},
            record_id INTEGER NOT NULL REFERENCES downtime_records(id) ON DELETE CASCADE,
            kind VARCHAR(24) NOT NULL,
            occurred_at {ts} NOT NULL,
            hms_code VARCHAR(16),
            hms_text VARCHAR(500),
            archive_id INTEGER REFERENCES print_archives(id) ON DELETE SET NULL,
            print_name VARCHAR(255),
            detector VARCHAR(24),
            photo_id INTEGER REFERENCES downtime_photos(id) ON DELETE SET NULL
            """,
        ),
        (
            "spare_part_groups",
            f"""
            id {pk},
            name VARCHAR(120) NOT NULL,
            name_key VARCHAR(120) NOT NULL UNIQUE,
            unit VARCHAR(16) NOT NULL DEFAULT 'pcs',
            installable BOOLEAN NOT NULL DEFAULT FALSE,
            is_archived BOOLEAN NOT NULL DEFAULT FALSE,
            created_at {ts} NOT NULL
            """,
        ),
        (
            "spare_part_characteristics",
            f"""
            id {pk},
            group_id INTEGER NOT NULL REFERENCES spare_part_groups(id) ON DELETE CASCADE,
            name VARCHAR(80) NOT NULL,
            name_key VARCHAR(80) NOT NULL,
            numeric BOOLEAN NOT NULL DEFAULT FALSE,
            position INTEGER NOT NULL DEFAULT 0,
            CONSTRAINT uq_spare_part_characteristics_group_name UNIQUE (group_id, name_key)
            """,
        ),
        (
            "spare_part_items",
            f"""
            id {pk},
            group_id INTEGER NOT NULL REFERENCES spare_part_groups(id),
            manufacturer VARCHAR(120) NOT NULL DEFAULT '',
            identity_key VARCHAR(1024) NOT NULL,
            part_number VARCHAR(120),
            purchase_url VARCHAR(1000),
            shelf_location VARCHAR(64),
            min_quantity {real},
            note TEXT,
            is_archived BOOLEAN NOT NULL DEFAULT FALSE,
            created_at {ts} NOT NULL,
            updated_at {ts} NOT NULL,
            CONSTRAINT uq_spare_part_items_group_identity UNIQUE (group_id, identity_key)
            """,
        ),
        (
            "spare_part_item_values",
            """
            item_id INTEGER NOT NULL REFERENCES spare_part_items(id) ON DELETE CASCADE,
            characteristic_id INTEGER NOT NULL REFERENCES spare_part_characteristics(id) ON DELETE CASCADE,
            value VARCHAR(120) NOT NULL,
            PRIMARY KEY (item_id, characteristic_id)
            """,
        ),
        (
            "spare_part_item_models",
            """
            item_id INTEGER NOT NULL REFERENCES spare_part_items(id) ON DELETE CASCADE,
            printer_model VARCHAR(64) NOT NULL,
            PRIMARY KEY (item_id, printer_model)
            """,
        ),
        (
            "downtime_record_parts",
            f"""
            id {pk},
            record_id INTEGER NOT NULL REFERENCES downtime_records(id) ON DELETE CASCADE,
            item_id INTEGER NOT NULL REFERENCES spare_part_items(id),
            quantity {real} NOT NULL,
            note VARCHAR(255),
            created_at {ts} NOT NULL
            """,
        ),
    )
    for table_name, body in tables:
        if not await table_exists(conn, table_name):
            await conn.exec_driver_sql(f"CREATE TABLE {table_name} ({body})")

    for ddl in (
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_downtime_records_one_open ON downtime_records (printer_id)"
        " WHERE ended_at IS NULL AND printer_id IS NOT NULL",
        "CREATE INDEX IF NOT EXISTS ix_downtime_records_printer_id ON downtime_records (printer_id)",
        "CREATE INDEX IF NOT EXISTS ix_downtime_records_started_at ON downtime_records (started_at)",
        "CREATE INDEX IF NOT EXISTS ix_downtime_events_record_id ON downtime_events (record_id)",
        "CREATE INDEX IF NOT EXISTS ix_downtime_photos_record_id ON downtime_photos (record_id)",
        "CREATE INDEX IF NOT EXISTS ix_downtime_record_parts_record_id ON downtime_record_parts (record_id)",
        "CREATE INDEX IF NOT EXISTS ix_downtime_record_parts_item_id ON downtime_record_parts (item_id)",
        "CREATE INDEX IF NOT EXISTS ix_spare_part_items_group_id ON spare_part_items (group_id)",
    ):
        await conn.exec_driver_sql(ddl)

    if await table_exists(conn, "maintenance_history"):
        await add_column(
            conn,
            "maintenance_history",
            "downtime_record_id INTEGER REFERENCES downtime_records(id) ON DELETE SET NULL",
        )
        await conn.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_maintenance_history_downtime_record_id"
            " ON maintenance_history (downtime_record_id)"
        )


async def replay(conn):
    """Repeat-safe: every table, column and index is created only when missing."""
    await upgrade(conn)


async def seed(session_factory):
    """The three rights, the ten causes and the routine HMS codes, each once."""
    await _seed_rights(session_factory)
    await _seed_causes(session_factory)
    await _seed_hms(session_factory)


async def _seed_rights(session_factory):
    async with session_factory() as db:
        result = await db.execute(select(_groups.c.id, _groups.c.name, _groups.c.is_system, _groups.c.permissions))
        dirty = 0
        for row in result.all():
            current = list(row.permissions or [])
            if bool(row.is_system) and row.name == "Administrators":
                wanted = [READ, UPDATE, MANAGE]
            elif "maintenance:update" in current:
                wanted = [READ, UPDATE]
            elif "maintenance:read" in current:
                wanted = [READ]
            else:
                continue
            missing = [permission for permission in wanted if permission not in current]
            if not missing:
                continue
            await db.execute(update(_groups).where(_groups.c.id == row.id).values(permissions=[*current, *missing]))
            dirty += 1
        if dirty:
            await db.commit()
            logger.info("m287: seeded the spare-parts rights into %d group(s)", dirty)


async def _seed_causes(session_factory):
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    async with session_factory() as db:
        present = set(
            (await db.execute(select(_causes.c.cause_code).where(_causes.c.cause_code.is_not(None)))).scalars().all()
        )
        rows = [
            {
                "cause_code": code,
                "name": label,
                "category": category,
                "planned": planned,
                "sort_order": (index + 1) * 10,
                "is_archived": False,
                "created_at": now,
            }
            for index, (code, label, category, planned) in enumerate(SEEDED_CAUSES)
            if code not in present
        ]
        if rows:
            await db.execute(insert(_causes), rows)
            await db.commit()
            logger.info("m287: seeded %d downtime cause(s)", len(rows))


async def _seed_hms(session_factory):
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    async with session_factory() as db:
        present = set((await db.execute(select(_exclusions.c.pattern))).scalars().all())
        rows = [
            {
                "pattern": pattern,
                "note": None,
                "seeded": True,
                "created_at": now,
            }
            for pattern in SEED_PATTERNS
            if pattern not in present
        ]
        if rows:
            await db.execute(insert(_exclusions), rows)
            await db.commit()
            logger.info("m287: seeded %d routine HMS code(s)", len(rows))
