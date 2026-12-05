"""The print aggregate is the Statistics' arithmetic, grouped the way the assistant asks."""

from datetime import datetime

import pytest

from backend.app.models.customer import Customer
from backend.app.models.library import LibraryFile
from backend.app.models.product import Product, ProductPlate
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine
from backend.app.services.farm_diagnostics.access import DiagnosticError
from backend.app.services.mcp_reads import prints_aggregate
from backend.app.services.mcp_reads.prints_aggregate import PrintAggregateInput, aggregate_prints
from backend.tests.integration.test_mcp_reports_prints import add_print, grant

pytestmark = pytest.mark.integration

PRINTS = frozenset({"printers:read", "archives:read_all", "stats:read"})


async def agg(db, access=None, **args):
    args.setdefault("timezone", "UTC")
    return await aggregate_prints(db, access or grant(), PrintAggregateInput(**args), "test")


def by(result, *dims):
    return {tuple(group["key"][dim] for dim in dims): group for group in result.data["groups"]}


async def test_totals_equal_statistics_overview(committing_client, db_session, printer_factory):
    a = await printer_factory()
    b = await printer_factory()
    await add_print(
        db_session,
        a,
        filament_used_grams=120.25,
        cost=2.5,
        energy_kwh=0.4,
        energy_cost=0.12,
        wear_cost=0.3,
        extra_data={"energy_provenance": {"kind": "measured"}},
    )
    await add_print(
        db_session,
        b,
        status="failed",
        filament_used_grams=30,
        cost=0.6,
        energy_kwh=0.1,
        energy_cost=0.03,
        extra_data={"energy_provenance": {"kind": "estimated"}},
    )
    await add_print(db_session, b, extra_data={"energy_provenance": {"kind": "unavailable"}})
    await add_print(db_session, a, is_calibration=True, filament_used_grams=99, cost=9)
    await db_session.commit()
    totals = (await agg(db_session, group_by=["printer"])).data["totals"]
    screen = (await committing_client.get("/api/v1/statistics/overview")).json()
    assert round(totals["filament_grams"], 1) == screen["total_filament_grams"]
    assert round(totals["filament_cost"], 2) == screen["total_cost"]
    assert round(totals["energy_kwh"], 3) == screen["print_energy_kwh"]
    assert round(totals["energy_cost"], 3) == screen["print_energy_cost"]
    assert round(totals["wear_cost"], 2) == screen["total_wear_cost"]
    assert totals["energy_estimated_prints"] == screen["print_energy_estimated"] == 1
    assert totals["energy_unavailable_prints"] == screen["print_energy_unavailable"] == 1
    assert totals["prints"] == screen["total_prints"] == 3
    assert totals["completed"] == screen["successful_prints"]
    assert totals["filament_grams_unknown_prints"] == 1
    assert totals["wear_unknown_prints"] == 2
    assert totals["total_cost"] == pytest.approx(2.5 + 0.6 + 0.12 + 0.03 + 0.3)


async def test_by_printer_equals_statistics_aggregate(committing_client, db_session, printer_factory):
    a = await printer_factory()
    b = await printer_factory()
    await add_print(db_session, a, filament_used_grams=10, print_time_seconds=100)
    await add_print(db_session, a, status="failed", filament_used_grams=5, print_time_seconds=50)
    await add_print(db_session, b, filament_used_grams=7, print_time_seconds=70)
    await db_session.commit()
    groups = by(await agg(db_session, group_by=["printer"]), "printer")
    screen = (await committing_client.get("/api/v1/statistics/aggregate")).json()["by_printer"]
    assert len(screen) == len(groups) == 2
    for row in screen:
        metrics = groups[(row["printer_id"],)]["metrics"]
        assert metrics["prints"] == row["prints"]
        assert metrics["completed"] == row["completed"]
        assert metrics["failed"] == row["failed"]
        assert metrics["filament_grams"] == pytest.approx(row["grams"])
        assert metrics["seconds"] == pytest.approx(row["seconds"])
    assert groups[(a.id,)]["metrics"]["seconds_estimated_prints"] == 2


async def test_filament_by_printer_and_month(db_session, printer_factory):
    a = await printer_factory(name="Alpha")
    b = await printer_factory(name="Beta")
    for printer, month, grams in ((a, 9, 10), (a, 10, 20), (b, 9, 30), (b, 10, 40), (a, 10, 5)):
        await add_print(db_session, printer, filament_used_grams=grams, created_at=datetime(2026, month, 15, 12))
    await db_session.commit()
    result = await agg(db_session, group_by=["printer", "month"])
    groups = by(result, "printer", "month")
    assert {key: group["metrics"]["filament_grams"] for key, group in groups.items()} == {
        (a.id, "2026-09"): 10,
        (a.id, "2026-10"): 25,
        (b.id, "2026-09"): 30,
        (b.id, "2026-10"): 40,
    }
    assert groups[(a.id, "2026-09")]["labels"]["printer"] == "Alpha"
    assert [group["key"]["month"] for group in result.data["groups"] if group["key"]["printer"] == a.id] == [
        "2026-09",
        "2026-10",
    ]
    assert result.data["timezone"] == "UTC"
    assert result.data["group_by"] == ["printer", "month"]


async def test_month_boundary_in_user_timezone(db_session, printer_factory):
    printer = await printer_factory()
    await add_print(db_session, printer, filament_used_grams=1, created_at=datetime(2026, 10, 31, 21, 30))
    await add_print(db_session, printer, filament_used_grams=2, created_at=datetime(2026, 10, 31, 22, 30))
    await db_session.commit()
    kyiv = by(await agg(db_session, group_by=["month"], timezone="Europe/Kyiv"), "month")
    assert {key[0]: group["metrics"]["filament_grams"] for key, group in kyiv.items()} == {"2026-10": 1, "2026-11": 2}
    utc = by(await agg(db_session, group_by=["month"], timezone="UTC"), "month")
    assert {key[0]: group["metrics"]["filament_grams"] for key, group in utc.items()} == {"2026-10": 3}
    days = by(await agg(db_session, group_by=["week"], timezone="Europe/Kyiv"), "week")
    assert set(days) == {("2026-W44",)}


async def test_material_split_like_statistics(db_session, printer_factory):
    printer = await printer_factory()
    await add_print(db_session, printer, filament_used_grams=100, filament_type="PLA,PETG", filament_color="#FFF")
    await add_print(db_session, printer, filament_used_grams=10)
    await db_session.commit()
    result = await agg(db_session, group_by=["material"])
    groups = by(result, "material")
    assert groups[("PLA",)]["metrics"]["filament_grams"] == 50
    assert groups[("PETG",)]["metrics"]["filament_grams"] == 50
    assert groups[("PLA",)]["metrics"]["prints"] == groups[("PETG",)]["metrics"]["prints"] == 1
    assert groups[("Unknown",)]["metrics"]["filament_grams"] == 10
    assert result.data["split_dimensions"] == ["material"]
    assert result.data["totals"]["filament_grams"] == 110
    colors = by(await agg(db_session, group_by=["color"]), "color")
    assert set(colors) == {("#FFF",), (None,)}


async def test_unknown_weight_counted_not_zero(db_session, printer_factory):
    printer = await printer_factory()
    await add_print(db_session, printer, filament_used_grams=10, cost=1)
    await add_print(db_session, printer)
    await db_session.commit()
    [group] = (await agg(db_session, group_by=["printer"])).data["groups"]
    assert group["metrics"]["filament_grams"] == 10
    assert group["metrics"]["filament_grams_unknown_prints"] == 1
    assert group["metrics"]["filament_cost_unknown_prints"] == 1
    assert group["metrics"]["prints"] == 2


async def test_file_groups_by_identity_not_name(db_session, printer_factory):
    printer = await printer_factory()
    library = LibraryFile(filename="v2.3mf", file_path="/x/v2.3mf", file_type="3mf", file_size=1)
    db_session.add(library)
    await db_session.flush()
    await add_print(db_session, printer, filename="same.3mf", content_hash="h1")
    await add_print(db_session, printer, filename="same.3mf", content_hash="h2")
    await add_print(db_session, printer, filename="old name.3mf", library_file_id=library.id)
    await add_print(db_session, printer, filename="new name.3mf", library_file_id=library.id)
    await db_session.commit()
    groups = by(await agg(db_session, group_by=["file"]), "file")
    assert set(groups) == {("hash:h1",), ("hash:h2",), (f"lib:{library.id}",)}
    assert groups[(f"lib:{library.id}",)]["metrics"]["prints"] == 2
    assert groups[(f"lib:{library.id}",)]["labels"]["file"] == "new name.3mf"


async def test_empty_selection(db_session):
    result = await agg(db_session, group_by=["printer", "month"])
    assert result.data["groups"] == []
    assert result.data["totals"]["prints"] == 0
    assert result.data["totals"]["filament_grams"] == 0
    assert result.next_cursor is None


async def test_deleted_order_and_product_group_as_null(db_session, printer_factory):
    printer = await printer_factory()
    customer = Customer(name="Acme", kind="company")
    product = Product(name="Widget")
    db_session.add_all([customer, product])
    await db_session.flush()
    order = Project(name="Gone", customer_id=customer.id)
    db_session.add(order)
    await db_session.flush()
    line = ProjectLine(project_id=order.id, product_id=product.id, quantity=1)
    db_session.add(line)
    await db_session.flush()
    await add_print(db_session, printer, project_id=order.id, project_line_id=line.id, filament_used_grams=4)
    await add_print(db_session, printer, filament_used_grams=6)
    await db_session.commit()
    await db_session.delete(line)
    await db_session.delete(order)
    await db_session.commit()
    result = await agg(db_session, group_by=["order", "product", "customer"])
    [group] = result.data["groups"]
    assert group["key"] == {"order": None, "product": None, "customer": None}
    assert group["metrics"]["prints"] == 2
    assert group["metrics"]["filament_grams"] == 10


async def test_product_from_the_line_then_from_the_plates(db_session, printer_factory):
    printer = await printer_factory()
    library = LibraryFile(filename="kit.3mf", file_path="/x/kit.3mf", file_type="3mf", file_size=1)
    one, two, three = Product(name="One"), Product(name="Two"), Product(name="Three")
    db_session.add_all([library, one, two, three])
    await db_session.flush()
    db_session.add_all(
        [
            ProductPlate(product_id=one.id, library_file_id=library.id, plate_index=1),
            ProductPlate(product_id=two.id, library_file_id=library.id, plate_index=1),
        ]
    )
    order = Project(name="Kit order")
    db_session.add(order)
    await db_session.flush()
    line = ProjectLine(project_id=order.id, product_id=three.id, quantity=1)
    db_session.add(line)
    await db_session.flush()
    await add_print(
        db_session, printer, project_id=order.id, project_line_id=line.id, library_file_id=library.id, plate_index=1
    )
    await add_print(db_session, printer, library_file_id=library.id, plate_index=1, filament_used_grams=30)
    await db_session.commit()
    result = await agg(db_session, group_by=["product"])
    groups = by(result, "product")
    assert groups[(three.id,)]["metrics"]["prints"] == 1
    assert groups[(three.id,)]["labels"]["product"] == "Three"
    assert groups[(one.id,)]["metrics"]["filament_grams"] == 15
    assert groups[(two.id,)]["metrics"]["filament_grams"] == 15
    assert groups[(one.id,)]["metrics"]["prints"] == 1
    assert result.data["split_dimensions"] == ["product"]


async def test_scoped_key_customer_dimension(db_session, printer_factory):
    a = await printer_factory()
    b = await printer_factory()
    customer = Customer(name="Acme", kind="company")
    db_session.add(customer)
    await db_session.flush()
    order = Project(name="Shared", customer_id=customer.id)
    db_session.add(order)
    await db_session.flush()
    await add_print(db_session, a, project_id=order.id, filament_used_grams=1)
    await add_print(db_session, b, project_id=order.id, filament_used_grams=2)
    await db_session.commit()
    scoped = await agg(db_session, grant(printer_ids=frozenset({a.id})), group_by=["customer"])
    [group] = scoped.data["groups"]
    assert group["key"] == {"customer": customer.id}
    assert group["metrics"]["prints"] == 1
    assert group["labels"]["customer"]["code"] == f"CU-{customer.id:04d}"
    assert scoped.data["totals"]["filament_grams"] == 1


async def test_customer_dimension_hides_a_person(db_session, printer_factory):
    printer = await printer_factory()
    person = Customer(name="Olena", kind="private")
    db_session.add(person)
    await db_session.flush()
    order = Project(name="Gift", customer_id=person.id)
    db_session.add(order)
    await db_session.flush()
    await add_print(db_session, printer, project_id=order.id)
    await db_session.commit()
    result = await agg(db_session, group_by=["customer"])
    assert result.data["groups"][0]["labels"]["customer"]["name"] is None
    assert "personal_data_hidden" in result.warnings


async def test_user_dimension_needs_filter_by_user(db_session, printer_factory):
    printer = await printer_factory()
    await add_print(db_session, printer)
    await db_session.commit()
    with pytest.raises(DiagnosticError, match="forbidden"):
        await agg(db_session, grant(is_admin=False, permissions=PRINTS), group_by=["user"])
    allowed = grant(is_admin=False, permissions=PRINTS | {"stats:filter_by_user"})
    [group] = (await agg(db_session, allowed, group_by=["user"])).data["groups"]
    assert group["key"] == {"user": None}


async def test_too_many_rows_refused(db_session, printer_factory, monkeypatch):
    for _ in range(3):
        await add_print(db_session, await printer_factory())
    await db_session.commit()
    monkeypatch.setattr(prints_aggregate, "SQL_ROWS_MAX", 2)
    with pytest.raises(DiagnosticError, match="range_too_large"):
        await agg(db_session, group_by=["printer"])


async def test_groups_page_by_cursor_with_totals_on_every_page(db_session, printer_factory):
    printers = [await printer_factory() for _ in range(3)]
    for printer in printers:
        await add_print(db_session, printer, filament_used_grams=1)
    await db_session.commit()
    seen, cursor = [], None
    while True:
        result = await agg(db_session, group_by=["printer"], limit=2, cursor=cursor)
        assert result.data["totals"]["prints"] == 3
        seen += [group["key"]["printer"] for group in result.data["groups"]]
        cursor = result.next_cursor
        if cursor is None:
            break
    assert seen == sorted(printer.id for printer in printers)
    with pytest.raises(DiagnosticError, match="invalid_cursor"):
        first = await agg(db_session, group_by=["printer"], limit=2)
        await agg(db_session, group_by=["status"], limit=2, cursor=first.next_cursor)


def test_group_by_is_validated():
    with pytest.raises(ValueError):
        PrintAggregateInput(group_by=["month", "day"])
    with pytest.raises(ValueError):
        PrintAggregateInput(group_by=["printer", "printer"])
    with pytest.raises(ValueError):
        PrintAggregateInput(group_by=["printer", "month", "status", "user"])
    with pytest.raises(ValueError):
        PrintAggregateInput(group_by=[])


async def test_split_groups_count_against_the_cap(db_session, printer_factory, monkeypatch):
    """One SQL row of a three-material print is three groups: the cap counts what is held."""
    await add_print(db_session, await printer_factory(), filament_type="PLA,PETG,ABS")
    await db_session.commit()
    monkeypatch.setattr(prints_aggregate, "SQL_ROWS_MAX", 2)
    with pytest.raises(DiagnosticError, match="range_too_large"):
        await agg(db_session, group_by=["material"])


async def test_product_names_need_the_catalog_screen(db_session, printer_factory):
    printer = await printer_factory()
    product = Product(name="Secret widget")
    db_session.add(product)
    await db_session.flush()
    order = Project(name="Order")
    db_session.add(order)
    await db_session.flush()
    line = ProjectLine(project_id=order.id, product_id=product.id, quantity=1)
    db_session.add(line)
    await db_session.flush()
    await add_print(db_session, printer, project_id=order.id, project_line_id=line.id)
    await db_session.commit()
    result = await agg(db_session, grant(is_admin=False, permissions=PRINTS), group_by=["product"])
    [group] = result.data["groups"]
    assert group["key"] == {"product": product.id}
    assert group["labels"]["product"] is None
    assert "product_names_hidden" in result.warnings
    allowed = await agg(db_session, grant(is_admin=False, permissions=PRINTS | {"products:read"}), group_by=["product"])
    assert allowed.data["groups"][0]["labels"]["product"] == "Secret widget"
    assert "product_names_hidden" not in allowed.warnings
