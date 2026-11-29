"""An AMS runout code names its unit — AMS A-H, AMS-HT A-H, AMS Lite — and the journal books that tray.

Bambu Studio's catalogues number the unit in the code's second byte: ``0701_2300_0002_0001`` is
"AMS B Slot 4 filament has run out", ``1803_2000_…`` "AMS-HT D Slot 1", ``1200_2300_…`` "AMS lite
Slot 4" (A1, A1 mini). The classifier read only unit A (``0700``), no AMS-HT and no AMS Lite, so
every other unit's runout reached the journal through its 8-char twin, by the tray loaded at the
time — and an auto-switch, which has no twin, not at all. A unit the printer does not list is no
other unit's slot (acceptance R1-01); the twin takes the loaded tray only from its own unit
(R1-02). The A2L lists its Lite as unit 6 (physical 16), and which number its HMS codes carry is
unknown: there unit 0 can be either, one listed decides, two leave it to the loaded tray.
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
        # The AMS Lite (module 12, catalogues 030 / 039 / 26A): "AMS lite Slot 4 … automatically
        # switched", units 00-03. The 12FF holder pair stays the holder's.
        ("1200230000030002", "autoswitch", "ams_slot", 3, 0, None, False),
        ("1200200000020001", "pause", "ams_slot", 0, 0, None, False),
        ("1201210000030001", "pause", "ams_slot", 1, 1, None, True),
        ("1203200000020005", "pause", "ams_slot", 0, 3, None, True),
        ("12FF200000020001", "external", "external", None, None, 254, False),
        # The 8-char twin names its unit in the same byte (R1-02).
        ("07018011", "pause", "ams_unit", None, 1, None, False),
        ("1802801A", "pause", "ams_unit", None, 130, None, False),
        ("12008011", "pause", "ams_unit", None, 0, None, False),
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


@pytest.mark.parametrize(
    "code",
    ["0701700000020001", "1800700000020001", "0708230000020001", "0700240000020001", "1204230000020001"],
)
def test_what_is_not_a_unit_runout(code):
    """A failed pull-out is no runout; unit 08 of an AMS, slot 5 and an AMS Lite unit 04 do not exist."""
    assert classify_runout_ecode(code) is None


def _client(units, tray_now, model="H2D", a2l=False) -> BambuMQTTClient:
    client = BambuMQTTClient(ip_address="192.0.2.50", serial_number="UNITS001", access_code="x", model=model)
    ams = [{"id": str(u), "tray": [{"id": str(k)} for k in range(1 if u >= 128 else 4)]} for u in units]
    client.state.raw_data = {"ams": {"ams": ams}, "vt_tray": [{"id": 254}, {"id": 255}]}
    client.state.tray_now = tray_now
    # The A2L's Lite arrives as unit 16 and is listed as 6 (``_normalize_a2l_am_units``).
    client._has_a2l_am_unit = a2l
    return client


@pytest.mark.parametrize(
    ("units", "tray_now", "code", "expected"),
    [
        ([0, 1], 2, "0701230000020001", 7),  # AMS B slot 4, the loaded tray elsewhere
        ([0, 1], 7, "0700230000020001", 3),  # the code says AMS A — not B's slot 4 that is loaded
        ([0, 128], 0, "1800200000020001", 128),
        ([0, 128], 0, "1800210000020001", None),  # an AMS-HT has one slot
        ([0, 1], 2, "0702230000020001", None),  # no AMS C on this printer, two units listed
        ([0], 2, "0702230000020001", None),  # R1-01: no AMS C, not the only AMS's slot 4
        ([0], 3, "0702230000020001", None),  # … not even when that slot is the loaded tray
        ([0], 1, "1200230000030002", 3),  # an A1's AMS Lite (unit 0), the backup switched in
    ],
)
def test_the_named_unit_s_tray_is_booked(units, tray_now, code, expected):
    client = _client(units, tray_now)
    assert client._resolve_runout_tray(classify_runout_ecode(code)) == expected


@pytest.mark.parametrize(
    ("units", "tray_now", "code", "expected"),
    [
        ([6], 24, "0700210000020001", 25),  # the Lite alone: unit 0 is the Lite, as before
        ([6], 24, "1200210000020001", 25),
        ([0, 6], 25, "0700210000020001", 25),  # unit 0 and the Lite: the loaded tray decides
        ([0, 6], 1, "0700210000020001", 1),
        ([0, 6], 9, "0700210000020001", None),  # … and nothing when it is neither's slot 2
        ([6], 25, "0701210000020001", None),  # unit 1 is never the Lite
    ],
)
def test_on_the_a2l_unit_0_may_be_its_lite(units, tray_now, code, expected):
    client = _client(units, tray_now, model="A2L", a2l=True)
    assert client._resolve_runout_tray(classify_runout_ecode(code)) == expected


def test_a_unit_s_generic_code_takes_the_loaded_tray_only_from_that_unit():
    code = classify_runout_ecode("0701700000020007")
    assert _client([0, 1], 6)._resolve_runout_tray(code) == 6
    assert _client([0, 1], 2)._resolve_runout_tray(code) is None
    # The 8-char twin follows the same rule (R1-02); a unit the printer does not list has no
    # loaded tray to give.
    twin = classify_runout_ecode("07018011")
    assert _client([0, 1], 6)._resolve_runout_tray(twin) == 6
    assert _client([0, 1], 2)._resolve_runout_tray(twin) is None
    assert _client([0], 2)._resolve_runout_tray(twin) is None
    # A generic code that names no unit keeps the loaded tray.
    assert _client([0, 1], 2)._resolve_runout_tray(classify_runout_ecode("03008004")) == 2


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


def test_the_twin_beside_it_books_no_second_episode_on_the_feeding_tray():
    """R1-02: AMS B slot 4 ran out while AMS A slot 3 feeds. The twin 07018011 used to book tray 2 —
    a second row and notification, and a full reel closed as empty at the next change there. Now
    it is trayless and folds into the slot's open episode."""
    events = _detecting([0, 1], 2, "0701230000020001", "07018011")
    trays = [c.args[2] for c in events.call_args_list]
    assert 2 not in trays
    assert events.call_args_list[0].args == ("runout", "pause", 7, 120)


def test_a_unit_s_confirmation_listed_first_still_folds():
    """The unit's 0701_7000_0002_0007 listed before its slot code in one push: the slot's event goes
    out first, so the trayless confirmation folds into it (acceptance note)."""
    events = _detecting([0, 1], 2, "0701700000020007", "0701230000020001")
    assert events.call_args_list[0].args == ("runout", "pause", 7, 120)
    assert [c.args[2] for c in events.call_args_list][1:] == [None]


def test_an_a1_lite_autoswitch_is_recorded():
    """R1-03: the AMS Lite's auto-switch (1200_2k00_0003_0002) had no reading at all."""
    _detecting([0], 1, "1200230000030002").assert_called_once_with("runout", "autoswitch", 3, 120)
