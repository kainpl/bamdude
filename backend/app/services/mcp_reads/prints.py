"""Print rows: the archive the Archive page and the Statistics read, one row per physical print.

The filter set is the statistics' own (``aggregate.base_filters``): trash, archived rows and
calibration runs are not prints a person counts, and a printer-scoped key sees its printers' prints
and those bound to no printer. A file is its identity — ``lib:<id>`` for a library file (every
version), else the hash of the bytes — and the name is only a label.
"""

from datetime import UTC, datetime
from typing import Annotated

from pydantic import Field
from sqlalchemy import func, select

from backend.app.mcp_server.contracts import EmptyInput
from backend.app.models.archive import PrintArchive
from backend.app.models.archive_part import PrintArchivePart
from backend.app.models.customer import Customer
from backend.app.models.printer import Printer
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine
from backend.app.models.spool import Spool
from backend.app.models.spool_usage_history import SpoolUsageHistory
from backend.app.models.spoolman_usage_history import SpoolmanUsageHistory
from backend.app.models.user import User
from backend.app.services import spoolman_usage_history
from backend.app.services.archive_total_cost import total_cost
from backend.app.services.entity_codes import code_for
from backend.app.services.farm_diagnostics import paging
from backend.app.services.farm_diagnostics.access import DiagnosticError
from backend.app.services.farm_diagnostics.contracts import PositiveId
from backend.app.services.mcp_reads import common
from backend.app.services.statistics import aggregate

Status = Annotated[str, Field(min_length=1, max_length=20)]


class PrintSelection(common.ReportRange):
    """Which prints: the range plus the request's own narrowing, shared by rows and groups."""

    printer_ids: list[PositiveId] | None = Field(default=None, max_length=100)
    status: list[Status] | None = Field(default=None, max_length=10)
    order_id: PositiveId | None = None
    product_id: PositiveId | None = None
    library_file_id: PositiveId | None = None
    material: str | None = Field(default=None, min_length=1, max_length=50)


class PrintFilters(common.RowsPage, PrintSelection):
    pass


class PrintIdInput(EmptyInput):
    archive_id: PositiveId


def split(text: str | None) -> list[str]:
    """A comma-joined archive column as its parts, as the statistics split it."""
    parts = (part.strip() for part in (text or "").split(aggregate.MATERIAL_SEPARATOR))
    return list(dict.fromkeys(part for part in parts if part))


def file_key(archive) -> str | None:
    if archive.library_file_id is not None:
        return f"lib:{archive.library_file_id}"
    digest = archive.source_content_hash or archive.content_hash
    return f"hash:{digest}" if digest else None


def print_row(archive, *, printer_name, order, customer, product_id, user_name) -> dict:
    """One print. ``customer`` is already a :func:`common.customer_ref`."""
    seconds, basis = None, None
    if archive.actual_time_seconds:
        seconds, basis = archive.actual_time_seconds, "actual"
    elif archive.print_time_seconds:
        seconds, basis = archive.print_time_seconds, "estimate"
    provenance = (archive.extra_data or {}).get("energy_provenance") or {}
    return {
        "id": archive.id,
        "printer": None if archive.printer_id is None else {"id": archive.printer_id, "name": printer_name},
        "created_at": common.iso(archive.created_at),
        "started_at": common.iso(archive.started_at),
        "completed_at": common.iso(archive.completed_at),
        "seconds": seconds,
        "seconds_basis": basis,
        "status": archive.status,
        "failure_reason": archive.failure_reason,
        "file": {
            "key": file_key(archive),
            "library_file_id": archive.library_file_id,
            "label": archive.print_name or archive.filename,
        },
        "plate_index": archive.plate_index,
        "quantity": archive.quantity,
        "order": None if order is None else {"id": order.id, "code": code_for("order", order.id), "name": order.name},
        "line_id": archive.project_line_id,
        "product_id": product_id,
        "customer": customer,
        "user": None if archive.created_by_id is None else {"id": archive.created_by_id, "name": user_name},
        "filament": {
            "grams": archive.filament_used_grams,
            "cost": archive.cost,
            "materials": split(archive.filament_type),
            "colors": split(archive.filament_color),
        },
        "energy": {
            "kwh": archive.energy_kwh,
            "cost": archive.energy_cost,
            "kind": provenance.get("kind") if isinstance(provenance, dict) else None,
        },
        "wear_cost": archive.wear_cost,
        # The archive card's own sum (``archive_total_cost``): the same figure, rounded the same way.
        "total_cost": total_cost(archive.cost, archive.energy_cost, archive.wear_cost),
        "defective": archive.defective_count,
    }


def _rows_query(access):
    return (
        select(PrintArchive, Printer.name, Project, Customer, ProjectLine.product_id, User.username)
        .outerjoin(Printer, Printer.id == PrintArchive.printer_id)
        .outerjoin(Project, Project.id == PrintArchive.project_id)
        .outerjoin(Customer, Customer.id == Project.customer_id)
        .outerjoin(ProjectLine, ProjectLine.id == PrintArchive.project_line_id)
        .outerjoin(User, User.id == PrintArchive.created_by_id)
        .where(*aggregate.base_filters(UTC, None, None, None, printer_scope=access.printer_ids))
    )


def _rows(records, access) -> tuple[list[dict], list[set[str]]]:
    """The rows, and what each one withheld (a page names only its own rows')."""
    rows, reasons = [], []
    for archive, printer_name, order, customer, product_id, user_name in records:
        reason = common.customer_name_withheld(customer, access)
        reasons.append({reason} if reason else set())
        rows.append(
            print_row(
                archive,
                printer_name=printer_name,
                order=order,
                customer=common.customer_ref(customer, access),
                product_id=product_id,
                user_name=user_name,
            )
        )
    return rows, reasons


def request_filters(args: PrintSelection) -> list:
    conditions = common.period(args)
    if args.printer_ids:
        conditions.append(PrintArchive.printer_id.in_(args.printer_ids))
    if args.status:
        conditions.append(PrintArchive.status.in_(args.status))
    if args.order_id is not None:
        conditions.append(PrintArchive.project_id == args.order_id)
    if args.product_id is not None:
        conditions.append(ProjectLine.product_id == args.product_id)
    if args.library_file_id is not None:
        conditions.append(PrintArchive.library_file_id == args.library_file_id)
    if args.material:
        conditions.append(PrintArchive.filament_type.icontains(args.material, autoescape=True))
    return conditions


def cursor_filters(args: PrintSelection) -> dict:
    return {
        **common.range_filters(args),
        "printer_ids": sorted(args.printer_ids or []),
        "status": sorted(args.status or []),
        "order_id": args.order_id,
        "product_id": args.product_id,
        "library_file_id": args.library_file_id,
        "material": args.material,
    }


async def list_prints(db, access, args: PrintFilters, request_id):
    started = datetime.now(UTC)
    tz = common.zone(args)
    filters = cursor_filters(args)
    if args.cursor:
        last, upper = paging.decode(args.cursor, access, "reports.prints", filters)
        position = [PrintArchive.id < last, PrintArchive.id <= upper]
    else:
        upper = await db.scalar(select(func.max(PrintArchive.id))) or 0
        position = [PrintArchive.id <= upper]
    records = (
        await db.execute(
            _rows_query(access)
            .where(*request_filters(args), *position)
            .order_by(PrintArchive.id.desc())
            .limit(args.limit + 1)
        )
    ).all()
    page, withheld = common.page(*_rows(records[: args.limit], access))
    cursor = (
        paging.encode(access, "reports.prints", filters, last=page[-1]["id"], upper=upper)
        if len(records) > len(page)
        else None
    )
    return common.result(
        request_id,
        started,
        {"timezone": common.zone_name(tz), "prints": page},
        cursor=cursor,
        hidden="personal_data_hidden" in withheld,
        notes=withheld - {"personal_data_hidden"},
    )


async def get_print(db, access, args: PrintIdInput, request_id):
    started = datetime.now(UTC)
    records = (await db.execute(_rows_query(access).where(PrintArchive.id == args.archive_id))).all()
    if not records:
        raise DiagnosticError("not_found")
    [row], [withheld] = _rows(records, access)
    parts = (
        await db.execute(
            select(PrintArchivePart.name, PrintArchivePart.quantity, PrintArchivePart.defective)
            .where(PrintArchivePart.archive_id == args.archive_id)
            .order_by(PrintArchivePart.id)
        )
    ).all()
    row["parts"] = [{"name": name, "quantity": quantity, "defective": defective} for name, quantity, defective in parts]
    inventory = (
        await db.execute(
            select(SpoolUsageHistory, Spool.material, Spool.brand, Spool.color_name)
            .outerjoin(Spool, Spool.id == SpoolUsageHistory.spool_id)
            .where(SpoolUsageHistory.archive_id == args.archive_id)
            .order_by(SpoolUsageHistory.id)
        )
    ).all()
    # Spoolman rows of the current Spoolman only, as its screens read them (``current_token``): a
    # previous Spoolman's spool ids name spools of another database. Their omission is said.
    token = await spoolman_usage_history.current_token(db) or ""
    spoolman = []
    for usage in await db.scalars(
        select(SpoolmanUsageHistory)
        .where(SpoolmanUsageHistory.archive_id == args.archive_id)
        .order_by(SpoolmanUsageHistory.id)
    ):
        if usage.source_token == token:
            spoolman.append(usage)
        else:
            withheld.add("previous_spoolman_usage_omitted")
    row["filament_slots"] = [
        {
            "source": "inventory",
            "spool_id": usage.spool_id,
            "grams": usage.weight_used,
            "cost": usage.cost,
            "status": usage.status,
            "material": material,
            "brand": brand,
            "color": color,
        }
        for usage, material, brand, color in inventory
    ] + [
        {
            "source": "spoolman",
            "spool_id": usage.spoolman_spool_id,
            "grams": usage.weight_used,
            "cost": usage.cost,
            "status": usage.status,
            "material": usage.material,
            "brand": usage.brand,
            "color": usage.color_name,
        }
        for usage in spoolman
    ]
    return common.result(
        request_id,
        started,
        {"print": row},
        hidden="personal_data_hidden" in withheld,
        notes=withheld - {"personal_data_hidden"},
    )
