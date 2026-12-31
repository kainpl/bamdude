"""What a DrukArmy file list asks for (spec drukarmy-files, §2–§3). Pure: no database, no network.

A list is of files, a product of parts. A model is one part; a ready 3MF is the parts that stand on its plates, and
the same part may be in the list twice – as a model and in a 3MF, or in two 3MFs for two printers. Everything that
turns a list into counts asks :func:`counted`: the product, an order's line and what the block says.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime

from backend.app.services.library_file_preparation import Held
from backend.app.services.part_names import canonicalize, name_key
from backend.app.services.product_composition import one_name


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
    models = {number: _keys(file.names) for number, file in once.items() if not file.contents and file.names}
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
            if (model := next((n for n, names in models.items() if one_name({key}, names)), None)) is not None
        }
        objects = {key: count for key, count in copies.items() if key not in by_model}
        told[number] = Counted(objects=objects, by_model=by_model)
    return told


def _keys(names: Iterable[str]) -> set[str]:
    return {name_key(canonicalize(name)) for name in names}
