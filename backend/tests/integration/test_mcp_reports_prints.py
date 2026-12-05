"""MCP print rows read the archive the screens read: same listing rule, same scope, ids not names."""

from datetime import datetime, timezone

import httpx
import pytest

from backend.app.mcp_server.contracts import DiagnosticAccess
from backend.app.models.archive import PrintArchive
from backend.app.models.archive_part import PrintArchivePart
from backend.app.models.customer import Customer
from backend.app.models.library import LibraryFile
from backend.app.models.project import Project
from backend.app.models.settings import Settings
from backend.app.models.spool import Spool
from backend.app.models.spool_usage_history import SpoolUsageHistory
from backend.app.models.spoolman_usage_history import SpoolmanUsageHistory
from backend.app.services import spoolman_usage_history
from backend.app.services.farm_diagnostics.access import DiagnosticError
from backend.app.services.mcp_reads.prints import PrintFilters, PrintIdInput, get_print, list_prints
from backend.app.services.queue_sources import current_epoch
from backend.tests.integration.test_mcp_base_transport import key, live_app, runtime  # noqa: F401
from backend.tests.integration.test_mcp_farm_diagnostics import data, rpc

pytestmark = pytest.mark.integration


def grant(**overrides):
    values = {
        "key_id": 1,
        "owner_id": 1,
        "permissions": frozenset(),
        "is_admin": True,
        "printer_ids": None,
        "logs_allowed": False,
        "epoch": current_epoch(),
    }
    values.update(overrides)
    return DiagnosticAccess(**values)


async def add_print(db, printer=None, **fields):
    row = PrintArchive(
        printer_id=printer.id if printer else None,
        filename=fields.pop("filename", "part.gcode.3mf"),
        file_path="",
        file_size=0,
        status=fields.pop("status", "completed"),
        **fields,
    )
    db.add(row)
    await db.flush()
    return row


async def rows(db, access=None, **filters):
    result = await list_prints(db, access or grant(), PrintFilters(**filters), "test")
    return result, result.data["prints"]


async def test_list_prints_matches_archive_and_scope(db_session, printer_factory):
    a = await printer_factory(name="Printer A")
    b = await printer_factory(name="Printer B")
    first = await add_print(db_session, a)
    other = await add_print(db_session, b)
    last = await add_print(db_session, a)
    await db_session.commit()

    _, scoped = await rows(db_session, grant(printer_ids=frozenset({a.id})))
    assert [row["id"] for row in scoped] == [last.id, first.id]
    assert scoped[0]["printer"] == {"id": a.id, "name": "Printer A"}

    result, everything = await rows(db_session)
    assert [row["id"] for row in everything] == [last.id, other.id, first.id]
    assert result.next_cursor is None
    assert result.data["timezone"]


async def test_calibration_and_trash_are_not_listed(db_session, printer_factory):
    printer = await printer_factory()
    kept = await add_print(db_session, printer)
    await add_print(db_session, printer, is_calibration=True)
    await add_print(db_session, printer, deleted_at=datetime.now(timezone.utc).replace(tzinfo=None))
    await add_print(db_session, printer, status="archived")
    await db_session.commit()
    _, listed = await rows(db_session)
    assert [row["id"] for row in listed] == [kept.id]
    with pytest.raises(DiagnosticError, match="not_found"):
        await get_print(db_session, grant(), PrintIdInput(archive_id=kept.id + 1), "test")


async def test_print_row_fields(db_session, printer_factory):
    printer = await printer_factory()
    library = LibraryFile(filename="bracket.3mf", file_path="/x/bracket.3mf", file_type="3mf", file_size=1)
    db_session.add(library)
    await db_session.flush()
    from_library = await add_print(
        db_session,
        printer,
        library_file_id=library.id,
        print_name="Bracket",
        filament_used_grams=12.5,
        filament_type="PLA, PETG",
        filament_color="#FF0000,#00FF00",
        cost=0.4,
        energy_kwh=0.2,
        energy_cost=0.05,
        extra_data={"energy_provenance": {"kind": "estimated"}},
        # actual_time_seconds is derived from these two at flush (services/archive_time_metrics)
        started_at=datetime(2026, 11, 1, 10, 0),
        completed_at=datetime(2026, 11, 1, 10, 10),
        print_time_seconds=500,
        defective_count=2,
        quantity=3,
    )
    by_hash = await add_print(
        db_session, printer, source_content_hash="abc", content_hash="def", print_time_seconds=300
    )
    unknown = await add_print(db_session, printer, content_hash="def")
    await db_session.commit()
    _, listed = await rows(db_session)
    row = {item["id"]: item for item in listed}
    first = row[from_library.id]
    assert first["file"] == {"key": f"lib:{library.id}", "library_file_id": library.id, "label": "Bracket"}
    assert first["filament"] == {
        "grams": 12.5,
        "cost": 0.4,
        "materials": ["PLA", "PETG"],
        "colors": ["#FF0000", "#00FF00"],
    }
    assert first["energy"] == {"kwh": 0.2, "cost": 0.05, "kind": "estimated"}
    assert first["wear_cost"] is None
    assert first["total_cost"] == pytest.approx(0.45)
    assert (first["seconds"], first["seconds_basis"]) == (600, "actual")
    assert (first["defective"], first["quantity"]) == (2, 3)
    assert row[by_hash.id]["file"]["key"] == "hash:abc"
    assert (row[by_hash.id]["seconds"], row[by_hash.id]["seconds_basis"]) == (300, "estimate")
    assert row[by_hash.id]["total_cost"] is None
    assert row[unknown.id]["file"]["key"] == "hash:def"
    assert (row[unknown.id]["seconds"], row[unknown.id]["seconds_basis"]) == (None, None)


async def test_paging_by_cursor(db_session, printer_factory):
    printer = await printer_factory()
    for _ in range(5):
        await add_print(db_session, printer)
    await db_session.commit()
    seen, cursor, pages = [], None, 0
    while True:
        result = await list_prints(db_session, grant(), PrintFilters(limit=2, cursor=cursor), "test")
        pages += 1
        seen += [row["id"] for row in result.data["prints"]]
        cursor = result.next_cursor
        if cursor is None:
            break
    assert pages == 3
    assert len(seen) == len(set(seen)) == 5
    assert seen == sorted(seen, reverse=True)
    with pytest.raises(DiagnosticError, match="invalid_cursor"):
        first = await list_prints(db_session, grant(), PrintFilters(limit=2), "test")
        await list_prints(db_session, grant(), PrintFilters(limit=2, cursor=first.next_cursor, status=["failed"]), "t")


async def test_filters_narrow_the_rows(db_session, printer_factory):
    a = await printer_factory()
    b = await printer_factory()
    failed = await add_print(db_session, a, status="failed", filament_type="PETG")
    await add_print(db_session, b, status="completed", filament_type="PLA")
    await db_session.commit()
    _, by_status = await rows(db_session, status=["failed"])
    assert [row["id"] for row in by_status] == [failed.id]
    _, by_printer = await rows(db_session, printer_ids=[a.id])
    assert [row["id"] for row in by_printer] == [failed.id]
    _, by_material = await rows(db_session, material="petg")
    assert [row["id"] for row in by_material] == [failed.id]


async def test_customer_person_name_hidden_without_personal(db_session, printer_factory):
    printer = await printer_factory()
    person = Customer(name="Ivan Petrenko", kind="private")
    db_session.add(person)
    await db_session.flush()
    order = Project(name="Gift order", customer_id=person.id)
    db_session.add(order)
    await db_session.flush()
    await add_print(db_session, printer, project_id=order.id)
    await db_session.commit()

    result, [row] = await rows(db_session)
    assert row["customer"] == {"id": person.id, "code": f"CU-{person.id:04d}", "name": None, "kind": "private"}
    assert row["order"]["name"] == "Gift order"
    assert "personal_data_hidden" in result.warnings

    result, [row] = await rows(db_session, grant(personal_allowed=True))
    assert row["customer"]["name"] == "Ivan Petrenko"
    assert "personal_data_hidden" not in result.warnings

    reader = grant(
        is_admin=False,
        permissions=frozenset({"printers:read", "archives:read_all", "stats:read"}),
        personal_allowed=True,
    )
    _, [row] = await rows(db_session, reader)
    assert row["customer"]["name"] is None


async def test_customer_name_needs_the_customers_screen(db_session, printer_factory):
    """The Archive screen shows an order's name, never its customer's: that is the Customers screen's."""
    printer = await printer_factory()
    company = Customer(name="Acme Ltd", kind="company")
    db_session.add(company)
    await db_session.flush()
    order = Project(name="Acme order", customer_id=company.id)
    db_session.add(order)
    await db_session.flush()
    await add_print(db_session, printer, project_id=order.id)
    await db_session.commit()
    prints_only = grant(is_admin=False, permissions=frozenset({"printers:read", "archives:read_all", "stats:read"}))
    result, [row] = await rows(db_session, prints_only)
    assert row["customer"] == {"id": company.id, "code": f"CU-{company.id:04d}", "name": None, "kind": "company"}
    assert row["order"]["name"] == "Acme order"
    assert "customer_names_hidden" in result.warnings
    assert "personal_data_hidden" not in result.warnings
    with_customers = grant(
        is_admin=False,
        permissions=frozenset({"printers:read", "archives:read_all", "stats:read", "customers:read"}),
    )
    result, [row] = await rows(db_session, with_customers)
    assert row["customer"]["name"] == "Acme Ltd"
    assert "customer_names_hidden" not in result.warnings


async def test_get_print_parts_and_slots(db_session, printer_factory):
    printer = await printer_factory()
    db_session.add_all(
        [Settings(key="spoolman_enabled", value="true"), Settings(key="spoolman_url", value="http://spoolman.test")]
    )
    await db_session.commit()
    token = await spoolman_usage_history.source_token(db_session)
    row = await add_print(db_session, printer, filament_used_grams=20)
    spool = Spool(material="PLA", brand="Acme", color_name="Red")
    db_session.add(spool)
    await db_session.flush()
    db_session.add_all(
        [
            PrintArchivePart(archive_id=row.id, name="Gear", name_key="gear", quantity=4, defective=1),
            SpoolUsageHistory(spool_id=spool.id, printer_id=printer.id, archive_id=row.id, weight_used=15, cost=0.3),
            SpoolmanUsageHistory(
                source_token=token,
                spoolman_spool_id=77,
                printer_id=printer.id,
                archive_id=row.id,
                weight_used=5,
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
                material="PETG",
            ),
            # A previous Spoolman's row: its spool 78 is a spool of another database (the screens'
            # rule, ``current_token``), so the card leaves it out and says so.
            SpoolmanUsageHistory(
                source_token="another-spoolman",
                spoolman_spool_id=78,
                printer_id=printer.id,
                archive_id=row.id,
                weight_used=900,
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            ),
        ]
    )
    await db_session.commit()
    result = await get_print(db_session, grant(), PrintIdInput(archive_id=row.id), "test")
    detail = result.data["print"]
    assert detail["id"] == row.id
    assert detail["parts"] == [{"name": "Gear", "quantity": 4, "defective": 1}]
    slots = {(slot["source"], slot["spool_id"]): slot for slot in detail["filament_slots"]}
    assert slots["inventory", spool.id]["grams"] == 15
    assert slots["inventory", spool.id]["material"] == "PLA"
    assert slots["spoolman", 77]["grams"] == 5
    assert slots["spoolman", 77]["material"] == "PETG"
    assert ("spoolman", 78) not in slots
    assert "previous_spoolman_usage_omitted" in result.warnings

    scoped = grant(printer_ids=frozenset({printer.id + 100}))
    with pytest.raises(DiagnosticError, match="not_found"):
        await get_print(db_session, scoped, PrintIdInput(archive_id=row.id), "test")


async def test_capabilities_name_report_modules(async_client, runtime):  # noqa: F811
    created = await key(async_client)
    async with live_app() as url, httpx.AsyncClient() as http:
        caps = data(await rpc(http, url, created["key"], "bamdude_get_capabilities"))["data"]
        assert caps["reports_contract"] == 1
        assert "prints" in caps["enabled_modules"]
        assert caps["report_limits"]["rows_page_max"] == 100
        assert "bamdude_list_prints" in caps["tool_names"]
        listed = data(await rpc(http, url, created["key"], "bamdude_list_prints", {"limit": 5}))
        assert listed["data"]["prints"] == []
