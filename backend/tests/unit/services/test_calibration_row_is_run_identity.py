"""A calibration print's archive row is the run's identity, not an archive entry.

Spec: vault ``60-specs/calibration-print-not-an-archive-entry-spec`` (agreed r4). The
rule has one home, ``services/archive_listing``; the run binding carries the fact so
the hot layer / state handlers can ask it without the database.
"""

from __future__ import annotations

import inspect
from types import SimpleNamespace

import pytest

from backend.app.services import archive_listing
from backend.app.services.print_run_binding import (
    PrintRunBinding,
    bind_prepared_print_run,
    bind_print_run,
    discard_print_run,
)


def test_a_calibration_row_is_not_listed():
    assert archive_listing.is_listed(SimpleNamespace(is_calibration=False)) is True
    assert archive_listing.is_listed(SimpleNamespace(is_calibration=True)) is False
    assert archive_listing.is_listed(None) is False


def test_the_clause_and_the_column():
    from backend.app.models.archive import PrintArchive

    assert str(archive_listing.listed_archive_clause()) == str(PrintArchive.is_calibration.is_(False))
    assert archive_listing.unlisted_column() is PrintArchive.is_calibration


def test_a_run_answers_from_its_binding_and_none_without_one():
    assert archive_listing.run_is_listed(None) is None
    assert archive_listing.run_is_listed(PrintRunBinding(printer_id=1, archive_id=2, listed=False)) is False
    assert archive_listing.run_is_listed(PrintRunBinding(printer_id=1, archive_id=2)) is True


@pytest.mark.parametrize("bind", [bind_print_run, bind_prepared_print_run])
def test_every_bind_must_say_whether_the_run_is_listed(bind):
    """Required, with no default — a new bind site cannot forget it (consilium N4, R3-5)."""
    parameter = inspect.signature(bind).parameters["listed"]
    assert parameter.default is inspect.Parameter.empty


@pytest.mark.parametrize("calibration", [False, True])
def test_the_bind_choke_point_derives_the_fact_from_the_row(monkeypatch, calibration):
    """``_bind_print_file_analysis_context`` — the one point for own, external, adopted and
    recovered starts — binds what the row says."""
    from backend.app import main
    from backend.app.services import print_file_analysis
    from backend.app.services.print_run_binding import current_print_run
    from backend.app.services.printer_manager import PrinterManager

    monkeypatch.setattr(main, "printer_manager", PrinterManager())
    monkeypatch.setattr(print_file_analysis, "bind_print_file_analysis", lambda *args, **kwargs: None)
    archive = SimpleNamespace(
        id=77, subtask_id=None, recovery_identity=None, file_path=None, plate_index=None, is_calibration=calibration
    )
    try:
        main._bind_print_file_analysis_context(9, archive)
        assert archive_listing.run_is_listed(current_print_run(main.printer_manager, 9)) is (not calibration)
    finally:
        discard_print_run(main.printer_manager, 9, archive.id)


def test_a_repeated_bind_of_the_same_run_keeps_the_fact():
    from backend.app.services.printer_manager import PrinterManager

    manager = PrinterManager()
    first = bind_print_run(manager, printer_id=5, archive_id=6, listed=False)
    again = bind_print_run(manager, printer_id=5, archive_id=6, observed_subtask_id="12", listed=False)
    assert again.sequence == first.sequence and again.listed is False


def test_dispatch_binds_with_the_rows_fact():
    """Both dispatch branches pass the row's fact to ``bind_prepared_print_run``."""
    from backend.app.services import background_dispatch

    source = inspect.getsource(background_dispatch)
    assert source.count("listed=archive_listing.is_listed(archive)") == 2
