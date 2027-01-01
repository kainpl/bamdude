"""The list in force from afar and how long it lasts."""

from datetime import datetime, timedelta

import pytest

from backend.app.services.remote_access.groups import ACTIONS, CLOSED
from backend.app.services.remote_access.rules import RemoteRules, Term, steady_clock

DEFAULTS = {key: action.default for key, action in ACTIONS.items()}


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def rules(clock):
    return RemoteRules(clock=clock)


def test_what_the_portal_does_not_name_is_as_by_default(rules):
    rules.take({"print": "view"}, None, None)
    assert rules.limits().states == {**DEFAULTS, "print": "view"}


def test_what_the_release_does_not_know_changes_nothing(rules):
    taken = rules.take(
        {"people": "full", "teleport": "full", "camera": "view", "plugs": 7, "files": "view"}, None, None
    )
    assert rules.limits().states == {**DEFAULTS, "files": "view"}
    assert sorted(taken.ignored) == ["camera=view", "people=full", "plugs=7", "teleport=full"]
    assert not rules.limits().allows("users:create")


def test_a_list_that_is_no_list_is_the_default_one(rules):
    assert rules.take(None, None, None).ignored == ("None",)
    assert rules.limits().states == DEFAULTS


def test_a_wider_list_is_told_and_a_narrower_one_is_not(rules):
    assert rules.take({"settings": "full", "workshop": "hidden"}, None, None).widened == ("settings",)
    assert rules.take({"settings": "full", "workshop": "hidden"}, None, None).widened == ()
    assert rules.take({"settings": "full", "workshop": "view"}, None, None).widened == ("workshop",)
    assert rules.take({}, None, None).widened == ("workshop",)


def test_a_list_widened_while_the_farm_was_off_is_told_as_well(rules):
    rules.restore({**DEFAULTS, "files": "view"})
    assert not rules.open_now()
    assert not rules.limits().allows("library:upload")
    assert rules.take({}, None, None).widened == ("files",)


def test_before_the_first_list_nothing_is_possible(rules):
    assert rules.limits() is CLOSED
    assert not rules.open_now()
    assert rules.seconds_left() is None


def test_the_end_is_exact(rules, clock):
    rules.take({}, 10, None)
    clock.now += 9.999
    assert rules.open_now()
    assert rules.seconds_left() == pytest.approx(0.001)
    clock.now += 0.001
    assert not rules.open_now()
    assert rules.seconds_left() == 0


def test_no_end(rules, clock):
    rules.take({}, None, None)
    clock.now += 10**9
    assert rules.open_now()
    assert rules.seconds_left() is None


@pytest.mark.parametrize("seconds", [0, -5, float("nan"), "60", True])
def test_a_term_that_is_over_or_makes_no_sense_opens_nothing(rules, seconds):
    rules.take({}, seconds, None)
    assert not rules.open_now()


def test_a_longer_term_taken_in_time_leaves_no_gap(rules, clock):
    rules.take({}, 10, None)
    clock.now += 9.9
    rules.take({"print": "view"}, 3600, None)
    clock.now += 0.2
    assert rules.open_now()
    assert rules.limits().states["print"] == "view"


def test_closing_ends_the_term_and_keeps_the_list_for_work_already_begun(rules):
    rules.take({"files": "view"}, None, None)
    rules.close()
    assert not rules.open_now()
    assert rules.limits().states["files"] == "view"


def test_the_computers_date_has_nothing_to_do_with_it(rules, clock, monkeypatch):
    import time

    rules.take({}, 60, Term(datetime(2027, 1, 1), datetime(2027, 1, 1) + timedelta(minutes=1)))
    monkeypatch.setattr(time, "time", lambda: 9e9)
    assert rules.open_now()
    assert rules.term.until == datetime(2027, 1, 1, 0, 1)


def test_the_clock_goes_forward_and_never_by_the_date():
    first = steady_clock()
    assert steady_clock() >= first
