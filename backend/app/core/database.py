import asyncio
import logging
from contextlib import AsyncExitStack, asynccontextmanager

from sqlalchemy import Table, event, update
from sqlalchemy.dialects.postgresql.base import PGDialect
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Session
from starlette.requests import HTTPConnection

from backend.app.core import (  # noqa: F401 — lock_ledger installs its session listeners
    case_folding,
    lock_ledger,
    query_timing,
)
from backend.app.core.config import settings
from backend.app.core.db_dialect import is_sqlite

logger = logging.getLogger(__name__)


def configure_sqlite_connection(dbapi_conn, connection_record):
    """Every new SQLite connection: pragmas for concurrency, Unicode case folding.

    The pragmas are per connection by SQLite's design. The ``lower``/``upper``
    shadowing is per connection too (application-defined functions live on the
    connection object) — which is why the test engine attaches this same
    listener (``tests/conftest.py``): a test must see the ``lower`` production
    sees. Rationale in ``core/case_folding.py``.
    """
    cursor = dbapi_conn.cursor()
    cursor.execute("PRAGMA journal_mode = WAL")
    cursor.execute("PRAGMA busy_timeout = 15000")
    cursor.execute("PRAGMA synchronous = NORMAL")
    cursor.close()
    case_folding.register_sqlite_functions(dbapi_conn)


# spec WS-13 E1 BL5: PostgreSQL's answer to a NOWAIT lock somebody else holds.
LOCK_NOT_AVAILABLE = "55P03"


def sqlstate(exc: BaseException) -> str | None:
    """The SQLSTATE of a database error, or None.

    SQLAlchemy raises ``DBAPIError`` whose ``orig`` is its adapter around the
    driver's exception (for asyncpg, ``AsyncAdapt_asyncpg_dbapi.Error``) — the
    asyncpg type itself is not what the caller sees, so match the code, never the
    class (review WS-13 E1, round 4)."""
    orig = getattr(exc, "orig", None)
    code = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    return code if isinstance(code, str) else None


async def take_write_lock(db: AsyncSession, table: Table, row_id: int) -> None:
    """SQLite: begin the write transaction NOW, before a read-decide-write reads.

    ⚠️ SQLite's dialect emits no ``FOR UPDATE``, and pysqlite opens a transaction
    only at the first write — so a read taken before it runs outside any
    transaction and decides against a row another connection is about to
    change. Two reservations over one shelf both succeeded that way, and the
    second one's absolute column write overwrote the first (final review of
    WS-09, reproduced on a file-backed database). A no-op UPDATE of the row takes
    SQLite's single write lock here, so a concurrent writer waits at this line
    (``busy_timeout``) and then reads what the first one committed.

    Every column with an ``onupdate`` is set to itself so the no-op stays one.
    PostgreSQL: nothing — the caller's ``SELECT … FOR UPDATE`` is the lock.
    """
    if db.get_bind().dialect.name != "sqlite":
        return
    same = {column.name: column for column in table.c if column.primary_key or column.onupdate is not None}
    await db.execute(update(table).where(table.c.id == row_id).values(same))
    mark_writer_reserved(db)


_WRITER_RESERVED = "bamdude_writer_reserved_transaction"


def mark_writer_reserved(db: AsyncSession) -> None:
    """Record that THIS transaction holds SQLite's writer or a row lock taken to serialise.

    A no-op UPDATE (``take_write_lock``, the credential anchor, the account guard)
    leaves ``db.new`` / ``dirty`` / ``deleted`` empty, so nothing else tells a
    later caller that the session is no longer clean (C047 S30). The mark lives
    on the current transaction object and ends with it.
    """
    transaction = db.sync_session.get_transaction()
    if transaction is not None:
        db.sync_session.info[_WRITER_RESERVED] = transaction


def writer_reserved(db: AsyncSession) -> bool:
    """Whether the session's current transaction reserved a writer or a serialising row lock."""
    transaction = db.sync_session.get_transaction()
    return transaction is not None and db.sync_session.info.get(_WRITER_RESERVED) is transaction


def _strip_tz_from_params(conn, cursor, statement, parameters, context, executemany):
    """Strip timezone info from aware datetimes before they reach asyncpg.

    asyncpg rejects timezone-aware values for TIMESTAMP WITHOUT TIME ZONE columns.
    The codebase uses datetime.now(timezone.utc) in many places - this makes
    Postgres behave like SQLite which ignores timezone info entirely.

    Recursive: SQLAlchemy passes parameters in several shapes depending on the
    path - a dict for named binds, a tuple for positional, a list of dicts/tuples
    for executemany, and for insertmanyvalues sometimes a list of tuples inside
    an outer list. Strip datetimes at any depth (upstream #941 follow-up).
    """
    import datetime

    if parameters is None:
        return statement, parameters

    def _strip(val):
        if isinstance(val, datetime.datetime) and val.tzinfo is not None:
            return val.replace(tzinfo=None)
        if isinstance(val, dict):
            return {k: _strip(v) for k, v in val.items()}
        if isinstance(val, list):
            return [_strip(v) for v in val]
        if isinstance(val, tuple):
            return tuple(_strip(v) for v in val)
        return val

    return statement, _strip(parameters)


# Resolved connection-pool configuration, captured at engine creation so
# /system/db-pool can report it without re-deriving the dialect defaults.
_pool_config: dict = {}


def _resolve_pool_kwargs() -> dict:
    """Build the pool kwargs for ``create_async_engine`` (issue #2572).

    Dialect-aware defaults, each overridable via env (``DB_POOL_SIZE`` etc.):
      - PostgreSQL: pool_size 20 + max_overflow 60, ``pool_pre_ping`` (recover
        server-dropped connections instead of erroring the request),
        ``pool_recycle`` 1800s, and ``pool_use_lifo`` (keep a small hot set on a
        bursty farm). The default capacity of 80 leaves room on a stock
        100-connection server; other engines, workers and clients share that
        server budget, so explicit overrides still need operator sizing.
      - SQLite: pool_size 10 + max_overflow 90; no pre-ping /
        recycle / lifo — the connection is a local file, not a server socket.
    """
    if is_sqlite():
        pool_size = settings.db_pool_size if settings.db_pool_size is not None else 10
        max_overflow = settings.db_max_overflow if settings.db_max_overflow is not None else 90
        kwargs = {"pool_size": pool_size, "max_overflow": max_overflow}
    else:
        pool_size = settings.db_pool_size if settings.db_pool_size is not None else 20
        max_overflow = settings.db_max_overflow if settings.db_max_overflow is not None else 60
        kwargs = {
            "pool_size": pool_size,
            "max_overflow": max_overflow,
            "pool_pre_ping": settings.db_pool_pre_ping if settings.db_pool_pre_ping is not None else True,
            "pool_recycle": settings.db_pool_recycle if settings.db_pool_recycle is not None else 1800,
            "pool_use_lifo": settings.db_pool_use_lifo if settings.db_pool_use_lifo is not None else True,
        }
    if settings.db_pool_timeout is not None:
        kwargs["pool_timeout"] = settings.db_pool_timeout
    return kwargs


def _resolve_connect_args() -> dict:
    """Connect args that pin a PostgreSQL session to UTC (upstream #2855).

    ``DateTime`` columns here are naive and hold UTC, and the frontend reads an
    offsetless timestamp as UTC. Python-side writes honour that, but many columns
    are filled by the database — ``server_default=func.now()`` in the models,
    ``DEFAULT CURRENT_TIMESTAMP`` in migration DDL. On PostgreSQL ``now()`` is a
    ``timestamptz``, so storing it into ``timestamp without time zone`` casts it
    through the session ``TimeZone``: a server initialised with
    ``TZ=Europe/Istanbul`` stamped every defaulted row three hours ahead. Pinning
    the session makes that cast a no-op whatever the server's own setting. The
    bundled PostgreSQL is initialised on UTC already; an external one is the
    operator's, so every PostgreSQL session gets the pin.

    SQLite needs nothing — its ``CURRENT_TIMESTAMP`` is UTC by definition — and
    aiosqlite would reject an unknown connect arg.
    """
    if is_sqlite():
        return {}
    # asyncpg takes it in the startup packet; any other PostgreSQL driver goes
    # through libpq, which takes the same setting as a command-line option.
    if "+asyncpg" in settings.database_url:
        return {"server_settings": {"timezone": "UTC"}}
    return {"options": "-c timezone=UTC"}


def _create_engine():
    """Create the async engine with dialect-appropriate settings."""
    kwargs = _resolve_pool_kwargs()
    connect_args = _resolve_connect_args()
    if connect_args:
        kwargs["connect_args"] = connect_args

    global _pool_config
    _pool_config = {
        "pool_size": kwargs["pool_size"],
        "max_overflow": kwargs["max_overflow"],
        # SQLAlchemy's own defaults when we don't pass the kwarg.
        "pool_timeout": kwargs.get("pool_timeout", 30),
        "pool_recycle": kwargs.get("pool_recycle", -1),
        "pool_pre_ping": kwargs.get("pool_pre_ping", False),
        "pool_use_lifo": kwargs.get("pool_use_lifo", False),
    }

    eng = create_async_engine(
        settings.database_url,
        echo=settings.debug,
        **kwargs,
    )
    if is_sqlite():
        event.listen(eng.sync_engine, "connect", configure_sqlite_connection)
    else:
        event.listen(eng.sync_engine, "before_cursor_execute", _strip_tz_from_params, retval=True)
        # Fold ilike/lower/upper through a collation when this database cannot
        # fold Unicode case itself — which collation is decided by the probe in
        # init_db, and until it runs the compiler renders stock SQL. See
        # core/case_folding.py. The folding compiler is derived FROM the one the
        # driver's dialect carries, never assigned over it, so a psycopg URL
        # would keep PGCompiler_psycopg's own overrides; the isinstance guard is
        # what keeps a third dialect out (this branch is "not SQLite").
        if isinstance(eng.dialect, PGDialect):
            eng.dialect.statement_compiler = case_folding.compiler_for(eng.dialect)
    # ⚠️ Outside the branch above on purpose: _strip_tz_from_params is the
    # PostgreSQL half only, and hanging the timing beside it would instrument
    # half the installs. Inside _create_engine rather than at module level,
    # because reinitialize_database() rebuilds the engine after a restore.
    query_timing.install(eng)
    return eng


engine = _create_engine()

async_session = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


def get_pool_status() -> dict:
    """Snapshot the DB connection pool for diagnostics (issue #2572).

    Returns the resolved configuration plus live gauges (checked-out /
    checked-in / overflow). Reads the pool's own counters — it does NOT check
    out a connection, so it stays truthful even when the pool is exhausted.
    Gauges a given pool implementation doesn't expose come back as ``None``
    rather than raising.
    """
    pool = engine.sync_engine.pool
    gauges: dict = {}
    for key, method_name in (
        ("current_size", "size"),
        ("checked_out", "checkedout"),
        ("checked_in", "checkedin"),
        ("overflow", "overflow"),
    ):
        method = getattr(pool, method_name, None)
        try:
            gauges[key] = method() if callable(method) else None
        except Exception:
            # A gauge should never take down the diagnostics endpoint.
            gauges[key] = None
    return {
        "dialect": "sqlite" if is_sqlite() else "postgresql",
        "config": dict(_pool_config),
        **gauges,
    }


async def close_all_connections():
    """Close all database connections for backup/restore operations."""
    global engine
    await engine.dispose()


async def reinitialize_database():
    """Reinitialize database connection after restore."""
    global engine, async_session
    engine = _create_engine()
    async_session = async_sessionmaker(
        engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    # A restore can land a database that folds differently from the one we
    # probed at boot (a portable backup carries its own locale) — ask again.
    # The fresh engine also brings a fresh compiled-SQL cache, which is what
    # makes a second answer safe (see the state block in core/case_folding.py).
    if not is_sqlite():
        await case_folding.probe_postgres_case_folding(engine)


class Base(DeclarativeBase):
    pass


@event.listens_for(Session, "before_flush")
def _recompute_archive_time_metrics(session, flush_context, instances):
    """Keep ``PrintArchive.actual_time_seconds`` / ``time_accuracy`` in sync with the
    row's timestamps + status on every flush, across all write paths (completion,
    cleanup-closure, dispatch finalize, attach_3mf, manual create, re-parse). Pure
    arithmetic on each dirty/new archive's own attributes — no queries, no re-loop."""
    from backend.app.models.archive import PrintArchive  # lazy: avoid models↔database cycle
    from backend.app.services.archive_time_metrics import compute_time_metrics

    for obj in (*session.new, *session.dirty):
        if isinstance(obj, PrintArchive):
            obj.actual_time_seconds, obj.time_accuracy = compute_time_metrics(
                obj.started_at, obj.completed_at, obj.status, obj.print_time_seconds
            )


async def enter_before_response(connection: HTTPConnection, scope):
    """Enter ``scope`` so that it is left when the handler has returned and BEFORE the response is sent.

    FastAPI keeps two exit stacks per request: the handler (and the serialisation of
    its answer) runs inside both, the inner "function" stack is left right after it,
    the response is sent, and only then is the outer "request" stack left. A yield
    dependency lands on the outer one unless its ``Depends(...)`` says
    ``scope="function"`` -- at every one of its call sites. Entering the inner stack
    from the dependency itself gives the same order for every route there is and
    every route to come, with no call site to forget.

    The stack is FastAPI's own (``fastapi/routing.py`` puts it in the ASGI scope,
    ``solve_dependencies`` asserts it is there). Without it this refuses: quietly
    falling back to the outer stack is the defect itself.
    """
    stack = connection.scope.get("fastapi_function_astack")
    if not isinstance(stack, AsyncExitStack):
        raise RuntimeError(
            "FastAPI's function-scope exit stack is not in the request scope, so the transaction "
            "cannot be closed before the response is sent"
        )
    return await stack.enter_async_context(scope)


async def get_db(connection: HTTPConnection) -> AsyncSession:
    """The request's session; committed when the handler has returned, before its answer leaves.

    Not a yield dependency on purpose (upstream #3320): as one, at FastAPI's default
    scope, its commit ran AFTER the response was sent -- a client could read the old
    value right after a 200, and a commit that failed was rolled back behind a 200
    the client already had. Now a failed commit is the request's error.
    """
    return await enter_before_response(connection, _request_session())


@asynccontextmanager
async def _request_session():
    async with async_session() as session:
        try:
            yield session
            await session.commit()
        except BaseException:
            # Catch BaseException (not just Exception) so CancelledError —
            # raised when Starlette's BaseHTTPMiddleware cancels the inner
            # task scope on client disconnect — also triggers rollback.
            # `asyncio.shield` keeps the rollback running to completion even
            # when the await itself gets cancelled by the same scope, so the
            # SQLite write lock is released promptly instead of being held
            # until the connection is GC'd ages later. On Postgres the same
            # leak shape would surface as "QueuePool limit … overflow"
            # instead of "database is locked" (#1112 follow-up).
            try:
                await asyncio.shield(session.rollback())
            except BaseException:  # noqa: BLE001 — rollback failure must not mask the original
                pass
            raise
        finally:
            try:
                await asyncio.shield(session.close())
            except BaseException:  # noqa: BLE001 — close failure must not mask the original
                pass


def import_all_models() -> None:
    """Import every module under ``backend.app.models`` so its tables land on ``Base.metadata``.

    ``Base.metadata.create_all`` emits DDL only for tables the mapper has
    actually seen, and a mapper sees a table only once the module defining it
    has been imported. A model nobody imports is therefore invisible: the
    application boots, the ORM statement is valid Python, and the database
    answers "no such table" at the first query.

    The list lives here and is called from two places — ``init_db`` for the
    application and ``tests/conftest.py::test_engine`` for the test database —
    because it used to be written out twice. The copies drifted: ``hms_mute``
    (m163) was missing from the test one and surfaced only when the
    printer-delete cascade grew to touch it, and ``printer_tag`` reached the
    test metadata by accident, through a runtime import inside
    ``models/printer.py``.

    ``tests/unit/test_every_model_module_is_registered.py`` compares the names
    below against the directory listing, so a new model module fails a test
    rather than a query.

    The imports are inside the function on purpose: every model module imports
    ``Base`` from this one, so importing them at module scope would be a cycle.
    """
    from backend.app.models import (  # noqa: F401
        active_print_session,
        active_print_spoolman,
        ams_history,
        ams_label,
        ams_setting_audit,
        api_key,
        archive,
        archive_media_asset,
        archive_part,
        asset_valuation,
        auth_ephemeral,
        auth_session,
        auto_queue,
        auto_queue_return,
        bug_report,
        calibration_audit,
        calibration_session,
        camera,
        cloud_link,
        color_catalog,
        connector_submission,
        credential_rollout,
        customer,
        downtime,
        drukarmy,
        energy_price_history,
        external_input_setting,
        external_link,
        filament_calibration,
        filament_sku_settings,
        finished_stock,
        firmware,
        git_backup,
        group,
        ha_sensor_history,
        hms_mute,
        kprofile_note,
        label_device,
        label_template,
        library,
        library_file_import_meta,
        library_file_makerworld_meta,
        library_file_note,
        library_file_photo,
        library_file_version,
        library_scan,
        line_config,
        local_preset,
        location,
        location_ha_sensor,
        location_sensor_primary,
        long_lived_token,
        macro,
        maintenance,
        notification,
        notification_live_activity,
        notification_lock_screen_widget,
        notification_template,
        obico_event,
        oidc_provider,
        orca_base_cache,
        order_working_plan,
        part_stock,
        pending_carrier_price,
        plate_render,
        print_completion_receipt,
        print_options_preference,
        print_queue,
        print_state_recovery_action,
        print_usage_event,
        print_wear_row,
        printer,
        printer_file_record,
        printer_ha_sensor,
        printer_location,
        printer_queue,
        printer_sensor_history,
        printer_setting_audit,
        printer_tag,
        product,
        product_category,
        product_variant,
        project,
        project_line,
        queue_source,
        scheduled_drying,
        settings,
        shopping_list,
        slicer_pipeline,
        smart_plug,
        smart_plug_energy_snapshot,
        smart_plug_meter_incident,
        smart_plug_power_history,
        smart_sensor,
        smart_sensor_binding,
        smart_sensor_history,
        smart_sensor_threshold,
        spare_parts,
        spare_parts_stock,
        spool,
        spool_assignment,
        spool_catalog,
        spool_k_profile,
        spool_usage_history,
        spoolman_k_profile,
        spoolman_slot_assignment,
        spoolman_usage_history,
        stock_issue,
        stock_write_off,
        swap_source_declaration_audit,
        telegram_chat,
        threedfp_spool_link,
        user,
        user_email_pref,
        user_filament,
        user_notification,
        user_otp_code,
        user_totp,
        virtual_printer,
        zigbee_device,
    )


async def init_db():
    """Initialize the database: create tables, run migrations, seed data."""
    from backend.app.migrations import run_all_migrations

    # Register every model on Base.metadata before create_all — see the function.
    import_all_models()

    # Does this database fold Unicode case? Decided once, before the
    # migrations run (m137's backfill uses ilike). See core/case_folding.py.
    if not is_sqlite():
        await case_folding.probe_postgres_case_folding(engine)

    created_schema = await run_all_migrations(engine, async_session)

    # A restored database can already record m219 yet lack the runtime anchor.
    # Bootstrap/restore may initialize it; ordinary credential editors may not.
    from backend.app.core.credential_config import initialize_credential_config_anchor

    async with engine.begin() as conn:
        await initialize_credential_config_anchor(conn)

    # Boot self-check: fail loudly if the tri-state calibration columns are
    # missing rather than serving a drifted schema (see the function docstring).
    await _verify_calibration_mode_columns(engine)

    # Re-encrypt any legacy plaintext OIDC client_secret / TOTP secret rows
    # that exist from before the encryption key was configured. Runs on a
    # fresh AsyncSession (NOT the migration connection) to avoid SQLite WAL
    # writer contention.
    await _migrate_encrypt_legacy_secrets()
    if created_schema is not True:
        return False

    from sqlalchemy import select

    from backend.app.models.archive import PrintArchive
    from backend.app.models.auto_queue import AutoQueueItem
    from backend.app.models.macro import Macro
    from backend.app.models.print_queue import PrintQueueItem
    from backend.app.models.printer import Printer
    from backend.app.models.scheduled_drying import DryingSchedule
    from backend.app.models.smart_plug import SmartPlug
    from backend.app.models.user import User

    async with async_session() as db:
        for model in (Printer, User, PrintArchive, PrintQueueItem, AutoQueueItem, SmartPlug, DryingSchedule):
            if await db.scalar(select(model.id).limit(1)) is not None:
                return False
        if await db.scalar(select(Macro.id).where(Macro.is_custom.is_(True)).limit(1)) is not None:
            return False
    return True


async def _verify_calibration_mode_columns(engine) -> None:
    """Boot self-check: assert the tri-state calibration ``*_mode`` columns
    exist on ``print_queue`` after migrations have run.

    Guardrail against the ORM↔DB schema drift that broke production once: the
    moment ``PrintQueueItem`` maps these columns, SQLAlchemy names them in
    EVERY ``select(PrintQueueItem)``; if the running DB lacks them (a migration
    that never applied — e.g. a copied DB, or a ``--reload`` window before
    ``init_db`` finished), the failure cascades across dispatch, the completion
    handler, notifications and ``GET /queue`` as a mid-request 500. Surfacing it
    here converts that silent catastrophe into a loud, obvious startup failure.

    ``getattr`` fallbacks do NOT help — the fault is at the SQL SELECT layer,
    before any Python attribute access — which is exactly why this check exists.
    """
    from backend.app.migrations.helpers import column_exists

    required = ("bed_levelling_mode", "flow_cali_mode", "nozzle_offset_cali_mode")
    async with engine.begin() as conn:
        missing = [c for c in required if not await column_exists(conn, "print_queue", c)]
    if missing:
        raise RuntimeError(
            "Startup aborted: print_queue is missing calibration-mode column(s) "
            f"{missing}. Migration m106 (print_queue_calibration_modes) did not apply. "
            "Refusing to serve with a drifted schema – inspect the _migrations table "
            "and re-run migrations before starting."
        )


# Module-level counter exposing the number of rows skipped during the last
# _migrate_encrypt_legacy_secrets() invocation. Surfaced via /encryption-status
# (migration_error_count) so operators can spot poison rows that need attention.
_migration_error_count: int = 0


def get_migration_error_count() -> int:
    """Return the number of rows that failed to re-encrypt during the last
    _migrate_encrypt_legacy_secrets() run."""
    return _migration_error_count


async def _migrate_encrypt_legacy_secrets() -> None:
    """Re-encrypt OIDC ``client_secret`` and TOTP ``secret`` rows that are still
    stored as plaintext (no ``fernet:`` prefix).

    Called from :func:`init_db` after migrations finish. No-ops when no
    encryption key is configured (so plaintext storage stays the legacy
    behaviour for installs without a key).

    Per-row strategy — each row is committed in its own AsyncSession so a
    single corrupt row does NOT block other successful re-encryptions on
    every startup forever. The skipped-row count is exposed via
    :func:`get_migration_error_count` and surfaced on /encryption-status.

    Read-phase failures are startup-fatal — re-raise so operators see the
    problem instead of silent data corruption.

    Idempotent: rows that already start with ``fernet:`` are skipped, and the
    write-phase re-checks the prefix before encrypting (guards against double
    encryption from concurrent workers).
    """
    from sqlalchemy import not_, select

    from backend.app.core.encryption import is_encryption_active
    from backend.app.models.oidc_provider import OIDCProvider
    from backend.app.models.user_totp import UserTOTP

    global _migration_error_count

    if not is_encryption_active():
        # Reset stale counter from a previous active-key run — we no longer
        # have any rows to migrate, so the count must not leak across runs.
        _migration_error_count = 0
        return

    # Phase 1 (read): collect (id, stored_value) tuples for plaintext rows.
    # Read-phase failures are startup-fatal — re-raise.
    try:
        async with async_session() as ro:
            oidc_rows = await ro.execute(
                select(OIDCProvider.id, OIDCProvider._client_secret_enc).where(
                    not_(OIDCProvider._client_secret_enc.like("fernet:%"))
                )
            )
            oidc_candidates = [(r[0], r[1]) for r in oidc_rows.all()]
            totp_rows = await ro.execute(
                select(UserTOTP.id, UserTOTP._secret_enc).where(not_(UserTOTP._secret_enc.like("fernet:%")))
            )
            totp_candidates = [(r[0], r[1]) for r in totp_rows.all()]
    except Exception:
        logger.error("_migrate_encrypt_legacy_secrets: phase 1 read failed", exc_info=True)
        raise

    oidc_count = totp_count = error_count = 0

    # Phase 2 (write): each row in its own AsyncSession + transaction.
    # Failure of one row does NOT block the others.
    for oidc_id, stored in oidc_candidates:
        if not stored:
            continue  # defensive: skip empty strings
        try:
            async with async_session() as wr:
                # N07 §C.1 (S24): a provider writer like any other — credential config,
                # then the OIDC policy lock — and the CURRENT value is encrypted, read
                # fresh in this transaction. The scan only names candidates; its value
                # is never written back over a secret rotated meanwhile.
                from backend.app.core.credential_config import lock_credential_config
                from backend.app.services.oidc_group_sync import lock_oidc_policy

                await lock_credential_config(wr)
                await lock_oidc_policy(wr)
                provider = (
                    await wr.execute(
                        select(OIDCProvider).where(OIDCProvider.id == oidc_id).execution_options(populate_existing=True)
                    )
                ).scalar_one_or_none()
                if provider is None:
                    continue  # row deleted between phase 1 and phase 2
                current = provider._client_secret_enc
                # Idempotent guard: only a non-empty value that is still plaintext.
                if current and not current.startswith("fernet:"):
                    provider.client_secret = current  # setter -> mfa_encrypt; same plaintext, same revision
                    await wr.commit()
                    oidc_count += 1
        except Exception:
            logger.error(
                "Failed to re-encrypt OIDCProvider id=%s — skipping",
                oidc_id,
                exc_info=True,
            )
            error_count += 1

    for totp_id, stored in totp_candidates:
        if not stored:
            continue
        try:
            async with async_session() as wr:
                totp = await wr.get(UserTOTP, totp_id)
                if totp is None:
                    continue
                if not totp._secret_enc.startswith("fernet:"):
                    totp.secret = stored
                    await wr.commit()
                    totp_count += 1
        except Exception:
            logger.error(
                "Failed to re-encrypt UserTOTP id=%s — skipping",
                totp_id,
                exc_info=True,
            )
            error_count += 1

    _migration_error_count = error_count
    if oidc_count or totp_count:
        logger.info(
            "Re-encrypted legacy plaintext secrets: %d OIDC client_secret(s), %d TOTP secret(s)",
            oidc_count,
            totp_count,
        )
    elif error_count == 0:
        logger.debug("_migrate_encrypt_legacy_secrets: no rows needed re-encryption")
    if error_count:
        logger.error(
            "_migrate_encrypt_legacy_secrets: %d row(s) skipped due to errors. "
            "See /api/v1/auth/encryption-status (migration_error_count).",
            error_count,
        )
