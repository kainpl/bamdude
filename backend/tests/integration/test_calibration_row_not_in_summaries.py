"""A calibration print's row counts in no summary a person reads.

Step 3 of vault ``60-specs/calibration-print-not-an-archive-entry-spec`` (agreed r4):
statistics, system info, Prometheus, the queue's terminal counters, telemetry and
the printer order's last real finish leave the row out; the order's hours (the
machine's counter) and the rebalance replay's hours keep the machine time.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.integration  # asyncio_mode is auto; one test here is synchronous


def _naive(moment: datetime) -> datetime:
    return moment.replace(tzinfo=None)


async def _pair(archive_factory, printer_factory, **extra):
    printer = await printer_factory()
    now = datetime.now(timezone.utc)
    regular = await archive_factory(printer.id, completed_at=_naive(now - timedelta(hours=3)), **extra)
    calibration = await archive_factory(
        printer.id, completed_at=_naive(now - timedelta(minutes=5)), is_calibration=True, **extra
    )
    return printer, regular, calibration


async def test_statistics_and_system_info_count_one_print(async_client, archive_factory, printer_factory):
    await _pair(archive_factory, printer_factory)

    stats = (await async_client.get("/api/v1/statistics/overview")).json()
    assert stats["total_prints"] == 1 and stats["successful_prints"] == 1

    info = (await async_client.get("/api/v1/system/info")).json()
    assert info["database"]["archives"] == 1
    assert info["database"]["archives_completed"] == 1


async def test_outcome_counts_and_telemetry_leave_it_out(db_session, archive_factory, printer_factory):
    from backend.app.services import telemetry
    from backend.app.services.statistics import outcomes

    await _pair(archive_factory, printer_factory)

    assert (await outcomes.outcome_counts(db_session)).total == 1
    payload = await telemetry._build_payload(db_session)
    if payload is not None:  # telemetry off in this environment: nothing to count
        assert payload["counts"]["archives"] == 1


async def test_prometheus_counts_one_print(async_client, archive_factory, printer_factory):
    await _pair(archive_factory, printer_factory)

    text = (await async_client.get("/api/v1/metrics")).text
    totals = [line for line in text.splitlines() if line.startswith("bamdude_prints_total")]
    if totals:  # metrics on in this environment
        assert sum(float(line.rsplit(" ", 1)[1]) for line in totals) == 1


async def test_queue_terminal_counters_leave_it_out(db_session, archive_factory, printer_factory):
    from backend.app.api.routes.printer_queues import _bulk_terminal_counts
    from backend.app.services.printer_queues import ensure_printer_queue
    from backend.app.services.queue_counters import get_queue_terminal_counts

    printer = await printer_factory()
    await ensure_printer_queue(db_session, printer.id)
    await db_session.commit()
    await archive_factory(printer.id, queue_id=printer.id)
    await archive_factory(printer.id, queue_id=printer.id, is_calibration=True)
    await archive_factory(printer.id, queue_id=printer.id, status="failed", extra_data={"dispatch_aborted": True})

    counts = await get_queue_terminal_counts(db_session, printer.id)
    assert counts["completed_count"] == 1 and counts["total_count"] == 1
    # The queue list counts the same, every queue in one statement.
    bulk = (await _bulk_terminal_counts(db_session, [printer.id]))[printer.id]
    assert (bulk["completed_count"], bulk["failed_count"], bulk["total_count"]) == (1, 0, 1)


async def test_the_last_real_finish_is_not_a_calibration(db_session, archive_factory, printer_factory):
    from backend.app.models.settings import Settings
    from backend.app.services.printer_pick_order import SETTING_KEY, read_pick_order

    printer, regular, _calibration = await _pair(archive_factory, printer_factory)
    db_session.add(Settings(key=SETTING_KEY, value="least_recently_used"))
    await db_session.commit()

    now = datetime.now(timezone.utc)
    order = await read_pick_order(db_session, now=now)
    last = order.facts[printer.id].last_finished
    expected = (regular.completed_at.replace(tzinfo=timezone.utc) - now).total_seconds()
    assert last == pytest.approx(expected, abs=2)


def test_the_replay_advances_a_calibrations_hours_but_not_its_finish():
    from backend.app.services.printer_pick_order import PickFacts, advanced

    facts = PickFacts(hours=10.0, last_finished=-100.0, priority=None)
    after = advanced(facts, seconds=3600, finished_at=500.0, listed=False)
    assert after.hours == pytest.approx(11.0) and after.last_finished == -100.0
    assert advanced(facts, seconds=3600, finished_at=500.0).last_finished == 500.0
