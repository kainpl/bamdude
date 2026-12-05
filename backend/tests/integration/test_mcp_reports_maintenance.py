"""Maintenance history for reports: the History tab's entries, narrowed as the tab narrows them."""

from datetime import datetime

import pytest

from backend.app.models.maintenance import MaintenanceHistory, MaintenanceType, PrinterMaintenance
from backend.app.services.mcp_reads.maintenance import MaintenanceInput, list_maintenance
from backend.tests.integration.test_mcp_reports_prints import grant

pytestmark = pytest.mark.integration


async def history(db, access=None, **args):
    return (await list_maintenance(db, access or grant(), MaintenanceInput(**args), "test")).data["maintenance"]


async def farm(db, printer_factory):
    first = await printer_factory(name="Left")
    second = await printer_factory(name="Right")
    rods = MaintenanceType(name="Lubricate rods", type_code="lubricate_rods", is_system=True)
    nozzle = MaintenanceType(name="Clean nozzle", type_code="clean_nozzle", is_system=True)
    db.add_all([rods, nozzle])
    await db.flush()
    tasks = {}
    for printer in (first, second):
        for kind in (rods, nozzle):
            task = PrinterMaintenance(printer_id=printer.id, maintenance_type_id=kind.id)
            db.add(task)
            await db.flush()
            tasks[printer.id, kind.type_code] = task
    entries = [
        MaintenanceHistory(
            printer_maintenance_id=tasks[first.id, "lubricate_rods"].id,
            printer_id=first.id,
            printer_name="Left",
            maintenance_type_name="Lubricate rods",
            performed_by_name="operator",
            performed_at=datetime(2026, 10, 1, 8),
            hours_at_maintenance=310.5,
            notes="white grease",
        ),
        MaintenanceHistory(
            printer_maintenance_id=tasks[second.id, "clean_nozzle"].id,
            printer_id=second.id,
            printer_name="Right",
            maintenance_type_name="Clean nozzle",
            performed_at=datetime(2026, 10, 2, 8),
            hours_at_maintenance=120.0,
        ),
        # The printer is gone: its entry stays, with the names it had.
        MaintenanceHistory(
            printer_id=None,
            printer_name="Retired",
            maintenance_type_name="Lubricate rods",
            performed_at=datetime(2026, 9, 1, 8),
            hours_at_maintenance=900.0,
        ),
    ]
    db.add_all(entries)
    await db.commit()
    return first, second, entries


async def test_maintenance_history_scoped_by_printer(db_session, printer_factory):
    first, second, entries = await farm(db_session, printer_factory)
    rows = await history(db_session)
    # Newest written first, as every report list pages (by id); each row carries its own time.
    assert [row["id"] for row in rows] == [entries[2].id, entries[1].id, entries[0].id]
    newest = rows[2]
    assert newest["printer"] == {"id": first.id, "name": "Left"}
    assert (newest["type_code"], newest["type_name"]) == ("lubricate_rods", "Lubricate rods")
    assert newest["performed_at"].startswith("2026-10-01T08:00")
    assert (newest["hours_at_maintenance"], newest["notes"], newest["performed_by"]) == (
        310.5,
        "white grease",
        "operator",
    )
    assert rows[0]["printer"] == {"id": None, "name": "Retired"}
    scoped = await history(db_session, grant(printer_ids=frozenset({first.id})))
    # A printer-scoped key sees its printers' entries only — not a deleted printer's either.
    assert [row["id"] for row in scoped] == [entries[0].id]
    assert [row["id"] for row in await history(db_session, printer_ids=[second.id])] == [entries[1].id]
    in_october = await history(db_session, **{"from": "2026-10-01T00:00:00Z"})
    assert {row["id"] for row in in_october} == {entries[0].id, entries[1].id}


async def test_maintenance_filtered_by_type(db_session, printer_factory):
    _first, _second, entries = await farm(db_session, printer_factory)
    assert [row["id"] for row in await history(db_session, type_code="clean_nozzle")] == [entries[1].id]
    paged = await list_maintenance(db_session, grant(), MaintenanceInput(limit=2), "test")
    rest = await list_maintenance(db_session, grant(), MaintenanceInput(limit=2, cursor=paged.next_cursor), "test")
    assert [row["id"] for row in (*paged.data["maintenance"], *rest.data["maintenance"])] == [
        entries[2].id,
        entries[1].id,
        entries[0].id,
    ]
    assert rest.next_cursor is None
