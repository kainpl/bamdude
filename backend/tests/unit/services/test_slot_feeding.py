"""Whether a running print feeds from an AMS slot now (``services/slot_feeding``).

One answer for the AMS pass and for every door that puts a spool's own preset over
a Bambu tag's profile (G03 spec §P, consilium r7 R7-M2); on a direct rack a tray
loaded into a docked hotend as well (r8, R8-L1).
"""

from __future__ import annotations

import copy
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.app.services.bambu_mqtt import BambuMQTTClient
from backend.app.services.printer_manager import printer_manager
from backend.app.services.slot_feeding import running_print_feeds, slot_feeds_print
from backend.tests.unit.test_h3c_p3c_telemetry import H3C_FRAME


class _Hotend:
    def __init__(self, ams_id: int, tray_id: int, has_filament: bool = True):
        self.place, self.has_filament = (ams_id, tray_id), has_filament

    def holds(self, ams_id: int, tray_id: int) -> bool:
        return self.place == (ams_id, tray_id)


def _status(state: str = "RUNNING", tray_now: int = 255, **extra) -> SimpleNamespace:
    return SimpleNamespace(state=state, tray_now=tray_now, **extra)


def test_the_slot_tray_now_names_feeds():
    assert slot_feeds_print(_status(tray_now=6), 1, 2, printer_id=None)
    assert not slot_feeds_print(_status(tray_now=5), 1, 2, printer_id=None)


def test_each_hotends_own_slot_feeds_on_a_dual_nozzle_printer():
    status = _status(tray_now=0, extruder_slots={0: _Hotend(0, 0), 1: _Hotend(1, 3)})
    assert slot_feeds_print(status, 1, 3, printer_id=None)
    assert not slot_feeds_print(status, 1, 2, printer_id=None)


def test_a_hotend_without_filament_feeds_nothing():
    assert not slot_feeds_print(_status(extruder_slots={1: _Hotend(1, 3, has_filament=False)}), 1, 3, printer_id=None)


def test_no_status_feeds_nothing():
    assert not slot_feeds_print(None, 0, 0, printer_id=None)
    assert not running_print_feeds(None, 0, 0, printer_id=None)


@pytest.mark.parametrize("state", ["RUNNING", "PAUSE", "running"])
def test_a_print_that_runs_or_stands_paused_feeds(state):
    assert running_print_feeds(_status(state, tray_now=1), 0, 1, printer_id=None)


@pytest.mark.parametrize("state", ["IDLE", "FINISH", "FAILED", "PREPARE", "", None])
def test_without_a_running_print_nothing_feeds(state):
    assert not running_print_feeds(_status(state, tray_now=1), 0, 1, printer_id=None)


# ── a direct rack (H3C): the hotend on the toolhead and the docked ones ──────

RACK_PRINTER = 77


@pytest.fixture
def h3c():
    """Mid-print on the hotend of dock 6 (``tray_now`` 34 = rack slot 6); dock 2 holds rack slot 2 at its inlet."""
    frame = copy.deepcopy(H3C_FRAME)
    frame["device"]["nozzle"]["info"][2]["snow"] = (32 << 8) | 2
    client = BambuMQTTClient(ip_address="192.0.2.1", serial_number="H3C0001", access_code="x", model="H3C")
    client._process_message({"print": frame})
    client.state.state = "RUNNING"
    with patch.dict(printer_manager._clients, {RACK_PRINTER: client}):
        yield client


def test_the_mounted_hotends_tray_feeds(h3c):
    assert running_print_feeds(h3c.state, 32, 6, printer_id=RACK_PRINTER)


def test_a_tray_loaded_into_a_docked_hotend_feeds(h3c):
    """A multi-tool print switches to that hotend without a reload."""
    assert running_print_feeds(h3c.state, 32, 2, printer_id=RACK_PRINTER)
    assert not running_print_feeds(h3c.state, 32, 2, printer_id=None)  # the status alone does not tell


def test_a_rack_tray_in_no_hotend_does_not_feed(h3c):
    assert not running_print_feeds(h3c.state, 32, 3, printer_id=RACK_PRINTER)


def test_not_after_the_print(h3c):
    h3c.state.state = "FINISH"
    assert not running_print_feeds(h3c.state, 32, 2, printer_id=RACK_PRINTER)
