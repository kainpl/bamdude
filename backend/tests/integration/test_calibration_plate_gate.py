"""The clear-plate gate after a calibration print: «plate clear» only.

Step 5 of vault ``60-specs/calibration-print-not-an-archive-entry-spec`` (agreed r4): the gate
stays (the calibration lines are on the plate), but Repeat is refused by the one rule
(``print_execution``) every projection and door asks, and no defects are written to the row.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.app.services import print_execution


def _row(**over):
    base = {"error_code": None, "returned_receipt_identity": None, "is_calibration": False, "archive_id": 7}
    return SimpleNamespace(**{**base, **over})


def test_a_calibration_row_is_not_repeatable():
    assert print_execution.repeat_refusal_code(_row()) is None
    assert print_execution.repeat_refusal_code(_row(is_calibration=True)) == "calibration_not_repeatable"
    with pytest.raises(print_execution.CalibrationRepeat) as refused:
        print_execution._require_repeatable_row(_row(is_calibration=True))
    assert refused.value.http_status == 409 and refused.value.archive_id == 7


def test_the_projections_ask_the_same_rule():
    """``repeatable_predicate`` feeds the socket / Telegram projection and both printer-status readers."""
    assert "is_calibration" in str(print_execution.repeatable_predicate())


def test_the_refusal_is_worded_in_both_languages():
    import json
    from pathlib import Path

    data = Path(__file__).resolve().parents[2] / "app" / "data"
    for lang in ("en", "uk"):
        catalog = json.loads((data / f"filament_routing_{lang}.json").read_text(encoding="utf-8"))
        assert catalog.get("calibration_not_repeatable"), lang


@pytest.mark.asyncio
@pytest.mark.integration
async def test_no_defects_are_written_to_a_calibration_row(db_session, archive_factory, printer_factory):
    from backend.app.services.archive_defects import DefectsWrite, record_defects

    printer = await printer_factory()
    archive = await archive_factory(printer.id, is_calibration=True, quantity=1)

    result = await record_defects(db_session, archive, DefectsWrite(parts=(), flat=1))
    await db_session.refresh(archive)
    assert result.defective_count == 0
    assert int(archive.defective_count or 0) == 0
    assert archive.outcome_checked_at is None
