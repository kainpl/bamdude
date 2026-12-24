"""Slicing all plates one by one, on every path: arranged, with a plate that holds nothing, as designed.

Arrange is project-wide in both slicers, so one call for all plates would put them on one bed; and both refuse
the whole project over one empty plate (upstream #3971).
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from backend.tests.integration.test_slice_nozzle_plan_route import CRASHED
from backend.tests.integration.test_slice_object_placement_3971 import Slicer, cut, project

pytestmark = pytest.mark.integration

THREE = [(50, 50), (470, 50), (50, -370)]
FULL = [[(2, 0)], [(2, 1)], [(2, 2)]]
MIDDLE_EMPTY = [[(2, 0)], [], [(2, 2), (2, 1)]]


def asked(calls) -> list[tuple[int, bool]]:
    return [(call["plate"], call["arrange"]) for call in calls]


@pytest.mark.parametrize("embedded", [False, True], ids=["profiles", "as designed"])
@pytest.mark.parametrize(
    "plates, arrange, sent",
    [
        (FULL, False, [(0, False)]),
        (FULL, True, [(1, True), (2, True), (3, True)]),
        (MIDDLE_EMPTY, False, [(1, False), (3, False)]),
        (MIDDLE_EMPTY, True, [(1, True), (3, True)]),
    ],
    ids=["one call", "arranged", "an empty plate", "an empty plate, arranged"],
)
async def test_what_is_sent_for_all_plates(db_session, embedded, plates, arrange, sent):
    sidecar = Slicer()

    result = await cut(
        db_session,
        sidecar,
        project(THREE, plates),
        plate=0,
        auto_arrange=arrange,
        use_embedded_settings=embedded,
    )

    assert asked(sidecar.embedded if embedded else sidecar.calls) == sent
    assert result[1] is embedded
    assert result[0].print_time_seconds == 60 * len(sent)


async def test_the_retry_with_the_files_own_settings_takes_the_same_way(db_session):
    """A crash of the profile path: the second try neither merges the plates nor sends the empty one."""
    sidecar = Slicer(failures=[CRASHED] * 2)

    _, embedded = await cut(db_session, sidecar, project(THREE, MIDDLE_EMPTY), plate=0, auto_arrange=True)

    assert embedded is True
    assert asked(sidecar.embedded) == [(1, True), (3, True)]


async def test_a_project_with_nothing_on_any_plate_is_refused(db_session):
    sidecar = Slicer()

    with pytest.raises(HTTPException) as refused:
        await cut(db_session, sidecar, project(THREE, [[], []]), plate=0)

    assert refused.value.status_code == 400
    assert "no plates to slice" in refused.value.detail
    assert (sidecar.calls, sidecar.closed) == ([], 1)


async def test_an_edit_on_one_plate_reaches_the_slice_of_all(db_session):
    sidecar = Slicer()

    await cut(
        db_session,
        sidecar,
        project(THREE, MIDDLE_EMPTY),
        plate=0,
        object_rotations=[{"instance_index": 0, "translate_x_mm": 5}],
    )

    assert asked(sidecar.calls) == [(1, False), (3, False)]
