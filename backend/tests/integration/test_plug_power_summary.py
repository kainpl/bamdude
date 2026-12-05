"""The bot card's power line comes from collected measurements, never from a device poll.

Spec telegram-printer-plugs-and-sensors: the history loop already samples every plug each
``plug_power_sample_seconds`` (zigbee and mqtt report on their own). The card reads the newest
usable reading; one older than three sample intervals is not shown — «—», not an old number.
A known OFF is 0 W (``inv-plug-power-off-is-zero``).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from backend.app.models.smart_plug_power_history import SmartPlugPowerHistory
from backend.app.services import plug_power_summary
from backend.app.services.measurement_buffer import MeasurementBuffer
from backend.app.services.plug_power_summary import PowerSummary, power_summary

pytestmark = pytest.mark.asyncio


@pytest.fixture
def buffer(monkeypatch):
    fresh = MeasurementBuffer()
    monkeypatch.setattr(plug_power_summary, "measurement_buffer", fresh)
    return fresh


async def _row(db, plug_id: int, watts: float, seconds_ago: float, reason: str | None = None) -> None:
    at = (datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)).replace(tzinfo=None)
    db.add(SmartPlugPowerHistory(plug_id=plug_id, power=watts, recorded_at=at, unusable_reason=reason))
    await db.commit()


async def test_fresh_db_row_gives_watts(db_session, smart_plug_factory, buffer):
    plug = await smart_plug_factory()
    await _row(db_session, plug.id, 182.0, 30)
    buffer.record_power(plug.id, None, state="ON")

    assert await power_summary(db_session, plug) == PowerSummary("ON", 182.0, True)


async def test_pending_buffer_sample_beats_older_row(db_session, smart_plug_factory, buffer):
    plug = await smart_plug_factory()
    await _row(db_session, plug.id, 182.0, 30)
    buffer.record_power(plug.id, 90.0, state="ON")

    assert await power_summary(db_session, plug) == PowerSummary("ON", 90.0, True)


async def test_older_than_three_intervals_is_not_fresh(db_session, smart_plug_factory, buffer):
    plug = await smart_plug_factory()
    await _row(db_session, plug.id, 182.0, 181)
    buffer.record_power(plug.id, None, state="ON")

    assert await power_summary(db_session, plug) == PowerSummary(None, None, False)


async def test_unusable_rows_are_skipped(db_session, smart_plug_factory, buffer):
    plug = await smart_plug_factory()
    await _row(db_session, plug.id, 182.0, 400)
    await _row(db_session, plug.id, 0.0, 10, reason="state_unknown")

    assert await power_summary(db_session, plug) == PowerSummary(None, None, False)


async def test_known_off_is_zero(db_session, smart_plug_factory, buffer):
    plug = await smart_plug_factory()
    await _row(db_session, plug.id, 33.0, 20)
    buffer.record_power(plug.id, None, state="OFF")

    assert await power_summary(db_session, plug) == PowerSummary("OFF", 0.0, True)


async def test_state_unknown_keeps_the_watts(db_session, smart_plug_factory, buffer):
    plug = await smart_plug_factory()
    await _row(db_session, plug.id, 40.0, 20)

    assert await power_summary(db_session, plug) == PowerSummary(None, 40.0, True)


async def test_no_readings_is_not_fresh(db_session, smart_plug_factory, buffer):
    plug = await smart_plug_factory()

    assert await power_summary(db_session, plug) == PowerSummary(None, None, False)


async def _checked(db, plug, state: str, seconds_ago: float) -> None:
    plug.last_state = state
    plug.last_checked = (datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)).replace(tzinfo=None)
    await db.commit()


async def test_a_polled_plug_takes_its_state_from_its_last_check(db_session, smart_plug_factory, buffer):
    """Tasmota, REST and HA readings carry no relay state (``sample_polled_plugs``): the last
    switch or live read (``last_state``) speaks for it while it is as fresh as the reading."""
    plug = await smart_plug_factory(plug_type="tasmota")
    buffer.record_power(plug.id, 182.0)  # as the sampler records a polled plug: no state
    await _checked(db_session, plug, "ON", 20)

    assert await power_summary(db_session, plug) == PowerSummary("ON", 182.0, True)


async def test_an_old_last_check_gives_no_state(db_session, smart_plug_factory, buffer):
    plug = await smart_plug_factory(plug_type="tasmota")
    buffer.record_power(plug.id, 182.0)
    await _checked(db_session, plug, "ON", 400)

    assert await power_summary(db_session, plug) == PowerSummary(None, 182.0, True)


async def test_a_reported_state_beats_the_last_check(db_session, smart_plug_factory, buffer):
    plug = await smart_plug_factory(plug_type="tasmota")
    buffer.record_power(plug.id, 5.0, state="OFF")
    await _checked(db_session, plug, "ON", 20)

    assert await power_summary(db_session, plug) == PowerSummary("OFF", 0.0, True)


async def test_an_mqtt_plug_is_fresh_within_its_own_cadence(db_session, smart_plug_factory, buffer):
    """An MQTT plug publishes on the device's own period (TelePeriod, 300 s by default), not on the
    sampler's: its window is the source's own (``meter_source.cadence_of``)."""
    plug = await smart_plug_factory(plug_type="mqtt", mqtt_topic="tele/plug/SENSOR")
    await _row(db_session, plug.id, 75.0, 600)

    assert await power_summary(db_session, plug) == PowerSummary(None, 75.0, True)

    plug.mqtt_expected_power_interval_seconds = 60
    await db_session.commit()
    assert await power_summary(db_session, plug) == PowerSummary(None, None, False)


async def test_the_history_read_stops_at_the_window(db_session, smart_plug_factory, buffer, test_engine):
    """A plug whose recent rows are all unusable must not cost a walk through its whole retention."""
    from sqlalchemy import event

    plug = await smart_plug_factory()
    statements: list[str] = []

    def capture(_conn, _cursor, statement, *_args):
        if "smart_plug_power_history" in statement:
            statements.append(statement)

    event.listen(test_engine.sync_engine, "before_cursor_execute", capture)
    try:
        await power_summary(db_session, plug)
    finally:
        event.remove(test_engine.sync_engine, "before_cursor_execute", capture)

    assert statements and all("recorded_at >=" in s for s in statements)


async def test_another_plugs_readings_do_not_count(db_session, smart_plug_factory, buffer):
    plug = await smart_plug_factory(name="mine")
    other = await smart_plug_factory(name="other")
    await _row(db_session, other.id, 182.0, 10)
    buffer.record_power(other.id, 50.0, state="ON")

    assert await power_summary(db_session, plug) == PowerSummary(None, None, False)
