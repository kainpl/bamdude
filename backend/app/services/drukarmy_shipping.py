"""A parcel of a DrukArmy take in two places (spec drukarmy-shipping). Pure: no database, no clock, nothing
asked for.

A dispatch note and its report are one parcel. Whose a report there is, is told before anything is sent
again; a waybill goes to the side that did not change it; and a take is over by its numbers.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

_TRACKING = re.compile(r"[A-Za-z0-9]+")
_SPACING = str.maketrans("", "", " -.")
#: How far DrukArmy's clock may stand from ours. What was there before a sending was read before it.
_CLOCKS = timedelta(minutes=5)


@dataclass(frozen=True)
class Sent:
    """A note's report as BamDude would send it, or has."""

    quantity: int
    #: The one it went with; before the first sending the note's own.
    waybill: str | None
    #: The numbers that are not it: a person said so.
    known: Collection[int]
    #: NULL – never sent.
    sent_at: datetime | None


@dataclass(frozen=True)
class There:
    """A report at DrukArmy that no other note has."""

    number: int
    code: str | None
    #: What its maker sent, whatever was accepted of it since.
    sent: int
    waybill: str | None
    method: str
    created_at: datetime | None


def key(number: str | None, method: str) -> str:
    """The number as DrukArmy keeps it: a tracking number in capitals, for Nova Post without what people put
    between its digits. "" – none."""
    text = (number or "").strip()
    if method == "np":
        text = text.translate(_SPACING)
    return text.upper() if _TRACKING.fullmatch(text) else text


def whose(mine: Sent, there: There) -> Literal["mine", "ask", "other"]:
    """Is that report the one of this note? By the quantity alone nobody can say."""
    if there.number in mine.known or there.sent != mine.quantity:
        return "other"
    ours, theirs = key(mine.waybill, there.method), key(there.waybill, there.method)
    if theirs == key(there.code, there.method):  # how DrukArmy marks a parcel without a waybill
        theirs = ""
    if ours and theirs:
        return "mine" if ours == theirs else "ask"
    answer_lost = mine.sent_at is not None and there.created_at is not None and not ours and not theirs
    return "mine" if answer_lost and there.created_at >= mine.sent_at - _CLOCKS else "ask"


def waybill(
    ours: str | None,
    theirs: str | None,
    agreed: str | None,
    *,
    method: str,
    code: str | None,
    freeing: str | None,
    unshared: str | None,
) -> Literal["nothing", "remember", "send", "write", "differs"]:
    """What the waybill of a note and of its report ask for. ``agreed`` – the last one both had, None – never
    compared; ``code`` – the report's own, which DrukArmy puts where there is no waybill; ``freeing`` – the one
    BamDude is taking off there; ``unshared`` – the note's that stays here until somebody changes it."""
    here, there = key(ours, method), key(theirs, method)
    known = None if agreed is None else key(agreed, method)
    if here == there:
        return "nothing" if known == here else "remember"
    if unshared is not None and here == key(unshared, method):
        return "nothing"
    if freeing is not None and there in ("", key(freeing, method)):
        known = there
    if here and not known and there == key(code, method):  # nobody wrote it there
        known = there
    if known is None:
        known = there if not there else here if not here else None
    if there == known:
        return "send"
    return "write" if here == known else "differs"


def over(state: str | None, reserved: int, shipped: int) -> bool:
    """Is a take over? By the numbers: DrukArmy calls "fulfilled" also one with units still to print, and one it
    gave back to be made better is not over."""
    return state == "cancelled" or (state != "rejected" and 0 < reserved <= shipped)


def closing(status: str | None, was: str | None, *, over: bool, waits: bool) -> str | None:
    """Where a take stands on its way into DrukArmy's archive, which it goes to once for one closing of its
    order: ``due`` – as soon as it is over, ``done``, ``left`` – it is its person's, and BamDude leaves it.
    None – there is nothing to close. ``status`` – the order's, None – it is gone; ``waits`` – a parcel is
    still on its way there."""
    if status == "active":
        return None
    if was in ("done", "left") or (status is None and was is None):
        return was
    return "due" if status == "completed" or over or waits else "left"
