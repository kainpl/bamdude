"""A page's warnings name what that page withheld — not what rows the byte budget cut off it held.

Each reader is made to fit one row (``common.fit``), with the withheld row just past the page: the
page carries no hidden value, so it must not say ``personal_data_hidden``.
"""

from datetime import datetime

import pytest

from backend.app.models.customer import Customer
from backend.app.models.finished_stock import StockItemMovement
from backend.app.models.project import Project
from backend.app.models.settings import Settings
from backend.app.models.stock_issue import StockIssue
from backend.app.services.farm_diagnostics.access import DiagnosticError
from backend.app.services.mcp_reads import common
from backend.app.services.mcp_reads.orders import OrdersAggregateInput, aggregate_orders
from backend.app.services.mcp_reads.prints import PrintFilters, list_prints
from backend.app.services.mcp_reads.prints_aggregate import PrintAggregateInput, aggregate_prints
from backend.app.services.mcp_reads.stock import (
    DispatchNotesInput,
    MovementsInput,
    list_dispatch_notes,
    list_stock_movements,
)
from backend.tests.integration.test_mcp_reports_filament import usage
from backend.tests.integration.test_mcp_reports_prints import add_print, grant
from backend.tests.integration.test_mcp_reports_stock import shelf

pytestmark = pytest.mark.integration


@pytest.fixture
def one_row_pages(monkeypatch):
    monkeypatch.setattr(common, "fit", lambda rows, budget=0: min(len(rows), 1))


async def customers(db):
    """A private customer, then a company: the company's id is the higher one."""
    person = Customer(name="Ivan Petrenko", kind="private")
    db.add(person)
    await db.flush()
    company = Customer(name="Acme Ltd", kind="company")
    db.add(company)
    await db.flush()
    return person, company


async def order_of(db, customer, **fields):
    order = Project(name=f"Order of {customer.name}", customer_id=customer.id, **fields)
    db.add(order)
    await db.flush()
    return order


async def test_list_prints_names_only_its_page(db_session, printer_factory, one_row_pages):
    printer = await printer_factory()
    person, company = await customers(db_session)
    await add_print(db_session, printer, project_id=(await order_of(db_session, person)).id)
    await add_print(db_session, printer, project_id=(await order_of(db_session, company)).id)
    await db_session.commit()
    result = await list_prints(db_session, grant(), PrintFilters(), "test")
    [row] = result.data["prints"]
    assert row["customer"]["id"] == company.id
    assert result.next_cursor
    assert "personal_data_hidden" not in result.warnings
    rest = await list_prints(db_session, grant(), PrintFilters(cursor=result.next_cursor), "test")
    assert rest.data["prints"][0]["customer"]["id"] == person.id
    assert "personal_data_hidden" in rest.warnings


async def test_aggregate_prints_names_only_its_page(db_session, printer_factory, one_row_pages):
    printer = await printer_factory()
    # Groups go by key: the company's lower id comes first, the person's group is cut off it.
    company = Customer(name="Acme Ltd", kind="company")
    db_session.add(company)
    await db_session.flush()
    person = Customer(name="Ivan Petrenko", kind="private")
    db_session.add(person)
    await db_session.flush()
    await add_print(db_session, printer, project_id=(await order_of(db_session, person)).id)
    await add_print(db_session, printer, project_id=(await order_of(db_session, company)).id)
    await db_session.commit()
    args = {"group_by": ["customer"], "timezone": "UTC"}
    first = await aggregate_prints(db_session, grant(), PrintAggregateInput(**args), "test")
    second = await aggregate_prints(db_session, grant(), PrintAggregateInput(**args, cursor=first.next_cursor), "test")
    assert first.data["groups"][0]["key"]["customer"] == company.id
    assert "personal_data_hidden" not in first.warnings
    assert second.data["groups"][0]["key"]["customer"] == person.id
    assert "personal_data_hidden" in second.warnings


async def test_aggregate_orders_names_only_the_orders_it_kept(db_session, one_row_pages):
    person, company = await customers(db_session)
    await order_of(db_session, person, price=5.0, created_at=datetime(2026, 9, 1))
    await order_of(db_session, company, price=7.0, created_at=datetime(2026, 9, 2))
    await db_session.commit()
    args = {"group_by": ["customer"], "timezone": "UTC"}
    first = await aggregate_orders(db_session, grant(), OrdersAggregateInput(**args), "test")
    assert [group["key"]["customer"] for group in first.data["groups"]] == [company.id]
    assert first.next_cursor
    assert "personal_data_hidden" not in first.warnings
    second = await aggregate_orders(db_session, grant(), OrdersAggregateInput(**args, cursor=first.next_cursor), "test")
    assert [group["key"]["customer"] for group in second.data["groups"]] == [person.id]
    assert "personal_data_hidden" in second.warnings


async def test_dispatch_notes_name_only_their_page(db_session, one_row_pages):
    db_session.add(StockIssue(customer_name="", recipient_name="John Doe", waybill="WB-1", units=1))
    db_session.add(StockIssue(customer_name="", units=2))
    await db_session.commit()
    result = await list_dispatch_notes(db_session, grant(), DispatchNotesInput(), "test")
    [row] = result.data["dispatch_notes"]
    assert row["units"] == 2
    assert "personal_data_hidden" not in result.warnings


async def test_movements_name_only_their_page(db_session, one_row_pages):
    _product, _part, item, _full = await shelf(db_session)
    person, company = await customers(db_session)
    db_session.add(StockItemMovement(item_id=item.id, kind="issue", delta_on_hand=-1, customer_id=person.id))
    db_session.add(StockItemMovement(item_id=item.id, kind="issue", delta_on_hand=-1, customer_id=company.id))
    await db_session.commit()
    result = await list_stock_movements(db_session, grant(), MovementsInput(kind="finished"), "test")
    [row] = result.data["movements"]
    assert row["customer"]["id"] == company.id
    assert "personal_data_hidden" not in result.warnings


async def test_spool_usage_cursor_belongs_to_its_journal(db_session, printer_factory):
    """A cursor's offset counts groups of one journal: under another it would skip the wrong groups."""
    printer = await printer_factory()
    from backend.app.models.spool import Spool
    from backend.app.models.spool_usage_history import SpoolUsageHistory

    pla, abs_ = Spool(material="PLA"), Spool(material="ABS")
    db_session.add_all([pla, abs_])
    await db_session.flush()
    for spool in (pla, abs_):
        db_session.add(
            SpoolUsageHistory(
                spool_id=spool.id, printer_id=printer.id, weight_used=10, created_at=datetime(2026, 11, 1)
            )
        )
    await db_session.commit()
    first = await usage(db_session, group_by=["material"], limit=1)
    assert first.next_cursor
    db_session.add_all(
        [Settings(key="spoolman_enabled", value="true"), Settings(key="spoolman_url", value="http://spoolman.test")]
    )
    await db_session.commit()
    with pytest.raises(DiagnosticError, match="invalid_cursor"):
        await usage(db_session, group_by=["material"], limit=1, cursor=first.next_cursor)
