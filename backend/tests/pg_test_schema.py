"""A PostgreSQL test schema per process: built once, then emptied for every later test.

The PostgreSQL twins (``integration/queue_test_database.test_engine`` and the fixtures like it) gave every test a schema
of its own — CREATE SCHEMA, ``create_all`` of the whole model, DROP SCHEMA … CASCADE at the end: 1.4 s a test on a
local server (2026-11-30), most of a twin suite's time (on CI the 310 post-rebuild tests took 391 s). Here a process
builds a schema the first time a test asks for one, and every later test gets that schema emptied, in 0.13 s. Emptied,
it is what a fresh ``create_all`` leaves:

- Rows: DELETE from every table, with the foreign-key triggers off for that transaction only
  (``session_replication_role``, a superuser's setting; where the role is not one, every test gets a new schema).
- Sequences: each restarts at its own START. Upstream (be7182ae9) sets every sequence to 1; here the build decides
  where a counter begins and the reset keeps it. A ``create_all`` schema starts the printers' counter at 1 too — the
  bound of ``core/printer_id_bound`` is m262's, and a test schema runs no migration.
- The schema itself: a fingerprint of its relations, columns, defaults, constraints, indexes, triggers, functions,
  types and sequences, taken after the build. A test that changed any of it (a migration twin's DDL), or a model
  shape that changed since (``schema_image.metadata_shape``), gets a new schema.

A test whose leftovers still hold a lock (a session it never closed) would make the next test's DELETE wait for it;
the wait is bounded and the next test gets a new schema instead, as every test did before. Schemas a process left are
dropped when its session ends (``conftest.pytest_sessionfinish``).

A fixture keeps its connections' ``application_name`` the test's own (``application_name``), not the schema's: a
monitor that looks for its waiters in ``pg_stat_activity`` by name must not count another test's backend.
"""

from __future__ import annotations

import asyncio
import re
import sys
from dataclasses import dataclass
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from backend.app.core.database import Base, import_all_models
from backend.tests.schema_image import metadata_shape

_NAME = re.compile(r"[a-z][a-z0-9_]{0,62}")
# How long emptying waits for a lock before the test takes a new schema instead.
_LOCK_WAIT = "5s"

_FINGERPRINT = """
WITH ns AS (SELECT oid FROM pg_namespace WHERE nspname = :schema)
SELECT md5(coalesce(string_agg(item, ',' ORDER BY item), '')) FROM (
    SELECT 'rel:' || c.relname || ':' || c.relkind::text || ':' || coalesce(a.attname, '') || ':'
        || coalesce(format_type(a.atttypid, a.atttypmod), '') || ':' || coalesce(a.attnotnull::text, '')
        || ':' || coalesce(pg_get_expr(d.adbin, d.adrelid), '') AS item
    FROM pg_class c
    LEFT JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
    LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
    WHERE c.relnamespace = (SELECT oid FROM ns)
    UNION ALL
    SELECT 'constraint:' || conname || ':' || pg_get_constraintdef(oid)
    FROM pg_constraint WHERE connamespace = (SELECT oid FROM ns)
    UNION ALL
    SELECT 'index:' || pg_get_indexdef(i.indexrelid)
    FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
    WHERE c.relnamespace = (SELECT oid FROM ns)
    UNION ALL
    SELECT 'trigger:' || pg_get_triggerdef(t.oid)
    FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
    WHERE c.relnamespace = (SELECT oid FROM ns) AND NOT t.tgisinternal
    UNION ALL
    SELECT 'function:' || p.oid::regprocedure::text || ':' || md5(coalesce(p.prosrc, ''))
    FROM pg_proc p WHERE p.pronamespace = (SELECT oid FROM ns)
    UNION ALL
    SELECT 'type:' || t.typname || ':' || t.typtype::text || ':' || coalesce(
        (SELECT string_agg(e.enumlabel, ',' ORDER BY e.enumsortorder) FROM pg_enum e WHERE e.enumtypid = t.oid), '')
    FROM pg_type t WHERE t.typnamespace = (SELECT oid FROM ns) AND t.typtype IN ('e', 'd')
    UNION ALL
    SELECT 'view:' || c.relname || ':' || pg_get_viewdef(c.oid)
    FROM pg_class c WHERE c.relnamespace = (SELECT oid FROM ns) AND c.relkind IN ('v', 'm')
    UNION ALL
    SELECT 'sequence:' || c.relname || ':' || s.seqstart || ':' || s.seqincrement || ':' || s.seqmin || ':'
        || s.seqmax || ':' || s.seqcycle::text
    FROM pg_sequence s JOIN pg_class c ON c.oid = s.seqrelid
    WHERE c.relnamespace = (SELECT oid FROM ns)
) AS items
"""

# The schema's name is ours and checked against _NAME before it is written into the block.
_EMPTY = """
DO $$
DECLARE r record;
BEGIN
    PERFORM set_config('session_replication_role', 'replica', true);
    FOR r IN SELECT c.oid::regclass AS rel FROM pg_class c
             WHERE c.relkind IN ('r', 'p') AND c.relnamespace = '{schema}'::regnamespace LOOP
        EXECUTE format('DELETE FROM %s', r.rel);
    END LOOP;
    FOR r IN SELECT c.oid::regclass AS seq FROM pg_class c
             WHERE c.relkind = 'S' AND c.relnamespace = '{schema}'::regnamespace LOOP
        EXECUTE format('ALTER SEQUENCE %s RESTART', r.seq);
    END LOOP;
END $$
"""


@dataclass
class _Built:
    url: str
    name: str
    shape: tuple
    fingerprint: str


# prefix -> the schema this process keeps for it; every schema it built, for the drop at the end.
_KEPT: dict[str, _Built] = {}
_CREATED: dict[str, str] = {}
_SUPERUSER: dict[str, bool] = {}


def application_name(schema: str) -> str:
    """A name of this test's own for its connections (63 characters at most, as the server keeps)."""
    return f"{schema[:40]}_{uuid4().hex[:12]}"


def _admin(url: str, schema: str | None = None):
    settings = {"timezone": "UTC"}
    if schema:
        settings["search_path"] = schema
    return create_async_engine(url, poolclass=NullPool, connect_args={"server_settings": settings})


def _lock_wait(exc: DBAPIError) -> bool:
    return getattr(exc.orig, "sqlstate", None) == "55P03"


async def _fingerprint(connection, schema: str) -> str:
    return (await connection.execute(text(_FINGERPRINT), {"schema": schema})).scalar_one()


async def _emptied(kept: _Built) -> bool:
    """Empty the kept schema in place; False when it is not the schema it was built as, or a lock held it."""
    engine = _admin(kept.url, kept.name)
    try:
        async with engine.begin() as connection:
            if kept.url not in _SUPERUSER:
                _SUPERUSER[kept.url] = bool(
                    (
                        await connection.execute(text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user"))
                    ).scalar_one()
                )
            if not _SUPERUSER[kept.url] or await _fingerprint(connection, kept.name) != kept.fingerprint:
                return False
            await connection.execute(text(f"SET LOCAL lock_timeout = '{_LOCK_WAIT}'"))
            await connection.execute(text(_EMPTY.replace("{schema}", kept.name)))
        return True
    except DBAPIError as exc:
        if _lock_wait(exc):
            return False
        raise
    finally:
        await engine.dispose()


async def _drop(url: str, schema: str) -> bool:
    engine = _admin(url)
    try:
        async with engine.begin() as connection:
            await connection.execute(text(f"SET LOCAL lock_timeout = '{_LOCK_WAIT}'"))
            await connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        return True
    except DBAPIError as exc:
        if _lock_wait(exc):
            return False
        raise
    finally:
        await engine.dispose()


async def schema_for_test(url: str, prefix: str) -> str:
    """The name of a schema just as a fresh ``create_all`` leaves it, for this test's ``search_path``.

    ``prefix`` names the fixture (``dispatch_``, ``meter_``…); the name stays the same for every test of the process
    while the schema can be emptied, and changes when it is built anew.
    """
    import_all_models()
    shape = metadata_shape()
    kept = _KEPT.get(prefix)
    if kept is not None:
        if kept.url == url and kept.shape == shape and await _emptied(kept):
            return kept.name
        del _KEPT[prefix]
        # Gone now, or left for the end of the session when a lock still holds it.
        if await _drop(kept.url, kept.name):
            _CREATED.pop(kept.name, None)
    name = prefix + uuid4().hex
    if not _NAME.fullmatch(name):
        raise ValueError(f"not a test schema name: {name!r}")
    _CREATED[name] = url
    engine = _admin(url, name)
    try:
        async with engine.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{name}"'))
            await connection.run_sync(Base.metadata.create_all)
            fingerprint = await _fingerprint(connection, name)
    finally:
        await engine.dispose()
    _KEPT[prefix] = _Built(url, name, shape, fingerprint)
    return name


async def drop_created() -> list[str]:
    """Drop every schema this process built; the names that stay (still locked, or the database is gone)."""
    created = dict(_CREATED)
    _CREATED.clear()
    _KEPT.clear()
    stayed = []
    for name, url in created.items():
        try:
            if not await _drop(url, name):
                stayed.append(name)
        except Exception as exc:  # noqa: BLE001 - a scratch database may be gone; the session's result stands
            sys.stderr.write(f"pg_test_schema: {name} was not dropped: {exc!r}\n")
            stayed.append(name)
    return stayed


def drop_created_schemas() -> None:
    """``drop_created`` at the end of a session (``conftest.pytest_sessionfinish``), outside any event loop."""
    if not _CREATED:
        return
    for name in asyncio.run(drop_created()):
        sys.stderr.write(f"pg_test_schema: {name} stays in the database\n")
