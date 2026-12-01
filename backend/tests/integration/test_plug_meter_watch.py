"""A plug's stalled lifetime counter, end to end (spec plug-meter-watchdog r4; plan A01-A35).

A plug can keep reporting watts while its lifetime counter stands still; per-print energy then read
0 for prints that drew hundreds of watt-hours. These drive the real writers against a real database:
the print's energy (``main._record_print_energy``), the sweep and its one inbox warning, the flush
with its source fence, the power chart with its unusable moments, a configuration change, the
migration and a plug's delete.
"""

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.app import main
from backend.app.models.archive import PrintArchive
from backend.app.models.smart_plug import SmartPlug
from backend.app.models.smart_plug_energy_snapshot import SmartPlugEnergySnapshot
from backend.app.models.smart_plug_meter_incident import SmartPlugMeterIncident
from backend.app.models.smart_plug_power_history import SmartPlugPowerHistory
from backend.app.models.user import User
from backend.app.models.user_notification import UserNotification
from backend.app.services import measurement_buffer as buffer_module
from backend.app.services.measurement_buffer import BATCH_UNKNOWN, INVALID_INPUT, measurement_buffer
from backend.app.services.measurement_history import flush_buffered
from backend.app.services.meter_watch import EVENT, MeterWatch

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

TOKEN = "a" * 32


class _SessionProxy:
    """``async with async_session() as db`` over the test's own session."""

    def __init__(self, session):
        self._session = session

    async def __aenter__(self):
        return self._session

    async def __aexit__(self, *exc):
        return False


def _naive(moment: datetime) -> datetime:
    return moment.astimezone(timezone.utc).replace(tzinfo=None)


@pytest.fixture(autouse=True)
def _clean_buffer():
    """The buffer is the process's: nothing a test leaves in it may reach the next."""
    measurement_buffer.drain()
    yield
    measurement_buffer.drain()
    measurement_buffer._retired = False


@pytest.fixture
def factory(db_session, monkeypatch):
    proxy = lambda: _SessionProxy(db_session)  # noqa: E731
    monkeypatch.setattr(main, "async_session", proxy)
    return proxy


async def _plug(db, printer_id=None, *, plug_type="mqtt", since: datetime | None = None, **over) -> SmartPlug:
    plug = SmartPlug(
        name=over.pop("name", "meter"),
        plug_type=plug_type,
        enabled=True,
        printer_id=printer_id,
        mqtt_power_topic="tele/meter/SENSOR" if plug_type == "mqtt" else None,
        zigbee_ieee="a4:c1:38:00:00:00:00:09" if plug_type == "zigbee" else None,
        measurement_source_id=TOKEN,
        measurement_source_since=_naive(since or datetime.now(timezone.utc) - timedelta(days=2)),
        **over,
    )
    db.add(plug)
    await db.commit()
    await db.refresh(plug)
    return plug


async def _power(db, plug_id: int, start: datetime, end: datetime, watts: float, *, step_s=60, reason=None):
    moment = start
    while moment <= end:
        db.add(SmartPlugPowerHistory(plug_id=plug_id, power=watts, recorded_at=_naive(moment), unusable_reason=reason))
        moment += timedelta(seconds=step_s)
    await db.commit()


async def _snapshot(db, plug_id: int, at: datetime, kwh: float):
    db.add(SmartPlugEnergySnapshot(plug_id=plug_id, recorded_at=_naive(at), lifetime_kwh=kwh))
    await db.commit()


async def _archive(db, printer_id: int, plug: SmartPlug, start: datetime, end: datetime, start_kwh: float, **extra):
    archive = PrintArchive(
        printer_id=printer_id,
        filename="a.3mf",
        file_path="x/a.3mf",
        file_size=1,
        status="completed",
        completed_at=_naive(end),
        energy_start_kwh=start_kwh,
        extra_data={
            "energy_plug_id": plug.id,
            "energy_source_id": extra.pop("source", plug.measurement_source_id),
            "energy_start_at": start.isoformat(),
            **extra,
        },
    )
    db.add(archive)
    await db.commit()
    await db.refresh(archive)
    return archive


def _end_reading(total: float):
    async def fake(plug, db, *, force_read=False):
        return {"total": total}

    return patch.object(main, "_get_plug_energy", side_effect=fake)


async def _user(db, name="operator") -> User:
    user = User(username=name, password_hash="x", role="user", is_active=True)
    db.add(user)
    await db.commit()
    return user


async def _inbox_rows(db) -> int:
    return await db.scalar(
        select(func.count()).select_from(UserNotification).where(UserNotification.event_type == EVENT)
    )


async def _print(db, printer_factory, *, minutes=60, plug_type="mqtt", **plug_over):
    printer = await printer_factory()
    plug = await _plug(db, printer.id, plug_type=plug_type, **plug_over)
    end = datetime.now(timezone.utc) - timedelta(minutes=5)
    start = end - timedelta(minutes=minutes)
    return printer, plug, start, end


# ---- a print's energy (A01-A05, A10, A13, A24, A25) ------------------------------------------


async def test_a01_a_flat_counter_under_200_w_for_an_hour_is_estimated_from_the_power(
    db_session, printer_factory, factory
):
    printer, plug, start, end = await _print(db_session, printer_factory)
    await _user(db_session)
    await _power(db_session, plug.id, start - timedelta(minutes=1), end + timedelta(minutes=1), 200.0)
    await _snapshot(db_session, plug.id, start, 10.0)
    await _snapshot(db_session, plug.id, start + timedelta(minutes=30), 10.0)
    archive = await _archive(db_session, printer.id, plug, start, end, 10.0)

    with _end_reading(10.0):
        await main._record_print_energy(archive.id, printer.id)

    await db_session.refresh(archive)
    assert archive.energy_kwh == pytest.approx(0.2, abs=1e-3)
    assert archive.energy_cost is not None
    extra = archive.extra_data
    assert extra["energy_is_approximate"] is True
    assert extra["energy_reconstructed_from"] == "power_history"
    record = extra["energy_provenance"]
    assert record["kind"] == "estimated" and record["final"] is True
    assert record["reason"] == "meter_stalled" and record["counter_delta_kwh"] == 0.0
    assert record["coverage"] >= 0.95
    # The stall is an episode now, and its one warning reached the inbox.
    incident = (await db_session.execute(select(SmartPlugMeterIncident))).scalar_one()
    assert incident.status == "active" and incident.notified is True
    assert record["incident_id"] == incident.id
    assert await _inbox_rows(db_session) == 1


async def test_a02_a_short_light_print_with_no_counter_step_stays_a_measured_zero(db_session, printer_factory, factory):
    printer, plug, start, end = await _print(db_session, printer_factory, minutes=3)
    await _power(db_session, plug.id, start - timedelta(minutes=1), end + timedelta(minutes=1), 120.0)
    await _snapshot(db_session, plug.id, start, 10.0)
    archive = await _archive(db_session, printer.id, plug, start, end, 10.0)

    with _end_reading(10.0):
        await main._record_print_energy(archive.id, printer.id)

    await db_session.refresh(archive)
    assert archive.energy_kwh == 0.0
    # Measured, and final: a later callback cannot replace it (review r1 MW-R4).
    assert archive.extra_data["energy_provenance"]["kind"] == "measured"
    assert archive.extra_data["energy_provenance"]["final"] is True
    assert "energy_is_approximate" not in archive.extra_data
    assert (await db_session.execute(select(SmartPlugMeterIncident))).first() is None


async def test_a03_a_healthy_counter_stays_the_measurement(db_session, printer_factory, factory):
    printer, plug, start, end = await _print(db_session, printer_factory)
    await _power(db_session, plug.id, start - timedelta(minutes=1), end + timedelta(minutes=1), 200.0)
    await _snapshot(db_session, plug.id, start, 10.0)
    await _snapshot(db_session, plug.id, start + timedelta(minutes=30), 10.1)
    archive = await _archive(db_session, printer.id, plug, start, end, 10.0)

    with _end_reading(10.19):
        await main._record_print_energy(archive.id, printer.id)

    await db_session.refresh(archive)
    assert archive.energy_kwh == pytest.approx(0.19)
    # Measured, and final: a later callback cannot replace it (review r1 MW-R4).
    assert archive.extra_data["energy_provenance"]["kind"] == "measured"
    assert archive.extra_data["energy_provenance"]["final"] is True


async def test_a03_an_episode_the_counter_left_before_the_print_does_not_mark_it(db_session, printer_factory, factory):
    """The sweep has not closed it yet, but the counter rose between the stall and this print."""
    printer, plug, start, end = await _print(db_session, printer_factory)
    db_session.add(
        SmartPlugMeterIncident(
            plug_id=plug.id,
            source_id=TOKEN,
            status="active",
            opened_at=_naive(start - timedelta(hours=3)),
            flat_since=_naive(start - timedelta(hours=4)),
            flat_until=_naive(start - timedelta(hours=3)),
            total_kwh=9.0,
            notified=True,
        )
    )
    await db_session.commit()
    await _power(db_session, plug.id, start - timedelta(minutes=1), end + timedelta(minutes=1), 200.0)
    await _snapshot(db_session, plug.id, start - timedelta(hours=1), 9.5)
    await _snapshot(db_session, plug.id, start, 10.0)
    archive = await _archive(db_session, printer.id, plug, start, end, 10.0)

    with _end_reading(10.2):
        await main._record_print_energy(archive.id, printer.id)

    await db_session.refresh(archive)
    assert archive.energy_kwh == pytest.approx(0.2)
    # Measured, and final: a later callback cannot replace it (review r1 MW-R4).
    assert archive.extra_data["energy_provenance"]["kind"] == "measured"
    assert archive.extra_data["energy_provenance"]["final"] is True


async def test_a04_a_flat_tail_after_growth_estimates_the_whole_window_once(db_session, printer_factory, factory):
    """The counter caught 50 Wh of the first half hour and nothing after: the window is 400 Wh."""
    printer, plug, start, end = await _print(db_session, printer_factory, minutes=90)
    half = start + timedelta(minutes=30)
    await _power(db_session, plug.id, start - timedelta(minutes=1), half, 400.0)
    await _power(db_session, plug.id, half + timedelta(minutes=1), end + timedelta(minutes=1), 200.0)
    await _snapshot(db_session, plug.id, start, 10.0)
    await _snapshot(db_session, plug.id, half, 10.05)
    await _snapshot(db_session, plug.id, half + timedelta(minutes=40), 10.05)
    archive = await _archive(db_session, printer.id, plug, start, end, 10.0)

    with _end_reading(10.05):
        await main._record_print_energy(archive.id, printer.id)

    await db_session.refresh(archive)
    # Not 0.05 (the counter), not 0.05 + the tail: the window's own integral, once.
    assert archive.energy_kwh == pytest.approx(0.4, abs=0.01)
    assert archive.extra_data["energy_provenance"]["kind"] == "estimated"


async def test_a05_an_episode_with_a_hole_in_the_history_is_unknown_not_zero(db_session, printer_factory, factory):
    printer, plug, start, end = await _print(db_session, printer_factory)
    db_session.add(
        SmartPlugMeterIncident(
            plug_id=plug.id,
            source_id=TOKEN,
            status="active",
            opened_at=_naive(start - timedelta(hours=1)),
            flat_since=_naive(start - timedelta(hours=2)),
            flat_until=_naive(start - timedelta(hours=1)),
            total_kwh=10.0,
            notified=True,
        )
    )
    await db_session.commit()
    # Twenty minutes of readings, then nothing: forty minutes of the window are unknown.
    await _power(db_session, plug.id, start - timedelta(minutes=1), start + timedelta(minutes=20), 200.0)
    archive = await _archive(db_session, printer.id, plug, start, end, 10.0)

    with _end_reading(10.0):
        await main._record_print_energy(archive.id, printer.id)

    await db_session.refresh(archive)
    assert archive.energy_kwh is None and archive.energy_cost is None
    record = archive.extra_data["energy_provenance"]
    assert record["kind"] == "unavailable" and record["unavailable_reason"] == "insufficient_history"
    assert record["final"] is True


async def test_a05_unusable_moments_are_not_bridged_into_coverage(db_session, printer_factory, factory):
    """A30: valid 200 W readings 170 s apart, a refused one between each pair.

    Dropping the refused readings would bridge every pair (170 s is inside Zigbee's 180 s limit) and
    call the window fully covered; kept as markers, they leave no usable segment at all.
    """
    printer, plug, start, end = await _print(db_session, printer_factory, plug_type="zigbee")
    db_session.add(
        SmartPlugMeterIncident(
            plug_id=plug.id,
            source_id=TOKEN,
            status="active",
            opened_at=_naive(start),
            flat_since=_naive(start - timedelta(hours=1)),
            flat_until=_naive(start),
            total_kwh=10.0,
            notified=True,
        )
    )
    await db_session.commit()
    first = start - timedelta(seconds=170)
    await _power(db_session, plug.id, first, end + timedelta(seconds=170), 200.0, step_s=170)
    await _power(
        db_session,
        plug.id,
        first + timedelta(seconds=85),
        end + timedelta(seconds=85),
        0.0,
        step_s=170,
        reason="state_unknown",
    )
    archive = await _archive(db_session, printer.id, plug, start, end, 10.0)

    with _end_reading(10.0):
        await main._record_print_energy(archive.id, printer.id)

    await db_session.refresh(archive)
    assert archive.energy_kwh is None
    assert archive.extra_data["energy_provenance"]["unavailable_reason"] == "insufficient_history"


async def test_a10_an_archive_from_before_the_watch_keeps_the_old_rule(db_session, printer_factory, factory):
    printer, plug, start, end = await _print(db_session, printer_factory)
    await _power(db_session, plug.id, start - timedelta(minutes=1), end + timedelta(minutes=1), 200.0)
    archive = PrintArchive(
        printer_id=printer.id,
        filename="a.3mf",
        file_path="x/a.3mf",
        file_size=1,
        status="completed",
        completed_at=_naive(end),
        energy_start_kwh=10.0,
        extra_data={"energy_plug_id": plug.id},
    )
    db_session.add(archive)
    await db_session.commit()

    with _end_reading(10.0):
        await main._record_print_energy(archive.id, printer.id)

    await db_session.refresh(archive)
    assert archive.energy_kwh == 0.0
    # Measured, and final: a later callback cannot replace it (review r1 MW-R4).
    assert archive.extra_data["energy_provenance"]["kind"] == "measured"
    assert archive.extra_data["energy_provenance"]["final"] is True


async def test_a10_a_final_figure_is_never_overwritten(db_session, printer_factory, factory):
    printer, plug, start, end = await _print(db_session, printer_factory)
    await _power(db_session, plug.id, start - timedelta(minutes=1), end + timedelta(minutes=1), 200.0)
    await _snapshot(db_session, plug.id, start, 10.0)
    archive = await _archive(db_session, printer.id, plug, start, end, 10.0)

    with _end_reading(10.0):
        await main._record_print_energy(archive.id, printer.id)
    await db_session.refresh(archive)
    first = (archive.energy_kwh, dict(archive.extra_data))

    # A second callback with another reading changes nothing.
    with _end_reading(10.5):
        await main._record_print_energy(archive.id, printer.id)
    await db_session.refresh(archive)
    assert (archive.energy_kwh, archive.extra_data) == first


async def test_a13_the_buffered_tail_counts_at_once(db_session, printer_factory, factory):
    """The last half hour is still in memory, not yet flushed: the estimate reads it there."""
    printer, plug, start, end = await _print(db_session, printer_factory)
    half = start + timedelta(minutes=30)
    await _power(db_session, plug.id, start - timedelta(minutes=1), half, 200.0)
    await _snapshot(db_session, plug.id, start, 10.0)
    await _snapshot(db_session, plug.id, half, 10.0)
    moment = half + timedelta(minutes=1)
    with measurement_buffer._lock:
        while moment <= end + timedelta(minutes=1):
            measurement_buffer._power.append(buffer_module.PowerSample(plug.id, 200.0, moment, TOKEN, None))
            moment += timedelta(seconds=60)
    archive = await _archive(db_session, printer.id, plug, start, end, 10.0)

    with _end_reading(10.0):
        await main._record_print_energy(archive.id, printer.id)

    await db_session.refresh(archive)
    assert archive.energy_kwh == pytest.approx(0.2, abs=1e-3)
    # Copied, never consumed: the flush still owns them.
    assert measurement_buffer.pending() > 0


async def test_a24_a_source_changed_under_the_print_is_unknown_not_a_delta(db_session, printer_factory, factory):
    printer, plug, start, end = await _print(db_session, printer_factory)
    archive = await _archive(db_session, printer.id, plug, start, end, 10.0, source="b" * 32)

    with _end_reading(10.3):
        await main._record_print_energy(archive.id, printer.id)

    await db_session.refresh(archive)
    assert archive.energy_kwh is None
    record = archive.extra_data["energy_provenance"]
    assert record["unavailable_reason"] == "source_changed" and record["final"] is True


async def test_a25_an_unknown_end_over_a_stall_is_unknown_not_an_approximate_zero(db_session, printer_factory, factory):
    printer, plug, start, end = await _print(db_session, printer_factory)
    await _power(db_session, plug.id, start - timedelta(minutes=1), end + timedelta(minutes=1), 200.0)
    await _snapshot(db_session, plug.id, start, 10.0)
    await _snapshot(db_session, plug.id, start + timedelta(minutes=30), 10.0)
    archive = await _archive(db_session, printer.id, plug, start, end, 10.0)

    with _end_reading(10.0):
        await main._record_print_energy(archive.id, printer.id, approximate=True)

    await db_session.refresh(archive)
    assert archive.energy_kwh is None
    assert archive.extra_data["energy_provenance"]["unavailable_reason"] == "unknown_end"


async def test_a25_an_unknown_end_over_a_healthy_counter_keeps_the_approximate_delta(
    db_session, printer_factory, factory
):
    printer, plug, start, end = await _print(db_session, printer_factory)
    await _snapshot(db_session, plug.id, start, 10.0)
    archive = await _archive(db_session, printer.id, plug, start, end, 10.0)

    with _end_reading(10.4):
        await main._record_print_energy(archive.id, printer.id, approximate=True)

    await db_session.refresh(archive)
    assert archive.energy_kwh == pytest.approx(0.4)
    assert archive.extra_data["energy_is_approximate"] is True
    # Measured, and final: a later callback cannot replace it (review r1 MW-R4).
    assert archive.extra_data["energy_provenance"]["kind"] == "measured"
    assert archive.extra_data["energy_provenance"]["final"] is True


async def test_restore_retires_the_writer(db_session, printer_factory, factory):
    printer, plug, start, end = await _print(db_session, printer_factory)
    archive = await _archive(db_session, printer.id, plug, start, end, 10.0)
    measurement_buffer.retire()

    with _end_reading(10.3):
        await main._record_print_energy(archive.id, printer.id)

    await db_session.refresh(archive)
    assert archive.energy_kwh is None
    assert "energy_provenance" not in archive.extra_data
    # Nor a counter snapshot into the storage that replaced the old one.
    snapshots = await db_session.scalar(select(func.count()).select_from(SmartPlugEnergySnapshot))
    assert snapshots == 0


async def test_restore_retires_the_start_writer(db_session, printer_factory):
    printer = await printer_factory()
    await _plug(db_session, printer.id)
    archive = PrintArchive(printer_id=printer.id, filename="a.3mf", file_path="", file_size=1, status="printing")
    db_session.add(archive)
    await db_session.commit()
    measurement_buffer.retire()

    with _end_reading(10.0):
        assert await main._record_energy_start(archive, printer.id, db_session) is False

    assert await db_session.scalar(select(func.count()).select_from(SmartPlugEnergySnapshot)) == 0


async def test_the_start_is_not_taken_from_a_source_that_changed_under_its_read(db_session, printer_factory):
    printer = await printer_factory()
    await _plug(db_session, printer.id)
    archive = PrintArchive(printer_id=printer.id, filename="a.3mf", file_path="", file_size=1, status="printing")
    db_session.add(archive)
    await db_session.commit()

    async def rotate_during_read(p, db, *, force_read=False):
        await db.execute(
            text("UPDATE smart_plugs SET measurement_source_id = :t WHERE id = :p"), {"t": "c" * 32, "p": p.id}
        )
        return {"total": 10.0}

    with patch.object(main, "_get_plug_energy", side_effect=rotate_during_read):
        assert await main._record_energy_start(archive, printer.id, db_session) is False

    await db_session.refresh(archive)
    assert archive.energy_start_kwh is None


async def test_the_start_records_its_source_and_moment(db_session, printer_factory):
    printer = await printer_factory()
    plug = await _plug(db_session, printer.id)
    archive = PrintArchive(printer_id=printer.id, filename="a.3mf", file_path="", file_size=1, status="printing")
    db_session.add(archive)
    await db_session.commit()

    with _end_reading(10.0):
        assert await main._record_energy_start(archive, printer.id, db_session) is True

    await db_session.refresh(archive)
    assert archive.extra_data["energy_source_id"] == plug.measurement_source_id
    assert datetime.fromisoformat(archive.extra_data["energy_start_at"]).tzinfo is not None


# ---- the sweep and its one warning (A08, A16) -------------------------------------------------


async def test_a08_the_sweep_opens_one_episode_warns_once_and_closes_it_on_new_movement(db_session, factory):
    now = datetime.now(timezone.utc)
    plug = await _plug(db_session)
    await _user(db_session)
    await _power(db_session, plug.id, now - timedelta(hours=3), now, 200.0)
    for minutes in (180, 120, 90):
        await _snapshot(db_session, plug.id, now - timedelta(minutes=minutes), 10.0)
    watch = MeterWatch()

    assert await watch.sweep(factory, 60, force=True) == 1
    incident = (await db_session.execute(select(SmartPlugMeterIncident))).scalar_one()
    assert incident.status == "active" and incident.notified is True
    assert await _inbox_rows(db_session) == 1
    first_until = incident.flat_until

    # No new counter point: nothing evaluated, nothing repeated.
    assert await watch.sweep(factory, 60, force=True) == 0
    # A new flat point extends the episode without a second warning (a restart is the same: state is durable).
    await _snapshot(db_session, plug.id, now - timedelta(minutes=60), 10.0)
    assert await MeterWatch().sweep(factory, 60, force=True) == 1
    assert await _inbox_rows(db_session) == 1
    assert (await db_session.execute(select(func.count()).select_from(SmartPlugMeterIncident))).scalar() == 1
    await db_session.refresh(incident)
    assert incident.flat_until > first_until

    # The counter moves again: recovered.
    await _snapshot(db_session, plug.id, now - timedelta(minutes=30), 10.3)
    assert await watch.sweep(factory, 60, force=True) == 1
    await db_session.refresh(incident)
    assert incident.status == "closed" and incident.close_reason == "recovered"
    assert await _inbox_rows(db_session) == 1


async def test_a16_an_episode_with_nobody_subscribed_is_still_recorded(db_session, factory):
    now = datetime.now(timezone.utc)
    plug = await _plug(db_session)
    await _power(db_session, plug.id, now - timedelta(hours=2), now, 200.0)
    for minutes in (120, 60, 0):
        await _snapshot(db_session, plug.id, now - timedelta(minutes=minutes), 10.0)

    assert await MeterWatch().sweep(factory, 60, force=True) == 1

    incident = (await db_session.execute(select(SmartPlugMeterIncident))).scalar_one()
    assert incident.status == "active"
    assert await _inbox_rows(db_session) == 0


async def test_a07_a_counter_reset_is_neither_a_stall_nor_a_recovery(db_session, factory):
    now = datetime.now(timezone.utc)
    plug = await _plug(db_session)
    await _power(db_session, plug.id, now - timedelta(hours=3), now, 200.0)
    for minutes, total in ((180, 10.0), (120, 10.0), (60, 0.0), (0, 0.2)):
        await _snapshot(db_session, plug.id, now - timedelta(minutes=minutes), total)
    db_session.add(
        SmartPlugMeterIncident(
            plug_id=plug.id,
            source_id=TOKEN,
            status="active",
            opened_at=_naive(now - timedelta(hours=2)),
            flat_since=_naive(now - timedelta(hours=3)),
            flat_until=_naive(now - timedelta(hours=2)),
            total_kwh=10.0,
            notified=True,
        )
    )
    await db_session.commit()

    await MeterWatch().sweep(factory, 60, force=True)

    incident = (await db_session.execute(select(SmartPlugMeterIncident))).scalar_one()
    # The fall to 0.0 is a reset; the rise from 0.0 to 0.2 is the counter moving again AFTER the episode.
    assert incident.status == "closed" and incident.close_reason == "recovered"


async def test_meter_incidents_are_listed_for_the_plug_page(async_client: AsyncClient, db_session):
    plug = await _plug(db_session)
    now = datetime.now(timezone.utc)
    db_session.add(
        SmartPlugMeterIncident(
            plug_id=plug.id,
            source_id=TOKEN,
            status="active",
            opened_at=_naive(now),
            flat_since=_naive(now - timedelta(hours=1)),
            flat_until=_naive(now),
            total_kwh=10.0,
            evidence={"integral_wh": 200.0},
            notified=True,
        )
    )
    await db_session.commit()

    response = await async_client.get("/api/v1/smart-plugs/meter-incidents")

    assert response.status_code == 200, response.text
    [row] = response.json()
    assert row["plug_id"] == plug.id and row["evidence"]["integral_wh"] == 200.0


# ---- the flush and its source fence (A11, A12, A23, A35) ---------------------------------------


async def test_a11_a_reading_of_another_source_or_before_the_cutoff_is_dropped(db_session):
    now = datetime.now(timezone.utc)
    plug = await _plug(db_session, since=now - timedelta(minutes=10))
    measurement_buffer.record_power(plug.id, 50.0, source_token=TOKEN)
    measurement_buffer.record_power(plug.id, 60.0, source_token="z" * 32)
    with measurement_buffer._lock:
        measurement_buffer._power.append(
            buffer_module.PowerSample(plug.id, 70.0, now - timedelta(minutes=20), TOKEN, None)
        )
        # The very instant of the cutoff belongs to the source before.
        measurement_buffer._power.append(
            buffer_module.PowerSample(plug.id, 80.0, now - timedelta(minutes=10), TOKEN, None)
        )

    assert await flush_buffered(db_session) == 1

    rows = (await db_session.execute(select(SmartPlugPowerHistory.power))).scalars().all()
    assert rows == [50.0]


async def test_a12_a_failed_write_puts_the_batch_back(db_session, monkeypatch):
    plug_id = (await _plug(db_session)).id  # the rollback below expires the row
    measurement_buffer.record_power(plug_id, 50.0, source_token=TOKEN)

    async def fail(db, power):
        raise RuntimeError("database gone")

    from backend.app.services import measurement_history

    monkeypatch.setattr(measurement_history, "_write_power", fail)
    with pytest.raises(RuntimeError):
        await flush_buffered(db_session)
    await db_session.rollback()
    monkeypatch.undo()

    samples, _ = measurement_buffer.peek_power(plug_id)
    assert [(s.power, s.reason) for s in samples] == [(50.0, None)]
    assert await flush_buffered(db_session) == 1


async def test_a35_a_commit_of_unknown_outcome_leaves_the_moments_unusable(db_session, monkeypatch):
    plug = await _plug(db_session)
    measurement_buffer.record_power(plug.id, 50.0, source_token=TOKEN)
    real_commit = db_session.commit

    async def lost_answer():
        await real_commit()  # it did land...
        raise ConnectionError("...but the answer did not")

    monkeypatch.setattr(db_session, "commit", lost_answer)
    with pytest.raises(ConnectionError):
        await flush_buffered(db_session)
    monkeypatch.setattr(db_session, "commit", real_commit)

    samples, _ = measurement_buffer.peek_power(plug.id)
    assert [s.reason for s in samples] == [BATCH_UNKNOWN]
    assert await flush_buffered(db_session) == 1
    rows = (await db_session.execute(select(SmartPlugPowerHistory.power, SmartPlugPowerHistory.unusable_reason))).all()
    # The reading and its marker share the moment: the moment is unusable either way.
    assert sorted(rows, key=lambda r: r[1] or "") == [(50.0, None), (0.0, BATCH_UNKNOWN)]


async def test_an_invalid_value_is_kept_as_a_hole(db_session):
    plug = await _plug(db_session)
    measurement_buffer.record_power(plug.id, "nan", source_token=TOKEN)

    assert await flush_buffered(db_session) == 1

    row = (await db_session.execute(select(SmartPlugPowerHistory))).scalar_one()
    assert (row.power, row.unusable_reason) == (0.0, INVALID_INPUT)


async def test_a23_a_configuration_change_rotates_the_source_and_closes_the_episode(
    async_client: AsyncClient, db_session
):
    now = datetime.now(timezone.utc)
    plug = await _plug(db_session, plug_type="tasmota", ip_address="10.0.0.5", name="before")
    # A row stamped later than now (a clock that went back) must still fall before the new cutoff.
    future = now + timedelta(minutes=5)
    db_session.add(SmartPlugPowerHistory(plug_id=plug.id, power=1.0, recorded_at=_naive(future)))
    db_session.add(
        SmartPlugMeterIncident(
            plug_id=plug.id,
            source_id=TOKEN,
            status="active",
            opened_at=_naive(now),
            flat_since=_naive(now - timedelta(hours=1)),
            flat_until=_naive(now),
            total_kwh=10.0,
            notified=True,
        )
    )
    await db_session.commit()

    renamed = await async_client.patch(f"/api/v1/smart-plugs/{plug.id}", json={"name": "after"})
    assert renamed.status_code == 200, renamed.text
    await db_session.refresh(plug)
    assert plug.measurement_source_id == TOKEN  # a rename is the same meter

    moved = await async_client.patch(f"/api/v1/smart-plugs/{plug.id}", json={"ip_address": "10.0.0.6"})
    assert moved.status_code == 200, moved.text
    await db_session.commit()
    await db_session.refresh(plug)
    assert plug.measurement_source_id != TOKEN
    assert plug.measurement_source_since >= _naive(future)
    incident = (await db_session.execute(select(SmartPlugMeterIncident))).scalar_one()
    await db_session.refresh(incident)
    assert incident.status == "closed" and incident.close_reason == "source_changed"


async def test_deleting_a_plug_removes_its_episodes(async_client: AsyncClient, db_session):
    plug = await _plug(db_session, plug_type="tasmota", ip_address="10.0.0.7")
    now = datetime.now(timezone.utc)
    db_session.add(
        SmartPlugMeterIncident(
            plug_id=plug.id,
            source_id=TOKEN,
            status="closed",
            opened_at=_naive(now),
            flat_since=_naive(now),
            flat_until=_naive(now),
            total_kwh=1.0,
            notified=True,
        )
    )
    await db_session.commit()

    response = await async_client.delete(f"/api/v1/smart-plugs/{plug.id}")

    assert response.status_code == 200, response.text
    await db_session.commit()
    assert (await db_session.execute(select(SmartPlugMeterIncident))).first() is None


# ---- the chart (A33, A34) --------------------------------------------------------------------


def _bucket_start(hours_ago: float, bucket_seconds: int = 300) -> datetime:
    moment = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    epoch = moment.timestamp()
    return datetime.fromtimestamp(epoch - (epoch % bucket_seconds), tz=timezone.utc)


async def test_a33_a_bucket_holding_a_marker_is_a_hole_and_the_stats_skip_its_moment(
    async_client: AsyncClient, db_session
):
    plug = await _plug(db_session, plug_type="tasmota", ip_address="10.0.0.8")
    base = _bucket_start(3)
    rows = [
        (base + timedelta(seconds=10), 100.0, None),
        (base + timedelta(minutes=5, seconds=10), 900.0, None),  # a valid duplicate of a marked moment
        (base + timedelta(minutes=5, seconds=10), 0.0, "state_unknown"),
        (base + timedelta(minutes=5, seconds=40), 200.0, None),
        (base + timedelta(minutes=10, seconds=10), 300.0, None),
    ]
    for at, power, reason in rows:
        db_session.add(
            SmartPlugPowerHistory(plug_id=plug.id, power=power, recorded_at=_naive(at), unusable_reason=reason)
        )
    await db_session.commit()

    body = (await async_client.get(f"/api/v1/smart-plugs/{plug.id}/power-history?hours=24")).json()

    assert [p["power"] for p in body["points"]] == [100.0, None, 300.0]
    assert (body["min_power"], body["max_power"]) == (100.0, 300.0)


async def test_a34_a_marker_only_edge_still_shows_as_a_hole(async_client: AsyncClient, db_session):
    plug = await _plug(db_session, plug_type="tasmota", ip_address="10.0.0.9")
    base = _bucket_start(3)
    db_session.add(SmartPlugPowerHistory(plug_id=plug.id, power=100.0, recorded_at=_naive(base + timedelta(seconds=5))))
    db_session.add(
        SmartPlugPowerHistory(
            plug_id=plug.id,
            power=0.0,
            recorded_at=_naive(base + timedelta(minutes=10, seconds=5)),
            unusable_reason="buffer_loss",
        )
    )
    await db_session.commit()

    body = (await async_client.get(f"/api/v1/smart-plugs/{plug.id}/power-history?hours=24")).json()

    assert [p["power"] for p in body["points"]] == [100.0, None, None]
    assert (body["min_power"], body["avg_power"], body["max_power"]) == (100.0, 100.0, 100.0)


# ---- the migration (A32) ---------------------------------------------------------------------


async def test_a32_the_migration_seeds_a_source_after_every_old_row(tmp_path):
    from backend.app.migrations import m211_plug_meter_watch as m211

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'm211.db'}")
    future = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=1)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("CREATE TABLE smart_plugs (id INTEGER PRIMARY KEY, name VARCHAR(100))"))
            await conn.execute(
                text(
                    "CREATE TABLE smart_plug_power_history (id INTEGER PRIMARY KEY, plug_id INTEGER, "
                    "power FLOAT, recorded_at DATETIME)"
                )
            )
            await conn.execute(
                text(
                    "CREATE TABLE smart_plug_energy_snapshots (id INTEGER PRIMARY KEY, plug_id INTEGER, "
                    "lifetime_kwh FLOAT, recorded_at DATETIME)"
                )
            )
            await conn.execute(
                text(
                    "CREATE TABLE notification_templates (id INTEGER PRIMARY KEY, event_type VARCHAR(50) UNIQUE, "
                    "name VARCHAR(100), title_template TEXT, body_template TEXT, is_default BOOLEAN, "
                    "created_at DATETIME, updated_at DATETIME)"
                )
            )
            await conn.execute(text("CREATE TABLE settings (id INTEGER PRIMARY KEY, key VARCHAR(100), value TEXT)"))
            await conn.execute(text("INSERT INTO smart_plugs (id, name) VALUES (1, 'a'), (2, 'b')"))
            await conn.execute(
                text("INSERT INTO smart_plug_power_history (plug_id, power, recorded_at) VALUES (1, 5.0, :at)"),
                {"at": future},
            )
            await m211.upgrade(conn)
            await m211.upgrade(conn)  # safe to rerun

        sessions = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        await m211.seed(sessions)
        async with engine.begin() as conn:
            plugs = (
                await conn.execute(text("SELECT id, measurement_source_id, measurement_source_since FROM smart_plugs"))
            ).all()
            old = (await conn.execute(text("SELECT power, unusable_reason FROM smart_plug_power_history"))).all()
        first_tokens = {row[0]: row[1] for row in plugs}
        assert all(len(token) == 32 for token in first_tokens.values())
        assert first_tokens[1] != first_tokens[2]
        since = {row[0]: datetime.fromisoformat(str(row[2])) for row in plugs}
        assert since[1] >= future  # strictly after nothing old: the old row is at or before the cutoff
        assert old == [(5.0, None)]

        await m211.seed(sessions)  # a rerun keeps the tokens and adds no second template
        async with engine.begin() as conn:
            again = {
                r[0]: r[1] for r in (await conn.execute(text("SELECT id, measurement_source_id FROM smart_plugs")))
            }
            templates = (
                await conn.execute(
                    text("SELECT COUNT(*) FROM notification_templates WHERE event_type = :e"), {"e": EVENT}
                )
            ).scalar()
        assert again == first_tokens
        assert templates == 1
    finally:
        await engine.dispose()


# ---- what the readers are told (A17) ---------------------------------------------------------


async def _energy_archive(db, kwh, provenance=None, **extra):
    data = dict(extra)
    if provenance is not None:
        data["energy_provenance"] = provenance
    archive = PrintArchive(
        filename="part.3mf",
        file_path="",
        file_size=0,
        status="completed",
        quantity=1,
        energy_kwh=kwh,
        energy_cost=None if kwh is None else kwh * 0.2,
        extra_data=data,
    )
    db.add(archive)
    await db.commit()
    await db.refresh(archive)
    return archive


async def test_a17_an_archive_says_what_its_energy_figure_is(async_client: AsyncClient, db_session):
    estimated = await _energy_archive(
        db_session, 0.2, {"kind": "estimated", "coverage": 0.98, "final": True}, energy_is_approximate=True
    )
    unknown = await _energy_archive(
        db_session, None, {"kind": "unavailable", "unavailable_reason": "insufficient_history", "final": True}
    )
    recovered = await _energy_archive(db_session, 0.4, energy_is_approximate=True)
    measured = await _energy_archive(db_session, 0.1)
    none = await _energy_archive(db_session, None)

    async def fields(archive):
        body = (await async_client.get(f"/api/v1/archives/{archive.id}")).json()
        return body["energy_status"], body["energy_coverage"], body["energy_reason"]

    assert await fields(estimated) == ("estimated", 0.98, "meter_stalled")
    assert await fields(unknown) == ("unavailable", None, "insufficient_history")
    assert await fields(recovered) == ("approximate", None, None)
    assert await fields(measured) == ("measured", None, None)
    assert await fields(none) == (None, None, None)


async def test_a17_the_statistics_count_estimated_and_unknown_prints(async_client: AsyncClient, db_session):
    await _energy_archive(db_session, 0.2, {"kind": "estimated", "coverage": 0.98, "final": True})
    await _energy_archive(db_session, None, {"kind": "unavailable", "unavailable_reason": "unknown_end"})
    await _energy_archive(db_session, 0.1)

    totals = (await async_client.get("/api/v1/statistics/aggregate")).json()["totals"]
    overview = (await async_client.get("/api/v1/statistics/overview")).json()

    assert totals["energy_kwh"] == pytest.approx(0.3)
    assert (totals["energy_estimated"], totals["energy_unavailable"]) == (1, 1)
    assert overview["print_energy_kwh"] == pytest.approx(0.3)
    assert (overview["print_energy_estimated"], overview["print_energy_unavailable"]) == (1, 1)


# ---- review r1: recovery, a failed episode write, a late rotation, a refused flush, a policy change ----


async def _active_incident(db, plug, *, flat_since, flat_until, total=10.0):
    incident = SmartPlugMeterIncident(
        plug_id=plug.id,
        source_id=TOKEN,
        status="active",
        opened_at=_naive(flat_until),
        flat_since=_naive(flat_since),
        flat_until=_naive(flat_until),
        total_kwh=total,
        notified=True,
    )
    db.add(incident)
    await db.commit()
    return incident


async def test_an_episode_closes_on_the_next_rise_even_when_the_window_no_longer_proves_the_stall(db_session, factory):
    """W6: idle overnight is no suspicious run, yet the morning's rise is the recovery."""
    now = datetime.now(timezone.utc)
    plug = await _plug(db_session)
    incident = await _active_incident(
        db_session, plug, flat_since=now - timedelta(hours=30), flat_until=now - timedelta(hours=20)
    )
    await _power(db_session, plug.id, now - timedelta(hours=3), now, 5.0, step_s=120)  # standby
    for minutes, total in ((180, 10.0), (120, 10.0), (60, 10.0), (10, 10.02)):
        await _snapshot(db_session, plug.id, now - timedelta(minutes=minutes), total)

    assert await MeterWatch().sweep(factory, 60, force=True) == 1

    await db_session.refresh(incident)
    assert incident.status == "closed" and incident.close_reason == "recovered"


async def test_a_reset_then_a_rise_is_a_recovery(db_session, factory):
    """The recommended unplug restarts the counter lower; its first step after that is the counter moving."""
    now = datetime.now(timezone.utc)
    plug = await _plug(db_session)
    incident = await _active_incident(
        db_session, plug, flat_since=now - timedelta(hours=6), flat_until=now - timedelta(hours=4)
    )
    for minutes, total in ((120, 9.8), (60, 9.8), (10, 9.85)):
        await _snapshot(db_session, plug.id, now - timedelta(minutes=minutes), total)

    await MeterWatch().sweep(factory, 60, force=True)

    await db_session.refresh(incident)
    assert incident.status == "closed" and incident.close_reason == "recovered"


async def test_a_reset_alone_is_no_recovery(db_session, factory):
    now = datetime.now(timezone.utc)
    plug = await _plug(db_session)
    incident = await _active_incident(
        db_session, plug, flat_since=now - timedelta(hours=6), flat_until=now - timedelta(hours=4)
    )
    for minutes, total in ((120, 9.8), (10, 9.8)):
        await _snapshot(db_session, plug.id, now - timedelta(minutes=minutes), total)

    await MeterWatch().sweep(factory, 60, force=True)

    await db_session.refresh(incident)
    assert incident.status == "active"


async def test_a_print_after_a_reset_and_a_rise_is_measured_again(db_session, printer_factory, factory):
    printer, plug, start, end = await _print(db_session, printer_factory)
    await _active_incident(
        db_session, plug, flat_since=start - timedelta(hours=6), flat_until=start - timedelta(hours=4)
    )
    await _power(db_session, plug.id, start - timedelta(minutes=1), end + timedelta(minutes=1), 200.0)
    await _snapshot(db_session, plug.id, start - timedelta(hours=2), 9.5)
    await _snapshot(db_session, plug.id, start, 9.6)
    archive = await _archive(db_session, printer.id, plug, start, end, 9.6)

    with _end_reading(9.8):
        await main._record_print_energy(archive.id, printer.id)

    await db_session.refresh(archive)
    assert archive.energy_kwh == pytest.approx(0.2)
    # Measured, and final: a later callback cannot replace it (review r1 MW-R4).
    assert archive.extra_data["energy_provenance"]["kind"] == "measured"
    assert archive.extra_data["energy_provenance"]["final"] is True


async def test_a_failed_episode_write_does_not_cost_the_print_its_figure(
    db_session, printer_factory, factory, monkeypatch
):
    from backend.app.services import meter_watch as watch

    async def broken(*args, **kwargs):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(watch, "open_incident_from_print", broken)
    printer, plug, start, end = await _print(db_session, printer_factory)
    await _power(db_session, plug.id, start - timedelta(minutes=1), end + timedelta(minutes=1), 200.0)
    await _snapshot(db_session, plug.id, start, 10.0)
    await _snapshot(db_session, plug.id, start + timedelta(minutes=30), 10.0)
    archive = await _archive(db_session, printer.id, plug, start, end, 10.0)

    with _end_reading(10.0):
        await main._record_print_energy(archive.id, printer.id)

    await db_session.refresh(archive)
    assert archive.energy_kwh == pytest.approx(0.2, abs=1e-3)
    assert archive.extra_data["energy_provenance"]["kind"] == "estimated"


async def test_a_racing_episode_is_adopted_not_doubled(db_session, factory, monkeypatch):
    """The sweep and a print's energy both find the stall: the loser answers with the winner's episode."""
    from backend.app.services import meter_watch as watch
    from backend.app.services.meter_detector import Detection, FlatSeries
    from backend.app.services.power_integrator import Integration

    now = datetime.now(timezone.utc)
    plug = await _plug(db_session)
    real_apply = watch.MeterWatch.apply

    async def racing_apply(self, db, plug_, detection, incident, now_, counters=(), **kwargs):
        await db.execute(
            text(
                "INSERT INTO smart_plug_meter_incidents (plug_id, source_id, status, opened_at, flat_since, "
                "flat_until, total_kwh, notified) VALUES (:p, :s, 'active', :t, :t, :t, 10.0, :n)"
            ),
            {"p": plug_.id, "s": TOKEN, "t": _naive(now_), "n": True},
        )
        await db.commit()
        await real_apply(self, db, plug_, detection, incident, now_, counters, **kwargs)

    monkeypatch.setattr(watch.MeterWatch, "apply", racing_apply)
    integral = Integration(0.2, 3600, 3600, 60, 60, 0, 0, ())
    series = FlatSeries(now - timedelta(hours=1), now, 10.0, integral)

    winner = await watch.open_incident_from_print(factory, plug, Detection("suspicious", [series]), now)

    rows = (await db_session.execute(select(SmartPlugMeterIncident))).scalars().all()
    assert len(rows) == 1 and winner == rows[0].id


async def test_a_rotation_after_the_end_read_is_unknown_not_a_measured_zero(
    db_session, printer_factory, factory, monkeypatch
):
    from backend.app.services import energy_price

    printer, plug, start, end = await _print(db_session, printer_factory)
    await _power(db_session, plug.id, start - timedelta(minutes=1), end + timedelta(minutes=1), 200.0)
    await _snapshot(db_session, plug.id, start, 10.0)
    await _snapshot(db_session, plug.id, start + timedelta(minutes=30), 10.0)
    archive = await _archive(db_session, printer.id, plug, start, end, 10.0)
    real_load_history = energy_price.load_history

    async def rotate_then_read(db):
        # An operator saves a new topic between the end read's check and the assessment.
        await db.execute(
            text("UPDATE smart_plugs SET measurement_source_id = :t, measurement_source_since = :s WHERE id = :p"),
            {"t": "d" * 32, "s": _naive(datetime.now(timezone.utc)), "p": plug.id},
        )
        await db.commit()
        return await real_load_history(db)

    # The price read is the last thing between the end read's check and the assessment (m245: the
    # price history, where the setting used to be read).
    monkeypatch.setattr(energy_price, "load_history", rotate_then_read)
    with _end_reading(10.0):
        await main._record_print_energy(archive.id, printer.id)

    await db_session.refresh(archive)
    assert archive.energy_kwh is None
    assert archive.extra_data["energy_provenance"]["unavailable_reason"] == "source_changed"


async def test_a_refused_insert_puts_the_batch_back_unmarked(db_session, monkeypatch):
    """The rows are written before the commit: a refusal there is a known rollback, not an unknown outcome."""
    from sqlalchemy.exc import OperationalError

    plug_id = (await _plug(db_session)).id
    measurement_buffer.record_power(plug_id, 50.0, source_token=TOKEN)

    async def locked(*args, **kwargs):
        raise OperationalError("INSERT", {}, Exception("database is locked"))

    monkeypatch.setattr(db_session, "flush", locked)
    with pytest.raises(OperationalError):
        await flush_buffered(db_session)
    monkeypatch.undo()
    await db_session.rollback()

    samples, _ = measurement_buffer.peek_power(plug_id)
    assert [(s.power, s.reason) for s in samples] == [(50.0, None)]


async def test_a_new_threshold_or_interval_re_evaluates_the_plug(async_client: AsyncClient, db_session):
    """Spec r4: a policy change keeps the source but resets the scan cursor."""
    now = datetime.now(timezone.utc)
    plug = await _plug(db_session, plug_type="tasmota", ip_address="10.0.0.11", meter_watch_cursor=_naive(now))

    response = await async_client.patch(f"/api/v1/smart-plugs/{plug.id}", json={"meter_min_expected_wh": 250})

    assert response.status_code == 200, response.text
    await db_session.commit()
    await db_session.refresh(plug)
    assert plug.meter_watch_cursor is None
    assert plug.measurement_source_id == TOKEN


# ---- Codex review r1 (MW-R1..R6) ---------------------------------------------------------------


@pytest.fixture
def real_sessions(test_engine, monkeypatch):
    """Separate sessions on the test engine: a rotation from another session is a real interleaving."""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    sessions = async_sessionmaker(test_engine, expire_on_commit=False)
    monkeypatch.setattr(main, "async_session", sessions)
    return sessions


async def _rotate(sessions, plug_id, ip="192.0.2.77"):
    from backend.app.services.meter_source import rotate_source, source_guard

    async with source_guard(), sessions() as db:
        plug = await db.get(SmartPlug, plug_id)
        plug.ip_address = ip
        await rotate_source(db, plug)
        await db.commit()


async def _stalled_print(db, printer_factory):
    """An hour at 200 W over a flat counter: the estimate is 0.2 kWh."""
    printer, plug, start, end = await _print(db, printer_factory)
    await _power(db, plug.id, start - timedelta(minutes=1), end + timedelta(minutes=1), 200.0)
    await _snapshot(db, plug.id, start, 10.0)
    await _snapshot(db, plug.id, start + timedelta(minutes=30), 10.0)
    archive = await _archive(db, printer.id, plug, start, end, 10.0)
    return printer, plug, archive


async def _archive_row(sessions, archive_id):
    async with sessions() as db:
        return await db.get(PrintArchive, archive_id)


async def test_missing_older_history_does_not_turn_complete_print_into_zero(db_session, printer_factory, factory):
    """MW-R1: a reading an hour before the print with no history beside it hid the print's proven hour."""
    printer, plug, start, end = await _print(db_session, printer_factory)
    await _power(db_session, plug.id, start, end, 200.0)
    for moment in (start - timedelta(hours=1), start, start + timedelta(minutes=30)):
        await _snapshot(db_session, plug.id, moment, 10.0)
    archive = await _archive(db_session, printer.id, plug, start, end, 10.0)

    with _end_reading(10.0):
        await main._record_print_energy(archive.id, printer.id)

    await db_session.refresh(archive)
    assert archive.energy_kwh == pytest.approx(0.2, abs=1e-3)
    assert archive.extra_data["energy_provenance"]["kind"] == "estimated"


async def test_source_rotation_during_assessment_cannot_write_old_estimate(
    db_session, printer_factory, real_sessions, monkeypatch
):
    """MW-R2: the source is checked again under the archive write, not only before the assessment."""
    from backend.app.services import meter_watch as watch

    printer, plug, archive = await _stalled_print(db_session, printer_factory)
    original = watch.assess_print_window

    async def rotate_after(*args, **kwargs):
        answer = await original(*args, **kwargs)
        assert answer.kind == "estimated"
        await _rotate(real_sessions, plug.id)
        return answer

    monkeypatch.setattr(watch, "assess_print_window", rotate_after)
    with _end_reading(10.0):
        await main._record_print_energy(archive.id, printer.id)

    row = await _archive_row(real_sessions, archive.id)
    assert row.energy_kwh is None
    assert row.extra_data["energy_provenance"]["unavailable_reason"] == "source_changed"


async def test_source_rotation_during_assessment_cannot_write_old_measurement(
    db_session, printer_factory, real_sessions, monkeypatch
):
    from backend.app.services import meter_watch as watch

    printer, plug, start, end = await _print(db_session, printer_factory)
    await _snapshot(db_session, plug.id, start, 10.0)
    archive = await _archive(db_session, printer.id, plug, start, end, 10.0)
    original = watch.assess_print_window

    async def rotate_after(*args, **kwargs):
        answer = await original(*args, **kwargs)
        assert answer.kind == "measured"
        await _rotate(real_sessions, plug.id)
        return answer

    monkeypatch.setattr(watch, "assess_print_window", rotate_after)
    with _end_reading(10.2):
        await main._record_print_energy(archive.id, printer.id)

    row = await _archive_row(real_sessions, archive.id)
    assert row.energy_kwh is None
    assert row.extra_data["energy_provenance"]["unavailable_reason"] == "source_changed"


async def test_a_rotation_just_before_the_write_of_a_pre_watch_archive_is_unknown(
    db_session, printer_factory, real_sessions, monkeypatch
):
    """A legacy baseline knows no source; the end read's token is what the write must still find."""
    from backend.app.services import energy_price

    printer, plug, start, end = await _print(db_session, printer_factory)
    archive = PrintArchive(
        printer_id=printer.id,
        filename="a.3mf",
        file_path="x/a.3mf",
        file_size=1,
        status="completed",
        completed_at=_naive(end),
        energy_start_kwh=10.0,
        extra_data={"energy_plug_id": plug.id},
    )
    db_session.add(archive)
    await db_session.commit()
    real_load_history = energy_price.load_history

    async def rotate_then_read(db):
        await _rotate(real_sessions, plug.id)
        return await real_load_history(db)

    # The price read is the last thing between the end read's check and the assessment (m245: the
    # price history, where the setting used to be read).
    monkeypatch.setattr(energy_price, "load_history", rotate_then_read)
    with _end_reading(10.3):
        await main._record_print_energy(archive.id, printer.id)

    row = await _archive_row(real_sessions, archive.id)
    assert row.energy_kwh is None
    assert row.extra_data["energy_provenance"]["unavailable_reason"] == "source_changed"


async def test_final_measured_result_is_not_overwritten_by_later_callback(db_session, printer_factory, factory):
    """MW-R4: a later callback reads a later counter -- idle draw or the next job, never this print."""
    printer, plug, start, end = await _print(db_session, printer_factory)
    await _snapshot(db_session, plug.id, start, 10.0)
    archive = await _archive(db_session, printer.id, plug, start, end, 10.0)

    with _end_reading(10.1):
        await main._record_print_energy(archive.id, printer.id)
    with _end_reading(10.2):
        await main._record_print_energy(archive.id, printer.id)

    await db_session.refresh(archive)
    assert archive.energy_kwh == pytest.approx(0.1)
    record = archive.extra_data["energy_provenance"]
    assert (record["kind"], record["final"]) == ("measured", True)


async def test_a_final_unknown_figure_is_not_overwritten(db_session, printer_factory, factory):
    printer, plug, start, end = await _print(db_session, printer_factory)
    archive = await _archive(db_session, printer.id, plug, start, end, 10.0, source="b" * 32)
    with _end_reading(10.3):
        await main._record_print_energy(archive.id, printer.id)
    await db_session.execute(
        text("UPDATE print_archives SET extra_data = :e WHERE id = :a"),
        {
            "e": json.dumps(
                {
                    "energy_plug_id": plug.id,
                    "energy_source_id": TOKEN,
                    "energy_start_at": start.isoformat(),
                    "energy_provenance": {"kind": "unavailable", "unavailable_reason": "source_changed", "final": True},
                }
            ),
            "a": archive.id,
        },
    )
    await db_session.commit()

    with _end_reading(10.4):
        await main._record_print_energy(archive.id, printer.id)

    await db_session.refresh(archive)
    assert archive.energy_kwh is None
    assert archive.extra_data["energy_provenance"]["unavailable_reason"] == "source_changed"


async def test_a_manual_reconstruction_is_never_overwritten(db_session, printer_factory, factory):
    """The 2026-09-04 reconstructions carry their own marks and no provenance: they are the operator's."""
    printer, plug, start, end = await _print(db_session, printer_factory)
    archive = await _archive(
        db_session,
        printer.id,
        plug,
        start,
        end,
        10.0,
        energy_is_approximate=True,
        energy_reconstructed_from="power_history",
    )
    archive.energy_kwh = 0.31
    await db_session.commit()

    with _end_reading(10.5):
        await main._record_print_energy(archive.id, printer.id)

    await db_session.refresh(archive)
    assert archive.energy_kwh == pytest.approx(0.31)
    assert "energy_provenance" not in archive.extra_data


async def test_start_baseline_respects_clock_cutoff(db_session, printer_factory):
    """MW-R5: after the clock went back, the source's cutoff can lie ahead of now; nothing before it counts."""
    printer = await printer_factory()
    await _plug(db_session, printer.id, since=datetime.now(timezone.utc) + timedelta(hours=1))
    archive = PrintArchive(printer_id=printer.id, filename="a.3mf", file_path="", file_size=1, status="printing")
    db_session.add(archive)
    await db_session.commit()

    with _end_reading(10.0):
        assert await main._record_energy_start(archive, printer.id, db_session) is False

    await db_session.refresh(archive)
    assert archive.energy_start_kwh is None
    assert await db_session.scalar(select(func.count()).select_from(SmartPlugEnergySnapshot)) == 0


async def test_an_end_read_before_the_cutoff_is_unknown_and_stores_no_snapshot(db_session, printer_factory, factory):
    printer, plug, start, end = await _print(db_session, printer_factory)
    archive = await _archive(db_session, printer.id, plug, start, end, 10.0)
    plug.measurement_source_since = _naive(datetime.now(timezone.utc) + timedelta(hours=1))
    await db_session.commit()

    with _end_reading(10.2):
        await main._record_print_energy(archive.id, printer.id)

    await db_session.refresh(archive)
    assert archive.energy_kwh is None
    assert archive.extra_data["energy_provenance"]["unavailable_reason"] == "clock_before_source"
    assert await db_session.scalar(select(func.count()).select_from(SmartPlugEnergySnapshot)) == 0


async def test_rotated_source_does_not_publish_old_episode_and_leave_it_active(db_session, real_sessions, monkeypatch):
    """MW-R6: a rotation while the sweep reads history; the new source has no counter point yet."""
    from backend.app.services import meter_watch as watch

    now = datetime.now(timezone.utc)
    plug = await _plug(db_session)
    await _user(db_session)
    await _power(db_session, plug.id, now - timedelta(hours=2), now, 200.0)
    for minutes in (120, 60, 5):
        await _snapshot(db_session, plug.id, now - timedelta(minutes=minutes), 10.0)
    original = watch.read_history

    async def rotate_after_read(*args, **kwargs):
        history = await original(*args, **kwargs)
        await _rotate(real_sessions, plug.id)
        return history

    monkeypatch.setattr(watch, "read_history", rotate_after_read)
    await MeterWatch()._evaluate_plug(real_sessions, plug.id, 60)
    monkeypatch.setattr(watch, "read_history", original)
    await MeterWatch()._evaluate_plug(real_sessions, plug.id, 60)

    async with real_sessions() as db:
        active = (
            (await db.execute(select(SmartPlugMeterIncident).where(SmartPlugMeterIncident.status == "active")))
            .scalars()
            .all()
        )
        inbox = await db.scalar(
            select(func.count()).select_from(UserNotification).where(UserNotification.event_type == EVENT)
        )
    assert active == []
    assert inbox == 0  # never a warning for a configuration that was already discarded


async def test_an_old_source_episode_closes_without_a_new_counter_point(
    async_client: AsyncClient, db_session, real_sessions
):
    """However it got there, an episode of a discarded source is closed and never listed."""
    now = datetime.now(timezone.utc)
    plug = await _plug(db_session, since=now)
    await _active_incident(db_session, plug, flat_since=now - timedelta(hours=3), flat_until=now - timedelta(hours=2))
    await db_session.execute(text("UPDATE smart_plug_meter_incidents SET source_id = :s"), {"s": "e" * 32})
    await db_session.commit()

    listed = (await async_client.get("/api/v1/smart-plugs/meter-incidents")).json()
    assert listed == []

    await MeterWatch().sweep(real_sessions, 60, force=True)

    async with real_sessions() as db:
        incident = (await db.execute(select(SmartPlugMeterIncident))).scalar_one()
    assert (incident.status, incident.close_reason) == ("closed", "source_changed")


async def test_unknown_commit_markers_survive_overflow_through_the_database(db_session, monkeypatch):
    """MW-R3 end to end: a commit that landed but whose answer was lost, an overflow while it was in
    flight, the next flush, and a restart -- the batch's moments stay unusable throughout."""
    from backend.app.services import meter_watch as watch
    from backend.app.services.meter_source import Cadence
    from backend.app.services.power_integrator import integrate

    monkeypatch.setattr(buffer_module, "MAX_BUFFERED", 101)
    plug_id = (await _plug(db_session)).id
    start = datetime.now(timezone.utc) - timedelta(hours=5)
    moments = [start + timedelta(minutes=i) for i in range(202)]
    for moment in moments[:101]:
        monkeypatch.setattr(buffer_module, "_now", lambda m=moment: m)
        measurement_buffer.record_power(plug_id, 200.0, source_token=TOKEN)
    real_commit = db_session.commit

    async def landed_but_lost():
        await real_commit()
        for moment in moments[101:]:  # reports keep arriving while the answer is lost
            monkeypatch.setattr(buffer_module, "_now", lambda m=moment: m)
            measurement_buffer.record_power(plug_id, 200.0, source_token=TOKEN)
        raise ConnectionError("the answer was lost")

    monkeypatch.setattr(db_session, "commit", landed_but_lost)
    with pytest.raises(ConnectionError):
        await flush_buffered(db_session)
    monkeypatch.setattr(db_session, "commit", real_commit)
    await flush_buffered(db_session)  # the markers and the new readings land

    measurement_buffer.drain()  # a restart: only the database remains
    plug = await db_session.get(SmartPlug, plug_id)
    history = await watch.read_history(
        lambda: _SessionProxy(db_session), plug, moments[0], moments[100], Cadence(60, 180, 180)
    )
    window = integrate(history.power, moments[0], moments[100], gap_limit=180, edge_limit=180)
    assert not window.sufficient, window


# ---- review r2 MW2-R1 / MW2-R2 -----------------------------------------------------------------


async def test_review_r2_writer_preserves_heavy_print_despite_old_quiet_history(db_session, printer_factory, factory):
    """MW2-R1 end to end: two quiet hours long before the print must not hide the print's 200 Wh."""
    printer, plug, start, end = await _print(db_session, printer_factory)
    await _power(db_session, plug.id, start - timedelta(hours=4), start - timedelta(hours=2), 10.0)
    await _power(db_session, plug.id, start, end, 200.0)
    for hours in (4, 3, 2, 1):
        await _snapshot(db_session, plug.id, start - timedelta(hours=hours), 10.0)
    await _snapshot(db_session, plug.id, start, 10.0)
    archive = await _archive(db_session, printer.id, plug, start, end, 10.0)

    with _end_reading(10.0):
        await main._record_print_energy(archive.id, printer.id)

    await db_session.refresh(archive)
    assert archive.energy_kwh == pytest.approx(0.2, abs=1e-3)
    assert archive.extra_data["energy_provenance"]["kind"] == "estimated"


async def _watched_plug(db, *, min_wh=None, mqtt_interval=None):
    """A plug whose last two hours are flat under 200 W -- 400 Wh the counter missed."""
    now = datetime.now(timezone.utc)
    plug = await _plug(db, meter_min_expected_wh=min_wh, mqtt_expected_power_interval_seconds=mqtt_interval)
    await _power(db, plug.id, now - timedelta(hours=2), now, 200.0)
    for minutes in (120, 60, 5):
        await _snapshot(db, plug.id, now - timedelta(minutes=minutes), 10.0)
    return plug


async def _change_policy(sessions, plug_id, **fields):
    """The real plug route, in a session of its own."""
    from backend.app.api.routes.smart_plugs import update_smart_plug
    from backend.app.schemas.smart_plug import SmartPlugUpdate

    async with sessions() as db:
        await update_smart_plug(plug_id, SmartPlugUpdate(**fields), db, None)


async def _episodes(sessions):
    async with sessions() as db:
        active = (
            (await db.execute(select(SmartPlugMeterIncident).where(SmartPlugMeterIncident.status == "active")))
            .scalars()
            .all()
        )
        inbox = await db.scalar(
            select(func.count()).select_from(UserNotification).where(UserNotification.event_type == EVENT)
        )
        plug = (await db.execute(select(SmartPlug))).scalar_one()
    return active, inbox, plug


async def _sweep_changing_policy_after_read(sessions, monkeypatch, plug_id, **fields):
    from backend.app.services import meter_watch as watch

    original = watch.read_history

    async def change_after_read(*args, **kwargs):
        history = await original(*args, **kwargs)
        await _change_policy(sessions, plug_id, **fields)
        return history

    monkeypatch.setattr(watch, "read_history", change_after_read)
    concluded = await MeterWatch()._evaluate_plug(sessions, plug_id, 60)
    monkeypatch.setattr(watch, "read_history", original)
    return concluded


async def test_review_r2_policy_change_during_read_does_not_open_old_threshold_episode(
    db_session, real_sessions, monkeypatch
):
    """MW2-R2: the threshold rises to 500 Wh while the sweep reads 400 Wh -- no episode, no warning, and
    the route's cursor reset survives, so the next sweep evaluates under the new threshold."""
    plug = await _watched_plug(db_session)
    await _user(db_session)

    assert (
        await _sweep_changing_policy_after_read(real_sessions, monkeypatch, plug.id, meter_min_expected_wh=500) is False
    )
    active, inbox, current = await _episodes(real_sessions)
    assert (active, inbox, current.meter_watch_cursor) == ([], 0, None)

    await MeterWatch()._evaluate_plug(real_sessions, plug.id, 60)
    active, inbox, current = await _episodes(real_sessions)
    assert (active, inbox) == ([], 0)
    assert current.meter_watch_cursor is not None  # evaluated, under 500 Wh


async def test_review_r2_a_lowered_threshold_is_evaluated_again_not_lost(db_session, real_sessions, monkeypatch):
    plug = await _watched_plug(db_session, min_wh=1000.0)
    await _user(db_session)

    assert (
        await _sweep_changing_policy_after_read(real_sessions, monkeypatch, plug.id, meter_min_expected_wh=200) is False
    )
    active, _, current = await _episodes(real_sessions)
    assert (active, current.meter_watch_cursor) == ([], None)

    await MeterWatch()._evaluate_plug(real_sessions, plug.id, 60)
    active, inbox, _ = await _episodes(real_sessions)
    assert len(active) == 1 and inbox == 1


async def test_review_r2_an_mqtt_interval_change_during_read_discards_the_evaluation(
    db_session, real_sessions, monkeypatch
):
    plug = await _watched_plug(db_session)

    assert (
        await _sweep_changing_policy_after_read(
            real_sessions, monkeypatch, plug.id, mqtt_expected_power_interval_seconds=60
        )
        is False
    )
    active, _, current = await _episodes(real_sessions)
    assert (active, current.meter_watch_cursor) == ([], None)


async def test_review_r2_a_policy_change_cannot_land_between_the_check_and_the_commit(
    db_session, real_sessions, monkeypatch
):
    """The barrier: the route waits for the sweep's commit, then its cursor reset stands."""
    import asyncio

    from backend.app.services import meter_watch as watch

    plug = await _watched_plug(db_session)
    real_apply = watch.MeterWatch.apply
    route = {}

    async def apply_while_the_route_tries(self, db, plug_, detection, incident, now_, counters=(), **kwargs):
        route["task"] = asyncio.create_task(_change_policy(real_sessions, plug_.id, meter_min_expected_wh=500))
        await asyncio.sleep(0.2)
        route["blocked"] = not route["task"].done()
        await real_apply(self, db, plug_, detection, incident, now_, counters, **kwargs)

    monkeypatch.setattr(watch.MeterWatch, "apply", apply_while_the_route_tries)
    assert await MeterWatch()._evaluate_plug(real_sessions, plug.id, 60) is True
    await route["task"]

    assert route["blocked"] is True
    _, _, current = await _episodes(real_sessions)
    assert (current.meter_min_expected_wh, current.meter_watch_cursor) == (500, None)


async def test_review_r2_a_print_opens_no_episode_under_a_policy_it_did_not_assess(db_session, real_sessions):
    from backend.app.services import meter_watch as watch
    from backend.app.services.meter_detector import Detection, FlatSeries
    from backend.app.services.power_integrator import Integration

    now = datetime.now(timezone.utc)
    plug = await _plug(db_session)
    await _user(db_session)
    assessed = SmartPlug(
        id=plug.id,
        measurement_source_id=plug.measurement_source_id,
        measurement_source_since=plug.measurement_source_since,
        meter_min_expected_wh=None,
        mqtt_expected_power_interval_seconds=None,
    )
    await _change_policy(real_sessions, plug.id, meter_min_expected_wh=500)
    series = FlatSeries(now - timedelta(hours=1), now, 10.0, Integration(0.2, 3600, 3600, 60, 60, 0, 0, ()))

    opened = await watch.open_incident_from_print(real_sessions, assessed, Detection("suspicious", [series]), now)

    active, inbox, _ = await _episodes(real_sessions)
    assert (opened, active, inbox) == (None, [], 0)


# ---- plan T8 / A20: the long computations leave the event loop ---------------------------------


async def test_the_history_s_computation_runs_off_the_event_loop(db_session, printer_factory, factory, monkeypatch):
    """A week of five-second readings is seconds of pure Python: on the loop it stalled the whole
    server for 4.7 s (measured 2026-10-27). Normalising, detecting and integrating run in a thread."""
    import threading

    from backend.app.services import meter_watch as watch

    loop_thread = threading.get_ident()
    seen: dict[str, int] = {}

    def spy(name, real):
        def wrapped(*args, **kwargs):
            seen[name] = threading.get_ident()
            return real(*args, **kwargs)

        return wrapped

    monkeypatch.setattr(watch, "normalize", spy("normalize", watch.normalize))
    monkeypatch.setattr(watch, "detect", spy("detect", watch.detect))
    monkeypatch.setattr(watch, "integrate", spy("integrate", watch.integrate))
    printer, plug, archive = await _stalled_print(db_session, printer_factory)

    with _end_reading(10.0):
        await main._record_print_energy(archive.id, printer.id)

    await db_session.refresh(archive)
    assert archive.energy_kwh == pytest.approx(0.2, abs=1e-3)
    assert set(seen) == {"normalize", "detect", "integrate"}
    assert all(ident != loop_thread for ident in seen.values()), seen


async def test_the_sweep_s_detection_runs_off_the_event_loop(db_session, factory, monkeypatch):
    import threading

    from backend.app.services import meter_watch as watch

    loop_thread = threading.get_ident()
    seen = []
    real = watch.detect

    def spy(*args, **kwargs):
        seen.append(threading.get_ident())
        return real(*args, **kwargs)

    monkeypatch.setattr(watch, "detect", spy)
    plug = await _watched_plug(db_session)

    assert await MeterWatch()._evaluate_plug(factory, plug.id, 60) is True
    assert seen and all(ident != loop_thread for ident in seen)


async def test_a_history_over_budget_is_refused_before_it_is_read(db_session, test_engine, monkeypatch):
    """A20: 691 200 one-second readings took 76 s to read up to the budget before refusing. The rows
    are counted first; over the budget, not one chunk is read, and the answer is insufficient_budget."""
    from sqlalchemy import event

    from backend.app.services import meter_watch as watch
    from backend.app.services.meter_source import Cadence

    monkeypatch.setattr(watch, "MAX_POWER_ROWS", 50)
    monkeypatch.setattr(watch, "CHUNK_ROWS", 10)
    now = datetime.now(timezone.utc)
    plug = await _plug(db_session)
    await _power(db_session, plug.id, now - timedelta(minutes=200), now, 200.0)
    chunks = []

    def count(conn, cursor, statement, parameters, context, executemany):
        if "smart_plug_power_history" in statement and "LIMIT" in statement.upper():
            chunks.append(statement)

    event.listen(test_engine.sync_engine, "before_cursor_execute", count)
    try:
        with pytest.raises(watch.BudgetExceeded):
            await watch.read_history(
                lambda: _SessionProxy(db_session), plug, now - timedelta(hours=4), now, Cadence(60, 180, 180)
            )
    finally:
        event.remove(test_engine.sync_engine, "before_cursor_execute", count)
    assert chunks == []


# ---- the rest of the acceptance matrix (A06, A09, A14, A15, A18, A29) ---------------------------


async def test_a06_a_neighbour_decides_nothing(db_session, factory):
    """Two plugs under the same load: only the one whose own counter stood still is suspected."""
    now = datetime.now(timezone.utc)
    stalled = await _plug(db_session, name="stalled")
    healthy = await _plug(db_session, name="healthy")
    for plug in (stalled, healthy):
        await _power(db_session, plug.id, now - timedelta(hours=3), now, 200.0)
    for minutes in (180, 120, 90):
        await _snapshot(db_session, stalled.id, now - timedelta(minutes=minutes), 10.0)
        await _snapshot(db_session, healthy.id, now - timedelta(minutes=minutes), 20.0 + (180 - minutes) / 300)

    assert await MeterWatch().sweep(factory, 60, force=True) == 2

    incidents = (await db_session.execute(select(SmartPlugMeterIncident))).scalars().all()
    assert [incident.plug_id for incident in incidents] == [stalled.id]


async def test_a09_an_estimate_never_reaches_the_counter_or_a_range_total(db_session, printer_factory, factory):
    from backend.app.services.statistics.energy import sum_snapshot_deltas

    def counter_rows():
        return select(SmartPlugEnergySnapshot.recorded_at, SmartPlugEnergySnapshot.lifetime_kwh).order_by(
            SmartPlugEnergySnapshot.id
        )

    printer, plug, archive = await _stalled_print(db_session, printer_factory)
    before = (await db_session.execute(counter_rows())).all()
    power_rows = await db_session.scalar(select(func.count()).select_from(SmartPlugPowerHistory))

    with _end_reading(10.0):
        await main._record_print_energy(archive.id, printer.id)

    await db_session.refresh(archive)
    assert archive.energy_kwh == pytest.approx(0.2, abs=1e-3)
    after = (await db_session.execute(counter_rows())).all()
    assert after[: len(before)] == before
    # What the end read wrote is what the counter said, never the counter plus the estimate.
    assert {row.lifetime_kwh for row in after} == {10.0}
    assert await db_session.scalar(select(func.count()).select_from(SmartPlugPowerHistory)) == power_rows
    total, _ = await sum_snapshot_deltas(db_session, dt_from=None, dt_to=None)
    assert total == pytest.approx(0.0)


async def _tariff(db, value: str):
    from backend.app.models.settings import Settings

    row = (await db.execute(select(Settings).where(Settings.key == "energy_cost_per_kwh"))).scalar_one_or_none()
    if row is None:
        db.add(Settings(key="energy_cost_per_kwh", value=value))
    else:
        row.value = value
    await db.commit()


async def test_a14_a_later_print_and_a_new_tariff_leave_an_earlier_figure_alone(db_session, printer_factory, factory):
    """Two prints back to back over one flat counter: each is priced at the tariff of its own end, and
    neither the next print nor a late callback of the first moves the first print's window."""
    printer = await printer_factory()
    plug = await _plug(db_session, printer.id)
    base = datetime.now(timezone.utc) - timedelta(hours=3)
    await _power(db_session, plug.id, base - timedelta(minutes=1), base + timedelta(minutes=121), 200.0)
    for minutes in (0, 30, 90):
        await _snapshot(db_session, plug.id, base + timedelta(minutes=minutes), 10.0)
    first = await _archive(db_session, printer.id, plug, base, base + timedelta(minutes=60), 10.0)
    second = await _archive(
        db_session, printer.id, plug, base + timedelta(minutes=60), base + timedelta(minutes=120), 10.0
    )

    await _tariff(db_session, "0.20")
    with _end_reading(10.0):
        await main._record_print_energy(first.id, printer.id)
    await db_session.refresh(first)
    settled = (first.energy_kwh, first.energy_cost, dict(first.extra_data))
    assert first.energy_cost == pytest.approx(first.energy_kwh * 0.20)

    await _tariff(db_session, "0.50")
    with _end_reading(10.0):
        await main._record_print_energy(second.id, printer.id)
        await main._record_print_energy(first.id, printer.id)  # a late callback of the first

    await db_session.refresh(first)
    await db_session.refresh(second)
    assert (first.energy_kwh, first.energy_cost, first.extra_data) == settled
    assert second.energy_kwh == pytest.approx(0.2, abs=1e-3)
    assert second.energy_cost == pytest.approx(second.energy_kwh * 0.50)


async def test_a15_a_print_never_waits_for_a_sweep_that_is_still_evaluating(
    db_session, printer_factory, real_sessions, monkeypatch
):
    """The evaluation runs outside the source lock: while a sweep is half way through a plug, a print's
    start reading and the history flush go through -- the watch is no gate on the print path."""
    import asyncio
    import threading

    from backend.app.services import meter_watch as watch

    printer = await printer_factory()
    plug = await _plug(db_session, printer.id)
    now = datetime.now(timezone.utc)
    await _power(db_session, plug.id, now - timedelta(hours=2), now, 200.0)
    for minutes in (120, 60, 5):
        await _snapshot(db_session, plug.id, now - timedelta(minutes=minutes), 10.0)
    loop = asyncio.get_running_loop()
    evaluating = asyncio.Event()
    release = threading.Event()
    real_detect = watch.detect

    def held_detect(*args, **kwargs):
        loop.call_soon_threadsafe(evaluating.set)
        release.wait(30)
        return real_detect(*args, **kwargs)

    monkeypatch.setattr(watch, "detect", held_detect)
    sweep = asyncio.create_task(MeterWatch().sweep(real_sessions, 60, force=True))
    try:
        await asyncio.wait_for(evaluating.wait(), 10)
        archive = PrintArchive(printer_id=printer.id, filename="a.3mf", file_path="", file_size=1, status="printing")
        db_session.add(archive)
        await db_session.commit()
        with _end_reading(10.0):
            assert await asyncio.wait_for(main._record_energy_start(archive, printer.id, db_session), 5) is True
        measurement_buffer.record_power(plug.id, 200.0, source_token=TOKEN)
        async with real_sessions() as db:
            assert await asyncio.wait_for(flush_buffered(db), 5) == 1
        assert not sweep.done()
    finally:
        release.set()
        await sweep


@pytest.mark.parametrize(
    ("plug_type", "fields"),
    [
        ("mqtt", {}),
        ("tasmota", {"ip_address": "192.0.2.20"}),
        ("rest", {"rest_status_url": "http://192.0.2.21/status"}),
        ("home_assistant", {"ha_entity_id": "switch.printer"}),
        ("zigbee", {}),
    ],
)
async def test_a18_the_watch_never_asks_a_device(plug_type, fields, db_session, factory, monkeypatch):
    """Each of the five plug types is judged from what is already stored: the sweep resolves no driver
    -- no reading, no refresh, no switching."""
    from backend.app.services.smart_plug_manager import smart_plug_manager

    asked = []

    async def no_device(*args, **kwargs):
        asked.append(args)
        raise AssertionError("the meter watch asked a device")

    monkeypatch.setattr(smart_plug_manager, "get_service_for_plug", no_device)
    now = datetime.now(timezone.utc)
    plug = await _plug(db_session, plug_type=plug_type, **fields)
    await _power(db_session, plug.id, now - timedelta(hours=2), now, 200.0)
    for minutes in (120, 60, 5):
        await _snapshot(db_session, plug.id, now - timedelta(minutes=minutes), 10.0)

    assert await MeterWatch().sweep(factory, 60, force=True) == 1

    incident = (await db_session.execute(select(SmartPlugMeterIncident))).scalar_one()
    assert (incident.plug_id, incident.status) == (plug.id, "active")
    assert asked == []


def _interleavings() -> list[str]:
    """Every order of the flush's hand-off D (take into flight) < C (commit) < A (acknowledge) with the
    reader's M (memory copy) < Q (fresh read of the database): ten (consilium r3, O12)."""
    from itertools import combinations

    orders = []
    for m, q in combinations(range(5), 2):
        handoff = iter("DCA")
        orders.append("".join("M" if slot == m else "Q" if slot == q else next(handoff) for slot in range(5)))
    return orders


async def _handoff_step(step: str, sessions, state: dict):
    from backend.app.services.measurement_history import _write_power

    if step == "D":
        state["taken"] = measurement_buffer.take_power()
    elif step == "C":
        async with sessions() as db:
            await _write_power(db, state["taken"])
            await db.commit()
    elif step == "A":
        measurement_buffer.ack_power()


@pytest.mark.parametrize("order", _interleavings())
async def test_a29_a_reading_is_never_lost_whatever_the_flush_does_meanwhile(
    order, db_session, real_sessions, monkeypatch
):
    from backend.app.services import meter_watch as watch
    from backend.app.services.meter_source import cadence_of

    plug = await _plug(db_session)
    measurement_buffer.record_power(plug.id, 200.0, source_token=TOKEN)
    state: dict = {}
    before_m, rest = order.split("M")
    between, after_q = rest.split("Q")
    real_rows = watch._power_rows

    async def rows_after_the_copy(db, plug_, start, end):
        for step in between:
            await _handoff_step(step, real_sessions, state)
        return await real_rows(db, plug_, start, end)

    monkeypatch.setattr(watch, "_power_rows", rows_after_the_copy)
    for step in before_m:
        await _handoff_step(step, real_sessions, state)
    now = datetime.now(timezone.utc)
    history = await watch.read_history(
        real_sessions, plug, now - timedelta(minutes=10), now + timedelta(minutes=1), cadence_of(plug, 60)
    )
    for step in after_q:
        await _handoff_step(step, real_sessions, state)

    assert len(_interleavings()) == 10
    assert [(point.watts, point.usable) for point in history.power] == [(200.0, True)]


async def test_a29_reading_the_database_before_the_memory_would_lose_the_reading(db_session, real_sessions):
    """The negative control: Q before D and M after A -- the order the reader must never take -- sees
    the reading in neither place, so the ten orders above do not pass by construction."""
    from backend.app.services import meter_watch as watch

    plug = await _plug(db_session)
    measurement_buffer.record_power(plug.id, 200.0, source_token=TOKEN)
    now = datetime.now(timezone.utc)
    state: dict = {}

    async with real_sessions() as db:
        rows = await watch._power_rows(db, plug, now - timedelta(minutes=10), now + timedelta(minutes=1))
    for step in "DCA":
        await _handoff_step(step, real_sessions, state)
    memory, _ = measurement_buffer.peek_power(plug.id)

    assert rows == [] and memory == []
    async with real_sessions() as db:  # it did land: the reader only looked in the wrong order
        assert await db.scalar(select(func.count()).select_from(SmartPlugPowerHistory)) == 1


async def test_a_print_ending_after_the_recovery_opens_no_second_episode(db_session, factory):
    """Farm 2026-11-27: the sweep closed an episode on the counter's rise; a print that ended 17 minutes later
    still saw the frozen stretch in its look-back and reopened it, with a second warning. A flat run the
    counter has already left is over: the print's energy is still estimated, but no episode opens."""
    from backend.app.services import meter_watch as watch
    from backend.app.services.meter_detector import Detection, FlatSeries
    from backend.app.services.power_integrator import Integration

    now = datetime.now(timezone.utc)
    plug = await _plug(db_session)
    series = FlatSeries(
        now - timedelta(hours=3), now - timedelta(minutes=20), 10.0, Integration(0.2, 3600, 3600, 60, 60, 0, 0, ())
    )
    recovered = Detection("moving", [series], recovered_at=now - timedelta(minutes=17))

    assert await watch.open_incident_from_print(factory, plug, recovered, now) is None
    assert (await db_session.execute(select(func.count()).select_from(SmartPlugMeterIncident))).scalar_one() == 0
    assert (
        await db_session.execute(
            select(func.count()).select_from(UserNotification).where(UserNotification.event_type == EVENT)
        )
    ).scalar_one() == 0

    # A stall the counter has not left yet is still opened from a print, as before.
    ongoing = Detection("suspicious", [series])
    assert await watch.open_incident_from_print(factory, plug, ongoing, now) is not None


@pytest.mark.parametrize(("hours", "repeats"), [(None, True), ("24", True), ("0", False)])
async def test_an_open_episode_warns_again_once_a_day(db_session, factory, hours, repeats):
    """Owner, 2026-12-01: while the counter stays stalled the warning repeats every
    ``plug_stall_reminder_hours`` (24 by default); 0 keeps one warning per episode."""
    from backend.app.models.settings import Settings

    if hours is not None:
        db_session.add(Settings(key="plug_stall_reminder_hours", value=hours))
    now = datetime.now(timezone.utc)
    plug = await _plug(db_session)
    await _user(db_session)
    await _power(db_session, plug.id, now - timedelta(hours=3), now, 200.0)
    for minutes in (180, 120, 90):
        await _snapshot(db_session, plug.id, now - timedelta(minutes=minutes), 10.0)
    assert await MeterWatch().sweep(factory, 60, force=True) == 1
    incident = (await db_session.execute(select(SmartPlugMeterIncident))).scalar_one()
    assert incident.notified_at is not None
    assert await _inbox_rows(db_session) == 1

    # A day later the counter still has not moved.
    incident.notified_at = _naive(now - timedelta(hours=25))
    await db_session.commit()
    await _snapshot(db_session, plug.id, now - timedelta(minutes=60), 10.0)
    assert await MeterWatch().sweep(factory, 60, force=True) == 1
    assert await _inbox_rows(db_session) == (2 if repeats else 1)
    await db_session.refresh(incident)
    assert incident.status == "active"
    if repeats:
        assert now - incident.notified_at.replace(tzinfo=timezone.utc) < timedelta(minutes=5)

    # The next point, minutes later: not a day since the last warning.
    await _snapshot(db_session, plug.id, now - timedelta(minutes=30), 10.0)
    assert await MeterWatch().sweep(factory, 60, force=True) == 1
    assert await _inbox_rows(db_session) == (2 if repeats else 1)


async def test_an_episode_from_before_m278_counts_its_first_warning_from_its_opening(db_session, factory):
    """No ``notified_at`` (an episode opened before the column): its one warning went out at ``opened_at``."""
    now = datetime.now(timezone.utc)
    plug = await _plug(db_session)
    await _user(db_session)
    await _power(db_session, plug.id, now - timedelta(hours=3), now, 200.0)
    for minutes in (180, 120, 90):
        await _snapshot(db_session, plug.id, now - timedelta(minutes=minutes), 10.0)
    assert await MeterWatch().sweep(factory, 60, force=True) == 1
    incident = (await db_session.execute(select(SmartPlugMeterIncident))).scalar_one()
    incident.notified_at, incident.opened_at = None, _naive(now - timedelta(hours=2))
    await db_session.commit()
    await _snapshot(db_session, plug.id, now - timedelta(minutes=60), 10.0)
    assert await MeterWatch().sweep(factory, 60, force=True) == 1
    assert await _inbox_rows(db_session) == 1


def _end_answer(answer):
    async def fake(plug, db, *, force_read=False):
        return answer

    return patch.object(main, "_get_plug_energy", side_effect=fake)


async def test_a_stale_end_reading_marks_the_print_approximate(db_session, printer_factory, factory):
    """A cache-backed plug whose forced read did not land answers with its last report: the counter
    difference is kept, but the print says it is approximate (owner, 2026-12-01)."""
    from backend.app.services.meter_watch import energy_wire_fields

    printer, plug, start, end = await _print(db_session, printer_factory)
    await _power(db_session, plug.id, start - timedelta(minutes=1), end + timedelta(minutes=1), 200.0)
    await _snapshot(db_session, plug.id, start, 10.0)
    await _snapshot(db_session, plug.id, start + timedelta(minutes=30), 10.1)
    archive = await _archive(db_session, printer.id, plug, start, end, 10.0)

    with _end_answer({"total": 10.19, "stale": True}):
        await main._record_print_energy(archive.id, printer.id)

    await db_session.refresh(archive)
    assert archive.energy_kwh == pytest.approx(0.19)
    assert archive.extra_data["energy_provenance"]["stale_end"] is True
    assert energy_wire_fields(archive.extra_data, archive.energy_kwh)["energy_status"] == "approximate"


@pytest.mark.parametrize("answer", [None, {"power": 12.0}], ids=["no-answer", "no-total"])
async def test_an_end_the_plug_did_not_answer_is_unknown_and_not_final(db_session, printer_factory, factory, answer):
    """No counter at the end of a print whose start was read: said so on the archive, not left blank --
    and not final, so a later writer for the print may still replace it."""
    from backend.app.services.meter_watch import energy_wire_fields

    printer, plug, start, end = await _print(db_session, printer_factory)
    archive = await _archive(db_session, printer.id, plug, start, end, 10.0)

    with _end_answer(answer):
        await main._record_print_energy(archive.id, printer.id)

    await db_session.refresh(archive)
    assert archive.energy_kwh is None
    wire = energy_wire_fields(archive.extra_data, archive.energy_kwh)
    assert (wire["energy_status"], wire["energy_reason"]) == ("unavailable", "end_not_read")
    assert not archive.extra_data["energy_provenance"].get("final")

    with _end_reading(10.2):
        await main._record_print_energy(archive.id, printer.id)
    await db_session.refresh(archive)
    assert archive.energy_kwh == pytest.approx(0.2)


@pytest.mark.parametrize(("landed", "stale"), [(True, False), (False, True)])
async def test_a_forced_read_that_does_not_land_is_said_to_be_stale(monkeypatch, landed, stale):
    from types import SimpleNamespace

    from backend.app.services.smart_plug_manager import smart_plug_manager

    class CachedDriver:
        reads_from_a_cache = True

        async def refresh(self, plug):
            return landed

        async def get_energy(self, plug):
            return {"total": 5.0, "power": 1.0}

    async def service(plug, db):
        return CachedDriver()

    monkeypatch.setattr(smart_plug_manager, "get_service_for_plug", service)
    energy = await main._get_plug_energy(SimpleNamespace(id=1), None, force_read=True)
    assert energy["total"] == 5.0
    assert bool(energy.get("stale")) is stale
