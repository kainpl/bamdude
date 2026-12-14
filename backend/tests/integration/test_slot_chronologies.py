"""A multi-filament print's tray chronology read per slot (G03 §H2–§H4; upstream #3650, #3840, #3860).

``tray_now`` moves on every colour change, so the print's chronology cannot be split as a
single-filament one is. A backup still shows: the one kind of entry that loads a tray outside the
mapping. ``slot_plan`` gives each fed slot its own list — an unmapped tray continues the slot of the
entry before it on the same feed path, of the same filament — refuses what it cannot prove (each
refusal with its reach), judges the journal's backups (H3) against one owner table (H2a) and the
chronology (H2b), and both writers charge by it. A refused slot keeps today's attribution.

Spec: vault ``60-specs/g03-ams-usage-spec.md`` §H2, §H2a, §H2b, §H3, §H4.
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import backend.app.models.printer_location  # noqa: F401 — resolves Printer's relationship
from backend.app.models.archive import PrintArchive
from backend.app.models.print_usage_event import (
    EVENT_OBSERVATION_GAP,
    EVENT_RUNOUT,
    EVENT_START,
    EVENT_TRAY_CHANGE,
    KIND_AUTOSWITCH,
)
from backend.app.models.spool import Spool
from backend.app.models.spool_assignment import SpoolAssignment
from backend.app.services.usage_tracker import journal_boundaries_for_tray
from backend.app.utils.usage_attribution import (
    UNKNOWN_FEED,
    JournalSearch,
    normalize_tray_changes,
    slot_plan,
    without_passing_external,
)

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("spoolman_charge_admitted")]

A, B, C, D = 0, 1, 2, 3  # slot 1 maps A (black), slot 2 maps C (white); B and D are their backups
EXT = 254
BLACK, WHITE = "000000FF", "FFFFFFFF"


def _tray(present=True, ftype="PLA", idx="GFA00", color=BLACK, path=0):
    return {"present": present, "type": ftype, "color": color, "idx": idx, "path": path}


def _snap(seen=True, **trays):
    base = {
        A: _tray(),
        B: _tray(),
        C: _tray(color=WHITE),
        D: _tray(color=WHITE),
        EXT: _tray(None, "", "", ""),
    }
    base.update({int(k.removeprefix("t")): v for k, v in trays.items()})
    return {"version": 1, "start_seen": seen, "trays": {str(k): v for k, v in base.items()}}


def _fed(*slots):
    colours = {1: "#000000", 2: "#FFFFFF", 3: "#FF0000"}
    return [
        {
            "slot_id": s,
            "used_g": 10.0,
            "type": "PLA",
            "tray_info_idx": "GFA00",
            "color": colours[s],
            "slicer_used": True,
        }
        for s in slots
    ]


def _ev(id_, event, tray=None, layer=0, kind=None, spool=None, spoolman=None):
    return SimpleNamespace(
        id=id_,
        event=event,
        global_tray_id=tray,
        layer_num=layer,
        kind=kind,
        spool_id=spool,
        spoolman_spool_id=spoolman,
    )


def _plan(raw, *, snapshot=None, mapping=(A, C), fed=(1, 2), journal=(), start_mapping=True, live_raw=None):
    return slot_plan(
        list(raw),
        fed=_fed(*fed),
        slot_to_tray=list(mapping),
        start_mapping=start_mapping,
        snapshot=_snap() if snapshot is None else snapshot,
        journal_events=list(journal),
        live_raw=live_raw,
    )


# A black, C white; A runs out at layer 10 while slot 1 prints, its backup B takes over.
BACKUP_AT_10 = [(A, 0), (C, 0), (A, 1), (C, 1), (A, 10), (B, 10), (C, 10), (B, 11), (C, 11)]


class TestSlotChronologies:
    def test_a_backup_continues_the_slot_before_it(self):
        plan = _plan(BACKUP_AT_10)

        assert plan.changes == {1: [(A, 0), (B, 10)]}
        assert plan.refused == {}
        assert plan.owners[B] == {1} and plan.owners[C] == {2}

    def test_several_changes_in_one_layer_keep_the_backup(self):
        """F1: the print's own normalization keeps a layer's last entry and loses the backup."""
        assert B not in [tray for tray, _layer in normalize_tray_changes(BACKUP_AT_10)]
        assert _plan(BACKUP_AT_10).changes[1] == [(A, 0), (B, 10)]

    def test_a_chain_a_to_b_to_c(self):
        raw = [*BACKUP_AT_10, (B, 20), (D, 20), (C, 21), (D, 22)]
        snap = _snap(t3=_tray())  # D black too: slot 1's next backup
        assert _plan(raw, snapshot=snap).changes == {1: [(A, 0), (B, 10), (D, 20)]}

    def test_refilled_and_back(self):
        """F4: A → B, A refilled, then B → A again: one return is a refill, not alternation."""
        raw = [*BACKUP_AT_10, (A, 30), (C, 31), (A, 32)]
        assert _plan(raw).changes == {1: [(A, 0), (B, 10), (A, 30)]}

    def test_alternating_between_two_trays_refuses_that_slot(self):
        raw = [*BACKUP_AT_10, (A, 30), (C, 31), (B, 40), (C, 41)]
        plan = _plan(raw)
        assert set(plan.refused) == {1}
        assert 1 not in plan.changes

    def test_another_filament_refuses_the_path(self):
        plan = _plan(BACKUP_AT_10, snapshot=_snap(t1=_tray(ftype="PETG", idx="GFG00")))
        assert set(plan.refused) == {1, 2} and plan.changes == {}

    def test_an_unknown_filament_with_several_slots_on_the_path_refuses_it(self):
        """N16: B reports no filament and the path feeds two slots."""
        plan = _plan(BACKUP_AT_10, snapshot=_snap(t1=_tray(ftype="", idx="", color="")))
        assert set(plan.refused) == {1, 2}

    def test_a_refused_slot_still_counts_on_its_path(self):
        """r1 H-8 / N16: slots 1 and 2 share A (refused), slot 3 is alone among the accepted — but the
        path still feeds three slots, so B of unknown filament after slot 3's C is no proven backup."""
        plan = slot_plan(
            [(A, 0), (C, 0), (C, 5), (B, 10)],
            fed=_fed(1, 2, 3),
            slot_to_tray=[A, A, C],
            start_mapping=True,
            snapshot=_snap(t1=_tray(ftype="", idx="", color="")),
            journal_events=[],
        )
        assert "several slots" in plan.refused[3]

    def test_an_unknown_filament_alone_on_its_path_is_accepted(self):
        snap = _snap(t1=_tray(ftype="", idx="", color=""), t2=_tray(color=WHITE, path=1), t3=_tray(color=WHITE, path=1))
        assert _plan(BACKUP_AT_10, snapshot=snap).changes == {1: [(A, 0), (B, 10)]}

    def test_two_nozzles_keep_their_own_backups(self):
        """F2 / N11: each nozzle's entries continue only that nozzle's slots."""
        snap = _snap(t2=_tray(color=WHITE, path=1), t3=_tray(color=WHITE, path=1))
        raw = [(A, 0), (C, 0), (A, 5), (C, 5), (D, 6), (A, 7), (B, 8), (D, 9)]
        assert _plan(raw, snapshot=snap).changes == {1: [(A, 0), (B, 8)], 2: [(C, 0), (D, 6)]}

    def test_a_tray_two_slots_share_refuses_both(self):
        plan = _plan([(A, 0), (A, 5), (B, 10)], mapping=(A, A))
        assert set(plan.refused) == {1, 2}

    def test_a_slot_with_an_external_mapping_owns_the_external_entries(self):
        plan = _plan([(A, 0), (EXT, 1), (A, 2), (EXT, 3)], mapping=(A, -1))
        assert set(plan.refused) == {2} and plan.changes == {}

    def test_an_unknown_feed_refuses_the_print(self):
        assert set(_plan([(A, 0), (C, 1), (UNKNOWN_FEED, 5), (C, 6)]).refused) == {1, 2}

    def test_a_tray_the_snapshot_does_not_know_refuses_the_print(self):
        assert set(_plan([(A, 0), (C, 1), (7, 5)]).refused) == {1, 2}

    def test_without_the_start_mapping_or_a_snapshot_every_slot_is_refused(self):
        assert set(_plan(BACKUP_AT_10, start_mapping=False).refused) == {1, 2}
        assert set(_plan(BACKUP_AT_10, snapshot={}).refused) == {1, 2}

    def test_a_tray_first_seen_after_a_gap_refuses_the_path(self):
        gap = [_ev(1, EVENT_OBSERVATION_GAP, layer=8)]
        plan = _plan([(A, 0), (C, 0), (A, 9), (B, 9), (C, 10)], journal=gap)
        assert set(plan.refused) == {1, 2}

    def test_a_slot_whose_tray_changed_across_a_gap_is_refused(self):
        gap = [_ev(1, EVENT_OBSERVATION_GAP, layer=8)]
        raw = [(A, 0), (C, 0), (A, 3), (B, 3), (C, 4), (B, 5), (C, 6), (A, 9), (C, 10)]
        plan = _plan(raw, journal=gap)
        assert set(plan.refused) == {1}

    @pytest.mark.parametrize("after_second, refused", [(A, {1}), (B, set())], ids=["changed", "same"])
    def test_every_gap_is_asked_not_only_the_first(self, after_second, refused):
        """r1 H-10: B on both sides of the first gap, then A or B after the second."""
        gaps = [_ev(1, EVENT_OBSERVATION_GAP, layer=8), _ev(2, EVENT_OBSERVATION_GAP, layer=20)]
        raw = [(A, 0), (C, 0), (A, 3), (B, 3), (C, 4), (B, 9), (C, 10), (after_second, 21), (C, 22)]
        assert set(_plan(raw, journal=gaps).refused) == refused


class TestTheStart:
    def test_a_leftover_on_the_start_layer_fed_nothing(self):
        plan = _plan([(D, 0), (A, 0), (C, 0), (A, 1)])
        assert plan.refused == {} and plan.changes == {}

    def test_a_leftover_that_outlived_the_start_layer_refuses_the_path(self):
        assert set(_plan([(D, 0), (A, 3), (C, 3)]).refused) == {1, 2}

    def test_the_predecessor_on_a_seen_start_takes_the_slot_from_layer_0(self):
        """#3840 / N7: A empty, its backup B first reported at layer 3 — the slot is B's whole."""
        plan = _plan([(B, 3), (C, 3), (B, 4), (C, 4)])
        assert plan.sole == {1: B} and plan.changes == {}
        assert plan.owners[A] == {1}  # r4 L2: the mapped tray stays its slot's

    def test_the_predecessor_at_layer_0_needs_the_mapped_tray_empty(self):
        empty = _snap(t0=_tray(present=False, ftype="", idx="", color=""))
        assert _plan([(B, 0), (C, 0), (B, 1), (C, 1)], snapshot=empty).sole == {1: B}
        # F6: a remnant of the last print, the load of A missed — A held a reel at the start.
        plan = _plan([(B, 0), (C, 0), (C, 1)])
        assert plan.sole == {} and plan.refused == {} and plan.changes == {}

    def test_an_adopted_print_keeps_the_mapped_tray(self):
        """r4 H1: an adoption makes up a start of its own — no predecessor, the slot on A."""
        plan = _plan([(B, 3), (C, 3), (B, 4), (C, 4)], snapshot=_snap(seen=False))
        assert plan.sole == {} and 1 not in plan.changes

    def test_a_seed_after_a_restart_keeps_the_mapped_tray(self):
        gap = [_ev(1, EVENT_OBSERVATION_GAP, layer=2)]
        plan = _plan([(B, 3), (C, 3), (B, 4), (C, 4)], journal=gap)
        assert plan.sole == {} and 1 not in plan.changes


class TestPassingExternal:
    def _drop(self, raw, *, snapshot=None, fed_trays=(A,), journal=(), live_raw=None):
        return without_passing_external(
            list(raw),
            fed_trays=list(fed_trays),
            snapshot=_snap() if snapshot is None else snapshot,
            live_raw=live_raw,
            journal_events=list(journal),
        )

    def test_the_tube_tail_of_a_run_out_tray_is_that_trays(self):
        assert self._drop([(A, 0), (EXT, 10), (B, 12)]) == [(A, 0), (B, 12)]

    def test_a_holder_with_a_configured_type_is_a_feed(self):
        snap = _snap(t254=_tray(None, "PLA", "GFA00", BLACK))
        assert self._drop([(A, 0), (EXT, 10), (B, 12)], snapshot=snap) == [(A, 0), (EXT, 10), (B, 12)]

    def test_a_holder_no_source_knows_is_a_feed(self):
        """N12: an adopted start's snapshot gives the path, not the holder's state."""
        adopted = _snap(seen=False)
        assert self._drop([(A, 0), (EXT, 10), (B, 12)], snapshot=adopted) == [(A, 0), (EXT, 10), (B, 12)]
        # ... the live state reporting it empty is a source.
        live = {"vt_tray": [{"id": EXT, "tray_type": ""}]}
        assert self._drop([(A, 0), (EXT, 10), (B, 12)], snapshot=adopted, live_raw=live) == [(A, 0), (B, 12)]

    def test_another_filament_after_it_keeps_it(self):
        snap = _snap(t1=_tray(ftype="PETG", idx="GFG00"))
        assert self._drop([(A, 0), (EXT, 10), (B, 12)], snapshot=snap) == [(A, 0), (EXT, 10), (B, 12)]

    def test_a_reel_the_journal_names_keeps_it(self):
        journal = [_ev(5, EVENT_TRAY_CHANGE, EXT, 10, spool=40)]
        assert self._drop([(A, 0), (EXT, 10), (B, 12)], journal=journal) == [(A, 0), (EXT, 10), (B, 12)]

    @pytest.mark.parametrize("fed_trays", [(A, EXT), (A, -1)])
    def test_a_mapped_external_keeps_it(self, fed_trays):
        assert self._drop([(A, 0), (EXT, 10), (B, 12)], fed_trays=fed_trays) == [(A, 0), (EXT, 10), (B, 12)]

    def test_a_nozzle_switch_inside_the_tail(self):
        """F2: X2D — the external's next entry on its own path decides, not the other nozzle's."""
        snap = _snap(t2=_tray(color=WHITE, path=1))
        assert self._drop([(A, 0), (EXT, 10), (C, 11), (B, 12)], snapshot=snap) == [(A, 0), (C, 11), (B, 12)]


def _runout(id_, tray, layer, spool=None):
    return _ev(id_, EVENT_RUNOUT, tray, layer, kind=KIND_AUTOSWITCH, spool=spool)


class TestTheJournalSearch:
    search = JournalSearch(mapped={1: A, 2: C}, snapshot=None)

    def test_another_slots_tray_is_never_the_backup(self):
        events = [
            _ev(1, EVENT_START, A, 0, spool=11),
            _ev(2, EVENT_TRAY_CHANGE, C, 0, spool=21),
            _ev(3, EVENT_TRAY_CHANGE, A, 5, spool=11),
            _runout(4, A, 10, spool=11),
            _ev(5, EVENT_TRAY_CHANGE, C, 10, spool=21),
            _ev(6, EVENT_TRAY_CHANGE, B, 11, spool=12),
        ]
        assert journal_boundaries_for_tray(events, A) == [(0, 11, None), (10, 21, None)]  # the old rule
        assert journal_boundaries_for_tray(events, A, self.search) == [(0, 11, None), (10, 12, None)]

    @pytest.mark.parametrize("runout_layer", [11, 13])
    def test_a_late_runout_finds_its_backup_behind_it(self, runout_layer):
        """N1, r5 N-I3: the backup's load row precedes the runout row, a layer or more."""
        events = [
            _ev(1, EVENT_START, A, 0, spool=11),
            _ev(2, EVENT_TRAY_CHANGE, C, 0, spool=21),
            _ev(3, EVENT_TRAY_CHANGE, A, 5, spool=11),
            _ev(4, EVENT_TRAY_CHANGE, B, 10, spool=12),
            _ev(5, EVENT_TRAY_CHANGE, C, 10, spool=21),
            _runout(6, A, runout_layer, spool=11),
        ]
        assert journal_boundaries_for_tray(events, A, self.search) == [(0, 11, None), (runout_layer, 12, None)]

    def test_without_an_earlier_load_of_its_tray_only_forward(self):
        events = [
            _ev(1, EVENT_START, C, 0, spool=21),
            _ev(2, EVENT_TRAY_CHANGE, D, 1, spool=22),
            _ev(3, EVENT_TRAY_CHANGE, C, 2, spool=21),
            _runout(4, A, 5, spool=11),
            _ev(5, EVENT_TRAY_CHANGE, B, 6, spool=12),
        ]
        assert journal_boundaries_for_tray(events, A, self.search)[-1] == (5, 12, None)

    def test_a_gap_before_the_runout_bounds_the_search_behind_it(self):
        """r6 R5-L2."""
        events = [
            _ev(1, EVENT_START, A, 0, spool=11),
            _ev(2, EVENT_TRAY_CHANGE, C, 0, spool=21),
            _ev(3, EVENT_TRAY_CHANGE, A, 2, spool=11),
            _ev(4, EVENT_TRAY_CHANGE, D, 4, spool=22),
            _ev(5, EVENT_OBSERVATION_GAP, None, 6),
            _ev(6, EVENT_TRAY_CHANGE, B, 8, spool=12),
            _runout(7, A, 9, spool=11),
        ]
        assert journal_boundaries_for_tray(events, A, self.search)[-1] == (9, 12, None)

    def test_the_rescue_never_takes_another_slots_tray(self):
        events = [_ev(1, EVENT_START, C, 0, spool=21), _runout(2, A, 0)]
        assert journal_boundaries_for_tray(events, A) == [(0, 21, None)]  # the old rule
        assert all(spool != 21 for _l, spool, _s in journal_boundaries_for_tray(events, A, self.search))


def _journal_shared(d_spool=31):
    """X → A and Y → C; A runs out at 10 and D feeds X; C runs out at 20 and D feeds Y."""
    return [
        _ev(1, EVENT_START, A, 0, spool=11),
        _ev(2, EVENT_TRAY_CHANGE, C, 0, spool=21),
        _ev(3, EVENT_TRAY_CHANGE, A, 5, spool=11),
        _runout(4, A, 10, spool=11),
        _ev(5, EVENT_TRAY_CHANGE, D, 10, spool=d_spool),
        _ev(6, EVENT_TRAY_CHANGE, C, 15, spool=21),
        _runout(7, C, 20, spool=21),
        _ev(8, EVENT_TRAY_CHANGE, D, 20, spool=d_spool),
    ]


SHARED_RAW = [(A, 0), (C, 0), (A, 5), (D, 10), (C, 15), (D, 20)]


class TestPeakAndJudge:
    def test_a_shared_backup_of_the_same_filament_feeds_both_slots(self):
        """r5 N-L2: D gets X's grams from the first runout and Y's from the second."""
        same = _snap(t2=_tray(), t3=_tray())  # A, B, C, D all black PLA
        plan = _plan(SHARED_RAW, snapshot=same, journal=_journal_shared())

        assert plan.changes == {1: [(A, 0), (D, 10)], 2: [(C, 0), (D, 20)]}
        assert plan.owners[D] == {1, 2}

    def test_a_shared_backup_of_another_filament_is_a_dispute(self):
        plan = _plan(SHARED_RAW, journal=_journal_shared())  # C white, A black

        assert 1 in plan.refused or 2 in plan.refused
        assert set(plan.search.peaks.values()) == {None}

    def test_three_claimants_one_of_another_filament(self):
        """r7 R6-L3: X and Y black, Z white, all pick D — None to all three."""
        snap = _snap(t2=_tray(), t3=_tray(), t5=_tray(color=WHITE), t4=_tray())
        journal = [
            _ev(1, EVENT_START, A, 0, spool=11),
            _runout(2, A, 5),
            _runout(3, C, 6),
            _runout(4, 5, 7),
            _ev(5, EVENT_TRAY_CHANGE, D, 7, spool=31),
        ]
        fed = _fed(1, 2, 3)
        fed[2]["color"] = "#FFFFFF"
        plan = slot_plan(
            [(A, 0), (C, 0), (5, 0)],
            fed=fed,
            slot_to_tray=[A, C, 5],
            start_mapping=True,
            snapshot=snap,
            journal_events=journal,
        )
        assert set(plan.search.peaks.values()) == {None}

    def test_two_refused_slots_picking_one_tray_of_another_filament(self):
        """r4 L3 / r5 N-I1: a dispute — None to both, the first claim withdrawn too."""
        plan = _plan(SHARED_RAW, snapshot={}, journal=_journal_shared())  # no snapshot: H2 refuses both
        assert set(plan.refused) == {1, 2}
        assert plan.search.peaks == {4: None, 7: None}

    def test_a_late_runout_naming_another_slots_backup_is_a_dispute(self):
        """N1 / r4 M2: C ran out, its backup's load never journaled; behind the late runout row the
        search finds B, which the chronology gives slot 1 — slot 1 refused, slot 2 none."""
        raw = [(A, 0), (C, 0), (A, 10), (B, 10), (C, 11), (B, 16)]
        journal = [
            _ev(1, EVENT_START, A, 0, spool=11),
            _ev(2, EVENT_TRAY_CHANGE, C, 0, spool=21),
            _ev(3, EVENT_TRAY_CHANGE, A, 10, spool=11),
            _ev(4, EVENT_TRAY_CHANGE, B, 10, spool=12),
            _ev(5, EVENT_TRAY_CHANGE, C, 11, spool=21),
            _ev(6, EVENT_TRAY_CHANGE, B, 16, spool=12),
            _runout(7, C, 16, spool=21),
        ]
        plan = _plan(raw, journal=journal)
        assert 1 in plan.refused
        assert plan.search.peaks[7] is None

    def test_a_free_peak_enters_the_table_and_the_search_stops(self):
        """A peak nobody holds is named; a later colour change of a third slot is no backup."""
        journal = [
            _ev(1, EVENT_START, A, 0, spool=11),
            _ev(2, EVENT_TRAY_CHANGE, C, 0, spool=21),
            _ev(3, EVENT_TRAY_CHANGE, A, 5, spool=11),
            _runout(4, A, 10, spool=11),
            _ev(5, EVENT_TRAY_CHANGE, B, 10, spool=12),
        ]
        journal.append(_ev(6, EVENT_TRAY_CHANGE, D, 11, spool=22))  # a third slot's colour change
        plan = _plan([(A, 0), (C, 0), (A, 5)], snapshot={}, journal=journal)
        assert plan.search.peaks[4].global_tray_id == B
        assert plan.owners == {B: {1}}  # H2 refused both: the table holds only what the peak named

    def test_the_journal_agreeing_with_the_chronology(self):
        journal = [
            _ev(1, EVENT_START, A, 0, spool=11),
            _ev(2, EVENT_TRAY_CHANGE, C, 0, spool=21),
            _ev(3, EVENT_TRAY_CHANGE, A, 10, spool=11),
            _runout(4, A, 10, spool=11),
            _ev(5, EVENT_TRAY_CHANGE, B, 10, spool=12),
        ]
        plan = _plan(BACKUP_AT_10, journal=journal)
        assert plan.changes == {1: [(A, 0), (B, 10)]} and plan.refused == {}
        assert plan.search.peaks[4].global_tray_id == B

    def test_the_journal_naming_another_free_tray_refuses_the_slot(self):
        """H2b: the chronology says B, the journal D (white, free) — the slot keeps its journal."""
        journal = [
            _ev(1, EVENT_START, A, 0, spool=11),
            _ev(2, EVENT_TRAY_CHANGE, A, 10, spool=11),
            _runout(3, A, 10, spool=11),
            _ev(4, EVENT_TRAY_CHANGE, D, 10, spool=22),
        ]
        snap = _snap(t2=_tray(color=WHITE, path=1))  # C on the other nozzle: D is A's path's
        plan = _plan(BACKUP_AT_10, snapshot=snap, journal=journal)
        assert 1 in plan.refused and plan.owners[D] == {1}

    def test_the_purge_is_once_to_the_lowest_slot_of_a_shared_tray(self):
        """#3230: two slots on A, autoswitch to D of the same filament — the purge once, slot 1."""
        snap = _snap(t3=_tray())
        journal = [_ev(1, EVENT_START, A, 0, spool=11), _runout(2, A, 10, spool=11), _ev(3, EVENT_TRAY_CHANGE, D, 10)]
        plan = _plan([(A, 0), (D, 10)], snapshot=snap, mapping=(A, A), journal=journal)

        assert set(plan.refused) == {1, 2}
        assert plan.search.peaks[2].global_tray_id == D  # agreed: the same filament
        assert plan.purge_runouts(1) == {2} and plan.purge_runouts(2) == frozenset()

    def test_two_slots_on_one_tray_are_one_party_to_its_runout(self):
        """r1 H-5 / #3230 with no snapshot: the slots sharing A share A's runout and its backup —
        nothing proves the filaments, and nothing has to: there is one tray, so no dispute."""
        journal = [_ev(1, EVENT_START, A, 0, spool=11), _runout(2, A, 10, spool=11), _ev(3, EVENT_TRAY_CHANGE, D, 10)]
        plan = _plan([(A, 0), (D, 10)], snapshot={}, mapping=(A, A), journal=journal)

        assert plan.search.peaks[2].global_tray_id == D
        assert plan.owners[D] == {1, 2}
        assert plan.purge_runouts(1) == {2} and plan.purge_runouts(2) == frozenset()


class TestTheFrozenReels:
    """§H0's third tier (r1 H-6): where the start snapshot is silent about a tray, the reels the
    journal froze for both trays decide whether they hold the same filament."""

    SILENT_B = _snap(t1=_tray(ftype="", idx="", color=""))

    def _reel(self, material="PLA", idx="GFA00", rgba=BLACK):
        from backend.app.utils.usage_attribution import filament_of_reel

        return filament_of_reel(idx=idx, material=material, rgba=rgba)

    def _plan(self, reels):
        return slot_plan(
            list(BACKUP_AT_10),
            fed=_fed(1, 2),
            slot_to_tray=[A, C],
            start_mapping=True,
            snapshot=self.SILENT_B,
            journal_events=[],
            reels=reels,
        )

    def test_unknown_without_them_refuses_a_path_of_several_slots(self):
        assert 1 in self._plan({}).refused

    def test_the_same_reels_prove_the_backup(self):
        plan = self._plan({A: self._reel(), B: self._reel()})
        assert plan.changes == {1: [(A, 0), (B, 10)]} and plan.refused == {}

    def test_another_material_refuses_it(self):
        plan = self._plan({A: self._reel(), B: self._reel("PETG", "GFG00")})
        assert "another filament" in plan.refused[1]

    def test_a_tray_with_two_reels_names_none(self):
        from backend.app.utils.usage_attribution import frozen_reels

        journal = [
            _ev(1, EVENT_START, A, 0, spool=11),
            _ev(2, EVENT_TRAY_CHANGE, B, 10, spool=12),
            _ev(3, EVENT_TRAY_CHANGE, B, 12, spool=13),  # B refilled with another reel
            _ev(4, EVENT_TRAY_CHANGE, C, 0, spoolman=40),
        ]
        assert frozen_reels(journal, spoolman=False) == {A: 11}
        assert frozen_reels(journal, spoolman=True) == {C: 40}

    # r2 N-2: every place that asks "the same filament" hands on the reels.
    SILENT = _tray(ftype="", idx="", color="")

    def test_they_prove_the_backup_of_a_reel_empty_at_the_start(self):
        """§H5: A empty at the start and B silent too — only the reels name B's filament."""
        from backend.app.utils.usage_attribution import emptied_start_backup

        snapshot = _snap(t0=_tray(present=False, ftype="", idx="", color=""), t1=self.SILENT)

        def backup(reels):
            return emptied_start_backup(
                [(B, 3)],
                fed_slot=_fed(1)[0],
                slot_to_tray=[A],
                start_mapping=True,
                snapshot=snapshot,
                journal_events=[],
                journal_answered=False,
                reels=reels,
            )

        assert backup({}) is None
        assert backup({A: self._reel(), B: self._reel()}) == B

    def test_they_prove_a_passing_external_between_two_trays(self):
        """§H4: the empty external holder showed A's tail until B took over; A and B silent at the start,
        their reels the same filament — the external is A's tail."""
        snapshot = _snap(t0=self.SILENT, t1=self.SILENT)

        def chronology(reels):
            return without_passing_external(
                [(A, 0), (EXT, 10), (B, 12)],
                fed_trays=[A],
                snapshot=snapshot,
                live_raw=None,
                journal_events=[],
                slicer={A: _fed(1)[0]},
                reels=reels,
            )

        assert chronology({}) == [(A, 0), (EXT, 10), (B, 12)]
        assert chronology({A: self._reel(), B: self._reel()}) == [(A, 0), (B, 12)]

    def test_they_refute_a_predecessor_of_another_filament(self):
        """#3840: A empty, B first reported at layer 3, both silent at the start. Nothing else knows B's
        filament, so the slot would be B's whole; B's reel is PETG and A's PLA, so it is not."""
        snapshot = _snap(t0=self.SILENT, t1=self.SILENT)

        def plan(reels):
            return slot_plan(
                [(B, 3), (C, 3), (B, 4), (C, 4)],
                fed=_fed(1, 2),
                slot_to_tray=[A, C],
                start_mapping=True,
                snapshot=snapshot,
                journal_events=[],
                reels=reels,
            )

        assert plan({}).sole == {1: B}
        assert plan({A: self._reel(), B: self._reel("PETG", "GFG00")}).sole == {}

    def test_they_agree_a_backup_two_slots_share(self):
        """r5 N-L2 with A, C and D silent at the start: their reels are one filament, so D feeds both
        slots; without the reels it is a dispute."""
        snapshot = _snap(t0=self.SILENT, t2=self.SILENT, t3=self.SILENT)

        def plan(reels):
            return slot_plan(
                list(SHARED_RAW),
                fed=_fed(1, 2),
                slot_to_tray=[A, C],
                start_mapping=True,
                snapshot=snapshot,
                journal_events=_journal_shared(),
                reels=reels,
            )

        assert set(plan({}).search.peaks.values()) == {None}
        agreed = plan({A: self._reel(), C: self._reel(), D: self._reel()})
        assert agreed.changes == {1: [(A, 0), (D, 10)], 2: [(C, 0), (D, 20)]}
        assert agreed.owners[D] == {1, 2}


# ── both writers ─────────────────────────────────────────────────────────────


async def _setup(db, printer_factory):
    printer = await printer_factory()
    archive = PrintArchive(
        printer_id=printer.id,
        filename="plate.gcode.3mf",
        print_name="plate",
        file_path="x/plate.gcode.3mf",
        file_size=1,
        status="completed",
    )
    db.add(archive)
    spools = {}
    for tray in (A, B, C):
        spool = Spool(material="PLA", subtype="Basic", brand=f"t{tray}", rgba=BLACK, label_weight=1000)
        db.add(spool)
        await db.flush()
        db.add(
            SpoolAssignment(
                spool_id=spool.id,
                printer_id=printer.id,
                ams_id=0,
                tray_id=tray,
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
        )
        spools[tray] = spool.id
    await db.commit()
    return printer.id, archive.id, spools


def _state(chronology):
    return SimpleNamespace(
        raw_data={"ams": [{"id": 0, "tray": [{"id": t, "tray_type": "PLA"} for t in (A, B, C, D)]}]},
        tray_change_log=list(chronology),
        total_layers=20,
        layer_num=20,
        tray_now=C,
        last_loaded_tray=C,
    )


USAGE = [
    {"slot_id": 1, "used_g": 10.0, "type": "PLA", "tray_info_idx": "GFA00", "color": "#000000", "slicer_used": True},
    {"slot_id": 2, "used_g": 6.0, "type": "PLA", "tray_info_idx": "GFA00", "color": "#FFFFFF", "slicer_used": True},
]


class TestTheInternalWriter:
    async def _charge(self, db, printer_id, archive_id, snapshot):
        from backend.app.services.usage_tracker import _track_from_3mf
        from backend.app.utils.tray_split import CompletionSnapshot

        state = _state(BACKUP_AT_10)
        handled: set[tuple[int, int]] = set()
        with patch("backend.app.services.usage_tracker._warn_if_low_stock", AsyncMock()):
            result = await _track_from_3mf(
                printer_id=printer_id,
                archive_id=archive_id,
                status="completed",
                print_name="plate",
                handled_trays=handled,
                printer_manager=SimpleNamespace(get_status=lambda _pid: state),
                db=db,
                ams_mapping=[A, C],
                file_analysis=SimpleNamespace(filament_usage=[dict(u) for u in USAGE], layer_usage=None),
                analysis_attempted=True,
                uncharged=[],
                journal_events=[],
                completion=CompletionSnapshot(layer_num=20, total_layers=20),
                start_snapshot=snapshot,
            )
        charged: dict[int, float] = {}
        for row in result:
            charged[row["spool_id"]] = round(charged.get(row["spool_id"], 0) + row["weight_used"], 1)
        return charged, handled

    async def test_a_backup_without_a_runout_takes_its_share(self, db_session, printer_factory):
        printer_id, archive_id, spools = await _setup(db_session, printer_factory)

        charged, handled = await self._charge(db_session, printer_id, archive_id, _snap())

        assert charged == {spools[A]: 5.0, spools[B]: 5.0, spools[C]: 6.0}
        assert (0, B) in handled  # the remain% fallback leaves the backup alone

    async def test_a_refused_slot_keeps_the_mapping(self, db_session, printer_factory):
        printer_id, archive_id, spools = await _setup(db_session, printer_factory)

        charged, _handled = await self._charge(db_session, printer_id, archive_id, None)  # no snapshot

        assert charged == {spools[A]: 10.0, spools[C]: 6.0}


class TestTheSpoolmanWriter:
    async def _report(self, snapshot):
        from backend.app.services.spoolman_tracking import report_usage
        from backend.app.utils.tray_split import CompletionSnapshot
        from backend.tests.unit.services.test_spoolman_tray_split import _AsyncCtx, _make_db

        tracking = SimpleNamespace(
            filament_usage=[dict(u) for u in USAGE],
            ams_trays={t: {"tray_uuid": f"T{t}", "tag_uid": "", "tray_type": "PLA"} for t in (A, B, C, D)},
            slot_to_tray=[A, C],
            tray_remain_start={},
            layer_usage={},
            filament_properties={},
        )
        client = AsyncMock()
        client.find_spool_by_tag = AsyncMock(side_effect=lambda tag: {"id": 100 + int(tag[1:]), "filament": {}})
        client.use_spool = AsyncMock()
        pm = MagicMock()
        pm.get_status.return_value = _state(BACKUP_AT_10)
        with (
            patch("backend.app.services.spoolman_tracking.async_session", lambda: _AsyncCtx(_make_db(tracking))),
            patch("backend.app.api.routes.settings.get_setting", AsyncMock(return_value="true")),
            patch(
                "backend.app.services.spoolman_tracking._get_spoolman_client_with_fallback",
                AsyncMock(return_value=client),
            ),
            patch("backend.app.services.spoolman_tracking._get_printer_serial", AsyncMock(return_value="SERIAL")),
            patch("backend.app.services.spoolman_tracking._load_journal_events", AsyncMock(return_value=[])),
            patch("backend.app.services.spoolman_tracking._apply_spool_colors_to_archive", AsyncMock()),
            patch("backend.app.services.spoolman_tracking._apply_spool_types_to_archive", AsyncMock()),
            patch("backend.app.services.usage_tracker.start_snapshot_of", AsyncMock(return_value=snapshot)),
            patch("backend.app.services.printer_manager.printer_manager", pm),
        ):
            await report_usage(
                printer_id=1, archive_id=143, completion=CompletionSnapshot(layer_num=20, total_layers=20)
            )
        charged: dict[int, float] = {}
        for call in client.use_spool.await_args_list:
            charged[call.args[0]] = round(charged.get(call.args[0], 0) + call.args[1], 2)
        return charged

    async def test_a_backup_without_a_runout_takes_its_share(self):
        assert await self._report(_snap()) == {100 + A: 5.0, 100 + B: 5.0, 100 + C: 6.0}

    async def test_a_refused_slot_keeps_the_mapping(self):
        assert await self._report(None) == {100 + A: 10.0, 100 + C: 6.0}


class TestASingleFilamentPrintToo:
    async def test_the_passing_external_is_the_run_out_trays(self, db_session, printer_factory):
        """§H4 runs before both paths: X2D's 254 between A and its backup B is A's tail."""
        from backend.app.services.usage_tracker import _track_from_3mf
        from backend.app.utils.tray_split import CompletionSnapshot

        printer_id, archive_id, spools = await _setup(db_session, printer_factory)
        state = _state([(A, 0), (EXT, 10), (B, 12)])
        state.raw_data["vt_tray"] = [{"id": EXT, "tray_type": ""}]
        uncharged: list = []
        with patch("backend.app.services.usage_tracker._warn_if_low_stock", AsyncMock()):
            result = await _track_from_3mf(
                printer_id=printer_id,
                archive_id=archive_id,
                status="completed",
                print_name="plate",
                handled_trays=set(),
                printer_manager=SimpleNamespace(get_status=lambda _pid: state),
                db=db_session,
                ams_mapping=[A],
                file_analysis=SimpleNamespace(filament_usage=[dict(USAGE[0])], layer_usage=None),
                analysis_attempted=True,
                uncharged=uncharged,
                journal_events=[],
                completion=CompletionSnapshot(layer_num=20, total_layers=20),
                start_snapshot=_snap(),
            )

        assert {row["spool_id"]: row["weight_used"] for row in result} == {spools[A]: 6.0, spools[B]: 4.0}
        assert uncharged == []


# ── the reconcile (G03 §H6, r5 N-M2): the closing archive's journal, not the client's memory ──


def _journal_of(chronology):
    """The journal rows a watched print writes for ``chronology`` (its start, then each change)."""
    return [
        _ev(i + 1, EVENT_START if i == 0 else EVENT_TRAY_CHANGE, tray, layer)
        for i, (tray, layer) in enumerate(chronology)
    ]


class TestTheReconcile:
    async def _charge(self, db, printer_id, archive_id, memory, *, bound):
        from backend.app.services.usage_tracker import _track_from_3mf
        from backend.app.utils.tray_split import CompletionSnapshot

        state = _state(memory)
        with (
            patch("backend.app.services.usage_tracker._warn_if_low_stock", AsyncMock()),
            patch("backend.app.services.print_usage_journal.tail_bound_to", lambda _p, _a: bound),
        ):
            result = await _track_from_3mf(
                printer_id=printer_id,
                archive_id=archive_id,
                status="completed",
                print_name="plate",
                handled_trays=set(),
                printer_manager=SimpleNamespace(get_status=lambda _pid: state),
                db=db,
                ams_mapping=[A, C],
                file_analysis=SimpleNamespace(filament_usage=[dict(u) for u in USAGE], layer_usage=None),
                analysis_attempted=True,
                uncharged=[],
                journal_events=_journal_of(BACKUP_AT_10),
                completion=CompletionSnapshot(layer_num=20, total_layers=20),
                start_snapshot=_snap(),
                owner_only=True,
            )
        charged: dict[int, float] = {}
        for row in result:
            charged[row["spool_id"]] = round(charged.get(row["spool_id"], 0) + row["weight_used"], 1)
        return charged

    async def test_after_a_restart_the_seen_switch_keeps_its_share(self, db_session, printer_factory):
        printer_id, archive_id, spools = await _setup(db_session, printer_factory)

        charged = await self._charge(db_session, printer_id, archive_id, [], bound=False)

        assert charged == {spools[A]: 5.0, spools[B]: 5.0, spools[C]: 6.0}

    async def test_the_next_prints_memory_never_splits_the_closed_archive(self, db_session, printer_factory):
        printer_id, archive_id, spools = await _setup(db_session, printer_factory)
        next_print = [(C, 0), (A, 3), (C, 4), (B, 5)]

        charged = await self._charge(db_session, printer_id, archive_id, next_print, bound=False)

        assert charged == {spools[A]: 5.0, spools[B]: 5.0, spools[C]: 6.0}

    async def test_the_memory_is_read_while_the_client_is_on_this_print(self, db_session, printer_factory):
        printer_id, archive_id, spools = await _setup(db_session, printer_factory)

        charged = await self._charge(db_session, printer_id, archive_id, [(A, 0), (C, 0), (A, 1)], bound=True)

        assert charged == {spools[A]: 10.0, spools[C]: 6.0}  # the memory saw no backup

    @pytest.mark.parametrize("bound, expected", [(False, (5.0, 5.0)), (True, (10.0, 0.0))])
    async def test_a_single_filament_print_has_the_same_fence(self, db_session, printer_factory, bound, expected):
        """r1 M21: one rule for the one-filament path too — the next print's memory never splits the
        closed archive; while the client is on this print, its memory is read."""
        from backend.app.services.usage_tracker import _track_from_3mf
        from backend.app.utils.tray_split import CompletionSnapshot

        printer_id, archive_id, spools = await _setup(db_session, printer_factory)
        state = _state([(A, 0)])  # bound: this print's memory saw no backup; unbound: the next print's
        with (
            patch("backend.app.services.usage_tracker._warn_if_low_stock", AsyncMock()),
            patch("backend.app.services.print_usage_journal.tail_bound_to", lambda _p, _a: bound),
        ):
            result = await _track_from_3mf(
                printer_id=printer_id,
                archive_id=archive_id,
                status="completed",
                print_name="plate",
                handled_trays=set(),
                printer_manager=SimpleNamespace(get_status=lambda _pid: state),
                db=db_session,
                ams_mapping=[A],
                file_analysis=SimpleNamespace(filament_usage=[dict(USAGE[0])], layer_usage=None),
                analysis_attempted=True,
                uncharged=[],
                journal_events=_journal_of([(A, 0), (B, 10)]),
                completion=CompletionSnapshot(layer_num=20, total_layers=20),
                start_snapshot=_snap(),
                owner_only=True,
            )
        charged = {row["spool_id"]: row["weight_used"] for row in result}
        assert (charged.get(spools[A], 0.0), charged.get(spools[B], 0.0)) == expected


class TestTheTailBinding:
    def test_only_the_bound_generation_of_this_archive(self):
        from backend.app.services import print_usage_journal as journal

        journal.forget_tail_state(77)
        try:
            with patch.object(journal, "_observed_print", lambda _p: (object(), 4, None)):
                assert journal.tail_bound_to(77, 143) is False  # nothing bound
                journal.bind_tail_owner(77, 143, 4)
                assert journal.tail_bound_to(77, 143) is True
                assert journal.tail_bound_to(77, 144) is False  # another archive
            with patch.object(journal, "_observed_print", lambda _p: (object(), 5, None)):
                assert journal.tail_bound_to(77, 143) is False  # the client moved on
            with patch.object(journal, "_observed_print", lambda _p: (None, None, None)):
                assert journal.tail_bound_to(77, 143) is False  # unknown evidence
        finally:
            journal.forget_tail_state(77)


# ── r1: the writers carry the whole plan (H-1, H-2, M9 / M26 / M27) ─────────────


async def _setup_with_d(db, printer_factory):
    printer_id, archive_id, spools = await _setup(db, printer_factory)
    spool = Spool(material="PLA", subtype="Basic", brand=f"t{D}", rgba=BLACK, label_weight=1000)
    db.add(spool)
    await db.commit()
    spools[D] = spool.id
    return printer_id, archive_id, spools


def _shared_tray_journal(spool_of):
    """#3230: both slots on A; A runs out at 10 and D of the same filament takes over."""
    return [
        _ev(1, EVENT_START, A, 0, spool=spool_of(A), spoolman=100 + A),
        _ev(2, EVENT_RUNOUT, A, 10, kind=KIND_AUTOSWITCH, spool=spool_of(A), spoolman=100 + A),
        _ev(3, EVENT_TRAY_CHANGE, D, 10, spool=spool_of(D), spoolman=100 + D),
    ]


async def _spoolman_report(
    usage,
    *,
    mapping,
    chronology,
    journal=(),
    snapshot=None,
    settings=None,
    stopped_at=None,
    closing=None,
    spools=None,
    remain_start=None,
    events=None,
    layer_usage=None,
):
    """The Spoolman writer's real entry points, Spoolman and the database faked: ``report_usage``,
    or ``_report_partial_usage`` for a print stopped at ``stopped_at`` (layer, of 40)."""
    from backend.app.services import spoolman_charge
    from backend.app.services.spoolman_tracking import _report_partial_usage, report_usage
    from backend.app.utils.tray_split import CompletionSnapshot
    from backend.tests.unit.services.test_spoolman_tray_split import _AsyncCtx, _make_db

    tracking = SimpleNamespace(
        archive_id=143,
        filament_usage=[dict(u) for u in usage],
        ams_trays={t: {"tray_uuid": f"T{t}", "tag_uid": "", "tray_type": "PLA"} for t in (A, B, C, D)},
        slot_to_tray=list(mapping),
        tray_remain_start=dict(remain_start or {}),
        layer_usage=dict(layer_usage or {}),
        filament_properties={},
    )
    values = {"runout_purge_grams": "0", **(settings or {})}  # every other setting "true", as elsewhere
    client = AsyncMock()
    client.find_spool_by_tag = AsyncMock(side_effect=lambda tag: {"id": 100 + int(tag[1:]), "filament": {}})
    client.use_spool = AsyncMock()
    if spools is not None:
        client.get_spool = AsyncMock(side_effect=lambda number: spools[number])
    pm = MagicMock()
    pm.get_status.return_value = _state(chronology)

    class _Logged(_AsyncCtx):
        """A session that writes its opening and closing to ``events``."""

        async def __aenter__(self):
            events.append("open")
            return await super().__aenter__()

        async def __aexit__(self, *exc):
            events.append("close")
            return await super().__aexit__(*exc)

    def session():
        return (_AsyncCtx if events is None else _Logged)(_make_db(tracking))

    with (
        patch("backend.app.services.spoolman_tracking.async_session", session),
        patch(
            "backend.app.api.routes.settings.get_setting",
            AsyncMock(side_effect=lambda _db, key: values.get(key, "true")),
        ),
        patch(
            "backend.app.services.spoolman_tracking._get_spoolman_client_with_fallback",
            AsyncMock(return_value=client),
        ),
        patch("backend.app.services.spoolman_tracking._get_printer_serial", AsyncMock(return_value="SERIAL")),
        patch("backend.app.services.spoolman_tracking._load_journal_events", AsyncMock(return_value=list(journal))),
        patch("backend.app.services.spoolman_tracking._apply_spool_colors_to_archive", AsyncMock()),
        patch("backend.app.services.spoolman_tracking._apply_spool_types_to_archive", AsyncMock()),
        patch("backend.app.services.spoolman_tracking._settle_charges", AsyncMock()),
        patch("backend.app.services.usage_tracker.start_snapshot_of", AsyncMock(return_value=snapshot)),
        patch("backend.app.services.printer_manager.printer_manager", pm),
    ):
        if stopped_at is None:
            await report_usage(
                printer_id=1,
                archive_id=143,
                completion=CompletionSnapshot(layer_num=20, total_layers=20),
                closing=closing,
            )
        else:
            await _report_partial_usage(
                charge=await spoolman_charge.admit("test"),
                printer_id=1,
                tracking=tracking,
                completion=CompletionSnapshot(layer_num=stopped_at, total_layers=40),
                closing=closing,
            )
    charged: dict[int, float] = {}
    for call in client.use_spool.await_args_list:
        charged[call.args[0]] = round(charged.get(call.args[0], 0) + call.args[1], 2)
    return charged


async def _internal_charge(db, printer_id, archive_id, usage, *, mapping, chronology, journal=(), snapshot, **kw):
    from backend.app.services.usage_tracker import _track_from_3mf
    from backend.app.utils.tray_split import CompletionSnapshot

    state = _state(chronology)
    with patch("backend.app.services.usage_tracker._warn_if_low_stock", AsyncMock()):
        result = await _track_from_3mf(
            printer_id=printer_id,
            archive_id=archive_id,
            status=kw.pop("status", "completed"),
            print_name="plate",
            handled_trays=kw.pop("handled", set()),
            printer_manager=SimpleNamespace(get_status=lambda _pid: state),
            db=db,
            ams_mapping=list(mapping),
            file_analysis=SimpleNamespace(filament_usage=[dict(u) for u in usage], layer_usage=None),
            analysis_attempted=True,
            uncharged=[],
            journal_events=list(journal),
            completion=kw.pop("completion", CompletionSnapshot(layer_num=20, total_layers=20)),
            start_snapshot=snapshot,
            **kw,
        )
    charged: dict[int, float] = {}
    for row in result:
        charged[row["spool_id"]] = round(charged.get(row["spool_id"], 0) + row["weight_used"], 1)
    return charged


class TestTheSharedTrayPurge:
    """r1 M9 / M26 / M27: an autoswitch runout's purge (``runout_purge_grams``) goes to the backup's
    reel once — to the lowest slot of a tray two slots share (#3230), never again for the second."""

    async def test_the_internal_writer(self, db_session, printer_factory):
        printer_id, archive_id, spools = await _setup_with_d(db_session, printer_factory)

        charged = await _internal_charge(
            db_session,
            printer_id,
            archive_id,
            USAGE,
            mapping=(A, A),
            chronology=[(A, 0), (D, 10)],
            journal=_shared_tray_journal(spools.get),
            snapshot=None,
            runout_purge_grams=5.0,
        )

        # slot 1: 10 g split 5 / 5, the purge on D's stretch; slot 2: 6 g split 3 / 3, no purge again
        assert charged == {spools[A]: 8.0, spools[D]: 13.0}

    async def test_the_spoolman_writer(self):
        charged = await _spoolman_report(
            USAGE,
            mapping=(A, A),
            chronology=[(A, 0), (D, 10)],
            journal=_shared_tray_journal(lambda t: None),
            settings={"runout_purge_grams": "5"},
        )

        assert charged == {100 + A: 8.0, 100 + D: 13.0}

    async def test_a_stopped_print_with_spoolman_takes_its_purge_too(self):
        """As the internal writer does: the purge was spent whether the print finished or not."""
        charged = await _spoolman_report(
            USAGE,
            mapping=(A, A),
            chronology=[(A, 0), (D, 10)],
            journal=_shared_tray_journal(lambda t: None),
            settings={"runout_purge_grams": "5"},
            stopped_at=20,
        )

        # half of each estimate (layer 20 of 40), split at layer 10 of 20: 2.5 / 2.5 and 1.5 / 1.5
        assert charged == {100 + A: 4.0, 100 + D: 9.0}

    # r2: the lowest slot on the tray is a support filament at 0.00 g (C26) — charged nothing, so the
    # purge goes to the next slot, not with it.
    ZERO_FIRST = [{**USAGE[0], "used_g": 0.0}, {**USAGE[1], "color": "#000000"}]

    def test_the_plan_skips_a_slot_at_zero_grams(self):
        journal = [_ev(1, EVENT_START, A, 0, spool=11), _runout(2, A, 10, spool=11), _ev(3, EVENT_TRAY_CHANGE, D, 10)]
        plan = slot_plan(
            [(A, 0), (D, 10)],
            fed=[dict(u) for u in self.ZERO_FIRST],
            slot_to_tray=[A, A],
            start_mapping=True,
            snapshot=_snap(t3=_tray()),
            journal_events=journal,
        )

        assert plan.purge_runouts(2) == {2} and plan.purge_runouts(1) == frozenset()

    async def test_a_lowest_slot_at_zero_grams_leaves_the_purge_to_the_next_internal(self, db_session, printer_factory):
        printer_id, archive_id, spools = await _setup_with_d(db_session, printer_factory)

        charged = await _internal_charge(
            db_session,
            printer_id,
            archive_id,
            self.ZERO_FIRST,
            mapping=(A, A),
            chronology=[(A, 0), (D, 10)],
            journal=_shared_tray_journal(spools.get),
            snapshot=None,
            runout_purge_grams=5.0,
        )

        assert charged == {spools[A]: 3.0, spools[D]: 8.0}

    async def test_a_lowest_slot_at_zero_grams_leaves_the_purge_to_the_next_spoolman(self):
        charged = await _spoolman_report(
            self.ZERO_FIRST,
            mapping=(A, A),
            chronology=[(A, 0), (D, 10)],
            journal=_shared_tray_journal(lambda t: None),
            settings={"runout_purge_grams": "5"},
        )

        assert charged == {100 + A: 3.0, 100 + D: 8.0}


def _two_backups_journal(spool_of):
    """A runs out at 10 and B (black) takes over slot 1; C runs out at 15 and D (white) slot 2."""
    return [
        _ev(1, EVENT_START, A, 0, spool=spool_of(A), spoolman=100 + A),
        _ev(2, EVENT_TRAY_CHANGE, C, 0, spool=spool_of(C), spoolman=100 + C),
        _ev(3, EVENT_TRAY_CHANGE, A, 5, spool=spool_of(A), spoolman=100 + A),
        _ev(4, EVENT_RUNOUT, A, 10, kind=KIND_AUTOSWITCH, spool=spool_of(A), spoolman=100 + A),
        _ev(5, EVENT_TRAY_CHANGE, B, 10, spool=spool_of(B), spoolman=100 + B),
        _ev(6, EVENT_TRAY_CHANGE, C, 12, spool=spool_of(C), spoolman=100 + C),
        _ev(7, EVENT_RUNOUT, C, 15, kind=KIND_AUTOSWITCH, spool=spool_of(C), spoolman=100 + C),
        _ev(8, EVENT_TRAY_CHANGE, D, 15, spool=spool_of(D), spoolman=100 + D),
    ]


TWO_BACKUPS = [(A, 0), (C, 0), (A, 5), (B, 10), (C, 12), (D, 15)]


# r3 R3-1: the purge's owner is the slot the booking charges, not one row of the slice.
# The plate unknown, so every plate's rows are listed (#3230: both slots on A); slot 1 weighs 10 g on
# plate 1 and is listed at 0.00 g, marked used, on plate 2.
TWO_PLATES = [
    {**USAGE[0]},
    {**USAGE[1], "color": "#000000"},
    {**USAGE[0], "used_g": 0.0},
    {**USAGE[1], "color": "#000000", "used_g": 4.0},
]
# A stopped #3230 print: slot 1 (10 g) prints only from layer 30, slot 2 (6 g) from the start; A runs
# out at layer 10 while slot 2 prints, and the print stops at layer 20.
SLOT_1_FROM_30 = {
    **{layer: {1: float(layer)} for layer in range(1, 30)},
    **{layer: {0: float(layer - 29), 1: float(layer)} for layer in range(30, 41)},
}


class TestThePurgeGoesToTheSlotCharged:
    def test_a_slot_weighed_on_another_plate_is_the_owner(self):
        plan = slot_plan(
            [(A, 0), (D, 10)],
            fed=[dict(u) for u in TWO_PLATES],
            slot_to_tray=[A, A],
            start_mapping=True,
            snapshot=None,
            journal_events=_shared_tray_journal(lambda t: 10 + t),
        )

        assert plan.purge_runouts(1) == {2}
        # a stopped print that had not reached slot 1: the owner is the slot it charges
        assert plan.charged_as({1: 0.0, 2: 3.0}).purge_runouts(2) == {2}

    async def test_both_plates_listed_internal(self, db_session, printer_factory):
        printer_id, archive_id, spools = await _setup_with_d(db_session, printer_factory)

        charged = await _internal_charge(
            db_session,
            printer_id,
            archive_id,
            TWO_PLATES,
            mapping=(A, A),
            chronology=[(A, 0), (D, 10)],
            journal=_shared_tray_journal(spools.get),
            snapshot=None,
            runout_purge_grams=5.0,
        )

        # slot 1: 10 g split 5 / 5, slot 2: 6 g split 3 / 3 (its plate-2 row is the same slot again), one purge
        assert charged == {spools[A]: 8.0, spools[D]: 13.0}

    async def test_both_plates_listed_spoolman(self):
        charged = await _spoolman_report(
            TWO_PLATES,
            mapping=(A, A),
            chronology=[(A, 0), (D, 10)],
            journal=_shared_tray_journal(lambda t: None),
            settings={"runout_purge_grams": "5"},
        )

        # Spoolman charges a slot listed twice once per row (before G03 too); the purge once
        assert charged == {100 + A: 10.0, 100 + D: 15.0}

    async def test_an_owner_weighed_on_both_plates_takes_its_purge_once_spoolman(self):
        both_weighed = [
            {**USAGE[0]},
            {**USAGE[1], "color": "#000000"},
            {**USAGE[0], "used_g": 4.0},
            {**USAGE[1], "color": "#000000", "used_g": 2.0},
        ]

        charged = await _spoolman_report(
            both_weighed,
            mapping=(A, A),
            chronology=[(A, 0), (D, 10)],
            journal=_shared_tray_journal(lambda t: None),
            settings={"runout_purge_grams": "5"},
        )

        # every row split in half at layer 10 (10, 6, 4 and 2 g), one purge of 5
        assert charged == {100 + A: 11.0, 100 + D: 16.0}

    async def test_a_slot_the_stop_never_reached_internal(self, db_session, printer_factory):
        from backend.app.services.usage_tracker import _track_from_3mf
        from backend.app.utils.tray_split import CompletionSnapshot

        printer_id, archive_id, spools = await _setup_with_d(db_session, printer_factory)
        state = _state([(A, 0), (D, 10)])
        with patch("backend.app.services.usage_tracker._warn_if_low_stock", AsyncMock()):
            result = await _track_from_3mf(
                printer_id=printer_id,
                archive_id=archive_id,
                status="failed",
                print_name="plate",
                handled_trays=set(),
                printer_manager=SimpleNamespace(get_status=lambda _pid: state),
                db=db_session,
                ams_mapping=[A, A],
                file_analysis=SimpleNamespace(filament_usage=[dict(u) for u in USAGE], layer_usage=SLOT_1_FROM_30),
                analysis_attempted=True,
                uncharged=[],
                journal_events=_shared_tray_journal(spools.get),
                completion=CompletionSnapshot(layer_num=20, total_layers=40, progress=50),
                start_snapshot=None,
                runout_purge_grams=5.0,
            )
        charged: dict[int, float] = {}
        for row in result:
            charged[row["spool_id"]] = round(charged.get(row["spool_id"], 0) + row["weight_used"], 2)

        # slot 1 printed nothing by layer 20; slot 2: 3 g split 1.5 / 1.5 at layer 10, plus the one purge
        assert charged == {spools[A]: 1.5, spools[D]: 6.5}

    async def test_a_slot_the_stop_never_reached_spoolman(self):
        tracking_layers = {str(k): {str(f): mm for f, mm in v.items()} for k, v in SLOT_1_FROM_30.items()}

        charged = await _spoolman_report(
            USAGE,
            mapping=(A, A),
            chronology=[(A, 0), (D, 10)],
            journal=_shared_tray_journal(lambda t: None),
            settings={"runout_purge_grams": "5"},
            stopped_at=20,
            layer_usage=tracking_layers,
        )

        assert charged == {100 + A: 1.5, 100 + D: 6.5}

    async def test_a_slot_of_the_tray_charged_before_its_owner_internal(self, db_session, printer_factory):
        """The file lists slot 2 first: the tray is charged once by then, and the owner still takes its
        purge — with a plan the plan decides who takes it, not which slot came first."""
        printer_id, archive_id, spools = await _setup_with_d(db_session, printer_factory)

        charged = await _internal_charge(
            db_session,
            printer_id,
            archive_id,
            [{**USAGE[1], "color": "#000000"}, {**USAGE[0]}],
            mapping=(A, A),
            chronology=[(A, 0), (D, 10)],
            journal=_shared_tray_journal(spools.get),
            snapshot=None,
            runout_purge_grams=5.0,
        )

        assert charged == {spools[A]: 8.0, spools[D]: 13.0}


class TestThePlanSplitPurge:
    """r2 N-2: a slot split by its own chronology takes the purge of its own runouts, once each —
    never the other slot's (``SlotPlan.purge_runouts``), finished or stopped."""

    async def test_the_internal_writer(self, db_session, printer_factory):
        printer_id, archive_id, spools = await _setup_with_d(db_session, printer_factory)
        db_session.add(
            SpoolAssignment(
                spool_id=spools[D],
                printer_id=printer_id,
                ams_id=0,
                tray_id=D,
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
        )
        await db_session.commit()

        charged = await _internal_charge(
            db_session,
            printer_id,
            archive_id,
            USAGE,
            mapping=(A, C),
            chronology=TWO_BACKUPS,
            journal=_two_backups_journal(spools.get),
            snapshot=_snap(),
            runout_purge_grams=5.0,
        )

        # slot 1: 10 g split at layer 10 of 20, the purge on B; slot 2: 6 g split at 15, the purge on D
        assert charged == {spools[A]: 5.0, spools[B]: 10.0, spools[C]: 4.5, spools[D]: 6.5}

    async def test_the_spoolman_writer(self):
        charged = await _spoolman_report(
            USAGE,
            mapping=(A, C),
            chronology=TWO_BACKUPS,
            journal=_two_backups_journal(lambda t: None),
            snapshot=_snap(),
            settings={"runout_purge_grams": "5"},
        )

        assert charged == {100 + A: 5.0, 100 + B: 10.0, 100 + C: 4.5, 100 + D: 6.5}

    async def test_a_stopped_print_with_spoolman(self):
        charged = await _spoolman_report(
            USAGE,
            mapping=(A, C),
            chronology=TWO_BACKUPS,
            journal=_two_backups_journal(lambda t: None),
            snapshot=_snap(),
            settings={"runout_purge_grams": "5"},
            stopped_at=20,
        )

        # half of each estimate (layer 20 of 40), split as above, each purge once
        assert charged == {100 + A: 2.5, 100 + B: 7.5, 100 + C: 2.25, 100 + D: 5.75}

    async def test_a_stopped_one_filament_print_with_spoolman(self):
        charged = await _spoolman_report(
            USAGE[:1],
            mapping=(A,),
            chronology=[(A, 0), (B, 10)],
            journal=_two_backups_journal(lambda t: None)[:5],
            snapshot=_snap(),
            settings={"runout_purge_grams": "5"},
            stopped_at=20,
        )

        assert charged == {100 + A: 2.5, 100 + B: 7.5}


class TestAStoppedPrint:
    """r1 H-1: a stopped print is attributed as a completed one — the per-slot plan and §H5 alike."""

    async def test_the_spoolman_writer_splits_a_slot_by_its_own_chronology(self):
        charged = await _spoolman_report(
            USAGE, mapping=(A, C), chronology=BACKUP_AT_10, snapshot=_snap(), stopped_at=20
        )

        # 5 g of slot 1 (layer 20 of 40) split at layer 10 of 20; slot 2's 3 g on C
        assert charged == {100 + A: 2.5, 100 + B: 2.5, 100 + C: 3.0}

    async def test_the_internal_writer_does_the_same(self, db_session, printer_factory):
        from backend.app.utils.tray_split import CompletionSnapshot

        printer_id, archive_id, spools = await _setup(db_session, printer_factory)

        charged = await _internal_charge(
            db_session,
            printer_id,
            archive_id,
            USAGE,
            mapping=(A, C),
            chronology=BACKUP_AT_10,
            snapshot=_snap(),
            status="failed",
            completion=CompletionSnapshot(layer_num=20, total_layers=40, progress=50),
        )

        assert charged == {spools[A]: 2.5, spools[B]: 2.5, spools[C]: 3.0}


class TestASlotListedTwice:
    """r1 H-2: with the plate unknown a slot can be listed twice; its chronology splits it once."""

    TWICE = [*USAGE, {**USAGE[0], "used_g": 4.0}]

    async def test_the_internal_writer(self, db_session, printer_factory):
        printer_id, archive_id, spools = await _setup(db_session, printer_factory)

        charged = await _internal_charge(
            db_session, printer_id, archive_id, self.TWICE, mapping=(A, C), chronology=BACKUP_AT_10, snapshot=_snap()
        )

        assert charged == {spools[A]: 5.0, spools[B]: 5.0, spools[C]: 6.0}

    async def test_the_spoolman_writer(self):
        charged = await _spoolman_report(self.TWICE, mapping=(A, C), chronology=BACKUP_AT_10, snapshot=_snap())

        assert charged == {100 + A: 5.0, 100 + B: 5.0, 100 + C: 6.0}


class TestTheClosingMemory:
    """r1 H-3: the Spoolman report reads the chronology its completion event captured, not the client
    after its network waits — by then the client may be on the next print."""

    async def test_the_captured_memory_wins_over_the_client_now(self):
        from backend.app.services.spoolman_tracking import ClosingMemory

        closing = ClosingMemory.of(_state(BACKUP_AT_10))
        next_print = [(C, 0), (A, 3)]

        charged = await _spoolman_report(
            USAGE, mapping=(A, C), chronology=next_print, snapshot=_snap(), closing=closing
        )

        assert charged == {100 + A: 5.0, 100 + B: 5.0, 100 + C: 6.0}

    def test_the_capture_is_a_copy(self):
        from backend.app.services.spoolman_tracking import ClosingMemory

        state = _state(BACKUP_AT_10)
        closing = ClosingMemory.of(state)
        state.tray_change_log.clear()
        state.raw_data["ams"][0]["tray"].clear()

        assert closing.chronology == BACKUP_AT_10
        assert len(closing.live_raw["ams"][0]["tray"]) == 4
        assert ClosingMemory.of(None) == ClosingMemory(None, None)

    def test_a_copy_paho_interrupts_is_taken_again_and_never_raises(self):
        """r2 N-1: paho's thread writes ``raw_data`` while the loop copies it. A copy that fails is taken
        again; one that keeps failing leaves the report to read the client, and the completion goes on."""
        import copy

        from backend.app.services.spoolman_tracking import ClosingMemory

        state = _state(BACKUP_AT_10)
        real = copy.deepcopy
        calls: list[int] = []

        def interrupted_once(value, *args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("dictionary changed size during iteration")
            return real(value, *args, **kwargs)

        with patch("copy.deepcopy", interrupted_once):
            assert ClosingMemory.of(state).chronology == BACKUP_AT_10
        with patch("copy.deepcopy", side_effect=RuntimeError("dictionary changed size during iteration")):
            assert ClosingMemory.of(state) is None

    def test_a_key_paho_adds_during_the_copy_does_not_break_it(self):
        """r3 R3-2: the top level is copied in one step first, so a key paho's thread adds to the live
        state while the deep copy walks it changes nothing the copy iterates."""
        from backend.app.services.spoolman_tracking import ClosingMemory

        class _Grows:
            def __init__(self, live):
                self.live = live

            def __deepcopy__(self, memo):
                self.live[f"added{len(self.live)}"] = 1  # paho, between two items of the walk
                return "copied"

        live: dict = {"ams": {"ams": []}}
        live["nested"] = _Grows(live)
        closing = ClosingMemory.of(SimpleNamespace(raw_data=live, tray_change_log=[(A, 0)]))

        assert closing is not None and closing.live_raw["nested"] == "copied"

    def test_the_completion_captures_it_once_and_hands_it_to_both_reports(self):
        """r2 N-2: ``_on_print_complete_impl`` takes the memory at the event, before the reports' waits,
        and gives it to the completed report and to the stopped one alike."""
        import ast
        import inspect
        import textwrap

        from backend.app import main

        tree = ast.parse(textwrap.dedent(inspect.getsource(main._on_print_complete_impl)))
        captures = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "spoolman_closing" for target in node.targets)
        ]
        assert len(captures) == 1
        assert ast.unparse(captures[0].value) == "_SpoolmanClosingMemory.of(printer_manager.get_status(printer_id))"

        reports = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and ast.unparse(node.func) in ("_report_spoolman_usage", "_cleanup_spoolman_tracking")
        ]
        assert sorted(ast.unparse(node.func) for node in reports) == [
            "_cleanup_spoolman_tracking",
            "_report_spoolman_usage",
        ]
        for node in reports:
            closing = [keyword.value for keyword in node.keywords if keyword.arg == "closing"]
            assert [ast.unparse(value) for value in closing] == ["spoolman_closing"], ast.unparse(node.func)
            assert node.lineno > captures[0].lineno


class TestTheOwnerTableIsHandled:
    async def test_a_free_peak_of_refused_slots_closes_its_tray_to_the_remain_fallback(
        self, db_session, printer_factory
    ):
        """r1 M8: H2 refused both slots (no snapshot); the journal's peak B enters the table for slot 1,
        and the remain% path must not charge B's drop on top of the journal split."""
        printer_id, archive_id, spools = await _setup(db_session, printer_factory)
        journal = [
            _ev(1, EVENT_START, A, 0, spool=spools[A]),
            _ev(2, EVENT_TRAY_CHANGE, C, 0, spool=spools[C]),
            _ev(3, EVENT_TRAY_CHANGE, A, 5, spool=spools[A]),
            _runout(4, A, 10, spool=spools[A]),
            _ev(5, EVENT_TRAY_CHANGE, B, 10),  # the backup's load, no reel frozen
        ]
        handled: set[tuple[int, int]] = set()

        await _internal_charge(
            db_session,
            printer_id,
            archive_id,
            USAGE,
            mapping=(A, C),
            chronology=[(A, 0), (C, 0), (A, 5), (B, 10)],
            journal=journal,
            snapshot=None,
            handled=handled,
        )

        assert (0, B) in handled

    async def test_the_spoolman_writer_closes_a_tray_only_the_table_names(self):
        """r1 M8b: D fed slot 1 for no layer between A and B. No interval charges it and the journal does
        not name it, but the owner table does, so the remain% fallback must not charge D's drop."""
        fallback = AsyncMock(return_value=0)
        with patch("backend.app.services.spoolman_tracking._report_remain_delta_for_slots", fallback):
            await _spoolman_report(
                USAGE,
                mapping=(A, C),
                chronology=[(A, 0), (C, 0), (A, 5), (D, 10), (B, 10), (C, 12)],
                snapshot=_snap(t3=_tray()),
                remain_start={f"0-{D}": {"remain": 80, "tray_uuid": f"T{D}"}},
            )

        assert D in fallback.await_args.kwargs["handled_global_tray_ids"]


class TestTheFrozenReelsInTheWriters:
    """r1 H-6: both writers hand ``slot_plan`` the reels the journal froze."""

    @staticmethod
    def _journal(spool_of, spoolman_of):
        return [
            _ev(1, EVENT_START, A, 0, spool=spool_of(A), spoolman=spoolman_of(A)),
            _ev(2, EVENT_TRAY_CHANGE, C, 0, spool=spool_of(C), spoolman=spoolman_of(C)),
            _ev(3, EVENT_TRAY_CHANGE, B, 10, spool=spool_of(B), spoolman=spoolman_of(B)),
        ]

    async def test_the_internal_writer(self, db_session, printer_factory):
        printer_id, archive_id, spools = await _setup(db_session, printer_factory)
        for tray in (A, B):  # the same Bambu PLA Basic black on A and on B
            (await db_session.get(Spool, spools[tray])).slicer_filament = "GFA00"
        await db_session.commit()

        charged = await _internal_charge(
            db_session,
            printer_id,
            archive_id,
            USAGE,
            mapping=(A, C),
            chronology=BACKUP_AT_10,
            journal=self._journal(spools.get, lambda t: None),
            snapshot=TestTheFrozenReels.SILENT_B,
        )

        assert charged == {spools[A]: 5.0, spools[B]: 5.0, spools[C]: 6.0}

    async def test_the_spoolman_writer(self):
        # The same Bambu PLA Basic black: Spoolman keeps the preset JSON-encoded in the spool's extra.
        records = {
            100 + t: {
                "id": 100 + t,
                "filament": {"material": "PLA", "color_hex": "000000"},
                "extra": {"bambu_slicer_filament": '"GFA00"'},
            }
            for t in (A, B, C)
        }
        charged = await _spoolman_report(
            USAGE,
            mapping=(A, C),
            chronology=BACKUP_AT_10,
            journal=self._journal(lambda t: None, lambda t: 100 + t),
            snapshot=TestTheFrozenReels.SILENT_B,
            spools=records,
        )

        assert charged == {100 + A: 5.0, 100 + B: 5.0, 100 + C: 6.0}

    async def test_a_stopped_print_reads_its_snapshot_in_a_session_closed_before_spoolman(self):
        """r2 N-3, r3 R3-3: the start snapshot is read first, before a next print's start can replace it,
        in a session of its own that is closed before Spoolman is asked for the reels — no transaction
        waits on Spoolman."""
        order: list[str] = []

        class _Recorded(dict):
            def __getitem__(self, number):
                order.append("spoolman")
                return super().__getitem__(number)

        async def snapshot(*_args):
            order.append("snapshot")
            return TestTheFrozenReels.SILENT_B

        records = _Recorded(
            {
                100 + t: {
                    "id": 100 + t,
                    "filament": {"material": "PLA", "color_hex": "000000"},
                    "extra": {"bambu_slicer_filament": '"GFA00"'},
                }
                for t in (A, B, C)
            }
        )
        with patch("backend.app.services.spoolman_tracking._start_snapshot", snapshot):
            await _spoolman_report(
                USAGE,
                mapping=(A, C),
                chronology=BACKUP_AT_10,
                journal=self._journal(lambda t: None, lambda t: 100 + t),
                spools=records,
                stopped_at=20,
                events=order,
            )

        first = order.index("spoolman")
        assert "snapshot" in order[:first]
        assert order[:first].count("open") == order[:first].count("close")
