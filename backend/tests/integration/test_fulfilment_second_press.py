"""Pressing «Execute» again issues nothing twice (spec drukarmy-shipping, §1).

The window names the newest document of the order it saw when it was opened. A newer one means that an
answer was lost on its way to the browser, or that somebody else was faster: nothing is done, and the
answer names it."""

from __future__ import annotations

import pytest

from backend.tests.fixtures.order_shop import Shop, shop  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def _since(answer) -> dict:
    assert answer.status_code == 409, answer.text
    detail = answer.json()["detail"]
    assert detail["error"] == "order_document_since" and detail["message"]
    return detail


async def test_the_same_press_again(shop: Shop):  # noqa: F811
    line = await shop.line(20)
    await shop.printed(8, line)
    body = await shop.window(line, receive=2, issue=2)
    assert body["seen"] == {"issue_id": 0, "write_off_id": 0}
    assert (await shop.press(body)).status_code == 200
    detail = _since(await shop.press(body))
    assert (detail["issue_code"], detail["issue_units"], detail["write_off_code"]) == ("DN-0001", 2, None)
    assert detail["issue_id"] == 1 and "DN-0001" in detail["message"]
    assert await shop.documents() == (1, 0)


async def test_the_press_that_also_completed(shop: Shop):  # noqa: F811
    """The person reads about their note, not that the order is no longer active."""
    line = await shop.line(2)
    await shop.printed(2, line)
    body = {**await shop.window(line, receive=2, issue=2), "complete": True}
    assert (await shop.press(body)).status_code == 200
    assert _since(await shop.press(body))["issue_code"] == "DN-0001"
    assert await shop.status() == "completed" and await shop.documents() == (1, 0)


async def test_two_people(shop: Shop):  # noqa: F811
    """Both windows were opened before either press."""
    line = await shop.line(20)
    await shop.printed(8, line)
    mine, theirs = await shop.window(line, receive=5, issue=5), await shop.window(line, receive=3, issue=3)
    assert (await shop.press(mine)).status_code == 200
    assert _since(await shop.press(theirs))["issue_units"] == 5
    assert await shop.documents() == (1, 0)


async def test_a_write_off_too(shop: Shop):  # noqa: F811
    line = await shop.line(20)
    await shop.printed(8, line)
    body = {**await shop.window(line, receive=4, write_off=1), "write_off_note": "dropped"}
    assert (await shop.press(body)).status_code == 200
    detail = _since(await shop.press(body))
    assert (detail["write_off_code"], detail["issue_id"], detail["issue_code"]) == ("WO-0001", None, None)
    assert "WO-0001" in detail["message"]
    assert await shop.documents() == (0, 1)


async def test_a_new_window_goes_on(shop: Shop):  # noqa: F811
    line = await shop.line(20)
    await shop.printed(8, line)
    assert (await shop.press(await shop.window(line, receive=2, issue=2))).status_code == 200
    body = await shop.window(line, receive=2, issue=2)
    assert body["seen"] == {"issue_id": 1, "write_off_id": 0}
    assert (await shop.press(body)).status_code == 200
    assert await shop.documents() == (2, 0)


async def test_what_makes_no_document_hides_none(shop: Shop):  # noqa: F811
    """A receipt has no document of its own; a note made meanwhile stops it, too."""
    line = await shop.line(20)
    await shop.printed(8, line)
    old = await shop.window(line, receive=2)
    assert (await shop.press(old)).status_code == 200
    assert (await shop.press(old)).status_code == 200  # nothing newer: the numbers alone decide
    assert (await shop.press(await shop.window(line, issue=1))).status_code == 200
    _since(await shop.press(old))


async def test_the_window_says_what_the_newest_is(shop: Shop):  # noqa: F811
    line = await shop.line(20)
    await shop.printed(8, line)
    await shop.fulfil(line, receive=4, write_off=1)
    await shop.fulfil(line, issue=3)
    assert (await shop.state())["seen"] == {
        "issue_id": 1,
        "issue_code": "DN-0001",
        "issue_units": 3,
        "write_off_id": 1,
        "write_off_code": "WO-0001",
    }


async def test_a_key_that_names_nothing(shop: Shop):  # noqa: F811
    """As before: whoever does not ask is not stopped."""
    line = await shop.line(20)
    await shop.printed(8, line)
    body = await shop.window(line, receive=2, issue=2)
    del body["seen"]
    assert [(await shop.press(body)).status_code for _ in range(2)] == [200, 200]
    assert await shop.documents() == (2, 0)
    await shop.cancel()
    refused = await shop.press(body)
    assert (refused.status_code, refused.json()["detail"]) == (409, "Only an active order can be fulfilled")
