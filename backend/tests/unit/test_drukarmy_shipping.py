"""Whose a PrintArmy report is, where a waybill goes, when a take is over (spec drukarmy-shipping, §3, §4, §6)."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from backend.app.services.drukarmy_shipping import Sent, There, closing, key, over, waybill, whose

WENT = datetime(2026, 12, 30, 10, 0)
MINE = Sent(quantity=20, waybill="20 4500 1234", known=(), sent_at=None)
SITE = There(number=7, code="DA7F", sent=20, waybill="2045001234", method="np", created_at=WENT + timedelta(seconds=4))
BARE = {"waybill": ""}


@pytest.mark.parametrize(
    ("number", "method", "made"),
    [
        (None, "np", ""),
        ("  ", "np", ""),
        ("20 4500 1234", "np", "2045001234"),
        ("20-4500.1234", "np", "2045001234"),
        ("20 4500 1234", "datn", "20 4500 1234"),
        (" da12 ", "datn", "DA12"),
        ("a 1", "np", "A1"),
        ("Львів, від Олени", "datn", "Львів, від Олени"),
    ],
)
def test_a_number_as_printarmy_keeps_it(number, method, made):
    assert key(number, method) == made


@pytest.mark.parametrize(
    ("mine", "there", "answer"),
    [
        (MINE, SITE, "mine"),
        (replace(MINE, sent_at=WENT), SITE, "mine"),
        (MINE, replace(SITE, sent=19), "other"),
        (replace(MINE, known=(7,)), SITE, "other"),
        # Without a waybill it is ours only if one of ours went out and this one came after it.
        (replace(MINE, **BARE), replace(SITE, **BARE), "ask"),
        (replace(MINE, **BARE, sent_at=WENT), replace(SITE, **BARE), "mine"),
        (replace(MINE, **BARE, sent_at=WENT), replace(SITE, **BARE, created_at=WENT - timedelta(minutes=2)), "mine"),
        (replace(MINE, **BARE, sent_at=WENT), replace(SITE, **BARE, created_at=WENT - timedelta(hours=1)), "ask"),
        (replace(MINE, **BARE, sent_at=WENT), replace(SITE, **BARE, created_at=None), "ask"),
        # Its own code stands for «another way»: none.
        (replace(MINE, **BARE, sent_at=WENT), replace(SITE, waybill="DA7F", method="datn"), "mine"),
        (replace(MINE, waybill="DA7F"), replace(SITE, waybill="DA7F", method="datn"), "ask"),
        (replace(MINE, **BARE, sent_at=WENT), SITE, "ask"),
        (MINE, replace(SITE, **BARE), "ask"),
        (MINE, replace(SITE, waybill="59000"), "ask"),
    ],
)
def test_is_it_the_one_we_sent(mine, there, answer):
    assert whose(mine, there) == answer


def pair(ours, theirs, agreed, *, method="np", code=None, freeing=None, unshared=None):
    return waybill(ours, theirs, agreed, method=method, code=code, freeing=freeing, unshared=unshared)


@pytest.mark.parametrize(
    ("ours", "theirs", "agreed", "move"),
    [
        ("1", "1", "1", "nothing"),
        (None, None, "", "nothing"),
        ("20 4500 1234", "2045001234", "2045001234", "nothing"),
        ("2", "1", "1", "send"),
        ("1", None, "", "send"),
        (None, "1", "1", "send"),
        ("1", "2", "1", "write"),
        (None, "1", "", "write"),
        ("1", None, "1", "write"),
        ("2", "2", "1", "remember"),
        (None, None, "1", "remember"),
        ("2", "3", "1", "differs"),
        (None, "3", "1", "differs"),
        # Never compared: a number beats none, two numbers are a person's to settle.
        ("1", "1", None, "remember"),
        (None, None, None, "remember"),
        ("1", None, None, "send"),
        (None, "1", None, "write"),
        ("1", "2", None, "differs"),
    ],
)
def test_where_a_waybill_goes(ours, theirs, agreed, move):
    assert pair(ours, theirs, agreed) == move


def test_another_way_gets_its_code():
    assert pair(None, "DA7F", "", method="datn") == "write"
    assert pair("20 4500", "204500", "20 4500", method="datn") == "write"


@pytest.mark.parametrize("agreed", ["", None])
def test_a_number_takes_the_place_of_their_code(agreed):
    """PrintArmy puts its code where a parcel has no waybill, so nobody wrote anything there."""
    how = {"method": "datn", "code": "da7f"}
    assert pair("2", "DA7F", agreed, **how) == "send"
    assert pair(None, "DA7F", agreed, **how) == "write"
    assert pair("2", "DA7F", agreed, unshared="2", **how) == "nothing"
    assert pair("2", "3", agreed, **how) == "differs"


@pytest.mark.parametrize("theirs", [None, "1"])
def test_a_number_being_freed_is_no_change_of_theirs(theirs):
    """BamDude took it off itself, or PrintArmy put it back with a save."""
    assert pair("2", theirs, "1", freeing="1") == "send"
    assert pair("2", "3", "1", freeing="1") == "differs"
    assert pair(None, None, "1", freeing="1") == "remember"


def test_a_number_that_stays_here():
    assert pair("1", None, "", unshared="1") == "nothing"
    assert pair("1", "DA7F", "DA7F", method="datn", unshared="1") == "nothing"
    assert pair("2", None, "", unshared="1") == "send"
    assert pair("1", "1", "", unshared="1") == "remember"


def test_two_that_differ_wait_for_the_next_change_here():
    """The pair a person was shown is remembered as theirs and as the one that stays here."""
    assert pair("2", "3", "3", unshared="2") == "nothing"
    assert pair("4", "3", "3", unshared="2") == "send"
    assert pair("3", "3", "3", unshared="2") == "nothing"
    assert pair(None, "3", "3", unshared="") == "nothing"


def test_a_take_that_is_over():
    assert over("fulfilled", 20, 20)
    assert over("accepted", 20, 25)
    assert over("cancelled", 20, 0)
    assert not over("fulfilled", 20, 12)
    assert not over("accepted", 0, 0)
    assert not over("rejected", 20, 20)


@pytest.mark.parametrize("order", ["active", "completed", "cancelled", None])
def test_the_way_into_the_archive(order):
    """By what the order is, whatever was before; a deleted one leaves what it had."""

    def step(was: str | None, *, over: bool = False, waits: bool = False) -> str | None:
        return closing(order, was, over=over, waits=waits)

    anew = {"active": None, "completed": "due", "cancelled": "left", None: None}[order]
    assert step(None) == anew
    assert step("due") == {"active": None, "completed": "due"}.get(order, "left")
    assert step("due", over=True) == step("due", waits=True) == (None if order == "active" else "due")
    assert step(None, over=True) == ("due" if order in ("completed", "cancelled") else None)
    for once in ("done", "left"):
        assert step(once, over=True) == (None if order == "active" else once)
