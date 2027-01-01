"""What of a test print goes to DrukArmy next (spec drukarmy-quality). Pure: no database, no clock, nothing
asked for.

The files of a sample go one by one, and the curator may answer between two of them. A file to a take that
is accepted would send it back to them and take the passed check away; a file to one they have returned
meanwhile would show them a kit they have refused a second time.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Literal, NamedTuple

from backend.app.services.drukarmy_reading import Check

#: What a take is while its curator may still look at a test print of it.
OPEN = ("application", "rejected")


class File(NamedTuple):
    id: int
    name: str  # what it is found there by
    video: bool
    state: Literal["ready", "processing", "failed"]
    arrived: bool  # with this sample, by our own record


class Pressed(NamedTuple):
    """A sample as it was pressed, and how far it is."""

    rejected_then: bool
    known: frozenset[int]  # the numbers that were there then
    fields_there: bool
    unanswered: bool  # a file went a moment ago, and what became of it is not known


Why = Literal["accepted", "rejected", "over", "closed"]


class Step(NamedTuple):
    what: Literal["there", "end", "wait", "failed", "fields", "file"]
    file: int | None = None
    why: Why | None = None


def arrived(files: Iterable[File], check: Check) -> frozenset[int]:
    """What of it is there. What was there once stays so: it may have been deleted on the site since."""
    names = {file.name for file in check.files}
    return frozenset(file.id for file in files if file.arrived or file.name in names)


def next_step(pressed: Pressed, files: Sequence[File], check: Check, *, state: str, order_active: bool) -> Step:
    ours = arrived(files, check)
    left = [file for file in files if file.id not in ours]
    if not left and pressed.fields_there:
        return Step("there")
    if state not in (*OPEN, "accepted"):
        return Step("end", why="over")
    if not order_active:
        return Step("end", why="closed")
    if state == "accepted":
        return Step("end", why="accepted")
    if pressed.unanswered:
        return Step("wait")
    # What lay there at the press got there with a sample that was given up: it was returned before this one.
    came = any(file.arrived for file in files) or any(file.number not in pressed.known for file in check.files)
    if state == "rejected" and (came or not pressed.rejected_then):
        return Step("end", why="rejected")
    for file in left:
        if file.state == "failed":
            return Step("failed", file=file.id)
    if any(file.state == "processing" for file in left):
        return Step("wait")
    if not pressed.fields_there:
        return Step("fields")
    return Step("file", file=min(left, key=lambda file: (not file.video, file.id)).id)


def at_least(*, state: str, passed: bool, there: int) -> int:
    """How many photos a new sample needs. One file of any kind is enough when the curator has something of
    the kit already, or has passed the product: then it only opens the take."""
    return 1 if (passed if state == "rejected" else there > 0) else 2


def fresh_words(words: str | None, before: str | None) -> str | None:
    """The curator's words, when they are not the ones from before: nothing takes those away there."""
    return words if words != before else None


def minutes(prints: Sequence[tuple[int | None, int]], kits: int) -> int | None:
    """How long one kit prints: ``(seconds of a print, how many of it)``, and the whole kits that come of them
    together. None – the time of a print is not known."""
    if kits < 1 or any(not seconds for seconds, _ in prints):
        return None
    return -(-sum(seconds * times for seconds, times in prints) // (kits * 60)) or None
