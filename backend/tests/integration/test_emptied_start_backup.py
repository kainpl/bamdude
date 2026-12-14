"""A single-filament print whose mapped reel was empty at the start (G03 §H5, upstream #3840).

The firmware loads the backup of the same filament before the first report, and the tray chronology
holds one entry of a tray the mapping never named: ``[(B, L)]``. The print is B's from layer 0 — the
empty reel A is charged nothing — but only on proof: the start's mapping, a start seen before any
layer and before every observation gap, the same filament as the start declared it, L > 0 or A's
own presence bit empty at the start, neither tray external, B no other slot's, one feed path, and no
answer from the journal already. Otherwise today's ladder: the mapped tray.

Spec: vault ``60-specs/g03-ams-usage-spec.md`` §H5 (r4 H1, r4 M7, F6, N7).
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import backend.app.models.printer_location  # noqa: F401 — resolves Printer's relationship
from backend.app.models.archive import PrintArchive
from backend.app.models.print_usage_event import EVENT_OBSERVATION_GAP, EVENT_START
from backend.app.models.spool import Spool
from backend.app.models.spool_assignment import SpoolAssignment
from backend.app.utils.usage_attribution import emptied_start_backup

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("spoolman_charge_admitted")]

A, B = 0, 1  # AMS0-T0 is mapped and empty; AMS0-T1 holds the backup
SLOT = {"slot_id": 1, "used_g": 10.0, "type": "PLA", "color": "#FFFFFF", "tray_info_idx": "GFL99", "slicer_used": True}


def _tray(present, ftype="", idx="", color="", path=0):
    return {"present": present, "type": ftype, "color": color, "idx": idx, "path": path}


def _snapshot(*, seen=True, a=None, b=None, **more):
    trays = {
        str(A): a if a is not None else _tray(False),
        str(B): b if b is not None else _tray(True, "PLA", "GFA00", "000000FF"),
    }
    trays.update({str(k): v for k, v in more.items()})
    return {"version": 1, "start_seen": seen, "trays": trays}


def _decide(chronology, *, snapshot=None, mapping=(A,), journal=(), answered=False, start_mapping=True, slot=SLOT):
    return emptied_start_backup(
        chronology,
        fed_slot=slot,
        slot_to_tray=list(mapping),
        start_mapping=start_mapping,
        snapshot=_snapshot() if snapshot is None else snapshot,
        journal_events=list(journal),
        journal_answered=answered,
    )


def _event(id_, event, tray, layer):
    return SimpleNamespace(id=id_, event=event, global_tray_id=tray, layer_num=layer)


class TestTheDecision:
    @pytest.mark.parametrize("layer", [1, 5])
    def test_the_backup_fed_the_print_from_its_start(self, layer):
        assert _decide([(B, layer)]) == B

    def test_a_late_first_report_on_a_seen_start(self):
        assert _decide([(B, 1)], journal=[_event(1, EVENT_START, B, 0)]) == B

    def test_at_layer_0_only_with_the_mapped_tray_empty_at_the_start(self):
        assert _decide([(B, 0)]) == B
        # The last print's remnant: the mapped tray held a reel, its load was missed.
        remnant = _snapshot(a=_tray(True, "PLA", "GFL99", "FFFFFFFF"))
        assert _decide([(B, 0)], snapshot=remnant) is None
        # Presence unknown is no proof.
        assert _decide([(B, 0)], snapshot=_snapshot(a=_tray(None))) is None

    def test_an_adopted_print_stays_on_the_mapped_tray(self):
        assert _decide([(B, 5)], snapshot=_snapshot(seen=False)) is None

    def test_a_seed_after_a_restart_stays_on_the_mapped_tray(self):
        """The seed's entry follows the observation gap: what it saw is not the start."""
        gap = [_event(1, EVENT_START, A, 0), _event(2, EVENT_OBSERVATION_GAP, None, 3)]
        assert _decide([(B, 5)], journal=gap) is None
        assert _decide([(B, 5)], snapshot={}) is None

    def test_an_entry_the_journal_holds_before_the_gap_is_not_after_it(self):
        journal = [_event(1, EVENT_START, B, 3), _event(2, EVENT_OBSERVATION_GAP, None, 3)]
        assert _decide([(B, 3)], journal=journal) == B

    def test_backup_compatibility_two_blacks_written_as_one_colour(self):
        """r4 M7: the mapped tray declared too — compared as declared, the projected profile alike."""
        black = _tray(True, "PLA", "GFL99", "000000FF")
        assert _decide([(B, 5)], snapshot=_snapshot(a=dict(black), b=dict(black))) == B

    def test_another_filament_is_no_backup(self):
        assert _decide([(B, 5)], snapshot=_snapshot(b=_tray(True, "PETG", "GFG00", "000000FF"))) is None

    def test_the_project_colour_never_vetoes_an_emptied_tray(self):
        """r5 N-L3: the slicer's white against the backup's black — the material decides."""
        assert _decide([(B, 5)], slot={**SLOT, "color": "#FFFFFF"}) == B

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"start_mapping": False},
            {"mapping": ()},
            {"mapping": (-1,)},
            {"answered": True},
        ],
        ids=["late-mapping", "no-mapping", "external-mapping", "journal-answered"],
    )
    def test_without_its_proof_the_ladder_stands(self, kwargs):
        assert _decide([(B, 5)], **kwargs) is None

    def test_an_external_backup_is_never_one(self):
        snap = _snapshot(**{"254": _tray(None, "PLA", "GFA00", "000000FF")})
        assert _decide([(254, 5)], snapshot=snap) is None

    def test_a_tray_another_slot_maps_is_not_a_backup(self):
        assert _decide([(B, 5)], mapping=(A, B)) is None

    def test_another_feed_path_is_not_a_backup(self):
        assert _decide([(B, 5)], snapshot=_snapshot(b=_tray(True, "PLA", "GFA00", "000000FF", path=1))) is None

    def test_a_chronology_that_moved_is_not_this_case(self):
        assert _decide([(A, 0), (B, 5)]) is None
        assert _decide([(A, 5)]) is None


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
    for tray in (A, B):
        spool = Spool(material="PLA", subtype="Basic", brand=f"t{tray}", rgba="000000FF", label_weight=1000)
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
        raw_data={"ams": [{"id": 0, "tray": [{"id": A}, {"id": B, "tray_type": "PLA"}]}]},
        tray_change_log=list(chronology),
        total_layers=100,
        layer_num=100,
        tray_now=B,
        last_loaded_tray=B,
    )


async def _internal(db, printer_id, archive_id, chronology, snapshot, *, stopped_at=None):
    from backend.app.services.usage_tracker import _track_from_3mf
    from backend.app.utils.tray_split import CompletionSnapshot

    state = _state(chronology)
    handled: set[tuple[int, int]] = set()
    with patch("backend.app.services.usage_tracker._warn_if_low_stock", AsyncMock()):
        result = await _track_from_3mf(
            printer_id=printer_id,
            archive_id=archive_id,
            status="completed" if stopped_at is None else "failed",
            print_name="plate",
            handled_trays=handled,
            printer_manager=SimpleNamespace(get_status=lambda _pid: state),
            db=db,
            ams_mapping=[A],
            file_analysis=SimpleNamespace(filament_usage=[dict(SLOT)], layer_usage=None, filament_properties={}),
            analysis_attempted=True,
            uncharged=[],
            journal_events=[],
            completion=(
                CompletionSnapshot(layer_num=100, total_layers=100)
                if stopped_at is None
                else CompletionSnapshot(layer_num=stopped_at, total_layers=100, progress=stopped_at)
            ),
            start_snapshot=snapshot,
        )
    return {row["spool_id"]: row["weight_used"] for row in result}, handled


class TestTheInternalWriter:
    async def test_the_backup_is_charged_and_the_empty_reel_nothing(self, db_session, printer_factory):
        printer_id, archive_id, spools = await _setup(db_session, printer_factory)

        charged, handled = await _internal(db_session, printer_id, archive_id, [(B, 5)], _snapshot())

        assert charged == {spools[B]: 10.0}
        assert (0, B) in handled  # the remain% fallback does not charge the backup's drop on top

    async def test_an_unseen_start_keeps_the_mapped_tray(self, db_session, printer_factory):
        printer_id, archive_id, spools = await _setup(db_session, printer_factory)

        charged, _handled = await _internal(db_session, printer_id, archive_id, [(B, 5)], _snapshot(seen=False))

        assert charged == {spools[A]: 10.0}

    async def test_a_stopped_print_is_the_backups_too(self, db_session, printer_factory):
        printer_id, archive_id, spools = await _setup(db_session, printer_factory)

        charged, _handled = await _internal(db_session, printer_id, archive_id, [(B, 5)], _snapshot(), stopped_at=50)

        assert charged == {spools[B]: 5.0}


async def _spoolman(chronology, snapshot, *, stopped_at=None):
    from backend.app.services import spoolman_charge
    from backend.app.services.spoolman_tracking import _report_partial_usage, report_usage
    from backend.app.utils.tray_split import CompletionSnapshot
    from backend.tests.unit.services.test_spoolman_tray_split import _AsyncCtx, _make_db

    tracking = SimpleNamespace(
        archive_id=143,
        filament_usage=[dict(SLOT)],
        ams_trays={
            A: {"tray_uuid": "AAAA", "tag_uid": "", "tray_type": ""},
            B: {"tray_uuid": "BBBB", "tag_uid": "", "tray_type": "PLA"},
        },
        slot_to_tray=[A],
        tray_remain_start={},
        layer_usage={},
        filament_properties={},
    )
    client = AsyncMock()
    client.find_spool_by_tag = AsyncMock(
        side_effect=lambda tag: {"AAAA": {"id": 8, "filament": {}}, "BBBB": {"id": 7, "filament": {}}}.get(tag)
    )
    client.use_spool = AsyncMock()
    pm = MagicMock()
    pm.get_status.return_value = _state(chronology)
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
        patch("backend.app.services.spoolman_tracking._settle_charges", AsyncMock()),
        patch("backend.app.services.usage_tracker.start_snapshot_of", AsyncMock(return_value=snapshot)),
        patch("backend.app.services.printer_manager.printer_manager", pm),
    ):
        if stopped_at is None:
            await report_usage(
                printer_id=1, archive_id=143, completion=CompletionSnapshot(layer_num=100, total_layers=100)
            )
        else:
            await _report_partial_usage(
                charge=await spoolman_charge.admit("test"),
                printer_id=1,
                tracking=tracking,
                completion=CompletionSnapshot(layer_num=stopped_at, total_layers=100),
            )
    return {c.args[0]: round(c.args[1], 2) for c in client.use_spool.await_args_list}


class TestTheSpoolmanWriter:
    async def test_the_backup_is_charged_and_the_empty_reel_nothing(self):
        assert await _spoolman([(B, 5)], _snapshot()) == {7: 10.0}

    async def test_an_unseen_start_keeps_the_mapped_tray(self):
        assert await _spoolman([(B, 5)], _snapshot(seen=False)) == {8: 10.0}

    async def test_a_stopped_print_is_the_backups_too(self):
        """r1 H-1: the stopped writer asks §H5 as the completed one does."""
        assert await _spoolman([(B, 5)], _snapshot(), stopped_at=50) == {7: 5.0}
        assert await _spoolman([(B, 5)], _snapshot(seen=False), stopped_at=50) == {8: 5.0}
