"""An AMS runout code names its unit — AMS A-H, AMS-HT A-H — and the journal books that tray.

Bambu Studio's catalogues number the unit in the code's second byte: ``0701_2300_0002_0001`` is
"AMS B Slot 4 filament has run out", ``1803_2000_…`` "AMS-HT D Slot 1". The classifier read only
unit A (``0700``) and no AMS-HT at all, so every other unit's runout reached the journal through
its 8-char twin, by the tray loaded at the time — or not at all on a printer with two AMS whose
loaded tray was another slot. A unit the printer does not list under that number (the A2L's AMS
Lite reports as unit 0 and is listed as 16) keeps the reading it had.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.app.services.bambu_mqtt import BambuMQTTClient
from backend.app.services.hms_errors import classify_runout_ecode


@pytest.mark.parametrize(
    ("code", "kind", "scope", "slot", "unit", "tray", "transitional"),
    [
        ("0700230000020001", "pause", "ams_slot", 3, 0, None, False),
        ("0701230000020001", "pause", "ams_slot", 3, 1, None, False),
        ("0707200000030002", "autoswitch", "ams_slot", 0, 7, None, False),
        ("0703210000030001", "pause", "ams_slot", 1, 3, None, True),
        ("1803200000020001", "pause", "ams_slot", 0, 131, None, False),
        ("1800200000030002", "autoswitch", "ams_slot", 0, 128, None, False),
        ("0701730000020005", "ambiguous", "ams_slot", 3, 1, None, False),  # failed to feed AMS B slot 4
        # Part 70's feed failure is "AMS B Slot 1" in the newer catalogues and "outside the AMS"
        # on the X1 / P1: it does not name a slot on every model, so it stays the unit's.
        ("0701700000020005", "ambiguous", "ams_unit", None, 1, None, False),
        ("1800700000020005", "ambiguous", "ams_unit", None, 128, None, False),
        ("0701700000020007", "pause", "ams_unit", None, 1, None, True),
        ("1800700000020007", "pause", "ams_unit", None, 128, None, True),
        ("18FF200000020001", "external", "external", None, None, 255, False),
        ("18FE200000020001", "external", "external", None, None, 254, False),
    ],
)
def test_the_unit_families(code, kind, scope, slot, unit, tray, transitional):
    m = classify_runout_ecode(code)
    assert m is not None, code
    assert (m.kind, m.scope, m.slot_in_unit, m.unit, m.external_tray, m.transitional) == (
        kind,
        scope,
        slot,
        unit,
        tray,
        transitional,
    )


@pytest.mark.parametrize("code", ["0701700000020001", "1800700000020001", "0708230000020001", "0700240000020001"])
def test_what_is_not_a_unit_runout(code):
    """A failed pull-out is no runout; unit 08 and slot 5 of an AMS do not exist."""
    assert classify_runout_ecode(code) is None


def _client(units, tray_now, model="H2D") -> BambuMQTTClient:
    client = BambuMQTTClient(ip_address="192.0.2.50", serial_number="UNITS001", access_code="x", model=model)
    ams = [{"id": str(u), "tray": [{"id": str(k)} for k in range(1 if u >= 128 else 4)]} for u in units]
    client.state.raw_data = {"ams": {"ams": ams}, "vt_tray": [{"id": 254}, {"id": 255}]}
    client.state.tray_now = tray_now
    return client


@pytest.mark.parametrize(
    ("units", "tray_now", "code", "expected"),
    [
        ([0, 1], 2, "0701230000020001", 7),  # AMS B slot 4, the loaded tray elsewhere
        ([0, 1], 7, "0700230000020001", 3),  # the code says AMS A — not B's slot 4 that is loaded
        ([0, 128], 0, "1800200000020001", 128),
        ([0, 128], 0, "1800210000020001", None),  # an AMS-HT has one slot
        ([0, 1], 2, "0702230000020001", None),  # no AMS C on this printer, two units listed
        ([16], 25, "0700210000020001", None),  # the A2L's Lite: unit 0 is not listed, as before
    ],
)
def test_the_named_unit_s_tray_is_booked(units, tray_now, code, expected):
    client = _client(units, tray_now)
    assert client._resolve_runout_tray(classify_runout_ecode(code)) == expected


def test_a_unit_s_generic_code_takes_the_loaded_tray_only_from_that_unit():
    code = classify_runout_ecode("0701700000020007")
    assert _client([0, 1], 6)._resolve_runout_tray(code) == 6
    assert _client([0, 1], 2)._resolve_runout_tray(code) is None


def _detecting(units, tray_now, *codes) -> Mock:
    client = _client(units, tray_now)
    client._was_running = True
    client._runout_seeded = True
    client.state.layer_num, client.state.total_layers = 120, 500
    client.state.hms_errors = [SimpleNamespace(full_code=c) for c in codes]
    client.on_usage_event = Mock()
    client._detect_runout_signals()
    return client.on_usage_event


def test_a_second_ams_runout_is_one_episode_on_its_slot():
    """hms[] before print_error: the slot code books AMS B slot 4, its 8-char twin the same tray."""
    _detecting([0, 1], 7, "0701230000020001", "07018011").assert_called_once_with("runout", "pause", 7, 120)


def test_a_second_ams_autoswitch_is_recorded():
    """An auto-switch has no 8-char twin: on AMS B it was lost, the backup segment unbooked."""
    _detecting([0, 1], 4, "0701230000030002").assert_called_once_with("runout", "autoswitch", 7, 120)


def test_a_second_ams_runout_is_its_slot_while_another_tray_feeds():
    """With the loaded tray elsewhere the code's slot is still known; the 8-char twin alone had only
    the loaded tray to go by."""
    _detecting([0, 1], 2, "0701230000020001").assert_called_once_with("runout", "pause", 7, 120)
