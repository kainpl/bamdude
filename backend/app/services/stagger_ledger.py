"""The one arithmetic of the staggered start (spec stagger-printer-load §2-§4).

A group's limit counts the loads of the printers heating in it, and whoever waits longest goes
first: a start may take only what is left after the places of everybody who has waited longer in
a group they share. ``room(printer)`` answers which of its groups have no room for it.

No database, no clock. The live gate (``services/stagger_gate.py``) asks it about the slots and
numbers it holds, the forecast and the rebalancer's replay about theirs (``SimulatedStagger``, the
same count over simulated time), so none of them has an arithmetic of its own. A printer heavier than a group's whole limit counts as the limit: it heats
there alone, instead of never.
"""

from __future__ import annotations

import heapq
from bisect import bisect_left, insort
from collections.abc import Mapping
from typing import Protocol

from backend.app.services.stagger_groups import GroupKey

#: Who holds a waiting number: (its door, printer id). The doors: "queue", "direct", and one per webhook start.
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
        #: Per group: the places of everybody who waits and does not heat, each printer once.
        self._held_by_all: dict[GroupKey, int] = {}
        #: How many numbers a printer has: its queue's, a direct print's, or both.
        self._numbers_of: dict[int, int] = {}

    def _loads_of(self, printer_id: int) -> dict[GroupKey, int]:
        loads = self._loads.get(printer_id)
        if loads is None:
            load = self._resolver.load_for(printer_id)
            loads = self._loads[printer_id] = {g: min(load, self.cap(g)) for g in self._resolver.groups_for(printer_id)}
        return loads

    def cap(self, group: GroupKey) -> int:
        return self._resolver.cap_for(group, self._concurrent)

    # ── who heats, who waits ──────────────────────────────────────────────

    def _hold(self, printer_id: int, sign: int) -> None:
        for group, load in self._loads_of(printer_id).items():
            self._held_by_all[group] = self._held_by_all.get(group, 0) + sign * load

    def occupy(self, printer_id: int) -> None:
        """The printer heats; its own earlier place is this one."""
        if printer_id in self._heating:
            return
        self._heating.add(printer_id)
        if printer_id in self._numbers_of:
            self._hold(printer_id, -1)
        for group, load in self._loads_of(printer_id).items():
            self._occupied[group] = self._occupied.get(group, 0) + load

    def vacate(self, printer_id: int) -> None:
        if printer_id not in self._heating:
            return
        self._heating.discard(printer_id)
        if printer_id in self._numbers_of:
            self._hold(printer_id, 1)
        for group, load in self._loads_of(printer_id).items():
            self._occupied[group] -= load

    def wait(self, key: NumberKey, order: int) -> None:
        """``key`` stands in line with this number; a second call replaces it."""
        self.unwait(key)
        self._numbers[key] = order
        if key[1] not in self._numbers_of and key[1] not in self._heating:
            self._hold(key[1], 1)
        self._numbers_of[key[1]] = self._numbers_of.get(key[1], 0) + 1
        for group in self._loads_of(key[1]):
            insort(self._waiting.setdefault(group, []), (order, key))

    def unwait(self, key: NumberKey) -> None:
        order = self._numbers.pop(key, None)
        if order is None:
            return
        self._numbers_of[key[1]] -= 1
        if not self._numbers_of[key[1]]:
            del self._numbers_of[key[1]]
            if key[1] not in self._heating:
                self._hold(key[1], -1)
        for group in self._loads_of(key[1]):
            self._waiting[group].remove((order, key))

    # ── questions ─────────────────────────────────────────────────────────

    def _held(self, group: GroupKey, printer_id: int, order: int | None) -> int:
        """The places of those who have waited longer than ``order`` (None: of everybody who waits).

        A printer is one bed however it stands here, so one that already heats, or holds both a
        queue's number and a direct print's, is counted once, and never against itself."""
        if order is None:
            own = printer_id in self._numbers_of and printer_id not in self._heating
            return self._held_by_all.get(group, 0) - (self._loads_of(printer_id)[group] if own else 0)
        held = 0
        seen: set[int] = {printer_id}
        for number, (_, other) in self._waiting.get(group, ()):
            if number >= order:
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

    @property
    def groups_waited_for(self) -> int:
        return sum(1 for line in self._waiting.values() if line)

    def waiting(self, group: GroupKey) -> list[tuple[int, NumberKey]]:
        """Who waits in ``group``, the longest first."""
        return list(self._waiting.get(group, ()))


class SimulatedStagger:
    """The ledger over simulated time, shared by the forecast's walk and the rebalancer's replay.

    A start that finds no room leaves the walk's own schedule and stands here, by number: the place
    kept for an earlier start goes when that one starts, not at a moment anybody can name, so there is
    no «earliest moment» to come back at. At one moment the ends of windows come first, then those who
    stand, the longest first (``ready``), then the walk's new starts (``arrive``).
    """

    def __init__(
        self, resolver: Resolver, concurrent: int, live: Mapping[int, float], waiting: Mapping[int, int]
    ) -> None:
        """``live``: printer → when its window ends; ``waiting``: printer → its live number. Every printer
        in ``waiting`` must ``arrive`` at 0 -- a number without a start would close its groups for good."""
        self._ledger = StaggerLedger(resolver, concurrent)
        self._end_of: dict[int, float] = {}
        self._ends: list[tuple[float, int]] = []
        #: Who arrived and found no room, the longest first.
        self._line: list[tuple[int, int]] = []
        self._standing: set[int] = set()
        self._order_of = dict(waiting)
        self._next = max(waiting.values(), default=0) + 1
        self._room_came = False
        #: Questions answered so far -- the work a caller may charge for.
        self.asked = 0
        for printer_id, end in live.items():
            self._open(printer_id, float(end))
        for printer_id, order in waiting.items():
            self._ledger.wait(("queue", printer_id), order)

    def _open(self, printer_id: int, end: float) -> None:
        self._end_of[printer_id] = end
        heapq.heappush(self._ends, (end, printer_id))
        self._ledger.occupy(printer_id)

    def _until(self, t: float) -> None:
        """Close the windows that have ended by ``t``."""
        while self._ends and self._ends[0][0] <= t:
            end, printer_id = heapq.heappop(self._ends)
            if self._end_of.get(printer_id) == end:  # else its window was opened anew
                del self._end_of[printer_id]
                self._ledger.vacate(printer_id)
                self._room_came = True

    def _has_room(self, printer_id: int, order: int) -> list[GroupKey]:
        self.asked += 1
        return self._ledger.room(printer_id, order)

    def arrive(self, t: float, printer_id: int) -> bool:
        """The printer wants to start at ``t``: True = it may; else it stands in line from now."""
        self._until(t)
        order = self._order_of.get(printer_id)
        if order is None:
            order = self._order_of[printer_id] = self._next
            self._next += 1
            self._ledger.wait(("queue", printer_id), order)
        if not self._has_room(printer_id, order):
            return True
        if printer_id not in self._standing:
            self._standing.add(printer_id)
            insort(self._line, (order, printer_id))
        return False

    def start(self, t: float, printer_id: int, window: float) -> None:
        """It starts: its number is over and its window open for ``window`` seconds."""
        self.drop(printer_id)
        self._open(printer_id, t + window)

    def stands(self, printer_id: int) -> bool:
        return printer_id in self._standing

    def next_end(self) -> float | None:
        """When the next window ends, if anybody stands in line for it."""
        while self._ends and self._end_of.get(self._ends[0][1]) != self._ends[0][0]:
            heapq.heappop(self._ends)
        return self._ends[0][0] if self._line and self._ends else None

    def ready(self, t: float) -> int | None:
        """The longest-standing printer with room at ``t``; ask again after each start, until None."""
        self._until(t)
        if not self._room_came:
            return None  # nothing ended since the last None: a start gives nobody room
        closed: set[GroupKey] = set()
        for order, printer_id in self._line:
            full = self._has_room(printer_id, order)
            if not full:
                return printer_id
            # Its own place does not fit there, so nothing behind it does either.
            closed.update(full)
            if len(closed) == self._ledger.groups_waited_for:
                break
        self._room_came = False
        return None

    def drop(self, printer_id: int) -> None:
        """The printer wants no start any more."""
        order = self._order_of.pop(printer_id, None)
        if order is None:
            return
        self._ledger.unwait(("queue", printer_id))
        if printer_id in self._standing:
            self._standing.remove(printer_id)
            del self._line[bisect_left(self._line, (order, printer_id))]
        self._room_came = True
