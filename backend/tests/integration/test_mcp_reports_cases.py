"""The users' report questions, answered through the real ``/mcp`` with a key: each one a route of
tools, never a built-in report (spec mcp-reports, acceptance cases)."""

from datetime import datetime

import httpx
import pytest

from backend.app.models.archive import PrintArchive
from backend.app.models.library import LibraryFile
from backend.app.models.project import Project
from backend.tests.integration.test_mcp_base_transport import key, live_app, runtime  # noqa: F401
from backend.tests.integration.test_mcp_farm_diagnostics import data, error, rpc
from backend.tests.integration.test_workshop_stock_plan_regressions import archive, shop  # noqa: F401

pytestmark = pytest.mark.integration


def printed(printer, *, at, grams=None, cost=None, energy=None, wear=None, file=None, status="completed"):
    return PrintArchive(
        printer_id=printer.id,
        library_file_id=file.id if file else None,
        filename=file.filename if file else "loose.gcode.3mf",
        file_path="",
        file_size=0,
        status=status,
        created_at=at,
        filament_used_grams=grams,
        cost=cost,
        energy_cost=energy,
        wear_cost=wear,
    )


async def test_filament_by_printer_and_month(committing_client, db_session, printer_factory, runtime):  # noqa: F811
    left = await printer_factory(name="Left")
    right = await printer_factory(name="Right")
    db_session.add_all(
        [
            printed(left, at=datetime(2026, 9, 3, 10), grams=120.0),
            printed(left, at=datetime(2026, 9, 20, 10), grams=30.5),
            printed(left, at=datetime(2026, 10, 1, 10), grams=10.0),
            printed(right, at=datetime(2026, 10, 2, 10), grams=None),
            printed(right, at=datetime(2026, 10, 3, 10), grams=44.0),
        ]
    )
    await db_session.commit()
    created = await key(committing_client)
    async with live_app() as url, httpx.AsyncClient() as http:
        result = data(
            await rpc(
                http,
                url,
                created["key"],
                "bamdude_aggregate_prints",
                {"group_by": ["printer", "month"], "timezone": "UTC"},
            )
        )["data"]
    grams = {(g["key"]["printer"], g["key"]["month"]): g["metrics"]["filament_grams"] for g in result["groups"]}
    assert grams == {
        (left.id, "2026-09"): 150.5,
        (left.id, "2026-10"): 10.0,
        (right.id, "2026-10"): 44.0,
    }
    unknown = {
        (g["key"]["printer"], g["key"]["month"]): g["metrics"]["filament_grams_unknown_prints"]
        for g in result["groups"]
    }
    assert unknown[(right.id, "2026-10")] == 1
    labels = {g["key"]["printer"]: g["labels"]["printer"] for g in result["groups"]}
    assert labels == {left.id: "Left", right.id: "Right"}


async def test_order_cost_and_margin(committing_client, db_session, shop, runtime):  # noqa: F811
    row, _parts = await archive(db_session, shop, status="completed", quantities=(6, 2))
    row.cost, row.energy_cost, row.wear_cost = 3.0, 0.5, 0.25
    order = await db_session.get(Project, shop["order"])
    order.price = 25.0
    await db_session.commit()
    created = await key(committing_client)
    async with live_app() as url, httpx.AsyncClient() as http:
        orders = data(await rpc(http, url, created["key"], "bamdude_list_orders"))["data"]["orders"]
    [listed] = [o for o in orders if o["id"] == order.id]
    card = (await committing_client.get(f"/api/v1/projects/{order.id}")).json()["figures"]
    assert listed["figures"]["total_cost"] == card["total_cost"] == 3.75
    assert listed["figures"]["margin"] == card["margin"] == 21.25


async def test_a_key_reads_only_what_its_own_scope_allows(committing_client, runtime):  # noqa: F811
    """A key is its owner's rights ∩ its own scope, as on REST: customers are the Manage Workshop
    scope's, so a status-read key does not reach them through MCP either."""
    status_only = (
        await committing_client.post(
            "/api/v1/api-keys/",
            json={
                "name": "status only",
                "can_access_mcp": True,
                "can_queue": False,
                "can_control_printer": False,
                "can_manage_projects": False,
            },
        )
    ).json()
    workshop = await key(committing_client)
    assert (
        await committing_client.get("/api/v1/customers/", headers={"X-API-Key": status_only["key"]})
    ).status_code == 403
    async with live_app() as url, httpx.AsyncClient() as http:
        refused = await rpc(http, url, status_only["key"], "bamdude_list_customers")
        allowed = await rpc(http, url, workshop["key"], "bamdude_list_customers")
        capabilities = data(await rpc(http, url, status_only["key"], "bamdude_get_capabilities"))["data"]
    assert error(refused) in {"forbidden", "unknown_tool"}
    assert "customers" in data(allowed)["data"]
    assert "bamdude_list_customers" not in capabilities["tool_names"]
    assert "bamdude_list_orders" in capabilities["tool_names"]


async def test_files_printed_how_often_and_what_they_cost(
    committing_client,
    db_session,
    printer_factory,
    runtime,  # noqa: F811
):
    printer = await printer_factory(name="Farm")
    bracket = LibraryFile(filename="bracket.3mf", file_path="/x/bracket.3mf", file_type="3mf", file_size=1)
    hook = LibraryFile(filename="hook.3mf", file_path="/x/hook.3mf", file_type="3mf", file_size=1)
    db_session.add_all([bracket, hook])
    await db_session.flush()
    db_session.add_all(
        [
            printed(printer, at=datetime(2026, 10, 1), file=bracket, cost=1.0, energy=0.2, wear=0.1),
            printed(printer, at=datetime(2026, 10, 2), file=bracket, cost=1.5, energy=0.3, wear=0.1),
            printed(printer, at=datetime(2026, 10, 3), file=bracket, cost=0.4, energy=None, status="failed"),
            printed(printer, at=datetime(2026, 10, 4), file=hook, cost=0.8, energy=0.1, wear=None),
        ]
    )
    await db_session.commit()
    created = await key(committing_client)
    async with live_app() as url, httpx.AsyncClient() as http:
        result = data(
            await rpc(http, url, created["key"], "bamdude_aggregate_prints", {"group_by": ["file"], "timezone": "UTC"})
        )["data"]
        by_file = {g["key"]["file"]: g for g in result["groups"]}
        group = by_file[f"lib:{bracket.id}"]
        rows = data(
            await rpc(
                http,
                url,
                created["key"],
                "bamdude_list_prints",
                {"library_file_id": int(group["key"]["file"].removeprefix("lib:"))},
            )
        )["data"]["prints"]
    metrics = group["metrics"]
    assert (metrics["prints"], metrics["completed"], metrics["failed"]) == (3, 2, 1)
    assert metrics["filament_cost"] == pytest.approx(2.9)
    assert metrics["energy_cost"] == pytest.approx(0.5)
    # A print with no energy figure (no plug measured it) is counted, not read as 0 kWh.
    assert metrics["energy_cost_unknown_prints"] == 1
    assert metrics["energy_kwh_unknown_prints"] == 3
    assert metrics["wear_cost"] == pytest.approx(0.2)
    assert metrics["total_cost"] == pytest.approx(3.6)
    assert group["labels"]["file"]
    assert by_file[f"lib:{hook.id}"]["metrics"]["wear_unknown_prints"] == 1
    assert len(rows) == 3
    assert {row["file"]["library_file_id"] for row in rows} == {bracket.id}
    assert sorted(row["total_cost"] for row in rows) == pytest.approx([0.4, 1.3, 1.9])
