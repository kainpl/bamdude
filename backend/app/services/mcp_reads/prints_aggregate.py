"""Print groups: the Statistics' arithmetic, grouped by up to three dimensions the assistant picks.

SQL groups by the raw columns behind the chosen dimensions (a 15-minute bucket for time, the
comma-joined material and colour strings, the line, file and plate behind a product); Python folds
them into local periods and splits the multi-valued ones the way ``statistics.aggregate.split_multi``
does — sums divided evenly among the parts, counts credited whole to each. A group of a deleted
order, product, customer or file is the dimension's ``null`` group: the key comes from the joined
row, not the stored id.
"""

from datetime import UTC, datetime
from itertools import product as combinations
from typing import Literal

from pydantic import Field, model_validator
from sqlalchemy import case, func, select

from backend.app.models.archive import PrintArchive
from backend.app.models.customer import Customer
from backend.app.models.library import LibraryFile
from backend.app.models.printer import Printer
from backend.app.models.product import Product, ProductPlate
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine
from backend.app.models.user import User
from backend.app.services import archive_listing, order_metrics
from backend.app.services.entity_codes import code_for
from backend.app.services.farm_diagnostics import paging
from backend.app.services.farm_diagnostics.access import DiagnosticError
from backend.app.services.mcp_reads import common
from backend.app.services.mcp_reads.prints import PrintSelection, cursor_filters, request_filters, split
from backend.app.services.statistics import aggregate

Dimension = Literal[
    "printer", "day", "week", "month", "year", "material", "color", "file", "plate", "product", "order", "customer",
    "status", "user",
]  # fmt: skip
TIME = common.TIME
SQL_ROWS_MAX = common.SQL_ROWS_MAX
TOOL = "reports.prints_aggregate"


class PrintAggregateInput(common.GroupsPage, PrintSelection):
    group_by: list[Dimension] = Field(min_length=1, max_length=3)

    @model_validator(mode="after")
    def dimensions(self):
        if len(set(self.group_by)) != len(self.group_by) or sum(dim in TIME for dim in self.group_by) > 1:
            raise ValueError("invalid_group_by")
        return self


def _count_if(condition):
    return func.sum(case((condition, 1), else_=0))


# One metric set for a group and for the totals. A sum adds known values only; beside it, the
# count of prints that had none — unknown is not zero (spec mcp-reports, rule 3).
METRICS = (
    ("prints", func.count()),
    ("completed", func.sum(aggregate.IS_DONE)),
    ("failed", func.sum(aggregate.IS_FAILED)),
    ("quantity", func.sum(func.coalesce(PrintArchive.quantity, 0))),
    ("seconds", func.sum(aggregate.SECONDS)),
    ("seconds_estimated_prints", _count_if(func.nullif(PrintArchive.actual_time_seconds, 0).is_(None))),
    ("filament_grams", func.sum(PrintArchive.filament_used_grams)),
    ("filament_grams_unknown_prints", _count_if(PrintArchive.filament_used_grams.is_(None))),
    ("filament_cost", func.sum(PrintArchive.cost)),
    ("filament_cost_unknown_prints", _count_if(PrintArchive.cost.is_(None))),
    ("energy_kwh", func.sum(PrintArchive.energy_kwh)),
    ("energy_kwh_unknown_prints", _count_if(PrintArchive.energy_kwh.is_(None))),
    ("energy_cost", func.sum(PrintArchive.energy_cost)),
    ("energy_cost_unknown_prints", _count_if(PrintArchive.energy_cost.is_(None))),
    ("energy_estimated_prints", _count_if(aggregate.ENERGY_KIND == "estimated")),
    ("energy_unavailable_prints", _count_if(aggregate.ENERGY_KIND == "unavailable")),
    ("wear_cost", func.sum(PrintArchive.wear_cost)),
    ("wear_unknown_prints", _count_if(PrintArchive.wear_cost.is_(None))),
    ("defective", func.sum(func.coalesce(PrintArchive.defective_count, 0))),
)
NAMES = tuple(name for name, _ in METRICS)
COUNTS = frozenset(name for name in NAMES if name in {"prints", "completed", "failed"} or name.endswith("_prints"))


def _raw_columns(dim: str) -> list:
    """The SQL columns a dimension groups by before Python folds them."""
    if dim in TIME:
        return [aggregate.bucket_expr(PrintArchive.created_at)]
    return {
        "printer": [Printer.id],
        "material": [PrintArchive.filament_type],
        "color": [PrintArchive.filament_color],
        "file": [LibraryFile.id, func.coalesce(PrintArchive.source_content_hash, PrintArchive.content_hash)],
        "plate": [PrintArchive.plate_index],
        "product": [Product.id, LibraryFile.id, PrintArchive.plate_index],
        "order": [Project.id],
        "customer": [Customer.id],
        "status": [PrintArchive.status],
        "user": [User.id],
    }[dim]


def _selection(access, args: PrintSelection, *columns):
    return (
        select(*columns)
        .select_from(PrintArchive)
        .outerjoin(Printer, Printer.id == PrintArchive.printer_id)
        .outerjoin(Project, Project.id == PrintArchive.project_id)
        .outerjoin(Customer, Customer.id == Project.customer_id)
        .outerjoin(ProjectLine, ProjectLine.id == PrintArchive.project_line_id)
        .outerjoin(Product, Product.id == ProjectLine.product_id)
        .outerjoin(LibraryFile, LibraryFile.id == PrintArchive.library_file_id)
        .outerjoin(User, User.id == PrintArchive.created_by_id)
        .where(
            *aggregate.base_filters(UTC, None, None, None, printer_scope=access.printer_ids),
            *request_filters(args),
        )
    )


def _values(dim: str, raw: list, tz, plates) -> list:
    """A row's value(s) of one dimension; more than one means its sums are divided among them."""
    if dim in TIME:
        return [common.period_key(raw[0], tz, dim)]
    if dim == "material":
        return split(raw[0]) or ["Unknown"]
    if dim == "color":
        return split(raw[0]) or [None]
    if dim == "file":
        library_id, digest = raw
        return [f"lib:{library_id}" if library_id is not None else f"hash:{digest}" if digest else None]
    if dim == "product":
        line_product, library_id, plate_index = raw
        if line_product is not None:
            return [line_product]
        return order_metrics.products_for_print(*plates, library_file_id=library_id, plate_index=plate_index) or [None]
    return [raw[0]]


def _metrics(values: dict) -> dict:
    out = {name: values.get(name) or 0 for name in NAMES}
    out["total_cost"] = out["filament_cost"] + out["energy_cost"] + out["wear_cost"]
    return {name: round(value, 6) if isinstance(value, float) else value for name, value in out.items()}


async def _labels(db, access, dims, page) -> list[set[str]]:
    """Names for the page's groups; returns, per group, what its labels withheld."""
    reasons: list[set[str]] = [set() for _ in page]

    def ids(dim):
        return {group["key"][dim] for group in page if group["key"][dim] is not None}

    names: dict[str, dict] = {}
    if "printer" in dims and (wanted := ids("printer")):
        names["printer"] = dict(
            (await db.execute(select(Printer.id, Printer.name).where(Printer.id.in_(wanted)))).all()
        )
    # A product's name is the Catalog screen's: a reader without it sees the id only.
    if "product" in dims and ids("product") and not access.permits("products:read"):
        for group, withheld in zip(page, reasons, strict=True):
            if group["key"]["product"] is not None:
                withheld.add("product_names_hidden")
        names["product"] = {}
    elif "product" in dims and (wanted := ids("product")):
        names["product"] = dict(
            (await db.execute(select(Product.id, Product.name).where(Product.id.in_(wanted)))).all()
        )
    if "user" in dims and (wanted := ids("user")):
        names["user"] = dict((await db.execute(select(User.id, User.username).where(User.id.in_(wanted)))).all())
    if "order" in dims and (wanted := ids("order")):
        rows = (await db.execute(select(Project.id, Project.name).where(Project.id.in_(wanted)))).all()
        names["order"] = {order_id: f"{code_for('order', order_id)} {name}" for order_id, name in rows}
    if "customer" in dims and (wanted := ids("customer")):
        customers = (await db.scalars(select(Customer).where(Customer.id.in_(wanted)))).all()
        names["customer"] = {customer.id: common.customer_ref(customer, access) for customer in customers}
        why = {c.id: reason for c in customers if (reason := common.customer_name_withheld(c, access))}
        for group, withheld in zip(page, reasons, strict=True):
            if (reason := why.get(group["key"]["customer"])) is not None:
                withheld.add(reason)
    if "file" in dims:
        latest = {group["latest"] for group in page if group["key"]["file"] is not None}
        rows = (
            await db.execute(
                select(PrintArchive.id, PrintArchive.print_name, PrintArchive.filename).where(
                    PrintArchive.id.in_(latest), archive_listing.listed_archive_clause()
                )
            )
        ).all()
        by_archive = {archive_id: print_name or filename for archive_id, print_name, filename in rows}
        for group in page:
            group["labels"]["file"] = by_archive.get(group["latest"]) if group["key"]["file"] else None
    for group in page:
        for dim, table in names.items():
            group["labels"][dim] = table.get(group["key"][dim])
    return reasons


async def aggregate_prints(db, access, args: PrintAggregateInput, request_id):
    started = datetime.now(UTC)
    dims = list(args.group_by)
    if "user" in dims and not access.permits("stats:filter_by_user"):
        raise DiagnosticError("forbidden")
    tz = common.zone(args)
    filters = {**cursor_filters(args), "group_by": dims}
    offset = common.page_offset(args.cursor, access, TOOL, filters)

    spans, raw_columns = [], []
    for dim in dims:
        columns = _raw_columns(dim)
        spans.append((len(raw_columns), len(raw_columns) + len(columns)))
        raw_columns += columns
    grouped = (
        await db.execute(
            _selection(access, args, *raw_columns, *(column for _, column in METRICS), func.max(PrintArchive.id))
            .group_by(*raw_columns)
            .limit(SQL_ROWS_MAX + 1)
        )
    ).all()
    if len(grouped) > SQL_ROWS_MAX:
        raise DiagnosticError("range_too_large")

    plates = None
    if "product" in dims:
        plates = order_metrics.index_plates((await db.scalars(select(ProductPlate))).all())
    folded: dict[tuple, dict] = {}
    split_dims: set[str] = set()
    width = len(raw_columns)
    for row in grouped:
        alternatives = [
            _values(dim, list(row[start:end]), tz, plates) for dim, (start, end) in zip(dims, spans, strict=True)
        ]
        split_dims |= {dim for dim, values in zip(dims, alternatives, strict=True) if len(values) > 1}
        share = 1
        for values in alternatives:
            share *= len(values)
        measured = dict(zip(NAMES, row[width : width + len(NAMES)], strict=True))
        latest = row[-1]
        for key in combinations(*alternatives):
            target = folded.setdefault(key, {"latest": latest})
            target["latest"] = max(target["latest"], latest)
            for name, value in measured.items():
                if value is None:
                    continue
                target[name] = target.get(name, 0) + (value if name in COUNTS else value / share)
        # Splitting can hold more groups than SQL returned rows: the cap counts what is held.
        if len(folded) > SQL_ROWS_MAX:
            raise DiagnosticError("range_too_large")

    ordered = sorted(folded, key=common.sort_key)
    window = [
        {
            "key": dict(zip(dims, key, strict=True)),
            "labels": {},
            "metrics": _metrics(folded[key]),
            "latest": folded[key]["latest"],
        }
        for key in ordered[offset : offset + args.limit]
    ]
    reasons = await _labels(db, access, dims, window)
    for group in window:
        group.pop("latest")
    page, withheld = common.page(window, reasons)
    count = len(page)
    cursor = (
        paging.encode_position(access, TOOL, filters, {"offset": offset + count})
        if offset + count < len(ordered)
        else None
    )
    totals = (await db.execute(_selection(access, args, *(column for _, column in METRICS)))).one()
    return common.result(
        request_id,
        started,
        {
            "timezone": common.zone_name(tz),
            "group_by": dims,
            "groups": page,
            "groups_total": len(ordered),
            "totals": _metrics(dict(zip(NAMES, totals, strict=True))),
            "split_dimensions": [dim for dim in dims if dim in split_dims],
        },
        cursor=cursor,
        hidden="personal_data_hidden" in withheld,
        notes=withheld - {"personal_data_hidden"},
    )
