"""Which parts of an order one project can hold – the rules (spec drukarmy-prepare §1–§2).

Pure: ``order_print_groups`` reads the order and asks here, and so does the door that assembles. A project is printed
in one filament with one set of process settings, so parts stand together only when the same is asked for all of them.
«Not said» is a value of its own, and what was not understood is compared as it was written.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from backend.app.models.product import ProductPart
from backend.app.schemas.print_groups import GroupState
from backend.app.schemas.product import PartPrintParams
from backend.app.services.part_names import canonicalize, name_key
from backend.app.services.product_composition import known_by, part_index

_NUMBERS = ("layer_height", "wall_loops", "top_layers", "bottom_layers", "infill_percent")
_LISTS = ("materials", "nozzles")
#: What divides parts. The rest of the parameters – time, weights, notes – is of one file.
DIVIDING = (*_NUMBERS, "infill_type", "supports", *_LISTS, "color")
_STATES: tuple[GroupState, ...] = ("no_plate", "assembled", "sliced")
Said = Mapping[str, Any] | None


def _infill_number(stored: Said) -> int | None:
    """The type of infill DrukArmy named by its number only."""
    source = stored.get("source") if isinstance(stored, Mapping) else None
    raw = source.get("raw") if isinstance(source, Mapping) else None
    number = raw.get("product_infill_type_id") if isinstance(raw, Mapping) else None
    return number if isinstance(number, int) and not isinstance(number, bool) else None


def _words(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted({value.strip().casefold() for value in values}))


def asks(stored: Said, *, with_materials: bool) -> tuple:
    """What is asked of a part, to be compared: two parts of one answer go into one project."""
    params = PartPrintParams.read(stored) or PartPrintParams()
    out: list[tuple[str, Any]] = []
    for name in DIVIDING:
        if name == "materials" and not with_materials:
            continue
        value = getattr(params, name)
        if name in params.unread:
            out.append((name, ("unread", *_words([params.unread[name]]))))
        elif value is None:
            if name == "infill_type" and (number := _infill_number(stored)) is not None:
                out.append((name, ("number", number)))
        elif name in _LISTS:
            out.append((name, _words(value)))
        elif isinstance(value, str):
            out.append((name, _words([value])))
        else:
            out.append((name, float(value)))
    return tuple(out)


def params_of(stored: Sequence[Said]) -> tuple[PartPrintParams | None, bool]:
    """What all of these ask, to be shown, and whether an infill is known by its number only."""
    said = [PartPrintParams.read(entry) or PartPrintParams() for entry in stored]
    first = said[0]
    shared = {
        name: getattr(first, name)
        for name in DIVIDING
        if len({asks({name: getattr(params, name)}, with_materials=True) for params in said}) == 1
    }
    unread = {name: text for name, text in first.unread.items() if name in DIVIDING}
    params = PartPrintParams(**shared, unread=unread)
    by_number = first.infill_type is None and "infill_type" not in unread and _infill_number(stored[0]) is not None
    return (params if params != PartPrintParams() else None), by_number


def share(per: int, said: Sequence[int]) -> list[int]:
    """``per`` copies of a part among its files as DrukArmy counts them; of another sum, all are the first one's."""
    total = sum(said)
    if total > 0 and per % total == 0:
        return [per // total * n for n in said]
    return [per if place == 0 else 0 for place in range(len(said))]


def object_name(part: ProductPart, parts: Iterable[ProductPart], filename: str, source_name: str | None) -> str:
    """What the part's object is called in a project, so that the product counts it: as the library's file is when
    the product knows that name, else as DrukArmy's, else as the product itself knows the part."""
    known = part_index(parts)
    for name in (filename, source_name):
        if name and known.get(name_key(canonicalize(name))) is part:
            return name
    # A name with a model's ending is never taken for a copy of another one (``part_names``, rule 3).
    return min(known_by(part), key=lambda key: ("." not in key, key != part.name_key, key))


def first_choice(files: Collection[Any], reader_id: int | None) -> Any | None:
    """Of several library files that are one model: the reader's own, else a shared one, else the newest."""

    def rank(file) -> tuple:
        own = reader_id is not None and file.created_by_id == reader_id
        return own, file.created_by_id is None, file.created_at, file.id

    return max(files, key=rank, default=None)


def worst(states: Iterable[GroupState]) -> GroupState:
    return min(states, key=_STATES.index)


@dataclass(frozen=True)
class Plate:
    """What a file that makes parts says of itself."""

    layer: float | None
    materials: frozenset[str]  # upper case
    made_at: datetime


def differences(
    plate: Plate, asked: PartPrintParams | None, line_material: str | None, models_at: Iterable[datetime]
) -> dict[str, Any]:
    """What of the plate is not as it was asked, by ``PrintGroupPlate``'s names. It counts all the same; what is
    not known is not said. ``models_at`` – when those of its models that had another version got the one they have now."""
    out: dict[str, Any] = {}
    layer = asked.layer_height if asked is not None else None
    if layer is not None and plate.layer is not None and abs(layer - plate.layer) > 1e-6:
        out["layer"] = plate.layer
    wanted = {name.strip().upper() for name in (asked.materials or ())} if asked is not None else set()
    if line_material is None and wanted and plate.materials and wanted.isdisjoint(plate.materials):
        out["materials"] = sorted(plate.materials)
    if any(at > plate.made_at for at in models_at):
        out["outdated"] = True
    return out
