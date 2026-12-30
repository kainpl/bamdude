"""Cancelling an order asks what to do with what it printed (spec drukarmy-shipping, §6)."""

from __future__ import annotations

import pytest

from backend.app.models.product import Product, ProductPart, ProductPlate
from backend.app.services import part_stock
from backend.tests.fixtures.order_shop import Shop, shop  # noqa: F401
from backend.tests.integration.test_external_folder_rights import _make_user

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def _body(count: int) -> dict:
    parts = [{"name": "body", "count": count}] if count else []
    return {"parts": parts, "uncounted_prints": 0, "can_move": True}


async def test_cancelling_gives_what_is_printed(shop: Shop):
    line = await shop.line(20)
    await shop.printed(8, line)
    await shop.fulfil(line, receive=2)
    assert await shop.cancel_preview() == _body(6)
    await shop.cancel(prints_to_stock=True)
    assert await shop.status() == "cancelled"
    assert await shop.shelf() == 6 and await shop.finished() == 2
    assert (await shop.journal())[:2] == ["surplus_banked", "status_changed"]
    await shop.banked(0)


async def test_a_cancel_gives_what_no_line_was_named_for(shop: Shop):
    """Two lines and a print filed to neither: the same part, one number."""
    first = await shop.line(3)
    await shop.line(4, mode="parts")
    await shop.printed(5, first)
    await shop.printed(6)
    assert await shop.cancel_preview() == _body(11)
    await shop.cancel(prints_to_stock=True)
    assert await shop.shelf() == 11


async def test_the_kits_it_had_taken_go_back_beside_its_prints(shop: Shop):
    """What a cancel released before is released still, and is no part of the count."""
    await shop.torn_out(ready := await shop.printed(4))
    assert (await shop.count_into_stock(ready)).status_code == 200
    line = await shop.line(6)
    await shop.set(line, from_stock_units=4)
    await shop.printed(2, line)
    assert await shop.shelf() == 0
    assert await shop.cancel_preview() == _body(2)
    await shop.cancel(prints_to_stock=True)
    assert await shop.shelf() == 6


async def test_without_the_flag_everything_stays(shop: Shop):
    line = await shop.line(20)
    await shop.printed(6, line)
    await shop.cancel()
    assert await shop.shelf() == 0
    assert (await shop.journal())[0] == "status_changed"
    assert await shop.bankable() == 6
    await shop.banked(6)


async def test_an_incomplete_kit_goes_as_parts(shop: Shop):
    """Eight bodies, no lid: no unit was ever covered, and the bodies are there all the same."""
    await shop.second_part()
    line = await shop.line(20)
    await shop.printed(8, line)
    assert await shop.cancel_preview() == _body(8)
    await shop.cancel(prints_to_stock=True)
    assert await shop.shelf() == 8


async def test_defective_parts_do_not_go(shop: Shop):
    line = await shop.line(20)
    made = await shop.printed(8, line)
    await shop.defective(made, 3)
    assert await shop.cancel_preview() == _body(5)


async def test_nothing_printed_nothing_offered(shop: Shop):
    await shop.line(20)
    assert await shop.cancel_preview() == _body(0)
    await shop.cancel(prints_to_stock=True)
    assert await shop.shelf() == 0
    assert "surplus_banked" not in await shop.journal()


async def test_without_the_right_nothing_happens(shop: Shop):
    line = await shop.line(20)
    await shop.printed(6, line)
    headers, _ = await _make_user(shop.client, username="clerk", permissions=["orders:read", "orders:update"])
    preview = await shop.client.get(f"{shop.url}/cancel-preview", headers=headers)
    assert preview.json() == {**_body(6), "can_move": False}
    body = {"status": "cancelled", "name": "Other", "prints_to_stock": True}
    answer = await shop.client.patch(shop.url, json=body, headers=headers)
    assert answer.status_code == 403
    page = await shop.page()
    assert (page["status"], page["name"]) == ("active", "O")
    assert await shop.shelf() == 0
    answer = await shop.client.patch(shop.url, json={"status": "cancelled"}, headers=headers)
    assert answer.status_code == 200, "without the flag a cancel asks for no more than it did"


async def test_a_completed_order_has_nothing_to_give(shop: Shop):
    line = await shop.line(2)
    await shop.printed(5, line)
    await shop.fulfil(line, receive=2, issue=2)
    await shop.complete()
    assert await shop.cancel_preview() == _body(0)
    answer = await shop.client.patch(shop.url, json={"status": "cancelled", "prints_to_stock": True})
    assert answer.status_code == 409
    assert await shop.status() == "completed"
    assert await shop.shelf() == 0


@pytest.mark.parametrize("body", [{}, {"name": "N"}, {"status": "active"}, {"status": "completed"}])
async def test_the_flag_without_a_cancel(shop: Shop, body: dict):
    await shop.printed(6, await shop.line(5))
    answer = await shop.client.patch(shop.url, json={**body, "prints_to_stock": True})
    assert answer.status_code == 422
    assert await shop.shelf() == 0 and await shop.status() == "active"
    answer = await shop.client.patch(shop.url, json={"name": "N", "prints_to_stock": False})
    assert answer.status_code == 200, "said no where there is nothing to ask is no mistake"


async def test_a_second_cancel_gives_only_what_came_since(shop: Shop):
    line = await shop.line(20)
    await shop.printed(6, line)
    await shop.cancel(prints_to_stock=True)
    before = await shop.journal()
    await shop.cancel(prints_to_stock=True)
    assert await shop.shelf() == 6 and await shop.journal() == before
    await shop.printed(3, line)
    await shop.cancel(prints_to_stock=True)
    assert await shop.shelf() == 9


async def test_a_print_that_ends_after_the_cancel_is_given_by_the_action(shop: Shop):
    line = await shop.line(20)
    running = await shop.printed(4, line, status="printing")
    assert await shop.cancel_preview() == _body(0)
    await shop.cancel(prints_to_stock=True)
    await shop.ended(running)
    assert await shop.shelf() == 0
    await shop.banked(4)


async def test_cancelled_reopened_and_printed_again(shop: Shop):
    """What was given does not cover the order any more; what is printed next does."""
    line = await shop.line(20)
    await shop.printed(8, line)
    await shop.cancel(prints_to_stock=True)
    answer = await shop.client.patch(shop.url, json={"status": "active"})
    assert answer.status_code == 200, answer.text
    assert (await shop.read())[line]["covered"] == 0
    await shop.printed(20, line)
    assert (await shop.read())[line]["covered"] == 20
    assert await shop.can_receive(line) == 20
    await shop.fulfil(line, receive=20)
    assert await shop.shelf() == 8 and await shop.finished() == 20


async def test_the_answer_shows_the_order_as_it_is_now(shop: Shop):
    line = await shop.line(20)
    await shop.printed(8, line)
    answer = await shop.client.patch(shop.url, json={"status": "cancelled", "prints_to_stock": True})
    [row] = answer.json()["lines"]
    assert [part["bankable"] for part in row["parts"]] == [0]


async def test_there_is_no_order(shop: Shop):
    assert (await shop.client.get("/api/v1/projects/999999/cancel-preview")).status_code == 404


async def test_the_preview_counts_the_prints_no_line_counts(shop: Shop):
    """Their parts are not given; out of the order, they are."""
    line = await shop.line(5)
    await shop.printed(3, line)
    left = [await shop.printed(4), await shop.printed(2)]
    await shop.printed(2, status="failed")
    assert (await shop.cancel_preview())["uncounted_prints"] == 0
    other = await shop.second_product(on_the_plate=False)
    await other.line(5)
    await shop.remove(line)
    preview = await shop.cancel_preview()
    assert (preview["parts"], preview["uncounted_prints"]) == ([], 3)
    await shop.cancel(prints_to_stock=True)
    assert await shop.shelf() == 0
    assert (await shop.leave("editor", left[0])).status_code == 200
    assert (await shop.shelf(), (await shop.cancel_preview())["uncounted_prints"]) == (4, 2)


async def test_parts_no_line_counts_are_named_too(shop: Shop):
    """A plate the order counts in part, and a print filed by hand under a line that has no such part."""
    line = await shop.line(3)
    cap = Product(name="Cap")
    shop.db.add(cap)
    await shop.db.flush()
    shop.db.add_all(
        [
            ProductPart(product_id=cap.id, kind="printed", name="cap", name_key="cap", qty_per_unit=1),
            ProductPlate(product_id=cap.id, library_file_id=shop.file_id, plate_index=1),
        ]
    )
    await shop.db.commit()
    await shop.printed(3, line, cap=2)
    await shop.printed(3, line)
    await shop.printed(4, line, name="cap")
    await shop.printed(4, line, name="test cube")
    preview = await shop.cancel_preview()
    assert (preview["parts"], preview["uncounted_prints"]) == ([{"name": "body", "count": 6}], 2)
    await shop.cancel(prints_to_stock=True)
    assert (await shop.cancel_preview())["uncounted_prints"] == 2
    await shop.delete()
    [free] = (await part_stock.balances(shop.db, cap.id)).values()
    assert (await shop.shelf(), free) == (6, 6)


async def test_a_print_that_would_give_nothing_is_not_counted(shop: Shop):
    """All of it is used, or its plate belongs to no product."""
    line = await shop.line(3)
    await shop.printed(3, line)
    await shop.fulfil(line, receive=3)
    await shop.remove(line)
    assert (await shop.cancel_preview())["uncounted_prints"] == 0
