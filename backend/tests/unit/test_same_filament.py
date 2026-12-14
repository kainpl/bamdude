"""G03 §H0: one answer to "do two trays hold the same filament" — True, False or unknown.

Spec: vault ``60-specs/g03-ams-usage-spec.md`` §H0 (r4 M7, r5 N-L3, r6 R5-I3). Like with
like: declared with declared (the H8 start snapshot), the slicer's material for a mapped tray
the snapshot is silent about, else the reels the journal froze. The same preset, or a Generic
profile and the same base material; the same colour stops when both colours are known.
"""

from backend.app.utils.usage_attribution import (
    filament_of_reel,
    filament_of_slicer,
    filament_of_snapshot,
    same_filament,
    trays_hold_same_filament,
)


def declared(idx, ftype, color="000000FF", cols=None):
    entry = {"present": True, "type": ftype, "color": color, "idx": idx, "path": 0}
    if cols:
        entry["cols"] = cols
    return entry


def snapshot(**trays):
    return {"version": 1, "start_seen": True, "trays": {k.removeprefix("t"): v for k, v in trays.items()}}


class TestTheRule:
    def test_the_same_preset_and_colour_is_the_same_filament(self):
        a = filament_of_snapshot(declared("GFA00", "PLA", "FF0000FF"))
        b = filament_of_snapshot(declared("GFA00", "PLA", "FF000080"))  # alpha does not matter
        assert same_filament(a, b) is True

    def test_another_colour_is_another_filament(self):
        a = filament_of_snapshot(declared("GFA00", "PLA", "FF0000FF"))
        b = filament_of_snapshot(declared("GFA00", "PLA", "00FF00FF"))
        assert same_filament(a, b) is False

    def test_two_named_presets_are_two_filaments(self):
        a = filament_of_snapshot(declared("GFA00", "PLA"))  # Bambu PLA Basic
        b = filament_of_snapshot(declared("GFA01", "PLA"))  # Bambu PLA Matte
        assert same_filament(a, b) is False

    def test_a_generic_profile_matches_by_its_base_material(self):
        a = filament_of_snapshot(declared("GFL99", "PLA"))  # Generic PLA
        b = filament_of_snapshot(declared("GFA00", "PLA"))
        assert same_filament(a, b) is True

    def test_a_generic_profile_of_another_base_is_another_filament(self):
        a = filament_of_snapshot(declared("GFG99", "PETG"))
        b = filament_of_snapshot(declared("GFA00", "PLA"))
        assert same_filament(a, b) is False

    def test_support_for_pla_is_not_pla(self):
        a = filament_of_snapshot(declared("GFS02", "PLA"))  # Bambu Support For PLA
        b = filament_of_snapshot(declared("GFL99", "PLA"))
        assert same_filament(a, b) is False

    def test_a_multicolour_reel_compares_its_stops(self):
        a = filament_of_snapshot(declared("GFA00", "PLA", cols=["FF0000FF", "0000FFFF"]))
        same = filament_of_snapshot(declared("GFA00", "PLA", cols=["FF0000FF", "0000FFFF"]))
        other = filament_of_snapshot(declared("GFA00", "PLA", cols=["FF0000FF", "00FF00FF"]))
        assert same_filament(a, same) is True
        assert same_filament(a, other) is False

    def test_an_unknown_preset_of_the_same_base_is_unknown(self):
        a = filament_of_snapshot(declared("PFUS1234", "PLA"))  # a user preset the catalogue does not know
        b = filament_of_snapshot(declared("GFA00", "PLA"))
        assert same_filament(a, b) is None

    def test_nothing_known_is_unknown(self):
        assert same_filament(None, filament_of_snapshot(declared("GFA00", "PLA"))) is None
        assert filament_of_snapshot({"present": False, "type": "", "color": "", "idx": ""}) is None


class TestLikeWithLike:
    def test_declared_with_declared(self):
        snap = snapshot(t0=declared("GFA00", "PLA"), t1=declared("GFA00", "PLA"))
        assert trays_hold_same_filament(0, 1, snapshot=snap) is True

    def test_an_empty_mapped_tray_is_its_slots_slicer_material_never_its_colour(self):
        """#3840 (r5 N-L3, r6 R5-I3): the mapped reel ran out and reports nothing; the project's
        colour differs from the backup reel's, but the material matches — the same filament."""
        snap = snapshot(
            t0={"present": False, "type": "", "color": "", "idx": "", "path": 0},
            t1=declared("GFA00", "PLA", "123456FF"),
        )
        slicer = {0: {"slot_id": 1, "type": "PLA", "color": "#FFFFFF", "tray_info_idx": "GFL99"}}
        assert trays_hold_same_filament(0, 1, snapshot=snap, slicer=slicer) is True
        petg = {0: {"slot_id": 1, "type": "PETG", "color": "#123456", "tray_info_idx": "GFG99"}}
        assert trays_hold_same_filament(0, 1, snapshot=snap, slicer=petg) is False

    def test_otherwise_the_reels_the_journal_froze(self):
        reels = {
            0: filament_of_reel(idx="GFA00", material="PLA", rgba="000000FF"),
            1: filament_of_reel(idx="GFA00", material="PLA", rgba="000000FF"),
            2: filament_of_reel(idx=None, material="PETG", rgba="000000FF"),
        }
        assert trays_hold_same_filament(0, 1, snapshot=None, reels=reels) is True
        assert trays_hold_same_filament(0, 2, snapshot=None, reels=reels) is False
        assert trays_hold_same_filament(0, 3, snapshot=None, reels=reels) is None

    def test_a_multicolour_reel_reads_its_extra_colours(self):
        a = filament_of_reel(idx="GFA00", material="PLA", rgba="FF0000FF", extra_colors="FF0000FF,0000FFFF")
        b = filament_of_snapshot(declared("GFA00", "PLA", cols=["FF0000FF", "0000FFFF"]))
        assert same_filament(a, b) is True

    def test_backup_compatibility_projects_both_into_one_canonical_colour(self):
        """r4 M7: with AMS Backup compatibility the printer reports the projected profile — two
        blacks written as one canonical colour are the same filament, as the firmware groups them."""
        snap = snapshot(t0=declared("GFL99", "PLA", "000000FF"), t1=declared("GFL99", "PLA", "000000FF"))
        assert trays_hold_same_filament(0, 1, snapshot=snap) is True

    def test_slicer_material_is_read_only_for_a_silent_tray(self):
        """A tray that declared its filament is compared as declared, never as the slicer says."""
        snap = snapshot(t0=declared("GFG00", "PETG"), t1=declared("GFA00", "PLA"))
        slicer = {0: {"slot_id": 1, "type": "PLA", "tray_info_idx": "GFA00"}}
        assert trays_hold_same_filament(0, 1, snapshot=snap, slicer=slicer) is False
        assert filament_of_slicer(slicer[0]).colors is None
