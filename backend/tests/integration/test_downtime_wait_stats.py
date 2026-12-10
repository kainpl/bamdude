"""The waits' figures (spec downtime-waits §6, ``downtime_stats.collect_waits``).

For a period: how many counted waits started in it and the time inside it they cover (an open one
up to now, one marked «not counted» nowhere), by printer, model or reason, and how long each
printer stood — its incidents and its waits together, an overlap once. Waits never reach the
failures, MTTR or MTBF. The printer scope narrows both tables; the total is the server's own.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from backend.app.models.downtime import DowntimeWait
from backend.app.models.settings import Settings
from backend.app.services import downtime_records, downtime_stats
from backend.app.services.maintenance_reset import NOBODY
from backend.tests.integration.test_printer_scope_n62 import farm  # noqa: F401 -- N62's person fixture

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

UTC = ZoneInfo("UTC")
FROM = date(2026, 11, 10)
TO = date(2026, 11, 12)
API = "/api/v1/downtime/waits/stats"


async def _switch(db, on: bool) -> None:
    row = await db.scalar(select(Settings).where(Settings.key == "extended_maintenance_enabled"))
    value = "true" if on else "false"
    if row is None:
        db.add(Settings(key="extended_maintenance_enabled", value=value))
    else:
        row.value = value
    await db.commit()


@pytest.fixture
async def on(db_session):
    await _switch(db_session, True)
    return db_session


async def _wait(db, printer, start, end=None, *, reason="filament_runout", not_counted=False, name=None):
    """A wait row as the writer leaves it (``printer`` None: a deleted printer's, under ``name``)."""
    wait = DowntimeWait(
        printer_id=printer.id if printer is not None else None,
        printer_name=name or printer.name,
        started_at=start,
        ended_at=end,
        reason=reason,
        not_counted=not_counted,
    )
    db.add(wait)
    await db.commit()
    return wait


async def _record(db, printer, start, end=None, *, dismissed=False):
    record = await downtime_records.open_manual(
        db, printer.id, started_at=start, ended_at=end, cause_id=None, description=None, performer=NOBODY
    )
    if dismissed:
        await downtime_records.mark_not_downtime(db, record, value=True, exclude_hms=False)
    await db.commit()
    return record


async def _waits(db, by="printer", *, scope=None, date_from=FROM, date_to=TO):
    return await downtime_stats.collect_waits(
        db, by=by, tz=UTC, date_from=date_from, date_to=date_to, scope=scope, lang="en"
    )


def _row(stats: dict, key):
    [row] = [row for row in stats["rows"] if row.key == key]
    return row


async def test_wait_hours_by_reason_and_the_total(on, printer_factory):
    printer = await printer_factory(name="A")
    await _wait(on, printer, datetime(2026, 11, 10, 10, 0), datetime(2026, 11, 10, 10, 30))
    await _wait(on, printer, datetime(2026, 11, 11, 22, 0), datetime(2026, 11, 11, 23, 30), reason="plate_not_cleared")

    stats = await _waits(on, "reason")

    assert [(row.key, row.label, row.waits, row.wait_hours, row.stood_hours) for row in stats["rows"]] == [
        ("plate_not_cleared", "plate_not_cleared", 1, 1.5, None),
        ("filament_runout", "filament_runout", 1, 0.5, None),
    ]
    total = stats["total"]
    assert (total.key, total.label, total.waits, total.wait_hours) == (None, "Farm", 2, 2.0)


async def test_stood_counts_an_overlap_once(on, printer_factory):
    printer = await printer_factory(name="A")
    await _record(on, printer, datetime(2026, 11, 10, 10, 0), datetime(2026, 11, 10, 11, 0))
    await _wait(on, printer, datetime(2026, 11, 10, 10, 30), datetime(2026, 11, 10, 11, 30))
    await _record(on, printer, datetime(2026, 11, 11, 8, 0), datetime(2026, 11, 11, 9, 0), dismissed=True)
    await _wait(on, printer, datetime(2026, 11, 11, 12, 0), datetime(2026, 11, 11, 14, 0), not_counted=True)

    stats = await _waits(on)
    row = _row(stats, printer.id)

    assert (row.waits, row.wait_hours, row.stood_hours) == (1, 1.0, 1.5)
    assert (stats["total"].wait_hours, stats["total"].stood_hours) == (1.0, 1.5)


async def test_a_printer_with_only_an_incident_is_a_stood_row(on, printer_factory):
    a = await printer_factory(name="A")
    b = await printer_factory(name="B")
    await _wait(on, a, datetime(2026, 11, 10, 10, 0), datetime(2026, 11, 10, 11, 0))
    await _record(on, b, datetime(2026, 11, 10, 10, 0), datetime(2026, 11, 10, 12, 0))

    stats = await _waits(on)

    assert [(row.key, row.waits, row.wait_hours, row.stood_hours) for row in stats["rows"]] == [
        (a.id, 1, 1.0, 1.0),
        (b.id, 0, 0.0, 2.0),
    ]
    assert stats["total"].stood_hours == 3.0


async def test_the_period_clips_the_waits(on, printer_factory):
    printer = await printer_factory(name="A")
    await _wait(on, printer, datetime(2026, 11, 10, 22, 0), datetime(2026, 11, 11, 1, 0))

    row = _row(await _waits(on, date_from=date(2026, 11, 11), date_to=date(2026, 11, 11)), printer.id)

    assert (row.waits, row.wait_hours, row.stood_hours) == (0, 1.0, 1.0)


async def test_waits_never_reach_the_failures(on, printer_factory, archive_factory):
    printer = await printer_factory(name="A")
    await _record(on, printer, datetime(2026, 11, 10, 10, 0), datetime(2026, 11, 10, 11, 0))
    await archive_factory(printer.id, created_at=datetime(2026, 11, 11, 6, 0), print_time_seconds=7200)

    async def figures():
        stats = await downtime_stats.collect(
            on, by="printer", tz=UTC, date_from=FROM, date_to=TO, scope=None, with_cost=True, lang="en"
        )
        return [asdict(row) for row in stats["rows"]], asdict(stats["total"])

    before = await figures()
    await _wait(on, printer, datetime(2026, 11, 10, 12, 0), datetime(2026, 11, 10, 15, 0))
    await _wait(on, printer, datetime(2026, 11, 11, 12, 0))

    assert await figures() == before


async def test_deleted_printers_and_models(on, printer_factory):
    live = await printer_factory(name="Live", model="X1C")
    bare = await printer_factory(name="Bare", model=None)
    await _wait(on, live, datetime(2026, 11, 10, 10, 0), datetime(2026, 11, 10, 11, 0))
    await _wait(on, bare, datetime(2026, 11, 10, 10, 0), datetime(2026, 11, 10, 10, 30))
    await _wait(on, None, datetime(2026, 11, 10, 12, 0), datetime(2026, 11, 10, 14, 0), name="Gone")

    by_printer = await _waits(on)
    by_model = await _waits(on, "model")

    assert [(row.key, row.label, row.wait_hours) for row in by_printer["rows"]] == [
        (None, "Gone", 2.0),
        (live.id, "Live", 1.0),
        (bare.id, "Bare", 0.5),
    ]
    assert [(row.label, row.wait_hours) for row in by_model["rows"]] == [
        ("Deleted printers", 2.0),
        ("X1C", 1.0),
        ("Unknown model", 0.5),
    ]


async def test_the_scope_narrows_the_wait_figures(on, async_client, farm, db_session):  # noqa: F811
    await _wait(on, farm["a"], datetime(2026, 11, 10, 10, 0), datetime(2026, 11, 10, 11, 0))
    await _wait(on, farm["b"], datetime(2026, 11, 10, 10, 0), datetime(2026, 11, 10, 12, 0))
    await _wait(on, None, datetime(2026, 11, 10, 10, 0), datetime(2026, 11, 10, 13, 0), name="Gone")
    period = {"date_from": FROM.isoformat(), "date_to": TO.isoformat()}

    hers = await async_client.get(API, params={"by": "printer", **period}, headers=farm["alice"])
    everyone = await async_client.get(API, params={"by": "printer", **period})

    assert hers.status_code == 200, hers.text
    assert [row["key"] for row in hers.json()["rows"]] == [farm["a"].id]
    assert (hers.json()["total"]["waits"], hers.json()["total"]["wait_hours"]) == (1, 1.0)
    assert everyone.json()["total"]["wait_hours"] == 6.0

    await _switch(db_session, False)
    off = await async_client.get(API, params=period)
    assert off.status_code == 404 and off.json()["detail"]["error"] == "extended_maintenance_off"
