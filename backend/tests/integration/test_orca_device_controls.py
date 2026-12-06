"""What a slicer's Device tab may do through OrcaBamDude (vault spec orca-bamdude-device-controls r1).

- A key's *Control Printer* toggle opens the printer's options and its K table, and the connector's
  capabilities say so; firmware stays a person's printer-administration right.
- ``X-BamDude-Printer-Identity`` binds every printer door, not only the camera: a request for a printer
  that is gone is refused before it is obeyed.
- A slot's filament and its K-profile have a door each, through the one writer ``configure`` uses.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.app.core.auth import generate_api_key
from backend.app.models.api_key import APIKey
from backend.tests.auth_helpers import bind_test_key
from backend.tests.integration.test_workshop_library_rights import _jwt, _user

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

STRANGER = "00000000-0000-4000-8000-000000000000"


async def _key(db_session, **flags) -> str:
    from backend.app.services.connector_submissions import server_identity

    await server_identity(db_session)
    raw, key_hash, prefix = generate_api_key()
    key = await bind_test_key(
        db_session, APIKey(name=f"orca-{prefix}", key_hash=key_hash, key_prefix=prefix, enabled=True, **flags)
    )
    db_session.add(key)
    await db_session.commit()
    return raw


# --- capabilities ---------------------------------------------------------------------------------------


async def test_a_control_key_is_told_it_may_control_the_printer(async_client, db_session):
    raw = await _key(db_session, can_read_status=True, can_queue=True, can_control_printer=True)

    caps = await async_client.get("/api/v1/connector/capabilities", headers={"X-API-Key": raw})

    assert caps.status_code == 200, caps.text
    features = caps.json()["features"]
    for name in ("printer_control", "ams_rfid", "printer_options", "kprofiles_read", "kprofiles_write"):
        assert features[name] is True, name


async def test_a_key_without_control_is_told_it_may_not(async_client, db_session):
    raw = await _key(db_session, can_read_status=True, can_queue=True)

    features = (await async_client.get("/api/v1/connector/capabilities", headers={"X-API-Key": raw})).json()["features"]

    for name in ("printer_control", "ams_rfid", "printer_options", "kprofiles_write"):
        assert features[name] is False, name
    assert features["kprofiles_read"] is True  # reading K is a status read


# --- the printer identity -------------------------------------------------------------------------------


def _light_manager(manager):
    manager.ensure_fresh_connection_for_printer = AsyncMock(return_value=True)
    client = MagicMock()
    client.set_chamber_light.return_value = True
    manager.get_client.return_value = client
    return client


async def test_a_command_for_a_printer_that_is_gone_is_refused_before_it_is_sent(
    async_client, db_session, printer_factory
):
    printer = await printer_factory()
    raw = await _key(db_session, can_read_status=True, can_control_printer=True)

    with patch("backend.app.api.routes.printers.printer_manager") as manager:
        client = _light_manager(manager)
        refused = await async_client.post(
            f"/api/v1/printers/{printer.id}/chamber-light",
            params={"on": True},
            headers={"X-API-Key": raw, "X-BamDude-Printer-Identity": STRANGER},
        )

    assert refused.status_code == 404, refused.text
    assert refused.json()["detail"]["error"] == "printer_not_found"
    client.set_chamber_light.assert_not_called()


async def test_a_command_for_the_named_printer_is_obeyed(async_client, db_session, printer_factory):
    printer = await printer_factory()
    raw = await _key(db_session, can_read_status=True, can_control_printer=True)

    with patch("backend.app.api.routes.printers.printer_manager") as manager:
        client = _light_manager(manager)
        answered = await async_client.post(
            f"/api/v1/printers/{printer.id}/chamber-light",
            params={"on": True},
            headers={"X-API-Key": raw, "X-BamDude-Printer-Identity": printer.connector_identity},
        )

    assert answered.status_code == 200, answered.text
    client.set_chamber_light.assert_called_once_with(True)


async def test_a_k_table_read_for_a_printer_that_is_gone_is_refused(async_client, db_session, printer_factory):
    printer = await printer_factory()
    raw = await _key(db_session, can_read_status=True)

    refused = await async_client.get(
        f"/api/v1/printers/{printer.id}/kprofiles/",
        headers={"X-API-Key": raw, "X-BamDude-Printer-Identity": STRANGER},
    )

    assert refused.status_code == 404, refused.text
    assert refused.json()["detail"]["error"] == "printer_not_found"


# --- the printer's options ------------------------------------------------------------------------------


def _ams_state():
    from backend.tests.integration.test_ams_settings_routes import _client_with_state, _state

    return _client_with_state(_state(ams_firmwares=[{"idx": 0}, {"idx": 1}]))


async def test_a_control_key_may_change_an_ams_option(async_client, db_session, printer_factory):
    printer = await printer_factory(model="X1C")
    raw = await _key(db_session, can_read_status=True, can_control_printer=True)
    client = _ams_state()
    client.print_option_auto_switch_filament = MagicMock(return_value=(True, None))

    with patch("backend.app.api.routes.ams_settings.printer_manager") as pm:
        pm.get_client.return_value = client
        answered = await async_client.post(
            f"/api/v1/printers/{printer.id}/ams/settings",
            json={"action": "auto_switch_filament", "enabled": True},
            headers={"X-API-Key": raw},
        )

    assert answered.status_code == 200, answered.text
    client.print_option_auto_switch_filament.assert_called_once()


async def test_a_key_never_switches_the_ams_firmware(async_client, db_session, printer_factory):
    printer = await printer_factory(model="A1")
    raw = await _key(db_session, can_read_status=True, can_control_printer=True)
    client = _ams_state()

    with patch("backend.app.api.routes.ams_settings.printer_manager") as pm:
        pm.get_client.return_value = client
        refused = await async_client.post(
            f"/api/v1/printers/{printer.id}/ams/settings",
            json={"action": "firmware_switch", "firmware_idx": 1},
            headers={"X-API-Key": raw},
        )

    assert refused.status_code == 403, refused.text


async def test_a_person_with_options_but_not_administration_never_switches_the_ams_firmware(
    async_client, db_session, printer_factory
):
    printer = await printer_factory(model="A1")
    person = await _user(db_session, "options-only", ["printers:read", "printers:options"])
    client = _ams_state()

    with patch("backend.app.api.routes.ams_settings.printer_manager") as pm:
        pm.get_client.return_value = client
        refused = await async_client.post(
            f"/api/v1/printers/{printer.id}/ams/settings",
            json={"action": "firmware_switch", "firmware_idx": 1},
            headers=await _jwt(person.username),
        )

    assert refused.status_code == 403, refused.text


async def test_a_person_without_options_cannot_change_a_print_option(async_client, db_session, printer_factory):
    printer = await printer_factory(model="X1C")
    person = await _user(db_session, "controller-only", ["printers:read", "printers:control"])

    refused = await async_client.post(
        f"/api/v1/printers/{printer.id}/settings",
        json={"action": "print_option_bool", "key": "auto_recovery", "enabled": True},
        headers=await _jwt(person.username),
    )

    assert refused.status_code == 403, refused.text


# --- a slot's filament and its K ------------------------------------------------------------------------


def _slot_client() -> MagicMock:
    client = MagicMock()
    client.ams_set_filament_setting.return_value = True
    client.extrusion_cali_sel.return_value = True
    client.request_status_update.return_value = True
    return client


def _slot_manager(manager, client):
    manager.ensure_fresh_connection = AsyncMock(return_value=True)
    manager.get_client.return_value = client
    manager.get_status.return_value = None
    manager.get_model.return_value = "P1S"


async def test_the_filament_door_leaves_the_k_profile_alone(async_client, printer_factory):
    printer = await printer_factory(name="P1S", model="P1S")
    client = _slot_client()

    with patch("backend.app.api.routes.printers.printer_manager") as manager:
        _slot_manager(manager, client)
        answered = await async_client.post(
            f"/api/v1/printers/{printer.id}/slots/0/1/filament",
            params={
                "tray_info_idx": "GFL99",
                "tray_type": "PLA",
                "tray_color": "FFFFFFFF",
                "nozzle_temp_min": 190,
                "nozzle_temp_max": 230,
            },
        )

    assert answered.status_code == 200, answered.text
    client.ams_set_filament_setting.assert_called_once()
    client.extrusion_cali_sel.assert_not_called()
    verification = client.register_assignment_verification.call_args.kwargs
    assert verification["cali_idx"] is None and verification["tray_info_idx"]


async def test_the_k_door_selects_the_k_and_leaves_the_filament_alone(async_client, printer_factory):
    printer = await printer_factory(name="P1S", model="P1S")
    client = _slot_client()

    with patch("backend.app.api.routes.printers.printer_manager") as manager:
        _slot_manager(manager, client)
        answered = await async_client.post(
            f"/api/v1/printers/{printer.id}/slots/0/1/k-profile",
            params={"cali_idx": 7, "filament_id": "GFL99", "nozzle_diameter": "0.4"},
        )

    assert answered.status_code == 200, answered.text
    client.ams_set_filament_setting.assert_not_called()
    client.extrusion_cali_sel.assert_called_once_with(
        ams_id=0, tray_id=1, cali_idx=7, filament_id="GFL99", nozzle_diameter="0.4"
    )
    client.note_assignment_cali_idx.assert_called_once_with(0, 1, 7)


async def test_a_k_selection_that_did_not_go_out_is_a_failure(async_client, printer_factory):
    printer = await printer_factory(name="P1S", model="P1S")
    client = _slot_client()
    client.extrusion_cali_sel.return_value = False

    with patch("backend.app.api.routes.printers.printer_manager") as manager:
        _slot_manager(manager, client)
        failed = await async_client.post(f"/api/v1/printers/{printer.id}/slots/0/1/k-profile", params={"cali_idx": 7})

    assert failed.status_code == 500, failed.text
    client.note_assignment_cali_idx.assert_not_called()
