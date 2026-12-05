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


async def test_another_plugs_readings_do_not_count(db_session, smart_plug_factory, buffer):
    plug = await smart_plug_factory(name="mine")
    other = await smart_plug_factory(name="other")
    await _row(db_session, other.id, 182.0, 10)
    buffer.record_power(other.id, 50.0, state="ON")

    assert await power_summary(db_session, plug) == PowerSummary(None, None, False)
