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
        "List archived prints: time, status, file, order, filament, energy, wear and cost.",
        prints.PrintFilters,
    ),
    Tool(
        "bamdude_get_print",
        "One archived print with its spools and parts.",
        prints.PrintIdInput,
    ),
    Tool(
        "bamdude_aggregate_prints",
        "Sum archived prints by printer, period, material, file, order and more.",
        prints_aggregate.PrintAggregateInput,
    ),
    Tool(
        "bamdude_list_spools",
        "List inventory spools: material, remaining grams, price, location.",
        filament.SpoolsInput,
    ),
    Tool(
        "bamdude_aggregate_spool_usage",
        "Sum filament use and cost by spool, material, brand, colour, printer or period.",
        filament.SpoolUsageInput,
    ),
    Tool(
        "bamdude_list_products",
        "List or find catalog products (PR-…).",
        catalog.ProductsInput,
    ),
    Tool(
        "bamdude_get_product",
        "One product: parts, plates, variants and SKUs.",
        catalog.ProductIdInput,
    ),
    Tool(
        "bamdude_list_orders",
        "List orders with their cost, margin and progress.",
        orders.OrdersInput,
    ),
    Tool(
        "bamdude_get_order",
        "One order: figures, lines, purchases and journal.",
        orders.OrderIdInput,
    ),
    Tool(
        "bamdude_aggregate_orders",
        "Sum orders by month, customer, status or stage: price, cost, margin.",
        orders.OrdersAggregateInput,
    ),
    Tool(
        "bamdude_list_stock",
        "List stock levels: finished goods and free printed parts.",
        stock.StockInput,
    ),
    Tool(
        "bamdude_list_stock_movements",
        "List stock movements of finished goods or of parts.",
        stock.MovementsInput,
    ),
    Tool(
        "bamdude_list_dispatch_notes",
        "List dispatch notes (DN-…) with their lines.",
        stock.DispatchNotesInput,
    ),
    Tool(
        "bamdude_list_write_offs",
        "List write-off acts (WO-…) with their lines.",
        stock.WriteOffsInput,
    ),
    Tool(
        "bamdude_list_customers",
        "List or find customers (CU-…) with their order figures.",
        customers.CustomersInput,
    ),
    Tool(
        "bamdude_get_customer",
        "One customer: figures, orders and contacts.",
        customers.CustomerIdInput,
    ),
    Tool(
        "bamdude_get_printer_economics",
        "Printer depreciation, plugs and how many prints have a recorded cost.",
        RangeInput,
    ),
    Tool(
        "bamdude_list_maintenance",
        "List maintenance done on printers.",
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
