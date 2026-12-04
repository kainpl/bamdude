"""Portable database operations - cross-dialect backup, restore, and auto-migration.

Backups are always in portable SQLite format regardless of database backend.
Restore can import SQLite backups into both SQLite and PostgreSQL.
Auto-migration transfers data from local SQLite to PostgreSQL on first PG start.
"""

import asyncio
import logging
import os
import re
import sqlite3
import tempfile
from contextlib import asynccontextmanager, closing, contextmanager
from datetime import date, datetime, timezone
from pathlib import Path

from sqlalchemy import MetaData, text

logger = logging.getLogger(__name__)


def _is_datetime_column(col) -> bool:
    """Whether the column stores a date/time, so a ``func.now()`` server-default
    can be substituted with a Python ``datetime``."""
    type_name = str(col.type).upper()
    return "TIMESTAMP" in type_name or "DATETIME" in type_name or type_name == "DATE"


@contextmanager
def _staged_output(output_path: Path):
    """Own the temporary file until a complete backup can replace the destination."""
    fd, name = tempfile.mkstemp(prefix=f".{output_path.name}.", suffix=".tmp", dir=output_path.parent)
    os.close(fd)
    staging = Path(name)
    try:
        yield staging
        os.replace(staging, output_path)
    finally:
        staging.unlink(missing_ok=True)


def _sqlite_connection(path: Path):
    # mode=ro refuses missing files instead of creating an empty "backup".
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)


def validate_sqlite_backup(path: Path, *, require_app_schema: bool = False) -> None:
    """Reject damaged/incompatible files before touching the destination or services.

    Old files without migration history remain supported. Their schema is owned
    by the file; the normal legacy bootstrap and pending migration chain apply.
    """
    from backend.app.migrations import _discover_migrations

    try:
        with closing(_sqlite_connection(path)) as src:
            if src.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("SQLite integrity check failed")
            tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not tables:
                raise ValueError("Backup database has no tables")
            if require_app_schema and not {"printers", "settings"} <= tables:
                raise ValueError("Backup is missing application tables")
            if require_app_schema and not {"key", "value"} <= {
                r[1] for r in src.execute("PRAGMA table_info(settings)")
            }:
                raise ValueError("Backup is missing application settings columns")
            if "_migrations" in tables:
                versions = {r[0] for r in src.execute("SELECT version FROM _migrations")}
                known = {m["version"] for m in _discover_migrations()}
                if versions - known:
                    raise ValueError("Backup contains newer or unsupported migrations")
    except sqlite3.Error as exc:
        raise ValueError("Backup is not a readable SQLite database") from exc


def _snapshot_sqlite(source: Path, destination: Path) -> None:
    with closing(_sqlite_connection(source)) as src, closing(sqlite3.connect(destination)) as dst:
        src.backup(dst, pages=256)


async def _file_work(function, *args, **kwargs):
    """Join off-thread file work even on cancellation, before its directory disappears."""
    task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
        except Exception:
            if not cancelled:
                raise
            break
    if cancelled:
        if not task.cancelled() and task.exception() is not None:
            logger.error("File operation failed while backup was being cancelled: %s", task.exception())
        raise asyncio.CancelledError
    return task.result()


async def _annotate_sqlite_snapshot(path, metadata):
    """Diagnostic proof on the private snapshot, never a live DB edit."""
    if "settings" not in metadata.tables:
        return
    from sqlalchemy.ext.asyncio import create_async_engine

    from backend.app.core.schema_conform_repair import data_residuals
    from backend.app.core.schema_repair_state import PORTABLE, VERSION, put_record

    image = create_async_engine(f"sqlite+aiosqlite:///{path}")
    try:
        async with image.begin() as conn:
            reports = await data_residuals(conn, metadata, accepted_calibration=True)
            await put_record(conn, PORTABLE, {"version": VERSION, "entries": reports})
    finally:
        await image.dispose()


async def dump_to_sqlite(engine, metadata, output_path: Path) -> None:
    """Export a consistent database snapshot to the existing portable SQLite format."""
    from backend.app.core.db_dialect import is_sqlite

    if is_sqlite():
        # Read through SQLite, including committed WAL pages. Checkpoint + copy
        # can race writers and does not capture a consistent live database.
        with _staged_output(output_path) as staging:
            await _file_work(_snapshot_sqlite, Path(engine.url.database), staging)
            await _annotate_sqlite_snapshot(staging, metadata)
    else:
        await _export_pg_to_sqlite(engine, metadata, output_path)


def _portable_metadata(metadata) -> MetaData:
    """Full canonical DDL, without altering the models used by bootstrap migrations."""
    from sqlalchemy import Column, DateTime, Integer, String, Table, func

    portable = MetaData()
    for table in metadata.tables.values():
        copy = table.to_metadata(portable)
        for col in list(copy.c):
            if col.info.get("migration_shim"):
                # These are standalone bootstrap columns. Refuse a future shim
                # that participates in a constraint/index rather than corrupt DDL.
                if col.primary_key or col.foreign_keys or any(col.name in i.columns for i in copy.indexes):
                    raise ValueError(f"Constrained migration shim: {table.name}.{col.name}")
                if any(col.name in c.columns for c in copy.constraints):
                    raise ValueError(f"Constrained migration shim: {table.name}.{col.name}")
                copy._columns.remove(col)
    Table(
        "_migrations",
        portable,
        Column("id", Integer, primary_key=True),
        Column("version", Integer, nullable=False, unique=True),
        Column("name", String(100), nullable=False),
        Column("applied_at", DateTime, server_default=func.current_timestamp()),
    )
    return portable


async def _check_export_schema(conn, portable, models) -> None:
    """Never silently drop source data that the portable schema cannot represent."""
    from sqlalchemy import inspect

    def inventory(sync_conn):
        inspector = inspect(sync_conn)
        return {name: {c["name"] for c in inspector.get_columns(name)} for name in inspector.get_table_names()}

    present = await conn.run_sync(inventory)
    expected = set(portable.tables)
    if set(present) != expected:
        raise ValueError(
            f"Portable schema mismatch: missing tables {sorted(expected - present.keys())}; "
            f"unhandled tables {sorted(present.keys() - expected)}"
        )
    if conn.dialect.name == "postgresql":
        from backend.app.migrations import _discover_migrations

        versions = set((await conn.execute(text("SELECT version FROM _migrations"))).scalars())
        if versions != {m["version"] for m in _discover_migrations()}:
            # Canonical DDL describes the current application, not an older
            # migration level. Never discard legacy shim values from a source
            # whose converters have not run yet.
            raise ValueError("Finish database migrations before creating a portable backup")
    for name, table in portable.tables.items():
        wanted = set(table.c.keys())
        ignored = (
            {c.name for c in models.tables[name].c if c.info.get("migration_shim")} if name in models.tables else set()
        )
        if name == "print_archives":
            ignored.add("search_vector")  # Rebuilt as SQLite FTS, never copied as user data.
        missing, extra = wanted - present[name], present[name] - wanted - ignored
        if missing or extra:
            raise ValueError(
                f"Portable schema mismatch in {name}: missing {sorted(missing)}; unhandled {sorted(extra)}"
            )


def _create_portable_schema(portable, staging: Path) -> None:
    from sqlalchemy import create_engine as create_sync_engine

    # Staging engine: no case-folding listener (core/case_folding.py) — nothing
    # case-insensitive runs here; add configure_sqlite_connection if that ever changes.
    schema_engine = create_sync_engine(f"sqlite:///{staging}")
    try:
        portable.create_all(schema_engine)
    finally:
        schema_engine.dispose()


def _check_and_commit(dst) -> None:
    violations = dst.execute("PRAGMA foreign_key_check").fetchmany(5)
    if violations:
        raise ValueError(f"Portable backup has foreign key violations: {violations}")
    dst.commit()


async def _export_pg_to_sqlite(engine, metadata, output_path: Path) -> None:
    """Export canonical DDL + data + migration history from one read-only snapshot.

    Copying the metadata, creating the schema, writing the rows and the final
    FK check + commit are synchronous and grow with the database: each runs in
    a worker thread through ``_file_work`` (measured: a 15 s stall of the event
    loop on a farm's PostgreSQL, 2026-12-04). The staging connection is used by
    one call at a time; ``_file_work`` joins its thread before returning, also
    on cancellation, hence ``check_same_thread=False`` is safe.
    """
    import json

    from sqlalchemy import JSON, Text, cast, select
    from sqlalchemy.ext.asyncio import create_async_engine

    portable = await _file_work(_portable_metadata, metadata)
    with _staged_output(output_path) as staging:
        async with engine.connect() as conn, conn.begin():
            if engine.dialect.name == "postgresql":
                # Issue before the first SELECT. Plain READ COMMITTED takes a
                # new snapshot for each table and can mix parent/child revisions.
                await conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            await _check_export_schema(conn, portable, metadata)
            from backend.app.core.schema_portable_residuals import adapt_portable

            residuals = await adapt_portable(conn, portable, metadata) if conn.dialect.name == "postgresql" else []
            await _file_work(_create_portable_schema, portable, staging)
            with closing(sqlite3.connect(staging, check_same_thread=False)) as dst:
                # Cyclic FKs require loading without enforcement. Constraints
                # remain in the portable DDL, and are checked after all rows land.
                dst.execute("PRAGMA foreign_keys = OFF")
                now = datetime.now(timezone.utc).replace(tzinfo=None)
                for table in portable.tables.values():
                    columns = list(table.c)
                    defaults = {}
                    for col in columns:
                        if not col.nullable:
                            if col.default is not None:
                                default = col.default.arg
                                defaults[col.name] = default(None) if callable(default) else default
                            elif col.server_default is not None and _is_datetime_column(col):
                                defaults[col.name] = now
                    quoted = ", ".join(_quote(c.name) for c in columns)
                    placeholders = ", ".join("?" for _ in columns)
                    insert = f"INSERT INTO {_quote(table.name)} ({quoted}) VALUES ({placeholders})"  # noqa: S608

                    def serialize(row, columns=columns, defaults=defaults):
                        values = []
                        for col, value in zip(columns, row, strict=True):
                            if value is None and col.name in defaults:
                                value = defaults[col.name]
                                if isinstance(col.type, JSON):
                                    value = json.dumps(value)
                            if isinstance(value, datetime):
                                value = value.isoformat(" ")
                            elif isinstance(value, date):
                                value = value.isoformat()
                            values.append(value)
                        return tuple(values)

                    # Read JSON as text, preserving SQL NULL vs JSON null and
                    # scalar strings/booleans without decoding/re-encoding them.
                    statement = select(
                        *(cast(c, Text).label(c.name) if isinstance(c.type, JSON) else c for c in columns)
                    )

                    def write(rows, insert=insert, serialize=serialize):
                        dst.executemany(insert, [serialize(row) for row in rows])

                    async with conn.stream(statement) as result:
                        async for rows in result.partitions(500):
                            await _file_work(write, rows)
                if conn.dialect.name == "postgresql":
                    await _carry_id_counters(conn, portable, dst)
                if "settings" in portable.tables:
                    from backend.app.core.schema_repair_state import PORTABLE, VERSION, encode

                    # This is diagnostic data only. New restores re-prove every
                    # object and require their own calibration confirmation.
                    dst.execute('DELETE FROM settings WHERE "key"=?', (PORTABLE,))
                    dst.execute(
                        'INSERT INTO settings("key",value) VALUES (?,?)',
                        (PORTABLE, encode({"version": VERSION, "entries": residuals})),
                    )
                    if residuals:
                        logger.warning("Portable backup preserves %d schema data residuals", len(residuals))
                await _file_work(_check_and_commit, dst)
        if "print_archives" in portable.tables:
            from backend.app.migrations.m001_bamdude_baseline import _setup_sqlite_fts

            # Staging engine: no case-folding listener (core/case_folding.py) — nothing
            # case-insensitive runs here; add configure_sqlite_connection if that ever changes.
            fts_engine = create_async_engine(f"sqlite+aiosqlite:///{staging}")
            try:
                async with fts_engine.begin() as conn:
                    await _setup_sqlite_fts(conn)
                    # Explicit rebuild surfaces errors the legacy helper tolerates.
                    await conn.execute(text("INSERT INTO archive_fts(archive_fts) VALUES ('rebuild')"))
            finally:
                await fts_engine.dispose()
        await _file_work(validate_sqlite_backup, staging)
    logger.info("PostgreSQL exported to portable SQLite: %s", output_path)


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


async def _carry_id_counters(conn, portable, dst) -> None:
    """Give the copy's AUTOINCREMENT tables the counter PostgreSQL has reached (C047, spec §B).

    Rows inserted with explicit ids leave ``sqlite_sequence`` at the largest id that
    is left, so a deleted newest row would get its number back on the copy. The
    sequence is read here, after the export's snapshot began: a sequence lives
    outside MVCC, so the value can only be larger than the snapshot's — a safe margin.
    """
    from backend.app.core import pg_sequences

    for table in portable.tables.values():
        if not table.dialect_options["sqlite"].get("autoincrement") or "id" not in table.c:
            continue
        state = await pg_sequences.sequence_state(conn, table.name)
        if state is None or state.issued < 1:
            continue
        current = dst.execute("SELECT seq FROM sqlite_sequence WHERE name = ?", (table.name,)).fetchone()
        if current is None:
            dst.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (table.name, state.issued))
        elif current[0] < state.issued:
            dst.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = ?", (state.issued, table.name))


def _pg_predicate(sql: str, booleans: set[str]) -> str:
    """A SQLite boolean test, spelled for PostgreSQL.

    SQLite has no boolean type, so its migrations wrote ``is_active = 1`` and
    ``auto_link_existing_accounts = 0`` — and reflection hands those back
    verbatim, inside CHECK constraints and partial-index WHERE clauses.
    PostgreSQL has no ``boolean = integer`` operator and refuses the DDL
    (measured on three real files, 2026-09-09). Only the table's own boolean
    columns are rewritten, and only against a bare or quoted 0/1; everything
    else in the predicate is left exactly as the file had it.
    """
    if not booleans:
        return sql
    names = "|".join(re.escape(c) for c in sorted(booleans, key=len, reverse=True))
    pattern = re.compile(r"(?<![\w.])(" + names + r")\s*(=|!=|<>)\s*'?([01])'?(?![\w'])")
    return pattern.sub(lambda m: f"{m.group(1)} {m.group(2)} {'true' if m.group(3) == '1' else 'false'}", sql)


def _reflect_sqlite_schema(sqlite_path: Path, models_metadata) -> MetaData:
    """The SQLite file's OWN schema, translated for PostgreSQL.

    ⚠️ This replaced ``models_metadata.create_all``, and the difference is the
    whole point. The models describe the schema at the newest migration; a
    user's file is at whatever migration it last ran. Building the target from
    the models and then copying "the columns that fit" silently discarded every
    column and table the models had since retired — and those are precisely
    the SOURCES the later migrations convert from. Measured 2026-09-09 on a
    real server: a project's file links, parts and plan vanished (m158's whole
    input), a channel's printer binding vanished (m157's ``printer_id``), and
    then the entire chain re-ran from m001 because ``_migrations`` was skipped
    too — which is how a dialect fault in m157 could take a tester's install
    down at all.

    So: reflect the file, import it at its own level WITH ``_migrations``, and
    ``init_db`` carries on from the next migration exactly as a SQLite upgrade
    would. What is translated, and why each:

    * A column the current model still declares takes the MODEL's type —
      every one, not a chosen few. SQLite enforces neither a ``VARCHAR``
      width nor a ``BOOLEAN``, so an upgraded file still says
      ``key_hash VARCHAR(64)`` from the SHA-256 days under 87-character
      pbkdf2 hashes, and ``is_active INTEGER`` under a model ``Boolean`` —
      PostgreSQL would refuse the row for the first and the partial index
      ``WHERE is_active = TRUE`` for the second (measured on four real files,
      2026-09-09). The model is also how ``Column(JSON)`` comes out ``json``
      rather than the ``TEXT`` SQLite stored it as. A column the models no
      longer know keeps its reflected type, with ``DATETIME`` → ``TIMESTAMP``
      and ``BLOB`` → ``BYTEA`` (PostgreSQL has neither spelling): it is on
      its way to being converted and dropped by a migration, which is the
      only reader it has left.
    * A boolean's ``DEFAULT 0|1`` becomes ``false|true``, and the boolean
      tests inside CHECKs and partial-index predicates likewise — see
      ``_pg_predicate``.
    * ``INTEGER PRIMARY KEY`` reflects with ``autoincrement="auto"`` and
      renders ``SERIAL`` — the ``<table>_id_seq`` names the sequence reset in
      Phase 3 already expects.

    Foreign keys are reflected and emitted as-is; Phase 1 below drops them
    from the catalogue for the load and Phase 3 restores them, so load order
    does not matter. Reflection cannot carry an expression index (it warns
    and skips), which ``conform_imported_schema`` covers after the chain.
    """
    from sqlalchemy import (
        TIMESTAMP,
        Boolean,
        CheckConstraint,
        MetaData,
        UniqueConstraint,
        create_engine,
        text as sa_text,
    )
    from sqlalchemy.dialects.postgresql import BYTEA
    from sqlalchemy.schema import DefaultClause
    from sqlalchemy.types import DateTime, LargeBinary, _Binary

    reflected = MetaData()
    # Staging engine: no case-folding listener (core/case_folding.py) — nothing
    # case-insensitive runs here; add configure_sqlite_connection if that ever changes.
    sync_engine = create_engine(f"sqlite:///{sqlite_path}")
    try:
        reflected.reflect(bind=sync_engine)
        from backend.app.core.sqlite_import_preflight import omit_redundant_notification_index

        notifications = reflected.tables.get("user_notifications")
        if notifications is not None:
            with closing(_sqlite_connection(sqlite_path)) as source:
                omit_redundant_notification_index(notifications, source)
    finally:
        sync_engine.dispose()

    for name in list(reflected.tables):
        if name.startswith("sqlite_") or name.startswith("archive_fts"):
            reflected.remove(reflected.tables[name])
            continue
        table = reflected.tables[name]
        model_table = models_metadata.tables.get(name) if models_metadata is not None else None
        for column in table.columns:
            model_col = model_table.columns.get(column.name) if model_table is not None else None
            if model_col is not None:
                column.type = model_col.type.copy()
            elif isinstance(column.type, DateTime):
                column.type = TIMESTAMP()
            elif isinstance(column.type, (LargeBinary, _Binary)):
                column.type = BYTEA()

            # SQLite-first migrations wrote ``BOOLEAN DEFAULT 0|1``; PostgreSQL
            # refuses an integer default on a boolean column ("default
            # expression is of type integer") and aborts the whole CREATE. Same
            # rule ``helpers._to_postgres_column_def`` applies to add_column,
            # here per reflected column — including the quoted spellings a
            # ``create_all`` on SQLite leaves behind ('0', '1', 'true').
            # ``DefaultClause``, not a bare TextClause: that is the shape
            # reflection produces and the only one the DDL compiler (and
            # SQLAlchemy's own repr) can read — a bare clause has no ``.arg``
            # and refuses ``__bool__``.
            if isinstance(column.type, Boolean) and column.server_default is not None:
                raw = str(getattr(column.server_default, "arg", column.server_default)).strip().strip("'").lower()
                if raw in ("0", "false", "f"):
                    column.server_default = DefaultClause(sa_text("false"))
                elif raw in ("1", "true", "t"):
                    column.server_default = DefaultClause(sa_text("true"))

        # The predicates the file carries — CHECK constraints and the WHERE of
        # a partial index — in PostgreSQL's spelling of a boolean test (see
        # _pg_predicate). A partial index reflects with ``sqlite_where`` only,
        # which PostgreSQL DDL ignores: without the copy below a UNIQUE partial
        # index would come across as a UNIQUE index over the whole table.
        booleans = {c.name for c in table.columns if isinstance(c.type, Boolean)}
        for con in [c for c in table.constraints if isinstance(c, CheckConstraint)]:
            table.constraints.discard(con)
            CheckConstraint(sa_text(_pg_predicate(str(con.sqltext), booleans)), name=con.name, table=table)
        # A UNIQUE constraint and an index may share a name in SQLite, where the
        # constraint's own index is ``sqlite_autoindex_…``: ``create_all`` writes
        # ``CONSTRAINT uq_x UNIQUE (…)`` and a migration's ``CREATE UNIQUE INDEX IF
        # NOT EXISTS uq_x`` then sees no such index and adds one (m222,
        # ``uq_user_notifications_dedupe_key``). PostgreSQL names the constraint's
        # index after the constraint, so the second one is "relation already
        # exists" and the whole import stops. The constraint already enforces it.
        constraint_names = {c.name for c in table.constraints if isinstance(c, UniqueConstraint) and c.name}
        for index in [i for i in table.indexes if i.unique and i.name in constraint_names]:
            table.indexes.discard(index)
        for index in table.indexes:
            where = index.kwargs.get("sqlite_where")
            if where is not None:
                index.dialect_options["postgresql"]["where"] = sa_text(_pg_predicate(str(where), booleans))

    # ⚠️ The foreign keys stay ON the reflected schema. Stripping them from the
    # Table objects was tried and does not work: ``create_all`` emits the FKs
    # of the cyclic group (auto_queue_items ↔ library_files ↔ library_folders ↔
    # print_archives ↔ print_queue) as separate ``ALTER TABLE ... ADD`` built
    # from the metadata's own FK registry, which that surgery never reaches —
    # the compiled ``CreateTable`` looked clean and the catalogue still had
    # every constraint (measured on a real file, 2026-09-09). Phase 1 drops
    # them from the CATALOGUE after creation and Phase 3 puts them back from
    # ``pg_get_constraintdef``, exactly as before; that is immune to how
    # SQLAlchemy chooses to emit DDL.
    return reflected


async def _restore_model_indexes(conn, models_metadata) -> None:
    """Create any model-declared index the reflected DDL could not carry.

    SQLAlchemy skips expression-based indexes on reflection (it says so, once,
    as a warning). On a file already at the newest migration nothing would ever
    recreate it — every ``CREATE INDEX IF NOT EXISTS`` in the chain has already
    run. ``checkfirst`` keeps this a no-op for everything that did come across.
    """
    from sqlalchemy import inspect as sqla_inspect
    from sqlalchemy.sql import visitors
    from sqlalchemy.sql.elements import ColumnClause

    def _do(sync_conn):
        inspector = sqla_inspect(sync_conn)
        existing_tables = set(inspector.get_table_names())
        # Per table, so no order: ``sorted_tables`` cannot order the models' FK
        # cycle and warns that it "may raise an error in a future release"
        # (upstream 58ea7a36).
        for table in models_metadata.tables.values():
            if table.name not in existing_tables:
                continue
            # ⚠️ The columns that exist in PostgreSQL right now, not the
            # model's. This used to read ``table.columns`` (the model), which
            # made the check below trivially true and, when this still ran
            # BEFORE the chain, created
            # ``ix_product_part_stock_movements_project_line_id`` on a database
            # three migrations short of having that column (measured on a real
            # 31-Aug file, 2026-09-09). It runs after the chain now, so the two
            # sets normally agree; the guard stays because it is cheap and the
            # failure it prevents is a boot that stops.
            present = {c["name"] for c in inspector.get_columns(table.name)}
            existing_indexes = {i["name"] for i in inspector.get_indexes(table.name)}
            if sync_conn.dialect.name == "sqlite":
                # SQLite reflection omits expression indexes; checkfirst alone
                # therefore tries to create our now-bound expression twice.
                existing_indexes.update(
                    sync_conn.scalars(
                        text("SELECT name FROM sqlite_schema WHERE type='index' AND tbl_name=:table"),
                        {"table": table.name},
                    )
                )
            for index in table.indexes:
                if index.name in existing_indexes:
                    continue
                # Every column the index touches, plain or inside an expression
                # (``COALESCE(a, b)`` names two), must already exist here.
                # ``visitors.iterate`` walks the expression tree and yields the
                # column clauses inside it; a plain Column yields itself.
                needed = {
                    node.name
                    for expr in index.expressions
                    for node in visitors.iterate(expr)
                    if isinstance(node, ColumnClause) and getattr(node, "name", None)
                }
                if needed and needed <= present:
                    index.create(sync_conn, checkfirst=True)

    await conn.run_sync(_do)


@asynccontextmanager
async def _fk_transaction(engine, connection=None):
    if connection is None:
        async with engine.begin() as conn:
            yield conn
    else:
        async with connection.begin_nested():
            yield connection


def _source_id_bounds(src, table_names) -> dict[str, int]:
    """The id high-water mark of each table, read from the SQLite file itself (C047, spec §B).

    ``sqlite_sequence`` keeps the counter of an AUTOINCREMENT table even after it
    has emptied. A file older than m261 has no counter for ``spool``: its bound is
    the frozen registry of ``core/spool_id_bound.py`` — every number the file still
    remembers, the orphaned usage history of spools deleted before the 409 rule
    included. That history itself is not carried (owner, 2026-11-25): the existing
    FK repair removes it, only its numbers stay reserved. A file older than m262 has
    no counter for ``printers`` either: its bound is ``core/printer_id_bound.py`` —
    historical columns the later chain drops included — joined with the file's own
    counter even when the file already has m262 (P-ID, spec §C). A file older than m263
    has no counter for ``groups``: its bound is ``core/group_id_bound.py``, joined with
    the file's own counter the same way (N07 spec §B). Reads only.
    """
    from backend.app.core import group_id_bound, printer_id_bound, spool_id_bound

    names = set(table_names)
    bounds: dict[str, int] = {}
    if src.execute("SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'sqlite_sequence'").fetchone():
        for name, seq in src.execute("SELECT name, seq FROM sqlite_sequence").fetchall():
            if name in names and isinstance(seq, int) and not isinstance(seq, bool):
                bounds[name] = max(seq, bounds.get(name, seq))
    if "spool" in names:
        spool = spool_id_bound.sqlite_bound(src, spool_id_bound.sqlite_applied_versions(src))
        if spool is not None:
            bounds["spool"] = max(spool, bounds.get("spool", spool))
        orphans = spool_id_bound.sqlite_orphan_history(src)
        if orphans:
            logger.warning(
                "The source holds %d usage-history row(s) naming spools it no longer has "
                "(deleted before a used spool had to be archived)",
                orphans,
            )
        if "spool" in bounds:
            logger.info("Highest spool number the source remembers: %d", bounds["spool"])
    if "printers" in names:
        printers = printer_id_bound.sqlite_bound(src, printer_id_bound.sqlite_applied_versions(src))
        if printers is not None:
            bounds["printers"] = max(printers, bounds.get("printers", printers))
        if "printers" in bounds:
            logger.info("Highest printer number the source remembers: %d", bounds["printers"])
    if "groups" in names:
        groups = group_id_bound.sqlite_bound(src, group_id_bound.sqlite_applied_versions(src))
        if groups is not None:
            bounds["groups"] = max(groups, bounds.get("groups", groups))
        if "groups" in bounds:
            logger.info("Highest group number the source remembers: %d", bounds["groups"])
    return bounds


async def _add_foreign_key(
    engine, tbl, label, ddl, parent, ccols, pcols, set_null, repaired, *, connection=None
) -> str | None:
    """Run one ``ALTER TABLE … ADD … FOREIGN KEY``, repairing the rows that forbid it.

    A failure here is NOT cosmetic: it means the rows contain references the
    constraint forbids. SQLite does not enforce foreign keys unless
    ``PRAGMA foreign_keys=ON`` is set per connection (this codebase never
    does), so a long-lived database accumulates these silently — a plan item
    for a deleted project, say, which no screen can reach anyway. The repair
    is what the constraint would have done had it been enforced: an
    ``ON DELETE SET NULL`` reference is nulled, any other orphan row is
    deleted (NULL references are legal and left alone). Say how many and
    from where, then retry once. Refusing to migrate over unreachable junk
    would be worse; dropping it without a word would be worse still.

    Returns the error text if the constraint still cannot be added.
    """
    for attempt in (1, 2):
        try:
            async with _fk_transaction(engine, connection) as conn:
                await conn.execute(text(ddl))
            return None
        except Exception as e:  # noqa: BLE001
            if attempt == 2:
                logger.error("Could not add FK %s on %s: %s", label, tbl, e)
                return f"{tbl}.{label}: {e}"
            # Column names are raw catalog/model identifiers. Table references
            # arrive already formatted (regclass from import, quoted by model
            # reconciliation), so do not quote those a second time.
            on = " AND ".join(f"p.{_quote(pc)} = c.{_quote(cc)}" for cc, pc in zip(ccols, pcols, strict=True))
            notnull = " AND ".join(f"c.{_quote(cc)} IS NOT NULL" for cc in ccols)
            orphans = f"WHERE {notnull} AND NOT EXISTS (SELECT 1 FROM {parent} p WHERE {on})"
            if set_null:
                assigns = ", ".join(f"{_quote(cc)} = NULL" for cc in ccols)
                repair = f"UPDATE {tbl} c SET {assigns} {orphans}"  # noqa: S608
            else:
                repair = f"DELETE FROM {tbl} c {orphans}"  # noqa: S608
            async with _fk_transaction(engine, connection) as conn:
                res = await conn.execute(text(repair))
            if res.rowcount:
                verb = "Nulled" if set_null else "Purged"
                repaired.append(f"{tbl}: {res.rowcount} row(s) referencing missing {parent} ({verb.lower()})")
                logger.warning("%s %d orphaned row(s) in %s (dangling %s reference)", verb, res.rowcount, tbl, parent)
    return None


def _fk_rule(value) -> str:
    """``ondelete``/``onupdate`` normalised: PostgreSQL reports the default as NO ACTION, the models say None."""
    return (value or "NO ACTION").upper()


def _model_fk_rules(models_metadata) -> dict[tuple[str, tuple[str, ...]], tuple[str, str]]:
    """(table, constrained columns) -> (ON DELETE, ON UPDATE) as the models declare them."""
    rules = {}
    for table in models_metadata.tables.values():
        for fk in table.foreign_key_constraints:
            rules[(table.name, tuple(c.name for c in fk.columns))] = (_fk_rule(fk.ondelete), _fk_rule(fk.onupdate))
    return rules


async def _apply_ddl(engine, what: str, items: list[tuple[str, str]]) -> None:
    """Run each ``(label, statement)`` in its own transaction; one summary line, one error line per failure.

    Never raises: by the time this runs the import is done and the file
    renamed, so a raise would stop every later boot with nothing left to
    retry. Each thing that could not be added is named, and the database
    goes on without it — exactly as its SQLite did.
    """
    done, failed = [], []
    for label, sql in items:
        try:
            async with engine.begin() as conn:
                await conn.execute(text(sql))
            done.append(label)
        except Exception as e:  # noqa: BLE001
            failed.append(f"{label}: {e}")
    if done:
        logger.info("Conformed to the models — %s (%d): %s", what, len(done), "; ".join(done))
    for f in failed:
        logger.error("Could not conform to the models — %s: %s", what, f)


async def _reconcile_columns(engine, models_metadata) -> None:
    """Add every model column the database lacks, then match NOT NULL to the model.

    A SQLite ``add_column`` cannot say NOT NULL without a default, and a
    table a migration created by hand rarely repeats every NOT NULL the
    model has — so an upgraded file is looser than a fresh one. Tightening
    fails on a column that holds NULLs today, and that is reported and
    left; loosening (the model went nullable, the file did not follow — the
    ``password_hash`` of m002) always succeeds. Primary keys are never touched.
    """
    from sqlalchemy import inspect as sqla_inspect

    from backend.app.migrations._pg_schema_228_contract import REPAIRS

    retained_nulls = {
        row["object"] for row in REPAIRS if row["action"] == "repair_or_named_null_residual" and not row["fill_allowed"]
    }
    ddl = engine.dialect.ddl_compiler(engine.dialect, None)

    def _plan(sync_conn):
        inspector = sqla_inspect(sync_conn)
        existing = set(inspector.get_table_names())
        adds, nulls = [], []
        for table in models_metadata.tables.values():
            if table.name not in existing:
                continue
            present = {c["name"]: c for c in inspector.get_columns(table.name)}
            for col in table.columns:
                if col.info.get("migration_shim"):
                    # Declared for the ORM's sake mid-chain only (notification.py);
                    # a migration drops it, and a fresh install ends without it.
                    continue
                if col.name not in present:
                    adds.append(
                        (
                            f"{table.name}.{col.name}",
                            f"ALTER TABLE {table.name} ADD COLUMN {ddl.get_column_specification(col)}",
                        )
                    )
                elif not col.primary_key and bool(present[col.name]["nullable"]) != bool(col.nullable):
                    if not col.nullable and f"{table.name}.{col.name}" in retained_nulls:
                        quote = sync_conn.dialect.identifier_preparer.quote
                        count = sync_conn.scalar(
                            text(f"SELECT count(*) FROM {quote(table.name)} WHERE {quote(col.name)} IS NULL")
                        )
                        if count:
                            # B already reported this exact residual. Repeating
                            # a known failing ALTER only adds a server ERROR;
                            # it cannot supply the missing historical value.
                            logger.debug("Import retained B NULL residual %s.%s: %d", table.name, col.name, count)
                            continue
                    verb = "DROP" if col.nullable else "SET"
                    nulls.append(
                        (
                            f"{table.name}.{col.name} {verb} NOT NULL",
                            f"ALTER TABLE {table.name} ALTER COLUMN {col.name} {verb} NOT NULL",
                        )
                    )
        return adds, nulls

    async with engine.connect() as conn:
        adds, nulls = await conn.run_sync(_plan)
    await _apply_ddl(engine, "columns the models declare and the file did not carry", adds)
    await _apply_ddl(engine, "NOT NULL as the models declare it", nulls)


async def _reconcile_unique_constraints(engine, models_metadata) -> None:
    """Add every model UNIQUE the database does not enforce, by column set (a unique index counts)."""
    from sqlalchemy import UniqueConstraint, inspect as sqla_inspect
    from sqlalchemy.schema import AddConstraint

    def _plan(sync_conn):
        inspector = sqla_inspect(sync_conn)
        existing = set(inspector.get_table_names())
        items = []
        for table in models_metadata.tables.values():
            if table.name not in existing:
                continue
            present = {c["name"] for c in inspector.get_columns(table.name)}
            have = {tuple(u["column_names"]) for u in inspector.get_unique_constraints(table.name)}
            have |= {tuple(i["column_names"]) for i in inspector.get_indexes(table.name) if i.get("unique")}
            for con in table.constraints:
                if not isinstance(con, UniqueConstraint):
                    continue
                cols = tuple(c.name for c in con.columns)
                if cols not in have and set(cols) <= present:
                    items.append(
                        (f"{table.name}({', '.join(cols)})", str(AddConstraint(con).compile(dialect=engine.dialect)))
                    )
        return items

    async with engine.connect() as conn:
        items = await conn.run_sync(_plan)
    await _apply_ddl(engine, "UNIQUE constraints", items)


async def _reconcile_foreign_keys(engine, models_metadata) -> None:
    """Every model foreign key, with the model's ON DELETE / ON UPDATE rule.

    Matched by (table, constrained columns). One the database lacks is added
    (m144 ``smart_sensors.printer_id``, m166 ``products.origin_file_id`` —
    bare ``add_column("… INTEGER")``, because SQLite cannot put a constraint
    on an existing table without rebuilding it). One that exists with a
    different target or rule — SQLite never enforced the rule, so migrations
    rarely bothered to write it — is dropped and re-added the model's way.
    Rows that forbid a key are repaired by that same rule (``_add_foreign_key``).
    The name is PostgreSQL's own (``<table>_<col>_fkey``, what a fresh
    ``create_all`` gets).
    """
    from sqlalchemy import inspect as sqla_inspect
    from sqlalchemy.schema import AddConstraint

    def _plan(sync_conn):
        inspector = sqla_inspect(sync_conn)
        existing = set(inspector.get_table_names())
        items = []
        for table in models_metadata.tables.values():
            if table.name not in existing:
                continue
            present = {c["name"] for c in inspector.get_columns(table.name)}
            have = {tuple(fk["constrained_columns"]): fk for fk in inspector.get_foreign_keys(table.name)}
            for fk in table.foreign_key_constraints:
                cols = tuple(c.name for c in fk.columns)
                parent = fk.referred_table.name
                pcols = [e.column.name for e in fk.elements]
                if not set(cols) <= present or parent not in existing:
                    continue
                current = have.get(cols)
                drop = None
                if current is not None:
                    same = (
                        current["referred_table"] == parent
                        and list(current["referred_columns"]) == pcols
                        and _fk_rule(current.get("options", {}).get("ondelete")) == _fk_rule(fk.ondelete)
                        and _fk_rule(current.get("options", {}).get("onupdate")) == _fk_rule(fk.onupdate)
                    )
                    if same:
                        continue
                    drop = current["name"]
                items.append((table.name, list(cols), parent, pcols, fk, drop))
        return items

    async with engine.connect() as conn:
        items = await conn.run_sync(_plan)

    done, failed, repaired = [], [], []
    for tbl, cols, parent, pcols, fk, drop in items:
        label = f"{tbl}({', '.join(cols)}) -> {parent}" + (f" [was {drop}]" if drop else "")
        if drop:
            try:
                async with engine.begin() as conn:
                    await conn.execute(text(f"ALTER TABLE {_quote(tbl)} DROP CONSTRAINT {_quote(drop)}"))
            except Exception as e:  # noqa: BLE001
                failed.append(f"{label}: {e}")
                continue
        ddl = str(AddConstraint(fk).compile(dialect=engine.dialect))
        err = await _add_foreign_key(
            engine, _quote(tbl), label, ddl, _quote(parent), cols, pcols, _fk_rule(fk.ondelete) == "SET NULL", repaired
        )
        (failed if err else done).append(err or label)
    if done:
        logger.info("Conformed to the models — foreign keys (%d): %s", len(done), "; ".join(done))
    if repaired:
        logger.warning("Rows the imported file was carrying against those keys: %s", "; ".join(repaired))
    for f in failed:
        logger.error("Could not conform to the models — foreign key %s", f)


async def _reconcile_check_constraints(engine, models_metadata) -> None:
    """Add every named CHECK the models declare and the database does not have.

    A SQLite upgrade cannot add a CHECK to an existing table without
    rebuilding it, so a migration that declared one for fresh installs only
    (``ck_oidc_icon_triplet_co_null``) leaves the upgraded file without it.
    Matched by name; an unnamed model CHECK is not matched and not added.
    Rows that violate one are reported, not repaired — there is no right
    repair to guess.
    """
    from sqlalchemy import CheckConstraint, inspect as sqla_inspect
    from sqlalchemy.schema import AddConstraint

    def _plan(sync_conn):
        inspector = sqla_inspect(sync_conn)
        existing = set(inspector.get_table_names())
        items = []
        for table in models_metadata.tables.values():
            if table.name not in existing:
                continue
            have = {c["name"] for c in inspector.get_check_constraints(table.name)}
            for con in table.constraints:
                if isinstance(con, CheckConstraint) and con.name and con.name not in have:
                    items.append((f"{table.name}.{con.name}", str(AddConstraint(con).compile(dialect=engine.dialect))))
        return items

    async with engine.connect() as conn:
        items = await conn.run_sync(_plan)
    await _apply_ddl(engine, "CHECK constraints", items)


# Set by a successful ``import_sqlite_to_postgres``, consumed by
# ``conform_imported_schema`` once the migration chain has run after it.
_conform_pending = False


async def conform_imported_schema(engine, models_metadata, *, debt=None) -> None:
    """After an import and the chain that followed it: what a fresh install has, the moved one gets.

    A file that upgraded through the migrations is the models MINUS
    whatever a migration never did on SQLite, and PostgreSQL-only work a
    migration did do — but on SQLite, where it counted as applied:

    * a foreign key added as a bare ``add_column("… INTEGER")``, or written
      without the ``ON DELETE`` rule SQLite would not have enforced anyway;
    * a NOT NULL, UNIQUE or named CHECK that ``add_column`` / a hand-written
      ``CREATE TABLE`` left out;
    * a column that exists for PostgreSQL only — ``print_archives.search_vector``,
      with its GIN index, trigger function and trigger, which m001 creates
      on PostgreSQL and which archive search on PostgreSQL queries directly;
    * an expression index reflection could not carry.

    Measured against a fresh ``create_all`` + chain on the same PostgreSQL
    (2026-09-09): after this pass the two schemas differ in nothing that
    changes behaviour. Every replacement now owns durable repair debt; a
    later process resumes the entire import-only plan before readiness, even
    when all migration markers arrived with the source. The legacy flag arm
    below remains for direct compatibility callers, not as completion proof.
    Ordinary native boots only retry their recorded residual objects.
    """
    global _conform_pending
    from backend.app.core.schema_repair import claim, run_claimed

    if debt is None:
        debt = await claim(engine, models_metadata)
    if debt is not None:
        await run_claimed(engine, models_metadata, debt)
        _conform_pending = False
        return
    if not _conform_pending:
        return
    _conform_pending = False

    # The source can already carry m240 from SQLite (where it is a no-op),
    # or from a portable PG backup whose DDL lacks migration-only objects.
    # Always replay the frozen PG repair on import, not just its FTS half.
    from backend.app.migrations.m240_postgres_historical_schema import replay

    async with engine.begin() as conn:
        await replay(conn)
    logger.info("Conformed import — frozen PostgreSQL historical repair")

    await _reconcile_columns(engine, models_metadata)
    await _reconcile_unique_constraints(engine, models_metadata)
    await _reconcile_foreign_keys(engine, models_metadata)
    async with engine.begin() as conn:
        await _restore_model_indexes(conn, models_metadata)
    await _reconcile_check_constraints(engine, models_metadata)


def _request_conform() -> None:
    global _conform_pending
    _conform_pending = True


@asynccontextmanager
async def prepared_import_source(path, metadata, *, postgres=True):
    """All validators and the importer share one owned snapshot, never a cache."""
    from backend.app.core.sqlite_import_source import (
        PreparedSqliteSource,
        SqliteSourceReadError,
        prepare_postgres_source,
    )

    own = not isinstance(path, PreparedSqliteSource)
    try:
        source = PreparedSqliteSource(path) if own else path
    except OSError as exc:
        raise SqliteSourceReadError() from exc
    try:
        if own:
            # Reserve ownership before yielding to the worker: cancellation
            # during copy still has a reachable object to clean up.
            if postgres:
                await _file_work(prepare_postgres_source, source, metadata)
            else:
                await _file_work(source.copy)
        yield source
    finally:
        if own:
            await _file_work(source.close)


async def import_sqlite_to_postgres(engine, metadata, sqlite_path: Path, *, acceptance=None) -> int:
    async with prepared_import_source(sqlite_path, metadata) as prepared:
        return await _import_prepared_to_postgres(engine, metadata, prepared, acceptance=acceptance)


async def _import_prepared_to_postgres(engine, metadata, prepared, *, acceptance=None) -> int:
    """Import a SQLite file into PostgreSQL at the FILE's migration level.

    Used for the first-start move and for restoring a SQLite backup. The
    schema is reflected from the file (``_reflect_sqlite_schema``), the rows
    are copied verbatim, ``_migrations`` comes along, and the caller's
    ``init_db`` then applies only what the file had not yet seen. ``metadata``
    is the models' metadata, consulted for column TYPES only — never for which
    tables or columns exist; that is the file's business.

    Drops and recreates tables without FKs, imports data, then restores FKs
    in ONE transaction: a failed import leaves the previous PostgreSQL intact.

    Returns number of tables imported.
    """
    with closing(_sqlite_connection(prepared.path)) as src:
        src.row_factory = sqlite3.Row
        # The schema to build is the file's own. ``_migrations`` is deliberately
        # IN: it is what lets the chain resume at the right place instead of
        # replaying from m001 against data that has already been through it.
        reflected = prepared.metadata
        # Any order will do — every foreign key is stripped before the load and
        # put back after (Phase 1 / Phase 3). ``sorted_tables`` is deliberately
        # not asked: the schema holds a FK cycle it cannot sort, it warns that
        # this "may raise an error in a future release", and an order it made up
        # once put library_files ahead of library_folders (upstream 58ea7a36).
        table_names = sorted(reflected.tables)
        # C047: the numbers' high-water marks, read from the file itself before
        # anything is loaded — the FK restore below (or the conformer after the
        # chain) may purge rows whose numbers must still never be handed out.
        id_bounds = _source_id_bounds(src, table_names)

        # Phase 1: Drop and recreate the schema, then strip foreign keys IN THE
        # DATABASE before loading data.
        #
        # This used to remove the constraint objects from ``metadata`` and rely on
        # ``create_all`` emitting FK-free DDL. That silently fails for the cyclic
        # group (auto_queue_items ↔ library_files ↔ library_folders ↔ print_archives
        # ↔ print_queue): SQLAlchemy cannot inline a cycle, so it emits those FKs as
        # separate ALTER TABLE statements built from the column-level ``ForeignKey``
        # objects, which the metadata surgery never touched. Measured on a real
        # PostgreSQL: 99 constraints before, 20 still standing after the strip — and
        # the first insert into library_files then died on a folder_id violation,
        # aborting the whole migration.
        #
        # Dropping them from the catalogue instead is immune to how SQLAlchemy
        # chooses to emit DDL, and lets the rows land in any order.
        async with engine.begin() as conn:
            # On PostgreSQL, plain metadata.drop_all only enumerates ORM-defined tables
            # and emits non-CASCADE DROP TABLE. Orphan tables left over from removed
            # features (e.g. legacy spoolman_* whose FKs still reference printers) then
            # block the drop with DependentObjectsStillExistError, aborting the whole
            # restore. Drop every public-schema table with CASCADE first so the orphans
            # and their constraints come down alongside the ORM ones; restricted to
            # schemaname='public' so a shared Postgres instance with non-BamDude data
            # in other schemas isn't affected. SQLite is unaffected (no orphan-FK risk).
            from backend.app.core.db_dialect import is_postgres

            if is_postgres():
                # Cap how long DROP TABLE will wait for AccessExclusiveLock so any
                # residual concurrent writer (a per-printer MQTT client writing
                # reactively, a background loop that woke on its cadence) surfaces a
                # fast `lock_timeout` error instead of blocking the restore for the
                # default cadence or producing an AB/BA deadlock. SET LOCAL scopes
                # to this transaction only; outside this restore path the global
                # default (no timeout) applies. Pairs with the background-service
                # pause in routes/settings.py::restore_backup (#1... PG deadlock).
                await conn.execute(text("SET LOCAL lock_timeout = '10s'"))
                await conn.execute(
                    text(
                        "DO $$ DECLARE r RECORD; "
                        "BEGIN FOR r IN (SELECT tablename FROM pg_tables WHERE schemaname = 'public') LOOP "
                        "EXECUTE 'DROP TABLE IF EXISTS public.' || quote_ident(r.tablename) || ' CASCADE'; "
                        "END LOOP; END $$;"
                    )
                )
            else:
                await conn.run_sync(metadata.drop_all)
                await conn.run_sync(reflected.drop_all)
            # The file's schema, at the file's level — see _reflect_sqlite_schema.
            await conn.run_sync(reflected.create_all)

            # Now strip the foreign keys from the catalogue itself, remembering each
            # definition verbatim so Phase 3 can put it back exactly as PostgreSQL
            # rendered it. ``pg_get_constraintdef`` gives us the full
            # ``FOREIGN KEY (...) REFERENCES ... ON DELETE ...`` clause. This is the
            # one place FKs are handled — see the note at the end of
            # ``_reflect_sqlite_schema`` for why it cannot be done on the metadata.
            saved_db_fks = []
            if is_postgres():
                rows = (
                    await conn.execute(
                        text(
                            "SELECT c.conrelid::regclass::text AS child, c.conname, "
                            "       pg_get_constraintdef(c.oid) AS cdef, "
                            "       c.confrelid::regclass::text AS parent, "
                            "       (SELECT array_agg(a.attname ORDER BY u.ord) "
                            "          FROM unnest(c.conkey) WITH ORDINALITY u(attnum, ord) "
                            "          JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = u.attnum) AS ccols, "
                            "       (SELECT array_agg(a.attname ORDER BY u.ord) "
                            "          FROM unnest(c.confkey) WITH ORDINALITY u(attnum, ord) "
                            "          JOIN pg_attribute a ON a.attrelid = c.confrelid AND a.attnum = u.attnum) AS pcols "
                            "FROM pg_constraint c "
                            "WHERE c.contype = 'f' AND c.connamespace = 'public'::regnamespace"
                        )
                    )
                ).all()
                saved_db_fks = [(r[0], r[1], r[2], r[3], list(r[4]), list(r[5])) for r in rows]
                for tbl, conname, *_ in saved_db_fks:
                    await conn.execute(text(f"ALTER TABLE {tbl} DROP CONSTRAINT {_quote(conname)}"))
                logger.info("Dropped %d foreign keys for the duration of the import", len(saved_db_fks))

            # Phase 2: Import data
            imported = 0
            for table_name in table_names:
                cursor = src.execute(f"SELECT * FROM {_quote(table_name)}")  # noqa: S608
                rows = cursor.fetchmany(500)
                if not rows:
                    continue

                # Every source column exists in PostgreSQL now — the target IS the
                # file's schema. The intersection stays as a belt-and-braces check.
                src_columns = rows[0].keys()
                pg_table = reflected.tables.get(table_name)
                if pg_table is None:
                    continue
                pg_columns = {c.name for c in pg_table.columns}
                columns = [c for c in src_columns if c in pg_columns]
                if not columns:
                    continue

                col_list = ", ".join(_quote(c) for c in columns)
                # Bind names are SQL syntax too: never derive them from an
                # imported column's spelling (spaces, quotes, colons, etc.).
                bind_names = {c: f"v{i}" for i, c in enumerate(columns)}
                param_list = ", ".join(f":{bind_names[c]}" for c in columns)
                insert_sql = text(
                    f"INSERT INTO {_quote(table_name)} ({col_list}) VALUES ({param_list})"  # noqa: S608
                )

                # Identify type conversions needed
                bool_columns = set()
                datetime_columns = set()
                not_null_defaults: dict[str, object] = {}

                for col in pg_table.columns:
                    if col.name not in columns:
                        continue
                    col_type = str(col.type).upper()
                    if col_type == "BOOLEAN":
                        bool_columns.add(col.name)
                    elif "TIMESTAMP" in col_type or col_type == "DATETIME":
                        datetime_columns.add(col.name)
                    if not col.nullable and col.default is not None:
                        default = col.default.arg
                        if callable(default):
                            default = default(None)
                        not_null_defaults[col.name] = default
                    elif not col.nullable and col.server_default is not None:
                        if col.name in datetime_columns:
                            not_null_defaults[col.name] = "__now__"

                now = datetime.now(timezone.utc).replace(tzinfo=None)

                def _convert_row(
                    row,
                    cols=columns,
                    bools=bool_columns,
                    dts=datetime_columns,
                    nn=not_null_defaults,
                    _n=now,
                    binds=bind_names,
                ):
                    result = {}
                    for c in cols:
                        val = row[c]
                        if val is None and c in nn:
                            val = _n if nn[c] == "__now__" else nn[c]
                        if val is not None:
                            if c in bools:
                                val = bool(val)
                            elif c in dts and isinstance(val, str):
                                try:
                                    val = datetime.fromisoformat(val)  # noqa: DTZ011
                                except ValueError:
                                    pass
                        result[binds[c]] = val
                    return result

                count = 0
                while rows:
                    batch = [_convert_row(row) for row in rows]
                    await conn.execute(insert_sql, batch)
                    count += len(batch)
                    rows = cursor.fetchmany(500)
                imported += 1
                logger.info("Imported %d rows into %s", count, table_name)

            # New tables have new sequences: raise only the ones that actually
            # exist, and fail the transaction if one cannot be raised. The bound is
            # the loaded MAX(id), the file's own counter (a table that has emptied
            # keeps it) and, for spool and printers, every number the file still
            # remembers (C047, P-ID).
            if is_postgres():
                from backend.app.core import pg_sequences

                for table_name in table_names:
                    if "id" not in reflected.tables[table_name].c:
                        continue
                    if await pg_sequences.sequence_state(conn, table_name) is None:
                        continue
                    max_id = (await conn.execute(text(f"SELECT MAX(id) FROM {_quote(table_name)}"))).scalar()  # noqa: S608
                    found = [v for v in (max_id, id_bounds.get(table_name)) if isinstance(v, int)]
                    await pg_sequences.raise_to(
                        conn, table_name, max(found) if found else None, plain=False, required=True
                    )

            # Phase 3: Put the foreign keys back, exactly as they were. One that the
            # rows forbid is repaired the way the key itself would have — see
            # _add_foreign_key — and one that still fails stops the import: a database
            # silently missing constraints is a worse outcome than a migration that
            # stops and says why.
            if is_postgres():
                failed, repaired = [], []
                # Catalog table references use regclass's SQL spelling, whereas
                # model names are raw identifiers (e.g. "child table").
                model_rules = {
                    (engine.dialect.identifier_preparer.quote(tbl), cols): rules
                    for (tbl, cols), rules in _model_fk_rules(metadata).items()
                }
                for tbl, conname, cdef, parent, ccols, pcols in saved_db_fks:
                    ddl = f"ALTER TABLE {tbl} ADD CONSTRAINT {_quote(conname)} {cdef}"
                    # The repair follows the MODEL's ON DELETE rule for this key where
                    # the model still has it — the file's own spelling rarely carries
                    # one (SQLite never enforced it), and conform_imported_schema is
                    # about to rewrite the key the model's way regardless.
                    file_rule = "SET NULL" if "ON DELETE SET NULL" in cdef.upper() else ""
                    rule = model_rules.get((tbl, tuple(ccols)), (file_rule, ""))[0]
                    err = await _add_foreign_key(
                        engine, tbl, conname, ddl, parent, ccols, pcols, rule == "SET NULL", repaired, connection=conn
                    )
                    if err:
                        failed.append(err)
                if failed:
                    raise RuntimeError(
                        f"{len(failed)} foreign key(s) could not be restored after import: {'; '.join(failed[:5])}"
                    )
                logger.info("Restored %d foreign keys", len(saved_db_fks))
                if repaired:
                    logger.warning(
                        "Import repaired orphaned rows the source database was carrying: %s", "; ".join(repaired)
                    )

            # Recheck the original DB/WAL immediately before committing the
            # replacement. A late external writer must not be consumed silently.
            await _file_work(prepared.assert_unchanged)

            # Owned by the SAME transaction as imported rows. A source marker
            # or current migration level cannot certify the target's repair.
            from backend.app.core.schema_repair_state import write_pending

            await write_pending(conn, metadata, acceptance=acceptance)

        # What the models declare beyond the file — indexes reflection could not
        # carry, foreign keys no migration ever created — is added AFTER the
        # pending migrations, when the tables they belong to exist. See
        # conform_imported_schema.
        _request_conform()

        logger.info("Cross-database import complete: %d tables imported", imported)
        if "spool" in id_bounds:
            logger.info("Spool numbers up to %d stay reserved in the imported database", id_bounds["spool"])
        if "printers" in id_bounds:
            logger.info("Printer numbers up to %d stay reserved in the imported database", id_bounds["printers"])
        if "groups" in id_bounds:
            logger.info("Group numbers up to %d stay reserved in the imported database", id_bounds["groups"])
        return imported


async def _local_sqlite_candidate(data_dir) -> Path | None:
    """The local SQLite file this install may copy into an empty PostgreSQL.

    ``bamdude.db`` when it is there. A *legacy-named* file counts only when it is
    BamDude's own database, recognised by its ``telegram_chats`` table on a
    private copy. An eligible candidate must still pass the import-level floor;
    this identity probe alone does not authorize consuming an old file.

    The probe is the whole point. This path consumes what it accepts — the file
    is renamed to ``.db.migrated`` and its WAL unlinked — so without the gate a
    genuine upstream Bambuddy database dropped into the data directory would be
    imported table-by-table on the strength of nothing more than sharing some
    table names, and consumed in the process. That is precisely the one-time
    import removed in 0.5.6, and it ran here *before* m000 was ever reached.

    Imported inside the function: ``migrations`` reaches into this module during
    startup, so importing it at module scope would close the cycle.
    """
    from backend.app.core.sqlite_import_source import is_legacy_bamdude_source
    from backend.app.migrations import FOREIGN_BAMBUDDY_NOTICE, _find_legacy_database

    primary = Path(data_dir) / "bamdude.db"
    if primary.exists():
        return primary

    alt = _find_legacy_database(data_dir)
    if alt is None:
        return None
    if await _file_work(is_legacy_bamdude_source, alt):
        return alt

    logger.warning(FOREIGN_BAMBUDDY_NOTICE, alt)
    return None


class SqliteImportError(RuntimeError):
    """The one-time SQLite → PostgreSQL import failed; startup must not continue."""


async def _target_has_repair_history(conn):
    """Eligibility only, NEVER proof that its pending schema is repaired.

    A committed import with zero printers is still used storage. A crash before
    consuming its local SQLite file must not re-import/reset its repair budget.
    """
    from backend.app.core.schema_repair_state import DEBT, RESIDUALS, has_settings

    if not await has_settings(conn):
        return False
    return bool(
        await conn.scalar(
            text('SELECT count(*) FROM settings WHERE "key" IN (:debt,:residuals)'),
            {"debt": DEBT, "residuals": RESIDUALS},
        )
    )


async def preflight_sqlite_to_pg(engine):
    """Before create_all: refuse an unsupported *eligible* local import source.

    A stray old SQLite file must not prevent a populated PG farm from booting.
    Inspect table presence instead of deliberately aborting a PG transaction.
    """
    from sqlalchemy import inspect

    from backend.app.core.config import settings
    from backend.app.core.database import Base
    from backend.app.core.db_dialect import is_postgres

    if not is_postgres():
        return
    async with engine.connect() as conn:
        if await _target_has_repair_history(conn):
            return
        if await conn.run_sync(lambda sync: inspect(sync).has_table("printers")):
            if await conn.scalar(text("SELECT EXISTS (SELECT 1 FROM printers)")):
                return
    return await _prepare_local_import(settings.data_dir, Base.metadata)


async def _prepare_local_import(data_dir, metadata):
    from backend.app.core.sqlite_import_source import PreparedSqliteSource, is_legacy_bamdude_source
    from backend.app.migrations import FOREIGN_BAMBUDDY_NOTICE, _find_legacy_database

    source = None
    try:
        primary = Path(data_dir) / "bamdude.db"
        path = primary if primary.exists() else _find_legacy_database(data_dir)
        if path is None:
            return None
        source = PreparedSqliteSource(path)
        await _file_work(source.copy)
        if path != primary and not await _file_work(is_legacy_bamdude_source, source):
            logger.warning(FOREIGN_BAMBUDDY_NOTICE, path)
            await _file_work(source.close)
            return None
        await _file_work(source.validate, metadata)
        from backend.app.core.schema_restore_consent import calibration_groups

        if await _file_work(calibration_groups, source.path):
            raise ValueError(
                "Active calibration duplicates require explicit restore confirmation. "
                "Create a consistent ZIP from a COPY of the SQLite database, start a clean installation, "
                "then restore the ZIP and review its warning. The original database was not changed."
            )
        return source
    except BaseException as exc:
        if source is not None:
            await _file_work(source.close)
        if isinstance(exc, OSError):
            from backend.app.core.sqlite_import_source import SOURCE_READ_MESSAGE

            raise SqliteImportError(SOURCE_READ_MESSAGE) from exc
        if isinstance(exc, ValueError):
            raise SqliteImportError(str(exc)) from exc
        raise


async def auto_migrate_sqlite_to_pg(engine, metadata, *, prepared=None) -> bool:
    """Auto-migrate local SQLite database to PostgreSQL on first PG start.

    Called during startup when:
    - DATABASE_URL points to PostgreSQL
    - PostgreSQL is empty (no data)
    - Local bamdude.db exists

    Returns True if migration was performed.
    """
    from backend.app.core.config import settings
    from backend.app.core.db_dialect import is_postgres

    if not is_postgres():
        return False

    # Check if PG already has data
    try:
        async with engine.begin() as conn:
            if await _target_has_repair_history(conn):
                return False
            result = await conn.execute(text("SELECT COUNT(*) FROM printers"))
            if (result.scalar() or 0) > 0:
                return False  # PG already populated
    except Exception:
        return False  # Table doesn't exist yet or other error

    if prepared is False:
        return False
    if prepared is not None:
        return await _consume_prepared_sqlite(engine, metadata, prepared)

    # Standalone callers own a new single snapshot; normal startup supplies
    # the already validated pre-create_all snapshot explicitly.
    source = await _prepare_local_import(settings.data_dir, metadata)
    if source is None:
        return False  # No local SQLite to migrate
    try:
        return await _consume_prepared_sqlite(engine, metadata, source)
    finally:
        await _file_work(source.close)


async def _consume_prepared_sqlite(engine, metadata, source):
    sqlite_path = source.original

    logger.info("Found local SQLite database: %s - migrating to PostgreSQL...", sqlite_path)

    imported = None
    try:
        imported = await import_sqlite_to_postgres(engine, metadata, source)
        await _file_work(source.assert_unchanged)

        # Rename SQLite to .migrated to prevent re-import
        migrated_path = sqlite_path.with_suffix(".db.migrated")
        if migrated_path.exists():
            migrated_path.unlink()
        sqlite_path.rename(migrated_path)
        # Clean up WAL/SHM
        for suffix in ("-wal", "-shm"):
            wal = sqlite_path.parent / (sqlite_path.name + suffix)
            if wal.exists():
                wal.unlink()

        logger.info(
            "SQLite → PostgreSQL migration complete (%d tables). Original renamed to %s", imported, migrated_path.name
        )
        return True

    except Exception as e:
        # The import is one transaction: PostgreSQL is empty again and the
        # SQLite file untouched. Stopping here is the only safe answer — if
        # startup went on, the pending migrations would seed a *fresh* install
        # into the empty PostgreSQL (default groups, catalogues, "setup
        # required"), and the next start would try the import again on top of
        # those seeds. Seen 2026-09-07 with a real database.
        logger.error("SQLite → PostgreSQL migration failed: %s", e)
        if imported is not None:
            raise SqliteImportError(
                "The PostgreSQL import committed, but consuming the original SQLite source could not be "
                "confirmed. Startup is stopped; preserve the source and inspect the import before retrying."
            ) from e
        raise SqliteImportError(
            f"Importing {sqlite_path.name} into PostgreSQL failed: {e}. PostgreSQL was left empty and "
            f"{sqlite_path.name} is untouched. Fix the cause and start BamDude again."
        ) from e
