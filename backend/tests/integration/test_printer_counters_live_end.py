"""A print's live end counts it on its printer, once its filament is booked (N47).

Driven through the real completion callback (the swap terminal rig): the archive closes, the usage
booking runs, then ``printer_counters.count_finished_print`` adds the print and its grams. A second
end of the same print -- the reconcile after the live end -- adds nothing.
"""

from __future__ import annotations

import pytest

from backend.app.models.archive import PrintArchive
from backend.app.models.printer import Printer
from backend.app.services import printer_counters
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
    await _grams(rig, archive_id, 8.5)

    await complete(rig, {"status": "failed", "subtask_id": "81"})

    assert await _counters(rig) == (0, pytest.approx(8.5))
