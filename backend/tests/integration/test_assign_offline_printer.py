"""A spool assigned to an offline or an unknown printer (C36, upstream #3771 / #3770).

A switched-off printer still has an MQTT client, which refuses every publish: the assign
answered «configured», kept the fingerprint it read from the printer's last state, and the
replay -- which picks up only an assignment without one -- never configured the slot once the
printer was back. Now the assign says the printer is offline, drops the fingerprint, sends
nothing after the refused setting, and the replay keeps trying until something is sent. A
printer number that names no printer is refused 404 instead of storing a row with no printer.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.spool import Spool
from backend.app.models.spool_assignment import SpoolAssignment

LOADED = [{"id": 0, "tray": [{"id": 0, "state": 11, "tray_type": "PLA", "tray_color": "FF0000FF"}]}]


def _status(ams):
    status = MagicMock()
    status.raw_data = {"ams": {"ams": ams}}
    status.nozzles = [MagicMock(nozzle_diameter="0.4")]
    status.ams_extruder_map = None
    status.state = "IDLE"
    status.support_user_preset = True
    status.connected = True
    return status


async def _spool(db: AsyncSession) -> Spool:
    spool = Spool(material="PLA", subtype="Basic", brand="Bambu Lab", color_name="Red", rgba="FF0000FF")
    db.add(spool)
    await db.commit()
    await db.refresh(spool)
    return spool


@pytest.mark.asyncio
@pytest.mark.integration
async def test_unknown_printer_is_refused(async_client: AsyncClient, db_session: AsyncSession):
    spool = await _spool(db_session)

    response = await async_client.post(
        "/api/v1/inventory/assignments", json={"spool_id": spool.id, "printer_id": 999_999, "ams_id": 0, "tray_id": 0}
    )

    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "Printer not found"
    assert (await db_session.execute(select(SpoolAssignment))).scalars().all() == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_offline_printer_is_pending_and_replayed_once_it_is_back(
    async_client: AsyncClient, db_session: AsyncSession, printer_factory
):
    from backend.app.main import on_ams_change

    printer = await printer_factory(model="P1S")
    printer_id = printer.id
    spool = await _spool(db_session)
    mqtt = MagicMock()
    # The client of a switched-off printer refuses the publish.
    mqtt.ams_set_filament_setting.return_value = False
    with (
        patch("backend.app.services.printer_manager.printer_manager") as pm,
        patch("backend.app.main.printer_manager", new=MagicMock()) as main_pm,
        patch("backend.app.main.mqtt_relay.on_ams_change", new=AsyncMock()),
        patch("backend.app.main.ws_manager.send_printer_status", new=AsyncMock()),
        patch("backend.app.main.ws_manager.broadcast", new=AsyncMock()),
        patch(
            "backend.app.services.calibration_service.apply_active_calibration_to_slot", new_callable=AsyncMock
        ) as calibration,
    ):
        pm.ensure_fresh_connection = AsyncMock(return_value=True)
        pm.ensure_fresh_connection_for_printer = AsyncMock(return_value=True)
        pm.get_client.return_value = main_pm.get_client.return_value = mqtt
        pm.get_model.return_value = main_pm.get_model.return_value = "P1S"
        pm.get_status.return_value = main_pm.get_status.return_value = _status(LOADED)

        response = await async_client.post(
            "/api/v1/inventory/assignments",
            json={"spool_id": spool.id, "printer_id": printer.id, "ams_id": 0, "tray_id": 0},
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["configured"], body["pending_config"], body["printer_offline"]) == (False, True, True)
        # Nothing after the refused setting: no K-profile was sent either.
        calibration.assert_not_awaited()
        mqtt.extrusion_cali_sel.assert_not_called()
        db_session.expire_all()
        row = (await db_session.execute(select(SpoolAssignment))).scalar_one()
        # The fingerprint read from the last known state is gone, so the replay picks it up.
        assert (row.fingerprint_color, row.fingerprint_type) == (None, None)

        # Still offline at the next AMS report: nothing sent, still pending.
        await on_ams_change(printer_id, LOADED)
        db_session.expire_all()
        row = (await db_session.execute(select(SpoolAssignment))).scalar_one()
        assert not (row.fingerprint_type or "").strip()

        # Back online: the replay configures the slot and ends.
        mqtt.ams_set_filament_setting.reset_mock()
        mqtt.ams_set_filament_setting.return_value = True
        await on_ams_change(printer_id, LOADED)
        mqtt.ams_set_filament_setting.assert_called_once()
        db_session.expire_all()
        row = (await db_session.execute(select(SpoolAssignment))).scalar_one()
        assert row.fingerprint_type == "PLA"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_online_printer_is_configured(async_client: AsyncClient, db_session: AsyncSession, printer_factory):
    printer = await printer_factory(model="P1S")
    spool = await _spool(db_session)
    mqtt = MagicMock()
    mqtt.ams_set_filament_setting.return_value = True
    with (
        patch("backend.app.services.printer_manager.printer_manager") as pm,
        patch("backend.app.main.ws_manager.broadcast", new=AsyncMock()),
        patch("backend.app.services.calibration_service.apply_active_calibration_to_slot", new_callable=AsyncMock),
    ):
        pm.ensure_fresh_connection = AsyncMock(return_value=True)
        pm.get_client.return_value = mqtt
        pm.get_model.return_value = "P1S"
        pm.get_status.return_value = _status(LOADED)

        response = await async_client.post(
            "/api/v1/inventory/assignments",
            json={"spool_id": spool.id, "printer_id": printer.id, "ams_id": 0, "tray_id": 0},
        )

    body = response.json()
    assert (body["configured"], body["pending_config"], body["printer_offline"]) == (True, False, False)


def test_reconnect_resets_the_ams_hash():
    """The first AMS push after a reconnect fires on_ams_change, as on startup."""
    from backend.app.services.bambu_mqtt import BambuMQTTClient

    client = BambuMQTTClient("127.0.0.1", "offline-assign-test", "unused")
    client._client = MagicMock()
    client._client.publish.return_value = MagicMock(rc=0, mid=1)
    client._client.subscribe.return_value = (0, 1)
    client._prime_kprofile_request = MagicMock()
    client._previous_ams_hash = "seen-before-the-printer-went-away"

    client._on_connect(client._client, None, None, 0)

    assert client._previous_ams_hash is None
