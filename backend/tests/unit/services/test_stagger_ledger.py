"""The one arithmetic of the staggered start: sums per group, and who waits longest goes first."""

import random

import pytest

from backend.app.services.stagger_groups import GLOBAL, LoadFacts, StaggerGroupResolver, StaggerSplit
from backend.app.services.stagger_ledger import StaggerLedger

MINI, X1C, H2D = 1, 2, 3
MINI_2 = 4


def farm(loads: dict[int, int], tags: dict[int, set[int]] | None = None, limits: dict[int, int] | None = None):
    """A resolver over printers with these loads; ``tags`` splits them into phases, a printer without one is a wildcard."""
    names = {t: f"Phase {t}" for held in (tags or {}).values() for t in held} | {
        t: f"Phase {t}" for t in (limits or {})
    }
    return StaggerGroupResolver(
        StaggerSplit(by_tags=bool(names), tag_ids=frozenset(names), tag_limits=limits or {}),
        tags_by_printer={p: frozenset(t) for p, t in (tags or {}).items()},
        tag_names=names,
        location_by_printer={},
        parent_by_location={},
        location_names={},
        load_facts={p: LoadFacts("X", load) for p, load in loads.items()},
    )


LOADS = {MINI: 1, MINI_2: 1, X1C: 2, H2D: 4}


@pytest.mark.parametrize(
    "cap,heating,waiting,wants,starts",
    [
        (6, [X1C], [], H2D, True),  # 2 + 4 = 6
        (6, [X1C, MINI], [], H2D, False),  # 3 + 4 = 7
        (6, [X1C, MINI], [H2D], MINI_2, False),  # 3 + 4 held + 1 = 8
        (6, [MINI], [H2D], MINI_2, True),  # 1 + 4 + 1 = 6: the H2D starts beside it
        (3, [], [], H2D, True),  # min(4, 3) = 3: alone
    ],
)
def test_the_table_of_the_spec(cap, heating, waiting, wants, starts):
    ledger = StaggerLedger(farm(LOADS), cap)
    for p in heating:
        ledger.occupy(p)
    for order, p in enumerate(waiting):
        ledger.wait(("queue", p), order)
    assert ledger.room(wants) == ([] if starts else [GLOBAL])


def test_the_older_one_starts_where_the_younger_left_it_room():
    ledger = StaggerLedger(farm(LOADS), 6)
    ledger.occupy(MINI)
    ledger.wait(("queue", H2D), 1)
    ledger.occupy(MINI_2)
    assert ledger.room(H2D, 1) == []


def test_a_printer_heavier_than_the_cap_starts_alone_and_fills_it():
    ledger = StaggerLedger(farm(LOADS), 3)
    ledger.occupy(MINI)
    assert ledger.room(H2D) == [GLOBAL]
    ledger.vacate(MINI)
    assert ledger.room(H2D) == []
    ledger.occupy(H2D)
    assert (ledger.load_in(H2D, GLOBAL), ledger.occupied(GLOBAL)) == (3, 3)
    assert ledger.room(MINI) == [GLOBAL]


def test_a_start_without_leave_goes_over_the_cap_and_the_next_waits():
    ledger = StaggerLedger(farm(LOADS), 6)
    for p in (H2D, X1C, MINI):
        ledger.occupy(p)
    assert ledger.occupied(GLOBAL) == 7
    assert ledger.room(MINI_2) == [GLOBAL]


def test_a_printers_own_slot_and_numbers_never_count_against_it():
    ledger = StaggerLedger(farm(LOADS), 4)
    ledger.occupy(H2D)
    ledger.wait(("queue", H2D), 1)
    ledger.wait(("direct", H2D), 2)
    assert ledger.room(H2D, 1) == []
    assert ledger.room(H2D, 2) == []


def test_one_printer_is_counted_once_however_it_stands_there():
    """Its slot, its queue number and its direct one are one bed that will heat once."""
    ledger = StaggerLedger(farm(LOADS), 5)
    ledger.wait(("queue", H2D), 1)
    ledger.wait(("direct", H2D), 2)
    assert ledger.room(MINI) == []
    ledger.occupy(H2D)
    assert ledger.room(MINI) == []
    assert ledger.room(X1C) == [GLOBAL]


def test_a_number_is_kept_dropped_and_listed_in_order():
    ledger = StaggerLedger(farm(LOADS), 6)
    ledger.wait(("queue", X1C), 7)
    ledger.wait(("direct", H2D), 3)
    assert ledger.waiting(GLOBAL) == [(3, ("direct", H2D)), (7, ("queue", X1C))]
    ledger.unwait(("direct", H2D))
    ledger.unwait(("direct", H2D))  # repeat-safe
    assert ledger.waiting(GLOBAL) == [(7, ("queue", X1C))]


def test_held_tells_a_held_place_from_a_full_group():
    ledger = StaggerLedger(farm(LOADS), 6)
    ledger.occupy(X1C)
    ledger.occupy(MINI)
    ledger.wait(("queue", H2D), 1)
    assert ledger.held(MINI_2) is True
    assert ledger.held(H2D, 1) is False  # the group itself is too full for it
    ledger.vacate(X1C)
    assert ledger.held(MINI_2) is False  # it may start


def test_a_wildcard_carries_its_whole_load_into_every_group():
    ledger = StaggerLedger(farm({1: 1, 2: 1, 9: 4}, {1: {1}, 2: {2}}), 4)
    ledger.occupy(9)
    assert ledger.occupied((1, None)) == ledger.occupied((2, None)) == 4
    assert ledger.room(1) == [(1, None)]
    ledger.vacate(9)
    ledger.occupy(1)
    assert ledger.room(9) == [(1, None)]


def test_each_group_has_its_own_cap():
    ledger = StaggerLedger(farm({1: 4, 2: 4}, {1: {1}, 2: {2}}, {1: 3}), 6)
    ledger.occupy(1)
    ledger.occupy(2)
    assert (ledger.occupied((1, None)), ledger.occupied((2, None))) == (3, 4)


def _random_farm(rng: random.Random, loads):
    printers = range(1, rng.randint(2, 14))
    phases = rng.randint(0, 3)
    tags = {p: {rng.randint(1, phases)} for p in printers if phases and rng.random() < 0.8}
    limits = {t: rng.randint(1, 12) for t in range(1, phases + 1) if rng.random() < 0.6}
    return farm({p: loads(rng) for p in printers}, tags, limits), list(printers), rng.randint(1, 12)


def test_loads_of_one_equal_todays_count():
    """Nobody waiting and every load 1: exactly «fewer heating than the cap», in every group."""
    rng = random.Random(20261222)
    for _ in range(500):
        resolver, printers, cap = _random_farm(rng, lambda _r: 1)
        heating = [p for p in printers if rng.random() < 0.5]
        ledger = StaggerLedger(resolver, cap)
        for p in heating:
            ledger.occupy(p)
        for p in printers:
            count_says = all(
                sum(1 for q in heating if q != p and g in resolver.groups_for(q)) < resolver.cap_for(g, cap)
                for g in resolver.groups_for(p)
            )
            assert (ledger.room(p) == []) is count_says


def test_the_oldest_always_gets_its_turn():
    """Once it is the oldest, nothing that starts later can hold it: it starts when those before it are done."""
    rng = random.Random(4)
    for _ in range(300):
        resolver, printers, cap = _random_farm(rng, lambda r: r.randint(1, 9))
        ledger = StaggerLedger(resolver, cap)
        heating: set[int] = set()
        waiting: dict[int, int] = {}
        before: dict[int, set[int]] = {}  # the oldest -> who was heating when it became the oldest
        for order in range(120):
            idle = [p for p in printers if p not in heating and p not in waiting]
            if idle and (not heating or rng.random() < 0.6):
                p = rng.choice(idle)
                waiting[p] = order
                ledger.wait(("queue", p), order)
            elif heating:
                p = rng.choice(sorted(heating))
                heating.remove(p)
                ledger.vacate(p)
            for p in sorted(waiting, key=waiting.get):
                if not ledger.room(p, waiting[p]):
                    ledger.unwait(("queue", p))
                    ledger.occupy(p)
                    heating.add(p)
                    del waiting[p]
            for g in resolver.universe:
                assert ledger.occupied(g) <= resolver.cap_for(g, cap)
            if waiting:
                oldest = min(waiting, key=waiting.get)
                seen = before.setdefault(oldest, set(heating))
                seen &= heating
                assert seen, f"printer {oldest} is held by those who started after it"
            before = {p: seen for p, seen in before.items() if p in waiting}


def test_the_running_sums_equal_the_plain_count():
    """What heats + the places of those ahead + the own load, each printer once -- against sets, over random farms."""
    rng = random.Random(17)
    for _ in range(400):
        pids = list(range(1, rng.randint(3, 8)))
        resolver = _FakeResolver(
            groups={pid: frozenset(rng.sample([(1, None), (2, None), (3, None)], rng.randint(1, 3))) for pid in pids},
            loads={pid: rng.randint(1, 7) for pid in pids},
        )
        cap = rng.randint(1, 12)
        ledger = StaggerLedger(resolver, cap)
        heating, numbers = set(), {}
        for step in range(25):
            pid, key = rng.choice(pids), (rng.choice(["queue", "direct"]), rng.choice(pids))
            action = rng.randrange(4)
            if action == 0:
                ledger.occupy(pid)
                heating.add(pid)
            elif action == 1:
                ledger.vacate(pid)
                heating.discard(pid)
            elif action == 2:
                ledger.wait(key, step)
                numbers[key] = step
            else:
                ledger.unwait(key)
                numbers.pop(key, None)
            asker, order = rng.choice(pids), rng.choice([None, rng.randint(0, 25)])
            full = set()
            for group in resolver.groups_for(asker):
                ahead = {p for (_door, p), number in numbers.items() if order is None or number < order}
                taken = sum(
                    min(resolver.load_for(p), cap)
                    for p in (heating | ahead) - {asker}
                    if group in resolver.groups_for(p)
                )
                if taken + min(resolver.load_for(asker), cap) > cap:
                    full.add(group)
            assert set(ledger.room(asker, order)) == full


class _FakeResolver:
    def __init__(self, groups, loads):
        self.groups, self.loads = groups, loads

    def groups_for(self, printer_id):
        return self.groups[printer_id]

    def cap_for(self, key, global_cap):
        return global_cap

    def load_for(self, printer_id):
        return self.loads[printer_id]
