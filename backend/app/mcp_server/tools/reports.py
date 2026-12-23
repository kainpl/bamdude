"""Report reads: typed building blocks the assistant composes into any report.

Each tool asks the rights of the screen that shows the same data — the key owner's rights
(``DiagnosticAccess.permissions``), not the key's REST scopes. A printer-scoped key keeps its own
prints but never reads figures summed across printers (orders, customers).
"""

from backend.app.mcp_server.tools import Tool
from backend.app.services.farm_diagnostics.access import DiagnosticError
from backend.app.services.farm_diagnostics.contracts import RangeInput
from backend.app.services.mcp_reads import (
    catalog,
    customers,
    economics,
    filament,
    maintenance,
    orders,
    prints,
    prints_aggregate,
    stock,
)

PRINTS = ("printers:read", "archives:read_all", "stats:read")
ORDERS = ("orders:read", "archives:read_all")

TOOLS = (
    Tool(
        "bamdude_list_prints",
        "List archived prints newest first: printer, times, measured or estimated duration, status, file identity, "
        "order, product, customer, filament, energy with its provenance, wear and total cost. Unknown is null, never 0.",
        prints.PrintFilters,
    ),
    Tool(
        "bamdude_get_print",
        "Read one archived print: the list row plus the spools it booked and its parts with defects.",
        prints.PrintIdInput,
    ),
    Tool(
        "bamdude_aggregate_prints",
        "Group archived prints by up to three dimensions (printer, day/week/month/year, material, color, file, "
        "plate, product, order, customer, status, user) with counts, time, filament, energy, wear and total cost. "
        "Totals of the whole selection repeat on every page; split_dimensions name where sums were divided.",
        prints_aggregate.PrintAggregateInput,
    ),
    Tool(
        "bamdude_list_spools",
        "List built-in inventory spools: material, brand, colour, label weight, remaining grams, price per kg, "
        "where a spool sits. Under Spoolman the list is not read here (coverage says spoolman_mode).",
        filament.SpoolsInput,
    ),
    Tool(
        "bamdude_aggregate_spool_usage",
        "Group the spool usage journal (built-in or the local Spoolman journal, by inventory mode) by spool, "
        "material, brand, colour, printer and period: grams and cost per spool, not per print.",
        filament.SpoolUsageInput,
    ),
    Tool(
        "bamdude_list_products",
        "List catalog products found by name, SKU or code (PR-…): category, origin, SKU, part, plate and SKU counts.",
        catalog.ProductsInput,
    ),
    Tool(
        "bamdude_get_product",
        "Read one product: parts (kind, quantity per unit, price of purchased ones), printable plates with the parts "
        "each yields, variant groups and SKUs.",
        catalog.ProductIdInput,
    ),
    Tool(
        "bamdude_list_orders",
        "List orders newest first with the order card's own figures: printed and ordered units, filament, energy and "
        "wear cost, total cost, margin, procurement. basis=completed bounds the period by the journal's completion.",
        orders.OrdersInput,
    ),
    Tool(
        "bamdude_get_order",
        "Read one order: the card's figures, lines with their parts, purchased parts, the stage journal; "
        "the contact only with the personal-data opt-in.",
        orders.OrderIdInput,
    ),
    Tool(
        "bamdude_aggregate_orders",
        "Group orders by month, customer, status or stage: orders, price and margin of priced orders not cancelled, "
        "total cost, procurement. Pages read whole batches of orders; totals are the page's and pages add up.",
        orders.OrdersAggregateInput,
    ),
    Tool(
        "bamdude_list_stock",
        "List stock levels as the stock page shows them: finished positions (code, product, configuration, SKU, on "
        "hand, reserved, available, minimum, below_min) and free printed parts on the shelf.",
        stock.StockInput,
    ),
    Tool(
        "bamdude_list_stock_movements",
        "List one stock ledger newest first: finished positions (kind, on-hand and reserved deltas) or parts "
        "(delta, reason), with the order, dispatch note or write-off each movement served.",
        stock.MovementsInput,
    ),
    Tool(
        "bamdude_list_dispatch_notes",
        "List dispatch notes (DN-…) newest first: customer, order, units and lines; the recipient, phone, delivery "
        "details and waybill only with the personal-data opt-in.",
        stock.DispatchNotesInput,
    ),
    Tool(
        "bamdude_list_write_offs",
        "List write-off acts (WO-…) newest first: reason, order, units and lines.",
        stock.WriteOffsInput,
    ),
    Tool(
        "bamdude_list_customers",
        "List customers found by name or code (CU-…): kind and the customers page's order counts and price sum. "
        "A private person's name, and search by it, only with the personal-data opt-in.",
        customers.CustomersInput,
    ),
    Tool(
        "bamdude_get_customer",
        "Read one customer: the customer page's figures (orders, price, cost, units) and its orders; contacts and "
        "notes only with the personal-data opt-in.",
        customers.CustomerIdInput,
    ),
    Tool(
        "bamdude_get_printer_economics",
        "Read current depreciation and plug counts by printer, plus cost coverage for attempts completed "
        "in [from, to), up to 31 days. Current tariff only with settings:read. No hardware polling.",
        RangeInput,
    ),
    Tool(
        "bamdude_list_maintenance",
        "List maintenance history newest written first: printer, type (code and name), when, at how many printing "
        "hours, who, and the note.",
        maintenance.MaintenanceInput,
    ),
)

REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "bamdude_list_prints": PRINTS,
    "bamdude_get_print": PRINTS,
    "bamdude_aggregate_prints": PRINTS,
    "bamdude_list_spools": ("inventory:read",),
    "bamdude_aggregate_spool_usage": ("inventory:read", "printers:read"),
    "bamdude_list_products": ("products:read",),
    "bamdude_get_product": ("products:read",),
    "bamdude_list_orders": ORDERS,
    "bamdude_get_order": ORDERS,
    "bamdude_aggregate_orders": ORDERS,
    "bamdude_list_stock": ("stock:read",),
    "bamdude_list_stock_movements": ("stock:read",),
    "bamdude_list_customers": ("customers:read",),
    "bamdude_get_customer": ("customers:read",),
    "bamdude_get_printer_economics": (*PRINTS, "smart_plugs:read"),
    "bamdude_list_maintenance": ("maintenance:read", "printers:read"),
}
# Lists that open to any one of these, as their routes do; the reader then asks the context
# (an order's or a customer's documents) of a caller without the stock right.
ANY_OF: dict[str, tuple[str, ...]] = {
    "bamdude_list_dispatch_notes": ("stock:read", "orders:read", "customers:read"),
    "bamdude_list_write_offs": ("stock:read", "orders:read"),
}
MODULE_OF: dict[str, str] = {
    "bamdude_list_prints": "prints",
    "bamdude_get_print": "prints",
    "bamdude_aggregate_prints": "prints",
    "bamdude_list_spools": "filament",
    "bamdude_aggregate_spool_usage": "filament",
    "bamdude_list_products": "catalog",
    "bamdude_get_product": "catalog",
    "bamdude_list_orders": "orders",
    "bamdude_get_order": "orders",
    "bamdude_aggregate_orders": "orders",
    "bamdude_list_stock": "stock",
    "bamdude_list_stock_movements": "stock",
    "bamdude_list_dispatch_notes": "stock",
    "bamdude_list_write_offs": "stock",
    "bamdude_list_customers": "customers",
    "bamdude_get_customer": "customers",
    "bamdude_get_printer_economics": "prints",
    "bamdude_list_maintenance": "maintenance",
}
SCOPED_KEYS_DENIED = frozenset(
    {
        "bamdude_list_orders",
        "bamdude_get_order",
        "bamdude_aggregate_orders",
        "bamdude_list_customers",
        "bamdude_get_customer",
    }
)
READERS = {
    "bamdude_list_prints": prints.list_prints,
    "bamdude_get_print": prints.get_print,
    "bamdude_aggregate_prints": prints_aggregate.aggregate_prints,
    "bamdude_list_spools": filament.list_spools,
    "bamdude_aggregate_spool_usage": filament.aggregate_spool_usage,
    "bamdude_list_products": catalog.list_products,
    "bamdude_get_product": catalog.get_product,
    "bamdude_list_orders": orders.list_orders,
    "bamdude_get_order": orders.get_order,
    "bamdude_aggregate_orders": orders.aggregate_orders,
    "bamdude_list_stock": stock.list_stock,
    "bamdude_list_stock_movements": stock.list_stock_movements,
    "bamdude_list_dispatch_notes": stock.list_dispatch_notes,
    "bamdude_list_write_offs": stock.list_write_offs,
    "bamdude_list_customers": customers.list_customers,
    "bamdude_get_customer": customers.get_customer,
    "bamdude_get_printer_economics": economics.printer_economics,
    "bamdude_list_maintenance": maintenance.list_maintenance,
}


def available(access, name) -> bool:
    if name in SCOPED_KEYS_DENIED and access.printer_ids is not None:
        return False
    if name in ANY_OF:
        return any(access.permits(permission) for permission in ANY_OF[name])
    required = REQUIREMENTS.get(name)
    return bool(required and access.permits(*required))


def visible(access):
    return tuple(tool for tool in TOOLS if available(access, tool.name))


def modules() -> list[str]:
    """The report modules that have at least one implemented tool, in catalog order."""
    return list(dict.fromkeys(MODULE_OF[tool.name] for tool in TOOLS))


async def read(name, access, args, request_id, *, owner=None):
    from backend.app.core import database

    if not available(access, name) or name not in READERS:
        raise DiagnosticError("forbidden")
    async with database.async_session() as db:
        return await READERS[name](db, access, args, request_id)
