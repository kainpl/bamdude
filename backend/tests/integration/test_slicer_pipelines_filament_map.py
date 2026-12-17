"""A saved slice set keeps each filament's side (G01·П1 §10, m316).

``filament_map`` holds one entry per filament – 0 lets BamDude decide, 1 the left extruder, 2 the right one
(the slice request's own values). A map of another length than the set's filaments is refused; a map of zeros
is stored as no map (upstream). An update leaves the map alone when it does not send it, clears it with null,
and a new filament list the stored map does not fit drops it (upstream fe23f3eac). A stored value of the wrong
length or shape reads as no map.
"""

from types import SimpleNamespace

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from backend.app.api.routes.slicer_pipelines import stored_filament_map
from backend.app.migrations import m316_slicer_pipeline_filament_map as migration

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

URL = "/api/v1/slicer-pipelines/"


def _ref(id_: str) -> dict:
    return {"source": "local", "id": id_}


def _payload(**overrides) -> dict:
    payload = {
        "name": "H2D set",
        "printer_preset": _ref("1"),
        "process_preset": _ref("2"),
        "filament_presets": [_ref("11"), _ref("12")],
    }
    payload.update(overrides)
    return payload


async def _created(client: AsyncClient, **overrides) -> dict:
    resp = await client.post(URL, json=_payload(**overrides))
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _stored(test_engine, pipeline_id: int):
    async with test_engine.begin() as conn:
        return (
            await conn.execute(
                text("SELECT filament_map_json FROM slicer_pipelines WHERE id = :id"), {"id": pipeline_id}
            )
        ).scalar_one()


class TestCreate:
    async def test_a_side_per_filament_is_kept(self, async_client):
        created = await _created(async_client, filament_map=[1, 2])
        assert created["filament_map"] == [1, 2]
        again = await async_client.get(f"{URL}{created['id']}")
        assert again.json()["filament_map"] == [1, 2]

    async def test_no_map_is_none(self, async_client):
        assert (await _created(async_client))["filament_map"] is None

    async def test_a_map_of_another_length_is_refused(self, async_client):
        resp = await async_client.post(URL, json=_payload(filament_map=[1]))
        assert resp.status_code == 422

    async def test_a_side_that_is_no_extruder_is_refused(self, async_client):
        resp = await async_client.post(URL, json=_payload(filament_map=[3, 0]))
        assert resp.status_code == 422

    async def test_a_map_of_zeros_is_stored_as_none(self, async_client, test_engine):
        created = await _created(async_client, filament_map=[0, 0])
        assert created["filament_map"] is None
        assert await _stored(test_engine, created["id"]) is None


class TestUpdate:
    async def test_a_map_not_sent_is_kept(self, async_client):
        created = await _created(async_client, filament_map=[1, 2])
        resp = await async_client.put(f"{URL}{created['id']}", json={"name": "renamed"})
        assert resp.json()["filament_map"] == [1, 2]

    async def test_null_clears_it(self, async_client, test_engine):
        created = await _created(async_client, filament_map=[1, 2])
        resp = await async_client.put(f"{URL}{created['id']}", json={"filament_map": None})
        assert resp.json()["filament_map"] is None
        assert await _stored(test_engine, created["id"]) is None

    async def test_zeros_clear_it(self, async_client):
        created = await _created(async_client, filament_map=[1, 2])
        resp = await async_client.put(f"{URL}{created['id']}", json={"filament_map": [0, 0]})
        assert resp.json()["filament_map"] is None

    async def test_a_map_is_checked_against_the_stored_filaments(self, async_client):
        created = await _created(async_client)
        resp = await async_client.put(f"{URL}{created['id']}", json={"filament_map": [1]})
        assert resp.status_code == 422
        resp = await async_client.put(f"{URL}{created['id']}", json={"filament_map": [2, 1]})
        assert resp.json()["filament_map"] == [2, 1]

    async def test_a_map_is_checked_against_the_filaments_sent_with_it(self, async_client):
        created = await _created(async_client)
        resp = await async_client.put(
            f"{URL}{created['id']}", json={"filament_presets": [_ref("13")], "filament_map": [1, 2]}
        )
        assert resp.status_code == 422
        resp = await async_client.put(
            f"{URL}{created['id']}", json={"filament_presets": [_ref("13")], "filament_map": [2]}
        )
        assert resp.json()["filament_map"] == [2]

    async def test_new_filaments_the_map_does_not_fit_drop_it(self, async_client):
        created = await _created(async_client, filament_map=[1, 2])
        resp = await async_client.put(f"{URL}{created['id']}", json={"filament_presets": [_ref("13")]})
        assert resp.json()["filament_map"] is None

    async def test_a_dropped_map_does_not_come_back_with_two_filaments(self, async_client):
        created = await _created(async_client, filament_map=[1, 2])
        await async_client.put(f"{URL}{created['id']}", json={"filament_presets": [_ref("13")]})
        resp = await async_client.put(f"{URL}{created['id']}", json={"filament_presets": [_ref("13"), _ref("14")]})
        assert resp.json()["filament_map"] is None

    async def test_new_filaments_of_the_same_count_keep_it(self, async_client):
        created = await _created(async_client, filament_map=[1, 2])
        resp = await async_client.put(f"{URL}{created['id']}", json={"filament_presets": [_ref("13"), _ref("14")]})
        assert resp.json()["filament_map"] == [1, 2]


class TestTheStoredValue:
    @pytest.mark.parametrize(
        "stored",
        ["not json", "[1]", "[1, 3]", '{"a": 1}', "[1, true]", '["1", "2"]', "[0, 0]"],
    )
    async def test_a_value_of_the_wrong_length_or_shape_reads_as_none(self, stored):
        row = SimpleNamespace(
            id=1,
            filament_map_json=stored,
            filament_presets_json='[{"source": "local", "id": "1"}, {"source": "local", "id": "2"}]',
        )
        assert stored_filament_map(row) is None

    async def test_a_damaged_row_still_lists(self, async_client, test_engine):
        created = await _created(async_client, filament_map=[1, 2])
        async with test_engine.begin() as conn:
            await conn.execute(
                text("UPDATE slicer_pipelines SET filament_map_json = 'not json' WHERE id = :id"), {"id": created["id"]}
            )
        listed = (await async_client.get(URL)).json()["pipelines"]
        assert [p["filament_map"] for p in listed] == [None]


async def test_the_migration_adds_the_column_once(test_engine):
    async with test_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO slicer_pipelines (name, printer_preset_source, printer_preset_id, process_preset_source,"
                " process_preset_id, filament_presets_json, is_deleted) VALUES ('old', 'local', '1', 'local', '2', '[]', 0)"
            )
        )
        await conn.execute(text("ALTER TABLE slicer_pipelines DROP COLUMN filament_map_json"))
    async with test_engine.begin() as conn:
        await migration.upgrade(conn)
        await migration.upgrade(conn)  # a rerun adds nothing
        values = (await conn.execute(text("SELECT filament_map_json FROM slicer_pipelines"))).scalars().all()
    assert values == [None]
