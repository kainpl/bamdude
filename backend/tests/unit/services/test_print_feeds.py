"""What a print fed from: the tray plan (the usage tracker's order of trust), the grams per slot, the nozzles."""

import pytest

from backend.app.services.print_feeds import (
    PrintFeeds,
    ams_unit_share,
    nozzle_plan_of_wire,
    nozzle_share,
    slot_trays,
)
from backend.app.utils.tray_ids import unit_of_tray

# -- the unit of a tray --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tray", "unit"),
    [
        (0, 0),
        (5, 1),
        (15, 3),
        (63, 15),
        (128, 128),  # an AMS-HT is its own tray
        (135, 135),
        # The A2L's AMS Lite (global 24..27) is stored as unit 6 (``normalize_am_unit_id``), as every
        # reader stores it and as the module report gives it.
        (24, 6),
        (27, 6),
        (254, None),
        (255, None),
        (247, None),  # a direct rack's external input
        (-1, None),
        (300, None),
    ],
)
def test_unit_of_tray(tray, unit):
    assert unit_of_tray(tray) == unit


def test_unit_of_tray_on_a_direct_rack():
    # The rack AMS's trays (AMS 3H from 28, AMS 3P from 37) are its unit on a direct-rack printer only.
    assert unit_of_tray(28, direct_rack=True) == 32
    assert unit_of_tray(36, direct_rack=True) == 32
    assert unit_of_tray(37, direct_rack=True) == 33
    assert unit_of_tray(28) == 7
    assert unit_of_tray(2, direct_rack=True) == 0


# -- the tray plan: the tracker's priorities 1-3 ---------------------------------------------


def test_the_command_comes_first():
    assert slot_trays([0, 1], [4, 5], [8, 9]) == [0, 1]


def test_the_queue_row_without_a_command():
    assert slot_trays(None, [4, 5], [8, 9]) == [4, 5]
    assert slot_trays([], [4, 5], None) == [4, 5]


def test_the_queue_row_names_the_externals_the_command_lost():
    assert slot_trays([0, -1], [0, 255], None) == [0, 255]
    # A queue row that cannot answer for the slot leaves its marker.
    assert slot_trays([0, -1], [0, 3], None) == [0, -1]


def test_the_live_mapping_last():
    assert slot_trays(None, None, [8, 9]) == [8, 9]


def test_no_plan():
    assert slot_trays(None, None, None) is None
    assert slot_trays([], [], []) is None


# -- shares --------------------------------------------------------------------------------


def _feeds(trays, grams, nozzles=None):
    return PrintFeeds(slot_trays=trays, slot_grams=grams, nozzle_plan=nozzles)


def test_ams_unit_share_by_grams():
    feeds = _feeds([1, 255], {1: 30.0, 2: 10.0})

    assert ams_unit_share(feeds, 0) == pytest.approx(0.75)
    assert ams_unit_share(feeds, 1) == 0.0


def test_an_external_only_print_feeds_no_unit():
    feeds = _feeds([255, 254], {1: 30.0, 2: 10.0})

    assert ams_unit_share(feeds, 0) == 0.0
    assert ams_unit_share(feeds, None) == 0.0


def test_an_unknown_unit_takes_every_ams_slot():
    feeds = _feeds([1, 5, 255], {1: 30.0, 2: 10.0, 3: 60.0})

    assert ams_unit_share(feeds, None) == pytest.approx(0.4)


def test_nothing_known_is_no_share():
    assert ams_unit_share(_feeds(None, {1: 30.0}), 0) is None
    assert ams_unit_share(_feeds([-1], None), 0) is None  # a plan that names no tray


def test_a_known_plan_without_grams_decides_by_its_slots():
    # The 3MF is not analysed (yet, or ever): the plan still says which unit fed the print. An
    # external-only print used no AMS -- no row -- never «unknown, so every AMS».
    assert ams_unit_share(_feeds([255], None), 0) == 0.0
    assert ams_unit_share(_feeds([1], None), 0) == 1.0
    assert ams_unit_share(_feeds([1, 255], None), 0) == pytest.approx(0.5)
    assert ams_unit_share(_feeds([1, 255], None), None) == pytest.approx(0.5)
    nozzles = {1: "extruder:0", 2: "extruder:1"}
    assert nozzle_share(_feeds([1, 2], None, nozzles), "extruder:0") == pytest.approx(0.5)
    assert nozzle_share(_feeds([1, 2], None, nozzles), "rack:3") == 0.0


def test_a_print_of_no_grams_shares_by_its_slots():
    # Stopped before its first layer: 0 g, but the plan still names the unit it fed from.
    feeds = _feeds([1, 255], {1: 0.0, 2: 0.0})

    assert ams_unit_share(feeds, 0) == pytest.approx(0.5)
    assert ams_unit_share(feeds, 2) == 0.0


def test_the_a2l_unit_matches_either_number():
    feeds = _feeds([24], {1: 10.0})

    assert ams_unit_share(feeds, 6) == 1.0
    assert ams_unit_share(feeds, 16) == 1.0


def test_a_slot_without_a_tray_is_no_units():
    feeds = _feeds([1, -1], {1: 30.0, 2: 10.0})

    assert ams_unit_share(feeds, 0) == pytest.approx(0.75)


def test_nozzle_share():
    feeds = _feeds([1, 2], {1: 30.0, 2: 10.0}, {1: "extruder:0", 2: "extruder:1"})

    assert nozzle_share(feeds, "extruder:0") == pytest.approx(0.75)
    assert nozzle_share(feeds, "rack:3") == 0.0
    assert nozzle_share(_feeds([1], {1: 30.0}), "extruder:0") is None


def test_the_nozzle_plan_of_a_wire_mapping():
    # Physical nozzle id per slot: 0 / 1 the extruders, 16..21 rack positions 1..6; -1 not printed.
    assert nozzle_plan_of_wire([1, 16, -1, 19]) == {1: "extruder:1", 2: "rack:1", 4: "rack:4"}
    assert nozzle_plan_of_wire("[0, 1]") == {1: "extruder:0", 2: "extruder:1"}
    assert nozzle_plan_of_wire(None) is None
    assert nozzle_plan_of_wire([-1, -1]) is None
    assert nozzle_plan_of_wire("not json") is None
