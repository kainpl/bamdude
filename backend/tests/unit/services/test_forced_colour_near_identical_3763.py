"""A forced colour accepts a colour no eye tells apart (G02 C21, upstream #3763).

The reporter's dual-colour silk spool has the main colour 55B688, which is what
the slot reports, while the 3MF asks for 55B687: the preset's colour, and the
spool's own first extra colour. A forced colour compared digit for digit, so the
job waited with exactly that spool loaded. Every forced check now treats a
perceptual difference below a just-noticeable one (CIEDE2000 1.0) as the same
colour – the routing's strict refusal and its pin, the offline list, the
inventory's stock – and the routing still ranks the very same hex first.
"""

from dataclasses import replace

import pytest

from backend.app.core.filament_scope import ALL_FILAMENTS
from backend.app.services.filament_preview import explain_channels
from backend.app.services.filament_requirements import PrintRequirements, SourceIdentity
from backend.app.services.filament_routing import RoutingPolicy, resolve_filament_routing
from backend.app.services.inventory_stock import StockEntry, identity_matches, stock_in
from backend.app.services.offline_feed import OfflineFeed, OfflineSource, offline_shortfall
from backend.app.services.printer_feed_snapshot import FeedSource, PrinterFeedSnapshot
from backend.app.utils.color_utils import forced_colors_match, perceptual_color_distance

WANTED = "#55B687"
SPOOL = "55B688FF"  # one unit of blue off: a CIEDE2000 delta-E of about 0.26
VISIBLE = "55B68CFF"  # five units off: about 1.3, an eye can tell it apart
EXACT = "55B687FF"


def test_the_two_shades_are_below_and_above_a_noticeable_difference():
    assert perceptual_color_distance(WANTED, SPOOL) < 1.0 < perceptual_color_distance(WANTED, VISIBLE)


class TestTheRule:
    def test_the_reported_shades_are_the_same_colour(self):
        assert forced_colors_match(WANTED, SPOOL)
        assert forced_colors_match("55b687", "#55B688")

    def test_a_shade_an_eye_tells_apart_is_not(self):
        assert not forced_colors_match(WANTED, VISIBLE)

    def test_the_same_hex_still_matches_and_a_missing_colour_does_not(self):
        assert forced_colors_match("#FFFFFF", "ffffffFF")
        assert not forced_colors_match(WANTED, "")
        assert not forced_colors_match(None, SPOOL)
        assert not forced_colors_match(None, None)
        assert not forced_colors_match("not a colour", "not a colour")


def requirements(color=WANTED):
    return PrintRequirements(
        "ok",
        source_identity=SourceIdentity("synthetic", 1, 1),
        resolved_plate_id=1,
        model="P1P",
        used_filaments=(
            {"slot_id": 1, "type": "PLA", "color": color, "nozzle_id": 0, "used_grams": 1, "tray_info_idx": None},
        ),
    )


def snapshot(*sources):
    return PrinterFeedSnapshot(1, "P1P", True, 1, "revision", True, True, True, tuple(sources))


def tray(sid, color, remain=-1):
    return FeedSource(sid, "ams", "PLA", color, nozzles=(0,), remain=remain)


FORCED = RoutingPolicy(force_color_match=True)


class TestTheRouting:
    """``source_fits``: the strict channel's refusal, and the score that ranks the trays it accepts."""

    def test_the_spool_of_the_report_is_mapped(self):
        result = resolve_filament_routing(
            requirements(), FORCED, snapshot(tray(0, SPOOL)), filament_scope=ALL_FILAMENTS
        )
        assert result.status == "compatible"
        assert result.plan.mapping == [0]

    def test_a_visibly_different_shade_is_refused(self):
        result = resolve_filament_routing(
            requirements(), FORCED, snapshot(tray(0, VISIBLE)), filament_scope=ALL_FILAMENTS
        )
        assert result.reason == "color_mismatch"

    @pytest.mark.parametrize("prefer_lowest", [False, True])
    def test_the_very_same_hex_wins_over_a_shade_no_eye_tells_apart(self, prefer_lowest):
        # The near shade is the emptier spool and the lower tray: neither puts it first.
        state = snapshot(tray(0, SPOOL, remain=5), tray(1, EXACT, remain=90))
        result = resolve_filament_routing(
            requirements(), FORCED, state, prefer_lowest=prefer_lowest, filament_scope=ALL_FILAMENTS
        )
        assert result.plan.mapping == [1]
        assert result.plan.color_matches == 1

    def test_a_near_shade_is_no_exact_match_for_the_printer_order(self):
        result = resolve_filament_routing(
            requirements(), FORCED, snapshot(tray(0, SPOOL)), filament_scope=ALL_FILAMENTS
        )
        assert result.plan.color_matches == 0


class TestThePin:
    """``_pin_holds``: a pinned slot under a forced colour still holds the same colour."""

    def pinned(self, color=WANTED):
        return replace(
            FORCED,
            mode="pinned",
            physical_pins={1: {"source_id": 0, "type": "PLA", "color": color, "nozzles": [0]}},
        )

    def test_the_spool_of_the_report_keeps_its_pin(self):
        result = resolve_filament_routing(
            requirements(), self.pinned(), snapshot(tray(0, SPOOL)), filament_scope=ALL_FILAMENTS
        )
        assert result.plan.mapping == [0]

    def test_a_visibly_different_shade_does_not(self):
        result = resolve_filament_routing(
            requirements(), self.pinned(), snapshot(tray(0, VISIBLE)), filament_scope=ALL_FILAMENTS
        )
        assert result.status != "compatible"


class TestTheOfflineList:
    """``offline_shortfall``: an off printer holding the same colour is not ruled out."""

    def feed(self, color):
        return OfflineFeed(sources=(OfflineSource("ams", "PLA", color),), ams_known=True, external_known=True)

    def test_the_spool_of_the_report_is_not_missing(self):
        assert offline_shortfall(requirements(), FORCED, self.feed(SPOOL), filament_scope=ALL_FILAMENTS) == []

    def test_a_visibly_different_shade_is(self):
        missing = offline_shortfall(requirements(), FORCED, self.feed(VISIBLE), filament_scope=ALL_FILAMENTS)
        assert [item["slot"] for item in missing] == [1]


class TestThePreview:
    """The print dialog's «colour matches» says what the routing accepted."""

    def channel(self, color, policy=FORCED):
        req, state = requirements(), snapshot(tray(0, color))
        result = resolve_filament_routing(req, policy, state, filament_scope=ALL_FILAMENTS)
        (channel,) = explain_channels(req, policy, state, result, filament_scope=ALL_FILAMENTS)
        return channel["sources"][0]

    def test_the_spool_of_the_report_is_a_colour_match(self):
        source = self.channel(SPOOL)
        assert source["status"] == "compatible"
        assert source["color_matches"] is True

    def test_a_visibly_different_shade_is_not(self):
        assert self.channel(VISIBLE, RoutingPolicy())["color_matches"] is False


class TestTheStock:
    """``identity_matches`` (G02 N16, #3590): a spool of the same colour is stock of it."""

    def test_the_spool_counts_as_stock_of_the_forced_colour(self):
        assert identity_matches("PLA", WANTED, "", "PLA", "#55B688", "")
        assert not identity_matches("PLA", WANTED, "", "PLA", "#55B68C", "")
        assert not identity_matches("PLA", WANTED, "", "PLA", None, "")

    def test_stock_in_finds_it(self):
        entry = StockEntry(
            type="PLA",
            color="#55B688",
            tray_info_idx="",
            subtype="Silk",
            color_name="Jadeite",
            rgba=SPOOL,
            extra_colors="55b687,85898b",
            effect_type="dual-color",
            spool_count=1,
            remaining_grams=800.0,
        )
        assert stock_in([entry], "PLA", WANTED, "") == (1, 800.0)
