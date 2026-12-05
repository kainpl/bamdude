"""Maintenance history for reports: the History tab's entries, newest written first.

An entry keeps the names it had at the reset (N09): the printer's and the type's, and who did it.
The type's code comes from its task, while the task exists. A printer-scoped key sees its own
printers' entries only — a deleted printer's entry has no printer and is seen without a scope
alone (``where_strict``), as the tab narrows it.
"""

from datetime import UTC, datetime

from pydantic import Field
from sqlalchemy import func, select

from backend.app.core.printer_scope import where_strict
from backend.app.models.maintenance import MaintenanceHistory, MaintenanceType, PrinterMaintenance
from backend.app.services.farm_diagnostics import paging
from backend.app.services.farm_diagnostics.contracts import PositiveId
from backend.app.services.mcp_reads import common

TOOL = "reports.maintenance"


class MaintenanceInput(common.RowsPage):
    printer_ids: list[PositiveId] | None = Field(default=None, max_length=100)
    type_code: str | None = Field(default=None, min_length=1, max_length=50)


async def list_maintenance(db, access, args: MaintenanceInput, request_id):
    started = datetime.now(UTC)
    filters = {
        **common.range_filters(args),
        "printer_ids": sorted(args.printer_ids or []),
        "type_code": args.type_code,
    }
    entry = MaintenanceHistory
    conditions = common.period(args, entry.performed_at)
    if (in_scope := where_strict(access.printer_ids, entry.printer_id)) is not None:
        conditions.append(in_scope)
    if args.printer_ids:
        conditions.append(entry.printer_id.in_(args.printer_ids))
    if args.type_code is not None:
        conditions.append(MaintenanceType.type_code == args.type_code)
    if args.cursor:
        last, upper = paging.decode(args.cursor, access, TOOL, filters)
        conditions += [entry.id < last, entry.id <= upper]
    else:
        upper = await db.scalar(select(func.max(entry.id))) or 0
        conditions.append(entry.id <= upper)
    records = (
        await db.execute(
            select(entry, MaintenanceType.type_code)
            .outerjoin(PrinterMaintenance, PrinterMaintenance.id == entry.printer_maintenance_id)
            .outerjoin(MaintenanceType, MaintenanceType.id == PrinterMaintenance.maintenance_type_id)
            .where(*conditions)
            .order_by(entry.id.desc())
            .limit(args.limit + 1)
        )
    ).all()
    rows = [
        {
            "id": row.id,
            "printer": {"id": row.printer_id, "name": row.printer_name or None},
            "type_code": type_code,
            "type_name": row.maintenance_type_name or None,
            "performed_at": common.iso(row.performed_at),
            "hours_at_maintenance": row.hours_at_maintenance,
            "performed_by": row.performed_by_name,
            "notes": row.notes,
        }
        for row, type_code in records[: args.limit]
    ]
    count = common.fit(rows)
    page = rows[:count]
    cursor = paging.encode(access, TOOL, filters, last=page[-1]["id"], upper=upper) if len(records) > count else None
    return common.result(request_id, started, {"maintenance": page}, cursor=cursor)
