"""What Bambu Studio refuses although nothing overlaps: a copy whose convex hull meets the corner that stays free."""

from collections import Counter
from pathlib import Path

import platenest
import pytest
from platenest import PackResult, Placement
from platenest.bambu3mf import read_project
from shapely import MultiPoint, affinity, box

from backend.app.assembly_child import run
from backend.tests.unit.test_assembly_child import SHAPES, _box, _printer, stage

CORNER = [(0.0, 0.0), (18.0, 0.0), (18.0, 28.0), (0.0, 28.0)]  # P1S and X1 Carbon


def _moved(triangles, dx, dy):
    return [[(x + dx, y + dy, z) for x, y, z in triangle] for triangle in triangles]


def _l(width, depth, leg):
    return _box(width, leg, 5) + _moved(_box(leg, depth - leg, 5), 0, leg)


#: 250 x 240 mm with 24 x 34 mm cut out of one corner: it fits a P1S one way only, with the cut around the blocked corner.
NOTCHED = _moved(_box(226, 34, 5), 24, 0) + _moved(_box(250, 206, 5), 0, 34)
SHAPES |= {"l60": _l(60, 50, 12), "l36": _l(36, 41, 12), "notched": NOTCHED, "beside": _box(235, 250, 5)}


def _p1s(key="p0", *, corners=(CORNER,), excluded=(CORNER,), allowed=()):
    printer = _printer(key, 256)
    printer["zone"] |= {"corners": list(corners), "excluded": list(excluded), "allowed": list(allowed)}
    return printer


def _around(root: Path, row) -> list[int]:
    """The parts of the written project with a copy whose hull meets the corner, measured on its own meshes."""
    project = read_project((root / row["files"][0]["member"]).read_bytes())
    hulls = [MultiPoint([vertex[:2] for vertex in o.vertices]).convex_hull for o in project.objects]
    return [
        i.object
        for i in project.instances
        if affinity.translate(affinity.rotate(hulls[i.object], i.angle, origin=(0, 0)), i.x, i.y)
        .intersection(box(0, 0, 18, 28))
        .area
        > 1e-6
    ]


def test_without_the_rule_a_bracket_stands_around_the_corner(tmp_path):
    """The case the rest of this file is about; when the packer no longer makes it, they prove nothing."""
    result = run(stage(tmp_path, [("l60", "fill")], [_p1s(corners=())]))
    assert result["printers"][0]["fill_counts"] == {"0": 31} and _around(tmp_path, result["printers"][0]) == [0]


def test_a_full_plate_leaves_the_corner_alone(tmp_path):
    row = run(stage(tmp_path, [("l60", "fill")], [_p1s()]))["printers"][0]
    assert row["status"] == "ok" and _around(tmp_path, row) == []
    assert row["fill_counts"]["0"] >= 30
    assert row["plates"][0]["counts"] == row["fill_counts"] and row["plates"][0]["fill"] is True


def test_a_brim_that_cuts_the_corner_out_of_the_area_does_not_hide_it(tmp_path):
    """With a brim the corner is part of the outline of the allowed area and no longer an excluded one."""
    area = {"excluded": (), "allowed": ([(23, 5), (251, 5), (251, 251), (5, 251), (5, 33), (23, 33)],)}
    printers = [_p1s(**area), _p1s("p1", corners=(), **area)]
    clear, around = run(stage(tmp_path, [("l36", "fill")], printers))["printers"]
    assert _around(tmp_path, around) == [0]
    assert clear["status"] == "ok" and _around(tmp_path, clear) == []


def test_every_copy_of_a_number_gets_a_place(tmp_path):
    parts = [("l60", 31), ("lid", 4), ("l60", "fill")]
    row = run(stage(tmp_path, parts, [_p1s()]))["printers"][0]
    assert row["status"] == "ok" and _around(tmp_path, row) == []
    counts = Counter()
    for plate in row["plates"]:
        counts.update(plate["counts"])
    assert counts["0"] == 31 and counts["1"] == 4 and counts["2"] == row["fill_counts"]["2"] >= 30
    assert [plate["plate"] for plate in row["plates"]] == list(range(len(row["plates"])))
    assert [plate["fill"] for plate in row["plates"]] == [False] * (len(row["plates"]) - 1) + [True]


def test_a_part_that_fits_only_around_the_corner_is_refused_with_that_reason(tmp_path):
    result = run(stage(tmp_path, [("lid", 1), ("notched", 1)], [_p1s(), _p1s("p1", corners=())]))
    refused, laid = result["printers"]
    assert refused["status"] == "failed" and refused["reason"] == "part_rejected"
    assert refused["parts"] == [{"index": 1, "name": "notched", "reason": "blocked_corner"}]
    assert laid["status"] == "ok"
    assert not list((tmp_path / "out").glob("p0*"))


def test_a_part_without_a_hollow_may_stand_right_beside_the_corner(tmp_path):
    row = run(stage(tmp_path, [("beside", 1)], [_p1s()]))["printers"][0]
    assert row["status"] == "ok" and _around(tmp_path, row) == []


def test_the_long_search_leaves_time_for_a_second_layout(tmp_path, monkeypatch):
    """Half of the time is spent, and the best layout has a copy around the corner: the rest goes to another bed."""
    calls = []
    real = platenest.optimize

    def optimize(parts, zone, options, *, seconds, finish, progress, **rest):
        calls.append((seconds, len(zone.excluded)))
        found = real(parts, zone, options, seconds=0, finish=finish, progress=progress, **rest)
        if len(calls) == 1:
            progress(platenest.SearchProgress("bitmap", 0.0, found, 1))
            assert not finish()
            monkeypatch.setattr("backend.app.assembly_child.time.monotonic", lambda: later)
            assert finish()
        return found

    import time

    later = time.monotonic() + 200
    monkeypatch.setattr(platenest, "optimize", optimize)
    layout = {"long_search": True}
    row = run(stage(tmp_path, [("l60", "fill")], [_p1s()], layout=layout))["printers"][0]
    assert row["status"] == "ok" and _around(tmp_path, row) == []
    (first, bed), (second, walled) = calls
    assert 290 < first <= 300 and 90 < second < 101
    assert (bed, walled) == (1, 2)


def test_a_layout_that_keeps_clear_is_searched_to_the_end(tmp_path, monkeypatch):
    finishes = []

    def optimize(parts, zone, options, *, finish, progress, **rest):
        found = PackResult(1, (Placement(0, 0, 100.0, 100.0, 0.0),), fill_counts={0: 1})
        progress(platenest.SearchProgress("bitmap", 0.0, found, 1))
        monkeypatch.setattr("backend.app.assembly_child.time.monotonic", lambda: 1e12)
        finishes.append(finish())
        return found

    monkeypatch.setattr(platenest, "optimize", optimize)
    row = run(stage(tmp_path, [("l60", "fill")], [_p1s()], layout={"long_search": True}))["printers"][0]
    assert row["status"] == "ok" and finishes == [False]


def test_no_time_for_a_second_layout_keeps_the_first(tmp_path, monkeypatch):
    """The second layout may use half of what is left of the job; it is given up then, never the job."""
    real = platenest.pack
    beds = []

    def pack(parts, zone, options, *, cancel=None, **rest):
        beds.append(len(zone.excluded))
        if len(zone.excluded) > 1:
            now = time.monotonic()
            monkeypatch.setattr("backend.app.assembly_child.time.monotonic", lambda: now + 400)
        return real(parts, zone, options, cancel=cancel, **rest)

    import time

    monkeypatch.setattr(platenest, "pack", pack)
    deadline = time.monotonic_ns() + 600 * 10**9
    row = run(stage(tmp_path, [("l60", "fill")], [_p1s()]), deadline)["printers"][0]
    assert row["status"] == "ok" and row["fill_counts"] == {"0": 30} and beds == [1, 2]


@pytest.mark.parametrize("fill", [False, True])
def test_the_only_copy_gets_a_new_place(tmp_path, monkeypatch, fill):
    """All copies of a part stood around the corner: they are laid as if the part had no hollow."""
    real = platenest.pack
    calls = []

    def pack(parts, zone, options, **rest):
        calls.append(len(parts))
        if len(calls) == 1:
            # one leg above the corner, the other one beside it
            around = Placement(0, 0, 61.0, 51.0, 180.0)
            return PackResult(1, (around,), fill_counts={0: 1} if fill else {})
        return real(parts, zone, options, **rest)

    monkeypatch.setattr(platenest, "pack", pack)
    row = run(stage(tmp_path, [("l60", "fill" if fill else 1)], [_p1s()]))["printers"][0]
    assert row["status"] == "ok" and len(row["plates"]) == 1 and _around(tmp_path, row) == []
