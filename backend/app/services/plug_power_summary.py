"""A plug's power as the readings already collected know it — the bot card's power line.

The card is drawn on every tap; asking each device there would put an HTTP round trip (or a radio
read) on every redraw. The history loop already samples every plug each ``plug_power_sample_seconds``
and zigbee and mqtt report on their own, so the card reads the newest usable reading instead
(spec telegram-printer-plugs-and-sensors). A reading older than its source's gap limit (three of
its expected intervals, ``meter_source.cadence_of``) is not shown at all: an old number on a card
reads as now.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.smart_plug import SmartPlug
from backend.app.models.smart_plug_power_history import SmartPlugPowerHistory
from backend.app.services.measurement_buffer import measurement_buffer
from backend.app.services.measurement_history import resolve_sample_seconds
from backend.app.services.meter_source import cadence_of, naive_utc


@dataclass(frozen=True)
class PowerSummary:
    """``state`` is the relay as the newest reading knew it (None: unknown); ``watts`` the draw.

    Both are None unless ``fresh``.
    """

    state: str | None
    watts: float | None
    fresh: bool


_NOT_FRESH = PowerSummary(None, None, False)


def _utc(moment: datetime) -> datetime:
    """The database keeps UTC without a zone (SQLite); the buffer keeps it with one."""
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)


async def power_summary(db: AsyncSession, plug: SmartPlug) -> PowerSummary:
    """The newest usable reading of this plug, if it is fresh.

    Fresh = within the gap limit of the plug's own source (``meter_source.cadence_of``): three
    sampler intervals for a polled plug, three of the device's publish period for MQTT.

    ⚠️ The buffer is copied FIRST and only then the database is read (``peek_power``): a reading is
    then in one of the two, or in both — never in neither while it moves from one to the other.
    """
    now = datetime.now(timezone.utc)
    window = timedelta(seconds=cadence_of(plug, await resolve_sample_seconds(db)).gap_seconds)

    pending, _retired = measurement_buffer.peek_power(plug.id)
    newest = max((s for s in pending if s.reason is None), key=lambda s: s.recorded_at, default=None)
    candidates = [(_utc(newest.recorded_at), newest.power)] if newest is not None else []

    # Bounded by the window: nothing older could be shown, and a plug whose recent rows are all
    # unusable would otherwise be walked through its whole retention on every card.
    row = (
        await db.execute(
            select(SmartPlugPowerHistory.recorded_at, SmartPlugPowerHistory.power)
            .where(
                SmartPlugPowerHistory.plug_id == plug.id,
                SmartPlugPowerHistory.unusable_reason.is_(None),
                SmartPlugPowerHistory.recorded_at >= naive_utc(now - window),
            )
            .order_by(SmartPlugPowerHistory.recorded_at.desc())
            .limit(1)
        )
    ).first()
    if row is not None:
        candidates.append((_utc(row.recorded_at), row.power))
    if not candidates:
        return _NOT_FRESH

    recorded_at, watts = max(candidates, key=lambda c: c[0])
    if now - recorded_at > window:
        return _NOT_FRESH

    state = measurement_buffer.switch_state(plug.id)
    if state is None and plug.last_state in ("ON", "OFF") and plug.last_checked is not None:
        # A polled plug's readings carry no relay state (Tasmota, REST and HA answer power only):
        # the last switch or live read speaks for it while it is as fresh as a reading would be.
        if now - _utc(plug.last_checked) <= window:
            state = plug.last_state
    # A known OFF is 0 W whatever the reading repeats (inv-plug-power-off-is-zero).
    return PowerSummary(state, 0.0 if state == "OFF" else watts, True)
