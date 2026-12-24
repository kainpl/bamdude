"""m322 widens the archive's filament columns on PostgreSQL and touches nothing on SQLite."""

from backend.app.migrations import m322_archive_filament_width as m322


async def test_sqlite_is_left_alone(monkeypatch):
    monkeypatch.setattr(m322, "is_postgres", lambda: False)
    await m322.upgrade(None)  # no statement: a connection is not even asked for
