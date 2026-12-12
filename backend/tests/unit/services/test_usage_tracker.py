"""Unit tests for the filament usage tracker.

Tests 3MF-primary tracking (Path 1) and AMS remain% delta fallback
(Path 2) for spools not covered by 3MF data.
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.app.services.usage_tracker import (
    PrintSession,
    _active_sessions,
    _archive_colors_from_spools,
    _spool_color_to_hex,
    _track_from_3mf,
    actual_filament_grams,
    on_print_complete,
    on_print_start,
)


@pytest.fixture(autouse=True)
def _isolate_database_guard(monkeypatch):
    # These tests isolate mapping arithmetic with ordered AsyncMock reads.
    # Real incarnation/lock/reuse behavior is exercised on file SQLite in
    # test_duplicate_claims_wal, rather than simulated by this math fixture.
    monkeypatch.setattr("backend.app.services.usage_tracker._lock_usage_archive", AsyncMock())


class TestActualFilamentGrams:
    """The archive's weight is the print's own, never the inventory's (owner 2026-12-12).

    A completed print keeps its slicer estimate; a stopped one arrives at the booking
    already weighed up to where it stopped (``printed_weight``). What the spools were
    charged never moves it -- a slot with no spool in the inventory printed all the same.
    Only a print with no file figure takes the tracked weight.
    """

    def test_the_print_s_own_weight_stands_whatever_was_charged(self):
        # A stopped print weighed 120 g; its one inventory spool was charged 80 g of it.
        assert actual_filament_grams(tracked_grams=80.0, estimate=120.0, stopped_progress=30.0) == 120.0
        assert actual_filament_grams(tracked_grams=480.0, estimate=500.0, stopped_progress=None) == 500.0

    def test_nothing_charged_keeps_the_weight(self):
        assert actual_filament_grams(tracked_grams=0.0, estimate=500.0, stopped_progress=None) == 500.0

    def test_missing_estimate_is_zero(self):
        assert actual_filament_grams(tracked_grams=0.0, estimate=None, stopped_progress=None) == 0.0

    def test_without_an_estimate_it_takes_what_was_tracked(self):
        # A print whose 3MF never arrived has no slicer figure; the spools' measured
        # drop is the only weight there is (audit D6). A file's 0 g for a print that ran
        # is no figure either.
        assert actual_filament_grams(tracked_grams=46.16, estimate=None, stopped_progress=None) == 46.2
        assert actual_filament_grams(tracked_grams=46.16, estimate=0.0, stopped_progress=None) == 46.2
        assert actual_filament_grams(tracked_grams=46.16, estimate=0.0, stopped_progress=40.0) == 46.2

    def test_a_print_stopped_before_its_first_layer_weighs_nothing_whatever_was_tracked(self):
        """Review r3: the load and purge before layer 1 took 10 g off a spool's remain %; the
        print itself used none (``printed_weight.stop_progress``), with its file or without."""
        assert actual_filament_grams(tracked_grams=10.0, estimate=0.0, stopped_progress=0.0) == 0.0
        assert actual_filament_grams(tracked_grams=10.0, estimate=None, stopped_progress=0.0) == 0.0


def _no_queue_item():
    """A queue lookup that finds nothing.

    Read with ``.scalars().first()``, not ``.scalar_one_or_none()`` — a re-print
    points a second queue item at the same archive, and raising there would cost
    the print all of its usage tracking.
    """
    return MagicMock(scalars=MagicMock(return_value=MagicMock(first=MagicMock(return_value=None))))


def _queue_item(ams_mapping: str):
    """A queue lookup that finds the mapping the print was dispatched with."""
    item = MagicMock()
    item.ams_mapping = ams_mapping
    return MagicMock(scalars=MagicMock(return_value=MagicMock(first=MagicMock(return_value=item))))


def _make_spool(*, id=1, label_weight=1000, weight_used=0, tag_uid=None, tray_uuid=None):
    """Create a mock Spool object."""
    spool = MagicMock()
    spool.id = id
    spool.label_weight = label_weight
    spool.weight_used = weight_used
    spool.tag_uid = tag_uid
    spool.tray_uuid = tray_uuid
    spool.last_used = None
    spool.cost_per_kg = None
    spool.material = "PLA"
    return spool


def _make_assignment(*, spool_id=1, printer_id=1, ams_id=0, tray_id=0, created_at=None):
    """Create a mock SpoolAssignment object."""
    assignment = MagicMock()
    assignment.spool_id = spool_id
    assignment.printer_id = printer_id
    assignment.ams_id = ams_id
    assignment.tray_id = tray_id
    assignment.created_at = created_at or datetime.now(timezone.utc)
    return assignment


def _make_printer_state(ams_data, progress=0, layer_num=0, tray_now=255):
    """Create a mock printer state with AMS data."""
    state = MagicMock()
    state.raw_data = {"ams": ams_data}
    state.progress = progress
    state.layer_num = layer_num
    state.tray_now = tray_now
    return state


def _make_printer_manager(state=None):
    """Create a mock printer manager."""
    pm = MagicMock()
    pm.get_status.return_value = state
    return pm


class TestOnPrintStart:
    """Tests for on_print_start - capturing AMS remain%."""

    @pytest.fixture(autouse=True)
    def _clear_sessions(self):
        _active_sessions.clear()
        yield
        _active_sessions.clear()

    @pytest.mark.asyncio
    async def test_creates_session_with_valid_remain(self):
        """Session created with remain% data for trays reporting 0-100."""
        ams_data = [{"id": 0, "tray": [{"id": 0, "remain": 80}]}]
        pm = _make_printer_manager(_make_printer_state(ams_data))

        await on_print_start(1, {"subtask_name": "test_print"}, pm)

        assert 1 in _active_sessions
        session = _active_sessions[1]
        assert session.print_name == "test_print"
        assert session.tray_remain_start == {(0, 0): 80}

    @pytest.mark.asyncio
    async def test_creates_session_even_without_valid_remain(self):
        """Session still created when remain=-1 (for 3MF fallback path)."""
        ams_data = [{"id": 0, "tray": [{"id": 0, "remain": -1}]}]
        pm = _make_printer_manager(_make_printer_state(ams_data))

        await on_print_start(1, {"subtask_name": "test_print"}, pm)

        assert 1 in _active_sessions
        session = _active_sessions[1]
        assert session.tray_remain_start == {}  # Empty, no valid remain

    @pytest.mark.asyncio
    async def test_amsless_machine_still_gets_a_session(self):
        """An AMS-less machine (mini + external holder) has nothing to
        snapshot but still needs the session: it carries the dispatched
        mapping, seeds the journal start row and anchors the runout
        machinery. The old "no AMS -> skip everything" gate silently killed
        all of that (2026-08-24, four minis with no start events)."""
        state = MagicMock()
        state.raw_data = {"ams": [], "vt_tray": [{"id": 254, "tray_type": "PETG"}]}
        state.tray_now = 254
        state.tray_change_log = [(254, 0)]
        pm = _make_printer_manager(state)

        await on_print_start(1, {"subtask_name": "test"}, pm)

        assert 1 in _active_sessions
        assert _active_sessions[1].tray_remain_start == {}


class TestOnPrintCompleteAMSDelta:
    """Tests for Path 1: AMS remain% delta tracking."""

    @pytest.fixture(autouse=True)
    def _clear_sessions(self):
        _active_sessions.clear()
        yield
        _active_sessions.clear()

    @pytest.fixture(autouse=True)
    def _mock_get_setting(self):
        with patch(
            "backend.app.api.routes.settings.get_setting",
            new_callable=AsyncMock,
            return_value=None,
        ):
            yield

    @pytest.mark.asyncio
    async def test_computes_delta_and_updates_spool(self):
        """Spool weight_used updated by remain% delta * label_weight."""
        # Set up session with start remain = 80%
        _active_sessions[1] = PrintSession(
            printer_id=1,
            print_name="test",
            started_at=datetime.now(timezone.utc),
            tray_remain_start={(0, 0): 80},
        )

        # Current remain = 70% → 10% consumed → 100g on 1000g spool
        ams_data = [{"id": 0, "tray": [{"id": 0, "remain": 70}]}]
        pm = _make_printer_manager(_make_printer_state(ams_data))

        spool = _make_spool(label_weight=1000, weight_used=50)
        assignment = _make_assignment()

        db = AsyncMock()
        # on_print_complete without archive_id skips the 3MF path entirely,
        # so only the AMS-fallback path runs: one lookup for SpoolAssignment
        # (via _resolve_spool_id_for_tray, snapshot empty) then one for Spool.
        db.execute = AsyncMock(
            side_effect=[
                MagicMock(scalar_one_or_none=MagicMock(return_value=assignment)),
                MagicMock(scalar_one_or_none=MagicMock(return_value=spool)),
            ]
        )

        results = await on_print_complete(1, {"status": "completed"}, pm, db)

        assert len(results) == 1
        assert results[0]["weight_used"] == 100.0
        assert results[0]["percent_used"] == 10
        # weight_used should be old (50) + delta (100)
        assert spool.weight_used == 150.0
        db.commit.assert_called_once()

    @pytest.mark.asyncio
    async def test_skips_negative_delta(self):
        """No tracking when remain increased (spool refilled)."""
        _active_sessions[1] = PrintSession(
            printer_id=1,
            print_name="test",
            started_at=datetime.now(timezone.utc),
            tray_remain_start={(0, 0): 50},
        )

        # Remain went UP: 50 → 80 (refilled)
        ams_data = [{"id": 0, "tray": [{"id": 0, "remain": 80}]}]
        pm = _make_printer_manager(_make_printer_state(ams_data))
        db = AsyncMock()

        results = await on_print_complete(1, {"status": "completed"}, pm, db)

        assert results == []
        db.commit.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_session_falls_through_to_3mf(self):
        """When no session exists, AMS delta path skipped (3MF may still run)."""
        pm = _make_printer_manager()
        db = AsyncMock()

        results = await on_print_complete(1, {"status": "completed"}, pm, db)

        assert results == []


class TestTrackFrom3MF:
    """Tests for Path 2: 3MF per-filament fallback tracking."""

    @pytest.mark.asyncio
    async def test_updates_non_bl_spool_from_3mf(self):
        """Non-BL spool gets weight_used from 3MF used_g for completed print."""
        spool = _make_spool(id=5, label_weight=1000, weight_used=100)
        assignment = _make_assignment(spool_id=5)
        archive = MagicMock()
        archive.file_path = "archives/test.3mf"

        db = AsyncMock()
        # archive, queue_item(None), assignment, spool
        db.execute = AsyncMock(
            side_effect=[
                MagicMock(scalar_one_or_none=MagicMock(return_value=archive)),
                _no_queue_item(),
                MagicMock(scalar_one_or_none=MagicMock(return_value=assignment)),
                MagicMock(scalar_one_or_none=MagicMock(return_value=spool)),
            ]
        )

        pm = _make_printer_manager(_make_printer_state([], tray_now=0))
        filament_usage = [{"slot_id": 1, "used_g": 25.5, "type": "PLA", "color": "#FF0000"}]

        with (
            patch("backend.app.core.config.settings") as mock_settings,
            patch("backend.app.utils.threemf_tools.extract_filament_usage_from_3mf", return_value=filament_usage),
        ):
            mock_path = MagicMock()
            mock_path.exists.return_value = True
            mock_settings.base_dir.__truediv__ = MagicMock(return_value=mock_path)

            results = await _track_from_3mf(
                printer_id=1,
                archive_id=10,
                status="completed",
                print_name="test_print",
                handled_trays=set(),
                printer_manager=pm,
                db=db,
            )

        assert len(results) == 1
        assert results[0]["spool_id"] == 5
        assert results[0]["weight_used"] == 25.5
        # weight_used = old (100) + 3MF (25.5)
        assert spool.weight_used == 125.5

    @pytest.mark.asyncio
    async def test_scales_by_progress_for_failed_print(self):
        """Failed print scales 3MF estimate by progress percentage."""
        spool = _make_spool(id=1, label_weight=1000, weight_used=0)
        assignment = _make_assignment()
        archive = MagicMock()
        archive.file_path = "archives/test.3mf"

        db = AsyncMock()
        # archive, queue_item(None), assignment, spool
        db.execute = AsyncMock(
            side_effect=[
                MagicMock(scalar_one_or_none=MagicMock(return_value=archive)),
                _no_queue_item(),
                MagicMock(scalar_one_or_none=MagicMock(return_value=assignment)),
                MagicMock(scalar_one_or_none=MagicMock(return_value=spool)),
            ]
        )

        # Print failed at 50% progress → 50g consumed from 100g estimate. The progress is the
        # completion event's: the printer's own field is not read again at accounting time.
        from backend.app.utils.tray_split import CompletionSnapshot

        pm = _make_printer_manager(_make_printer_state([], progress=0, tray_now=0))
        filament_usage = [{"slot_id": 1, "used_g": 100.0, "type": "PLA", "color": ""}]

        with (
            patch("backend.app.core.config.settings") as mock_settings,
            patch("backend.app.utils.threemf_tools.extract_filament_usage_from_3mf", return_value=filament_usage),
        ):
            mock_path = MagicMock()
            mock_path.exists.return_value = True
            mock_settings.base_dir.__truediv__ = MagicMock(return_value=mock_path)

            results = await _track_from_3mf(
                printer_id=1,
                archive_id=10,
                status="failed",
                print_name="test",
                handled_trays=set(),
                printer_manager=pm,
                db=db,
                completion=CompletionSnapshot(progress=50.0),
            )

        assert len(results) == 1
        assert results[0]["weight_used"] == 50.0
        assert spool.weight_used == 50.0

    @pytest.mark.asyncio
    async def test_tracks_bl_spools_via_3mf(self):
        """BL spools (with tag_uid) ARE now tracked via 3MF (unified tracking)."""
        spool = _make_spool(tag_uid="ABCD1234", tray_uuid="A1B2C3D4E5F6A1B2C3D4E5F6A1B2C3D4")
        assignment = _make_assignment()
        archive = MagicMock()
        archive.file_path = "archives/test.3mf"

        db = AsyncMock()
        # archive, queue_item(None), assignment, spool
        db.execute = AsyncMock(
            side_effect=[
                MagicMock(scalar_one_or_none=MagicMock(return_value=archive)),
                _no_queue_item(),
                MagicMock(scalar_one_or_none=MagicMock(return_value=assignment)),
                MagicMock(scalar_one_or_none=MagicMock(return_value=spool)),
            ]
        )

        pm = _make_printer_manager(_make_printer_state([], tray_now=0))
        filament_usage = [{"slot_id": 1, "used_g": 50.0, "type": "PLA", "color": ""}]

        with (
            patch("backend.app.core.config.settings") as mock_settings,
            patch("backend.app.utils.threemf_tools.extract_filament_usage_from_3mf", return_value=filament_usage),
        ):
            mock_path = MagicMock()
            mock_path.exists.return_value = True
            mock_settings.base_dir.__truediv__ = MagicMock(return_value=mock_path)

            results = await _track_from_3mf(
                printer_id=1,
                archive_id=10,
                status="completed",
                print_name="test",
                handled_trays=set(),
                printer_manager=pm,
                db=db,
            )

        assert len(results) == 1
        assert results[0]["spool_id"] == 1
        assert results[0]["weight_used"] == 50.0

    @pytest.mark.asyncio
    async def test_skips_already_handled_trays(self):
        """Trays handled by AMS remain% delta are not double-tracked via 3MF."""
        archive = MagicMock()
        archive.file_path = "archives/test.3mf"

        db = AsyncMock()
        # archive, queue_item(None)
        db.execute = AsyncMock(
            side_effect=[
                MagicMock(scalar_one_or_none=MagicMock(return_value=archive)),
                _no_queue_item(),
            ]
        )

        pm = _make_printer_manager(_make_printer_state([], tray_now=0))
        filament_usage = [{"slot_id": 1, "used_g": 50.0, "type": "PLA", "color": ""}]

        with (
            patch("backend.app.core.config.settings") as mock_settings,
            patch("backend.app.utils.threemf_tools.extract_filament_usage_from_3mf", return_value=filament_usage),
        ):
            mock_path = MagicMock()
            mock_path.exists.return_value = True
            mock_settings.base_dir.__truediv__ = MagicMock(return_value=mock_path)

            results = await _track_from_3mf(
                printer_id=1,
                archive_id=10,
                status="completed",
                print_name="test",
                handled_trays={(0, 0)},  # slot_id=1 → ams_id=0, tray_id=0
                printer_manager=pm,
                db=db,
            )

        assert results == []

    @pytest.mark.asyncio
    async def test_zero_mapping_on_an_amsless_machine_charges_the_external(self):
        """BS remaps the external to 0 with use_ams=False when the machine
        has no AMS. Honouring 0 as AMS0-T0 there charges a slot that does
        not exist (2026-08-24: four minis would have gone uncharged the
        moment the session started carrying the dispatched [0])."""
        spool = _make_spool(id=272, label_weight=1000, weight_used=0)
        assignment = _make_assignment(spool_id=272, ams_id=255, tray_id=0)
        archive = MagicMock()
        archive.file_path = "archives/test.3mf"

        db = AsyncMock()
        # no queue lookup: [0] carries no lossy external marker
        db.execute = AsyncMock(
            side_effect=[
                MagicMock(scalar_one_or_none=MagicMock(return_value=archive)),
                MagicMock(scalar_one_or_none=MagicMock(return_value=assignment)),
                MagicMock(scalar_one_or_none=MagicMock(return_value=spool)),
            ]
        )

        state = _make_printer_state([], tray_now=254)  # NO AMS units
        state.raw_data["vt_tray"] = [{"id": 254, "tray_type": "PETG"}]
        pm = _make_printer_manager(state)
        filament_usage = [{"slot_id": 1, "used_g": 364.9, "type": "PETG", "color": ""}]

        with (
            patch("backend.app.core.config.settings") as mock_settings,
            patch("backend.app.utils.threemf_tools.extract_filament_usage_from_3mf", return_value=filament_usage),
        ):
            mock_path = MagicMock()
            mock_path.exists.return_value = True
            mock_settings.base_dir.__truediv__ = MagicMock(return_value=mock_path)

            results = await _track_from_3mf(
                printer_id=1,
                archive_id=10,
                status="completed",
                print_name="test",
                handled_trays=set(),
                printer_manager=pm,
                db=db,
                ams_mapping=[0],
            )

        assert len(results) == 1
        assert (results[0]["ams_id"], results[0]["tray_id"]) == (255, 0)
        assert results[0]["spool_id"] == 272

    @pytest.mark.asyncio
    async def test_minus_one_mapping_charges_the_external_spool(self):
        """``-1`` in ams_mapping means the external holder — BambuStudio
        converts 254/255 to -1 before sending the print command. Spoolman's
        resolver has honoured that since upstream #1276; this path fell
        through to the position-based default and charged the first AMS
        reel instead (P1S, 2026-08-24: 156 g onto the wrong spool)."""
        spool = _make_spool(id=276, label_weight=1000, weight_used=0)
        assignment = _make_assignment(spool_id=276, ams_id=255, tray_id=0)
        archive = MagicMock()
        archive.file_path = "archives/test.3mf"

        db = AsyncMock()
        # -1 also asks the queue for the pre-remap mapping (dual-external
        # disambiguation) — no queue row here, so the (254, 255) scan resolves.
        db.execute = AsyncMock(
            side_effect=[
                MagicMock(scalar_one_or_none=MagicMock(return_value=archive)),
                _no_queue_item(),
                MagicMock(scalar_one_or_none=MagicMock(return_value=assignment)),
                MagicMock(scalar_one_or_none=MagicMock(return_value=spool)),
            ]
        )

        # A loaded AMS slot 0 beside the external — the position-based
        # default would wrongly pick it for slot 1.
        state = _make_printer_state(
            [{"id": 0, "tray": [{"id": 0, "tray_type": "PETG"}]}],
            tray_now=254,
        )
        state.raw_data["vt_tray"] = [{"id": 254, "tray_type": "PETG"}]
        pm = _make_printer_manager(state)
        filament_usage = [{"slot_id": 1, "used_g": 156.5, "type": "PETG", "color": ""}]

        with (
            patch("backend.app.core.config.settings") as mock_settings,
            patch("backend.app.utils.threemf_tools.extract_filament_usage_from_3mf", return_value=filament_usage),
        ):
            mock_path = MagicMock()
            mock_path.exists.return_value = True
            mock_settings.base_dir.__truediv__ = MagicMock(return_value=mock_path)

            results = await _track_from_3mf(
                printer_id=1,
                archive_id=10,
                status="completed",
                print_name="test",
                handled_trays=set(),
                printer_manager=pm,
                db=db,
                ams_mapping=[-1],
            )

        assert len(results) == 1
        assert (results[0]["ams_id"], results[0]["tray_id"]) == (255, 0)
        assert results[0]["spool_id"] == 276

    @pytest.mark.asyncio
    async def test_minus_one_on_a_dual_external_machine_takes_the_queue_items_side(self):
        """X2D two-nozzle two-color (live 2026-08-27, archive 775): the queue
        dispatched [0, 255] (ext-2, where the assignment lives) but the send
        path remapped it to [0, -1]. Both externals exist, so the (254, 255)
        scan would pick 254 and charge the LEFT holder's spool — here a
        deliberately planted phantom. The queue copy names the side."""
        blue = _make_spool(id=219, label_weight=1000, weight_used=0)
        blue_assignment = _make_assignment(spool_id=219, ams_id=0, tray_id=0)
        black = _make_spool(id=26, label_weight=3000, weight_used=0)
        black_assignment = _make_assignment(spool_id=26, ams_id=255, tray_id=1)
        archive = MagicMock()
        archive.file_path = "archives/test.3mf"

        queue_item = MagicMock()
        queue_item.ams_mapping = "[0, 255]"
        queue_result = MagicMock()
        queue_result.scalars.return_value.first.return_value = queue_item

        db = AsyncMock()
        db.execute = AsyncMock(
            side_effect=[
                MagicMock(scalar_one_or_none=MagicMock(return_value=archive)),
                queue_result,
                MagicMock(scalar_one_or_none=MagicMock(return_value=blue_assignment)),
                MagicMock(scalar_one_or_none=MagicMock(return_value=blue)),
                MagicMock(scalar_one_or_none=MagicMock(return_value=black_assignment)),
                MagicMock(scalar_one_or_none=MagicMock(return_value=black)),
            ]
        )

        state = _make_printer_state(
            [{"id": 0, "tray": [{"id": 0, "tray_type": "PETG"}]}],
            tray_now=254,
        )
        # BOTH externals published — the ambiguity this test exists for.
        state.raw_data["vt_tray"] = [
            {"id": 254, "tray_type": "PETG"},
            {"id": 255, "tray_type": "PETG"},
        ]
        pm = _make_printer_manager(state)
        filament_usage = [
            {"slot_id": 1, "used_g": 120.0, "type": "PETG", "color": ""},
            {"slot_id": 2, "used_g": 80.0, "type": "PETG", "color": ""},
        ]

        with (
            patch("backend.app.core.config.settings") as mock_settings,
            patch("backend.app.utils.threemf_tools.extract_filament_usage_from_3mf", return_value=filament_usage),
        ):
            mock_path = MagicMock()
            mock_path.exists.return_value = True
            mock_settings.base_dir.__truediv__ = MagicMock(return_value=mock_path)

            results = await _track_from_3mf(
                printer_id=10,
                archive_id=775,
                status="completed",
                print_name="two-color",
                handled_trays=set(),
                printer_manager=pm,
                db=db,
                ams_mapping=[0, -1],
            )

        assert len(results) == 2
        by_spool = {r["spool_id"]: r for r in results}
        assert set(by_spool) == {219, 26}
        # The black slot landed on ext-2 (tray_id 1), never the left holder.
        assert (by_spool[26]["ams_id"], by_spool[26]["tray_id"]) == (255, 1)

    @pytest.mark.asyncio
    async def test_slot_to_tray_mapping(self):
        """3MF slot_id maps correctly to (ams_id, tray_id) via tray_now."""
        # tray_now=4 → ams_id=1, tray_id=0 (single filament uses tray_now)
        spool = _make_spool(id=9)
        assignment = _make_assignment(spool_id=9, ams_id=1, tray_id=0)
        archive = MagicMock()
        archive.file_path = "archives/test.3mf"

        db = AsyncMock()
        # archive, queue_item(None), assignment, spool
        db.execute = AsyncMock(
            side_effect=[
                MagicMock(scalar_one_or_none=MagicMock(return_value=archive)),
                _no_queue_item(),
                MagicMock(scalar_one_or_none=MagicMock(return_value=assignment)),
                MagicMock(scalar_one_or_none=MagicMock(return_value=spool)),
            ]
        )

        pm = _make_printer_manager(_make_printer_state([], tray_now=4))
        filament_usage = [{"slot_id": 5, "used_g": 30.0, "type": "PETG", "color": ""}]

        with (
            patch("backend.app.core.config.settings") as mock_settings,
            patch("backend.app.utils.threemf_tools.extract_filament_usage_from_3mf", return_value=filament_usage),
        ):
            mock_path = MagicMock()
            mock_path.exists.return_value = True
            mock_settings.base_dir.__truediv__ = MagicMock(return_value=mock_path)

            results = await _track_from_3mf(
                printer_id=1,
                archive_id=10,
                status="completed",
                print_name="test",
                handled_trays=set(),
                printer_manager=pm,
                db=db,
            )

        assert len(results) == 1
        assert results[0]["ams_id"] == 1
        assert results[0]["tray_id"] == 0

    @pytest.mark.asyncio
    async def test_the_dispatched_mapping_outranks_the_live_one(self):
        """AMS filament backup rewrites the printer's live ``mapping`` field.

        A spool runs dry, the AMS switches to a backup tray, and from then on
        ``mapping`` names the substitute. Read at completion it charges the whole
        print to the spool that only finished it, while the one that actually
        emptied is charged nothing. The queue item's copy is the mapping the
        print was dispatched with, so it is the one to believe.
        """
        # Dispatched to global tray 0 (AMS 0 tray 0); the printer now says 5.
        spool = _make_spool(id=7)
        assignment = _make_assignment(spool_id=7, ams_id=0, tray_id=0)
        archive = MagicMock()
        archive.file_path = "archives/test.3mf"
        archive.plate_index = None

        db = AsyncMock()
        db.execute = AsyncMock(
            side_effect=[
                MagicMock(scalar_one_or_none=MagicMock(return_value=archive)),
                _queue_item("[0]"),
                MagicMock(scalar_one_or_none=MagicMock(return_value=assignment)),
                MagicMock(scalar_one_or_none=MagicMock(return_value=spool)),
            ]
        )

        state = _make_printer_state([], tray_now=5)
        state.raw_data["mapping"] = [5]
        state.tray_change_log = []
        pm = _make_printer_manager(state)
        filament_usage = [{"slot_id": 1, "used_g": 40.0, "type": "PLA", "color": "#00FF00"}]

        with (
            patch("backend.app.core.config.settings") as mock_settings,
            patch("backend.app.utils.threemf_tools.extract_filament_usage_from_3mf", return_value=filament_usage),
        ):
            mock_path = MagicMock()
            mock_path.exists.return_value = True
            mock_settings.base_dir.__truediv__ = MagicMock(return_value=mock_path)

            results = await _track_from_3mf(
                printer_id=1,
                archive_id=10,
                status="completed",
                print_name="test",
                handled_trays=set(),
                printer_manager=pm,
                db=db,
            )

        assert len(results) == 1
        # AMS 0 tray 0 — the dispatched tray, not the substitute (which would be
        # global 5 → AMS 1 tray 1).
        assert (results[0]["ams_id"], results[0]["tray_id"]) == (0, 0)
        assert results[0]["spool_id"] == 7


class TestSpoolAssignmentSnapshot:
    """Tests for spool assignment snapshotting at print start (#459).

    When a spool runs empty mid-print, on_ams_change deletes the SpoolAssignment.
    The snapshot captured at print start ensures usage is still attributed correctly.
    """

    @pytest.fixture(autouse=True)
    def _clear_sessions(self):
        _active_sessions.clear()
        yield
        _active_sessions.clear()

    @pytest.fixture(autouse=True)
    def _mock_get_setting(self):
        with patch(
            "backend.app.api.routes.settings.get_setting",
            new_callable=AsyncMock,
            return_value=None,
        ):
            yield

    @pytest.mark.asyncio
    async def test_on_print_start_snapshots_assignments_with_db(self):
        """on_print_start captures spool assignments when db is provided."""
        ams_data = [{"id": 0, "tray": [{"id": 0, "remain": 80}, {"id": 1, "remain": 60}]}]
        pm = _make_printer_manager(_make_printer_state(ams_data, tray_now=0))

        assignment_0 = _make_assignment(spool_id=10, printer_id=1, ams_id=0, tray_id=0)
        assignment_1 = _make_assignment(spool_id=20, printer_id=1, ams_id=0, tray_id=1)

        db = AsyncMock()
        scalars_mock = MagicMock()
        scalars_mock.all.return_value = [assignment_0, assignment_1]
        result_mock = MagicMock()
        result_mock.scalars.return_value = scalars_mock
        db.execute = AsyncMock(return_value=result_mock)

        await on_print_start(1, {"subtask_name": "Benchy"}, pm, db=db)

        session = _active_sessions[1]
        assert session.spool_assignments == {(0, 0): 10, (0, 1): 20}

    @pytest.mark.asyncio
    async def test_on_print_start_empty_snapshot_without_db(self):
        """on_print_start creates empty snapshot when no db provided."""
        ams_data = [{"id": 0, "tray": [{"id": 0, "remain": 80}]}]
        pm = _make_printer_manager(_make_printer_state(ams_data, tray_now=0))

        await on_print_start(1, {"subtask_name": "Benchy"}, pm)

        session = _active_sessions[1]
        assert session.spool_assignments == {}

    @pytest.mark.asyncio
    async def test_3mf_uses_snapshot_instead_of_live_query(self):
        """_track_from_3mf uses snapshot spool_id without querying SpoolAssignment."""
        spool = _make_spool(id=42, label_weight=1000)
        archive = MagicMock()
        archive.file_path = "archives/test.3mf"

        # db: archive, queue_item(None), spool - NO assignment query needed
        db = AsyncMock()
        db.execute = AsyncMock(
            side_effect=[
                MagicMock(scalar_one_or_none=MagicMock(return_value=archive)),
                _no_queue_item(),
                MagicMock(scalar_one_or_none=MagicMock(return_value=spool)),
            ]
        )

        pm = _make_printer_manager(_make_printer_state([], tray_now=0))
        filament_usage = [{"slot_id": 1, "used_g": 15.0, "type": "PLA", "color": "#FF0000"}]

        with (
            patch("backend.app.core.config.settings") as mock_settings,
            patch("backend.app.utils.threemf_tools.extract_filament_usage_from_3mf", return_value=filament_usage),
        ):
            mock_path = MagicMock()
            mock_path.exists.return_value = True
            mock_settings.base_dir.__truediv__ = MagicMock(return_value=mock_path)

            results = await _track_from_3mf(
                printer_id=1,
                archive_id=10,
                status="completed",
                print_name="Test",
                handled_trays=set(),
                printer_manager=pm,
                db=db,
                spool_assignments={(0, 0): 42},
            )

        assert len(results) == 1
        assert results[0]["spool_id"] == 42
        assert results[0]["weight_used"] == 15.0

    @pytest.mark.asyncio
    async def test_3mf_falls_back_to_live_query_without_snapshot(self):
        """_track_from_3mf queries SpoolAssignment when no snapshot exists."""
        spool = _make_spool(id=5, label_weight=1000)
        assignment = _make_assignment(spool_id=5)
        archive = MagicMock()
        archive.file_path = "archives/test.3mf"

        # db: archive, queue_item(None), assignment, spool
        db = AsyncMock()
        db.execute = AsyncMock(
            side_effect=[
                MagicMock(scalar_one_or_none=MagicMock(return_value=archive)),
                _no_queue_item(),
                MagicMock(scalar_one_or_none=MagicMock(return_value=assignment)),
                MagicMock(scalar_one_or_none=MagicMock(return_value=spool)),
            ]
        )

        pm = _make_printer_manager(_make_printer_state([], tray_now=0))
        filament_usage = [{"slot_id": 1, "used_g": 10.0, "type": "PLA", "color": "#FF0000"}]

        with (
            patch("backend.app.core.config.settings") as mock_settings,
            patch("backend.app.utils.threemf_tools.extract_filament_usage_from_3mf", return_value=filament_usage),
        ):
            mock_path = MagicMock()
            mock_path.exists.return_value = True
            mock_settings.base_dir.__truediv__ = MagicMock(return_value=mock_path)

            results = await _track_from_3mf(
                printer_id=1,
                archive_id=10,
                status="completed",
                print_name="Test",
                handled_trays=set(),
                printer_manager=pm,
                db=db,
                spool_assignments=None,
            )

        assert len(results) == 1
        assert results[0]["spool_id"] == 5

    @pytest.mark.asyncio
    async def test_ams_delta_uses_snapshot_over_live_query(self):
        """AMS remain% fallback uses snapshot spool_id instead of live query."""
        spool = _make_spool(id=77, label_weight=1000)

        _active_sessions[1] = PrintSession(
            printer_id=1,
            print_name="Benchy",
            started_at=datetime.now(timezone.utc),
            tray_remain_start={(0, 0): 80},
            spool_assignments={(0, 0): 77},
        )

        # Current remain = 70% → 10% delta → 100g
        ams_data = [{"id": 0, "tray": [{"id": 0, "remain": 70}]}]
        pm = _make_printer_manager(_make_printer_state(ams_data))

        # archive_id is None so the 3MF path is skipped entirely. Only the AMS
        # fallback path runs: live-assignment lookup in _resolve_spool_id_for_tray
        # (returns None -> falls through to snapshot) then spool lookup by snapshot id.
        db = AsyncMock()
        db.execute = AsyncMock(
            side_effect=[
                MagicMock(scalar_one_or_none=MagicMock(return_value=None)),  # live assignment
                MagicMock(scalar_one_or_none=MagicMock(return_value=spool)),
            ]
        )

        results = await on_print_complete(
            printer_id=1,
            data={"status": "completed"},
            printer_manager=pm,
            db=db,
            archive_id=None,
        )

        assert len(results) == 1
        assert results[0]["spool_id"] == 77
        assert results[0]["weight_used"] == 100.0

    @pytest.mark.asyncio
    async def test_ams_delta_falls_back_to_live_query_without_snapshot(self):
        """AMS remain% fallback queries SpoolAssignment when snapshot is empty."""
        spool = _make_spool(id=33, label_weight=1000)
        assignment = _make_assignment(spool_id=33)

        _active_sessions[1] = PrintSession(
            printer_id=1,
            print_name="Benchy",
            started_at=datetime.now(timezone.utc),
            tray_remain_start={(0, 0): 80},
            spool_assignments={},  # Empty snapshot (pre-upgrade session)
        )

        ams_data = [{"id": 0, "tray": [{"id": 0, "remain": 70}]}]
        pm = _make_printer_manager(_make_printer_state(ams_data))

        # archive_id is None so the 3MF path is skipped entirely. Only the AMS
        # fallback path runs: live SpoolAssignment lookup (empty snapshot falls
        # back to live query) then Spool lookup.
        db = AsyncMock()
        db.execute = AsyncMock(
            side_effect=[
                MagicMock(scalar_one_or_none=MagicMock(return_value=assignment)),
                MagicMock(scalar_one_or_none=MagicMock(return_value=spool)),
            ]
        )

        results = await on_print_complete(
            printer_id=1,
            data={"status": "completed"},
            printer_manager=pm,
            db=db,
            archive_id=None,
        )

        assert len(results) == 1
        assert results[0]["spool_id"] == 33

    @pytest.mark.asyncio
    async def test_snapshot_survives_mid_print_unlink(self):
        """Core bug scenario: snapshot provides spool_id after mid-print unlink.

        Simulates the #459 scenario: spool runs empty mid-print, on_ams_change
        deletes the SpoolAssignment, but the snapshot from print start still
        has the spool_id so usage is correctly attributed at print completion.
        """
        spool = _make_spool(id=8, label_weight=1000, weight_used=50)
        archive = MagicMock()
        archive.file_path = "archives/big_print.3mf"
        # Explicit numeric so the #1344 top-up branch doesn't trip a
        # MagicMock-vs-float comparison (untracked = grams - tracked).
        archive.filament_used_grams = 14.2

        # Session was created at print start WITH snapshot
        _active_sessions[1] = PrintSession(
            printer_id=1,
            print_name="Big Print",
            started_at=datetime.now(timezone.utc),
            tray_remain_start={(0, 0): 90},
            spool_assignments={(0, 0): 8},  # Snapshot from print start
        )

        pm = _make_printer_manager(
            _make_printer_state(
                [{"id": 0, "tray": [{"id": 0, "remain": 75}]}],
                tray_now=0,
            )
        )

        filament_usage = [{"slot_id": 1, "used_g": 14.2, "type": "PLA", "color": "#FF0000"}]

        # db: archive, queue_item(None), live assignment(None), spool,
        # then cost aggregation queries
        # NOTE: No assignment in db - it was deleted by on_ams_change mid-print!
        db = AsyncMock()
        db.get.return_value = archive
        db.execute = AsyncMock(
            side_effect=[
                # Journal load (m153) answers first — this print has no events.
                MagicMock(scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))),
                MagicMock(scalar_one_or_none=MagicMock(return_value=archive)),
                _no_queue_item(),
                MagicMock(scalar_one_or_none=MagicMock(return_value=None)),
                MagicMock(scalar_one_or_none=MagicMock(return_value=spool)),
                # Cost-update block re-selects the archive to mutate cost.
                MagicMock(scalar_one_or_none=MagicMock(return_value=archive)),
            ]
        )

        with (
            patch("backend.app.core.config.settings") as mock_settings,
            patch("backend.app.utils.threemf_tools.extract_filament_usage_from_3mf", return_value=filament_usage),
        ):
            mock_path = MagicMock()
            mock_path.exists.return_value = True
            mock_settings.base_dir.__truediv__ = MagicMock(return_value=mock_path)

            results = await on_print_complete(
                printer_id=1,
                data={"status": "completed"},
                printer_manager=pm,
                db=db,
                archive_id=100,
            )

        # Usage should be tracked despite assignment being deleted mid-print
        assert len(results) >= 1
        assert results[0]["spool_id"] == 8
        assert results[0]["weight_used"] == 14.2
        # Spool weight should be updated: 50 + 14.2 = 64.2
        assert spool.weight_used == 64.2


class TestSpoolColorToHex:
    """`_spool_color_to_hex` normalises Spool.rgba (RRGGBBAA, no #) to #RRGGBB."""

    def test_strips_alpha_and_adds_hash(self):
        assert _spool_color_to_hex("000000FF") == "#000000"
        assert _spool_color_to_hex("EC984CFF") == "#EC984C"

    def test_uppercases(self):
        assert _spool_color_to_hex("ec984cff") == "#EC984C"

    def test_accepts_six_char_value(self):
        """A value with no alpha is still valid."""
        assert _spool_color_to_hex("161616") == "#161616"

    def test_tolerates_leading_hash(self):
        assert _spool_color_to_hex("#000000FF") == "#000000"

    def test_none_and_too_short_return_none(self):
        """Missing / malformed colour falls back to the 3MF value."""
        assert _spool_color_to_hex(None) is None
        assert _spool_color_to_hex("") is None
        assert _spool_color_to_hex("FFF") is None


class TestArchiveColorsFromSpools:
    """`_archive_colors_from_spools` rebuilds an archive's filament_color from
    the inventory spools that fed the print (#1494). All-or-nothing: a partial
    match returns None so the 3MF colour is left intact."""

    def test_single_slot_matched(self):
        """The #1494 case: one used slot, matched to a #000000 spool."""
        usage = [{"slot_id": 1, "used_g": 15.9, "color": "#161616"}]
        results = [{"slot_id": 1, "color": "#000000"}]
        assert _archive_colors_from_spools(usage, results) == ["#000000"]

    def test_multi_slot_all_matched_keeps_slot_order(self):
        usage = [
            {"slot_id": 1, "used_g": 10.0, "color": "#111111"},
            {"slot_id": 2, "used_g": 20.0, "color": "#222222"},
        ]
        # results deliberately out of slot order — output must be slot-ordered
        results = [
            {"slot_id": 2, "color": "#00FF00"},
            {"slot_id": 1, "color": "#FF0000"},
        ]
        assert _archive_colors_from_spools(usage, results) == ["#FF0000", "#00FF00"]

    def test_duplicate_colors_deduplicated(self):
        """Two slots of the same spool colour collapse to one entry, as the
        3MF-derived path also de-duplicates."""
        usage = [
            {"slot_id": 1, "used_g": 10.0, "color": "#111111"},
            {"slot_id": 2, "used_g": 20.0, "color": "#222222"},
        ]
        results = [
            {"slot_id": 1, "color": "#000000"},
            {"slot_id": 2, "color": "#000000"},
        ]
        assert _archive_colors_from_spools(usage, results) == ["#000000"]

    def test_partial_match_falls_back_per_slot(self):
        """Slot 2 was used but never matched to a spool — keep its own 3MF colour
        (per-slot fallback) rather than dropping it or discarding the match."""
        usage = [
            {"slot_id": 1, "used_g": 10.0, "color": "#111111"},
            {"slot_id": 2, "used_g": 20.0, "color": "#222222"},
        ]
        results = [{"slot_id": 1, "color": "#000000"}]
        assert _archive_colors_from_spools(usage, results) == ["#000000", "#222222"]

    def test_matched_spool_without_color_falls_back_to_3mf(self):
        """A spool with no rgba (color None) does not count as matched — the slot
        keeps its 3MF colour."""
        usage = [{"slot_id": 1, "used_g": 15.0, "color": "#161616"}]
        results = [{"slot_id": 1, "color": None}]
        assert _archive_colors_from_spools(usage, results) == ["#161616"]

    def test_unused_slot_not_required(self):
        """A slot with zero usage need not be matched."""
        usage = [
            {"slot_id": 1, "used_g": 15.0, "color": "#161616"},
            {"slot_id": 2, "used_g": 0.0, "color": "#888888"},
        ]
        results = [{"slot_id": 1, "color": "#000000"}]
        assert _archive_colors_from_spools(usage, results) == ["#000000"]

    def test_no_used_slots_returns_none(self):
        assert _archive_colors_from_spools([], []) is None

    def test_ams_fallback_results_excluded(self):
        """AMS remain%-delta fallback results carry slot_id=None and must not
        satisfy the match for a real 3MF slot — the slot keeps its 3MF colour
        rather than adopting the slot-less fallback colour."""
        usage = [{"slot_id": 1, "used_g": 15.0, "color": "#161616"}]
        results = [{"slot_id": None, "color": "#000000"}]
        assert _archive_colors_from_spools(usage, results) == ["#161616"]
