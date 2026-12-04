"""The SKU routes and the product's SKUs on its response (spec workshop-variant-skus, rules 7–10, 13)."""

from __future__ import annotations

import pytest

from backend.app.i18n import set_language_cache

pytestmark = pytest.mark.integration


async def _lamp(client) -> tuple[dict, dict[str, int], dict[str, int]]:
    """Lamp with Tail {straight, angled} and Colour {black, white}; option ids and group ids by name."""
    product = (await client.post("/api/v1/products/", json={"name": "Lamp"})).json()
    for name, options in (("Tail", ["straight", "angled"]), ("Colour", ["black", "white"])):
        response = await client.post(
            f"/api/v1/products/{product['id']}/variant-groups", json={"name": name, "options": options}
        )
        assert response.status_code == 200, response.text
        product = response.json()
    options = {o["name"]: o["id"] for g in product["variant_groups"] for o in g["options"]}
    groups = {g["name"]: g["id"] for g in product["variant_groups"]}
    return product, options, groups


@pytest.mark.asyncio
async def test_patch_product_sku_still_writes_the_product_sku(committing_client):
    product, _, _ = await _lamp(committing_client)
    patched = await committing_client.patch(f"/api/v1/products/{product['id']}", json={"sku": " LMP-7 "})
    assert patched.status_code == 200, patched.text
    assert patched.json()["sku"] == "LMP-7"
    assert (await committing_client.get(f"/api/v1/products/{product['id']}")).json()["sku"] == "LMP-7"
    cleared = await committing_client.patch(f"/api/v1/products/{product['id']}", json={"sku": ""})
    assert cleared.json()["sku"] is None


@pytest.mark.asyncio
async def test_another_products_sku_is_409_same_sentence(committing_client):
    product, options, _ = await _lamp(committing_client)
    vase = (await committing_client.post("/api/v1/products/", json={"name": "Vase", "sku": "ÄB"})).json()
    assert vase["sku"] == "ÄB"
    taken = await committing_client.post(
        f"/api/v1/products/{product['id']}/skus", json={"sku": "äb", "option_ids": [options["black"]]}
    )
    assert (taken.status_code, taken.json()["detail"]) == (409, "Another product already has this SKU")
    await committing_client.post(
        f"/api/v1/products/{product['id']}/skus", json={"sku": "LMP-B", "option_ids": [options["black"]]}
    )
    clash = await committing_client.patch(f"/api/v1/products/{vase['id']}", json={"sku": "lmp-b"})
    assert (clash.status_code, clash.json()["detail"]) == (409, "Another product already has this SKU")


@pytest.mark.asyncio
async def test_create_and_list_a_combination_sku(committing_client):
    product, options, groups = await _lamp(committing_client)
    base = await committing_client.patch(f"/api/v1/products/{product['id']}", json={"sku": "LMP"})
    assert base.json()["skus"] == []  # the product's own SKU is not a combination
    created = await committing_client.post(
        f"/api/v1/products/{product['id']}/skus",
        json={"sku": "LMP-BA", "option_ids": [options["black"], options["angled"]]},
    )
    assert created.status_code == 200, created.text
    await committing_client.post(
        f"/api/v1/products/{product['id']}/skus", json={"sku": "LMP-B", "option_ids": [options["black"]]}
    )
    skus = (await committing_client.get(f"/api/v1/products/{product['id']}")).json()["skus"]
    assert [(s["sku"], s["options"]) for s in skus] == [
        (
            "LMP-B",
            [{"group_id": groups["Colour"], "group": "Colour", "option_id": options["black"], "option": "black"}],
        ),
        (
            "LMP-BA",
            [
                {"group_id": groups["Tail"], "group": "Tail", "option_id": options["angled"], "option": "angled"},
                {"group_id": groups["Colour"], "group": "Colour", "option_id": options["black"], "option": "black"},
            ],
        ),
    ]


@pytest.mark.asyncio
async def test_ambiguous_is_409_with_the_other(committing_client):
    product, options, _ = await _lamp(committing_client)
    b = (
        await committing_client.post(
            f"/api/v1/products/{product['id']}/skus", json={"sku": "B", "option_ids": [options["black"]]}
        )
    ).json()["skus"][0]
    refused = await committing_client.post(
        f"/api/v1/products/{product['id']}/skus", json={"sku": "A", "option_ids": [options["angled"]]}
    )
    assert refused.status_code == 409
    detail = refused.json()["detail"]
    assert (detail["error"], detail["with"]) == ("sku_ambiguous", {"id": b["id"], "sku": "B"})
    taken = await committing_client.post(
        f"/api/v1/products/{product['id']}/skus", json={"sku": "B2", "option_ids": [options["black"]]}
    )
    assert (taken.json()["detail"]["error"], taken.json()["detail"]["sku"]) == ("sku_set_taken", "B")
    foreign = await committing_client.post(
        f"/api/v1/products/{product['id']}/skus", json={"sku": "X", "option_ids": [options["black"], options["white"]]}
    )
    assert (foreign.status_code, foreign.json()["detail"]) == (422, "A SKU names one option per group")


@pytest.mark.asyncio
async def test_patch_and_delete_a_combination_sku(committing_client):
    product, options, _ = await _lamp(committing_client)
    created = (
        await committing_client.post(
            f"/api/v1/products/{product['id']}/skus", json={"sku": "B", "option_ids": [options["black"]]}
        )
    ).json()["skus"][0]
    url = f"/api/v1/products/{product['id']}/skus/{created['id']}"
    renamed = await committing_client.patch(
        url, json={"sku": "B-1", "option_ids": [options["black"], options["straight"]]}
    )
    assert renamed.status_code == 200, renamed.text
    [sku] = renamed.json()["skus"]
    assert sku["sku"] == "B-1" and {o["option"] for o in sku["options"]} == {"black", "straight"}
    assert (await committing_client.patch(url, json={"sku": None})).status_code == 422
    deleted = await committing_client.delete(url)
    assert deleted.status_code == 200 and deleted.json()["skus"] == []
    assert (await committing_client.delete(url)).status_code == 404


@pytest.mark.asyncio
async def test_deleting_an_option_takes_its_skus(committing_client):
    product, options, groups = await _lamp(committing_client)
    pid = product["id"]
    for sku, option in (("W", "white"), ("B", "black"), ("A", "angled")):
        response = await committing_client.post(
            f"/api/v1/products/{pid}/skus", json={"sku": sku, "option_ids": [options[option]]}
        )
        if sku == "A":  # black and angled overlap; their union first
            assert response.status_code == 409
            await committing_client.post(
                f"/api/v1/products/{pid}/skus", json={"sku": "BA", "option_ids": [options["black"], options["angled"]]}
            )
            await committing_client.post(
                f"/api/v1/products/{pid}/skus", json={"sku": "WA", "option_ids": [options["white"], options["angled"]]}
            )
            assert (
                await committing_client.post(
                    f"/api/v1/products/{pid}/skus", json={"sku": sku, "option_ids": [options[option]]}
                )
            ).status_code == 200
    # One option through its own route (black is the standard; white is not).
    after = await committing_client.delete(
        f"/api/v1/products/{pid}/variant-groups/{groups['Colour']}/options/{options['white']}"
    )
    assert after.status_code == 200, after.text
    assert sorted(s["sku"] for s in after.json()["skus"]) == ["A", "B", "BA"]
    # Through the variants manager: a draft without «angled».
    current = after.json()
    draft = [
        {
            "id": g["id"],
            "name": g["name"],
            "options": [{"id": o["id"], "name": o["name"]} for o in g["options"] if o["name"] != "angled"],
            "default": g["default_option_id"],
            "requires_part": g.get("requires_part", False),
        }
        for g in current["variant_groups"]
    ]
    applied = await committing_client.put(
        f"/api/v1/products/{pid}/variants", json={"revision": current["variants_revision"], "groups": draft}
    )
    assert applied.status_code == 200, applied.text
    assert [s["sku"] for s in applied.json()["skus"]] == ["B"]
    # A whole group.
    gone = await committing_client.delete(f"/api/v1/products/{pid}/variant-groups/{groups['Colour']}")
    assert gone.status_code == 200, gone.text
    assert gone.json()["skus"] == []


@pytest.mark.asyncio
async def test_duplicate_takes_no_skus(committing_client):
    product, options, _ = await _lamp(committing_client)
    await committing_client.patch(f"/api/v1/products/{product['id']}", json={"sku": "LMP"})
    await committing_client.post(
        f"/api/v1/products/{product['id']}/skus", json={"sku": "LMP-B", "option_ids": [options["black"]]}
    )
    copy = (await committing_client.post(f"/api/v1/products/{product['id']}/duplicate", json={})).json()
    assert copy["sku"] is None and copy["skus"] == []


@pytest.mark.asyncio
async def test_deleting_a_product_frees_its_skus(committing_client):
    product, options, _ = await _lamp(committing_client)
    await committing_client.patch(f"/api/v1/products/{product['id']}", json={"sku": "LMP"})
    await committing_client.post(
        f"/api/v1/products/{product['id']}/skus", json={"sku": "LMP-B", "option_ids": [options["black"]]}
    )
    assert (await committing_client.delete(f"/api/v1/products/{product['id']}")).status_code in (200, 204)
    other, other_options, _ = await _lamp(committing_client)
    base = await committing_client.patch(f"/api/v1/products/{other['id']}", json={"sku": "LMP"})
    assert base.status_code == 200, base.text
    combination = await committing_client.post(
        f"/api/v1/products/{other['id']}/skus", json={"sku": "LMP-B", "option_ids": [other_options["black"]]}
    )
    assert combination.status_code == 200, combination.text


@pytest.mark.asyncio
async def test_refusals_are_translated(committing_client):
    product, options, _ = await _lamp(committing_client)
    await committing_client.post(
        f"/api/v1/products/{product['id']}/skus", json={"sku": "B", "option_ids": [options["black"]]}
    )
    body = {"sku": "A", "option_ids": [options["angled"]]}
    english = (await committing_client.post(f"/api/v1/products/{product['id']}/skus", json=body)).json()["detail"]
    set_language_cache("uk")
    try:
        ukrainian = (await committing_client.post(f"/api/v1/products/{product['id']}/skus", json=body)).json()["detail"]
    finally:
        set_language_cache("en")
    assert ukrainian["error"] == english["error"] == "sku_ambiguous"
    assert ukrainian["message"] != english["message"]
