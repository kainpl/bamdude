"""Each filament on the side of its spool and its nozzle size; a plate's manual map kept
(G01·П1 §8, §9; N05, N06).

The steps: (1) a person's pick stands; (2) a plate's manual map pins its entries against
the spools; (3) a side any printer has at another nozzle size is closed — with one closed,
every printed filament not picked goes to the open one; (4) a filament whose matching
spools sit on one side only, on every printer, goes there; (5) a map is sent when a plate
has its own, a side is closed, or a step decided a side.
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from backend.app.services.printer_feed_snapshot import FeedSource
from backend.app.services.slice_nozzle_plan import (
    Hotend,
    PrinterNozzles,
    SpoolFilament,
    plan_filament_map,
    profile_extruders,
    used_extruders,
)
from backend.tests.unit.services.test_slice_nozzle_plan_flow import H2C_VALUES, H2D_VALUES, H3C_VALUES

H2D = profile_extruders(H2D_VALUES)
H2C = profile_extruders(H2C_VALUES)
H3C = profile_extruders(H3C_VALUES)
RED = "FF0000"
LEFT, RIGHT = 1, 0  # MQTT extruders


def spool(material, color, *nozzles, kind="ams", sid=0):
    return FeedSource(id=sid, kind=kind, material=material, color=color, nozzles=tuple(nozzles))


def printer(pid, *sources, left=0.4, right=0.4):
    return PrinterNozzles(pid, {LEFT: Hotend(left, "standard"), RIGHT: Hotend(right, "standard")}, (), tuple(sources))


pla_red = SpoolFilament("PLA", RED)
f1 = SpoolFilament("PLA", "00FF00")
f2 = SpoolFilament("PETG", "0000FF")
h2d_04_04_no_spools = printer(1)
a_04_02 = printer(1, right=0.2)
b_04_02 = printer(2, right=0.2)
a_02_04 = printer(1, left=0.2)
h2d_red_left = printer(1, spool("PLA", RED, LEFT))


def plan(filaments, *printers, requested=None, manual=None, plate=1, used=None, profile=H2D):
    if used is None:
        used = {plate or 1: set(range(1, len(filaments) + 1))}
    return plan_filament_map(profile, filaments, requested, manual or {}, plate, used, list(printers))


# --- step 4: the spools ---------------------------------------------------------------


def test_a_spool_on_one_side_everywhere_decides_it():
    d = plan([pla_red], h2d_red_left)
    assert d.sent == (1,) and d.steps == frozenset({"spool"}) and d.reasons == ("spool",)
    d = plan([pla_red], printer(1, spool("PLA", RED, RIGHT)))
    assert d.sent == (2,)


def test_a_left_b_right_stays_on_base():
    d = plan([pla_red], printer(1, spool("PLA", RED, LEFT)), printer(2, spool("PLA", RED, RIGHT)))
    assert d.sent is None and d.steps == frozenset()


def test_a_printer_without_a_match_is_no_veto():
    d = plan([pla_red], printer(1, spool("PLA", RED, LEFT)), printer(2, spool("PETG", RED, RIGHT)))
    assert d.sent == (1,)


def test_fts_gives_both_sides():
    assert plan([pla_red], printer(1, spool("PLA", RED, LEFT, RIGHT))).sent is None


def test_source_with_no_nozzles_decides_nothing():
    assert plan([pla_red], printer(1, spool("PLA", RED, LEFT), spool("PLA", RED, sid=1))).sent is None


def test_external_holder_is_a_side():
    assert plan([pla_red], printer(1, spool("PLA", RED, RIGHT, kind="external", sid=254))).sent == (2,)


def test_the_colour_must_match_by_its_key():
    assert plan([pla_red], printer(1, spool("PLA", "FF0000FF", LEFT))).sent == (1,)
    assert plan([pla_red], printer(1, spool("PLA", "00FF00", LEFT))).sent is None


def test_a_colour_no_eye_tells_apart_is_the_spools():
    """The router's own rule for a forced colour (#3763); the very same colour still comes first."""
    green = SpoolFilament("PLA", "55B688")
    assert plan([green], printer(1, spool("PLA", "55B687FF", RIGHT))).sent == (2,)
    both = printer(1, spool("PLA", "55B687FF", LEFT), spool("PLA", "55B688FF", RIGHT, sid=1))
    assert plan([green], both).sent == (2,)
    assert plan([SpoolFilament("PLA", "00000000")], printer(1, spool("PLA", "000000FF", RIGHT))).sent is None


@pytest.mark.parametrize("profile", [H2D, H2C], ids=["H2D", "H2C"])
def test_the_very_same_colour_on_one_printer_comes_before_a_shade_on_another(profile):
    """The shade cancelled the side, and the job then waited on both printers."""
    green = SpoolFilament("PLA", "55B688")
    one = h2c if profile is H2C else printer
    farm = [one(1, spool("PLA", "55B688FF", RIGHT)), one(2, spool("PLA", "55B687FF", LEFT))]
    assert plan([green], *farm, profile=profile).sent == (2,)
    assert plan([green], *reversed(farm), profile=profile).sent == (2,)


def test_support_spool_matches_gfs02_plain_pla_does_not():
    support = SpoolFilament("PLA-S", RED)
    farm = (printer(1, spool("PLA-S", RED, RIGHT)), printer(2, spool("PLA", RED, LEFT, sid=1)))
    assert plan([support], *farm).sent == (2,)
    assert plan([pla_red], *farm).sent == (1,)


def test_an_unread_material_stays_on_base():
    assert plan([SpoolFilament(None, RED)], h2d_red_left).sent is None


def test_an_unprinted_slot_is_not_moved():
    d = plan([f1, pla_red], h2d_red_left, used={1: {1}})
    assert d.sent is None
    d = plan([pla_red, f1], h2d_red_left, used={1: {1}})
    assert d.sent == (1, 1) and d.reasons == ("spool", None)


# --- step 1: the person ----------------------------------------------------------------


def test_a_persons_pick_stands_and_zero_is_ours():
    d = plan([pla_red, f1], h2d_red_left, requested=[2, 0])
    assert d.sent == (2, 1) and d.reasons == ("person", None) and "person" in d.steps


def test_person_pick_is_never_moved_by_size():
    d = plan([pla_red], a_04_02, requested=[2])
    assert d.sent == (2,) and not d.retry_allowed and not d.embedded_retry_allowed


def test_a_non_zero_pick_needs_two_plain_extruders():
    for profile in (None, H2C, H3C):
        with pytest.raises(HTTPException) as raised:
            plan([pla_red], profile=profile, requested=[1])
        assert raised.value.status_code == 422
        assert plan([pla_red], profile=profile, requested=[0]).sent is None
        assert plan([pla_red], profile=profile).sent is None


# --- step 3: the nozzle size -----------------------------------------------------------


def test_any_printer_closes_a_side():
    d = plan([f1], h2d_04_04_no_spools, a_04_02)
    assert d.sent == (1,) and d.closed == frozenset({2}) and d.steps == frozenset({"size"})


def test_r4_left04_right02_everywhere_one_and_two_filaments():
    assert plan_filament_map(H2D, [f1], None, {}, 1, {1: {1}}, [a_04_02, b_04_02]).sent == (1,)
    assert plan_filament_map(H2D, [f1, f2], None, {}, 1, {1: {1, 2}}, [a_04_02, b_04_02]).sent == (1, 1)


def test_one_closed_side_beats_the_spools():
    d = plan([pla_red], printer(1, spool("PLA", RED, RIGHT)), b_04_02)
    assert d.sent == (1,) and d.reasons == ("size",)


def test_size_moves_a_manual_plate_entry():
    d = plan([pla_red], a_04_02, manual={1: [2]})
    assert d.sent == (1,) and d.reasons == ("size",) and d.retry == (2,)
    assert not d.retry_allowed and not d.embedded_retry_allowed


def test_r5_both_sides_closed_plate_n_and_zero():
    for plate in (1, 0):
        d = plan_filament_map(H2D, [f1, f2], None, {}, plate, {1: {1, 2}}, [a_02_04, b_04_02])
        assert d.sent == (1, 1) and not d.retry_allowed and not d.embedded_retry_allowed
        assert d.closed == frozenset({1, 2})


def test_both_sides_closed_still_sends_manual_entry_else_one():
    assert plan([f1, f2], a_02_04, b_04_02, manual={1: [2, 1]}).sent == (2, 1)
    assert plan([f1, f2], a_02_04, b_04_02).sent == (1, 1)


def test_an_unread_diameter_closes_nothing():
    assert plan([f1], printer(1, right=None)).sent is None


# --- step 2 and 5: a plate's own map -------------------------------------------------------


def test_manual_plate_map_is_always_sent():
    d = plan([f1, f2], h2d_04_04_no_spools, manual={1: [2, 1]})
    assert d.sent == (2, 1) and d.steps == frozenset({"plate"}) and d.reasons == ("plate", "plate")


def test_a_manual_entry_is_pinned_against_the_spools():
    assert plan([pla_red], h2d_red_left, manual={1: [2]}).sent == (2,)


def test_another_plates_manual_map_is_not_this_plates():
    assert plan([f1], h2d_04_04_no_spools, manual={2: [2]}).sent is None


def test_nothing_sent_without_map_or_decision():
    assert plan_filament_map(H2D, [pla_red], None, {}, 1, {1: {1}}, [h2d_04_04_no_spools]).sent is None


def test_no_map_for_a_direct_rack_or_a_single_extruder():
    assert plan([pla_red], h2d_red_left, profile=H3C).sent is None
    assert plan([pla_red], h2d_red_left, profile=None).sent is None


# --- an H2C: one filament on its spool's side (upstream #4074) ----------------------------


def h2c(pid, *sources, left=0.4, docks=(0.4, 0.4)):
    return PrinterNozzles(
        pid, {LEFT: Hotend(left, "standard")}, tuple(Hotend(d, "standard") for d in docks), tuple(sources)
    )


red_right, red_left = spool("PLA", RED, RIGHT), spool("PLA", RED, LEFT)


def test_one_filament_goes_to_the_h2cs_side_its_spool_is_on():
    d = plan([pla_red], h2c(1, red_right), profile=H2C)
    assert d.sent == (2,) and d.reasons == ("spool",)
    assert d.retry is None and d.retry_allowed and d.embedded_retry_allowed
    assert plan([pla_red], h2c(1, red_left), profile=H2C).sent == (1,)


def test_a_spool_on_both_sides_or_none_leaves_the_h2c_to_the_slicer():
    assert plan([pla_red], h2c(1, red_left, red_right), profile=H2C).sent is None
    assert plan([pla_red], h2c(1, red_left), h2c(2, red_right), profile=H2C).sent is None
    assert plan([f1], h2c(1, red_right), profile=H2C).sent is None
    assert plan([SpoolFilament(None, RED)], h2c(1, red_right), profile=H2C).sent is None
    assert plan([SpoolFilament("PLA", "")], h2c(1, spool("PLA", "", RIGHT)), profile=H2C).sent is None


def test_several_filaments_on_an_h2c_are_not_placed():
    """A rack hotend per filament cannot be named in the print command."""
    d = plan([pla_red, f1], h2c(1, red_right), profile=H2C)
    assert d.sent is None and d.reasons == (None, None)


def test_the_one_filament_an_h2cs_plate_prints_is_placed():
    # A project of three filaments; the plate prints the second.
    d = plan([f1, pla_red, f2], h2c(1, red_right), profile=H2C, used={1: {2}, 2: {1, 3}})
    assert d.sent == (1, 2, 1) and d.reasons == (None, "spool", None)
    # Every plate at once: only when they all print the same one.
    assert plan([f1, pla_red], h2c(1, red_right), profile=H2C, plate=0, used={1: {2}, 2: {2}}).sent == (1, 2)
    assert plan([f1, pla_red], h2c(1, red_right), profile=H2C, plate=0, used={1: {2}, 2: {1}}).sent is None
    assert plan([f1, pla_red], h2c(1, red_right), profile=H2C, plate=0, used={1: {2}, 2: None}).sent is None


def test_an_h2cs_plate_with_its_own_map_keeps_it():
    assert plan([pla_red], h2c(1, red_right), profile=H2C, manual={1: [1]}).sent is None
    assert plan([pla_red], h2c(1, red_right), profile=H2C, manual={2: [1]}).sent == (2,)
    assert plan([pla_red], h2c(1, red_right), profile=H2C, plate=0, manual={2: [1]}).sent is None


def test_a_side_of_another_nozzle_size_takes_no_filament_on_an_h2c():
    assert plan([pla_red], h2c(1, red_right, docks=(0.6, 0.6)), profile=H2C).sent is None
    assert plan([pla_red], h2c(1, red_left, left=0.6), profile=H2C).sent is None
    # One dock of the size is enough, and a size not read closes nothing.
    assert plan([pla_red], h2c(1, red_right, docks=(0.6, 0.4)), profile=H2C).sent == (2,)
    assert plan([pla_red], h2c(1, red_right, docks=(0.6, None)), profile=H2C).sent == (2,)
    assert plan([pla_red], h2c(1, red_right, docks=()), profile=H2C).sent == (2,)


def test_a_side_is_still_not_picked_by_hand_on_an_h2c():
    with pytest.raises(HTTPException) as raised:
        plan([pla_red], h2c(1, red_right), profile=H2C, requested=[2])
    assert raised.value.status_code == 422


# --- plate 0 (§9) ---------------------------------------------------------------------


def test_plate_zero_agreeing_manual_maps_else_one():
    used = {1: {1, 2}, 2: {1, 2}}
    assert plan([f1, f2], h2d_04_04_no_spools, plate=0, used=used, manual={1: [2, 2]}).sent == (2, 2)
    d = plan([f1, f2], h2d_04_04_no_spools, plate=0, used=used, manual={1: [2, 2], 2: [1, 2]})
    assert d.sent == (1, 2) and d.reasons == (None, "plate")


def test_plate_zero_reads_only_the_manual_plates_printing_the_filament():
    used = {1: {1}, 2: {2}}
    assert plan([f1, f2], h2d_04_04_no_spools, plate=0, used=used, manual={1: [2, 1], 2: [1, 1]}).sent == (2, 1)


def test_retry_map_plate_zero_manual_and_auto():
    used = {1: {1, 2}, 2: {1, 2}}
    d = plan([pla_red, f2], h2d_red_left, plate=0, used=used, manual={1: [2, 2], 2: [1, 2]})
    assert d.retry == (1, 2)
    assert plan([pla_red, f2], h2d_red_left, plate=0, used=used).retry is None


def test_plate_zero_logs_plates_that_lost_their_map():
    used = {1: {1, 2}, 2: {1, 2}}
    d = plan([pla_red, f2], h2d_red_left, a_04_02, plate=0, used=used, manual={1: [2, 2]})
    assert d.sent == (1, 1)
    line = next(line for line in d.log if "plate" in line and "map" in line)
    assert "1" in line and "2" in line


# --- the retries (§9.1) -----------------------------------------------------------------


def test_spool_left_single_filament_retry_without_map():
    d = plan_filament_map(H2D, [pla_red], None, {}, 1, {1: {1}}, [h2d_red_left])
    assert d.sent == (1,) and d.retry is None and d.retry_allowed and d.embedded_retry_allowed


def test_manual_unchanged_map_has_no_retry():
    d = plan([f1, f2], h2d_04_04_no_spools, manual={1: [2, 1]})
    assert d.retry == (2, 1) and not d.retry_allowed and d.embedded_retry_allowed


def test_a_spool_move_of_a_manual_plate_retries_its_own_map():
    d = plan([pla_red, f2], h2d_red_left, manual={1: [2, 2]})
    assert d.sent == (2, 2)  # pinned: the spool does not move a manual entry
    d = plan([pla_red, f2], h2d_red_left, plate=0, used={1: {1, 2}, 2: {1, 2}}, manual={1: [2, 2], 2: [1, 2]})
    assert d.sent == (1, 2) and d.retry == (1, 2) and not d.retry_allowed


# --- the used extruders (§6) -------------------------------------------------------------


def test_used_extruders_follow_the_sent_map():
    d = plan([pla_red, f1], h2d_red_left, requested=[0, 2])
    assert used_extruders(d, H2D, {1, 2}) == frozenset({1, 2})
    assert used_extruders(d, H2D, {2}) == frozenset({2})
    nothing = plan([f1], h2d_04_04_no_spools)
    assert used_extruders(nothing, H2D, {1}) == frozenset({1, 2})
    assert used_extruders(nothing, H2C, {1}) == frozenset({1, 2})
    assert used_extruders(nothing, H3C, {1}) == frozenset({1})
    # A rack counts as used only when the filament is on it: its flow is then the slice's.
    assert used_extruders(plan([pla_red], h2c(1, red_right), profile=H2C), H2C, {1}) == frozenset({2})
