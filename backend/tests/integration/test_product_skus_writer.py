"""The one writer of SKUs (spec workshop-variant-skus, rules 7–9)."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from backend.app.models.product import Product, ProductSku
from backend.app.models.product_variant import ProductVariantGroup, ProductVariantOption
from backend.app.services import product_skus
from backend.app.services.product_skus import SkuError

pytestmark = pytest.mark.integration


@pytest.fixture
async def lamp(db_session):
    """Lamp: Tail {straight (standard), angled}, Colour {black, white (standard)}; and a Vase."""
    lamp, vase = Product(name="Lamp"), Product(name="Vase")
    db_session.add_all([lamp, vase])
    await db_session.flush()
    options = {}
    for position, (group_name, names) in enumerate((("Tail", ("straight", "angled")), ("Colour", ("black", "white")))):
        group = ProductVariantGroup(product_id=lamp.id, name=group_name, position=position)
        db_session.add(group)
        await db_session.flush()
        for i, name in enumerate(names):
            options[name] = ProductVariantOption(group_id=group.id, name=name, position=i)
            db_session.add(options[name])
        await db_session.flush()
        group.default_option_id = options[names[0] if group_name == "Tail" else names[1]].id
    await db_session.commit()
    return lamp, vase, {name: option.id for name, option in options.items()}


async def _refusal(coro) -> SkuError:
    with pytest.raises(SkuError) as caught:
        await coro
    return caught.value


@pytest.mark.asyncio
async def test_set_base_writes_and_clears(db_session, lamp):
    product, _, _ = lamp
    await product_skus.set_base(db_session, product, "  LMP  ")
    assert product.sku == "LMP"
    await product_skus.set_base(db_session, product, "LMP-2")
    assert product.sku == "LMP-2"
    await product_skus.set_base(db_session, product, None)
    assert product.sku is None
    assert await db_session.scalar(select(ProductSku.id).where(ProductSku.product_id == product.id)) is None


@pytest.mark.asyncio
async def test_create_refuses_a_taken_sku_case_and_fold_blind(db_session, lamp):
    product, vase, o = lamp
    await product_skus.set_base(db_session, vase, "ÄB")
    await db_session.commit()  # the vase's gate goes; the lamp's is below it
    refusal = await _refusal(product_skus.create(db_session, product.id, "äb", [o["black"]]))
    assert (refusal.status, refusal.payload()) == (409, "Another product already has this SKU")
    await product_skus.create(db_session, product.id, "LMP-B", [o["black"]])
    refusal = await _refusal(product_skus.create(db_session, product.id, "lmp-b", [o["angled"]]))
    assert (refusal.status, refusal.payload()) == (409, "Another product already has this SKU")
    refusal = await _refusal(product_skus.set_base(db_session, product, "LMP-B"))
    assert refusal.status == 409


@pytest.mark.asyncio
async def test_create_refuses_a_taken_set(db_session, lamp):
    product, _, o = lamp
    await product_skus.create(db_session, product.id, "LMP-B", [o["black"]])
    refusal = await _refusal(product_skus.create(db_session, product.id, "LMP-B2", [o["black"]]))
    assert refusal.status == 409
    assert refusal.payload() == {
        "error": "sku_set_taken",
        "message": "This set of options already has a SKU",
        "sku": "LMP-B",
    }


@pytest.mark.asyncio
async def test_create_refuses_an_ambiguous_set(db_session, lamp):
    product, _, o = lamp
    b = await product_skus.create(db_session, product.id, "B", [o["black"]])
    refusal = await _refusal(product_skus.create(db_session, product.id, "A", [o["angled"]]))
    assert refusal.status == 409
    assert refusal.payload() == {
        "error": "sku_ambiguous",
        "message": "This SKU overlaps another one",
        "with": {"id": b.id, "sku": "B"},
    }
    # Their union first, then the pair is no longer ambiguous.
    await product_skus.create(db_session, product.id, "BA", [o["black"], o["angled"]])
    await product_skus.create(db_session, product.id, "A", [o["angled"]])
    # White never meets black, but it does meet angled, and {white, angled} has no SKU.
    refusal = await _refusal(product_skus.create(db_session, product.id, "W", [o["white"]]))
    assert refusal.payload()["with"]["sku"] == "A"
    await product_skus.create(db_session, product.id, "WA", [o["white"], o["angled"]])
    await product_skus.create(db_session, product.id, "W", [o["white"]])


@pytest.mark.asyncio
async def test_update_renames_and_resets(db_session, lamp):
    product, _, o = lamp
    b = await product_skus.create(db_session, product.id, "B", [o["black"]])
    await product_skus.update(db_session, product.id, b.id, sku="B-1")
    await product_skus.update(db_session, product.id, b.id, option_ids=[o["black"], o["straight"]])
    rows = (await product_skus.load(db_session, [product.id]))[product.id]
    assert [(r.sku, r.options) for r in rows] == [("B-1", frozenset({o["black"], o["straight"]}))]
    await product_skus.create(db_session, product.id, "A", [o["angled"]])
    # B-1 {black, straight} and A {angled} are incompatible; back to {black} it would overlap A.
    refusal = await _refusal(product_skus.update(db_session, product.id, b.id, option_ids=[o["black"]]))
    assert refusal.payload()["with"]["sku"] == "A"


@pytest.mark.asyncio
async def test_delete_refuses_leaving_a_conflict(db_session, lamp):
    product, _, o = lamp
    await product_skus.create(db_session, product.id, "B", [o["black"]])
    ba = await product_skus.create(db_session, product.id, "BA", [o["black"], o["angled"]])
    await product_skus.create(db_session, product.id, "A", [o["angled"]])
    refusal = await _refusal(product_skus.delete(db_session, product.id, ba.id))
    assert refusal.status == 409
    assert refusal.payload()["error"] == "sku_ambiguous"


@pytest.mark.asyncio
async def test_foreign_option_and_two_of_a_group_are_422(db_session, lamp):
    product, vase, o = lamp
    product_id = product.id
    refusal = await _refusal(product_skus.create(db_session, vase.id, "X", [o["black"]]))
    assert (refusal.status, refusal.payload()) == (422, "An option belongs to another product")
    await db_session.rollback()  # the vase's gate goes; the lamp's is below it
    refusal = await _refusal(product_skus.create(db_session, product_id, "X", [o["black"], o["white"]]))
    assert (refusal.status, refusal.payload()) == (422, "A SKU names one option per group")


@pytest.mark.asyncio
async def test_an_option_named_twice_is_named_once(db_session, lamp):
    product, _, o = lamp
    row = await product_skus.create(db_session, product.id, "LMP-B", [o["black"], o["black"]])
    await db_session.commit()
    assert [r.options for r in (await product_skus.load(db_session, [product.id]))[product.id] if r.id == row.id] == [
        frozenset({o["black"]})
    ]


@pytest.mark.asyncio
async def test_empty_set_create_is_refused_through_create(db_session, lamp):
    product, _, _ = lamp
    refusal = await _refusal(product_skus.create(db_session, product.id, "X", []))
    assert refusal.status == 422


@pytest.mark.asyncio
async def test_the_product_sku_is_not_a_combination(db_session, lamp):
    product, _, _ = lamp
    await product_skus.set_base(db_session, product, "LMP")
    own = await db_session.scalar(select(ProductSku.id).where(ProductSku.product_id == product.id))
    refusal = await _refusal(product_skus.delete(db_session, product.id, own))
    assert (refusal.status, refusal.payload()) == (404, "SKU not found")


@pytest.mark.asyncio
async def test_drop_for_options_returns_the_texts(db_session, lamp):
    product, _, o = lamp
    await product_skus.set_base(db_session, product, "LMP")
    await product_skus.create(db_session, product.id, "B", [o["black"]])
    await product_skus.create(db_session, product.id, "BA", [o["black"], o["angled"]])
    await product_skus.create(db_session, product.id, "W", [o["white"]])
    assert await product_skus.drop_for_options(db_session, [o["black"]]) == ["B", "BA"]
    rows = (await product_skus.load(db_session, [product.id]))[product.id]
    assert sorted(r.sku for r in rows) == ["LMP", "W"]


@pytest.mark.asyncio
async def test_a_flush_clash_is_409(db_session, lamp, monkeypatch):
    product, vase, o = lamp
    await product_skus.set_base(db_session, vase, "LMP-B")
    await db_session.commit()

    async def no_check(*_args, **_kwargs):
        return None

    monkeypatch.setattr(product_skus, "_refuse_taken_sku", no_check)
    refusal = await _refusal(product_skus.create(db_session, product.id, "lmp-b", [o["black"]]))
    assert (refusal.status, refusal.payload()) == (409, "Another product already has this SKU")
