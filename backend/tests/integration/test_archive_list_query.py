"""The archive list's filter function, and its time collections cut in the caller's zone.

``archive_list_query`` is the one place the archive list's WHERE and ORDER BY
are built: the list and the export both ask it, so the file can never hold
something the screen does not. The collections «Last 24 hours», «This week»
and «This month» are cut at the caller's local midnight (a week from Monday),
the same way the Stats page cuts its presets — not at UTC midnight.
"""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from backend.app.models.archive import PrintArchive
from backend.app.services import archive_list_query
from backend.app.services.archive import ArchiveService
from backend.app.services.archive_list_query import ArchiveListFilters, archive_list_where

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

KYIV = ZoneInfo("Europe/Kyiv")


def _utc(local: datetime) -> datetime:
    return local.replace(tzinfo=KYIV).astimezone(timezone.utc)


def _naive(moment: datetime) -> datetime:
    return moment.astimezone(timezone.utc).replace(tzinfo=None)


async def _ids(db_session, where) -> set[int]:
    return set((await db_session.execute(select(PrintArchive.id).where(*where))).scalars())


async def test_this_month_starts_at_local_midnight(db_session, printer_factory, archive_factory):
    """At 00:30 on 1 December in Kyiv it is still 30 November in UTC: the new month is the local one."""
    printer = await printer_factory()
    before = await archive_factory(printer.id, created_at=datetime(2026, 11, 30, 21, 59))
    after = await archive_factory(printer.id, created_at=datetime(2026, 11, 30, 22, 1))

    where = archive_list_where(
        ArchiveListFilters(collection="this-month"),
        visible_to_user_id=None,
        printer_scope=None,
        tz=KYIV,
        now=_utc(datetime(2026, 12, 1, 0, 30)),
    )

    ids = await _ids(db_session, where)
    assert after.id in ids
    assert before.id not in ids


async def test_this_week_starts_on_local_monday(db_session, printer_factory, archive_factory):
    """Wednesday 16 December: the week began at 00:00 local on Monday 14th (22:00 UTC on Sunday 13th)."""
    printer = await printer_factory()
    sunday = await archive_factory(printer.id, created_at=datetime(2026, 12, 13, 21, 59))
    monday = await archive_factory(printer.id, created_at=datetime(2026, 12, 13, 22, 1))

    where = archive_list_where(
        ArchiveListFilters(collection="this-week"),
        visible_to_user_id=None,
        printer_scope=None,
        tz=KYIV,
        now=_utc(datetime(2026, 12, 16, 10, 0)),
    )

    ids = await _ids(db_session, where)
    assert monday.id in ids
    assert sunday.id not in ids


async def test_recent_is_24_rolling_hours(db_session, printer_factory, archive_factory):
    now = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)
    printer = await printer_factory()
    inside = await archive_factory(printer.id, created_at=_naive(now - timedelta(hours=23)))
    outside = await archive_factory(printer.id, created_at=_naive(now - timedelta(hours=25)))

    where = archive_list_where(
        ArchiveListFilters(collection="recent"), visible_to_user_id=None, printer_scope=None, tz=KYIV, now=now
    )

    ids = await _ids(db_session, where)
    assert inside.id in ids
    assert outside.id not in ids


async def test_list_archives_uses_the_function(db_session, printer_factory, archive_factory, monkeypatch):
    """The list answers by the function: the same local month at the same moment."""
    now = _utc(datetime(2026, 12, 1, 0, 30))
    monkeypatch.setattr(archive_list_query, "_utcnow", lambda: now)
    printer = await printer_factory()
    await archive_factory(printer.id, created_at=datetime(2026, 11, 30, 21, 59))
    await archive_factory(printer.id, created_at=datetime(2026, 11, 30, 22, 1))

    items, total = await ArchiveService(db_session).list_archives(collection="this-month", tz=KYIV, limit=None)

    expected = await _ids(
        db_session,
        archive_list_where(
            ArchiveListFilters(collection="this-month"), visible_to_user_id=None, printer_scope=None, tz=KYIV
        ),
    )
    assert {a.id for a in items} == expected
    assert total == len(expected) == 1
