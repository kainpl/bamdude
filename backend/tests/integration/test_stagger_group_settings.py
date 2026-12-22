"""The four split settings round-trip, validate, and guard the entities they name."""

import pytest

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


async def test_defaults_and_round_trip(async_client):
    before = (await async_client.get("/api/v1/settings/")).json()
    assert before["stagger_split_by_tags"] is False
    assert before["stagger_group_tag_ids"] == "[]"
    assert before["stagger_split_by_location"] is False
    assert before["stagger_group_location_ids"] == "[]"

    rsp = await async_client.put(
        "/api/v1/settings/", json={"stagger_split_by_tags": True, "stagger_group_tag_ids": "[3, 1, 3]"}
    )
    assert rsp.status_code == 200, rsp.text
    after = (await async_client.get("/api/v1/settings/")).json()
    assert after["stagger_split_by_tags"] is True
    assert after["stagger_group_tag_ids"] == "[1, 3]"  # sorted, de-duplicated


async def test_override_above_default_round_trips_and_reaches_the_banner(async_client):
    tag = (await async_client.post("/api/v1/printer-tags", json={"name": "A1M"})).json()["id"]
    loc = (await async_client.post("/api/v1/printer-locations", json={"name": "Room"})).json()["id"]
    rsp = await async_client.put(
        "/api/v1/settings/",
        json={
            "stagger_enabled": True,
            "stagger_concurrent": 2,
            "stagger_split_by_tags": True,
            "stagger_group_tag_ids": f"[{tag}]",
            "stagger_tag_limits": f'{{"{tag}":6}}',
        },
    )
    assert rsp.status_code == 200, rsp.text
    state = (await async_client.get("/api/v1/queue/stagger-state")).json()
    assert state["groups"][0]["cap"] == 6
    assert state["groups"][0]["free_slots"] == 6
    for limits, expected in (("{}", 2), (f'{{"{loc}":4}}', 4)):
        rsp = await async_client.put(
            "/api/v1/settings/",
            json={
                "stagger_split_by_location": True,
                "stagger_group_location_ids": f"[{loc}]",
                "stagger_location_limits": limits,
            },
        )
        assert rsp.status_code == 200, rsp.text
        state = (await async_client.get("/api/v1/queue/stagger-state")).json()
        assert state["groups"][0]["cap"] == expected


async def test_from_settings_reads_all_six_rows(async_client, db_session):
    """The one round-trip that feeds every scheduler tick. Six keys, one query —
    a key dropped from the ``IN`` list reads as its default and nothing else notices.
    """
    from backend.app.services.stagger_groups import StaggerSplit

    rsp = await async_client.put(
        "/api/v1/settings/",
        json={
            "stagger_split_by_tags": True,
            "stagger_group_tag_ids": "[5]",
            "stagger_split_by_location": True,
            "stagger_group_location_ids": "[7]",
            "stagger_tag_limits": '{"5": 2}',
            "stagger_location_limits": '{"7": 1}',
        },
    )
    assert rsp.status_code == 200, rsp.text

    # The route committed on its own session; end this one's read transaction.
    await db_session.commit()
    split = await StaggerSplit.from_settings(db_session)

    assert split.by_tags is True and split.tag_ids == frozenset({5})
    assert split.by_location is True and split.location_ids == frozenset({7})
    assert split.tag_limits == {5: 2}
    assert split.location_limits == {7: 1}


# Both keys, because the validator is registered on both names and a
# single-key test would pass with either one of them left out.
@pytest.mark.parametrize("key", ["stagger_group_tag_ids", "stagger_group_location_ids"])
@pytest.mark.parametrize("bad", ["nope", '{"a": 1}', "[true]", '["1"]'])
async def test_a_non_array_is_422(async_client, key, bad):
    assert (await async_client.put("/api/v1/settings/", json={key: bad})).status_code == 422


async def test_the_state_route_reports_the_global_group_when_stagger_is_off(async_client):
    """Off is one group, not none — the UI renders the same card either way, and
    the flat ``slots``/``free_slots`` pair is gone from the top level."""
    body = (await async_client.get("/api/v1/queue/stagger-state")).json()

    assert body["enabled"] is False
    assert body["split"] == {"by_tags": False, "by_location": False}
    assert len(body["groups"]) == 1
    assert body["groups"][0]["label"] is None
    assert body["groups"][0]["color"] is None  # no tag, so no colour to badge it with
    # Off means no slot at all. A floor of 1 on the cap would advertise one.
    assert body["groups"][0]["cap"] == 0 and body["groups"][0]["free_slots"] == 0
    assert "slots" not in body and "free_slots" not in body


async def test_a_tag_that_is_a_group_is_badged_and_cannot_be_deleted(async_client):
    tag = (await async_client.post("/api/v1/printer-tags", json={"name": "Фаза 1"})).json()
    await async_client.put("/api/v1/settings/", json={"stagger_group_tag_ids": f"[{tag['id']}]"})

    listed = (await async_client.get("/api/v1/printer-tags")).json()["tags"]
    assert next(t for t in listed if t["id"] == tag["id"])["is_stagger_group"] is True
    rsp = await async_client.delete(f"/api/v1/printer-tags/{tag['id']}")
    assert rsp.status_code == 409
    assert "Staggered start" in rsp.json()["detail"]

    await async_client.put("/api/v1/settings/", json={"stagger_group_tag_ids": "[]"})
    assert (await async_client.delete(f"/api/v1/printer-tags/{tag['id']}")).status_code == 200


async def test_a_location_that_is_a_group_cannot_be_deleted(async_client):
    loc = (await async_client.post("/api/v1/printer-locations", json={"name": "Цех A"})).json()
    await async_client.put("/api/v1/settings/", json={"stagger_group_location_ids": f"[{loc['id']}]"})
    assert (await async_client.delete(f"/api/v1/printer-locations/{loc['id']}")).status_code == 409


async def test_the_resolver_loads_its_groups_from_real_rows(async_client, db_session):
    """``load`` against the tables — the unit tests hand the resolver its dictionaries ready-made.

    One printer sits two levels under a picked location and carries a picked
    tag; the other carries neither, so it is a wildcard on both axes at once.
    A stale location id is left in Settings to prove ``load`` drops what no
    longer exists.
    """
    from backend.app.models.printer import Printer
    from backend.app.services.printer_tag_service import replace_links
    from backend.app.services.stagger_groups import StaggerGroupResolver, StaggerSplit

    tag1 = (await async_client.post("/api/v1/printer-tags", json={"name": "Фаза 1"})).json()["id"]
    tag2 = (await async_client.post("/api/v1/printer-tags", json={"name": "Фаза 2"})).json()["id"]
    parent = (await async_client.post("/api/v1/printer-locations", json={"name": "Цех A"})).json()["id"]
    child = (await async_client.post("/api/v1/printer-locations", json={"name": "Ряд 1", "parent_id": parent})).json()[
        "id"
    ]

    tagged = Printer(name="p1", ip_address="10.0.0.5", serial_number="S-1", access_code="1", location_id=child)
    bare = Printer(name="p2", ip_address="10.0.0.6", serial_number="S-2", access_code="1")
    db_session.add_all([tagged, bare])
    await db_session.commit()
    await replace_links(db_session, tagged.id, [tag1])
    await db_session.commit()

    rsp = await async_client.put(
        "/api/v1/settings/",
        json={
            "stagger_split_by_tags": True,
            "stagger_group_tag_ids": f"[{tag1}, {tag2}]",
            "stagger_split_by_location": True,
            "stagger_group_location_ids": f"[{parent}, 9999]",
        },
    )
    assert rsp.status_code == 200, rsp.text

    # The route committed on its own session; end this one's read transaction so
    # the next query starts fresh against what the route wrote.
    await db_session.commit()
    split = await StaggerSplit.from_settings(db_session)
    resolver = await StaggerGroupResolver.load(db_session, split)

    assert resolver.tags_split and resolver.location_split
    assert resolver.groups_for(tagged.id) == {(tag1, parent)}  # own tag; Ряд 1 → Цех A
    assert resolver.groups_for(bare.id) == {(tag1, parent), (tag2, parent)}  # wildcard on both axes
    assert resolver.is_wildcard(bare.id) is True
    assert resolver.is_wildcard(tagged.id) is False
    assert resolver.universe == {(tag1, parent), (tag2, parent)}  # 9999 is nobody's group
    assert resolver.label((tag1, parent)) == "Фаза 1 · Цех A"


async def test_the_loads_round_trip(async_client):
    before = (await async_client.get("/api/v1/settings/")).json()
    assert (before["stagger_default_load"], before["stagger_model_loads"]) == (1, "{}")
    rsp = await async_client.put(
        "/api/v1/settings/", json={"stagger_default_load": 2, "stagger_model_loads": '{"C12": 3}'}
    )
    assert rsp.status_code == 200, rsp.text
    after = (await async_client.get("/api/v1/settings/")).json()
    assert (after["stagger_default_load"], after["stagger_model_loads"]) == (2, '{"P1S": 3}')
    assert (await async_client.put("/api/v1/settings/", json={"stagger_model_loads": '{"P1S": 0}'})).status_code == 422


async def test_a_printers_own_load_is_set_cleared_and_bounded(async_client, printer_factory):
    printer = await printer_factory(model="H2D")
    url = f"/api/v1/printers/{printer.id}"
    assert (await async_client.get(url)).json()["stagger_load"] is None
    for value, stored in ((4, 4), (None, None)):
        rsp = await async_client.patch(url, json={"stagger_load": value})
        assert rsp.status_code == 200, rsp.text
        assert (await async_client.get(url)).json()["stagger_load"] == stored
    for bad in (0, 100001):
        assert (await async_client.patch(url, json={"stagger_load": bad})).status_code == 422
