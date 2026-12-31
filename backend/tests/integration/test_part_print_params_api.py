"""Print parameters typed in the part's window (spec drukarmy-files, §1)."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from backend.app.models.product import Product, ProductPart
from backend.app.services.part_print_params import own

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

THEIRS = {"layer_height": 0.2, "weight_g": 35, "source": {"from": "drukarmy"}}
MINE = {"layer_height": 0.16, "wall_loops": 4, "materials": ["PETG"], "notes": "повільно"}


class Api:
    def __init__(self, client, db):
        self.client, self.db = client, db

    async def product(self, *names: str, bought: str | None = None) -> Product:
        product = Product(name="Виріб")
        self.db.add(product)
        await self.db.flush()
        for name in names:
            self.db.add(ProductPart(product_id=product.id, kind="printed", name=name, name_key=name, auto=True))
        if bought:
            self.db.add(
                ProductPart(product_id=product.id, kind="purchased", name=bought, name_key=f"purchased:{bought}")
            )
        await self.db.commit()
        return product

    async def parts(self, product: Product) -> dict[str, ProductPart]:
        await self.db.commit()  # what a request has written since is read anew
        found = await self.db.scalars(
            select(ProductPart).where(ProductPart.product_id == product.id).execution_options(populate_existing=True)
        )
        return {part.name: part for part in found}

    async def save(self, part: ProductPart, body: dict):
        return await self.client.patch(f"/api/v1/products/{part.product_id}/parts/{part.id}", json=body)


@pytest.fixture
def api(committing_client, db_session):
    return Api(committing_client, db_session)


async def test_the_parameters_are_saved_and_shown(api):
    parts = await api.parts(await api.product("корпус"))
    answer = await api.save(parts["корпус"], {"print_params": MINE})
    assert answer.status_code == 200, answer.text
    said = answer.json()["print_params"]
    assert {name: said[name] for name in MINE} == MINE and said["source"]["from"] == "person"


async def test_a_new_part_has_them_at_once(api):
    product = await api.product("кришка")
    lid = (await api.parts(product))["кришка"]
    answer = await api.client.post(
        f"/api/v1/products/{product.id}/parts",
        json={"kind": "printed", "name": "корпус", "print_params": MINE, "same_params_for": [lid.id]},
    )
    assert answer.status_code == 200, answer.text
    parts = await api.parts(product)
    assert parts["корпус"].print_params["layer_height"] == parts["кришка"].print_params["layer_height"] == 0.16


async def test_the_parameters_reach_two_more_parts_at_once(api):
    product = await api.product("корпус", "кришка", "гак")
    parts = await api.parts(product)
    parts["кришка"].print_params = {**THEIRS, "notes": "своя"}
    await api.db.commit()
    both = [parts["кришка"].id, parts["гак"].id]
    assert (await api.save(parts["корпус"], {"print_params": MINE, "same_params_for": both})).status_code == 200
    parts = await api.parts(product)
    assert [part.print_params["wall_loops"] for part in parts.values()] == [4, 4, 4]
    assert (parts["кришка"].print_params["notes"], parts["кришка"].print_params["weight_g"]) == ("своя", 35)
    assert "notes" not in parts["гак"].print_params


@pytest.mark.parametrize("wrong", ["another product", "bought"])
async def test_a_part_that_cannot_have_them_stops_the_whole_save(api, wrong):
    product = await api.product("корпус", "кришка", bought="гвинт")
    other = (await api.parts(await api.product("чужа")))["чужа"]
    parts = await api.parts(product)
    third = other if wrong == "another product" else parts["гвинт"]
    body = {"print_params": MINE, "same_params_for": [parts["кришка"].id, third.id]}
    assert (await api.save(parts["корпус"], body)).status_code == (404 if wrong == "another product" else 422)
    assert [part.print_params for part in (await api.parts(product)).values()] == [None, None, None]


async def test_a_bought_part_is_not_printed(api):
    parts = await api.parts(await api.product(bought="гвинт"))
    assert (await api.save(parts["гвинт"], {"print_params": MINE})).status_code == 422


async def test_a_part_with_only_parameters_typed_is_still_ours(api):
    product = await api.product("корпус", "кришка")
    parts = await api.parts(product)
    await api.save(parts["корпус"], {"print_params": MINE, "same_params_for": [parts["кришка"].id]})
    assert [part.auto for part in (await api.parts(product)).values()] == [True, True]
    await api.save(parts["корпус"], {"print_params": MINE, "remarks": "моє"})
    assert (await api.parts(product))["корпус"].auto is False


async def test_what_is_not_sent_stays_and_null_empties(api):
    product = await api.product("корпус")
    part = (await api.parts(product))["корпус"]
    part.print_params = THEIRS
    await api.db.commit()
    await api.save(part, {"remarks": "x"})
    assert (await api.parts(product))["корпус"].print_params == THEIRS
    await api.save(part, {"print_params": None})
    left = (await api.parts(product))["корпус"].print_params
    assert own(left) == {} and left["weight_g"] == 35


async def test_a_copy_of_the_product_carries_them(api):
    product = await api.product("корпус")
    await api.save((await api.parts(product))["корпус"], {"print_params": MINE})
    answer = await api.client.post(f"/api/v1/products/{product.id}/duplicate", json={"name": "Копія"})
    assert answer.status_code == 200, answer.text
    await api.db.commit()
    copied = await api.db.get(Product, answer.json()["id"])
    assert own((await api.parts(copied))["корпус"].print_params) == own(
        (await api.parts(product))["корпус"].print_params
    )
