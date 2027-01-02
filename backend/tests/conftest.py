"""Shared test fixtures for BamDude backend tests."""

import asyncio
import atexit
import json
import logging
import os
import shutil
import tempfile
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# IMPORTANT: Set environment variables BEFORE any app imports
# This must happen before settings/config are loaded
os.environ["LOG_TO_FILE"] = "false"
os.environ["DEBUG"] = "false"
# ⚠️ And the suite reads NO ``.env``. Settings are a singleton built at import
# and pydantic-settings resolves ``.env`` against the working directory, so
# without this line the result of a test run depends on the machine it runs on
# rather than on the code - which is exactly what happened on 2026-09-17.
# ``setdefault``, so a deliberate override from the command line still wins.
os.environ.setdefault("BAMDUDE_IGNORE_DOTENV", "1")
# ⚠️ The suite never freezes the collector: several tests enter the application's
# lifespan, and freezing a pytest worker's heap is no production boundary — it
# would keep every earlier test's leftovers forever. Assigned, not setdefault, so
# an operator's own value in the shell cannot switch it on for the suite. The
# real start-up runs in children of its own that remove this
# (integration/test_process_gc_startup.py).
os.environ["BAMDUDE_GC_STARTUP_FREEZE"] = "off"

from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine  # noqa: E402

# Ensure settings use our env vars - import and override before database import
from backend.app.core.config import settings  # noqa: E402

settings.log_to_file = False

# ⚠️ Import every migration module NOW, before any test runs. 63 of them bind
# ``is_sqlite`` / ``is_postgres`` at import (``from backend.app.core.db_dialect
# import is_sqlite``), and several tests legitimately ``monkeypatch`` those two
# names on ``db_dialect`` for one test. A migration imported for the first time
# INSIDE such a test binds the patched lambda and keeps it after the patch is
# undone — ``monkeypatch`` restores the attribute it changed, not the copies
# other modules took of it. Found 2026-09-18: ``test_backup_schema_fidelity``
# patches ``is_sqlite`` to False and calls ``dump_to_sqlite``, which discovers
# (imports) every migration; ``test_migration_m124`` in the same worker then
# created ``printer_locations`` with ``id SERIAL PRIMARY KEY`` on SQLite — not a
# rowid alias, so every id was NULL — and failed one run in a few. Importing
# them here binds the real functions while nothing is patched.
from backend.app.migrations import _discover_migrations  # noqa: E402

_discover_migrations()

# Use a temp directory for plate calibration to avoid deleting real calibration files
_test_plate_cal_dir = Path(tempfile.mkdtemp(prefix="bamdude_test_plate_cal_"))
settings.plate_calibration_dir = _test_plate_cal_dir


# Clean up temp directory when tests finish
def _cleanup_test_plate_cal_dir():
    if _test_plate_cal_dir.exists():
        shutil.rmtree(_test_plate_cal_dir, ignore_errors=True)


atexit.register(_cleanup_test_plate_cal_dir)

from backend.app.core.database import Base  # noqa: E402

# Use in-memory SQLite for tests
TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"

# The application's schema, built once per process and copied into each test database.
from backend.tests.schema_image import closed_sqlite_threads_have_exited, load_schema  # noqa: E402


@pytest.fixture(autouse=True, scope="session")
def _dialect_follows_the_test_database():
    """Make ``is_postgres()`` agree with the database the tests actually use.

    ``core/db_dialect`` decides the dialect from ``settings.database_url``, and
    pydantic fills that from the developer's ``.env``. Tests run on in-memory
    SQLite regardless — so a developer whose ``.env`` says
    ``DATABASE_URL=embedded`` had every dialect-branching query emit PostgreSQL
    SQL against SQLite, and 22 grouped-inventory tests failed on
    ``no such function: array_agg``. The failures were entirely environmental:
    the same tests passed for anyone whose ``.env`` was unset.

    A test suite must not depend on which backend the machine happens to be
    configured for, so the setting is pinned to the test engine's URL here.
    Tests that DO exercise the PostgreSQL branch monkeypatch ``is_postgres``
    directly (see ``test_migration_m167``) and are unaffected.
    """
    from backend.app.core.config import settings

    original = settings.database_url
    object.__setattr__(settings, "database_url", TEST_DATABASE_URL)
    yield
    object.__setattr__(settings, "database_url", original)


# live_authority's own CHECK_SECONDS / PROOF_SECONDS, read once before the first test changes them.
_PRODUCTION_LIVE_BUDGETS: tuple[float, float] | None = None


@pytest.fixture(autouse=True)
def _live_authority_budgets_for_a_loaded_runner():
    """The live-authority check and proof budgets with room for a loaded CI runner.

    In production a check of a live view's authority has 1 s (``CHECK_SECONDS``) and its proof lasts 3 s
    (``PROOF_SECONDS``); a view still waiting for a check that misses them is refused, and an admitted view is
    retired (1013) when its proof lapses with no newer check, closed on doubt. On a loaded runner an
    ordinary test's media request met that: the check ran late, the view was retired and the answer was a 503 or a
    cut response - a different test in every integration run of 2026-11-30 (cover images, the library image view,
    the 256-viewer load test). Here a check has 5 s and a proof 10 s, both still well inside ``bounds.EVENTUALLY``,
    so a test waiting for a retirement still sees it. The recheck interval is left as it is: revocation tests count
    on it. A test about the budgets themselves sets them (its monkeypatch wins).

    Set by hand, not through ``monkeypatch``: asking for it here would set it up before ``_no_dialect_check_leaks``,
    so it would be torn down after that guard, which would then see every test's own patches still in place.
    """
    from backend.app.services import live_authority

    global _PRODUCTION_LIVE_BUDGETS
    if _PRODUCTION_LIVE_BUDGETS is None:
        _PRODUCTION_LIVE_BUDGETS = (live_authority.CHECK_SECONDS, live_authority.PROOF_SECONDS)
    live_authority.CHECK_SECONDS, live_authority.PROOF_SECONDS = 5.0, 10.0
    yield
    live_authority.CHECK_SECONDS, live_authority.PROOF_SECONDS = _PRODUCTION_LIVE_BUDGETS


@pytest.fixture(autouse=True)
def _log_handler_formatters_restored():
    """Every formatter a test changes on the root's or uvicorn's handlers is put back.

    ``main.lifespan`` wraps the formatter of each handler on the uvicorn loggers in ``CredentialSafeFormatter``
    (``_protect_uvicorn_log_handlers``), which formats a copy of the record. pytest attaches its own capture handlers
    - one pair for the whole worker, reset between tests - to every non-propagating logger as well, and uvicorn's
    loggers are non-propagating once a test has run a real uvicorn server (its ``dictConfig``). From then on, a test
    entering the lifespan wrapped pytest's handlers for the rest of the worker, and every later test read
    ``caplog.records`` that were never formatted: ``record.message`` missing (25 OctoEverywhere tests, 2026-12-01).
    """
    root = logging.getLogger()
    loggers = [root, *(logging.getLogger(name) for name in ("uvicorn", "uvicorn.error", "uvicorn.access"))]
    saved = {handler: handler.formatter for logger in loggers for handler in logger.handlers}
    yield
    for handler, formatter in saved.items():
        if handler.formatter is not formatter:
            handler.setFormatter(formatter)


@pytest.fixture(autouse=True)
def _fresh_worker_group():
    """Every test gets a worker group of its own: a restore closes the group for good, and that must not reach
    the next test.

    Swapped by hand, not through ``monkeypatch``: an autouse fixture that takes ``monkeypatch`` sets it up
    before ``_no_dialect_check_leaks``, so a test's own dialect patch was undone only after that guard had
    looked, and every test that patches ``is_postgres`` failed as a leak.
    """
    from backend.app.services import worker_group

    saved = worker_group.group
    worker_group.group = worker_group.WorkerGroup()
    yield
    worker_group.group = saved


@pytest.fixture(autouse=True)
def _system_language_restored():
    """The remembered system language is put back after every test.

    ``i18n.get_language`` keeps what it read from the settings for the whole process, and refusals are worded in
    it. A test that saves Ukrainian and calls a route that reads it (``test_notifications_api``) left the worker
    Ukrainian: the next tests to read a refusal in English failed, whichever they were (15 order tests, 2026-12-28).
    """
    from backend.app import i18n

    saved = i18n._current_language
    yield
    i18n._current_language = saved


@pytest.fixture(autouse=True)
def _virtual_printer_sign_ins_start_uncounted():
    """Every test starts with no virtual-printer sign-in counted against any address.

    ``sign_in_limit.SIGN_IN_LIMIT`` is one count for the whole process (every VP's FTP and MQTT
    server, N37): five failed sign-ins in one test would refuse the next test's slicer from the same
    address for a minute.
    """
    from backend.app.services.virtual_printer.sign_in_limit import SIGN_IN_LIMIT

    SIGN_IN_LIMIT.clear()
    yield
    SIGN_IN_LIMIT.clear()


@pytest.fixture(autouse=True)
def mfa_encryption_isolation(monkeypatch, tmp_path):
    """Per-test isolation for MFA encryption state.

    - Sets ``DATA_DIR`` to an isolated tmp path so the auto-bootstrap can
      never write ``.mfa_encryption_key`` into the repo or share state
      across tests / xdist workers.
    - Removes any inherited ``MFA_ENCRYPTION_KEY`` env var.
    - With ``DATA_DIR`` pointing at a writable ``tmp_path``, the default
      bootstrap path on first ``_get_fernet()`` call is **auto-generation**
      (key_source='generated'), NOT plaintext fallback. Tests that need
      the plaintext fallback path must monkeypatch ``_load_or_generate_key``
      to return ``(None, 'none')`` (or ``'none_write_failed'`` /
      ``'none_corrupted'``) explicitly — see
      ``test_plaintext_passthrough_without_key`` for an example.
    - Resets the ``encryption`` module-level singletons before AND after the
      test so reorder doesn't leak cached Fernet instances.

    Tests that want to exercise an active key should call
    ``monkeypatch.setenv("MFA_ENCRYPTION_KEY", valid_key)`` and
    ``enc_mod._fernet_instance = None`` inside the test body — the autouse
    fixture only sets defaults, it doesn't lock them in.
    """
    from backend.app.core import encryption as enc_mod

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("MFA_ENCRYPTION_KEY", raising=False)
    enc_mod._fernet_instance = None
    enc_mod._warn_shown = False
    enc_mod._key_source = None
    yield
    enc_mod._fernet_instance = None
    enc_mod._warn_shown = False
    enc_mod._key_source = None


@pytest.fixture(autouse=True)
def data_dir_isolation(monkeypatch, tmp_path):
    """Point the settings singleton's data paths at a per-test tmp directory.

    ``mfa_encryption_isolation`` above sets the ``DATA_DIR`` *env var*, which is
    enough for code that reads the environment — but ``settings`` is built once
    at import time, so anything reading ``settings.base_dir`` still resolves to
    the developer's live ``data/`` folder. That gap is not theoretical: a test
    driving ``main.on_print_start`` with a bare ``MagicMock`` printer sailed
    through the ``external_camera_enabled and external_camera_url`` gate (every
    MagicMock attribute is truthy), reached ``layer_timelapse.start_session``,
    and mkdir'd a real ``data/timelapse_frames/1/<timestamp>`` on every full
    suite run — 105 of them had piled up before anyone noticed, because the
    directories are empty and nothing sweeps that tree.

    Redirecting the attributes closes the whole class of bug rather than that
    one test. ``database_url`` is deliberately left alone: tests run on
    in-memory SQLite and rewriting it here would point them at a file.
    """
    from backend.app.core.config import settings as app_settings

    monkeypatch.setattr(app_settings, "data_dir", tmp_path, raising=False)
    monkeypatch.setattr(app_settings, "base_dir", tmp_path, raising=False)
    monkeypatch.setattr(app_settings, "archive_dir", tmp_path / "archive", raising=False)
    monkeypatch.setattr(app_settings, "library_dir", tmp_path / "library", raising=False)
    monkeypatch.setattr(app_settings, "projects_dir", tmp_path / "projects", raising=False)
    monkeypatch.setattr(app_settings, "products_dir", tmp_path / "products", raising=False)
    monkeypatch.setattr(app_settings, "part_renders_dir", tmp_path / "part-renders", raising=False)


@pytest.fixture(scope="session")
def event_loop():
    """Create an instance of the default event loop for each test session."""
    loop = asyncio.get_event_loop_policy().new_event_loop()
    yield loop
    # Dispose the module-level engine so aiosqlite worker threads finish
    # before the event loop closes, preventing "Event loop is closed" errors.
    from backend.app.core.database import engine

    loop.run_until_complete(engine.dispose())
    loop.run_until_complete(asyncio.sleep(0.05))
    loop.close()


@pytest.fixture
def database_url() -> str:
    """Where a test's database lives: in memory, one connection for every session. A module whose
    background work and requests hold transactions at the same moment overrides this with a file
    of its own (see the caveats of ``test_engine``)."""
    return TEST_DATABASE_URL


@pytest.fixture
async def test_engine(monkeypatch, database_url):
    """Create a test database engine — and make the module-level session use it.

    ``backend.app.core.database.async_session`` is how every service that owns its
    own transaction opens one: the dispatcher, the schedulers, and (since the
    queue spool) ``queue_sources.publish``, which deliberately does not borrow the
    request's session because a publication must commit on its own. Left alone in
    a test, that factory is bound to the engine built at import time — a *second*
    in-memory SQLite database with no tables in it — so a service that opened it
    failed with "no such table", naming a table the test had just created.

    The ``client`` fixtures have patched it for exactly this reason since they
    existed; binding it here gives every test with a database the same thing, so
    a service under test writes into the database the assertions read. Tests that
    want their own factory (``monkeypatch.setattr(bd, "async_session", ...)``)
    still win — this is the default, not an override.

    ⚠️ Two caveats, both about what this does NOT give you.

    An **autouse** fixture that patched the same attribute without depending on
    ``test_engine`` would be overridden here rather than the other way round:
    pytest sets up the fixture a test asks for (directly or through
    ``db_session`` / ``client``) after the autouse ones. None exists today; one
    written later has to take ``test_engine`` as an argument to win.

    And with ONE factory over one in-memory SQLite engine, every session shares a
    single DBAPI connection (``StaticPool``), so a publication cannot *block* on a
    transaction the caller left open — it silently joins it. A test that means to
    prove a transaction was released before some long call therefore has to assert
    the session's own state (``in_transaction()``); a probe write from another
    session shows only that nothing rolled it back. The one place this is
    load-bearing says so out loud:
    ``integration/test_queue_add_captures_once.py::test_the_long_transaction_is_released_before_the_copy``.

    The same shared connection has a sharper edge: closing ANY session is a
    ROLLBACK for everyone on it. A request's ``get_db`` session closes when the
    request ends, so a test that polls an endpoint while a service session is
    mid-transaction can roll that service's uncommitted INSERT out from under
    it — the ORM's next autoflush then reports ``StaleDataError: UPDATE …
    0 rows matched``. Reproduced deterministically on 2026-09-18 (one
    authenticated GET between a ``flush()`` and an autoflush). A test that
    needs a background job's result awaits the job's task and reads the
    endpoint once afterwards (``integration/test_slice_api.py::_wait_for_job``);
    it does not poll over HTTP while the job runs.

    And the sharpest: a query CANCELLED mid-flight — an ``asyncio.timeout``
    or a deadline landing inside it — invalidates that one connection, and an
    in-memory database dies with its connection. Every later read, the test's
    own session included, finds "no such table" (proven 2026-11-29). A test
    whose deadline can land inside a query runs on a file-backed SQLite of its
    own, as production does
    (``unit/services/test_credential_rollout.py::file_db_session``).

    A module that cannot do without polling while its job runs overrides ``database_url``
    with a file: every session then has a connection of its own, as in production
    (``integration/test_timelapse_edit_jobs.py``).
    """
    engine = create_async_engine(database_url, echo=False)

    # The same connect listener production uses: pragmas plus the Unicode
    # lower()/upper() that make ilike fold Cyrillic on SQLite. Without it a
    # search test would pass on PostgreSQL and fail on the backend most
    # installs run.
    from sqlalchemy import event

    from backend.app.core.database import configure_sqlite_connection

    event.listen(engine.sync_engine, "connect", configure_sqlite_connection)

    # The test database gets exactly the tables the application gets. The list
    # of model modules lives in ``core/database.py::import_all_models`` — it used
    # to be copied here too, and the copies drifted (a name missing here is a
    # table the harness silently does not have, and a statement that is fine in
    # production fails under test with "no such table").
    from backend.app.core.database import import_all_models

    import_all_models()

    await load_schema(engine)
    async with engine.begin() as conn:
        # Production init_db initializes this before opening admission. The
        # harness builds tables directly, so reproduce that bootstrap seam.
        from backend.app.core.credential_config import initialize_credential_config_anchor

        await initialize_credential_config_anchor(conn)

    from backend.app.core import database as database_module

    monkeypatch.setattr(
        database_module,
        "async_session",
        async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False),
    )
    # Current raw credential resolution/audit owns short sessions independently
    # of the caller; pure service tests need the same real test database too.
    monkeypatch.setattr("backend.app.core.auth.async_session", database_module.async_session)
    monkeypatch.setattr("backend.app.services.long_lived_tokens.async_session", database_module.async_session)

    yield engine

    # The database lives in the engine's one connection (in-memory, StaticPool),
    # so disposing the engine is what discards it; a drop_all before that only
    # cost a quarter of a second per test.
    await engine.dispose()
    await closed_sqlite_threads_have_exited()


@pytest.fixture
async def db_session(test_engine) -> AsyncGenerator[AsyncSession, None]:
    """Create a test database session."""
    async_session_maker = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    async with async_session_maker() as session:
        yield session


_REAL_DIALECT_CHECKS = None


@pytest.fixture(autouse=True)
def _no_dialect_check_leaks():
    """Fail the test that leaves a patched ``is_sqlite`` / ``is_postgres`` behind
    in a module that bound it at import.

    ``monkeypatch.setattr("backend.app.core.db_dialect.is_sqlite", ...)`` is
    restored on ``db_dialect`` when the test ends. A module first imported
    DURING that test (``from ... import is_sqlite``) keeps the lambda for the
    rest of the process, and the failure lands on a test in another file that
    ran minutes later — which is how the m124 flake stayed unexplained. This
    runs after ``monkeypatch`` has undone its own changes (it was set up
    before the test's own fixtures, so it is torn down after them), so
    whatever still differs from the real function is a leak, and the test
    that just ran is the one that caused it.
    """
    global _REAL_DIALECT_CHECKS
    import sys
    import types

    from backend.app.core import db_dialect

    if _REAL_DIALECT_CHECKS is None:
        _REAL_DIALECT_CHECKS = {"is_sqlite": db_dialect.is_sqlite, "is_postgres": db_dialect.is_postgres}
    yield
    leaked = []
    for modname, mod in list(sys.modules.items()):
        if not modname.startswith("backend.app.") or modname == "backend.app.core.db_dialect":
            continue
        if not isinstance(mod, types.ModuleType):  # a test may park a stand-in object here
            continue
        for name, real in _REAL_DIALECT_CHECKS.items():
            bound = getattr(mod, name, real)
            if bound is not real:
                leaked.append(f"{modname}.{name} -> {bound!r}")
    assert not leaked, (
        "this test left a patched dialect check bound in other modules – patch "
        "`settings.database_url`, or import those modules before patching: " + "; ".join(leaked)
    )


@pytest.fixture(autouse=True)
def _fresh_slot_weight_sender():
    """The slot-weight sender (``services/slot_filament_weight``) remembers slots per process.

    A slot one test marked stayed marked for the next test in the same worker, and that
    test's start snapshot then left the tray out. Here rather than in one test module,
    because the leak crosses files.
    """
    from backend.app.services import slot_filament_weight

    slot_filament_weight.reset()
    yield
    slot_filament_weight.reset()


@pytest.fixture(autouse=True)
def _clean_zigbee_process_state():
    """The Zigbee subsystem keeps three process-global caches. They leak.

    The coordinator holds what each device was last configured with, the
    reporting module holds which clusters already carry a listener, and the
    sensor store holds the readings. All three survive a test, so one test
    passes because another ran first — and the failure lands on whoever adds
    the next test, in a file they did not touch.

    Found exactly that way: two files happened to use the same IEEE, one
    recorded a reporting state, and the other's "nothing has been asked of this
    device yet" assertion failed only in a full run.

    Here rather than in one test module, because the leak crosses files.
    """
    from backend.app.services.zigbee.coordinator import zigbee_coordinator
    from backend.app.services.zigbee.reporting import _attached_clusters
    from backend.app.services.zigbee.sensors import sensor_store

    def _reset():
        zigbee_coordinator._desired_reporting.clear()
        zigbee_coordinator._applied_reporting.clear()
        _attached_clusters.clear()
        for ieee in list(sensor_store.known_ieees()):
            sensor_store.forget(ieee)

    _reset()
    yield
    _reset()


@pytest.fixture(autouse=True)
def _clean_advertised_overlay():
    """The advertised-profile overlay is process-global and survives a test.

    Every assignment route now writes it (``ams_advertised_overlay.remember``),
    so a route test leaves an entry keyed by whatever printer id its session
    happened to allocate — usually 1, the same id the next file's status or
    routing test uses. That entry is silent until the two also agree on the
    advertised colour and preset, at which point a reader returns a spool the
    test never assigned. Same class of leak as the Zigbee caches above.
    """
    from backend.app.services import ams_advertised_overlay, ams_backup_compatibility_apply, backup_group_memory

    ams_advertised_overlay.forget_all()
    # The deferred rebuild is once per PROCESS, so its "already done" set leaks
    # between tests exactly like the store it fills.
    ams_backup_compatibility_apply.reset_rebuilt()
    # Backup-group memory is keyed by printer serial, and the synthetic clients
    # share serials across files ("SYNTHETIC") — same leak class.
    backup_group_memory.forget_all()
    yield
    ams_advertised_overlay.forget_all()
    ams_backup_compatibility_apply.reset_rebuilt()
    backup_group_memory.forget_all()


@pytest.fixture(autouse=True)
def _clean_print_lifecycle_registries():
    """The print lifecycle's registries -- on the ``printer_manager`` singleton and module-level in ``main`` and the
    services -- survive a test, and printer ids repeat because every test gets a fresh database.

    A print-start admission left keyed by printer 1 made operator recovery refuse every later repair (CI, 2026-10-15);
    an in-memory plate gate made the scheduler skip the next test's printer (2026-10-26). What is emptied, and the guard
    that holds the list to account, live in ``tests/process_state.py``. Same leak class as the overlay above.
    """
    from backend.tests.process_state import clean_print_lifecycle_state

    clean_print_lifecycle_state()
    yield
    clean_print_lifecycle_state()


@pytest.fixture(autouse=True)
def _vp_restore_generation(monkeypatch, data_dir_isolation):
    """Each test models a fresh process, not a retry of another test's restore.

    F intentionally keeps its latch and owned root until process exit. Pytest
    instead reuses module singletons across function-scoped event loops/DBs.
    Never reopen these owners in product CRUD just to make tests independent.
    Sort after _no_dialect_check_leaks so monkeypatch is undone before that
    guard inspects the modules; moving this fixture earlier reverses teardown.
    """
    from backend.app.services.farm_startup_guard import farm_startup_guard
    from backend.app.services.git_backup import git_backup_service
    from backend.app.services.virtual_printer import virtual_printer_manager as manager

    monkeypatch.setattr(farm_startup_guard, "restart_required", False)
    monkeypatch.setattr(git_backup_service, "_closed", False)
    for attr in ("_sync_task", "_drain_task"):
        monkeypatch.setattr(manager, attr, None)
    for attr in ("_instances", "_retiring", "_starts", "_unproven", "_deletions"):
        monkeypatch.setattr(manager, attr, {})
    for attr in ("_camera_tasks", "_drain_instances"):
        monkeypatch.setattr(manager, attr, set())
    monkeypatch.setattr(manager, "_sync_revision", 0)
    monkeypatch.setattr(manager, "_sync_lock", asyncio.Lock())


@pytest.fixture(autouse=True)
def _fresh_archive_process_locks():
    """A contended asyncio lock belongs to the test's function-scoped loop.

    Dispatch/completion races bind these process-global registries to their
    loop. A later test reusing archive id 1 must get a new lock, rather than
    fail in an unrelated completion callback. Production has one owning loop;
    the test task sweep finishes the previous test before this one starts.
    """
    from backend.app.services import archive_write_scope

    archive_write_scope._archive_locks.clear()
    archive_write_scope._archive_file_locks.clear()


@pytest.fixture(autouse=True)
def _lock_order_is_strict():
    """The lock-order monitor raises in tests (WS-13 E1, spec BL2): a door that takes a
    lower lock class after a higher one is a red test, not a log line.

    ⚠️ Set by hand, not through ``monkeypatch``: requesting ``monkeypatch`` from an
    autouse fixture that sorts before ``_no_dialect_check_leaks`` would make every
    test's own monkeypatch outlive that guard's check."""
    from backend.app.core import lock_ledger

    previous = lock_ledger.STRICT
    lock_ledger.STRICT = True
    yield
    lock_ledger.STRICT = previous


@pytest.fixture(autouse=True)
def _current_credential_admission_bootstrap():
    """ASGI-less tests start admitted; a restore hold belongs to its own test.

    Reopen only the public admission switches, as lifespan would. Never clear
    owned work/transactions or manufacture a successful restore-drain proof.
    """
    from backend.app.core.auth_runtime import auth_runtime
    from backend.app.services.cloud_credentials import open_admission

    auth_runtime.open_admission()
    open_admission()


@pytest.fixture(autouse=True)
def _archive_media_admission_bootstrap():
    """Every test starts with archive media admission open, as lifespan startup leaves it (G10 C4).

    The lesson of the printer file runtime: a restore test closes admission for
    good, as production does until the restart, and every later test in the
    same process is then refused. Reopened the way lifespan does — with an
    operation still running it stays closed.
    """
    from backend.app.services.archive_media_runtime import archive_media_runtime

    if archive_media_runtime.closed:
        try:
            archive_media_runtime.reopen()
        except RuntimeError:
            pass


@pytest.fixture(autouse=True)
def _media_work_admission_bootstrap():
    """Every test starts with layer recording and video edits admitted, as lifespan startup leaves them.

    The same lesson as the fixtures around this one (G10 E, F): a restore test
    closes both for good, as production does until the restart, and a later test
    in the same process then captured no frame, or was refused an edit. The
    edit runtime reopens the way lifespan does — with a job still running it
    stays closed.
    """
    from backend.app.services import layer_timelapse
    from backend.app.services.encoder_slot import encoder_slot
    from backend.app.services.timelapse_editor import timelapse_edit_runtime

    layer_timelapse.reopen()
    # A test models a fresh process: no encoder is running and none is waiting to be reaped.
    layer_timelapse._pinned_sessions.clear()
    encoder_slot.reset()
    if timelapse_edit_runtime.closed:
        try:
            timelapse_edit_runtime.reopen()
        except RuntimeError:
            pass


@pytest.fixture(autouse=True)
def _slice_dispatch_admission_scope():
    """Keep the slice admission switch scoped to the test that changes it.

    Restore and shutdown close slicing until process exit. Pytest reuses that
    process across tests, so restore the switch after each test. Slice jobs
    and their tasks stay with their owners and the existing task cleanup.
    """
    from backend.app.services.slice_dispatch import slice_dispatch

    previous = slice_dispatch.open
    yield
    slice_dispatch.open = previous


@pytest.fixture(autouse=True)
def _folder_scan_admission_bootstrap():
    """Every test starts with folder scans admitted, as lifespan startup leaves them.

    A restore test closes them for good, as production does until the restart, and every scan test
    after it in the same process was refused with 503 -- which test that hit depended on the order
    the worker happened to run them in. With a scan still running they stay closed.
    """
    from backend.app.services import library_scan

    library_scan.open_admission()


@pytest.fixture(autouse=True)
def _printer_file_admission_bootstrap():
    """Every test starts with printer file admission open, as lifespan startup leaves it (G10 A).

    A restore test closes it for good, as production does until the restart, and
    every printer file test after it in the same process was refused as
    ``restoring``. Reopen the way lifespan does: with an operation still in
    flight it stays closed, so a leaked worker never gets a drain proof.
    """
    from backend.app.services.printer_file_lanes import printer_file_runtime

    if printer_file_runtime.closed:
        try:
            printer_file_runtime.reopen()
        except RuntimeError:
            pass


@pytest.fixture(autouse=True)
def _ha_discovery_pairs_row_released():
    """Every test starts with the relay storing its Home Assistant pairs still to sweep.

    A restore that replaced the database holds that row until the restart, on the process-wide
    relay; without this, whether a later test in the worker could store it depended on the order.
    """
    from backend.app.services.mqtt_relay import mqtt_relay

    mqtt_relay.hold_stale_scopes_row(False)


@pytest.fixture(autouse=True)
def _reset_spoolman_c047_runtime():
    """C047 part 2: the Spoolman source, activity, fence and delete runtimes are process memory.

    Every test starts with open gates, generation 0 and nothing open; a test that
    closes the delete or charge gate (a restore) never leaks it into the next one.
    """
    from backend.app.services import (
        spoolman_activity,
        spoolman_binding_fence,
        spoolman_delete,
        spoolman_source,
    )

    for reset in (spoolman_source, spoolman_activity, spoolman_binding_fence, spoolman_delete):
        reset.reset_for_tests()
    yield


@pytest.fixture
def spoolman_charge_admitted(monkeypatch):
    """A print's accounting tail admitted with a Spoolman snapshot (C047 S33) — for tests that drive
    ``report_usage`` / ``cleanup_tracking`` through patched settings and a patched client.

    The snapshot's mode follows the test's patched ``routes.settings.get_setting`` (unpatched: on);
    the client is whatever the test gave ``_get_spoolman_client_with_fallback``; the token is fixed.
    """
    from backend.app.services import spoolman_charge, spoolman_source

    async def _admit(label, db=None):
        from backend.app.api.routes import settings as settings_routes

        try:
            enabled = await settings_routes.get_setting(db, "spoolman_enabled")
        except Exception:  # noqa: BLE001 — an unpatched reader on no session: the mode is on
            enabled = "true"
        ownership = spoolman_source.register_charge(label)
        if ownership is None:
            return None
        return spoolman_charge.ChargeContext(
            ownership, str(enabled).strip().lower() == "true", "http://spoolman.test", "token-test"
        )

    monkeypatch.setattr(spoolman_charge, "admit", _admit)
    return "token-test"


@pytest.fixture(autouse=True)
async def _cancel_leaked_asyncio_tasks():
    """Cancel asyncio tasks that leaked past the test body.

    BamDude services spawn fire-and-forget tasks during normal operation —
    ``asyncio.create_task(archive_download_retry.retry_printer_archives(...))``
    in ``printer_manager.connect_printer``, background-dispatch verifiers,
    smart-plug snapshot loops, and so on. Most unit tests mock the outer
    service, but a handful exercise the real code path and schedule a
    task that finishes only after the test returns. Under pytest-asyncio's
    per-function loop the next test gets a fresh loop, and any aiosqlite
    / callback left behind fires against the closed loop — surfacing as
    ``PytestUnhandledThreadExceptionWarning: Event loop is closed``.

    Cancelling every pending task after the test body clears the queue
    before the loop dies. aiosqlite worker threads (separate from asyncio
    tasks) still occasionally slip past; the matching ``filterwarnings``
    entry in pyproject.toml swallows the residual noise.
    """
    yield
    pending = [t for t in asyncio.all_tasks() if not t.done() and t is not asyncio.current_task()]
    for task in pending:
        task.cancel()
    if pending:
        # return_exceptions so a task that raises during cancel doesn't
        # propagate and fail the test that already passed.
        await asyncio.gather(*pending, return_exceptions=True)


@pytest.fixture(autouse=True)
async def _library_preview_jobs_isolation():
    """The STEP thumbnail jobs singleton is function-scoped like the preview runtime ones (plan A1/A4): every test
    starts without one, and one a test started is stopped, with its proof, before the leaked-task sweep runs."""
    from backend.app.services import library_file_runtime, library_preview, library_preview_jobs as jobs_module

    previous = jobs_module.jobs
    previous_gate = library_preview.publication
    previous_writes = library_file_runtime.upload_writes
    jobs_module.jobs = None
    library_preview.publication = library_preview.PublicationGate()  # a restore test closes it for good
    isolated_writes = library_file_runtime.UploadWriteOwner()
    library_file_runtime.upload_writes = isolated_writes
    yield
    started = jobs_module.jobs
    if started is not None and started is not previous:
        await started.stop("shutdown")
    jobs_module.jobs = previous
    library_preview.publication = previous_gate
    # Clean this fixture's real owner, not a scenario's deliberately refusing
    # replacement or short-deadline stub (which that test owns and joins).
    assert await isolated_writes.quiesce(2), "upload syscall still running after test cleanup"
    library_file_runtime.upload_writes = previous_writes


_ADMIN_PASSWORD_HASHES: dict = {}


def _test_admin_password_hash(hasher) -> str:
    """The seeded admin's password hash, computed once per process and per hasher.

    Hashing is deliberately slow (~30 ms), and every client fixture seeded the same
    password. Keyed by the hashing function itself, so a test that patches
    ``get_password_hash`` still gets a hash from its own patched function.
    """
    digest = _ADMIN_PASSWORD_HASHES.get(hasher)
    if digest is None:
        digest = _ADMIN_PASSWORD_HASHES[hasher] = hasher("Test_AdminPass1!")
    return digest


@asynccontextmanager
async def _build_client(test_engine, *, commit: bool) -> AsyncGenerator[AsyncClient, None]:
    """Shared body of ``async_client`` and ``committing_client``.

    The two differ only in whether the ``get_db`` override commits; everything
    else — the patched module-level session makers, the seeded groups and admin,
    the authenticated client, the engine disposal — is identical. Read the two
    fixtures below for which one a test wants.
    """
    from contextlib import asynccontextmanager

    from starlette.requests import HTTPConnection

    from backend.app.core.database import async_session, enter_before_response, get_db
    from backend.app.main import app

    # Create a new session maker for the test engine
    test_async_session = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)

    @asynccontextmanager
    async def request_session():
        async with test_async_session() as session:
            if not commit:
                yield session
                return
            # Mirror production ``core/database.py::get_db``: commit once the
            # handler has returned, roll back on anything that escapes it
            # (BaseException, so a cancelled request rolls back too).
            try:
                yield session
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    async def override_get_db(connection: HTTPConnection):
        # Left before the response is sent, exactly as production's ``get_db`` is --
        # an override that exits after it would hide that order from every test.
        return await enter_before_response(connection, request_session())

    app.dependency_overrides[get_db] = override_get_db

    # Mock init_printer_connections to prevent MQTT connection attempts during tests
    async def mock_init_printer_connections(db):
        pass  # No-op - don't connect to real printers

    # Also patch the module-level async_session used by services, auth, and middleware
    with (
        patch("backend.app.core.database.async_session", test_async_session),
        patch("backend.app.core.auth.async_session", test_async_session),
        patch("backend.app.services.long_lived_tokens.async_session", test_async_session),
        patch("backend.app.main.async_session", test_async_session),
        patch("backend.app.main.init_printer_connections", mock_init_printer_connections),
    ):
        # Seed default groups for tests that need them
        from backend.app.migrations.m001_bamdude_baseline import _seed_default_groups

        await _seed_default_groups(test_async_session)

        # Seed an admin user so the setup-gate middleware lets requests through
        # and log them in so each request carries a valid JWT by default.
        # Tests that want to exercise unauthenticated behavior can clear
        # `client.headers['Authorization']` or build their own AsyncClient.
        from sqlalchemy import select

        from backend.app.core.auth import get_password_hash
        from backend.app.core.auth_lifetime import VerifiedOutcome, capture_account, stage_session
        from backend.app.core.auth_runtime import auth_runtime
        from backend.app.main import invalidate_setup_gate_cache
        from backend.app.models.group import Group
        from backend.app.models.user import User

        auth_runtime.open_admission()
        async with test_async_session() as setup_db:
            admin = User(
                username="test_admin",
                password_hash=_test_admin_password_hash(get_password_hash),
                role="admin",
                is_active=True,
            )
            admin_group = (
                await setup_db.execute(select(Group).where(Group.name == "Administrators"))
            ).scalar_one_or_none()
            if admin_group is not None:
                admin.groups.append(admin_group)
            setup_db.add(admin)
            await setup_db.flush()
            issued = await stage_session(
                setup_db,
                VerifiedOutcome(capture_account(admin), "local"),
                remember_me=False,
                remote=False,
                issue_refresh=False,
            )
            await setup_db.commit()
            admin_token = issued.access_token

        invalidate_setup_gate_cache()

        try:
            async with AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
                headers={"Authorization": f"Bearer {admin_token}"},
            ) as client:
                yield client
        finally:
            # This transport omits lifespan. Drain the real live SQL/media/WS
            # owner before removing its database factory or disposing engines.
            # Clearing registries would hide a leaked viewer/resource lease.
            from backend.app.services.live_authority import live_authority

            assert await live_authority.shutdown(timeout=2), "Live transport cleanup did not drain"

        # The app lifespan called init_db() which used the module-level engine
        # (not the test engine), creating aiosqlite connections. Dispose those
        # connections so their background threads finish before the event loop closes.
        from backend.app.core.database import engine as real_engine

        await real_engine.dispose()

    app.dependency_overrides.clear()


@pytest.fixture
async def async_client(test_engine, db_session) -> AsyncGenerator[AsyncClient, None]:
    """Create an async test client. Its ``get_db`` override does NOT commit.

    Fine for the handlers written against it: every route module predating the
    2026-09-02 orders redesign calls ``db.commit()`` itself, so the write is
    durable before the request ends. A handler that only flushes needs
    ``committing_client`` instead. Hundreds of tests use this fixture; do not
    change its semantics without running the whole suite.
    """
    async with _build_client(test_engine, commit=False) as client:
        yield client


@pytest.fixture
async def committing_client(test_engine, db_session) -> AsyncGenerator[AsyncClient, None]:
    """``async_client`` with a ``get_db`` override that commits, as production does.

    The two coexist because the codebase holds two conventions at once. Legacy
    route modules commit inside the handler, and ``async_client``'s override —
    which only yields a session and closes it — is enough for them. Route
    modules written for the orders redesign (customers, and projects from Task
    10 on) deliberately never commit: production's ``core/database.py::get_db``
    commits after the response, which is the single place a request's work is
    made durable or rolled back. Under ``async_client`` such a handler's flush
    is discarded when the session closes, so a POST followed by a GET returns
    404 and the test lies about a route that works in production. Use this
    fixture for those; use ``async_client`` for everything else. Making
    ``async_client`` itself commit is the better end state but is a whole-suite
    change, deferred to Task 11.
    """
    async with _build_client(test_engine, commit=True) as client:
        yield client


# ============================================================================
# Mock External Services
# ============================================================================


@pytest.fixture
def mock_tasmota_service():
    """Mock the Tasmota service for smart plug tests."""
    # Patch every module that holds its own reference. `smart_plug_manager` is
    # one of them and is now the single resolver both the API and automation go
    # through, so leaving it out means the route gets the real service back.
    with (
        patch("backend.app.services.tasmota.tasmota_service") as mock,
        patch("backend.app.api.routes.smart_plugs.tasmota_service") as mock2,
        patch("backend.app.services.smart_plug_manager.tasmota_service", new=mock),
    ):
        mock.turn_on = AsyncMock(return_value=True)
        mock.turn_off = AsyncMock(return_value=True)
        mock.toggle = AsyncMock(return_value=True)
        mock.get_status = AsyncMock(return_value={"state": "ON", "reachable": True, "device_name": "Test Plug"})
        mock.get_energy = AsyncMock(
            return_value={
                "power": 150.5,
                "voltage": 120.0,
                "current": 1.25,
                "today": 2.5,
                "total": 100.0,
                "factor": 0.95,
            }
        )
        mock.test_connection = AsyncMock(return_value={"success": True, "state": "ON", "device_name": "Test Plug"})
        # Copy mocks to second patch target
        mock2.turn_on = mock.turn_on
        mock2.turn_off = mock.turn_off
        mock2.toggle = mock.toggle
        mock2.get_status = mock.get_status
        mock2.get_energy = mock.get_energy
        mock2.test_connection = mock.test_connection
        yield mock


@pytest.fixture
def mock_homeassistant_service():
    """Mock the Home Assistant service for smart plug tests."""
    # See mock_tasmota_service for why smart_plug_manager is patched too.
    with (
        patch("backend.app.services.homeassistant.homeassistant_service") as mock,
        patch("backend.app.api.routes.smart_plugs.homeassistant_service") as mock2,
        patch("backend.app.services.smart_plug_manager.homeassistant_service", new=mock),
    ):
        mock.turn_on = AsyncMock(return_value=True)
        mock.turn_off = AsyncMock(return_value=True)
        mock.toggle = AsyncMock(return_value=True)
        mock.get_status = AsyncMock(return_value={"state": "ON", "reachable": True, "device_name": "Test HA Entity"})
        mock.get_energy = AsyncMock(return_value=None)  # Most HA entities don't have power monitoring
        mock.test_connection = AsyncMock(return_value={"success": True, "message": "API running", "error": None})
        mock.list_entities = AsyncMock(
            return_value=[
                {
                    "entity_id": "switch.printer_plug",
                    "friendly_name": "Printer Plug",
                    "state": "on",
                    "domain": "switch",
                },
                {"entity_id": "switch.test", "friendly_name": "Test Switch", "state": "off", "domain": "switch"},
            ]
        )
        mock.configure = MagicMock()
        # Copy mocks to second patch target
        mock2.turn_on = mock.turn_on
        mock2.turn_off = mock.turn_off
        mock2.toggle = mock.toggle
        mock2.get_status = mock.get_status
        mock2.get_energy = mock.get_energy
        mock2.test_connection = mock.test_connection
        mock2.list_entities = mock.list_entities
        mock2.configure = mock.configure
        yield mock


@pytest.fixture
def mock_mqtt_client():
    """Mock the MQTT client for printer communication tests."""
    with patch("backend.app.services.bambu_mqtt.BambuMQTTClient") as mock:
        instance = MagicMock()
        instance.state = MagicMock(connected=True, state="IDLE", progress=0, temperatures={"nozzle": 25, "bed": 25})
        instance.connect = MagicMock()
        instance.disconnect = MagicMock()
        mock.return_value = instance
        yield mock


@pytest.fixture
def mock_mqtt_smart_plug_service():
    """Mock the MQTT smart plug service for MQTT plug tests."""
    # The routes subscribe through it; the live read (``plug_control.read_live``) reads through it.
    with (
        patch("backend.app.api.routes.smart_plugs.mqtt_relay") as mock,
        patch("backend.app.services.plug_control.mqtt_relay", mock),
    ):
        # Create a mock smart_plug_service
        mock_service = MagicMock()
        mock_service.is_configured = MagicMock(return_value=True)
        mock_service.has_broker_settings = MagicMock(return_value=True)
        mock_service.configure = AsyncMock(return_value=True)
        mock_service.subscribe = MagicMock()
        mock_service.unsubscribe = MagicMock()
        mock_service.get_plug_data = MagicMock(return_value=None)
        mock_service.is_reachable = MagicMock(return_value=False)

        mock.smart_plug_service = mock_service
        yield mock


@pytest.fixture
def mock_ftp_client():
    """Mock the FTP client for file transfer tests."""
    with (
        patch("backend.app.services.bambu_ftp.download_file_async") as download_mock,
        patch("backend.app.services.bambu_ftp.list_files_async") as list_mock,
    ):
        download_mock.return_value = True
        list_mock.return_value = []
        yield {"download": download_mock, "list": list_mock}


@pytest.fixture
def mock_httpx_client():
    """Mock httpx for webhook/notification HTTP calls."""
    with patch("httpx.AsyncClient") as mock_class:
        mock_instance = AsyncMock()
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = "OK"
        mock_response.json.return_value = {}

        mock_instance.get = AsyncMock(return_value=mock_response)
        mock_instance.post = AsyncMock(return_value=mock_response)
        mock_instance.__aenter__ = AsyncMock(return_value=mock_instance)
        mock_instance.__aexit__ = AsyncMock()

        mock_class.return_value = mock_instance
        yield mock_instance


@pytest.fixture
def mock_printer_manager():
    """Mock the printer manager for status checks."""
    with patch("backend.app.services.printer_manager.printer_manager") as mock:
        mock.get_status = MagicMock(
            return_value=MagicMock(
                connected=True,
                state="IDLE",
                progress=0,
                temperatures={"nozzle": 25, "bed": 25, "chamber": 25},
                raw_data={},
            )
        )
        mock.mark_printer_offline = MagicMock()
        yield mock


# ============================================================================
# Factory Fixtures for Test Data
# ============================================================================


@pytest.fixture
def smart_plug_factory(db_session):
    """Factory to create test smart plugs."""

    async def _create_plug(**kwargs):
        from backend.app.models.smart_plug import SmartPlug

        # Determine defaults based on plug_type
        plug_type = kwargs.get("plug_type", "tasmota")

        defaults = {
            "name": "Test Plug",
            "plug_type": plug_type,
            "enabled": True,
            "auto_on": True,
            "auto_off": True,
            "off_delay_mode": "time",
            "off_delay_minutes": 5,
            "off_temp_threshold": 70,
            "schedule_enabled": False,
            "power_alert_enabled": False,
        }

        # Set required fields based on plug_type
        if plug_type == "homeassistant":
            defaults["ha_entity_id"] = "switch.test"
            defaults["ip_address"] = None
        elif plug_type == "rest":
            defaults["ip_address"] = None
            defaults["ha_entity_id"] = None
            defaults["rest_on_url"] = kwargs.get("rest_on_url", "http://192.168.1.50:8080/api/plug/on")
            defaults["rest_off_url"] = kwargs.get("rest_off_url", "http://192.168.1.50:8080/api/plug/off")
            defaults["rest_method"] = kwargs.get("rest_method", "POST")
        elif plug_type == "mqtt":
            # Legacy fields (for backward compatibility tests)
            defaults["mqtt_topic"] = kwargs.get("mqtt_topic", "test/topic")
            defaults["mqtt_multiplier"] = kwargs.get("mqtt_multiplier", 1.0)
            # New separate topic/path/multiplier fields
            defaults["mqtt_power_topic"] = kwargs.get("mqtt_power_topic")
            defaults["mqtt_power_path"] = kwargs.get("mqtt_power_path", "power")
            defaults["mqtt_power_multiplier"] = kwargs.get("mqtt_power_multiplier", 1.0)
            defaults["mqtt_energy_topic"] = kwargs.get("mqtt_energy_topic")
            defaults["mqtt_energy_path"] = kwargs.get("mqtt_energy_path")
            defaults["mqtt_energy_multiplier"] = kwargs.get("mqtt_energy_multiplier", 1.0)
            defaults["mqtt_state_topic"] = kwargs.get("mqtt_state_topic")
            defaults["mqtt_state_path"] = kwargs.get("mqtt_state_path")
            defaults["mqtt_state_on_value"] = kwargs.get("mqtt_state_on_value")
            defaults["ip_address"] = None
            defaults["ha_entity_id"] = None
        else:
            defaults["ip_address"] = "192.168.1.100"
            defaults["ha_entity_id"] = None

        defaults.update(kwargs)

        plug = SmartPlug(**defaults)
        db_session.add(plug)
        await db_session.commit()
        await db_session.refresh(plug)
        return plug

    return _create_plug


@pytest.fixture
def printer_factory(db_session):
    """Factory to create test printers."""
    _counter = [0]  # Use list to allow mutation in nested function

    async def _create_printer(**kwargs):
        from backend.app.models.printer import Printer

        _counter[0] += 1
        counter = _counter[0]

        defaults = {
            "name": "Test Printer",
            "serial_number": f"00M09A{counter:09d}",  # Unique serial per printer
            "ip_address": f"192.168.1.{100 + counter}",  # Unique IP per printer
            "access_code": "12345678",
            "is_active": True,
            "auto_archive": True,
            "model": "X1C",
        }
        defaults.update(kwargs)

        printer = Printer(**defaults)
        db_session.add(printer)
        await db_session.commit()
        await db_session.refresh(printer)
        return printer

    return _create_printer


@pytest.fixture
def notification_provider_factory(db_session):
    """Factory to create test notification providers."""

    async def _create_provider(**kwargs):
        from backend.app.models.notification import PROVIDER_EVENT_DEFAULTS, NotificationProvider

        config = kwargs.pop("config", {"server": "https://ntfy.sh", "topic": "test-topic"})
        if isinstance(config, dict):
            config = json.dumps(config)

        # The factory keeps accepting per-event ``on_*`` booleans (the shape
        # every test has always used) and folds them into the m157 JSON
        # subscription list. Baseline: print start/complete/failed/stopped on,
        # everything else off — the factory's historical defaults, kept so no
        # test's expectations move.
        events = dict.fromkeys(PROVIDER_EVENT_DEFAULTS, False)
        for field in ("on_print_start", "on_print_complete", "on_print_failed", "on_print_stopped"):
            events[field] = True
        for field in list(kwargs):
            if field in PROVIDER_EVENT_DEFAULTS:
                events[field] = bool(kwargs.pop(field))

        defaults = {
            "name": "Test Provider",
            "provider_type": "ntfy",
            "enabled": True,
            "config": config,
            "subscribed_events": sorted(f for f, v in events.items() if v),
            "quiet_hours_enabled": False,
            "daily_digest_enabled": False,
        }
        defaults.update(kwargs)

        provider = NotificationProvider(**defaults)
        db_session.add(provider)
        await db_session.commit()
        await db_session.refresh(provider)
        return provider

    return _create_provider


@pytest.fixture
def archive_factory(db_session):
    """Factory to create test archives."""

    async def _create_archive(printer_id: int, **kwargs):
        from backend.app.models.archive import PrintArchive

        defaults = {
            "printer_id": printer_id,
            "filename": "test_print.gcode.3mf",
            "print_name": "Test Print",
            "file_path": "archives/test/test_print.gcode.3mf",
            "file_size": 1024000,
            "status": "completed",
            "filament_type": "PLA",
            "filament_used_grams": 50.0,
            "print_time_seconds": 3600,
        }
        defaults.update(kwargs)

        archive = PrintArchive(**defaults)
        db_session.add(archive)
        await db_session.commit()
        await db_session.refresh(archive)
        return archive

    return _create_archive


# ============================================================================
# Sample Data Fixtures
# ============================================================================


@pytest.fixture
def sample_mqtt_print_start():
    """Sample MQTT message for print start."""
    return {
        "print": {
            "command": "project_file",
            "param": "/sdcard/test.gcode.3mf",
            "subtask_name": "test_print",
            "gcode_state": "RUNNING",
            "mc_percent": 0,
        }
    }


@pytest.fixture
def sample_mqtt_print_complete():
    """Sample MQTT message for print complete."""
    return {
        "print": {
            "gcode_state": "FINISH",
            "mc_percent": 100,
            "subtask_name": "test_print",
        }
    }


@pytest.fixture
def sample_printer_status():
    """Sample printer status data."""
    return {
        "connected": True,
        "state": "IDLE",
        "progress": 0,
        "layer_num": 0,
        "total_layers": 0,
        "temperatures": {
            "nozzle": 25.0,
            "bed": 25.0,
            "chamber": 25.0,
        },
        "remaining_time": 0,
        "filename": None,
    }


# ============================================================================
# Log Capture Fixtures for Error Detection
# ============================================================================


class LogCapture(logging.Handler):
    """Handler that captures log records for testing."""

    def __init__(self):
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord):
        self.records.append(record)

    def clear(self):
        self.records.clear()

    def get_errors(self) -> list[logging.LogRecord]:
        """Get all ERROR and CRITICAL level records."""
        return [r for r in self.records if r.levelno >= logging.ERROR]

    def get_warnings(self) -> list[logging.LogRecord]:
        """Get all WARNING level records."""
        return [r for r in self.records if r.levelno == logging.WARNING]

    def has_errors(self) -> bool:
        """Check if any errors were logged."""
        return len(self.get_errors()) > 0

    def format_errors(self) -> str:
        """Format all errors as a string for assertion messages."""
        errors = self.get_errors()
        if not errors:
            return "No errors"
        formatter = logging.Formatter("%(name)s - %(levelname)s - %(message)s")
        return "\n".join(formatter.format(r) for r in errors)


@pytest.fixture
def capture_logs():
    """Fixture that captures log output during a test.

    Usage:
        def test_something(capture_logs):
            # Do something that might log errors
            some_function()

            # Check no errors were logged
            assert not capture_logs.has_errors(), capture_logs.format_errors()
    """
    handler = LogCapture()
    handler.setLevel(logging.DEBUG)

    # Attach to root logger to capture all logs
    root_logger = logging.getLogger()
    root_logger.addHandler(handler)

    yield handler

    root_logger.removeHandler(handler)


@pytest.fixture
def assert_no_log_errors(capture_logs):
    """Fixture that automatically asserts no errors were logged.

    Usage:
        def test_something(assert_no_log_errors):
            # If any ERROR logs occur during this test, it will fail
            some_function()
    """
    yield capture_logs

    errors = capture_logs.get_errors()
    if errors:
        pytest.fail(f"Unexpected log errors:\n{capture_logs.format_errors()}")


@pytest.fixture
async def raw_gcode_source(db_session, tmp_path):
    """A real raw source for tests about claim bookkeeping, independent of 3MF routing."""
    from backend.app.models.library import LibraryFile

    path = tmp_path / "claim.gcode"
    path.write_text("; synthetic raw G-code\n", encoding="utf-8")
    source = LibraryFile(filename=path.name, file_path=str(path), file_type="gcode", file_size=path.stat().st_size)
    db_session.add(source)
    await db_session.commit()
    return source


@pytest.fixture
def a_direct_capture():
    """Take the capture a direct print takes before it claims a printer (m173).

    ``queue_batch.claim_printer_for_direct_print`` refuses ``origin="direct"``
    without one: BamDude captures what it sends (queue-source-spool spec S1), and
    only the external claim — a print it never sent — has nothing to snapshot. A
    test that only cares about the claim's bookkeeping still has to hand it a real
    receipt, and this is that one line.

    A **factory**, not a value: a receipt may be published once, so a test that
    claims two printers needs two captures.

    ⚠️ The source is named at the call and has no default. This used to fall back to
    ``raw_gcode_source``, which made the fixture dependency materialise that row for
    every test that took a capture — including the three that capture a file of
    their own, where it left a library row nothing referenced.
    """
    from backend.app.services.queue_source_capture import capture_staged, plan_capture

    async def capture(source=None, *, archive=None):
        return await capture_staged(plan_capture(archive=archive, library_file=source))

    return capture


@pytest.fixture(autouse=True)
def inprocess_library_worker():
    """ASGI tests omit lifespan; supply the file-worker port in process."""
    from backend.app.library_file_service import _walk
    from backend.app.services import library_file_runtime
    from backend.app.services.library_file_preparation import hash_file, prepare_file

    class TestWorker:
        # The doors' readiness check reads these flags of the module runtime (library_file_runtime).
        ready, closed = True, False

        def __init__(self):
            self.walks = {}

        def health(self):
            return {"state": "unavailable", "reason": "test_adapter"}

        async def prepare(self, path, *, root, filename=None):
            return await asyncio.to_thread(prepare_file, path, root=root, display_filename=filename)

        async def hash(self, path, *, root):
            return await asyncio.to_thread(hash_file, path, root=root)

        async def walk_start(self, root, show_hidden, exclude=None):
            token = uuid.uuid4().hex
            self.walks[token] = _walk(root, show_hidden, str(exclude) if exclude else None)
            return token

        async def walk_next(self, root, token):
            def page():
                entries = []
                for _ in range(32):
                    try:
                        entries.append(next(self.walks[token]))
                    except StopIteration:
                        return {"entries": entries, "done": True}
                return {"entries": entries, "done": False}

            result = await asyncio.to_thread(page)
            if result["done"]:
                self.walks.pop(token)
            return result

        async def walk_end(self, root, token):
            self.walks.pop(token, None)

        async def present(self, root, paths):
            return await asyncio.to_thread(lambda: [Path(path).exists() for path in paths])

    from backend.app.services import local_worker_broker

    previous = library_file_runtime.runtime
    # What a start remembered (library file service, broker) never leaks from one test into the next.
    remembered = library_file_runtime._start_failure, local_worker_broker._start_failure
    library_file_runtime.runtime = TestWorker()
    library_file_runtime._start_failure = local_worker_broker._start_failure = None
    try:
        yield
    finally:
        library_file_runtime.runtime = previous
        library_file_runtime._start_failure, local_worker_broker._start_failure = remembered


@pytest.fixture
async def library_worker(tmp_path, inprocess_library_worker):
    """Exercise scan/ingest integration against the real local worker process."""
    from backend.app.services import library_file_runtime
    from backend.app.services.library_file_runtime import LibraryFileRuntime
    from backend.app.services.local_worker_broker import LocalWorkerBroker

    broker = LocalWorkerBroker(tmp_path / ".cache" / "preview-service")
    await broker.start()
    runtime = LibraryFileRuntime(tmp_path, broker)
    library_file_runtime.runtime = runtime
    try:
        await runtime.start()
        yield runtime
    finally:
        library_file_runtime.runtime = None
        await runtime.stop()
        await broker.stop()


# The requires_cad lane: named skip without the STEP-preview bundle, failure under BAMDUDE_REQUIRE_CAD=1 (A1).
from backend.tests.cad_lane import pytest_configure, pytest_runtest_setup  # noqa: E402, F401


def pytest_sessionfinish(session, exitstatus):
    """Drop the PostgreSQL test schemas this process built (``pg_test_schema``) and stop its bundled cluster
    (``embedded_pg_cluster``); none built or started, nothing to do."""
    from backend.tests import embedded_pg_cluster, pg_test_schema

    pg_test_schema.drop_created_schemas()
    embedded_pg_cluster.stop_cluster()
