"""Loader over the SHIPPED catalog files — they are part of the app, so
testing against them is testing the artifact users get."""

from backend.app.utils import filament_catalog as cat


def test_get_family_prefers_bambu_and_falls_back_to_orca():
    fam = cat.get_family("GFG99")
    assert fam is not None and fam.alias == "Generic PETG"
    assert cat.get_family("NOPE") is None


def test_setting_id_lookup_accepts_versioned_and_base_forms():
    assert cat.family_for_setting_id("GFSG99_00").filament_id == "GFG99"
    assert cat.family_for_setting_id("GFSG99").filament_id == "GFG99"
    preset = cat.preset_for_setting_id("GFSG99_00")
    assert preset.filament_id == "GFG99"
    assert preset.nozzle_temp_min is not None


def test_preset_by_name_resolves_orca_children_walk():
    # The exact name Orca-cloud children put in `inherits`.
    preset = cat.preset_by_name("Generic PETG @BBL A1M", "orca")
    assert preset is not None and preset.filament_id == "GFG99"


def test_presets_for_family_filters_by_family():
    presets = cat.presets_for_family("GFA00")
    assert presets and all(p.filament_id == "GFA00" for p in presets)


def test_search_families_matches_alias_case_insensitively():
    hits = cat.search_families("generic petg")
    assert any(f.filament_id == "GFG99" for f in hits)


def test_generic_family_for_material():
    assert cat.generic_family_for_material("PETG").filament_id == "GFG99"
    assert cat.generic_family_for_material("PLA").filament_id == "GFL99"
    assert cat.generic_family_for_material("UNOBTAINIUM") is None


class TestSettingIdCollisions:
    """Bambu reused the GFSR99 setting-id space: the bare ``GFSR99`` (and
    ``GFSR99_10``) is the legacy Generic TPU (family GFU99), while the other
    ``GFSR99_NN`` variants are Generic EVA (GFR99). The index once let an EVA
    variant's BASE alias clobber the exact bare TPU key — a tray configured
    as Generic TPU in Bambu Studio (tray_info_idx=GFSR99) then resolved to
    Generic EVA everywhere (measured live 2026-08-25: three TPU spools linked
    to GFR99). An exact setting id must never lose to a stripped alias."""

    def test_bare_gfsr99_is_generic_tpu(self):
        from backend.app.utils import filament_catalog as cat

        preset = cat.preset_for_setting_id("GFSR99")
        assert preset is not None
        assert preset.filament_id == "GFU99"
        assert preset.name == "Generic TPU"

    def test_versioned_eva_variants_still_resolve_to_eva(self):
        from backend.app.utils import filament_catalog as cat

        preset = cat.preset_for_setting_id("GFSR99_01")
        assert preset is not None
        assert preset.filament_id == "GFR99"

    def test_the_tpu_versioned_exception_keeps_its_family(self):
        from backend.app.utils import filament_catalog as cat

        preset = cat.preset_for_setting_id("GFSR99_10")
        assert preset is not None
        assert preset.filament_id == "GFU99"


# Spec slicing-setup r5 §8.3 (D9): a base stands for a family only when every
# catalogue setting id with that base belongs to that family.
def test_ambiguous_bases_have_no_alias():
    assert "GFSR99" not in cat.alias_bases_for_family("GFR99")  # EVA
    assert "GFSR99" not in cat.alias_bases_for_family("GFU99")  # TPU shares the base
    assert "GFSP97" not in cat.alias_bases_for_family("GFP97")  # PP
    assert "GFSP97" not in cat.alias_bases_for_family("GFP95")  # PP-GF shares it


def test_unambiguous_bases_are_aliases():
    assert "GFSA00" in cat.alias_bases_for_family("GFA00")
    assert "GFSA06" in cat.alias_bases_for_family("GFA06")  # no bare GFSA06 in the catalogue
    assert cat.alias_bases_for_family("NO-SUCH-FAMILY") == frozenset()


def test_a_retired_family_resolves_but_is_not_offered():
    """A family the slicer no longer ships (OrcaSlicer 2.5 took BETA ABS out of
    its BBL bundle) still resolves — spools, calibrations and printer slots
    name it — but a search for a new pick does not offer it."""
    fam = cat.get_family("BABB00")
    assert fam is not None and fam.alias == "BETA ABS" and fam.retired
    assert not cat.get_family("GFG99").retired
    assert cat.presets_for_family("BABB00")
    assert all(f.filament_id != "BABB00" for f in cat.search_families("beta abs"))
    assert any(f.filament_id == "BABB00" for f in cat.search_families("beta abs", retired=True))


def test_a_material_whose_only_family_is_retired_still_has_one():
    """Generic SBS left Orca's BBL bundle with no successor; an SBS spool's slot
    still borrows it rather than having no profile at all."""
    assert cat.family_for_material("SBS").filament_id == "GFLSBS99"


def test_a_family_current_in_one_catalog_is_current(monkeypatch):
    """Retired is per file: a family Bambu Studio dropped and OrcaSlicer still
    ships is current — get_family and every search agree."""
    fam = {"alias": "Shared PLA", "vendor": "V", "filament_type": "PLA", "is_support": False}
    retired = cat.CatalogFamily(filament_id="GFSH1", retired=True, **fam)
    current = cat.CatalogFamily(filament_id="GFSH1", **fam)
    files = {
        "bambu": cat._Indexed({"GFSH1": retired}, {}, {}, {}),
        "orca": cat._Indexed({"GFSH1": current}, {}, {}, {}),
    }
    monkeypatch.setattr(cat, "_load", lambda eco: files[eco])
    assert cat.get_family("GFSH1").retired is False
    assert [f.retired for f in cat.search_families("shared")] == [False]
    assert [f.retired for f in cat.search_families("shared", retired=True)] == [False]
