"""A print's whole cost: filament, energy and wear, as much of it as is known (spec archive-total-cost).

The archive shows one figure instead of three and sorts its «cost» by it, so the sum, its «≈» mark
and the SQL the sort runs are one module's.
"""

from datetime import datetime

import pytest

from backend.app.api.routes.archives import archive_to_response
from backend.app.models.archive import PrintArchive
from backend.app.services.archive_total_cost import total_cost, total_cost_is_estimate


def _archive(**kwargs) -> PrintArchive:
    defaults = {
        "id": 1,
        "filename": "part.3mf",
        "file_path": "",
        "file_size": 0,
        "status": "completed",
        "quantity": 1,
        "defective_count": 0,
        "is_favorite": False,
        "created_at": datetime(2026, 12, 21, 12, 0),
    }
    return PrintArchive(**{**defaults, **kwargs})


# --- the sum ------------------------------------------------------------------------------------


def test_the_total_adds_every_known_part():
    assert total_cost(2.5, 1.25, 0.75) == pytest.approx(4.5)


def test_a_missing_part_is_left_out_not_counted_as_zero_or_blocking():
    assert total_cost(2.5, None, 0.75) == pytest.approx(3.25)
    assert total_cost(None, 1.0, None) == pytest.approx(1.0)


def test_no_part_is_no_total_never_zero():
    assert total_cost(None, None, None) is None


def test_a_real_zero_is_a_total():
    assert total_cost(0.0, None, None) == 0.0


def test_the_total_is_rounded_to_cents():
    assert total_cost(0.1, 0.2, None) == 0.3


# --- the «≈» mark -------------------------------------------------------------------------------


def _estimate(**kwargs) -> bool:
    args = {
        "total": 3.0,
        "status": "completed",
        "cost_is_full_print": False,
        "energy_status": "measured",
        "wear_pending": False,
    }
    return total_cost_is_estimate(**{**args, **kwargs})


def test_a_measured_finished_print_is_exact():
    assert _estimate() is False


def test_a_running_print_is_an_estimate():
    assert _estimate(status="printing") is True


def test_a_full_plate_filament_figure_is_an_estimate():
    assert _estimate(cost_is_full_print=True) is True


@pytest.mark.parametrize("status", ["estimated", "approximate", "unavailable"])
def test_an_inexact_or_unknown_energy_is_an_estimate(status):
    assert _estimate(energy_status=status) is True


def test_no_energy_at_all_is_no_reason_for_the_mark():
    # A printer without a plug: there is no part to wait for.
    assert _estimate(energy_status=None) is False


def test_wear_still_being_written_is_an_estimate():
    # After a measured end the printer's share is stamped and the accessories' and parts' rows
    # follow: until they are written the wear (and so the total) is not what the print will cost.
    assert _estimate(wear_pending=True) is True


def test_no_total_carries_no_mark():
    assert _estimate(total=None, status="printing", energy_status="unavailable") is False


# --- the archive's answer -----------------------------------------------------------------------


def test_the_answer_carries_the_total_and_its_mark():
    data = archive_to_response(_archive(cost=2.0, energy_kwh=0.5, energy_cost=1.0, wear_cost=0.5))

    assert data["total_cost"] == pytest.approx(3.5)
    assert data["total_cost_is_estimate"] is False


def test_the_answer_marks_a_running_print():
    data = archive_to_response(_archive(status="printing", cost=2.0))

    assert data["total_cost"] == pytest.approx(2.0)
    assert data["total_cost_is_estimate"] is True


def test_the_answer_marks_a_full_plate_figure():
    data = archive_to_response(_archive(status="stopped", cost=2.0), cost_is_full_print=True)

    assert data["total_cost_is_estimate"] is True


def test_the_answer_marks_an_unavailable_energy():
    extra = {"energy_provenance": {"version": 1, "kind": "unavailable", "unavailable_reason": "end_not_read"}}
    data = archive_to_response(_archive(cost=2.0, extra_data=extra))

    assert data["total_cost"] == pytest.approx(2.0)
    assert data["total_cost_is_estimate"] is True


def test_the_answer_marks_wear_whose_rows_are_not_written_yet():
    pending = archive_to_response(_archive(cost=2.0, wear_cost=0.5, wear_stamped=True, wear_rows_done=False))
    written = archive_to_response(_archive(cost=2.0, wear_cost=0.75, wear_stamped=True, wear_rows_done=True))

    assert pending["total_cost_is_estimate"] is True
    assert written["total_cost_is_estimate"] is False


def test_mcp_print_rows_carry_the_screens_total():
    # MCP reports reuse the screens' arithmetic: the same rounded sum, never a float of its own.
    from backend.app.services.mcp_reads.prints import print_row

    archive = _archive(cost=0.1, energy_cost=0.2, wear_cost=0.004)
    row = print_row(archive, printer_name=None, order=None, customer=None, product_id=None, user_name=None)

    assert row["total_cost"] == archive_to_response(archive)["total_cost"] == 0.3


def test_the_answer_without_any_money_has_no_total():
    data = archive_to_response(_archive())

    assert data["total_cost"] is None
    assert data["total_cost_is_estimate"] is False
