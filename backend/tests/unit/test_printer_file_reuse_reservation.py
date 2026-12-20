"""A name a dispatch reserved for its reuse step is the next print's file to every door (spec §5.2).

The reservation is a registry of its own: the file guard refuses the name to every other archive
(one file and the bulk card clear alike), the post-print cleanup leaves it alone, and no start is
ever adopted from it.
"""

from types import SimpleNamespace

import pytest

from backend.app import main
from backend.app.services import printer_deletion, printer_file_guard as guard, printer_file_reuse as reuse


@pytest.fixture(autouse=True)
def _clean_registry():
    reuse._reservations.clear()
    yield
    reuse._reservations.clear()


@pytest.fixture
def fresh_idle(monkeypatch):
    state = SimpleNamespace(connected=True, state="IDLE", gcode_file=None, subtask_name=None)
    monkeypatch.setattr(guard.printer_manager, "peek_status", lambda _: (state, 1.0, False))
    monkeypatch.setattr(main, "expected_print_archive", lambda *_a, **_k: None)
    monkeypatch.setattr(main, "printer_has_expected_print", lambda *_a, **_k: False)
    return state


def test_a_reserved_name_is_refused_to_another_archive_and_allowed_to_its_own(fresh_idle):
    reuse.reserve(1, "Cube.3mf", 42)
    assert guard.file_refusal(1, "/Cube.3mf") == guard.EXPECTED_PRINT
    assert guard.file_refusal(1, "/cache/Cube.3mf", own_archive_id=42) is None
    assert guard.file_refusal(1, "/cache/Cube.3mf", own_archive_id=7) == guard.EXPECTED_PRINT
    assert guard.file_refusal(2, "/Cube.3mf") is None


def test_a_card_clear_waits_for_a_reservation(fresh_idle):
    assert guard.wide_refusal(1) is None
    reuse.reserve(1, "Cube.3mf", 42)
    assert guard.wide_refusal(1) == guard.EXPECTED_PRINT


def test_the_cleanup_sees_the_reservation(monkeypatch):
    monkeypatch.setattr(main, "expected_print_archive", lambda *_a, **_k: None)
    reuse.reserve(1, "Cube.3mf", 42)
    assert main.is_expected_print_file(1, "/Cube.3mf")
    assert main.is_expected_print_file(1, "/cache/Cube.gcode.3mf")
    assert not main.is_expected_print_file(1, "/Other.3mf")


def test_release_takes_only_its_own_entry():
    reuse.reserve(1, "Cube.3mf", 42)
    reuse.release(1, "Cube.3mf", 7)
    assert reuse.reserved_archive(1, "/Cube.3mf") == 42
    reuse.release(1, "Cube.3mf", 42)
    assert reuse.reserved_archive(1, "/Cube.3mf") is None
    assert not reuse.has_reservation(1)


def test_a_deleted_printers_reservations_locks_and_sweeps_do_not_pass_on():
    for name in ("_reservations", "_locks", "_idle_tasks"):
        assert ("backend.app.services.printer_file_reuse", name) in printer_deletion._ID_KEYED
