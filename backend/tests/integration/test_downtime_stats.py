"""Downtime statistics (stage В, ``services/downtime_stats``).

For a period: the failures (unplanned records that start in it — no cause is unplanned, a record
dismissed as no downtime never counts), the downtime (each record's part inside the period, an
open one up to now; records of one printer that overlap are one stretch, counted once), the
planned part of it, the mean repair time of the closed failures (MTTR),
the print hours as the Stats page counts them and the print hours between failures (MTBF, unknown
with no failures or no printing — never 0), and what the repairs cost. By printer, model or cause;
the farm's total is the server's own.
"""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from sqlalchemy import select, update

from backend.app.api.routes import downtime as downtime_routes
from backend.app.core.auth import generate_api_key
from backend.app.models.api_key import APIKey
from backend.app.models.archive import PrintArchive
from backend.app.models.downtime import DowntimeCause, DowntimeRecord
from backend.app.models.group import Group
from backend.app.models.settings import Settings
from backend.app.models.user import User
from backend.app.services import downtime_records, downtime_stats, spare_parts_catalog, spare_parts_stock
from backend.app.services.maintenance_reset import NOBODY
from backend.app.services.spare_parts_stock import OutLine, ReceiptLine
from backend.app.services.statistics import aggregate
from backend.tests.auth_helpers import bind_test_key
from backend.tests.integration.test_printer_scope_n62 import farm  # noqa: F401 -- N62's person fixture

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

UTC = ZoneInfo("UTC")
FROM = date(2026, 11, 10)
TO = date(2026, 11, 12)  # the period ends at 2026-11-13 00:00 UTC
API = "/api/v1/downtime/stats"
PASSWORD = "UserPass1!"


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


async def _cause(db, name: str, *, planned: bool = False) -> DowntimeCause:
    cause = DowntimeCause(name=name, category="other", planned=planned)
    db.add(cause)
    await db.commit()
    return cause


async def _record(db, printer, start, end=None, *, cause=None) -> DowntimeRecord:
    record = await downtime_records.open_manual(
        db,
        printer.id,
        started_at=start,
        ended_at=end,
        cause_id=cause.id if cause is not None else None,
        description=None,
        performer=NOBODY,
    )
    await db.commit()
    return record


async def _printed(archive_factory, printer, hours: float, day: int = 11, **kwargs):
    kwargs.setdefault("print_time_seconds", int(hours * 3600))
    return await archive_factory(printer.id, created_at=datetime(2026, 11, day, 6, 0), **kwargs)


async def _stats(db, by: str = "printer", *, scope=None, with_cost: bool = True, date_from=FROM, date_to=TO):
    return await downtime_stats.collect(
        db, by=by, tz=UTC, date_from=date_from, date_to=date_to, scope=scope, with_cost=with_cost, lang="en"
    )


def _row(stats: dict, key):
    [row] = [row for row in stats["rows"] if row.key == key]
    return row


async def test_a_record_counts_only_its_part_inside_the_period(on, printer_factory):
    printer = await printer_factory(name="A")
    await _record(on, printer, datetime(2026, 11, 9, 22, 0), datetime(2026, 11, 10, 2, 0))  # 2 h inside
    await _record(on, printer, datetime(2026, 11, 14, 1, 0), datetime(2026, 11, 14, 2, 0))  # after the period
    await _record(on, printer, datetime(2026, 11, 12, 20, 0))  # open: 4 h up to the period's end

    row = _row(await _stats(on), printer.id)

    assert row.downtime_hours == 6
    assert row.failures == 1  # only the open one started inside the period


async def test_a_failure_belongs_to_the_period_it_started_in_and_mttr_counts_closed_ones(on, printer_factory):
    printer = await printer_factory(name="A")
    await _record(on, printer, datetime(2026, 11, 9, 23, 0), datetime(2026, 11, 10, 5, 0))  # an earlier failure
    await _record(on, printer, datetime(2026, 11, 10, 10, 0), datetime(2026, 11, 10, 12, 0))  # 2 h
    await _record(on, printer, datetime(2026, 11, 11, 10, 0), datetime(2026, 11, 11, 14, 0))  # 4 h
    await _record(on, printer, datetime(2026, 11, 12, 10, 0))  # open: a failure, not a repair time yet

    row = _row(await _stats(on), printer.id)

    assert row.failures == 3
    assert row.mttr_hours == 3


async def test_planned_and_not_downtime_records(on, printer_factory):
    printer = await printer_factory(name="A")
    planned = await _cause(on, "Planned", planned=True)
    clog = await _cause(on, "Clog")
    await _record(on, printer, datetime(2026, 11, 10, 10, 0), datetime(2026, 11, 10, 13, 0), cause=planned)
    dismissed = await _record(on, printer, datetime(2026, 11, 10, 14, 0), datetime(2026, 11, 10, 16, 0))
    await downtime_records.mark_not_downtime(on, dismissed, value=True, exclude_hms=False)
    await on.commit()
    await _record(on, printer, datetime(2026, 11, 11, 10, 0), datetime(2026, 11, 11, 11, 0))  # no cause
    await _record(on, printer, datetime(2026, 11, 11, 12, 0), datetime(2026, 11, 11, 13, 0), cause=clog)

    row = _row(await _stats(on), printer.id)

    assert (row.failures, row.downtime_hours, row.planned_hours) == (2, 5, 3)


async def test_overlapping_records_of_a_printer_count_once(on, printer_factory):
    """A backdated record beside the one the triggers opened is one stretch of downtime, one failure."""
    a = await printer_factory(name="A")
    b = await printer_factory(name="B")
    await _record(on, a, datetime(2026, 11, 11, 8, 0), datetime(2026, 11, 11, 12, 0))
    await _record(on, a, datetime(2026, 11, 11, 10, 0), datetime(2026, 11, 11, 14, 0))  # overlaps: 08–14 in all
    await _record(on, b, datetime(2026, 11, 11, 9, 0), datetime(2026, 11, 11, 10, 0))  # another printer: apart

    stats = await _stats(on)

    row = _row(stats, a.id)
    assert (row.downtime_hours, row.failures, row.mttr_hours) == (6, 1, 6)
    total = stats["total"]
    assert (total.downtime_hours, total.failures, total.mttr_hours) == (7, 2, 3.5)


async def test_a_planned_record_inside_a_failure_is_not_counted_twice(on, printer_factory):
    printer = await printer_factory(name="A")
    planned = await _cause(on, "Planned", planned=True)
    await _record(on, printer, datetime(2026, 11, 11, 8, 0), datetime(2026, 11, 11, 12, 0))
    await _record(on, printer, datetime(2026, 11, 11, 10, 0), datetime(2026, 11, 11, 11, 0), cause=planned)

    row = _row(await _stats(on), printer.id)

    assert (row.downtime_hours, row.planned_hours, row.failures, row.mttr_hours) == (4, 1, 1, 4)


async def test_overlapping_records_of_two_causes_count_in_each_and_once_in_the_total(on, printer_factory):
    printer = await printer_factory(name="A")
    clog = await _cause(on, "Clog")
    belt = await _cause(on, "Belt")
    await _record(on, printer, datetime(2026, 11, 11, 8, 0), datetime(2026, 11, 11, 12, 0), cause=clog)
    await _record(on, printer, datetime(2026, 11, 11, 10, 0), datetime(2026, 11, 11, 14, 0), cause=belt)

    stats = await _stats(on, "cause")

    assert (_row(stats, clog.id).downtime_hours, _row(stats, clog.id).failures) == (4, 1)
    assert (_row(stats, belt.id).downtime_hours, _row(stats, belt.id).failures) == (4, 1)
    assert (stats["total"].downtime_hours, stats["total"].failures) == (6, 1)


async def test_mtbf_is_print_hours_over_failures(on, printer_factory, archive_factory):
    printer = await printer_factory(name="A")
    for day in (10, 11, 12):
        await _printed(archive_factory, printer, 10, day=day)
        await _record(on, printer, datetime(2026, 11, day, 20, 0), datetime(2026, 11, day, 21, 0))

    row = _row(await _stats(on), printer.id)

    assert (row.print_hours, row.failures, row.mtbf_hours) == (30, 3, 10)


async def test_mtbf_is_unknown_without_failures_or_printing(on, printer_factory, archive_factory):
    printing = await printer_factory(name="A")
    idle = await printer_factory(name="B")
    await _printed(archive_factory, printing, 5)
    await _record(on, idle, datetime(2026, 11, 11, 10, 0), datetime(2026, 11, 11, 11, 0))

    stats = await _stats(on)

    healthy = _row(stats, printing.id)
    assert (healthy.failures, healthy.print_hours, healthy.mtbf_hours) == (0, 5, None)
    broken = _row(stats, idle.id)
    assert (broken.failures, broken.print_hours, broken.mtbf_hours) == (1, 0, None)
    assert (stats["total"].failures, stats["total"].print_hours, stats["total"].mtbf_hours) == (1, 5, 5)


async def test_print_hours_are_the_stats_pages(on, printer_factory, archive_factory):
    printer = await printer_factory(name="A")
    await _printed(archive_factory, printer, 2)  # the estimate
    # The measured time wins over the estimate (derived from the start and the end of a completed print).
    await _printed(
        archive_factory, printer, 9, started_at=datetime(2026, 11, 11, 6, 0), completed_at=datetime(2026, 11, 11, 7, 30)
    )
    await _printed(archive_factory, printer, 4, status="failed")
    await _printed(archive_factory, printer, 7, status="archived")  # not the Stats page's
    await _printed(archive_factory, printer, 6, day=20)  # outside the period
    await _record(on, printer, datetime(2026, 11, 11, 10, 0), datetime(2026, 11, 11, 11, 0))

    page = await aggregate.collect(on, tz=UTC, date_from=FROM, date_to=TO, user_id=None, printer_scope=None)
    [stats_page] = [entry for entry in page["by_printer"] if entry["printer_id"] == printer.id]
    row = _row(await _stats(on), printer.id)

    assert row.print_hours == round(stats_page["seconds"] / 3600, 2)
    assert row.print_hours == 2 + 1.5 + 4


async def test_cause_rows_use_the_farms_print_hours(on, printer_factory, archive_factory):
    a = await printer_factory(name="A")
    b = await printer_factory(name="B")
    clog = await _cause(on, "Clog")
    await _printed(archive_factory, a, 10)
    await _printed(archive_factory, b, 20)
    await _record(on, a, datetime(2026, 11, 10, 10, 0), datetime(2026, 11, 10, 12, 0), cause=clog)
    await _record(on, b, datetime(2026, 11, 11, 10, 0), datetime(2026, 11, 11, 11, 0), cause=clog)
    await _record(on, a, datetime(2026, 11, 12, 10, 0), datetime(2026, 11, 12, 11, 0))

    stats = await _stats(on, "cause")

    clogged = _row(stats, clog.id)
    assert (clogged.label, clogged.failures, clogged.print_hours, clogged.mtbf_hours) == ("Clog", 2, None, 15)
    unknown = _row(stats, None)
    assert (unknown.label, unknown.failures, unknown.mtbf_hours) == ("No cause", 1, 30)
    assert [row.key for row in stats["rows"]] == [clog.id, None]  # by downtime, longest first
    assert (stats["total"].failures, stats["total"].print_hours, stats["total"].mtbf_hours) == (3, 30, 10)


async def test_model_rows_add_their_printers(on, printer_factory, archive_factory):
    x1 = await printer_factory(name="X1 one", model="X1C")
    x2 = await printer_factory(name="X1 two", model="Bambu Lab X1 Carbon")
    p1 = await printer_factory(name="P1", model="P1S")
    gone = await printer_factory(name="Gone", model="A1")
    for printer, hours in ((x1, 4), (x2, 6), (p1, 3)):
        await _printed(archive_factory, printer, hours)
        await _record(on, printer, datetime(2026, 11, 11, 10, 0), datetime(2026, 11, 11, 12, 0))
    await _record(on, x2, datetime(2026, 11, 12, 10, 0), datetime(2026, 11, 12, 11, 0))
    record = await _record(on, gone, datetime(2026, 11, 12, 10, 0), datetime(2026, 11, 12, 11, 0))
    await on.execute(update(DowntimeRecord).where(DowntimeRecord.id == record.id).values(printer_id=None))
    await on.commit()

    stats = await _stats(on, "model")

    x1c = _row(stats, "X1C")
    assert (x1c.label, x1c.failures, x1c.downtime_hours, x1c.print_hours, x1c.mtbf_hours) == ("X1C", 3, 5, 10, 3.33)
    assert _row(stats, "P1S").failures == 1
    [deleted] = [row for row in stats["rows"] if row.label == "Deleted printers"]
    assert (deleted.key, deleted.failures, deleted.print_hours) == (None, 1, None)
    assert stats["total"].failures == 5


async def test_a_printer_without_a_model_keeps_its_print_hours_beside_a_deleted_printer(
    on, printer_factory, archive_factory
):
    """«Unknown model» is the live printers without a model; a deleted printer's records stand apart."""
    bare = await printer_factory(name="Bare", model="")
    gone = await printer_factory(name="Gone", model="A1")
    await _printed(archive_factory, bare, 8)
    await _record(on, bare, datetime(2026, 11, 11, 10, 0), datetime(2026, 11, 11, 12, 0))
    record = await _record(on, gone, datetime(2026, 11, 12, 10, 0), datetime(2026, 11, 12, 11, 0))
    await on.execute(update(DowntimeRecord).where(DowntimeRecord.id == record.id).values(printer_id=None))
    await on.commit()

    stats = await _stats(on, "model")

    [unknown] = [row for row in stats["rows"] if row.label == "Unknown model"]
    assert (unknown.failures, unknown.print_hours, unknown.mtbf_hours) == (1, 8, 8)
    [deleted] = [row for row in stats["rows"] if row.label == "Deleted printers"]
    assert (deleted.failures, deleted.print_hours) == (1, None)


async def test_a_zero_length_record_at_another_records_start_is_the_same_stop(on, printer_factory):
    """The failure count does not depend on the order the database returns the records in."""
    a = await printer_factory(name="A")
    b = await printer_factory(name="B")
    at = datetime(2026, 11, 11, 10, 0)
    await _record(on, a, at, at)
    await _record(on, a, at, datetime(2026, 11, 11, 12, 0))
    await _record(on, b, at, datetime(2026, 11, 11, 12, 0))
    await _record(on, b, at, at)

    stats = await _stats(on)

    assert (_row(stats, a.id).failures, _row(stats, b.id).failures) == (1, 1)
    assert (_row(stats, a.id).mttr_hours, _row(stats, b.id).mttr_hours) == (2, 2)


async def test_repair_cost_is_shown_only_with_spare_parts_read(on, async_client, printer_factory):
    printer = await printer_factory(name="A")
    clog = await _cause(on, "Clog")
    record = await _record(on, printer, datetime(2026, 11, 11, 10, 0), datetime(2026, 11, 11, 12, 0), cause=clog)
    group = await spare_parts_catalog.create_group(
        on, name="Grease", unit="g", installable=False, characteristics=[("Kind", True)]
    )
    characteristic = (await spare_parts_catalog._characteristics(on, group.id))[0]
    grease, _ = await spare_parts_catalog.find_or_create_item(
        on, group.id, manufacturer="Bambu", values={characteristic.id: "white"}
    )
    await spare_parts_stock.receive(on, [ReceiptLine(grease.id, 100, 0.5)], performer=NOBODY)
    await spare_parts_stock.write_off(
        on, "repair", [OutLine(grease.id, quantity=10)], performer=NOBODY, note=None, downtime_record_id=record.id
    )
    await spare_parts_stock.write_off(on, "repair", [OutLine(grease.id, quantity=4)], performer=NOBODY, note=None)
    await on.commit()
    group_id = (
        await async_client.post("/api/v1/groups/", json={"name": "readers", "permissions": ["maintenance:read"]})
    ).json()["id"]
    await async_client.post(
        "/api/v1/users/", json={"username": "reader", "password": PASSWORD, "role": "user", "group_ids": [group_id]}
    )
    login = await async_client.post("/api/v1/auth/login", json={"username": "reader", "password": PASSWORD})
    reader = {"Authorization": f"Bearer {login.json()['access_token']}"}

    # All time: the acts are dated now, the record in November.
    admin = (await async_client.get(API, params={"by": "printer"})).json()
    by_cause = (await async_client.get(API, params={"by": "cause"})).json()
    plain = await async_client.get(API, params={"by": "printer"}, headers=reader)

    assert [(row["key"], row["repair_cost"]) for row in admin["rows"]] == [(printer.id, 5.0)]
    assert admin["total"]["repair_cost"] == 7.0  # the write-off of no printer counts in the total only
    assert [(row["key"], row["repair_cost"]) for row in by_cause["rows"]] == [(clog.id, 5.0)]
    assert plain.status_code == 200, plain.text
    assert plain.json()["total"]["repair_cost"] is None
    assert all(row["repair_cost"] is None for row in plain.json()["rows"])


async def test_a_scoped_person_sees_their_printers_only_and_no_deleted_printer(on, async_client, farm):  # noqa: F811
    await _record(on, farm["a"], datetime(2026, 11, 10, 10, 0), datetime(2026, 11, 10, 12, 0))
    await _record(on, farm["b"], datetime(2026, 11, 10, 10, 0), datetime(2026, 11, 10, 11, 0))
    record = await _record(on, farm["c"], datetime(2026, 11, 11, 10, 0), datetime(2026, 11, 11, 11, 0))
    await on.execute(update(DowntimeRecord).where(DowntimeRecord.id == record.id).values(printer_id=None))
    await on.commit()
    period = {"date_from": FROM.isoformat(), "date_to": TO.isoformat()}

    hers = (await async_client.get(API, params={"by": "printer", **period}, headers=farm["alice"])).json()
    everyone = (await async_client.get(API, params={"by": "printer", **period})).json()

    assert [row["key"] for row in hers["rows"]] == [farm["a"].id]
    assert hers["total"]["failures"] == 1
    assert {row["label"] for row in everyone["rows"]} == {"A", "B", "C"}
    assert [row["key"] for row in everyone["rows"] if row["label"] == "C"] == [None]
    assert everyone["total"]["failures"] == 3


async def test_scoped_print_hours_skip_prints_of_no_printer(on, async_client, farm, archive_factory):  # noqa: F811
    """Their failures leave a deleted printer's records out, so their print hours leave its prints out."""
    await _printed(archive_factory, farm["a"], 20)
    orphan = await _printed(archive_factory, farm["a"], 10)
    await on.execute(update(PrintArchive).where(PrintArchive.id == orphan.id).values(printer_id=None))
    await on.commit()
    await _record(on, farm["a"], datetime(2026, 11, 11, 10, 0), datetime(2026, 11, 11, 12, 0))
    period = {"date_from": FROM.isoformat(), "date_to": TO.isoformat()}

    hers = (await async_client.get(API, params={"by": "cause", **period}, headers=farm["alice"])).json()
    everyone = (await async_client.get(API, params={"by": "printer", **period})).json()

    assert (hers["total"]["print_hours"], hers["total"]["mtbf_hours"]) == (20, 20)
    assert [row["mtbf_hours"] for row in hers["rows"]] == [20]
    assert everyone["total"]["print_hours"] == 30  # without a scope, every print, as the Stats page


async def _key_of(db, username: str, permissions: list[str]) -> str:
    group = Group(name=f"grp-{username}", description="test", permissions=permissions)
    db.add(group)
    await db.flush()
    owner = User(username=username, email=f"{username}@example.com", password_hash="x", role="user")
    owner.groups.append(group)
    db.add(owner)
    await db.commit()
    await db.refresh(owner)
    raw, key_hash, key_prefix = generate_api_key()
    key = APIKey(
        name=f"k-{key_prefix}",
        key_hash=key_hash,
        key_prefix=key_prefix,
        enabled=True,
        user_id=owner.id,
        can_read_status=True,
    )
    await bind_test_key(db, key, owner)
    db.add(key)
    await db.commit()
    return raw


async def test_a_key_sees_the_repair_cost_only_when_its_owner_reads_the_stock(on, async_client, printer_factory):
    printer = await printer_factory(name="A")
    await _record(on, printer, datetime(2026, 11, 11, 10, 0), datetime(2026, 11, 11, 12, 0))
    plain = await _key_of(on, "plain", ["maintenance:read"])
    stocked = await _key_of(on, "stocked", ["maintenance:read", "spare_parts:read"])

    without = await async_client.get(API, headers={"X-API-Key": plain})
    with_stock = await async_client.get(API, headers={"X-API-Key": stocked})

    assert without.status_code == 200, without.text
    assert without.json()["total"]["repair_cost"] is None
    assert with_stock.status_code == 200, with_stock.text
    assert with_stock.json()["total"]["repair_cost"] == 0


async def test_a_failing_key_check_is_an_error_not_a_hidden_cost(on, async_client, printer_factory, monkeypatch):
    stocked = await _key_of(on, "stocked", ["maintenance:read", "spare_parts:read"])

    async def unavailable(*args, **kwargs):
        raise HTTPException(status_code=503, detail="Authentication is unavailable")

    monkeypatch.setattr(downtime_routes, "authorize_api_key", unavailable)
    response = await async_client.get(API, headers={"X-API-Key": stocked})

    assert response.status_code == 503, response.text


async def test_stats_need_extended_maintenance(db_session, async_client):
    await _switch(db_session, False)

    response = await async_client.get(API, params={"by": "printer"})

    assert response.status_code == 404
    assert response.json()["detail"]["error"] == "extended_maintenance_off"
