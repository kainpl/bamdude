"""A part's print parameters: whose they are, and what a person's save makes of them (spec drukarmy-files, §1).

One JSON value holds them (``ProductPart.print_params``), whoever wrote it. What the part's window edits –
:func:`own` – is what is compared when DrukArmy's say comes again; the weight and the time are an estimate of
the source and are nobody's change. Pure.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from backend.app.schemas.product import PartPrintParams, PartPrintParamsIn
from backend.app.services.print_groups import DIVIDING

PERSON = "person"
#: What a person writes. The rest is the source's.
FIELDS = (*DIVIDING, "notes")
_INFILL = "infill_type"
Stored = dict[str, Any] | None  # as the part has it


def own(params: Stored) -> dict[str, Any]:
    """The section's fields, with what was said of them and could not be read."""
    read = PartPrintParams.read(params) or PartPrintParams()
    said = {name: value for name in FIELDS if (value := getattr(read, name)) is not None}
    unread = {name: words for name, words in read.unread.items() if name in FIELDS}
    if read.source is not None and read.source.infill_number is not None and _INFILL not in {*said, *unread}:
        unread[_INFILL] = f"№{read.source.infill_number}"
    return {**said, "unread": unread} if unread else said


#: Of the piece it was said of, not of how one is printed.
_ESTIMATE = ("print_minutes", "weight_g", "supports_g")


def without_estimate(params: Stored) -> Stored:
    """The same with nothing said of one piece's weight and time."""
    if params is None:
        return None
    kept = {name: value for name, value in params.items() if name not in (*_ESTIMATE, "unread")}
    unread = {name: words for name, words in (params.get("unread") or {}).items() if name not in _ESTIMATE}
    return {**kept, "unread": unread} if unread else kept


def typed(params: Stored) -> bool:
    """A person wrote these, and something is left of them."""
    read = PartPrintParams.read(params)
    return read is not None and read.source is not None and read.source.from_ == PERSON and bool(own(params))


def last_said(params: Stored) -> dict[str, Any] | None:
    """The section as the source said it last of the part these belong to, also under a person's. None – it never did."""
    source = (params or {}).get("source") or {}
    return source.get("said") if source.get("from", PERSON) == PERSON else own(params) or None


def is_persons(params: Stored) -> bool:
    """There is something in them the source did not say, as far as they tell."""
    return own(params) not in ({}, last_said(params))


def when_told(params: dict[str, Any], said: dict[str, Any]) -> dict[str, Any]:
    """A person's section, once the source has said something else and they were told."""
    return {**params, "source": {"from": PERSON, **(params.get("source") or {}), "said": said}}


def by_person(old: Stored, given: PartPrintParamsIn) -> Stored:
    """What is stored after a person saved the section. A save that changes nothing leaves them whose they were."""
    said = {name: value for name in FIELDS if (value := getattr(given, name)) is not None}
    return _written(old, said, old, [name for name in given.keep_unread if name not in said], FIELDS)


def same_as(target: Stored, of: Stored) -> Stored:
    """``target`` with everything that divides parts into groups taken from ``of``: both stand in one group then."""
    theirs = own(of)
    said = {name: theirs[name] for name in DIVIDING if name in theirs}
    return _written(target, said, of, theirs.get("unread", {}), DIVIDING)


def _written(
    old: Stored, said: dict[str, Any], words_of: Stored, keep: Collection[str], fields: Collection[str]
) -> Stored:
    """``old`` with ``fields`` made ``said``. Of what could not be read there, the words of ``words_of`` stay
    for the fields in ``keep``."""
    old, read = old or {}, PartPrintParams.read(words_of) or PartPrintParams()
    kept = own(words_of).get("unread", {}).keys() & set(keep) & set(fields)
    unread = {name: text for name, text in (old.get("unread") or {}).items() if name not in fields}
    unread |= {name: read.unread[name] for name in FIELDS if name in kept and name in read.unread}
    source: dict[str, Any] = {"from": PERSON}
    if theirs := last_said(old):
        source["said"] = theirs
    if _INFILL in kept and _INFILL not in unread:
        source["raw"] = {"product_infill_type_id": read.source.infill_number}
    made = {name: value for name, value in old.items() if name not in (*fields, "unread", "source")} | said
    made |= {"unread": unread, "source": source} if unread else {"source": source}
    if own(made) == own(old):
        return old or None
    return made if len(made) > 1 else None
