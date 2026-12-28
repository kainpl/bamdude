"""What the numbers of a PrintArmy take ask for (spec drukarmy-progress, §4)."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

import pytest

from backend.app.services.drukarmy_quantity import Decision, Move, Sides, decide, ends, printed

ASK, SEND, APPLY = Move.ASK, Move.SEND, Move.APPLY
NOTHING, REMEMBER = Decision(Move.NOTHING), Decision(Move.REMEMBER)
FULFILLED = {"state": "fulfilled"}


def sides(ours: int, theirs: int, **changes) -> Sides:
    usual = Sides(
        state="accepted",
        archived=False,
        reserved=theirs,
        shipped=0,
        agreed=20,
        correction=0,
        ours=ours,
        lines=1,
        active=True,
    )
    return replace(usual, **changes)


CASES = [
    (sides(20, 20), NOTHING),
    (sides(25, 25), REMEMBER),
    (sides(25, 20), Decision(SEND, there=25)),
    (sides(25, 20, lines=2), Decision(SEND, there=25)),
    (sides(25, 20, state="rejected"), Decision(SEND, there=25)),
    (sides(25, 20, state="application"), Decision(SEND, there=25)),
    (sides(20, 30), Decision(APPLY, there=20, here=30)),
    (sides(20, 10), Decision(APPLY, there=20, here=10)),
    (sides(20, 30, lines=2), Decision(ASK, there=20, why="lines")),
    (sides(25, 16), Decision(ASK, there=25, here=16, why="both")),
    (sides(25, 16, lines=2), Decision(ASK, there=25, why="both")),
    (sides(8, 20, shipped=8), Decision(ASK, there=8, here=20, why="closes")),
    (sides(5, 20, shipped=8), Decision(ASK, there=8, here=20, why="closes")),
    (sides(8, 20, shipped=8, state="rejected"), Decision(ASK, here=20, why="closes")),
    (sides(8, 10, agreed=10, correction=10), Decision(ASK, here=20, why="closes")),
    (sides(15, 20, shipped=5, correction=-5), NOTHING),
    (sides(18, 20, shipped=5, correction=-5), Decision(SEND, there=23)),
    (sides(20, 18, agreed=18, correction=2), NOTHING),
    (sides(25, 18, agreed=18, correction=2), Decision(SEND, there=23)),
    (sides(20, 28, agreed=18, correction=2), Decision(APPLY, there=18, here=30)),
    (sides(20, 108, agreed=None, shipped=8), Decision(ASK, there=20, here=108, why="unsure")),
    (sides(20, 4, agreed=None), Decision(ASK, there=20, here=4, why="unsure")),
    (sides(20, 30, agreed=None, lines=2), Decision(ASK, there=20, why="unsure")),
    (sides(20, 20, agreed=None), REMEMBER),
    (sides(20, 0), Decision(ASK, there=20, why="zero")),
    (sides(15, 5, shipped=5, correction=-5, **FULFILLED), Decision(ASK, there=20, why="zero")),
    (sides(20, 10, shipped=10, agreed=10, **FULFILLED), Decision(ASK, there=20, here=10, why="finished")),
    (sides(20, 10, shipped=10, **FULFILLED), Decision(ASK, there=20, here=10, why="finished")),
    (sides(20, 10, shipped=10, agreed=None, **FULFILLED), Decision(ASK, there=20, here=10, why="finished")),
    (sides(20, 10, shipped=10, lines=2, **FULFILLED), Decision(ASK, there=20, why="finished")),
    (sides(25, 20, shipped=20, **FULFILLED), Decision(ASK, there=25, here=20, why="finished")),
    (sides(15, 20, shipped=20, **FULFILLED), NOTHING),
    (sides(20, 30, shipped=20, **FULFILLED), Decision(APPLY, there=20, here=30)),
    (sides(20, 20, shipped=8, **FULFILLED), NOTHING),
    (sides(25, 20, shipped=8, archived=True, **FULFILLED), Decision(ASK, there=25, here=20, why="finished")),
    (sides(20, 30, shipped=8, archived=True, **FULFILLED), Decision(APPLY, there=20, here=30)),
    (sides(100, 0, agreed=0, correction=100, **FULFILLED), NOTHING),
    (sides(90, 0, agreed=0, correction=100, **FULFILLED), NOTHING),
    (sides(105, 0, agreed=0, correction=100, **FULFILLED), Decision(ASK, there=5, here=100, why="finished")),
    (sides(25, 20, state="cancelled"), NOTHING),
    (sides(25, 20, active=False), NOTHING),
    (sides(0, 20, lines=0), NOTHING),
    (sides(25, 20, state="paused"), NOTHING),
]


@pytest.mark.parametrize(("asked", "expected"), CASES)
def test_every_case(asked, expected):
    assert decide(asked) == expected


@pytest.mark.parametrize("asked", [asked for asked, expected in CASES if expected.move in (ASK, APPLY)])
def test_nothing_is_asked_twice(asked):
    """Each button leaves the two sides equal, or DrukArmy's number shipped whole."""
    decision = decide(asked)
    assert decision.there is not None or decision.here is not None
    if decision.there is not None:
        closed = decision.there <= asked.shipped
        kept = replace(
            asked,
            reserved=decision.there,
            agreed=decision.there,
            state="fulfilled" if closed else "accepted",
            archived=False,
        )
        assert decide(kept).move in (Move.NOTHING, Move.REMEMBER)
    if decision.here is not None:
        assert decide(replace(asked, ours=decision.here)).move in (Move.NOTHING, Move.REMEMBER)


@pytest.mark.parametrize(
    ("covered", "said", "expected"),
    [
        (12, {}, 12),
        (3, {"shipped": 5, "correction": -5, "reported": 5}, 8),
        (20, {"reserved": 18, "correction": 2}, 18),
        (30, {}, 20),
        (4, {"shipped": 8}, 8),
        (12, {"reported": 15}, None),  # typed on the site
        (12, {"reported": 15, "sent": 15}, 12),
        (12, {"reported": 15, "sent": 9}, None),
        (12, {"reported": 12}, None),
        (0, {}, None),
    ],
)
def test_what_is_printed(covered, said, expected):
    usual = {"reported": 0, "reserved": 20, "shipped": 0, "correction": 0, "sent": None}
    assert printed(covered, **{**usual, **said}) == expected


def test_when_drukarmy_cancels():
    changed = datetime(2026, 12, 28, 10, 0)
    assert ends(changed, 2) == (datetime(2026, 12, 30, 10, 0), datetime(2026, 12, 31, 10, 0))
    assert ends(None, 2) is None
