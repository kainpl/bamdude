"""The pure rules of a printer file record (spec reprint-from-printer-storage §2, §7).

The proof: a baseline taken once from our own upload, matched by the listing's size and minute;
the repair of a move left half-done; what a start supersedes; what proves an end.
"""

from datetime import datetime
from types import SimpleNamespace

import pytest

from backend.app.services.printer_file_reuse import (
    ENDED,
    PARKED,
    STAGED,
    STARTED,
    RepairDecision,
    end_is_proven,
    proof_holds,
    repair_decision,
    start_supersedes,
)

NOW = datetime(2026, 12, 1, 10, 5)


def rec(**values):
    base = {
        "path": "/A.3mf",
        "moving_to": None,
        "state": STAGED,
        "archive_id": 7,
        "proof_size": None,
        "proof_mtime": None,
        "proof_mtime_quality": None,
        "proof_void": False,
        "superseded": False,
        "person_closed": False,
    }
    base.update(values)
    return SimpleNamespace(**base)


def entry(size, mtime, quality):
    return {"size": size, "mtime": mtime, "mtime_quality": quality}


def test_proof_needs_size_and_mtime_of_one_quality():
    r = rec(proof_size=100, proof_mtime=NOW, proof_mtime_quality="year_inferred")
    assert proof_holds(r, entry(100, NOW, "year_inferred"))
    assert not proof_holds(r, entry(101, NOW, "year_inferred"))
    assert not proof_holds(r, entry(100, datetime(2026, 12, 1, 10, 6), "year_inferred"))
    assert not proof_holds(r, entry(100, NOW, "date_only"))
    assert not proof_holds(r, None)


def test_no_proof_without_a_baseline_or_once_void():
    assert not proof_holds(rec(), entry(100, NOW, "exact"))
    void = rec(proof_size=100, proof_mtime=NOW, proof_mtime_quality="exact", proof_void=True)
    assert not proof_holds(void, entry(100, NOW, "exact"))
    unknown = rec(proof_size=100, proof_mtime=NOW, proof_mtime_quality="unknown")
    assert not proof_holds(unknown, entry(100, NOW, "unknown"))
    date_only = rec(proof_size=100, proof_mtime=NOW, proof_mtime_quality="date_only")
    assert not proof_holds(date_only, entry(100, NOW, "date_only"))


@pytest.mark.parametrize(
    ("path", "moving_to", "state", "in_root", "in_cache", "expected"),
    [
        # A return (moving_to the root) that the listing finds only in /cache: it did not happen.
        ("/cache/A.3mf", "/A.3mf", PARKED, False, True, RepairDecision("/cache/A.3mf", PARKED, False, False)),
        # A park found in /cache: done, and outside the root a record is always parked.
        ("/A.3mf", "/cache/A.3mf", ENDED, False, True, RepairDecision("/cache/A.3mf", PARKED, False, False)),
        # A return found in the root: the file waits for a start that will never come.
        ("/cache/A.3mf", "/A.3mf", PARKED, True, False, RepairDecision("/A.3mf", STAGED, False, False)),
        # A park found still in the root: it did not happen; the state stays.
        ("/A.3mf", "/cache/A.3mf", ENDED, True, False, RepairDecision("/A.3mf", ENDED, False, False)),
        # Nowhere: the record goes.
        ("/cache/A.3mf", "/A.3mf", PARKED, False, False, RepairDecision(None, None, False, False)),
        # Both places after a park: the root keeps the record unproven, the /cache copy goes.
        ("/A.3mf", "/cache/A.3mf", ENDED, True, True, RepairDecision("/A.3mf", ENDED, True, True)),
        # Both places after a return: the root file is staged without proof, the /cache copy goes.
        ("/cache/A.3mf", "/A.3mf", PARKED, True, True, RepairDecision("/A.3mf", STAGED, True, True)),
    ],
)
def test_the_repair_table(path, moving_to, state, in_root, in_cache, expected):
    assert repair_decision(rec(path=path, moving_to=moving_to, state=state), in_root=in_root, in_cache=in_cache) == (
        expected
    )


def test_a_resume_of_the_same_file_supersedes_nothing():
    r = rec(state=STARTED, path="/Cube.3mf", archive_id=7)
    assert not start_supersedes(r, started_archive_id=9, gcode_file="/Cube.3mf", subtask_name="Cube")
    assert start_supersedes(r, started_archive_id=9, gcode_file="/Other.3mf", subtask_name="Other")
    assert not start_supersedes(r, started_archive_id=7, gcode_file="/Other.3mf", subtask_name="Other")


def test_only_a_started_record_is_superseded():
    for state in (STAGED, ENDED, PARKED):
        r = rec(state=state, path="/Cube.3mf", archive_id=7)
        assert not start_supersedes(r, started_archive_id=9, gcode_file="/Other.3mf", subtask_name="Other")


def test_h2_member_name_is_dropped_before_the_stems():
    r = rec(state=STARTED, path="/Cube.3mf", archive_id=7)
    member = "/data/Metadata/plate_1.gcode"
    assert not start_supersedes(r, started_archive_id=9, gcode_file=member, subtask_name=None)
    assert not start_supersedes(r, started_archive_id=9, gcode_file=member, subtask_name="Cube")
    assert start_supersedes(r, started_archive_id=9, gcode_file=member, subtask_name="Other")


def test_a_start_that_names_no_file_supersedes_nothing():
    r = rec(state=STARTED, path="/Cube.3mf", archive_id=7)
    assert not start_supersedes(r, started_archive_id=9, gcode_file=None, subtask_name=None)


def test_only_three_facts_prove_an_end():
    assert end_is_proven(rec(state=ENDED))
    assert end_is_proven(rec(state=STARTED, superseded=True))
    assert end_is_proven(rec(state=STARTED, person_closed=True))
    assert not end_is_proven(rec(state=STARTED))
    assert not end_is_proven(rec(state=STAGED))
