"""The arithmetic of a printer's valuation and of a print's charge (spec printer-depreciation)."""

from dataclasses import dataclass

import pytest

from backend.app.services.printer_depreciation import Charge, charge, commissioning_values, standing_at

HOUR = 3600


@dataclass
class V:
    """A valuation row as the arithmetic reads it."""

    id: int
    runtime_anchor: int
    residual_value: float
    remaining_hours: float
    hours_at: float = 0.0

    # The stored row reads its anchor in counter hours and its life as ``remaining_life`` (m318).
    @property
    def anchor(self) -> float:
        return self.runtime_anchor / 3600

    @property
    def remaining_life(self) -> float:
        return self.remaining_hours


def test_new_printer_rate_is_price_over_life():
    assert commissioning_values(new_price=10000, full_life_hours=10000, worked_hours=0, paid_price=None) == (
        10000,
        10000,
    )


def test_used_printer_residual_is_proportional():
    residual, remaining = commissioning_values(
        new_price=10000, full_life_hours=10000, worked_hours=3600, paid_price=None
    )
    assert (residual, remaining) == (6400, 6400)
    assert standing_at(V(1, 0, residual, remaining), 0).rate == 1.0


def test_paid_price_replaces_the_proportional_residual():
    residual, remaining = commissioning_values(
        new_price=10000, full_life_hours=10000, worked_hours=3600, paid_price=5000
    )
    assert (residual, remaining) == (5000, 6400)
    assert standing_at(V(1, 0, residual, remaining), 0).rate == pytest.approx(0.78125)


def test_worked_beyond_life_is_fully_depreciated():
    residual, remaining = commissioning_values(
        new_price=10000, full_life_hours=10000, worked_hours=12000, paid_price=None
    )
    assert (residual, remaining) == (0, 0)
    standing = standing_at(V(1, 0, residual, remaining), 0)
    assert standing.fully_depreciated is True
    assert standing.rate == 0


def test_standing_moves_with_the_counter_only():
    v = V(1, 0, 6400, 6400)
    standing = standing_at(v, 400 * HOUR)
    assert standing.residual_now == 6000
    assert standing.remaining_hours_now == 6000
    assert standing.hours_since == 400
    assert standing.fully_depreciated is False
    past = standing_at(v, 7000 * HOUR)
    assert (past.residual_now, past.remaining_hours_now, past.fully_depreciated) == (0, 0, True)


def test_a_counter_below_the_anchor_counts_no_hours():
    standing = standing_at(V(1, 10 * HOUR, 6400, 6400), 0)
    assert (standing.hours_since, standing.residual_now) == (0, 6400)


def test_a_print_inside_one_valuation():
    v = V(1, 100 * HOUR, 6400, 6400)
    assert charge([v], runtime_start=100 * HOUR, runtime_end=102 * HOUR, flat_rate=5.0) == Charge(
        cost=2.0, hours=2.0, depreciation=2.0, depreciation_hours=2.0, flat_rate=None
    )


def test_a_print_crossing_zero_is_split():
    v = V(1, 0, 10, 10)  # 1.0 per hour, ten hours of life
    result = charge([v], runtime_start=9 * HOUR, runtime_end=12 * HOUR, flat_rate=0.5)
    assert result == Charge(cost=2.0, hours=3.0, depreciation=1.0, depreciation_hours=1.0, flat_rate=0.5)


def test_crossing_zero_without_a_flat_rate_charges_the_depreciation_only():
    v = V(1, 0, 10, 10)
    result = charge([v], runtime_start=9 * HOUR, runtime_end=12 * HOUR, flat_rate=None)
    assert result == Charge(cost=1.0, hours=3.0, depreciation=1.0, depreciation_hours=1.0, flat_rate=None)


def test_a_fully_depreciated_printer_charges_the_flat_rate():
    v = V(1, 0, 0, 0)
    result = charge([v], runtime_start=0, runtime_end=2 * HOUR, flat_rate=1.5)
    # Its basis is «without depreciation»: no depreciation part of 0 beside it.
    assert result == Charge(cost=3.0, hours=2.0, depreciation=None, depreciation_hours=None, flat_rate=1.5)


def test_a_valuation_worth_nothing_is_fully_depreciated():
    # A gift, or a paid price of 0: the printer has no value to spread, so the flat rate applies
    # for its whole life instead of switching wear off (final review, item 4).
    v = V(1, 0, 0, 1000)
    assert standing_at(v, HOUR).fully_depreciated
    assert standing_at(v, HOUR).remaining_hours_now == 0
    result = charge([v], runtime_start=0, runtime_end=2 * HOUR, flat_rate=1.5)
    assert result == Charge(cost=3.0, hours=2.0, depreciation=None, depreciation_hours=None, flat_rate=1.5)


def test_a_fully_depreciated_printer_without_a_flat_rate_charges_nothing():
    # The rate fell to 0 and the printer has no rate without depreciation: no figure, never a 0.
    assert charge([V(1, 0, 0, 0)], runtime_start=0, runtime_end=2 * HOUR, flat_rate=None) is None


def test_a_print_started_before_commissioning_is_split_at_the_anchor():
    v = V(1, 10 * HOUR, 6400, 6400)
    result = charge([v], runtime_start=9 * HOUR, runtime_end=11 * HOUR, flat_rate=3.0)
    assert result == Charge(cost=4.0, hours=2.0, depreciation=1.0, depreciation_hours=1.0, flat_rate=3.0)


def test_a_revaluation_mid_print_splits_between_records():
    first = V(1, 0, 1000, 1000)  # 1.0 per hour
    second = V(2, 11 * HOUR, 2000, 1000)  # 2.0 per hour
    result = charge([first, second], runtime_start=10 * HOUR, runtime_end=12 * HOUR, flat_rate=None)
    assert result == Charge(cost=3.0, hours=2.0, depreciation=3.0, depreciation_hours=2.0, flat_rate=None)


def test_no_valuation_is_the_flat_rate():
    assert charge([], runtime_start=0, runtime_end=2 * HOUR, flat_rate=1.5) == Charge(
        cost=3.0, hours=2.0, depreciation=None, depreciation_hours=None, flat_rate=1.5
    )


@pytest.mark.parametrize("flat_rate", [None, 0.0, -1.0, float("nan")])
def test_no_valuation_and_no_rate_is_no_charge(flat_rate):
    assert charge([], runtime_start=0, runtime_end=2 * HOUR, flat_rate=flat_rate) is None


@pytest.mark.parametrize("end", [5 * HOUR, 4 * HOUR])
def test_a_non_positive_delta_is_no_charge(end):
    assert charge([V(1, 0, 100, 100)], runtime_start=5 * HOUR, runtime_end=end, flat_rate=1.0) is None


def test_figures_are_rounded_to_three_decimals():
    v = V(1, 0, 1, 3)  # a third per hour
    result = charge([v], runtime_start=0, runtime_end=HOUR, flat_rate=None)
    assert result.cost == 0.333
    assert result.depreciation == 0.333
    assert result.hours == 1.0
