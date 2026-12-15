"""The built-in inventory's stock for AutoQueue's filament override (upstream #3590, G02 N16).

An entry is a spool's slot identity: its family's type (or ITS material without
one), the colour of its rgba, and the family as the variant only where the
active stock holds several specific variants of one type + colour. Unknown is
never «none left»: Spoolman mode, a spool of unknown weight and a filament the
inventory never held all answer «not out of stock».
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from backend.app.i18n.filament_routing import sentence
from backend.app.models.color_catalog import ColorCatalogEntry
from backend.app.models.settings import Settings
from backend.app.models.spool import Spool
from backend.app.services.color_catalog_lookup import ColourNames
from backend.app.services.filament_policy import asked_overrides
from backend.app.services.filament_routing import channel_colour
from backend.app.services.inventory_stock import (
    OutOfStock,
    StockLookup,
    inventory_stock,
    none_left_channel,
    reason_shows,
    spool_identity,
    stock_in,
)

pytestmark = pytest.mark.asyncio

NOW = datetime.now(timezone.utc).replace(tzinfo=None)


def _spool(material="PLA", rgba="FFFFFFFF", family=None, label=1000, used=0.0, archived=False, **kw) -> Spool:
    return Spool(
        material=material,
        rgba=rgba,
        filament_family_id=family,
        label_weight=label,
        weight_used=used,
        archived_at=NOW if archived else None,
        **kw,
    )


class TestSpoolIdentity:
    async def test_a_specific_family_is_the_variant_a_generic_one_is_none(self):
        assert spool_identity("PLA", "GFA00", "FFFFFFFF").tray_info_idx == "GFA00"
        assert spool_identity("PLA", "GFL99", "FFFFFFFF").tray_info_idx == ""

    async def test_a_spool_without_a_family_keeps_its_type(self):
        identity = spool_identity("PETG", None, "ff0000")
        assert (identity.type, identity.color, identity.tray_info_idx) == ("PETG", "#FF0000", "")

    async def test_no_colour_is_no_identity_not_white(self):
        assert spool_identity("PLA", None, None) is None
        assert spool_identity("PLA", None, "not-a-colour") is None


class TestInventoryStock:
    async def test_one_entry_per_type_and_colour_with_its_count_and_grams(self, db_session):
        db_session.add_all([_spool(used=250), _spool(label=750), _spool(material="PETG")])
        await db_session.commit()

        entries = {(e.type, e.color): e for e in await inventory_stock(db_session)}

        white = entries[("PLA", "#FFFFFF")]
        assert (white.spool_count, white.remaining_grams, white.unknown_weight_spools) == (2, 1500.0, 0)
        assert entries[("PETG", "#FFFFFF")].spool_count == 1

    async def test_an_unknown_weight_counts_as_a_spool_and_is_said_to_be_unknown(self, db_session):
        db_session.add_all([_spool(label=0), _spool(used=600)])
        await db_session.commit()

        (entry,) = await inventory_stock(db_session)
        assert (entry.spool_count, entry.remaining_grams, entry.unknown_weight_spools) == (2, 400.0, 1)

    async def test_an_empty_spool_is_not_stock(self, db_session):
        db_session.add(_spool(used=1000))
        await db_session.commit()

        (entry,) = await inventory_stock(db_session)
        assert entry.spool_count == 0

    async def test_the_variant_is_kept_only_where_two_variants_share_a_colour(self, db_session):
        db_session.add_all([_spool(family="GFA00"), _spool(family="GFA01"), _spool(rgba="FF0000FF", family="GFA00")])
        await db_session.commit()

        keys = {(e.color, e.tray_info_idx) for e in await inventory_stock(db_session)}
        assert keys == {("#FFFFFF", "GFA00"), ("#FFFFFF", "GFA01"), ("#FF0000", "")}

    async def test_spoolman_mode_has_no_built_in_stock(self, db_session):
        db_session.add_all([_spool(), Settings(key="spoolman_enabled", value="true")])
        await db_session.commit()

        assert await inventory_stock(db_session) is None
        lookup = StockLookup()
        assert await lookup.none_left(db_session, "PLA", "#FFFFFF", "") is None
        assert lookup.failed is False  # nothing to read is no failure


class TestReasonShows:
    """Review r3 n1: a channel's «none left» phrase is read in a waiting reason as its own words."""

    @pytest.mark.parametrize(
        ("reason", "phrase", "shows"),
        [
            ("Needs PA-CF in Black – none left in inventory", "PA-CF in Black – none left in inventory", True),
            ("PA-CF in Black – none left in inventory", "PA-CF in Black – none left in inventory", True),
            ("Needs PPA-CF in Black – none left in inventory", "PA-CF in Black – none left in inventory", False),
            ("A: x | B: needs PLA – none left in inventory", "PLA – none left in inventory", True),
            (None, "PLA – none left in inventory", False),
            ("PLA – none left in inventory", "", False),
        ],
    )
    async def test_the_phrase_is_its_own_words(self, reason, phrase, shows):
        assert reason_shows(reason, phrase) is shows


class TestNoneLeft:
    async def test_a_filament_that_ran_out_is_none_left_and_one_never_held_is_not(self, db_session):
        db_session.add(_spool(archived=True))
        await db_session.commit()

        lookup = StockLookup()
        assert await lookup.none_left(db_session, "PLA", "#FFFFFF", "") is True
        assert await lookup.none_left(db_session, "PLA", "#00FF00", "") is False

    async def test_a_failed_read_is_no_answer(self, db_session, monkeypatch):
        """Review r2 m2: a read that failed says nothing about the filament, and says that it failed."""
        from backend.app.services import inventory_stock as module

        async def locked(*args, **kwargs):
            raise RuntimeError("database is locked")

        monkeypatch.setattr(module, "inventory_stock", locked)
        lookup = StockLookup()

        assert await lookup.none_left(db_session, "PLA", "#FFFFFF", "") is None
        assert lookup.failed is True

    async def test_a_spool_left_is_not_none_left(self, db_session):
        db_session.add_all([_spool(archived=True), _spool()])
        await db_session.commit()

        assert await StockLookup().none_left(db_session, "PLA", "#FFFFFF", "") is False

    async def test_a_variant_counts_only_its_own_spools(self, db_session):
        db_session.add_all([_spool(family="GFA00"), _spool(family="GFA01", archived=True)])
        await db_session.commit()

        lookup = StockLookup()
        assert await lookup.none_left(db_session, "PLA", "#FFFFFF", "GFA01") is True
        assert await lookup.none_left(db_session, "PLA", "#FFFFFF", "") is False

    async def test_stock_in_without_a_variant_counts_every_variant(self, db_session):
        db_session.add_all([_spool(family="GFA00"), _spool(family="GFA01", label=500)])
        await db_session.commit()

        entries = await inventory_stock(db_session, collapse_idx=False)
        assert stock_in(entries, "PLA", "#FFFFFF", None) == (2, 1500.0)
        assert stock_in(entries, "PETG", "#FFFFFF", None) is None


class TestNoneLeftChannel:
    SLOTS = [
        {"slot_id": 1, "type": "PLA", "color": "#FFFFFF", "strict": True, "tray_info_idx": "GFL99"},
        {"slot_id": 2, "type": "PLA", "color": "#FFFFFF", "strict": False},
        {"slot_id": 3, "type": "PLA", "color": None, "strict": True},
    ]

    async def test_only_a_strict_channel_with_a_colour_is_asked(self, db_session):
        db_session.add(_spool(archived=True))
        await db_session.commit()
        lookup = StockLookup()

        found = await none_left_channel(db_session, lookup, self.SLOTS, 1)
        # A generic preset names no variant, as a spool of a generic family has none.
        assert found == OutOfStock(1, "PLA", "#FFFFFF", "")
        assert await none_left_channel(db_session, lookup, self.SLOTS, 2) is None
        assert await none_left_channel(db_session, lookup, self.SLOTS, 3) is None

    async def test_nothing_is_asked_while_the_setting_is_off(self, db_session):
        assert await none_left_channel(db_session, None, self.SLOTS, 1) is None


class TestTheWaitingReasonNamesTheColour:
    async def test_a_strict_channel_names_its_saved_name_else_its_hex(self):
        assert channel_colour({"strict": True, "color": "#00AE42", "color_name": "Bambu Green"}) == {
            "colour": "Bambu Green"
        }
        assert channel_colour({"strict": True, "color": "00ae42ff", "tray_info_idx": "GFA00"}) == {
            "colour": "#00AE42",
            "colour_hex": "00AE42",
            "colour_variant": "GFA00",
        }
        assert channel_colour({"strict": False, "color": "#00AE42", "color_name": "Bambu Green"}) == {}

    async def test_the_catalogue_names_a_hex_only_when_one_name_fits(self, db_session):
        db_session.add_all(
            [
                ColorCatalogEntry(
                    manufacturer="Bambu Lab", color_name="Bambu Green", hex_color="#00AE42", material="PLA Basic"
                ),
                ColorCatalogEntry(
                    manufacturer="Bambu Lab", color_name="Jade White", hex_color="#FFFFFF", material="PLA Basic"
                ),
                ColorCatalogEntry(
                    manufacturer="Bambu Lab", color_name="Ivory White", hex_color="#FFFFFF", material="PLA Matte"
                ),
            ]
        )
        await db_session.commit()
        names = ColourNames()

        assert await names.named(db_session, {"colour": "#00AE42", "colour_hex": "00AE42", "colour_variant": ""}) == {
            "colour": "Bambu Green"
        }
        # Two names at one hex: the variant picks the line, without one the hex stays.
        assert (
            await names.named(db_session, {"colour": "#FFFFFF", "colour_hex": "FFFFFF", "colour_variant": "GFA01"})
        )["colour"] == "Ivory White"
        assert (await names.named(db_session, {"colour": "#FFFFFF", "colour_hex": "FFFFFF", "colour_variant": ""}))[
            "colour"
        ] == "#FFFFFF"

    async def test_the_sentence_names_colour_none_left_and_printer(self):
        params = {"slot": 2, "wanted": "PLA", "colour": "Jade White", "none_left": True, "printer": "Bench P1S"}
        en = sentence("color_mismatch", params, "en")
        uk = sentence("color_mismatch", params, "uk")
        assert en.startswith("Bench P1S: ")
        assert "PLA in Jade White – none left in inventory" in en
        assert uk.startswith("Bench P1S: ")
        assert "PLA кольору Jade White – немає в інвентарі" in uk


class TestTheColourNameIsNoRequirement:
    async def test_an_edit_that_only_names_the_colour_asks_the_same(self):
        before = [{"slot_id": 1, "type": "PLA", "color": "#00AE42", "force_color_match": True}]
        after = [{**before[0], "color_name": "Bambu Green"}]
        assert asked_overrides(before) == asked_overrides(after)
