"""From an order to its plan without linking anything by hand: groups → projects → slices → plates
(spec drukarmy-prepare, «Приймання»). Everything is asked through the doors the order's page uses."""

from __future__ import annotations

import pytest

from backend.tests.integration.assembly_bench import Bench, bench, joined  # noqa: F401
from backend.tests.integration.order_shop import shop, storage  # noqa: F401
from backend.tests.integration.test_library_assembly_api import API, _finish
from backend.tests.integration.test_slice_reports_the_whole_weight_3764 import sessions  # noqa: F401
from backend.tests.integration.test_sliced_joins_project_products import slices  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.usefixtures("sessions")]

ROUGH = {"layer_height": 0.3, "wall_loops": 3, "infill_percent": 15}
FINE = {"layer_height": 0.2, "wall_loops": 4, "infill_percent": 100}


async def groups_of(bench: Bench, order_id: int) -> list[dict]:  # noqa: F811
    answer = await bench.client.get(f"{API}/projects/{order_id}/print-groups")
    assert answer.status_code == 200, answer.text
    (line,) = answer.json()["lines"]
    return line["groups"]


async def assembled(bench: Bench, group: dict, kits: int):  # noqa: F811
    """What the window of the group sends, untouched but for the kits; the project it made."""
    body = {
        "parts": [
            {"file_id": file["library_file_id"], "part_id": part["part_id"], "quantity": file["count"] * kits}
            for part in group["parts"]
            for file in part["files"]
        ],
        "targets": [bench.target()],
        "layout": {},
        "name": "Рукоятка",
        "product_id": bench.shop.product.id,
    }
    result = (await _finish(bench.client, await bench.client.post(f"{API}/library/assemble", json=body)))["result"]
    assert (result["outcome"], joined(result)) == ("ok", ["joined"])
    (made,) = await bench.made(result)
    return made


async def prepared(bench: Bench, slices, order_id: int, kits: int) -> list[str]:  # noqa: F811
    """Every group of the order assembled and sliced, one after another; the states it went through."""
    went = [group["state"] for group in await groups_of(bench, order_id)]
    for place in range(len(went)):
        group = (await groups_of(bench, order_id))[place]
        project = await assembled(bench, group, kits)
        went.append((await groups_of(bench, order_id))[place]["state"])
        objects = [name for name, count in project.file_metadata["assembly_objects"].items() for _ in range(count)]
        said = await slices(project, objects)
        assert said.not_joined is False
        went.append((await groups_of(bench, order_id))[place]["state"])
    return went


async def test_a_take_of_two_settings(bench: Bench, slices):  # noqa: F811
    shop = bench.shop  # noqa: F811
    maker = await shop.person("maker")
    # The library calls one of them otherwise than PrintArmy does, and nothing links it to the product.
    body, lid = await bench.mesh("мій корпус (2).stl", join=False), await bench.mesh("lid.stl", join=False)
    rough, fine = await shop.theirs("body.stl", shop.body, ROUGH), await shop.theirs("lid.stl", shop.lid, FINE)
    await shop.copy(rough, maker, body), await shop.copy(fine, maker, lid)
    await shop.taken(maker, [(rough, 1), (fine, 1)])
    before = await shop.plan()
    assert (before.unsatisfiable, before.rows) == ([shop.body.id, shop.lid.id], [])

    assert [group["params"]["layer_height"] for group in await groups_of(bench, shop.order.id)] == [0.3, 0.2]
    went = await prepared(bench, slices, shop.order.id, 5)
    assert went == ["no_plate", "no_plate", "assembled", "sliced", "assembled", "sliced"]

    plan = await shop.plan()
    assert (plan.unsatisfiable, plan.surplus_after, plan.not_sliced) == ([], {}, []), "the project waits for nobody"
    assert [row.count for row in plan.rows] == [2, 2], "ten of each, five on a plate"
    assert await shop.parts() == ["body", "lid"], "no part is made of what the product knows"

    # The same variant taken once more: there is nothing to assemble.
    order, line = await shop.order_of(shop.product, 3)
    await shop.taken(maker, [(rough, 1), (fine, 1)], line)
    assert [group["state"] for group in await groups_of(bench, order.id)] == ["sliced", "sliced"]


async def test_an_ordinary_product_with_models_outside_its_folder(bench: Bench, slices):  # noqa: F811
    shop = bench.shop  # noqa: F811
    elsewhere = await shop.folder("деінде")
    await bench.mesh("body.stl", folder=elsewhere), await bench.mesh("lid.stl", folder=elsewhere)
    (group,) = await groups_of(bench, shop.order.id)
    assert group["params"] is None and [part["left"] for part in group["parts"]] == [10, 10]
    assert await prepared(bench, slices, shop.order.id, 2) == ["no_plate", "assembled", "sliced"]
    plan = await shop.plan()
    assert plan.unsatisfiable == [] and [row.count for row in plan.rows] == [5]
    assert await shop.parts() == ["body", "lid"]
