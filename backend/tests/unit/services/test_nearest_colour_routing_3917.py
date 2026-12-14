"""C28 (upstream #3917): among the trays without an exact colour match the nearest colour wins.

Exact matches and «lowest remaining first» still decide first (owner, 2026-12-14); the colour
replaces the tray number as the tie-break, and the tray number stays last. A file in Bambu PLA
Palette colours on an AMS with a CMYK kit used to get Magenta -> Black, Yellow -> Red; Bambu
Studio maps all of them right.
"""

from backend.app.core.filament_scope import ALL_FILAMENTS
from backend.app.services.filament_requirements import PrintRequirements, SourceIdentity
from backend.app.services.filament_routing import (
    COLOR_QUALITY_MAX,
    RoutingPolicy,
    color_quality,
    resolve_filament_routing,
)
from backend.app.services.printer_feed_snapshot import FeedSource, PrinterFeedSnapshot


def requirements(*colors):
    return PrintRequirements(
        "ok",
        source_identity=SourceIdentity("synthetic", 1, 1),
        resolved_plate_id=1,
        model="P1P",
        used_filaments=tuple(
            {"slot_id": i + 1, "type": "PLA", "color": color, "nozzle_id": 0, "used_grams": 1, "tray_info_idx": None}
            for i, color in enumerate(colors)
        ),
    )


def tray(sid, color, remain=-1):
    return FeedSource(sid, "ams", "PLA", color, nozzles=(0,), remain=remain)


def snapshot(*sources, **kwargs):
    return PrinterFeedSnapshot(1, "P1P", True, 1, "revision", True, True, True, tuple(sources), **kwargs)


def mapping(req, state, **kwargs):
    result = resolve_filament_routing(req, RoutingPolicy(), state, filament_scope=ALL_FILAMENTS, **kwargs)
    assert result.status == "compatible", result
    return result.plan.mapping


CMYK = (
    tray(0, "000000FF"),  # Black
    tray(1, "FFFFFFFF"),  # White
    tray(2, "0086D6FF"),  # Cyan
    tray(3, "C12E1FFF"),  # Red
    tray(4, "EC008CFF"),  # Magenta
    tray(5, "F4EE2AFF"),  # Yellow
)


def test_bambu_palette_colours_get_their_nearest_trays():
    assert mapping(requirements("#E24585", "#FCE300", "#000000"), snapshot(*CMYK)) == [4, 5, 0]


def test_a_near_slot_never_takes_the_tray_a_later_slot_matches_exactly():
    # Black is the grey slot's nearest tray, but the black slot has it exactly.
    result = mapping(requirements("#333333", "#000000"), snapshot(*CMYK))
    assert result[1] == 0
    assert result[0] != 0


def test_the_nearest_colour_breaks_the_tie_ahead_of_the_tray_number():
    assert mapping(requirements("#FF0000"), snapshot(tray(0, "0000FFFF"), tray(1, "FE0101FF"))) == [1]


def test_lowest_remaining_ranks_above_the_colour():
    state = snapshot(tray(0, "FE0101FF", remain=80), tray(1, "0000FFFF", remain=20), backup_enabled=True)
    assert mapping(requirements("#FF0000"), state, prefer_lowest=True) == [1]


def test_with_equal_remaining_the_colour_decides():
    state = snapshot(tray(0, "0000FFFF", remain=50), tray(1, "FE0101FF", remain=50), backup_enabled=True)
    assert mapping(requirements("#FF0000"), state, prefer_lowest=True) == [1]


def test_equal_preference_keys_share_a_rank():
    """``ranked_feed`` keys without the slot position: equal remaining is a tie the colour breaks."""
    state = snapshot(tray(0, "0000FFFF"), tray(1, "FE0101FF"), backup_enabled=True)
    req = requirements("#FF0000")
    assert mapping(req, state, prefer_lowest=True, source_priority={0: (0, 120.0), 1: (0, 120.0)}) == [1]
    assert mapping(req, state, prefer_lowest=True, source_priority={0: (0, 100.0), 1: (0, 120.0)}) == [0]


def test_an_exact_match_still_outranks_a_lower_remaining():
    state = snapshot(tray(0, "FF0000FF", remain=90), tray(1, "FE0101FF", remain=5), backup_enabled=True)
    assert mapping(requirements("#FF0000"), state, prefer_lowest=True) == [0]


def test_an_unknown_colour_falls_back_to_the_tray_number():
    assert mapping(requirements(""), snapshot(tray(0, "0000FFFF"), tray(1, "FE0101FF"))) == [0]


def test_color_quality_bounds():
    assert color_quality("FF0000", "FF0000") == COLOR_QUALITY_MAX
    assert color_quality(None, "FF0000") == 0
    assert color_quality("FF0000", "not-a-colour") == 0
    # Black against white is ΔE 100, the cap: as far as an unknown colour.
    assert color_quality("000000", "FFFFFF") == 0
    # The frontend's `colorQuality` reaches the same whole number (nearestColourMatch.test.ts).
    assert color_quality("1E4821", "007040") == 8658
