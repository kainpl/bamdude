"""A print's live end counts it on its printer, once its filament is booked (N47).

Driven through the real completion callback (the swap terminal rig): the archive closes, a stopped
print is weighed (``printed_weight``), the usage booking runs, then
``printer_counters.count_finished_print`` adds the print and its grams. A second end of the same
print -- the reconcile after the live end -- adds nothing.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.app.models.archive import PrintArchive
from backend.app.models.printer import Printer
from backend.app.services import printer_counters
from backend.app.utils.tray_split import TERMINAL_LAYER_NUM, TERMINAL_PROGRESS, TERMINAL_TOTAL_LAYERS
from backend.tests.integration.swap_terminal_support import an_execution, complete, make_rig  # noqa: F401

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


async def _grams(rig, archive_id: int, grams: float) -> None:
    async with rig.db() as db:
        (await db.get(PrintArchive, archive_id)).filament_used_grams = grams
        await db.commit()


async def _counters(rig) -> tuple[int, float]:
    async with rig.db() as db:
        printer = await db.get(Printer, rig.printer_id)
        return printer.print_count, printer.filament_grams_total


async def test_a_completed_print_is_counted_at_its_live_end_and_only_once(make_rig):
    rig = await make_rig(require_plate_clear=False, swap_mode=False)
    archive_id, _ = await an_execution(rig, fact=False)
    await _grams(rig, archive_id, 33.0)

    await complete(rig)

    assert await _counters(rig) == (1, pytest.approx(33.0))
    async with rig.db() as db:
        assert (await db.get(PrintArchive, archive_id)).printer_counted is True
        # Another end of the same print (the reconcile, a repeated completion) counts nothing.
        assert await printer_counters.count_finished_print(db, archive_id, printer_id=rig.printer_id) is False
        await db.commit()
    assert await _counters(rig) == (1, pytest.approx(33.0))


async def test_a_failed_print_adds_its_grams_at_its_live_end(make_rig):
    rig = await make_rig(require_plate_clear=False, swap_mode=False)
    archive_id, _ = await an_execution(rig, fact=False)
    await _grams(rig, archive_id, 10.0)

    await complete(rig, {"status": "failed", "subtask_id": "81", TERMINAL_TOTAL_LAYERS: 10, TERMINAL_PROGRESS: 50})

    # Its file unreadable here: half the plate's estimate, by the progress.
    assert await _counters(rig) == (0, pytest.approx(5.0))


async def test_a_failed_end_that_carried_no_figures_adds_nothing(make_rig):
    """Nothing says where it stopped: its weight is the plate's estimate, not what it used."""
    rig = await make_rig(require_plate_clear=False, swap_mode=False)
    archive_id, _ = await an_execution(rig, fact=False)
    await _grams(rig, archive_id, 8.5)

    await complete(rig, {"status": "failed", "subtask_id": "81"})

    async with rig.db() as db:
        assert (await db.get(PrintArchive, archive_id)).filament_used_grams == pytest.approx(8.5)
    assert await _counters(rig) == (0, 0.0)


async def test_a_failed_print_with_no_spool_weighs_and_counts_its_own_grams(make_rig, monkeypatch):
    """No spool in the inventory for any slot: the print still weighs what its file says it used up to
    where it stopped, and that is what the archive and the printer's counters get (owner 2026-12-12)."""

    async def analysis(*_args, **_kwargs):
        return SimpleNamespace(
            filament_usage=[{"slot_id": 1, "used_g": 60.0}, {"slot_id": 2, "used_g": 40.0}],
            layer_usage={1: {0: 10.0}, 5: {0: 50.0}, 10: {0: 100.0}},
        )

    monkeypatch.setattr("backend.app.services.print_file_analysis.get_print_file_analysis", analysis)
    rig = await make_rig(require_plate_clear=False, swap_mode=False)
    archive_id, _ = await an_execution(rig, fact=False)
    await _grams(rig, archive_id, 100.0)

    await complete(
        rig,
        {
            "status": "failed",
            "subtask_id": "81",
            TERMINAL_LAYER_NUM: 5,
            TERMINAL_TOTAL_LAYERS: 10,
            TERMINAL_PROGRESS: 40,
        },
    )

    # Slot 1 half along its own timeline (30 g), slot 2 by the progress (16 g).
    async with rig.db() as db:
        assert (await db.get(PrintArchive, archive_id)).filament_used_grams == pytest.approx(46.0)
    assert await _counters(rig) == (0, pytest.approx(46.0))


async def test_a_print_cancelled_before_its_first_layer_weighs_and_adds_nothing(make_rig):
    """Review r2 F2: cancelled while heating -- layer 0 of 120, 0 %, nothing captured. The archive,
    the counters and the notice read one weighing: 0 g."""
    import backend.app.main as main

    rig = await make_rig(require_plate_clear=False, swap_mode=False)
    archive_id, _ = await an_execution(rig, fact=False)
    async with rig.db() as db:
        archive = await db.get(PrintArchive, archive_id)
        archive.filament_used_grams = 300.0
        archive.extra_data = {
            **(archive.extra_data or {}),
            "filament_slots": [{"slot_id": 1, "used_g": 200.0}, {"slot_id": 2, "used_g": 100.0}],
        }
        await db.commit()

    await complete(
        rig,
        {
            "status": "cancelled",
            "subtask_id": "81",
            TERMINAL_LAYER_NUM: 0,
            TERMINAL_TOTAL_LAYERS: 120,
            TERMINAL_PROGRESS: 0,
            "progress": 0,
        },
    )

    async with rig.db() as db:
        assert (await db.get(PrintArchive, archive_id)).filament_used_grams == 0.0
    assert await _counters(rig) == (0, 0.0)
    data = main.notification_service.on_print_complete.await_args.kwargs["archive_data"]
    assert not data["actual_filament_grams"]
    assert [slot["used_g"] for slot in data["filament_slots"]] == [0.0, 0.0]
