"""The one arithmetic of the staggered start (spec stagger-printer-load §2-§4).

A group's limit counts the loads of the printers heating in it, and whoever waits longest goes
first: a start may take only what is left after the places of everybody who has waited longer in
a group they share. ``room(printer)`` answers which of its groups have no room for it.

No database, no clock. The live gate (``services/stagger_gate.py``) asks it about the slots and
numbers it holds, the forecast and the rebalancer's replay about theirs, so none of them has an
arithmetic of its own. A printer heavier than a group's whole limit counts as the limit: it heats
there alone, instead of never.
"""

from __future__ import annotations

from bisect import insort
from typing import Protocol

from backend.app.services.stagger_groups import GroupKey

#: Who holds a waiting number: ("queue" | "direct", printer id).
NumberKey = tuple[str, int]


class Resolver(Protocol):
    def groups_for(self, printer_id: int) -> frozenset[GroupKey]: ...
    def cap_for(self, key: GroupKey, global_cap: int) -> int: ...
    def load_for(self, printer_id: int) -> int: ...


class StaggerLedger:
    """Who heats and who waits, summed per group."""

    def __init__(self, resolver: Resolver, concurrent: int) -> None:
        self._resolver = resolver
        self._concurrent = concurrent
        self._loads: dict[int, dict[GroupKey, int]] = {}
        self._heating: set[int] = set()
        self._occupied: dict[GroupKey, int] = {}
        self._numbers: dict[NumberKey, int] = {}
        self._waiting: dict[GroupKey, list[tuple[int, NumberKey]]] = {}

    def _loads_of(self, printer_id: int) -> dict[GroupKey, int]:
        loads = self._loads.get(printer_id)
        if loads is None:
            load = self._resolver.load_for(printer_id)
            loads = self._loads[printer_id] = {g: min(load, self.cap(g)) for g in self._resolver.groups_for(printer_id)}
        return loads

    def cap(self, group: GroupKey) -> int:
        return self._resolver.cap_for(group, self._concurrent)

    # ── who heats, who waits ──────────────────────────────────────────────

    def occupy(self, printer_id: int) -> None:
        """The printer heats; its own earlier place is this one."""
        if printer_id in self._heating:
            return
        self._heating.add(printer_id)
        for group, load in self._loads_of(printer_id).items():
            self._occupied[group] = self._occupied.get(group, 0) + load

    def vacate(self, printer_id: int) -> None:
        if printer_id not in self._heating:
            return
        self._heating.discard(printer_id)
        for group, load in self._loads_of(printer_id).items():
            self._occupied[group] -= load

    def wait(self, key: NumberKey, order: int) -> None:
        """``key`` stands in line with this number; a second call replaces it."""
        self.unwait(key)
        self._numbers[key] = order
        for group in self._loads_of(key[1]):
            insort(self._waiting.setdefault(group, []), (order, key))

    def unwait(self, key: NumberKey) -> None:
        order = self._numbers.pop(key, None)
        if order is None:
            return
        for group in self._loads_of(key[1]):
            self._waiting[group].remove((order, key))

    # ── questions ─────────────────────────────────────────────────────────

    def _held(self, group: GroupKey, printer_id: int, order: int | None) -> int:
        """The places of those who have waited longer than ``order`` (None: of everybody who waits).

        A printer is one bed however it stands here, so one that already heats, or holds both a
        queue's number and a direct print's, is counted once, and never against itself."""
        held = 0
        seen: set[int] = {printer_id}
        for number, (_, other) in self._waiting.get(group, ()):
            if order is not None and number >= order:
                break
            if other not in seen and other not in self._heating:
                held += self._loads_of(other)[group]
            seen.add(other)
        return held

    def _free(self, group: GroupKey, printer_id: int) -> int:
        """What the group has left for this printer, its own slot left out, nobody's place held."""
        used = self._occupied.get(group, 0)
        if printer_id in self._heating:
            used -= self._loads_of(printer_id)[group]
        return self.cap(group) - used

    def room(self, printer_id: int, order: int | None = None) -> list[GroupKey]:
        """The printer's groups with no room for it; empty = it may start.

        ``order`` is its own number; without one it stands behind everybody who waits."""
        return [
            group
            for group, load in self._loads_of(printer_id).items()
            if self._held(group, printer_id, order) + load > self._free(group, printer_id)
        ]

    def held(self, printer_id: int, order: int | None = None) -> bool:
        """Whether only the places kept for earlier starts stop it: each group by itself has room."""
        return bool(self.room(printer_id, order)) and all(
            load <= self._free(group, printer_id) for group, load in self._loads_of(printer_id).items()
        )

    def load_in(self, printer_id: int, group: GroupKey) -> int:
        """What the printer adds to ``group``; 0 when it is none of its groups."""
        return self._loads_of(printer_id).get(group, 0)

    def occupied(self, group: GroupKey) -> int:
        return self._occupied.get(group, 0)

    def waiting(self, group: GroupKey) -> list[tuple[int, NumberKey]]:
        """Who waits in ``group``, the longest first."""
        return list(self._waiting.get(group, ()))
