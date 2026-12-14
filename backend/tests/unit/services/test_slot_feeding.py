"""Whether a running print feeds from an AMS slot now (``services/slot_feeding``).

One answer for the AMS pass and for every door that puts a spool's own preset over
a Bambu tag's profile (G03 spec §P, consilium r7 R7-M2).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.app.services.slot_feeding import running_print_feeds, slot_feeds_print


class _Hotend:
    def __init__(self, ams_id: int, tray_id: int, has_filament: bool = True):
        self.place, self.has_filament = (ams_id, tray_id), has_filament

    def holds(self, ams_id: int, tray_id: int) -> bool:
        return self.place == (ams_id, tray_id)


def _status(state: str = "RUNNING", tray_now: int = 255, **extra) -> SimpleNamespace:
    return SimpleNamespace(state=state, tray_now=tray_now, **extra)


def test_the_slot_tray_now_names_feeds():
    assert slot_feeds_print(_status(tray_now=6), 1, 2)
    assert not slot_feeds_print(_status(tray_now=5), 1, 2)


def test_each_hotends_own_slot_feeds_on_a_dual_nozzle_printer():
    status = _status(tray_now=0, extruder_slots={0: _Hotend(0, 0), 1: _Hotend(1, 3)})
    assert slot_feeds_print(status, 1, 3)
    assert not slot_feeds_print(status, 1, 2)


def test_a_hotend_without_filament_feeds_nothing():
    assert not slot_feeds_print(_status(extruder_slots={1: _Hotend(1, 3, has_filament=False)}), 1, 3)


def test_no_status_feeds_nothing():
    assert not slot_feeds_print(None, 0, 0)
    assert not running_print_feeds(None, 0, 0)


@pytest.mark.parametrize("state", ["RUNNING", "PAUSE", "running"])
def test_a_print_that_runs_or_stands_paused_feeds(state):
    assert running_print_feeds(_status(state, tray_now=1), 0, 1)


@pytest.mark.parametrize("state", ["IDLE", "FINISH", "FAILED", "PREPARE", "", None])
def test_without_a_running_print_nothing_feeds(state):
    assert not running_print_feeds(_status(state, tray_now=1), 0, 1)
