"""A print's weight in the archive is the print's own, never the inventory's (owner 2026-12-12).

A stopped print weighs what its own file says it put through the nozzle up to where it stopped --
per slot along its G-code timeline, else by the print's progress -- whether any spool is charged
for it or not. The inventory writers then price their charges against that weight and never move
it; deleting a spool's usage history gives the spool its weight back and leaves the print alone.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import select

from backend.app.models.archive import PrintArchive
from backend.app.services import printed_weight
from backend.app.utils.tray_split import CompletionSnapshot

# Slot 1's filament (id 0) runs 0..100 mm over ten layers; slot 2 has no timeline at all.
TIMELINE = {1: {0: 10.0}, 5: {0: 50.0}, 10: {0: 100.0}}
USAGE = [{"slot_id": 1, "used_g": 60.0}, {"slot_id": 2, "used_g": 40.0}]


def _analysis(usage=USAGE, layers=TIMELINE):
    return SimpleNamespace(filament_usage=usage, layer_usage=layers)


async def _archive(db, *, grams=100.0, cost=2.0, file_path="archive/1/job.gcode.3mf", identity="run-1"):
    archive = PrintArchive(
        printer_id=None,
        filename="job.gcode.3mf",
        file_path=file_path,
        file_size=1,
        status="failed",
        filament_used_grams=grams,
        cost=cost,
        recovery_identity=identity,
    )
    db.add(archive)
    await db.commit()
    await db.refresh(archive)
    return archive


@pytest.fixture
def analysis(monkeypatch):
    found = {"value": _analysis()}

    async def fake(*_args, **_kwargs):
        return found["value"]

    monkeypatch.setattr("backend.app.services.print_file_analysis.get_print_file_analysis", fake)
    return found


async def _settle(archive, status="failed", **snapshot):
    return await printed_weight.settle_stopped_print(
        None, 1, archive.id, status=status, completion=CompletionSnapshot(**snapshot)
    )


class TestStoppedSlotGrams:
    def test_a_slot_on_its_timeline_and_one_by_the_progress(self):
        grams = printed_weight.stopped_slot_grams(
            USAGE, TIMELINE, CompletionSnapshot(layer_num=5, total_layers=10, progress=40.0)
        )
        # Slot 1 is half along its own timeline at layer 5; slot 2 has none, so 40 % of it.
        assert grams == {1: pytest.approx(30.0), 2: pytest.approx(16.0)}

    def test_without_a_layer_the_progress_sizes_every_slot(self):
        grams = printed_weight.stopped_slot_grams(USAGE, TIMELINE, CompletionSnapshot(progress=25.0))
        assert grams == {1: pytest.approx(15.0), 2: pytest.approx(10.0)}

    def test_the_captured_layer_stands_in_for_a_zeroed_one(self):
        grams = printed_weight.stopped_slot_grams(
            USAGE, TIMELINE, CompletionSnapshot(layer_num=0, captured_layer=5, captured_progress=40.0)
        )
        assert grams[1] == pytest.approx(30.0)

    def test_nothing_locates_the_stop(self):
        assert printed_weight.stopped_slot_grams(USAGE, TIMELINE, CompletionSnapshot()) is None

    def test_a_stop_before_the_first_layer_used_nothing(self):
        """Review r2 F2: the printer reported its plate, but no layer and no progress -- heating, levelling."""
        grams = printed_weight.stopped_slot_grams(USAGE, TIMELINE, CompletionSnapshot(total_layers=120))
        assert grams == {1: 0.0, 2: 0.0}

    @pytest.mark.parametrize(
        ("snapshot", "expected"),
        [
            (CompletionSnapshot(total_layers=120), 0.0),
            (CompletionSnapshot(total_layers=120, progress=12.0), 12.0),
            (CompletionSnapshot(total_layers=120, captured_progress=7.0), 7.0),
            # A layer the printer reported is no stop before the first one, even without a percentage.
            (CompletionSnapshot(total_layers=120, captured_layer=3), None),
            (CompletionSnapshot(total_layers=120, layer_num=1), None),
            # An end that carried no figures at all.
            (CompletionSnapshot(), None),
            # The model's percentage counts its start sequence: no layer yet is before the first one.
            (CompletionSnapshot(total_layers=120, progress=20.0, progress_counts_start=True), 0.0),
        ],
    )
    def test_stop_progress(self, snapshot, expected):
        assert printed_weight.stop_progress(snapshot) == expected

    @pytest.mark.parametrize("layers", [None, {}], ids=["no timeline", "an empty timeline"])
    def test_a_layer_with_no_progress_is_placed_only_by_the_timeline(self, layers):
        """Review r6: a cancel on layer 1 whose percent is still 0, and a timeline that did not read --
        nothing says how far each slot got; never a guess of 0 g."""
        snapshot = CompletionSnapshot(layer_num=1, total_layers=10)
        assert printed_weight.stopped_slot_grams(USAGE, layers, snapshot) is None
        grams = printed_weight.stopped_slot_grams(USAGE, TIMELINE, snapshot)
        assert grams[1] == pytest.approx(6.0)

    def test_a_timeline_that_fails_at_the_layer_places_nothing(self, monkeypatch):
        def broken(*_args):
            raise ValueError("unreadable")

        monkeypatch.setattr(printed_weight, "partial_slot_grams", broken)
        snapshot = CompletionSnapshot(layer_num=1, total_layers=10)
        assert printed_weight.stopped_slot_grams(USAGE, TIMELINE, snapshot) is None

    def test_a_slot_listed_twice_counts_its_first_listing(self):
        usage = [{"slot_id": 2, "used_g": 40.0}, {"slot_id": 2, "used_g": 90.0}]
        grams = printed_weight.stopped_slot_grams(usage, None, CompletionSnapshot(progress=50.0))
        assert grams == {2: pytest.approx(20.0)}


@pytest.mark.asyncio
class TestSettleStoppedPrint:
    async def test_the_print_weighs_its_own_grams_and_the_cost_follows(self, db_session, analysis):
        archive = await _archive(db_session)
        slots = await _settle(archive, layer_num=5, total_layers=10, progress=40.0)
        await db_session.refresh(archive)
        assert slots == {1: pytest.approx(30.0), 2: pytest.approx(16.0)}
        assert archive.filament_used_grams == pytest.approx(46.0)
        assert archive.cost == pytest.approx(0.92)

    async def test_unreadable_slots_take_the_progress_of_the_estimate(self, db_session, analysis):
        analysis["value"] = None
        archive = await _archive(db_session)
        assert await _settle(archive, progress=30.0) is None
        await db_session.refresh(archive)
        assert archive.filament_used_grams == pytest.approx(30.0)

    async def test_nothing_known_about_the_stop_leaves_the_weight(self, db_session, analysis):
        archive = await _archive(db_session)
        assert await _settle(archive) is None
        await db_session.refresh(archive)
        assert archive.filament_used_grams == pytest.approx(100.0)
        assert archive.cost == pytest.approx(2.0)

    async def test_a_stop_nothing_locates_adds_nothing_to_its_printer(self, db_session, analysis, printer_factory):
        from backend.app.services import printer_counters

        printer = await printer_factory()
        analysis["value"] = None
        archive = await _archive(db_session)
        archive.printer_id = printer.id
        await db_session.commit()

        await printed_weight.settle_stopped_print(
            None, printer.id, archive.id, status="failed", completion=CompletionSnapshot(captured_layer=3)
        )

        assert await printer_counters.count_finished_print(db_session, archive.id, printer_id=printer.id) is False
        assert await printer_counters.counters_of(db_session, printer.id) == (0, 0.0)

    @pytest.mark.parametrize(
        ("file_path", "snapshot", "counted"),
        [
            ("", {}, False),
            ("archive/1/job.gcode.3mf", {}, False),
            ("", {"progress": 40.0}, True),
        ],
        ids=["no 3MF, no figures", "a 3MF that names no weight, no figures", "no 3MF, located"],
    )
    async def test_a_stop_without_a_file_figure_adds_nothing_unless_located(
        self, db_session, analysis, printer_factory, file_path, snapshot, counted
    ):
        """Review r4: with no file figure the booking may give the archive the inventory's measure,
        but a stop nothing locates adds nothing to its printer all the same."""
        from backend.app.services import printer_counters

        printer = await printer_factory()
        analysis["value"] = None
        archive = await _archive(db_session, grams=None, cost=None, file_path=file_path)
        archive.printer_id = printer.id
        await db_session.commit()

        await printed_weight.settle_stopped_print(
            None, printer.id, archive.id, status="failed", completion=CompletionSnapshot(**snapshot)
        )
        # The booking's tracked weight (the no-file rule), then the live end's count.
        await db_session.refresh(archive)
        archive.filament_used_grams = 10.0
        await db_session.commit()

        assert await printer_counters.count_finished_print(db_session, archive.id, printer_id=printer.id) is counted
        await db_session.commit()
        assert await printer_counters.counters_of(db_session, printer.id) == (0, 10.0 if counted else 0.0)

    async def test_a_layer_whose_timeline_does_not_read_is_passed_over(self, db_session, analysis, printer_factory):
        """Review r6: a stop with a layer but no progress, in a 3MF whose totals read and whose G-code
        timeline does not, keeps the plate's estimate (the booking then keeps it too) and adds nothing."""
        from backend.app.services import printer_counters
        from backend.app.services.usage_tracker import actual_filament_grams

        printer = await printer_factory()
        analysis["value"] = _analysis(layers=None)
        archive = await _archive(db_session)
        archive.printer_id = printer.id
        await db_session.commit()

        slots = await printed_weight.settle_stopped_print(
            None,
            printer.id,
            archive.id,
            status="cancelled",
            completion=CompletionSnapshot(layer_num=1, total_layers=10),
        )
        await db_session.refresh(archive)
        assert slots is None
        assert (archive.filament_used_grams, archive.cost, archive.stopped_progress) == (100.0, 2.0, None)
        # Spoolman's layer-ratio charge (10 % of each slot) does not replace the plate's weight.
        assert actual_filament_grams(10.0, archive.filament_used_grams, stopped_progress=None) == 100.0
        assert await printer_counters.count_finished_print(db_session, archive.id, printer_id=printer.id) is False
        assert await printer_counters.counters_of(db_session, printer.id) == (0, 0.0)

    async def test_a_stop_before_the_first_layer_weighs_nothing(self, db_session, analysis):
        archive = await _archive(db_session)
        slots = await _settle(archive, status="cancelled", total_layers=120)
        await db_session.refresh(archive)
        assert slots == {1: 0.0, 2: 0.0}
        assert (archive.filament_used_grams, archive.cost, archive.stopped_progress) == (0.0, 0.0, 0.0)

    async def test_an_unreadable_file_of_a_stop_before_the_first_layer_weighs_nothing(self, db_session, analysis):
        analysis["value"] = None
        archive = await _archive(db_session)
        await _settle(archive, status="cancelled", total_layers=120)
        await db_session.refresh(archive)
        assert archive.filament_used_grams == 0.0

    async def test_a_stop_before_the_first_layer_without_its_file_weighs_nothing(self, db_session, analysis):
        """Review r3: no 3MF to weigh it by, and none needed -- the print used nothing."""
        archive = await _archive(db_session, grams=None, cost=None, file_path="")
        assert await _settle(archive, status="cancelled", total_layers=120) is None
        await db_session.refresh(archive)
        assert (archive.filament_used_grams, archive.stopped_progress) == (0.0, 0.0)

    async def test_a_stop_before_the_first_layer_whose_file_names_no_weight_weighs_nothing(self, db_session, analysis):
        analysis["value"] = None
        archive = await _archive(db_session, grams=None, cost=None)
        await _settle(archive, status="cancelled", total_layers=120)
        await db_session.refresh(archive)
        assert (archive.filament_used_grams, archive.stopped_progress) == (0.0, 0.0)

    async def test_a_second_settle_of_the_same_end_scales_nothing_again(self, db_session, analysis):
        analysis["value"] = None
        archive = await _archive(db_session)
        await _settle(archive, progress=30.0)
        await _settle(archive, progress=30.0)
        await db_session.refresh(archive)
        assert archive.filament_used_grams == pytest.approx(30.0)
        assert archive.cost == pytest.approx(0.6)

    @pytest.mark.parametrize("status", ["completed", "skipped", None])
    async def test_only_a_stopped_print_is_weighed_here(self, db_session, analysis, status):
        archive = await _archive(db_session)
        assert await _settle(archive, status=status, progress=40.0) is None
        await db_session.refresh(archive)
        assert archive.filament_used_grams == pytest.approx(100.0)

    async def test_an_archive_without_its_file_is_left_to_the_inventory_s_measure(self, db_session, analysis):
        archive = await _archive(db_session, file_path="")
        assert await _settle(archive, progress=40.0) is None
        await db_session.refresh(archive)
        assert archive.filament_used_grams == pytest.approx(100.0)
        # How far it got stays, for a file that lands later.
        assert archive.stopped_progress == pytest.approx(40.0)

    async def test_a_weighed_stop_keeps_how_far_it_got(self, db_session, analysis):
        archive = await _archive(db_session)
        await _settle(archive, layer_num=5, total_layers=10, progress=40.0)
        await db_session.refresh(archive)
        assert archive.stopped_progress == pytest.approx(40.0)

    async def test_another_run_s_archive_is_not_weighed(self, db_session, analysis):
        archive = await _archive(db_session)
        slots = await printed_weight.settle_stopped_print(
            None,
            1,
            archive.id,
            status="failed",
            completion=CompletionSnapshot(progress=40.0),
            expected_identity="another-run",
        )
        assert slots is None
        await db_session.refresh(archive)
        assert archive.filament_used_grams == pytest.approx(100.0)


class TestLateFileWeight:
    """A 3MF that lands after the end (review r1 F3): a stopped print weighs its share of the plate."""

    @pytest.mark.parametrize("status", ["completed", "printing"])
    def test_a_print_that_did_not_stop_takes_the_estimate(self, status):
        assert (
            printed_weight.late_file_weight(status=status, stopped_progress=None, estimate=120.0, current=0.0) == 120.0
        )

    def test_a_stopped_print_takes_its_share(self):
        weight = printed_weight.late_file_weight(status="failed", stopped_progress=25.0, estimate=120.0, current=8.0)
        assert weight == pytest.approx(30.0)

    @pytest.mark.parametrize(("progress", "estimate"), [(None, 120.0), (25.0, None), (25.0, 0.0)])
    def test_a_stop_nothing_locates_keeps_its_weight(self, progress, estimate):
        weight = printed_weight.late_file_weight(
            status="cancelled", stopped_progress=progress, estimate=estimate, current=8.0
        )
        assert weight == 8.0


def _plate_3mf(weight: float) -> bytes:
    import io
    import zipfile

    slice_info = (
        f'<config><plate><metadata key="index" value="1"/><metadata key="weight" value="{weight}"/></plate></config>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("Metadata/slice_info.config", slice_info)
    return buf.getvalue()


@pytest.mark.asyncio
class TestAttachAfterTheEnd:
    async def _late(self, db, printer_id: int, *, status: str, stopped_progress: float | None, grams: float):
        from backend.app.services import printer_counters

        archive = PrintArchive(
            printer_id=printer_id,
            filename="late.3mf",
            print_name="Late",
            file_path="",
            file_size=0,
            status=status,
            plate_index=1,
            filament_used_grams=grams,
            stopped_progress=stopped_progress,
            extra_data={"no_3mf_available": True},
        )
        db.add(archive)
        await db.commit()
        await printer_counters.count_finished_print(db, archive.id, printer_id=printer_id)
        await db.commit()
        return archive.id

    async def _attach(self, db, archive_id: int, tmp_path, weight: float) -> PrintArchive:
        from backend.app.services.archive import ArchiveService

        f = tmp_path / "late.gcode.3mf"
        f.write_bytes(_plate_3mf(weight))
        assert await ArchiveService(db).attach_3mf_to_archive(archive_id, f)
        return await db.scalar(
            select(PrintArchive).where(PrintArchive.id == archive_id).execution_options(populate_existing=True)
        )

    async def _grams_total(self, db, printer_id: int) -> float:
        from backend.app.models.printer import Printer

        return await db.scalar(
            select(Printer.filament_grams_total)
            .where(Printer.id == printer_id)
            .execution_options(populate_existing=True)
        )

    async def test_a_completed_print_counted_without_its_file_follows_it(self, db_session, tmp_path, printer_factory):
        printer = await printer_factory()
        archive_id = await self._late(db_session, printer.id, status="completed", stopped_progress=None, grams=0.0)

        archive = await self._attach(db_session, archive_id, tmp_path, 120.0)

        assert archive.filament_used_grams == pytest.approx(120.0)
        assert await self._grams_total(db_session, printer.id) == pytest.approx(120.0)

    async def test_a_stopped_print_takes_the_share_its_end_reached(self, db_session, tmp_path, printer_factory):
        printer = await printer_factory()
        archive_id = await self._late(db_session, printer.id, status="failed", stopped_progress=25.0, grams=0.0)

        archive = await self._attach(db_session, archive_id, tmp_path, 120.0)

        assert archive.filament_used_grams == pytest.approx(30.0)
        assert await self._grams_total(db_session, printer.id) == pytest.approx(30.0)

    async def test_a_stop_nothing_locates_keeps_what_it_weighed(self, db_session, tmp_path, printer_factory):
        printer = await printer_factory()
        archive_id = await self._late(db_session, printer.id, status="cancelled", stopped_progress=None, grams=8.0)

        archive = await self._attach(db_session, archive_id, tmp_path, 120.0)

        assert archive.filament_used_grams == pytest.approx(8.0)
        assert await self._grams_total(db_session, printer.id) == pytest.approx(8.0)
