"""Whoever waits longest for a staggered start goes first: the numbers of the live gate."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.app.services import print_scheduler as ps, stagger_gate
from backend.app.services.print_scheduler import PrintScheduler
from backend.app.services.stagger_groups import LoadFacts, StaggerGroupResolver, StaggerSplit

H2D, LIGHT = 1, [2, 3, 4, 5, 6, 7, 8]


def _farm(loads: dict[int, int] | None = None, *, tags: dict[int, set[int]] | None = None) -> StaggerGroupResolver:
    names = {1: "Phase 1", 2: "Phase 2"}
    return StaggerGroupResolver(
        StaggerSplit(by_tags=tags is not None, tag_ids=frozenset(names) if tags is not None else frozenset()),
        tags_by_printer={pid: frozenset(own) for pid, own in (tags or {}).items()},
        tag_names=names,
        location_by_printer={},
        parent_by_location={},
        location_names={},
        load_facts={pid: LoadFacts(None, load) for pid, load in (loads or {}).items()},
    )


@pytest.fixture
def scheduler(monkeypatch):
    fake = SimpleNamespace(
        get_status=lambda pid: SimpleNamespace(state="PREPARE", temperatures={"bed": 20, "bed_target": 60}),
        get_printer=lambda pid: SimpleNamespace(name=f"P{pid}"),
    )
    monkeypatch.setattr(ps, "printer_manager", fake)
    monkeypatch.setattr(stagger_gate, "printer_manager", fake)
    monkeypatch.setattr(ps.ws_manager, "send_stagger_changed", AsyncMock())
    return PrintScheduler()


def _heat(scheduler, *printers: int) -> None:
    for printer_id in printers:
        scheduler.stagger.observed(printer_id, 300)


def _cool(scheduler, printer_id: int) -> None:
    scheduler.stagger.slots = [s for s in scheduler.stagger.slots if s.printer_id != printer_id]


def _wired(scheduler, resolver, concurrent):
    return (
        patch.object(ps, "async_session"),
        patch.object(scheduler, "_get_stagger_settings", AsyncMock(return_value=(True, concurrent, 300, True))),
        patch.object(scheduler, "_get_printer", AsyncMock(return_value=None)),
        patch.object(scheduler, "_load_stagger_resolver", AsyncMock(return_value=resolver)),
    )


def test_a_place_freed_by_one_light_printer_is_kept_for_the_heavy_one(scheduler):
    farm, gate = _farm({H2D: 4}), scheduler.stagger
    _heat(scheduler, 2, 3, 4)
    assert gate.ask(("queue", H2D), farm, 6)
    assert gate.ask(("queue", 5), farm, 6)  # three free units, and they are the heavy printer's
    _cool(scheduler, 2)
    assert gate.ask(("queue", 5), farm, 6)
    assert not gate.ask(("queue", H2D), farm, 6)


def test_a_number_is_kept_over_the_questions_and_ends_with_the_place(scheduler):
    farm, gate = _farm(), scheduler.stagger
    _heat(scheduler, 2)
    gate.ask(("queue", 3), farm, 1)
    first = dict(gate.numbers)
    gate.ask(("queue", 4), farm, 1)
    gate.ask(("queue", 3), farm, 1)
    assert gate.numbers[("queue", 3)] == first[("queue", 3)]
    gate.prepare(3, "a", 300)
    assert ("queue", 3) not in gate.numbers


def test_a_question_without_a_number_stands_behind_everybody(scheduler):
    farm, gate = _farm(), scheduler.stagger
    _heat(scheduler, 2)
    gate.ask(("queue", 3), farm, 1)
    _cool(scheduler, 2)
    before = dict(gate.numbers)
    assert gate.peek(4, farm, 1)
    assert not gate.peek(3, farm, 1)  # the place is kept for this very printer
    assert gate.numbers == before


def test_the_pass_drops_only_the_queue_numbers_that_did_not_ask(scheduler):
    farm, gate = _farm(), scheduler.stagger
    for key in [("queue", 3), ("queue", 4), ("direct", 5)]:
        gate.ask(key, farm, 1)
    gate.finish_pass({4})
    assert set(gate.numbers) == {("queue", 4), ("direct", 5)}


def test_a_wildcard_no_longer_starves(scheduler):
    """Untagged, it needs both phases at once; before, each free moment of one phase went to its own printers."""
    farm, gate = _farm(tags={2: {1}, 3: {1}, 4: {2}, 5: {2}}), scheduler.stagger
    _heat(scheduler, 2, 4)
    assert gate.ask(("queue", 9), farm, 1)
    _cool(scheduler, 2)
    assert gate.ask(("queue", 3), farm, 1)  # phase 1 is free and kept
    _cool(scheduler, 4)
    assert gate.ask(("queue", 5), farm, 1)
    assert not gate.ask(("queue", 9), farm, 1)


async def test_a_direct_print_cannot_take_a_place_already_given(scheduler):
    farm = _farm()
    assert not scheduler.stagger.ask(("queue", 3), farm, 1)  # given, not yet taken

    async def _sleep(_):
        raise TimeoutError("still waiting")

    a, b, c, d = _wired(scheduler, farm, 1)
    with a, b, c, d, patch.object(ps.asyncio, "sleep", _sleep), pytest.raises(TimeoutError):
        await scheduler.acquire_stagger_slot(4, "direct")
    assert scheduler.stagger.slots == []
    assert set(scheduler.stagger.numbers) == {("queue", 3)}  # the wait ended, its number with it


async def test_a_direct_and_a_queued_number_of_one_printer_do_not_block_each_other(scheduler):
    farm = _farm({H2D: 4})
    scheduler.stagger.ask(("queue", H2D), farm, 6)
    a, b, c, d = _wired(scheduler, farm, 6)
    with a, b, c, d:
        assert await scheduler.acquire_stagger_slot(H2D, "direct") is True
    assert [s.printer_id for s in scheduler.stagger.slots] == [H2D]


async def test_strict_mode_refuses_a_held_place(scheduler):
    farm = _farm({H2D: 4})
    _heat(scheduler, 2, 3, 4)
    scheduler.stagger.ask(("queue", H2D), farm, 6)
    a, b, c, d = _wired(scheduler, farm, 6)
    with a, b, c, d:
        assert await scheduler.stagger_blocks(5) is True  # 3 heat, room for 3 more, all of it kept
        scheduler.stagger.drop(("queue", H2D))
        assert await scheduler.stagger_blocks(5) is False


def test_the_stored_reason_names_the_group_and_no_printer(scheduler):
    farm = _farm({H2D: 4}, tags={H2D: {1}, 2: {1}, 3: {1}, 4: {1}, 5: {1}})
    _heat(scheduler, 2, 3, 4)
    said = []
    for printer_id in (H2D, 5):
        key = ("queue", printer_id)
        full = scheduler.stagger.ask(key, farm, 6)
        said.append(scheduler._stagger_reason(key, full, farm, 6))
    assert said == [
        "Staggered start [Phase 1]: waiting for room",
        "Staggered start [Phase 1]: an earlier start goes first",
    ]


async def _state(scheduler, farm, concurrent):
    a, b, c, d = _wired(scheduler, farm, concurrent)
    with a, b, c, d:
        return await scheduler.get_stagger_state_snapshot(db=None)


async def test_the_state_counts_loads_and_names_who_waits(scheduler):
    farm = _farm({H2D: 4, 2: 2})
    _heat(scheduler, 2, 3)
    scheduler.stagger.ask(("queue", H2D), farm, 6)
    scheduler.stagger.ask(("queue", 5), farm, 6)
    state = await _state(scheduler, farm, 6)
    (group,) = state["groups"]
    assert state["loads_uneven"] is True
    assert (group["cap"], group["occupied"], group["free_slots"]) == (6, 3, 3)
    assert {s["printer_id"]: s["load"] for s in group["slots"]} == {2: 2, 3: 1}
    waiting = group["waiting"]
    assert [(w["printer_id"], w["printer_name"], w["load"]) for w in waiting] == [(H2D, "P1", 4), (5, "P5", 1)]
    assert waiting[0]["order"] < waiting[1]["order"]


async def test_the_countdown_aims_at_the_first_who_waits(scheduler, monkeypatch):
    farm = _farm({H2D: 4})
    _heat(scheduler, 2, 3, 4, 5)
    left = {2: 10, 3: 20, 4: 30, 5: 40}
    monkeypatch.setattr(scheduler.stagger, "seconds_to_free", lambda slot, _wait: left[slot.printer_id])

    async def countdown(concurrent=6):
        return (await _state(scheduler, farm, concurrent))["groups"][0]["next_free_in_seconds"]

    assert await countdown() is None  # room, and nobody waits
    assert await countdown(4) == 10  # full, nobody waits: the next release
    scheduler.stagger.ask(("queue", H2D), farm, 6)
    assert await countdown() == 20  # 4 heat, the heavy one needs two of them gone
    _cool(scheduler, 2)
    _cool(scheduler, 3)
    assert await countdown() is None  # it already fits here
