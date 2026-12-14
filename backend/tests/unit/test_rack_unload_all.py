"""Unload all on a direct rack (H3C, P3C) – Bambu Studio's batch Unload (upstream #3531, #3737).

Studio (``AFH/PageFilament.cpp`` ``batch_run`` → ``DeviceManager::command_multi_slot_ams_change_filament``)
offers every hotend whose filament is loaded and sends one ``multi_slot_ams_change_filament``:
``is_load`` false, ``{ams_id, slot_id}`` per tray, a rack AMS slot k as ``255 - k``, any other
tray as 255; one tray goes as the single ``ams_change_filament``. The trays are the ones our
per-tray verdict (``direct_rack.slot_actions``) lets unload.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.app.services import direct_rack_actions
from backend.app.utils.direct_rack import (
    FilamentChange,
    RackHotend,
    RackState,
    TrayFacts,
    multi_unload_request,
    slot_actions,
)
from backend.app.utils.tray_ids import AmsType, TrayLayout
from backend.tests.unit.test_h3c_p3c_stage_c import H3C, _client
from backend.tests.unit.test_h3c_p3c_telemetry import H3C_FRAME


def _hotend(addr, **kw):
    return RackHotend(addr=addr, exists=True, diameter=0.4, flow="standard", **kw)


def test_the_request_is_studios():
    # Rack slot 6 (tray 34) → 255 - 6; input 248 and a bound sub-AMS tray (unit 0 slot 2) → 255.
    assert multi_unload_request([34, 248, 2], H3C) == [
        {"ams_id": 32, "slot_id": 249},
        {"ams_id": 248, "slot_id": 255},
        {"ams_id": 0, "slot_id": 255},
    ]


def test_no_request_off_a_rack():
    assert multi_unload_request([2], TrayLayout(units=((0, AmsType.AMS),))) is None


def test_several_trays_go_as_one_command():
    h3c = _client(H3C_FRAME, "H3C")
    assert h3c.rack_unload_trays([34, 248]) is True
    sent = h3c._client.sent[-1]["print"]
    assert sent["command"] == "multi_slot_ams_change_filament"
    assert sent["is_load"] is False
    assert sent["request_array"] == [{"ams_id": 32, "slot_id": 249}, {"ams_id": 248, "slot_id": 255}]
    assert "temper_check" not in sent


def test_one_tray_goes_as_the_single_change():
    h3c = _client(H3C_FRAME, "H3C")
    assert h3c.rack_unload_trays([34]) is True
    sent = h3c._client.sent[-1]["print"]
    assert (sent["command"], sent["ams_id"], sent["slot_id"], sent["target"]) == ("ams_change_filament", 32, 249, 255)


def test_a_tray_the_rack_lacks_sends_nothing():
    h3c = _client(H3C_FRAME, "H3C")
    assert h3c.rack_unload_trays([34, 60]) is False
    assert h3c._client.sent == []


def _fake(rack: RackState, trays: dict[int, TrayFacts], monkeypatch, **kw):
    kw.setdefault("printer_busy", False)
    kw.setdefault("change", FilamentChange())
    actions = slot_actions(rack, H3C, trays, rfid_tpu_supported=False, **kw)
    monkeypatch.setattr(direct_rack_actions, "actions_of", lambda client: actions)
    return SimpleNamespace(tray_layout=lambda: H3C, rack_state=lambda: rack)


def test_every_loaded_hotend_it_may_unload(monkeypatch):
    rack = RackState(
        hotends=(
            _hotend(1, inlet_loaded=True, slot_now=29),  # rack slot k is tray 28 + k, in dock k
            _hotend(2),
            _hotend(3, inlet_loaded=True, slot_now=31, health=1),  # a hotend in error is not offered
            _hotend(4, inlet_loaded=True, slot_now=32),
        ),
        known=True,
    )
    trays = {29: TrayFacts(True, True), 30: TrayFacts(True, True), 31: TrayFacts(True, True), 32: TrayFacts(True, True)}
    client = _fake(rack, trays, monkeypatch)
    assert direct_rack_actions.unload_all(client) == ([29, 32], None)


def test_nothing_loaded(monkeypatch):
    rack = RackState(hotends=(_hotend(1),), known=True)
    client = _fake(rack, {29: TrayFacts(True, True)}, monkeypatch)
    assert direct_rack_actions.unload_all(client) == ([], "nothing_loaded")


def test_a_busy_printer_says_so(monkeypatch):
    rack = RackState(hotends=(_hotend(1, inlet_loaded=True, slot_now=29),), known=True)
    client = _fake(rack, {29: TrayFacts(True, True)}, monkeypatch, printer_busy=True)
    assert direct_rack_actions.unload_all(client) == ([], "printer_busy")


def _loaded_h3c():
    """The H3C frame, whose PrintTool 8 holds its input 248 (``snow`` 0xF800), with a filament on that input."""
    h3c = _client(H3C_FRAME, "H3C")
    h3c.state.feed_telemetry.external[248].update({"tray_type": "PLA", "tray_info_idx": "GFA00"})
    return h3c


def test_the_frame_offers_what_the_status_offers():
    """The H3C frame: Unload all takes exactly the trays the slot buttons may unload."""
    h3c = _loaded_h3c()
    trays, code = direct_rack_actions.unload_all(h3c)
    offered = sorted(a["tray"] for a in direct_rack_actions.status_fields(h3c)["rack_slot_actions"] if a["can_unload"])
    assert code is None and trays == offered == [248]


def test_the_status_carries_the_verdict():
    """The status's ``rack_unload_all`` is the route's own answer: the card's button follows it."""
    h3c = _loaded_h3c()
    assert direct_rack_actions.status_fields(h3c)["rack_unload_all"] == {"trays": [248], "refusal": None}
    idle = _client(H3C_FRAME, "H3C")
    assert direct_rack_actions.status_fields(idle)["rack_unload_all"] == {"trays": [], "refusal": "slot_empty"}


async def _post(async_client, printer_id, client):
    manager = MagicMock()
    manager.get_client.return_value = client
    manager.tray_layout.return_value = client.tray_layout()
    manager.ensure_fresh_connection_for_printer = AsyncMock(return_value=True)
    with patch("backend.app.api.routes.printers.printer_manager", manager):
        return await async_client.post(f"/api/v1/printers/{printer_id}/ams/unload-all")


@pytest.mark.asyncio
async def test_the_route_unloads_the_rack(async_client, printer_factory):
    printer = await printer_factory(model="H3C")
    h3c = _loaded_h3c()

    response = await _post(async_client, printer.id, h3c)

    assert response.status_code == 200, response.text
    assert response.json()["trays"] == direct_rack_actions.unload_all(h3c)[0]
    assert h3c._client.sent


@pytest.mark.asyncio
async def test_the_route_refuses_by_the_verdict(async_client, printer_factory, monkeypatch):
    printer = await printer_factory(model="H3C")
    h3c = _client(H3C_FRAME, "H3C")
    monkeypatch.setattr(direct_rack_actions, "unload_all", lambda client: ([], "printer_busy"))

    response = await _post(async_client, printer.id, h3c)

    assert response.status_code == 409
    assert response.json()["detail"]["error"] == "printer_busy"
    assert h3c._client.sent == []


@pytest.mark.asyncio
async def test_the_route_is_only_for_a_rack(async_client, printer_factory):
    printer = await printer_factory(model="X1C")
    plain = _client(H3C_FRAME, "H3C")
    plain.tray_layout = lambda: TrayLayout(units=((0, AmsType.AMS),))

    response = await _post(async_client, printer.id, plain)

    assert response.status_code == 422
