"""A BamDude 3.0.1 ``bambuddy.db`` takes the place of an EMPTY ``bamdude.db`` only.

The startup rename used to unlink whatever ``bamdude.db`` was there before it
moved the 3.0.1 file in. That covers the case it was written for (the engine
connected first and left an empty file), but a ``bamdude.db`` with data — a
later install, a restore, a copy put back — was deleted with everything in it,
and its ``-wal`` was left to sit beside a different database. Now a database
with any table wins, both files stay, and the log names the one not in use.
"""

import logging
import sqlite3

from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.migrations import _adopt_bamdude_301_database

LOGGER = "backend.app.migrations"


def _sqlite_with(path, table: str, value: str) -> None:
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(f"CREATE TABLE {table} (name TEXT)")
        conn.execute(f"INSERT INTO {table} VALUES (?)", (value,))
        conn.commit()
    finally:
        conn.close()


def _rows(path, table: str) -> list[tuple]:
    conn = sqlite3.connect(str(path))
    try:
        return conn.execute(f"SELECT name FROM {table}").fetchall()
    finally:
        conn.close()


async def _adopt(tmp_path) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'bamdude.db').as_posix()}")
    try:
        await _adopt_bamdude_301_database(tmp_path, engine)
    finally:
        await engine.dispose()


async def test_a_301_file_replaces_the_empty_file_the_engine_left(tmp_path):
    legacy = tmp_path / "bambuddy.db"
    _sqlite_with(legacy, "telegram_chats", "ours")
    (tmp_path / "bamdude.db").write_bytes(b"")
    (tmp_path / "bamdude.db-wal").write_bytes(b"")

    await _adopt(tmp_path)

    assert not legacy.exists()
    assert _rows(tmp_path / "bamdude.db", "telegram_chats") == [("ours",)]


async def test_a_301_file_is_renamed_when_no_bamdude_db_exists(tmp_path):
    _sqlite_with(tmp_path / "bambuddy.db", "telegram_chats", "ours")

    await _adopt(tmp_path)

    assert _rows(tmp_path / "bamdude.db", "telegram_chats") == [("ours",)]


async def test_a_bamdude_db_holding_data_is_never_replaced(tmp_path, caplog):
    legacy = tmp_path / "bambuddy.db"
    _sqlite_with(legacy, "telegram_chats", "old 3.0.1")
    current = tmp_path / "bamdude.db"
    _sqlite_with(current, "printers", "current farm")

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        await _adopt(tmp_path)
        await _adopt(tmp_path)

    assert _rows(current, "printers") == [("current farm",)], "the live database was replaced"
    assert _rows(legacy, "telegram_chats") == [("old 3.0.1",)], "the 3.0.1 file was consumed"
    notices = [r.getMessage() for r in caplog.records if r.name == LOGGER]
    assert len(notices) == 2, "every start names the file that is not in use"
    assert str(legacy) in notices[0] and "already holds data" in notices[0]


async def test_an_unreadable_bamdude_db_is_not_called_empty(tmp_path):
    _sqlite_with(tmp_path / "bambuddy.db", "telegram_chats", "ours")
    current = tmp_path / "bamdude.db"
    current.write_bytes(b"not a database, but somebody's file" * 200)

    await _adopt(tmp_path)

    assert current.read_bytes().startswith(b"not a database")
    assert (tmp_path / "bambuddy.db").exists()


async def test_an_upstream_bambuddy_file_is_not_touched(tmp_path):
    legacy = tmp_path / "bambuddy.db"
    _sqlite_with(legacy, "printers", "upstream")

    await _adopt(tmp_path)

    assert legacy.exists()
    assert not (tmp_path / "bamdude.db").exists()
