"""Wear = the printer's counter hours of a print, as depreciation or at the flat rate; no figure is None, never 0."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from backend.app.models.archive import PrintArchive
from backend.app.services import wear_cost
from backend.app.services.wear_cost import (
    LEGACY_START_KEY,
    carry_restored,
    measured_seconds,
    note_start,
    stamp_measured_end,
    wear_for,
)

START = datetime(2026, 11, 1, 10, 0, 0)
HOUR = 3600


@dataclass
class _Valuation:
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


class _Result:
    def __init__(self, row=None, rows=()):
        self._row, self._rows = row, list(rows)

    def one_or_none(self):
        return self._row

    def scalars(self):
        return iter(self._rows)


class _Db:
    """What the writer asks of its session: the printer's counter and rate, and its valuations."""

    def __init__(self, rate, *, runtime=HOUR, valuations=(), printer=True):
        self.rate, self.runtime, self.valuations, self.printer = rate, runtime, list(valuations), printer
        self.reads: list[str] = []

    async def execute(self, statement):
        if "asset_valuations" in str(statement):
            self.reads.append("valuations")
            return _Result(rows=self.valuations)
        self.reads.append("printer")
        row = SimpleNamespace(runtime_seconds=self.runtime, wear_cost_per_hour=self.rate) if self.printer else None
        return _Result(row=row)

    async def scalar(self, _statement):
        self.reads.append("runtime")
        return self.runtime


def _archive(**values) -> PrintArchive:
    defaults = {
        "filename": "f",
        "file_path": "",
        "file_size": 0,
        "printer_id": 1,
        "started_at": START,
        "wear_runtime_start": 0,
    }
    return PrintArchive(**{**defaults, **values})


async def _stamp(archive, rate=None, *, printer_id=1, holds=True, db=None, wall_seconds=2 * HOUR, **db_values):
    return await stamp_measured_end(
        db or _Db(rate, **db_values),
        archive,
        printer_id=printer_id,
        ended_at=archive.started_at + timedelta(seconds=wall_seconds) if archive.started_at else START,
        record_holds=lambda: holds,
    )


def test_an_hour_at_the_rate_is_the_rate():
    assert wear_for(3600, 2.5) == 2.5


def test_the_figure_is_proportional_and_rounded_to_three_decimals():
    assert wear_for(5400, 2.0) == 3.0
    assert wear_for(1000, 1.5) == 0.417  # 0.41666…
    assert wear_for(1, 1.0) == 0.0  # 0.000277… rounds to nothing, and that is still a figure
    assert wear_cost.PRECISION == 3


@pytest.mark.parametrize("rate", [None, 0, 0.0, -1, "", "abc", float("nan"), float("inf"), True])
def test_no_rate_is_no_figure(rate):
    assert wear_for(3600, rate) is None


@pytest.mark.parametrize("seconds", [None, 0, -5, "", "abc", float("nan"), float("inf"), True])
def test_an_unknown_duration_is_no_figure(seconds):
    assert wear_for(seconds, 2.0) is None


def test_the_wall_time_is_measured_from_the_measured_start():
    archive = _archive()

    assert measured_seconds(archive, START + timedelta(minutes=30)) == 1800
    # A stored start is naive UTC, a fresh end is aware: the same instant either way.
    assert measured_seconds(archive, (START + timedelta(minutes=30)).replace(tzinfo=timezone.utc)) == 1800


def test_a_missing_or_reconstructed_start_is_no_duration():
    end = START + timedelta(hours=1)

    assert measured_seconds(_archive(started_at=None), end) is None
    assert measured_seconds(_archive(extra_data={"started_at_reconstructed": True}), end) is None
    assert measured_seconds(_archive(extra_data="not a dict"), end) is None
    assert measured_seconds(_archive(), None) is None
    assert measured_seconds(_archive(), START) is None  # an end that is not after the start
    assert measured_seconds(_archive(), START - timedelta(seconds=5)) is None


# -- the counter ---------------------------------------------------------------------------


async def test_the_hours_are_the_counter_delta_not_the_wall_time():
    # Two hours on the clock, one of them paused: the counter moved one hour.
    archive = _archive(wear_runtime_start=5 * HOUR)

    assert await _stamp(archive, 3.0, runtime=6 * HOUR, wall_seconds=2 * HOUR) == 3.0
    assert (archive.wear_cost, archive.wear_rate, archive.wear_hours) == (3.0, 3.0, 1.0)
    assert (archive.wear_depreciation, archive.wear_depreciation_hours) == (None, None)


async def test_a_print_without_a_counter_at_start_is_no_figure():
    archive = _archive(wear_runtime_start=None)
    db = _Db(3.0)

    assert await _stamp(archive, db=db) is None
    assert (archive.wear_cost, archive.wear_rate, db.reads) == (None, None, [])


@pytest.mark.parametrize("runtime", [0, -HOUR])
async def test_a_counter_that_did_not_move_is_no_figure(runtime):
    archive = _archive(wear_runtime_start=0)

    assert await _stamp(archive, 3.0, runtime=runtime) is None
    assert archive.wear_cost is None
    # The end was measured all the same: the record stands, with no hours (spec equipment-wear §5).
    assert (archive.wear_stamped, archive.wear_hours) == (True, None)


async def test_depreciation_and_flat_parts_are_written():
    # Ten hours of life at 1.0 per hour, one left at the start; a three-hour print, flat 0.5.
    archive = _archive(wear_runtime_start=9 * HOUR)
    db = _Db(0.5, runtime=12 * HOUR, valuations=[_Valuation(1, 0, 10, 10)])

    assert await _stamp(archive, db=db) == 2.0
    assert (archive.wear_cost, archive.wear_rate, archive.wear_hours) == (2.0, 0.5, 3.0)
    assert (archive.wear_depreciation, archive.wear_depreciation_hours) == (1.0, 1.0)


async def test_a_print_wholly_under_a_valuation_has_no_flat_rate():
    archive = _archive(wear_runtime_start=0)
    db = _Db(5.0, runtime=2 * HOUR, valuations=[_Valuation(1, 0, 6400, 6400)])

    assert await _stamp(archive, db=db) == 2.0
    assert (archive.wear_rate, archive.wear_depreciation) == (None, 2.0)


async def test_a_print_started_before_the_upgrade_keeps_the_wall_time():
    archive = _archive(wear_runtime_start=None, extra_data={LEGACY_START_KEY: True})

    assert await _stamp(archive, 3.0, wall_seconds=HOUR) == 3.0
    # Its hours are wall time, not the counter's: no `wear_hours`, so the archive keeps its old hint.
    assert (archive.wear_cost, archive.wear_rate, archive.wear_hours) == (3.0, 3.0, None)
    assert archive.wear_depreciation is None
    assert (archive.wear_printer_cost, archive.wear_stamped) == (3.0, True)


@pytest.mark.parametrize("values", [{"started_at": None}, {"extra_data": {"started_at_reconstructed": True}}])
async def test_an_unmeasured_start_is_no_figure_and_reads_nothing(values):
    archive = _archive(**values)
    db = _Db(2.0)

    assert await _stamp(archive, db=db) is None
    assert (archive.wear_cost, archive.wear_rate, db.reads) == (None, None, [])


async def test_the_marker_without_a_measured_start_is_no_figure():
    archive = _archive(wear_runtime_start=None, started_at=None, extra_data={LEGACY_START_KEY: True})

    assert await _stamp(archive, 3.0) is None


@pytest.mark.parametrize("rate", [None, 0, 0.0])
async def test_a_printer_without_a_rate_or_a_valuation_leaves_the_money_empty(rate):
    archive = _archive()

    assert await _stamp(archive, rate) is None
    assert (archive.wear_cost, archive.wear_printer_cost, archive.wear_rate) == (None, None, None)


async def test_stamp_records_hours_without_money():
    archive = _archive(wear_runtime_start=0)

    assert await _stamp(archive, None, runtime=1800) is None
    assert (archive.wear_stamped, archive.wear_hours) == (True, 0.5)
    assert (archive.wear_cost, archive.wear_printer_cost) == (None, None)


async def test_stamp_writes_both_columns():
    archive = _archive(wear_runtime_start=0)

    assert await _stamp(archive, 3.0, runtime=HOUR) == 3.0
    assert archive.wear_printer_cost == archive.wear_cost == 3.0
    assert archive.wear_stamped is True


async def test_second_stamp_writes_nothing():
    archive = _archive(wear_runtime_start=0)
    await _stamp(archive, None, runtime=HOUR)
    db = _Db(9.0, runtime=9 * HOUR)

    assert await _stamp(archive, db=db) is None
    assert (archive.wear_cost, archive.wear_hours, db.reads) == (None, 1.0, [])


async def test_a_printer_row_that_is_gone_is_no_figure():
    archive = _archive()

    assert await _stamp(archive, 2.0, printer=False) is None
    assert archive.wear_cost is None


async def test_a_printer_record_whose_life_ended_leaves_the_columns_empty():
    # The figures that were read may belong to the printer that took the deleted one's id.
    archive = _archive()

    assert await _stamp(archive, 2.0, holds=False) is None
    assert (archive.wear_cost, archive.wear_rate, archive.wear_hours) == (None, None, None)
    assert not archive.wear_stamped


async def test_the_life_is_asked_after_the_reads():
    archive = _archive()
    db = _Db(2.0)
    order = db.reads

    def holds():
        order.append("life")
        return True

    await stamp_measured_end(db, archive, printer_id=1, ended_at=START + timedelta(hours=1), record_holds=holds)
    assert order == ["printer", "valuations", "life"]


async def test_an_archive_of_another_printer_is_left_alone():
    archive = _archive(printer_id=2)

    assert await _stamp(archive, 2.0, printer_id=1) is None
    assert await _stamp(_archive(printer_id=None), 2.0, printer_id=1) is None
    assert (archive.wear_cost, archive.wear_rate) == (None, None)


async def test_a_figure_already_stamped_is_never_overwritten():
    archive = _archive()
    await _stamp(archive, 2.0)
    db = _Db(9.0, runtime=9 * HOUR)

    assert await _stamp(archive, db=db) is None  # nothing was written
    assert (archive.wear_cost, archive.wear_rate, db.reads) == (2.0, 2.0, [])


async def test_a_stamped_zero_is_a_figure_and_is_not_overwritten():
    archive = _archive()
    await _stamp(archive, 1.0, runtime=1)
    assert archive.wear_cost == 0.0

    await _stamp(archive, 100.0)
    assert (archive.wear_cost, archive.wear_rate) == (0.0, 1.0)


# -- the start note -----------------------------------------------------------------------


async def test_the_start_notes_the_printers_counter():
    archive = _archive(wear_runtime_start=None)

    await note_start(_Db(None, runtime=7 * HOUR), archive, printer_id=1)
    assert archive.wear_runtime_start == 7 * HOUR


async def test_the_observed_start_replaces_the_dispatch_note():
    # Our dispatch creates the archive as printing before the upload; the printer starts it later.
    archive = _archive(wear_runtime_start=5)

    await note_start(_Db(None, runtime=7 * HOUR), archive, printer_id=1, observed=True)
    assert archive.wear_runtime_start == 7 * HOUR


@pytest.mark.parametrize(
    "values",
    [
        {"wear_runtime_start": 5},
        {"wear_runtime_start": None, "printer_id": 2},
        {"wear_runtime_start": None, "extra_data": {"started_at_reconstructed": True}},
    ],
)
async def test_the_start_note_never_overwrites_nor_crosses_printers(values):
    archive = _archive(**values)
    before = archive.wear_runtime_start

    await note_start(_Db(None, runtime=7 * HOUR), archive, printer_id=1)
    assert archive.wear_runtime_start == before


# -- restore ------------------------------------------------------------------------------


def test_a_restored_pair_is_taken_as_recorded():
    archive = _archive()

    assert carry_restored(archive, {"wear_cost": 1.234, "wear_rate": 2.5}) is True
    assert (archive.wear_cost, archive.wear_rate) == (1.234, 2.5)


def test_carry_old_backup():
    archive = _archive()

    assert carry_restored(archive, {"wear_cost": 1.2, "wear_rate": 2}) is True
    assert archive.wear_printer_cost == archive.wear_cost == 1.2
    assert archive.wear_stamped is True


def test_carry_total_without_printer_part():
    archive = _archive()

    bundle = {"wear_cost": 0.4, "wear_printer_cost": None, "wear_rate": None, "wear_hours": 1.0}
    assert carry_restored(archive, bundle) is True
    assert (archive.wear_cost, archive.wear_printer_cost, archive.wear_hours) == (0.4, None, 1.0)
    assert archive.wear_stamped is True


def test_carry_new_bundle_with_both():
    archive = _archive()

    bundle = {
        "wear_cost": 3.0,
        "wear_printer_cost": 2.0,
        "wear_rate": None,
        "wear_hours": 3.0,
        "wear_depreciation": 1.5,
        "wear_depreciation_hours": 1.0,
    }
    assert carry_restored(archive, bundle) is True
    assert (archive.wear_cost, archive.wear_printer_cost, archive.wear_depreciation) == (3.0, 2.0, 1.5)


def test_carry_hours_without_money():
    archive = _archive()

    assert carry_restored(archive, {"wear_cost": None, "wear_printer_cost": None, "wear_hours": 0.5}) is True
    assert (archive.wear_stamped, archive.wear_hours, archive.wear_cost) == (True, 0.5, None)


def test_carry_nothing_writes_nothing():
    archive = _archive()

    assert carry_restored(archive, {"wear_cost": None, "wear_printer_cost": None}) is False
    assert not archive.wear_stamped


def test_a_restored_depreciation_bundle_is_taken_as_recorded():
    archive = _archive()

    bundle = {
        "wear_cost": 2.0,
        "wear_rate": None,
        "wear_hours": 3.0,
        "wear_depreciation": 1.5,
        "wear_depreciation_hours": 1.0,
    }
    assert carry_restored(archive, bundle) is True
    assert (archive.wear_cost, archive.wear_rate, archive.wear_hours) == (2.0, None, 3.0)
    assert (archive.wear_depreciation, archive.wear_depreciation_hours) == (1.5, 1.0)


async def test_a_restore_never_overwrites_a_local_figure():
    archive = _archive()
    await _stamp(archive, 2.0)

    assert carry_restored(archive, {"wear_cost": 9.0, "wear_rate": 9.0}) is False
    assert (archive.wear_cost, archive.wear_rate) == (2.0, 2.0)


async def test_carry_refuses_over_local_record():
    archive = _archive(wear_runtime_start=0)
    await _stamp(archive, None, runtime=HOUR)
    assert archive.wear_cost is None

    assert carry_restored(archive, {"wear_cost": 9.0, "wear_rate": 9.0}) is False
    assert (archive.wear_cost, archive.wear_hours) == (None, 1.0)


@pytest.mark.parametrize(
    ("cost", "rate"),
    [
        (None, 2.0),
        (1.0, None),
        (None, None),
        (1.0, 0),
        (-1.0, 2.0),
        ("1.0", 2.0),
        (1.0, "2.0"),
        (True, 2.0),
        (1.0, True),
        (float("nan"), 2.0),
        (float("inf"), 2.0),
        (1.0, float("nan")),
    ],
)
def test_a_restored_pair_is_one_bundle_or_nothing(cost, rate):
    archive = _archive()

    assert carry_restored(archive, {"wear_cost": cost, "wear_rate": rate}) is False
    assert (archive.wear_cost, archive.wear_rate) == (None, None)
    assert not archive.wear_stamped


@pytest.mark.parametrize(
    "bundle",
    [
        (1.0, None, 1.0, 2.0, 1.0),  # depreciation above the figure
        (1.0, None, 1.0, -0.5, 1.0),
        (1.0, None, -1.0, 0.5, 1.0),  # negative hours
        (1.0, None, 1.0, 0.5, float("nan")),
        (1.0, 2.0, "1", None, None),
    ],
)
def test_a_restored_depreciation_bundle_is_whole_or_nothing(bundle):
    archive = _archive()
    keys = ("wear_cost", "wear_rate", "wear_hours", "wear_depreciation", "wear_depreciation_hours")

    assert carry_restored(archive, dict(zip(keys, bundle, strict=True))) is False
    assert (archive.wear_cost, archive.wear_depreciation, archive.wear_hours) == (None, None, None)


@pytest.mark.parametrize(
    "bundle",
    [
        {"wear_cost": 1.0, "wear_printer_cost": 2.0, "wear_rate": 2.0},  # a printer part above the total
        {"wear_cost": None, "wear_printer_cost": 1.0, "wear_rate": 2.0},  # a printer part with no total
        {"wear_cost": 1.0, "wear_printer_cost": 1.0, "wear_rate": None},  # a printer part with no rate
        {"wear_cost": 1.0, "wear_printer_cost": None, "wear_rate": 2.0},  # a rate with no printer part
        {"wear_cost": -1.0, "wear_printer_cost": None},
    ],
)
def test_a_new_bundle_is_whole_or_nothing(bundle):
    archive = _archive()

    assert carry_restored(archive, bundle) is False
    assert (archive.wear_cost, archive.wear_printer_cost) == (None, None)
    assert not archive.wear_stamped
