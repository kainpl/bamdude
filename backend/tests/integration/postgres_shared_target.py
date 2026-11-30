"""The PostgreSQL database a test process works on, from the declared scratch one (``TEST_POSTGRES_URL``).

Every module that wipes or migrates that database imports ``_postgres_target`` and asks ``worker_url()`` (the scenario
module's ``_pg_url``) for the URL. Under xdist each worker creates a database of its own next to the declared one
(``<name>_gw0``…) and drops it after, so the workers run side by side. A role that may not create databases shares the
declared one, a worker at a time, under a file lock held for the worker's session; a worker waiting on it counts the
wait in its first test's timeout, so that fallback suits a serial run better than ``-n``.

The lock alone, for the whole session, was the rule before: with ``-n 2`` the waiting worker's first test ran past the
per-test timeout, the thread timeout ended the process, and the next worker started waiting — ten "worker crashed"
failures that were never the tests' (2026-11-30).
"""

import asyncio
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

import pytest

# The database this worker was given; None: the declared one.
_WORKER_URL: str | None = None


def worker_url() -> str | None:
    """This worker's database (``_postgres_target``), else the declared one; None when none is declared."""
    return _WORKER_URL or os.environ.get("TEST_POSTGRES_URL")


@contextmanager
def declared_database_lock(url: str) -> Iterator[None]:
    from filelock import FileLock

    digest = sha256(url.encode("utf-8")).hexdigest()[:16]
    lock = FileLock(str(Path(tempfile.gettempdir()) / f"bamdude-postgres-scenarios-{digest}.lock"))
    with lock.acquire(timeout=1_200):
        yield


def _admin_sql(url: str, *statements: str) -> None:
    import asyncpg

    async def go():
        conn = await asyncpg.connect(url, timeout=20)
        try:
            for statement in statements:
                await conn.execute(statement)
        finally:
            await conn.close()

    asyncio.run(go())


@pytest.fixture(scope="session", autouse=True)
def _postgres_target():
    """Each xdist worker on a database of its own; without xdist, the declared database itself."""
    global _WORKER_URL
    url = os.environ.get("TEST_POSTGRES_URL")
    worker = os.environ.get("PYTEST_XDIST_WORKER")
    # Each module that imports the fixture registers it anew; the first one in the session made the database.
    if not url or not worker or _WORKER_URL is not None:
        yield
        return

    import asyncpg
    from sqlalchemy.engine import make_url

    declared = make_url(url)
    name = f"{declared.database}_{worker}"
    try:
        _admin_sql(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)', f'CREATE DATABASE "{name}"')
    except asyncpg.exceptions.InsufficientPrivilegeError:
        with declared_database_lock(url):
            yield
        return
    _WORKER_URL = declared.set(database=name).render_as_string(hide_password=False)
    try:
        yield
    finally:
        _WORKER_URL = None
        _admin_sql(url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
