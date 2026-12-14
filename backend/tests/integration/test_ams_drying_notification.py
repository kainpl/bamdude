"""«AMS drying complete»: announced for a cycle that ran to term, by the spool record's rule (upstream #3714).

The notification and the spool's «last dried» read one rule, ``spool_drying.ran_to_term``:
a cycle cut off by a power loss or stopped by BamDude is not announced, however
little was left on its clock, while a stopped cycle that ran long enough still
marks its spools as dried.
"""

from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import backend.app.models.printer_location  # noqa: F401
from backend.app.models.notification import PROVIDER_EVENT_DEFAULTS
from backend.app.models.notification_template import DEFAULT_TEMPLATES, NotificationTemplate
from backend.app.models.spool import Spool
from backend.app.models.spool_assignment import SpoolAssignment
from backend.app.models.telegram_chat import ALL_NOTIFY_EVENTS, DEFAULT_NOTIFY_EVENTS
from backend.app.services import bambu_mqtt as mqtt
from backend.app.services.bambu_mqtt import DryingCycleEnd
from backend.app.services.notification_events import EVENT_CATALOG
from backend.app.services.notification_service import NotificationService
from backend.app.services.spool_drying import drying_record, ran_to_term, record_drying_cycle

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

FULL = DryingCycleEnd(
    ams_id=128, remaining_minutes=1, peak_minutes=480, start_seen=True, target_temp=55, target_hours=8
)


def _external(send) -> list:
    """The providers a send went to, without the in-app inbox, which rides every lookup."""
    from backend.app.services import notification_inbox

    return [p for p in send.call_args.args[0] if p is not notification_inbox.INBOX_CHANNEL]


@pytest.fixture
async def notification(db_session, notification_provider_factory):
    provider = await notification_provider_factory(on_ams_drying_complete=True)
    template = next(t for t in DEFAULT_TEMPLATES if t["event_type"] == "ams_drying_complete")
    db_session.add(NotificationTemplate(**template))
    await db_session.commit()
    service = NotificationService()
    with patch.object(service, "_send_to_providers", new_callable=AsyncMock) as send:
        yield service, provider, send


@pytest.mark.parametrize(
    ("cycle", "completed", "recorded"),
    [
        (FULL, True, True),
        (replace(FULL, remaining_minutes=5), True, True),
        (replace(FULL, remaining_minutes=6), False, True),
        (replace(FULL, remaining_minutes=470), False, False),
        (replace(FULL, remaining_minutes=180), False, True),  # partly dried, not completed
        (replace(FULL, interrupted=True), False, True),
        (replace(FULL, remaining_minutes=668, peak_minutes=720, target_hours=12, interrupted=True), False, False),
    ],
)
async def test_completion_agrees_with_the_spool_record(
    cycle, completed, recorded, notification, db_session, printer_factory
):
    service, _, send = notification
    printer = await printer_factory(name="Workshop")
    spool = Spool(material="PLA", color_name="Red", rgba="FF0000FF", label_weight=1000)
    db_session.add(spool)
    await db_session.flush()
    db_session.add(SpoolAssignment(spool_id=spool.id, printer_id=printer.id, ams_id=128, tray_id=0))
    await db_session.commit()

    with patch("backend.app.core.websocket.ws_manager.broadcast", new_callable=AsyncMock):
        assert await record_drying_cycle(db_session, printer.id, cycle) == int(recorded)
    await service.on_ams_drying_complete(printer.id, printer.name, cycle, db_session)

    assert ran_to_term(cycle) is completed
    assert send.await_count == int(completed)
    if completed:
        await db_session.refresh(spool)
        args = send.call_args.args
        variables = send.call_args.kwargs["variables"]
        assert args[4] == "ams_drying_complete"
        assert args[5:7] == (printer.id, printer.name)
        assert variables["printer"] == printer.name
        assert variables["ams_label"] == "HT-A"
        assert variables["duration"] == str(spool.last_dried_hours)
        assert variables["temperature"] == str(spool.last_dried_temp)
        assert "drying complete" in args[2]


@pytest.mark.parametrize(("temp", "hours", "start_seen"), [(None, None, False), (None, None, True), (55, None, False)])
async def test_missing_telemetry_reads_as_unknown(temp, hours, start_seen, notification, db_session):
    service, _, send = notification
    cycle = replace(FULL, ams_id=0, target_temp=temp, target_hours=hours, start_seen=start_seen)
    await service.on_ams_drying_complete(1, "Workshop", cycle, db_session)
    variables = send.call_args.kwargs["variables"]
    assert variables["ams_label"] == "AMS-A"
    assert variables["temperature"] == (str(temp) if temp is not None else "?")
    assert variables["duration"] == ("8.0" if start_seen else "?")
    assert "None" not in send.call_args.args[2]
    assert "{" not in send.call_args.args[2]


async def test_a_provider_that_did_not_subscribe_hears_nothing(notification, db_session):
    service, provider, send = notification
    provider.set_event("on_ams_drying_complete", False)
    await db_session.commit()
    await service.on_ams_drying_complete(1, "Workshop", FULL, db_session)
    assert _external(send) == []


async def test_the_providers_printer_scope_is_respected(notification, db_session, printer_factory):
    service, provider, send = notification
    printer = await printer_factory()
    provider.printer_ids = [printer.id]
    await db_session.commit()
    await service.on_ams_drying_complete(printer.id + 1, "Other printer", FULL, db_session)
    assert _external(send) == []


@pytest.mark.parametrize(("remaining", "power_cut"), [(668, False), (3, True)])
async def test_a_power_loss_cannot_announce_a_completion(remaining, power_cut, notification, db_session, monkeypatch):
    service, _, send = notification
    clock = {"now": 1000.0}
    monkeypatch.setattr(mqtt.time, "monotonic", lambda: clock["now"])
    ended = []
    auto_off = []
    client = mqtt.BambuMQTTClient(
        ip_address="192.168.1.100",
        serial_number="TEST-3714",
        access_code="12345678",
        on_drying_complete=auto_off.append,
        on_drying_cycle_end=ended.append,
    )
    client.state.connected = True
    client._handle_ams_data({"ams": [{"id": "128", "dry_time": remaining, "tray": []}]})
    if power_cut:
        client.note_power_off()
    client._on_disconnect(None, None, rc=MagicMock(is_failure=True))
    clock["now"] += 31 * 60
    client.state.connected = True
    client._handle_ams_data({"ams": [{"id": "128", "dry_time": 0, "tray": []}]})

    monkeypatch.undo()  # asyncio's clock back before the database work
    assert len(ended) == 1
    assert ended[0].interrupted is True
    assert auto_off == []  # the drying auto-off stays as #3662 left it
    await service.on_ams_drying_complete(1, "Workshop", ended[0], db_session)
    send.assert_not_awaited()
    assert not ran_to_term(ended[0])
    if remaining == 668:
        assert drying_record(ended[0]) is None


async def test_the_event_is_registered_off_by_default(notification_provider_factory):
    assert PROVIDER_EVENT_DEFAULTS["on_ams_drying_complete"] is False
    assert EVENT_CATALOG["ams_drying_complete"].severity == "info"
    assert "ams_drying_complete" in ALL_NOTIFY_EVENTS
    assert "ams_drying_complete" not in DEFAULT_NOTIFY_EVENTS
    provider = await notification_provider_factory(subscribed_events=None)
    assert provider.wants_event("on_ams_drying_complete") is False


@pytest.mark.parametrize("record_fails", [False, True])
async def test_the_cycle_end_records_and_announces_independently(record_fails, monkeypatch):
    from types import SimpleNamespace

    from backend.app import main

    session = AsyncMock()
    session.__aenter__.return_value = AsyncMock()
    monkeypatch.setattr(main, "async_session", MagicMock(return_value=session))
    monkeypatch.setattr(
        main, "printer_manager", SimpleNamespace(get_printer=lambda _: SimpleNamespace(name="Workshop"))
    )
    notify = AsyncMock()
    monkeypatch.setattr(main, "notification_service", SimpleNamespace(on_ams_drying_complete=notify))
    record = AsyncMock(side_effect=RuntimeError("inventory unavailable") if record_fails else None)
    monkeypatch.setattr("backend.app.services.spool_drying.record_drying_cycle", record)

    await main.handle_drying_cycle_end(1, FULL)

    record.assert_awaited_once_with(session.__aenter__.return_value, 1, FULL)
    notify.assert_awaited_once_with(1, "Workshop", FULL, session.__aenter__.return_value)
