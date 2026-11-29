"""H3C and P3C maintenance (N01 stage D §8): their own tasks, the generic ones they replace, the clock.

H3C: upstream's 14 tasks from Bambu's H3C / AMS 3H guides. P3C: the 9 sections of Bambu's
"P3C Regular Cleaning and Maintenance" page. A model's tasks exist and are listed only while a
printer of that model does; a calendar task never performed counts from when the printer was
added. Every check goes through the overview the Maintenance page reads — a check of
``_should_apply_to_printer`` alone passed before the change.
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from backend.app.api.routes.maintenance import H3C_MAINTENANCE_TYPES, P3C_MAINTENANCE_TYPES
from backend.app.models.maintenance import MaintenanceType
from backend.app.models.settings import Settings

H3C_CODES = {t["type_code"] for t in H3C_MAINTENANCE_TYPES}
P3C_CODES = {t["type_code"] for t in P3C_MAINTENANCE_TYPES}
RAIL_TASKS = {"lubricate_linear_rails", "clean_linear_rails"}
ROD_TASKS = {"clean_carbon_rods", "lubricate_steel_rods", "clean_steel_rods"} | RAIL_TASKS


async def _codes(async_client: AsyncClient, printer_id: int) -> dict[str, dict]:
    response = await async_client.get(f"/api/v1/maintenance/printers/{printer_id}")
    assert response.status_code == 200, response.text
    return {item["maintenance_type_code"]: item for item in response.json()["maintenance_items"]}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_an_h3c_gets_its_own_fourteen_tasks_and_not_the_four_they_replace(async_client, printer_factory):
    printer = await printer_factory(name="H3C", model="H3C")
    codes = await _codes(async_client, printer.id)
    assert set(codes) >= H3C_CODES
    assert not (set(codes) & (RAIL_TASKS | {"clean_nozzle", "check_ptfe_tube", "clean_carbon_rods"}))
    assert {"check_belt_tension", "clean_build_plate"} <= set(codes)
    assert not (set(codes) & P3C_CODES)
    filter_task = codes["h3c_replace_air_filter"]
    assert (filter_task["interval_type"], filter_task["interval_hours"]) == ("hours", 1440.0)
    assert filter_task["maintenance_type_wiki_url"] == "https://wiki.bambulab.com/en/h3c/maintenance/replace-air-filter"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_a_p3c_gets_its_nine_and_no_rod_task(async_client, printer_factory):
    printer = await printer_factory(name="P3C", model="N11")  # the internal code, as some rows hold it
    codes = await _codes(async_client, printer.id)
    assert set(codes) >= P3C_CODES
    assert not (set(codes) & (ROD_TASKS | {"clean_nozzle", "check_ptfe_tube"}))
    assert not (set(codes) & H3C_CODES)
    assert len(P3C_CODES) == 9 and len(H3C_CODES) == 14


@pytest.mark.asyncio
@pytest.mark.integration
async def test_carbon_never_shows_on_a_rack_printer_through_a_wildcard_row(async_client, printer_factory, db_session):
    """The way "Clean Carbon Rods" reached an H3C / P3C: a row whose models were left ``["*"]``."""
    h3c = await printer_factory(name="H3C", model="H3C")
    p3c = await printer_factory(name="P3C", model="P3C")
    await async_client.get("/api/v1/maintenance/types")  # seeds the defaults
    await db_session.execute(
        update(MaintenanceType).where(MaintenanceType.type_code == "clean_carbon_rods").values(printer_models='["*"]')
    )
    await db_session.commit()
    assert "clean_carbon_rods" not in await _codes(async_client, h3c.id)
    assert "clean_carbon_rods" not in await _codes(async_client, p3c.id)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_a_model_s_tasks_exist_and_list_only_while_a_printer_of_it_does(
    async_client, printer_factory, db_session
):
    listed = {t["type_code"] for t in (await async_client.get("/api/v1/maintenance/types")).json()}
    assert not (listed & (H3C_CODES | P3C_CODES))
    rows = (await db_session.execute(select(MaintenanceType.type_code))).scalars().all()
    assert not (set(rows) & (H3C_CODES | P3C_CODES))

    await printer_factory(name="H3C", model="H3C")
    listed = {t["type_code"] for t in (await async_client.get("/api/v1/maintenance/types")).json()}
    assert listed >= H3C_CODES
    assert not (listed & P3C_CODES)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_a_new_h3c_s_calendar_tasks_count_from_when_it_was_added(async_client, printer_factory):
    printer = await printer_factory(name="H3C", model="H3C")
    rails = (await _codes(async_client, printer.id))["h3c_lubricate_xy_rails"]
    assert rails["is_due"] is False
    assert 29.0 < rails["days_until_due"] <= 30.0
    # A clock only: no performance is claimed (acceptance A1-02).
    assert rails["last_performed_at"] is None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_model_tasks_are_seeded_in_the_system_language(async_client, printer_factory, db_session):
    db_session.add(Settings(key="language", value="uk"))
    await db_session.commit()
    await printer_factory(name="H3C", model="H3C")
    await async_client.get("/api/v1/maintenance/types")
    row = (
        await db_session.execute(select(MaintenanceType).where(MaintenanceType.type_code == "h3c_replace_air_filter"))
    ).scalar_one()
    assert row.name == "Замінити повітряний фільтр (H3C)"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_an_a1_mini_list_still_matches_after_the_model_is_normalised(async_client, printer_factory):
    """Both sides of the ``printer_models`` check go through one helper; "A1 Mini" still is "A1 Mini"."""
    printer = await printer_factory(name="A1 Mini", model="A1 Mini")
    codes = await _codes(async_client, printer.id)
    assert set(codes) >= RAIL_TASKS
    assert "clean_carbon_rods" not in codes
