"""One xdist worker at a time on the declared scratch PostgreSQL (``TEST_POSTGRES_URL``).

A module that wipes or migrates the declared database itself imports ``_serialize_shared_postgres_target``: the
session fixture holds a file lock named after the URL for the worker's whole session, so two workers never wipe the
same database at once. The scenario module does not need it — each of its workers gets a database of its own
(``test_postgres_scenarios._postgres_target``) — and uses ``declared_database_lock`` only where the role may not
create one.
"""

import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

import pytest


@contextmanager
def declared_database_lock(url: str) -> Iterator[None]:
    from filelock import FileLock

    digest = sha256(url.encode("utf-8")).hexdigest()[:16]
    lock = FileLock(str(Path(tempfile.gettempdir()) / f"bamdude-postgres-scenarios-{digest}.lock"))
    with lock.acquire(timeout=1_200):
        yield


@pytest.fixture(scope="session", autouse=True)
def _serialize_shared_postgres_target():
    """Keep xdist workers from wiping the same declared scratch DB at once."""
    url = os.environ.get("TEST_POSTGRES_URL")
    if not url or not os.environ.get("PYTEST_XDIST_WORKER"):
        yield
        return
    with declared_database_lock(url):
        yield
