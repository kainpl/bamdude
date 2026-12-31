"""What a DrukArmy file list asks for, and how it differs from an order (spec drukarmy-files, §2–§3). Pure: no
database, no network.

A list is of files, a product of parts. A model is one part; a ready 3MF is the parts that stand on its plates, and
the same part may be in the list twice – as a model and in a 3MF, or in two 3MFs for two printers. Everything that
turns a list into counts asks :func:`counted`: the product, an order's line and what the block says.

A list changes after the take. :func:`changes` compares the one an order was made of with the one DrukArmy has now,
file by file (:func:`said_now`). Every change has a mark of its own (``Change.id``): what a person was told of, ticked
and declined is known by it, and with it goes neither a link nor anything else that is new at every reading.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from hashlib import sha256
from typing import Any, Literal

from backend.app.schemas.product import PartPrintParams
from backend.app.services.drukarmy_reading import SpecFile
from backend.app.services.library_file_preparation import Held
from backend.app.services.part_names import canonicalize, name_key
from backend.app.services.part_print_params import Stored, own
from backend.app.services.product_composition import one_name, without_ending


def version_key(moment: datetime) -> str:
    """A version of a file, by when it changed."""
    return moment.isoformat(timespec="seconds")


@dataclass(frozen=True)
class Listed:
    """A file of a list."""

    file_id: int
    qty: int
    #: Everything a model is called; none of a 3MF.
    names: frozenset[str]
    #: What a ready 3MF holds. None – a model, or a 3MF nobody has read.
    contents: tuple[Held, ...] | None


@dataclass(frozen=True)
class Counted:
    """What of a file is counted per unit."""

    #: Copies of the file itself: a model, or a 3MF that is not known by its parts.
    whole: int = 0
    objects: dict[str, int] = field(default_factory=dict)
    #: The objects a model of the list stands for, and which one: its count is the curator's own.
    by_model: dict[str, int] = field(default_factory=dict)
    #: The file before it that holds the same: nothing more is made of this one.
    same_as: int | None = None


def counted(files: Sequence[Listed]) -> dict[int, Counted]:
    once: dict[int, Listed] = {}
    for file in files:
        before = once.get(file.file_id)
        once[file.file_id] = replace(file, qty=before.qty + file.qty) if before else file
    models = {number: file.names for number, file in once.items() if not file.contents and file.names}
    told: dict[int, Counted] = {}
    sets: dict[frozenset[tuple[str, int]], int] = {}
    for number, file in once.items():
        if not file.contents:
            told[number] = Counted(whole=file.qty)
            continue
        copies: dict[str, int] = {}
        for held in file.contents:
            copies[held.key] = copies.get(held.key, 0) + held.copies * file.qty
        first = sets.setdefault(frozenset(copies.items()), number)
        if first != number:
            told[number] = Counted(same_as=first)
            continue
        by_model = {
            key: model
            for key in copies
            if (model := next((n for n, names in models.items() if is_its_model(names, key)), None)) is not None
        }
        objects = {key: count for key, count in copies.items() if key not in by_model}
        told[number] = Counted(objects=objects, by_model=by_model)
    return told


def is_its_model(names: Iterable[str], key: str) -> bool:
    """Whether a model of the list, by all it is called, is this object of a ready 3MF, and counts it."""
    return one_name({key}, {name_key(canonicalize(name)) for name in names})


# --- a list that is another one now --------------------------------------------------------

type Kind = Literal["added", "removed", "count", "params", "contents"]
KINDS: tuple[Kind, ...] = ("added", "removed", "count", "params", "contents")
type MadeAs = tuple[datetime, str]  # what a file is known by: when it was made, and its name there


@dataclass(frozen=True)
class Was:
    """A file as an order has it."""

    file_id: int
    created_at: datetime
    da_name: str
    name: str  # what the library calls it
    qty: int  # 0 – DrukArmy took it off, and the order let it go
    params: Stored  # as the product was told
    #: What is said of its parameters is nobody's: a person wrote theirs here, or nothing is printed of it.
    keeps_params: bool = False
    contents: tuple[Held, ...] | None = None  # of a ready 3MF the order is made of by its parts


@dataclass(frozen=True)
class Change:
    id: str
    kind: Kind
    made_as: MadeAs  # in the list of now; of what was removed, in the order's
    file_id: int | None  # None – a file no take of the product had
    name: str
    #: Counts of the file; its parameters; or what stands in it, ``[[name, copies], …]``.
    was: Any
    now: Any


def said_now(known: Iterable[MadeAs], listed: Sequence[SpecFile]) -> list[SpecFile | None]:
    """Each of these files as DrukArmy has it now. One renamed there is the only one left of its moment."""
    known, named = list(known), {(file.created_at, file.da_name): file for file in listed}
    renamed: dict[datetime, list[SpecFile]] = defaultdict(list)
    for key, file in named.items():
        if key not in known:
            renamed[file.created_at].append(file)
    lost = [key[0] for key in known if key not in named]

    def now(key: MadeAs) -> SpecFile | None:
        others = renamed[key[0]]
        return named.get(key) or (others[0] if len(others) == 1 == lost.count(key[0]) else None)

    return [now(key) for key in known]


def changes(
    before: Sequence[Was], listed: Sequence[SpecFile] | None, contents: Mapping[int, Sequence[Held] | None]
) -> list[Change]:
    """How the list differs from the files of the order. ``contents`` – what the 3MFs that are in the library now
    hold. A list DrukArmy does not show, or shows empty, says nothing."""
    if not listed:
        return []
    count: Counter[MadeAs] = Counter()
    for file in listed:
        count[file.created_at, file.da_name] += file.qty
    found: list[Change] = []
    known: set[MadeAs] = set()
    for was, file in zip(before, said_now([(was.created_at, was.da_name) for was in before], listed), strict=True):
        if file is None:
            if was.qty:
                found.append(_change("removed", (was.created_at, was.da_name), was, was.qty, None))
            continue
        known.add(key := (file.created_at, file.da_name))
        if not was.qty:
            found.append(_change("added", key, was, None, count[key]))
            continue
        if was.qty != count[key]:
            found.append(_change("count", key, was, was.qty, count[key]))
        if not was.keeps_params and _how(was.params) != _how(file.params):
            found.append(
                _change("params", key, was, was.params, file.params, said=(_how(was.params), _how(file.params)))
            )
        if other := holds_other(was, contents.get(was.file_id), key):
            found.append(other)
    for key in count.keys() - known:
        found.append(_change("added", key, None, None, count[key]))
    place = {(file.created_at, file.da_name): at for at, file in reversed(list(enumerate(listed)))}
    return sorted(found, key=lambda one: (KINDS.index(one.kind), place.get(one.made_as, -1), one.name))


def holds_other(was: Was, holds: Sequence[Held] | None, made_as: MadeAs | None = None) -> Change | None:
    """What stands in a ready 3MF now, when an order is made of something else. ``made_as`` – what the list of now
    knows the file by, when there is one to ask."""
    if not was.contents or not holds or _copies(was.contents) == _copies(holds):
        return None
    sides = [[[without_ending(held.name), held.copies] for held in side] for side in (was.contents, holds)]
    key = made_as or (was.created_at, was.da_name)
    return _change("contents", key, was, *sides, said=(_copies(was.contents), _copies(holds)))


def digest(found: Iterable[Change]) -> str:
    """One word for a state of the list, whatever the order its changes came in."""
    return mark(sorted(change.id for change in found))


def mark(said: Any) -> str:
    """A short word for a state of something: another state has another."""
    return sha256(repr(said).encode()).hexdigest()[:16]


def _change(kind: Kind, key: MadeAs, was: Was | None, before: Any, after: Any, *, said: Any = None) -> Change:
    made_at, da_name = key
    known_by = mark([kind, made_at.isoformat(), da_name, said if said is not None else (before, after)])
    return Change(known_by, kind, key, was.file_id if was else None, was.name if was else da_name, before, after)


def _copies(contents: Iterable[Held]) -> list[tuple[str, int]]:
    count: Counter[str] = Counter()
    for held in contents:
        count[held.key] += held.copies
    return sorted(count.items())


def differing(was: Stored, now: Stored) -> tuple[dict[str, Any], dict[str, Any]]:
    """What of the parameters is another one, on both sides."""
    before, after = dict(_how(was)), dict(_how(now))
    names = {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}

    def side(params: Stored) -> dict[str, Any]:
        said = own(params)
        unread = {name: words for name, words in said.pop("unread", {}).items() if name in names}
        return {name: value for name, value in said.items() if name in names} | ({"unread": unread} if unread else {})

    return side(was), side(now)


def _how(params: Stored) -> list[tuple[str, Any]]:
    """What is asked, to be compared. The type of infill goes by DrukArmy's number for it: the word is in another
    answer, which may not come."""
    said, read = own(params), PartPrintParams.read(params)
    unread = said.pop("unread", {})
    if read is not None and read.source is not None and read.source.infill_number is not None:
        unread.pop("infill_type", None)
        said["infill_type"] = read.source.infill_number
    words = {name: sorted(word.casefold() for word in value) for name, value in said.items() if isinstance(value, list)}
    return sorted({**said, **words}.items()) + sorted(unread.items())
