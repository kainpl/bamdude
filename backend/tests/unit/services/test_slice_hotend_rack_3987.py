"""A direct rack's hotends go with the slice (upstream #3987; G01·C01).

An H3C and a P3C are one slicer extruder with nine or seven hotends. Told the rack, Bambu
Studio puts each filament on a hotend it can print from (TPU 2.85 mm only on the TPU285 one);
without it the slice is for one Standard hotend, and no tray of a TPU285 hotend matches it.
On a direct rack the tray decides the hotend, so each filament is cut for the hotend its spool
feeds: left alone the CLI takes the first hotend that can print a filament, and a rack of
Standard and High Flow hotends then printed another colour (review r1).
Measured on the 02.09.02.65 CLI: ``research-artifacts/v141-g01-2026-12-24``.
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from backend.app.api.routes.library import _plan_preview
from backend.app.services.printer_feed_snapshot import FeedSource
from backend.app.services.slice_nozzle_plan import (
    Hotend,
    HotendRack,
    PrinterNozzles,
    SpoolFilament,
    plan_rack,
    profile_extruders,
    read_printer_nozzles,
)
from backend.app.services.slicer_api import SIDECAR_RACK_VERSION, SidecarVersion, SlicerApiService
from backend.app.utils.color_utils import color_match_key
from backend.app.utils.direct_rack import RackHotend
from backend.tests.unit.services.test_slice_nozzle_plan_build import Service, filament, plan, request
from backend.tests.unit.services.test_slice_nozzle_plan_flow import H2C_VALUES, H2D_VALUES, H3C_VALUES, X1C_VALUES

H3C = profile_extruders(H3C_VALUES)
STD, HF, TPU = "standard", "high_flow", "tpu285"
ANY: frozenset[str] = frozenset()
PLA_NEEDS = frozenset({"Standard", "High Flow"})
TPU_NEEDS = frozenset({"TPU285"})
#: The report's rack: seven Standard, one TPU285, one Standard of another size.
REPORT = [(0.4, STD)] * 7 + [(0.4, TPU), (0.2, STD)]


RED, GREEN, BLUE, WHITE, BLACK = "FF0000FF", "00FF00FF", "0000FFFF", "FFFFFFFF", "000000FF"


def spool(dock, colour, material="PLA", block=None, variant=None):
    """A spool whose tray feeds the hotend of ``dock``, counted from 1 as the dialog counts them."""
    return FeedSource(
        id=100 + dock,
        kind="ams",
        material=material,
        color=colour,
        variant=variant,
        rack_addr=dock - 1,
        feed_block=block,
    )


def h3c(printer_id, hotends, spools=()):
    positions = tuple(None if h is None else Hotend(*h) for h in hotends)
    return PrinterNozzles(printer_id, {}, tuple(p for p in positions if p), tuple(spools), positions)


def pla(colour, variant=None):
    return SpoolFilament("PLA", color_match_key(colour), variant)


def rack_of(printers, needs=(ANY,), profile=H3C, slicer="bambu_studio", log=None, filaments=None, plates=None):
    return plan_rack(
        profile,
        printers,
        filaments or [SpoolFilament(None, "")] * len(needs),
        needs,
        plates or [set(range(1, len(needs) + 1))],
        slicer=slicer,
        log=log if log is not None else [],
    )


def cut_for(printers, *colours, **kwargs):
    """The rack of a slice of PLA in ``colours``."""
    return rack_of(printers, [PLA_NEEDS] * len(colours), filaments=[pla(c) for c in colours], **kwargs)


# --- what is read ------------------------------------------------------------------------


def test_the_profile_says_how_many_hotends_its_rack_holds():
    assert H3C.rack_slots == 9
    assert profile_extruders(H2C_VALUES).rack_slots == 6
    assert profile_extruders(H2D_VALUES).rack_slots == 0 and profile_extruders(X1C_VALUES).rack_slots == 0


def test_a_direct_rack_is_read_position_by_position():
    hotends = [
        RackHotend(addr=0, exists=True, diameter=0.4, flow="high_flow"),
        RackHotend(addr=1, exists=False),
        RackHotend(addr=2, exists=True, is_hotend=False, diameter=0.4, flow="standard"),
        RackHotend(addr=3, exists=True, diameter=0.4, flow=""),
    ]
    snapshot = SimpleNamespace(
        model="H3C",
        nozzle_diameters={},
        rack=SimpleNamespace(hotends=tuple(hotends)),
        layout=SimpleNamespace(direct_rack=True),
        sources=(),
    )
    manager = SimpleNamespace(
        peek_status=lambda _id: (SimpleNamespace(nozzles=[], nozzle_rack=[]), 0.0, False),
        get_feed_snapshot=lambda _id: snapshot,
    )
    assert read_printer_nozzles(manager, 1).positions == (Hotend(0.4, "high_flow"), None, None, Hotend(0.4, None))


# --- the rack sent -------------------------------------------------------------------------


def test_the_reports_rack_goes_out_in_rack_order():
    assert rack_of([h3c(4, REPORT)]) == HotendRack(
        printer_id=4,
        volume_types=("Standard",) * 7 + ("TPU285", "Standard"),
        diameters=("0.4",) * 8 + ("0.2",),
        filaments=(1,),
    )


@pytest.mark.parametrize(
    "position",
    [None, (0.4, None), (None, STD), (0.4, "e3d_high_flow")],
    ids=["no hotend", "flow not read", "size not read", "no variant in the profile"],
)
def test_a_position_with_nothing_to_slice_for_keeps_its_place(position):
    """Named at another size, which the slicer leaves out: the hotends after it keep their numbers."""
    rack = rack_of([h3c(1, [position, *REPORT[1:]])])
    assert rack.volume_types == ("Standard",) * 7 + ("TPU285", "Standard")
    assert rack.diameters == ("0.2",) + ("0.4",) * 7 + ("0.2",)


def test_the_place_kept_is_never_of_the_profiles_own_size():
    fine = profile_extruders({**H3C_VALUES, "nozzle_diameter": ["0.2"]})
    rack = rack_of([h3c(1, [None] + [(0.2, STD)] * 8)], profile=fine)
    assert rack.diameters == ("0.4",) + ("0.2",) * 8


def test_a_rack_without_the_profiles_size_is_not_sent():
    other_size = h3c(1, [(0.6, STD)] * 9)
    assert rack_of([other_size]) is None
    assert rack_of([other_size, h3c(2, REPORT)]).printer_id == 2


def test_a_rack_of_another_length_than_the_profiles_is_not_sent():
    log: list[str] = []
    assert rack_of([h3c(1, [(0.4, STD)] * 7)], log=log) is None
    assert any("7" in line and "9" in line for line in log)
    # Nothing heard from the printer yet.
    assert rack_of([h3c(1, [])]) is None


def test_the_first_printer_whose_rack_can_print_every_filament_is_taken():
    standard, with_tpu = h3c(1, [(0.4, STD)] * 9), h3c(2, REPORT)
    assert rack_of([standard, with_tpu], [TPU_NEEDS]).printer_id == 2
    assert rack_of([standard, with_tpu], [PLA_NEEDS]).printer_id == 1
    assert rack_of([standard, with_tpu], [PLA_NEEDS, TPU_NEEDS]).printer_id == 2
    # The needed hotend at another size is no such hotend.
    wrong_size = h3c(3, [(0.4, STD)] * 8 + [(0.2, TPU)])
    assert rack_of([wrong_size, with_tpu], [TPU_NEEDS]).printer_id == 2


def test_no_rack_with_the_needed_hotend_takes_the_first_and_says_so():
    log: list[str] = []
    assert rack_of([h3c(1, [(0.4, STD)] * 9), h3c(2, [(0.4, HF)] * 9)], [PLA_NEEDS, TPU_NEEDS], log=log).printer_id == 1
    assert any("filament 2" in line and "TPU285" in line for line in log)


# --- the hotend of each filament -------------------------------------------------------------

#: Dock 1 High Flow, dock 8 TPU285, the rest Standard.
ONE_HF = [(0.4, HF)] + [(0.4, STD)] * 6 + [(0.4, TPU), (0.4, STD)]
#: High Flow and Standard in turn, dock 9 TPU285.
IN_TURN = [(0.4, HF), (0.4, STD)] * 4 + [(0.4, TPU)]


def test_a_filament_is_cut_for_the_hotend_its_spool_feeds():
    """The CLI alone takes dock 1, High Flow, and the job then printed the white spool there."""
    rack = cut_for([h3c(1, ONE_HF, [spool(1, WHITE), spool(2, RED)])], RED)
    assert rack.filaments == (2,) and rack.by_spool == {1}


def test_every_filament_of_a_slice_keeps_its_own_spools_hotend():
    printer = h3c(1, IN_TURN, [spool(2, RED), spool(4, GREEN), spool(6, BLUE), spool(1, WHITE)])
    assert cut_for([printer], RED, GREEN, BLUE).filaments == (2, 4, 6)
    assert cut_for([printer], BLUE, WHITE, RED).filaments == (6, 1, 2)


def test_two_spools_one_hotend_feeds_are_cut_for_that_one():
    """An AMS on one hotend: the slicer then purges between the colours."""
    trays = [spool(3, RED), spool(3, GREEN)]
    rack = cut_for([h3c(1, [(0.4, STD)] * 9, trays)], RED, GREEN)
    assert rack.filaments == (3, 3) and rack.by_spool == {1, 2}


def test_the_printer_that_has_the_spools_gives_the_rack():
    high_flow, standard = h3c(1, [(0.4, HF)] * 9, [spool(1, WHITE)]), h3c(2, [(0.4, STD)] * 9, [spool(5, RED)])
    rack = cut_for([high_flow, standard], RED)
    assert (rack.printer_id, rack.filaments) == (2, (5,))
    # A hotend for every filament comes first: no spool makes up for a missing TPU285 one.
    with_tpu = h3c(3, REPORT)
    needs, filaments = [PLA_NEEDS, TPU_NEEDS], [pla(RED), SpoolFilament("TPU", "")]
    assert rack_of([standard, with_tpu], needs, filaments=filaments).printer_id == 3


@pytest.mark.parametrize(
    ("colour", "first", "second"),
    [
        ("F72323FF", [spool(1, RED, material="PETG")], [spool(5, RED)]),
        ("F72323FF", [spool(1, WHITE)], [spool(5, RED)]),
        (RED, [spool(1, RED, variant="GFA01")], [spool(5, RED, variant="GFA00")]),
        (RED, [spool(1, RED, block="manual_feed")], [spool(5, RED)]),
        ("55B688FF", [spool(1, "55B687FF")], [spool(5, "55B688FF")]),
    ],
    ids=["none of the material", "a farther colour", "another profile", "one that waits for a hand", "a shade off"],
)
def test_of_two_printers_the_one_whose_spool_suits_best_gives_the_rack(colour, first, second):
    """Cut for the other one's hotends, High Flow, the job waited on both or printed the worse spool."""
    high_flow, standard = h3c(1, [(0.4, HF)] * 9, first), h3c(2, [(0.4, STD)] * 9, second)
    for printers in ([high_flow, standard], [standard, high_flow]):
        rack = rack_of(printers, [PLA_NEEDS], filaments=[pla(colour, "GFA00")])
        assert (rack.printer_id, rack.filaments) == (2, (5,))


@pytest.mark.parametrize(
    "petg",
    [[], [spool(2, BLUE, material="PETG", block="manual_feed")]],
    ids=["no spool of the material", "another colour that waits for a hand"],
)
def test_a_printer_with_every_material_comes_before_one_with_a_filaments_own_colour(petg):
    """The router gives the other one nothing at all: a filament of the plate has no tray there."""
    red_only = h3c(1, [(0.4, HF)] * 9, [spool(1, RED), *petg])
    both = h3c(2, [(0.4, STD)] * 9, [spool(3, WHITE), spool(4, WHITE, material="PETG")])
    needs, filaments = [PLA_NEEDS] * 2, [pla(RED), SpoolFilament("PETG", color_match_key(GREEN))]
    rack = rack_of([red_only, both], needs, filaments=filaments)
    assert (rack.printer_id, rack.filaments) == (2, (3, 4))


def test_the_nearest_colour_of_one_filament_comes_before_the_profile_of_another():
    """Cut for the printer with its own profile of red, the job printed the white parts red."""
    own_profile = h3c(1, [(0.4, HF)] * 9, [spool(1, RED, variant="GFA00"), spool(2, "000000FF", variant="GFA00")])
    near_white = h3c(2, [(0.4, STD)] * 9, [spool(1, RED, variant="GFL99"), spool(2, "F5F5F0FF", variant="GFL99")])
    filaments = [pla(RED, "GFA00"), pla(WHITE, "GFA00")]
    for printers in ([own_profile, near_white], [near_white, own_profile]):
        assert rack_of(printers, [PLA_NEEDS] * 2, filaments=filaments).printer_id == 2


# --- every plate in one slice ------------------------------------------------------------------


def flows_of(rack):
    return [rack.volume_types[hotend - 1] for hotend in rack.filaments]


PETG_WHITE = SpoolFilament("PETG", color_match_key(WHITE))


def test_each_plate_is_cut_for_the_printer_that_prints_it():
    """A plate is a job of its own and can go to another printer than the one whose rack is sent: cut
    for the flow most hotends of that rack are, the PETG plate waited on both."""
    with_pla = h3c(1, MOSTLY_HF, [spool(6, RED)])
    with_petg = h3c(2, [(0.4, STD)] * 9, [spool(2, WHITE, material="PETG")])
    for printers in ([with_pla, with_petg], [with_petg, with_pla]):
        rack = rack_of(printers, [PLA_NEEDS] * 2, filaments=[pla(RED), PETG_WHITE], plates=[{1}, {2}])
        assert flows_of(rack) == ["Standard", "Standard"]
        assert rack.by_spool == {rack.printer_id}


def test_the_rack_sent_has_the_flows_of_every_plates_printer():
    """High Flow for the one plate, Standard for the other: only the second printer's rack has both."""
    with_pla = h3c(1, [(0.4, HF)] * 9, [spool(1, RED)])
    with_petg = h3c(2, IN_TURN, [spool(2, WHITE, material="PETG")])
    for printers in ([with_pla, with_petg], [with_petg, with_pla]):
        rack = rack_of(printers, [PLA_NEEDS] * 2, filaments=[pla(RED), PETG_WHITE], plates=[{1}, {2}])
        assert (rack.printer_id, flows_of(rack), rack.by_spool) == (2, ["High Flow", "Standard"], {2})


def test_a_filament_two_plates_print_keeps_one_flow_and_both_plates_print():
    """Its spools are on both printers; the second plate's other filament is on one of them only."""
    first = h3c(1, IN_TURN, [spool(1, RED), spool(2, RED)])
    second = h3c(2, [(0.4, STD)] * 9, [spool(1, RED), spool(2, WHITE, material="PETG")])
    rack = rack_of([first, second], [PLA_NEEDS] * 2, filaments=[pla(RED), PETG_WHITE], plates=[{1}, {1, 2}])
    assert flows_of(rack) == ["Standard", "Standard"]


def test_the_plate_one_printer_alone_can_print_decides_the_flow_of_a_shared_filament():
    """Black and white print on either printer; decided by the first read, the PETG plate waited on both."""
    either = h3c(1, MOSTLY_HF, [spool(1, BLACK), spool(2, WHITE)])
    with_petg = h3c(2, MOSTLY_HF, [spool(6, BLACK), spool(7, WHITE), spool(8, WHITE, material="PETG")])
    filaments = [pla(BLACK), pla(WHITE), PETG_WHITE]
    for printers in ([either, with_petg], [with_petg, either]):
        for plates in ([{1, 2}, {1, 3}], [{1, 3}, {1, 2}]):
            rack = rack_of(printers, [PLA_NEEDS] * 3, filaments=filaments, plates=plates)
            assert flows_of(rack) == ["Standard"] * 3


def test_the_flows_of_two_shared_filaments_are_chosen_together():
    """Red before black, red took the flow of its own colour and the plate with the PETG waited."""
    first = h3c(
        1, [(0.4, STD)] * 6 + [(0.4, HF)] * 2 + [(0.4, TPU)], [spool(6, BLACK, material="PETG"), spool(7, WHITE)]
    )
    second = h3c(2, [(0.4, STD)] * 9, [spool(3, RED)])
    filaments = [SpoolFilament("PETG", color_match_key(BLACK)), pla(RED), pla(BLACK)]
    for printers in ([first, second], [second, first]):
        for plates in ([{1, 3}, {2, 3}, {2}], [{2}, {2, 3}, {1, 3}]):
            rack = rack_of(printers, [PLA_NEEDS] * 3, filaments=filaments, plates=plates)
            assert flows_of(rack) == ["Standard", "High Flow", "High Flow"]


def test_many_plates_printers_and_shared_filaments_are_planned_in_time():
    colours = [f"{n * 15:02X}{255 - n * 15:02X}80FF" for n in range(16)]
    farm = [
        h3c(n, IN_TURN, [spool(1 + (n + k) % 8, colours[(n * 3 + k) % 16]) for k in range(4)]) for n in range(1, 41)
    ]
    started = time.perf_counter()
    rack = rack_of(
        farm,
        [PLA_NEEDS] * 16,
        filaments=[pla(c) for c in colours],
        plates=[set(range(1, 17))] * 18 + [{n % 16 + 1, 16} for n in range(18)],
    )
    assert rack.filaments is not None and time.perf_counter() - started < 5


def test_a_plate_no_printer_can_print_decides_nothing_for_one_that_prints():
    """The PETG is on one printer, the black on the other: the plate of both waits either way."""
    with_petg = h3c(1, [(0.4, HF)] * 9, [spool(1, WHITE, material="PETG")])
    with_black = h3c(2, MOSTLY_HF, [spool(6, BLACK)])
    filaments = [pla(BLACK), PETG_WHITE]
    for printers in ([with_petg, with_black], [with_black, with_petg]):
        for plates in ([{1}, {1, 2}], [{1, 2}, {1}]):
            assert flows_of(rack_of(printers, [PLA_NEEDS] * 2, filaments=filaments, plates=plates))[0] == "Standard"


def test_a_shared_filament_is_cut_for_the_flow_with_which_the_most_plates_print():
    """The plate of the red alone prints on either printer, the one with the PETG only on the second."""
    first = h3c(1, IN_TURN, [spool(2, RED)])
    second = h3c(2, IN_TURN, [spool(3, "F72323FF"), spool(1, WHITE, material="PETG")])
    filaments = [pla(RED), PETG_WHITE]
    for plates in ([{1}, {1, 2}], [{1, 2}, {1}]):
        rack = rack_of([first, second], [PLA_NEEDS] * 2, filaments=filaments, plates=plates)
        assert flows_of(rack) == ["High Flow", "High Flow"]


def test_a_filament_no_plate_is_known_to_print_is_cut_for_its_spool_on_another_printer():
    with_pla = h3c(1, MOSTLY_HF, [spool(6, RED)])
    with_petg = h3c(2, [(0.4, STD)] * 9, [spool(2, WHITE, material="PETG")])
    rack = rack_of([with_pla, with_petg], [PLA_NEEDS] * 2, filaments=[pla(RED), PETG_WHITE], plates=[{1}, {1}])
    assert (rack.printer_id, flows_of(rack)) == (1, ["Standard", "Standard"])


def test_a_spool_on_a_hotend_that_cannot_print_it_places_nothing():
    rack = cut_for([h3c(1, REPORT, [spool(8, RED), spool(9, RED)])], RED)
    assert rack.filaments == (1,) and rack.by_spool == frozenset()


def test_a_spool_the_printer_feeds_by_itself_comes_before_one_that_waits_for_a_hand():
    trays = [spool(2, RED, block="manual_feed"), spool(4, RED)]
    assert cut_for([h3c(1, IN_TURN, trays)], RED).filaments == (4,)
    assert cut_for([h3c(1, IN_TURN, trays[:1])], RED).filaments == (2,)
    # On two printers as on one.
    waits, feeds = h3c(1, IN_TURN, trays[:1]), h3c(2, IN_TURN, trays[1:])
    assert cut_for([waits, feeds], RED).printer_id == 2


@pytest.mark.parametrize(
    ("hotends", "dock"),
    [(ONE_HF, 2), ([(0.4, STD)] + [(0.4, HF)] * 8, 2), (IN_TURN, 2)],
    ids=["mostly Standard", "mostly High Flow", "as many of each"],
)
def test_a_filament_with_no_spool_there_is_cut_for_what_most_hotends_are(hotends, dock):
    rack = cut_for([h3c(1, hotends)], RED)
    assert rack.filaments == (dock,) and rack.by_spool == frozenset()


def test_a_spool_of_the_material_in_another_colour_says_more_than_the_count():
    """The job goes to a tray of the material, so it is cut for the hotend of one."""
    trays = [spool(1, WHITE), spool(2, WHITE, material="ABS")]
    rack = cut_for([h3c(1, ONE_HF, trays)], RED)
    assert rack.filaments == (1,) and rack.by_spool == frozenset()


#: Docks 1 to 5 High Flow, 6 to 8 Standard, dock 9 TPU285.
MOSTLY_HF = [(0.4, HF)] * 5 + [(0.4, STD)] * 3 + [(0.4, TPU)]


@pytest.mark.parametrize(
    ("colour", "loaded"), [("55B688FF", "55B687FF"), ("FE0000FF", RED)], ids=["a catalogue's rounding", "one step off"]
)
def test_a_spool_no_eye_tells_from_the_filaments_colour_is_its_spool(colour, loaded):
    """As a forced colour match takes it (#3763). Cut for High Flow, the job printed the white spool or waited."""
    trays = [spool(1, WHITE), spool(5, "333333FF"), spool(6, loaded)]
    rack = cut_for([h3c(1, MOSTLY_HF, trays)], colour)
    assert rack.filaments == (6,) and rack.by_spool == {1}


def test_the_very_same_colour_comes_before_one_no_eye_tells_apart():
    trays = [spool(1, "55B687FF"), spool(6, "55B688FF")]
    assert cut_for([h3c(1, MOSTLY_HF, trays)], "55B688FF").filaments == (6,)


def test_a_clear_spool_is_not_a_black_one():
    trays = [spool(1, "000000FF"), spool(6, "00000000")]
    rack = cut_for([h3c(1, MOSTLY_HF, trays)], "00000000")
    assert rack.filaments == (6,) and rack.by_spool == {1}
    assert cut_for([h3c(1, MOSTLY_HF, trays[:1])], "00000000").by_spool == frozenset()


def test_without_its_spool_a_filament_is_cut_for_the_nearest_colour():
    """The router prints it from the nearest colour of its material, on the hotends it was cut for."""
    trays = [spool(1, WHITE), spool(5, "333333FF"), spool(6, RED)]
    rack = cut_for([h3c(1, MOSTLY_HF, trays)], "F72323FF")
    assert rack.filaments == (6,) and rack.by_spool == frozenset()
    # One that waits for a hand is nobody's nearest while the printer feeds another.
    trays[2] = spool(6, RED, block="manual_feed")
    assert cut_for([h3c(1, MOSTLY_HF, trays)], "F72323FF").filaments == (5,)


def test_filaments_near_one_spool_are_cut_for_its_flow_each_on_its_own_hotend():
    """No other hotend holds their material, so a hotend of another flow would leave the job waiting."""
    rack = cut_for([h3c(1, IN_TURN, [spool(3, WHITE)])], RED, GREEN)
    assert rack.filaments == (3, 1)
    # The only hotend of that flow: shared, and purged between.
    assert cut_for([h3c(1, ONE_HF, [spool(1, WHITE)])], RED, GREEN).filaments == (1, 1)


def test_of_two_spools_of_one_colour_the_filaments_own_profile_is_taken():
    """With another profile not allowed, the job cut for the other one waited (``variant_mismatch``)."""
    matte, basic = spool(2, RED, variant="GFA01"), spool(6, RED, variant="GFA00")
    needs = [PLA_NEEDS]
    printer = h3c(1, MOSTLY_HF, [matte, basic])
    assert rack_of([printer], needs, filaments=[pla(RED, "GFA00")]).filaments == (6,)
    assert rack_of([printer], needs, filaments=[pla(RED, "GFA01")]).filaments == (2,)
    # A profile that is only one shade off still comes before another profile's exact colour.
    printer = h3c(1, MOSTLY_HF, [matte, spool(6, "FE0000FF", variant="GFA00")])
    assert rack_of([printer], needs, filaments=[pla(RED, "GFA00")]).filaments == (6,)
    # Another profile is still its spool while its own is not there, or waits for a hand.
    waits = spool(6, RED, variant="GFA00", block="manual_feed")
    for trays in ([matte], [matte, waits]):
        rack = rack_of([h3c(1, MOSTLY_HF, trays)], needs, filaments=[pla(RED, "GFA00")])
        assert rack.filaments == (2,) and rack.by_spool == {1}


def test_filaments_with_no_spools_share_a_hotend_only_when_no_plate_prints_both():
    standard = h3c(1, [(0.4, STD)] * 9)
    assert cut_for([standard], RED, GREEN).filaments == (1, 2)
    assert cut_for([standard], RED, GREEN, plates=[{1}, {2}]).filaments == (1, 1)
    # One more filament than hotends: the slicer purges between two of them.
    assert sorted(cut_for([standard], *[RED] * 10).filaments) == [1, 1, 2, 3, 4, 5, 6, 7, 8, 9]


def test_a_filament_no_plate_prints_still_has_a_hotend_of_the_size():
    """The CLI refuses a map with a hole in it."""
    printer = h3c(1, [None, (0.2, STD), *IN_TURN[2:]], [spool(4, GREEN)])
    rack = cut_for([printer], RED, GREEN, plates=[{2}])
    assert rack.filaments == (6, 4) and rack.by_spool == {2}
    # With no hotend of its flow either.
    needs, filaments = [frozenset({"TPU High Flow"}), PLA_NEEDS], [pla(RED), pla(GREEN)]
    assert rack_of([printer], needs, filaments=filaments, plates=[{2}]).filaments == (3, 4)


def test_a_filament_no_plate_is_known_to_print_keeps_its_spools_hotend():
    """A slice of every plate reads the plates' objects, not which slot the support prints from."""
    printer = h3c(1, IN_TURN, [spool(2, RED), spool(4, WHITE)])
    rack = cut_for([printer], RED, WHITE, plates=[{1}, {1}])
    assert rack.filaments == (2, 4) and rack.by_spool == {1, 2}


def test_a_filament_without_its_hotend_leaves_the_choice_to_the_slicer():
    rack = rack_of([h3c(1, [(0.4, STD)] * 9, [spool(2, RED)])], [PLA_NEEDS, TPU_NEEDS], filaments=[pla(RED), pla(RED)])
    assert rack is not None and rack.filaments is None and rack.by_spool == frozenset()


def test_only_a_direct_rack_on_bambu_studio_is_sent():
    assert rack_of([h3c(1, REPORT)], slicer="orcaslicer") is None
    for values in (H2C_VALUES, H2D_VALUES, X1C_VALUES):
        assert rack_of([h3c(1, REPORT)], profile=profile_extruders(values)) is None
    assert rack_of([h3c(1, REPORT)], profile=None) is None


# --- the plan of one slice -----------------------------------------------------------------


class RackManager:
    """Printers with a direct rack; ``None`` in a rack is a dock without a hotend."""

    def __init__(self):
        self.snapshots = {}

    def add(self, printer_id, hotends, spools=()):
        listed = tuple(
            RackHotend(addr=addr, exists=h is not None, diameter=h and h[0], flow=(h and h[1]) or "")
            for addr, h in enumerate(hotends)
        )
        self.snapshots[printer_id] = SimpleNamespace(
            model="H3C",
            nozzle_diameters={},
            rack=SimpleNamespace(hotends=listed),
            layout=SimpleNamespace(direct_rack=True),
            sources=tuple(spools),
        )

    def peek_status(self, printer_id):
        if printer_id not in self.snapshots:
            return None, None, False
        return SimpleNamespace(connected=True, nozzles=[], nozzle_rack=[]), 0.0, False

    def get_feed_snapshot(self, printer_id):
        return self.snapshots[printer_id]


def tpu():
    return json.dumps(
        {
            "name": "Bambu TPU 75A(2.85mm) @BBL H3C",
            "filament_type": ["TPU"],
            "filament_id": "GFU06",
            "filament_extruder_variant": ["Direct Drive TPU285"],
        }
    )


def rack_service(version=SIDECAR_RACK_VERSION, answered=True):
    return Service(H3C_VALUES, health=(answered, version))


@pytest.fixture
async def farm(printer_factory):
    """Two H3Cs: the first with Standard hotends only, the second with the report's rack."""
    first = await printer_factory(name="h3c-a", model="H3C")
    second = await printer_factory(name="h3c-b", model="H3C")
    manager = RackManager()
    manager.add(first.id, [(0.4, STD)] * 9)
    manager.add(second.id, REPORT)
    return manager, first, second


async def test_a_slice_for_an_h3c_takes_the_rack_with_the_filaments_hotend(db_session, farm):
    manager, first, second = farm
    result = await plan(db_session, rack_service(), manager, filaments=[tpu()])
    assert result.rack.printer_id == second.id and "TPU285" in result.rack.volume_types
    # The extruder's flow comes from the rack: no list beside it.
    assert result.flow is None and result.flow_sources == ()
    assert (await plan(db_session, rack_service(), manager)).rack.printer_id == first.id
    assert any(f"printer {second.id}" in line for line in result.log)


async def test_the_slice_reads_where_its_spools_sit(db_session, printer_factory):
    printer = await printer_factory(name="h3c", model="H3C")
    manager = RackManager()
    manager.add(printer.id, IN_TURN, [spool(1, WHITE), spool(4, RED)])
    result = await plan(
        db_session, rack_service(), manager, filaments=[filament(colour="#FF0000"), filament(colour="#00FF00")]
    )
    # Red on its spool's hotend; green has none and is cut for a hotend of the loaded PLA.
    assert result.rack.filaments == (4, 1) and result.rack.by_spool == {1}
    preview = _plan_preview(result)
    assert [(f.hotend, f.hotend_flow, f.reason) for f in preview.filaments] == [
        (4, "Standard", "spool"),
        (1, "High Flow", None),
    ]


async def test_the_slice_knows_its_filaments_profiles(db_session, printer_factory):
    printer = await printer_factory(name="h3c", model="H3C")
    manager = RackManager()
    manager.add(printer.id, MOSTLY_HF, [spool(2, RED, variant="GFA01"), spool(6, RED, variant="GFA00")])
    result = await plan(db_session, rack_service(), manager, filaments=[filament(family="GFA00")])
    assert result.rack.filaments == (6,) and result.rack.by_spool == {1}


async def test_an_archives_own_printer_gives_the_rack(db_session, farm):
    manager, _first, second = farm
    assert (await plan(db_session, rack_service(), manager, target=second.id)).rack.printer_id == second.id


async def test_a_flow_a_person_named_is_sent_and_no_rack(db_session, farm):
    """The CLI slices for the rack's own hotends whatever flow is named beside it (measured)."""
    manager, _first, _second = farm
    result = await plan(db_session, rack_service(), manager, req=request(flow=["High Flow"]))
    assert result.rack is None and result.flow == ("High Flow",)


async def test_an_older_sidecar_slices_as_before(db_session, farm):
    manager, first, _second = farm
    result = await plan(db_session, rack_service(SidecarVersion(1, 7)), manager)
    assert result.rack is None
    assert result.flow == ("Standard",) and result.flow_sources == (("printer", first.id),)
    assert any("too old for the rack" in line for line in result.log)


async def test_a_sidecar_that_does_not_answer_is_sent_no_rack(db_session, farm):
    manager, _first, _second = farm
    result = await plan(db_session, rack_service(None, answered=False), manager)
    assert result.rack is None and result.flow is None


async def test_a_mixed_rack_alone_asks_the_sidecars_version(db_session, printer_factory):
    """Nothing else is sent for it: the flow of a rack of two classes is not planned."""
    printer = await printer_factory(name="h3c", model="H3C")
    manager = RackManager()
    manager.add(printer.id, REPORT)
    service = rack_service()
    result = await plan(db_session, service, manager)
    assert result.rack is not None and service.health_calls == 1
    old = await plan(db_session, rack_service(SidecarVersion(1, 7)), manager)
    assert old.rack is None and old.flow is None


async def test_a_filament_side_stays_refused_on_a_rack(db_session, farm):
    manager, _first, _second = farm
    with pytest.raises(HTTPException) as raised:
        await plan(db_session, rack_service(), manager, req=request(fmap=[1]))
    assert raised.value.status_code == 422


async def test_the_preview_names_the_printer_whose_rack_is_sent(db_session, farm):
    manager, _first, second = farm
    preview = _plan_preview(await plan(db_session, rack_service(), manager, filaments=[tpu()]))
    (extruder,) = preview.extruders
    assert (extruder.source, extruder.flow) == ("rack", None)
    assert (extruder.printer_id, extruder.printer_name) == (second.id, "h3c-b")


# --- the wire ------------------------------------------------------------------------------


async def test_the_sidecar_is_sent_one_entry_per_hotend():
    seen = {}

    def handler(req):
        seen["body"] = req.content
        return httpx.Response(200, content=b"; gcode", headers={"x-print-time-seconds": "1"})

    service = SlicerApiService("http://sidecar", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    kwargs = {
        "model_bytes": b"solid x",
        "model_filename": "x.stl",
        "printer_profile_json": "{}",
        "process_profile_json": "{}",
        "filament_profile_jsons": [filament()],
    }
    await service.slice_with_profiles(
        **kwargs, hotend_rack=HotendRack(1, ("Standard", "TPU285", "Standard"), ("0.4", "0.4", "0.2"), (2, 1))
    )
    assert b'name="extruderNozzleCount"\r\n\r\n3\r\n' in seen["body"]
    assert b'name="extruderNozzleVolumeType"\r\n\r\nStandard,TPU285,Standard\r\n' in seen["body"]
    assert b'name="extruderNozzleDiameter"\r\n\r\n0.4,0.4,0.2\r\n' in seen["body"]
    assert b'name="filamentNozzleMap"\r\n\r\n2,1\r\n' in seen["body"]
    assert b"nozzleVolumeType" not in seen["body"]
    await service.slice_with_profiles(**kwargs, hotend_rack=HotendRack(1, ("Standard",), ("0.4",)))
    assert b"extruderNozzleCount" in seen["body"] and b"filamentNozzleMap" not in seen["body"]
    await service.slice_with_profiles(**kwargs)
    assert b"extruderNozzle" not in seen["body"]
