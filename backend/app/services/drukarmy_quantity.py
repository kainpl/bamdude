"""What the numbers of a DrukArmy take ask for (spec drukarmy-progress, §4). Pure: no database, no clock,
nothing asked for.

Two sides hold one number: DrukArmy its taken quantity, the order its lines. They differ by the
correction – the defects, which nobody prints again, less what went out before the order – and
``agreed`` is DrukArmy's number when they last stood together. The side that moved off it is the one
that changed. When both did, or nobody can say (``agreed`` is None), a person decides, and so they do
when a number would close the take or add to one that is over.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal

# In any other state there is nothing to keep in step: cancelled, or one we do not know.
_IN_STEP = ("application", "accepted", "rejected", "fulfilled")
#: From DrukArmy's warning to the cancellation.
_GRACE = timedelta(days=1)

type Why = Literal["both", "lines", "unsure", "closes", "finished", "zero"]


class Move(StrEnum):
    NOTHING = "nothing"
    REMEMBER = "remember"  # both sides stand at one number: it is the agreed one now
    SEND = "send"  # ours to DrukArmy
    APPLY = "apply"  # theirs to the line
    ASK = "ask"


@dataclass(frozen=True)
class Sides:
    state: str
    archived: bool
    reserved: int
    shipped: int
    agreed: int | None
    correction: int
    ours: int  # the order's product lines of the take's product
    lines: int  # how many of them; 0 – none is left
    active: bool  # the order is


@dataclass(frozen=True)
class Decision:
    move: Move
    #: What «as here» makes of ``reserved``; None – only giving the take back does it. A move of theirs has
    #: it too, for the line may refuse the move.
    there: int | None = None
    #: What «as at DrukArmy» makes of the line; None – not offered.
    here: int | None = None
    why: Why | None = None


def decide(sides: Sides) -> Decision:
    if sides.state not in _IN_STEP or not sides.lines or not sides.active:
        return Decision(Move.NOTHING)
    there, here = sides.ours - sides.correction, sides.reserved + sides.correction
    if sides.ours == here:
        return Decision(Move.NOTHING if sides.agreed == sides.reserved else Move.REMEMBER)

    closes = there <= sides.shipped
    if closes:  # not below what is shipped, and DrukArmy closes only what has something shipped and is not refused
        sent = sides.shipped if sides.shipped and sides.state != "rejected" else None
    else:
        sent = there
    adopted = here if sides.lines == 1 else None  # which of several lines it is, nobody can say

    def ask(why: Why) -> Decision:
        return Decision(Move.ASK, there=sent, here=adopted, why=why)

    if here <= 0:
        return Decision(Move.ASK, there=sent, why="zero")
    if sides.shipped >= sides.reserved:
        return ask("finished") if sides.ours > here else Decision(Move.NOTHING)
    if sides.agreed is None:
        return ask("unsure")
    ours, theirs = there != sides.agreed, sides.reserved != sides.agreed
    if ours and theirs:
        return ask("both")
    if ours:
        if closes:
            return ask("closes")
        return ask("finished") if sides.archived else Decision(Move.SEND, there=there)
    return ask("lines") if adopted is None else Decision(Move.APPLY, there=sent, here=here)


def printed(covered: int, reported: int, reserved: int, shipped: int, correction: int, sent: int | None) -> int | None:
    """The printed number to report; None – nothing new. ``covered`` is what the order has usable of its
    lines. A larger number there stays, unless it is the one BamDude ``sent``."""
    ours = min(max(covered - correction, shipped), reserved)
    return None if ours == reported or (ours < reported and reported != sent) else ours


def ends(updated_at: datetime | None, days: int) -> tuple[datetime, datetime] | None:
    """When DrukArmy warns about a take that stands still, and when it cancels it."""
    if updated_at is None:
        return None
    warns = updated_at + timedelta(days=days)
    return warns, warns + _GRACE
