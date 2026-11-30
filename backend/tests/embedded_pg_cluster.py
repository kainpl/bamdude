"""One bundled PostgreSQL cluster per test process, and a database of its own for every test.

The embedded-PostgreSQL twins (``integration/test_printer_status_batch_postgres.test_engine``, imported by fifteen
modules) ran initdb, started the server, built the schema and stopped the server for every test: 2.6 s a test on CI
(167 tests, 431 s, 2026-11-30). Here a process starts its cluster the first time a test asks and builds a template
once: a copy of the cluster's own database (with the extensions ``ep.start`` gives it) and ``create_all`` in its
``public`` schema. Each test gets ``CREATE DATABASE … TEMPLATE`` of it — the same ``public`` schema a fresh cluster had
— and the database is dropped after the test. A model shape that changed since (``schema_image.metadata_shape``) gets
a new template. The cluster stops and its directory goes when the session ends (``conftest.pytest_sessionfinish``).

Tests of the cluster's own life (``test_embedded_postgres_live`` and the modules that start one themselves) keep a
cluster of their own: what they test is the start, the stop and the files.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import socket
import tempfile
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.core.config import settings
from backend.app.core.database import Base, import_all_models
from backend.app.services import embedded_postgres as ep
from backend.tests.schema_image import metadata_shape

PASSWORD = "live-test-password"
TEMPLATE = "bamdude_test_template"

# The process's cluster: its directory, port and the model shape its template was built for.
_CLUSTER: dict = {}


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _values() -> dict:
    if "root" not in _CLUSTER:
        # Short, as an install root is: initdb's socket and lock paths are long enough under a deep tmp_path.
        root = Path(tempfile.mkdtemp(prefix="bdpg"))
        password_file = root / "password"
        password_file.write_text(PASSWORD + "\n", encoding="utf-8")
        _CLUSTER.update(root=root, port=_free_port(), password_file=password_file)
    root = _CLUSTER["root"]
    return {
        "embedded_postgres": True,
        "embedded_pg_data_dir": root / "pgdata" / ep.bundled_major(),
        "embedded_pg_password_file": _CLUSTER["password_file"],
        "embedded_pg_port": _CLUSTER["port"],
        "embedded_pg_max_connections": 120,
    }


def _url(database: str) -> URL:
    return URL.create(
        "postgresql+asyncpg",
        username=ep.PG_USER,
        password=PASSWORD,
        host=ep.PG_HOST,
        port=_CLUSTER["port"],
        database=database,
    )


async def database_for_test(monkeypatch) -> tuple[URL, str]:
    """A new database, just as a fresh cluster's own with ``create_all``; its URL and name (``drop_database``)."""
    # PostgreSQL refuses to initdb as root - its rule, not ours (see test_embedded_postgres_live.live_settings).
    if getattr(os, "geteuid", lambda: -1)() == 0:
        pytest.skip("running as root: initdb refuses, and the bundled server is not a container option")
    for name, value in _values().items():
        monkeypatch.setattr(settings, name, value)
    if not await ep.is_running():
        await ep.start()
        _CLUSTER.pop("shape", None)
    import_all_models()
    shape = metadata_shape()
    if _CLUSTER.get("shape") != shape:
        await ep._psql(f'DROP DATABASE IF EXISTS "{TEMPLATE}" WITH (FORCE)')
        await ep._psql(f'CREATE DATABASE "{TEMPLATE}" TEMPLATE "{ep.PG_DATABASE}"')
        engine = create_async_engine(_url(TEMPLATE))
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
        finally:
            await engine.dispose()
        _CLUSTER["shape"] = shape
    name = "test_" + uuid4().hex
    await ep._psql(f'CREATE DATABASE "{name}" TEMPLATE "{TEMPLATE}"')
    return _url(name), name


async def drop_database(name: str) -> None:
    await ep._psql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def stop_cluster() -> None:
    """Stop the process's cluster and remove its directory (pytest_sessionfinish); nothing when none was started."""
    if "root" not in _CLUSTER:
        return
    root = _CLUSTER["root"]
    saved = {name: getattr(settings, name) for name in _values()}
    try:
        for name, value in _values().items():
            setattr(settings, name, value)
        asyncio.run(ep.stop())
    finally:
        for name, value in saved.items():
            setattr(settings, name, value)
        _CLUSTER.clear()
        shutil.rmtree(root, ignore_errors=True)
