"""A part's own count beside a variant (spec drukarmy-orders, §3 «Кількість на один виріб»).

A bushing is needed ×4, and ×8 by «1200»: the general count stays on the part, the own one
sits on its link to the option (m330), and the composition's one reader picks between them.
"""

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.migrations import m330_part_count_per_variant as m330
from backend.app.models.product import ProductPart
from backend.app.models.product_variant import ProductVariantOption
from backend.app.services.line_composition import composition, standard_per
from backend.tests.fixtures.part_bindings import bind

W600 = ProductVariantOption(id=11, group_id=1)
W1200 = ProductVariantOption(id=12, group_id=1)


def part(*options, qty=4, counts=None) -> ProductPart:
    made = ProductPart(id=5, kind="printed", name="bushing", name_key="bushing", qty_per_unit=qty, sort_order=0)
    return bind(made, *options, counts=counts)


def test_the_chosen_option_decides():
    bushing = part(W600, W1200, counts={12: 8})
    assert bushing.own_counts == {12: 8}
    assert standard_per(bushing, {11}) == 4
    assert standard_per(bushing, {12}) == 8
    assert standard_per(bushing) == 4
    assert composition([bushing], "product", {11}, {}) == [(bushing, 4)]
    assert composition([bushing], "product", {12}, {}) == [(bushing, 8)]


def test_a_count_changed_on_the_line_wins():
    bushing = part(W600, W1200, counts={12: 8})
    assert composition([bushing], "product", {12}, {bushing.id: 3}) == [(bushing, 3)]


def test_an_own_count_never_brings_a_part_out_of_the_kit_in():
    out = part(W1200, qty=0, counts={12: 8})
    assert standard_per(out, {12}) == 0
    assert composition([out], "product", {12}, {}) == []


def test_a_part_without_own_counts_counts_as_before():
    plain = part(W600, W1200)
    assert plain.own_counts == {}
    assert standard_per(plain, {12}) == 4


@pytest.mark.asyncio
async def test_the_upgrade_adds_a_nullable_count_and_runs_twice():
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql("CREATE TABLE product_part_options (part_id INTEGER, option_id INTEGER)")
            await conn.exec_driver_sql("INSERT INTO product_part_options VALUES (1, 11)")
            await m330.upgrade(conn)
            await m330.upgrade(conn)  # repeat-safe
            assert (await conn.execute(text("SELECT qty FROM product_part_options"))).scalar_one() is None
    finally:
        await engine.dispose()


def test_the_migration_is_named_and_numbered():
    assert (m330.version, m330.name) == (330, "part_count_per_variant")
