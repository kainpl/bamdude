"""K-profile writes are Bambu Studio's ``command_set_pa_calibration`` (owner, 2026-12-03).

Studio drives one builder from three places — the wizard's save, the history
dialog's New and its Edit (``CaliHistoryDialog``) — and fills it from
``PACalibResult``: ``ams_id`` / ``slot_id`` 0 / 0 unless the printer named them,
``cali_idx`` only for an existing row, the row's own ``n_coef`` on an edit, and the
preset's ``setting_id``. Our Settings editor zeroed an automatic result's N on every
K edit, sent ``cali_idx`` -1 and no ``slot_id``, and named a new row by a random id;
the wizard named a Standard preset by its name.

Kept on purpose: ``tray_id`` 0 for a hand-written row (Studio sends -1; the X1C
answers that with "invalid tray_id", so the acknowledgement could not be gated on).
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.app.services.bambu_mqtt import BambuMQTTClient


def _client() -> BambuMQTTClient:
    client = BambuMQTTClient(ip_address="192.168.1.100", serial_number="TEST123", access_code="12345678")
    client._client = MagicMock()
    client.state.connected = True
    return client


def _entries(client) -> list[dict]:
    return json.loads(client._client.publish.call_args.args[1])["print"]["filaments"]


def test_a_new_profile_names_no_row_and_its_preset():
    client = _client()
    client.set_kprofile(
        filament_id="GFG99", name="PETG", k_value="0.020000", setting_id="GFSG99_15", slot_id=0, extruder_id=1
    )
    assert _entries(client) == [
        {
            "ams_id": 0,
            "extruder_id": 1,
            "filament_id": "GFG99",
            "k_value": "0.020000",
            "n_coef": "0.000000",
            "name": "PETG",
            "nozzle_diameter": "0.4",
            "nozzle_id": "HS00-0.4",
            "setting_id": "GFSG99_15",
            "slot_id": 0,
            "tray_id": 0,
        }
    ]


def test_an_edit_keeps_the_rows_index_and_its_own_n():
    client = _client()
    client.set_kprofile(
        filament_id="GFG99",
        name="PETG",
        k_value="0.019000",
        setting_id="",
        slot_id=4,
        cali_idx=4,
        n_coef="0.750000",
    )
    entry = _entries(client)[0]
    assert (entry["cali_idx"], entry["n_coef"], entry["setting_id"], entry["slot_id"]) == (4, "0.750000", "", 0)


def test_a_new_profile_without_a_preset_still_gets_an_id():
    client = _client()
    client.set_kprofile(filament_id="P0123456", name="Mine", k_value="0.020000", setting_id=None, slot_id=0)
    assert _entries(client)[0]["setting_id"].startswith("PF")


def test_the_batch_rows_have_the_same_shape():
    client = _client()
    client.set_kprofiles_batch(
        [
            {"filament_id": "GFG99", "name": "L", "k_value": "0.02", "extruder_id": 1, "setting_id": "GFSG99_15"},
            {"filament_id": "GFG99", "name": "R", "k_value": "0.03", "extruder_id": 0, "slot_id": 3, "n_coef": "0.7"},
        ]
    )
    first, second = _entries(client)
    assert "cali_idx" not in first and first["slot_id"] == 0 and first["setting_id"] == "GFSG99_15"
    assert (second["cali_idx"], second["n_coef"]) == (3, "0.7")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "filament", "nozzle", "expected"),
    [("X2D", "GFG99", "0.4", "GFSG99_15"), ("H2D", "GFG02", "0.4", "GFSG02_09"), ("X2D", "GFZZZ", "0.4", None)],
)
async def test_the_new_rows_preset_is_the_one_made_for_the_printer(model, filament, nozzle, expected):
    from backend.app.services.slot_assignment import printer_setting_id

    got = await printer_setting_id(
        None,
        filament_id=filament,
        printer_model=model,
        nozzle_diameter=nozzle,
        supports_user_preset=False,
        preset_owner=None,
    )
    assert got == expected


@pytest.mark.parametrize(
    ("given", "wire"),
    [
        ("Generic PETG @BBL X2D 0.4 nozzle", "GFSG99_15"),
        ("GFSG99_15", "GFSG99_15"),
        ("PFUS0123", "PFUS0123"),
        ("My PETG @BBL X2D", ""),
        ("", ""),
    ],
)
def test_the_wizard_names_its_preset_by_id(given, wire):
    from backend.app.services.calibration_service import _wire_setting_id

    assert _wire_setting_id(given) == wire


@pytest.mark.asyncio
async def test_the_settings_route_resolves_the_new_rows_preset(async_client, db_session, printer_factory):
    printer = await printer_factory(model="X2D")
    client = MagicMock()
    client.state.connected = True
    client.state.support_user_preset = False
    client.set_kprofile = MagicMock(return_value="41")
    client.await_cali_verdict = AsyncMock(return_value=(True, "", True))
    manager = MagicMock()
    manager.get_client.return_value = client
    manager.get_model.return_value = "X2D"
    manager.ensure_fresh_connection_for_printer = AsyncMock(return_value=True)
    profile = {
        "slot_id": 0,
        "extruder_id": 1,
        "nozzle_id": "HS00-0.4",
        "nozzle_diameter": "0.4",
        "filament_id": "GFG99",
        "name": "PETG",
        "k_value": "0.020000",
    }
    with patch("backend.app.api.routes.kprofiles.printer_manager", manager):
        response = await async_client.post(f"/api/v1/printers/{printer.id}/kprofiles/", json=profile)
        assert response.status_code == 200, response.text
        assert client.set_kprofile.call_args.kwargs["setting_id"] == "GFSG99_15"

        edit = {**profile, "slot_id": 4, "setting_id": "", "n_coef": "0.750000"}
        response = await async_client.post(f"/api/v1/printers/{printer.id}/kprofiles/", json=edit)
        assert response.status_code == 200, response.text
        assert client.set_kprofile.call_args.kwargs["n_coef"] == "0.750000"


@pytest.mark.asyncio
async def test_another_persons_cloud_preset_never_names_the_row(db_session):
    """User presets are scoped as every slot write scopes them: the requesting person's
    own and the shared ones, never another person's cloud preset."""
    from backend.app.models.user_filament import UserFilamentPreset
    from backend.app.services.slot_assignment import printer_setting_id

    db_session.add(
        UserFilamentPreset(
            owner_user_id=424242,
            ecosystem="bambu",
            source="cloud_bambu",
            cloud_id="PFUS_OTHER",
            name="Theirs @Bambu Lab X2D 0.4 nozzle",
            family_filament_id="P0000001",
        )
    )
    await db_session.commit()
    ask = {"filament_id": "P0000001", "printer_model": "X2D", "nozzle_diameter": "0.4", "supports_user_preset": True}
    assert await printer_setting_id(db_session, preset_owner=None, **ask) is None

    db_session.add(
        UserFilamentPreset(
            owner_user_id=None,
            ecosystem="bambu",
            source="cloud_bambu",
            cloud_id="PFUS_SHARED",
            name="Shared @Bambu Lab X2D 0.4 nozzle",
            family_filament_id="P0000001",
        )
    )
    await db_session.commit()
    assert await printer_setting_id(db_session, preset_owner=None, **ask) == "PFUS_SHARED"
