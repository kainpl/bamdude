import csv
import io
from datetime import datetime, tzinfo
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.models.archive import PrintArchive
from backend.app.models.print_queue import PrintQueueItem
from backend.app.services.archive_list_query import archive_list_order, archive_list_where
from backend.app.services.archive_total_cost import total_cost
from backend.app.services.table_export import TableWriter
from backend.app.utils.spreadsheet import csv_literal

if TYPE_CHECKING:
    from backend.app.schemas.archive import ArchiveExportRequest


def _write_xlsx_cell(sheet, row: int, column: int, value):
    cell = sheet.cell(row=row, column=column, value=value)
    if isinstance(value, str):
        # openpyxl otherwise infers formulas and Excel error cells from strings.
        cell.data_type = "s"
    return cell


class ExportService:
    """Service for exporting archive data to CSV/Excel formats."""

    # Default fields to export
    DEFAULT_FIELDS = [
        "id",
        "print_name",
        "filename",
        "status",
        "quantity",
        "printer_id",
        "project_name",
        "filament_type",
        "filament_color",
        "filament_used_grams",
        "print_time_seconds",
        "layer_height",
        "nozzle_diameter",
        "bed_temperature",
        "nozzle_temperature",
        "total_layers",
        "cost",
        "energy_cost",
        "wear_cost",
        "total_cost",
        "designer",
        "tags",
        "notes",
        "failure_reason",
        "started_at",
        "completed_at",
        "created_at",
        "created_by_username",
        "queue_item_id",
    ]

    # Field labels for headers
    FIELD_LABELS = {
        "id": "ID",
        "print_name": "Print Name",
        "filename": "Filename",
        "status": "Status",
        "quantity": "Items Printed",
        "printer_id": "Printer ID",
        "project_name": "Project",
        "filament_type": "Filament Type",
        "filament_color": "Filament Colour",
        "filament_used_grams": "Filament (g)",
        "print_time_seconds": "Print Time (s)",
        "layer_height": "Layer Height (mm)",
        "nozzle_diameter": "Nozzle (mm)",
        "bed_temperature": "Bed Temp (°C)",
        "nozzle_temperature": "Nozzle Temp (°C)",
        "total_layers": "Total Layers",
        "cost": "Cost",
        "energy_cost": "Energy Cost",
        "wear_cost": "Wear Cost",
        "total_cost": "Total Cost",
        "designer": "Designer",
        "tags": "Tags",
        "notes": "Notes",
        "failure_reason": "Failure Reason",
        "started_at": "Started At",
        "completed_at": "Completed At",
        "created_at": "Created At",
        "created_by_username": "Started By",
        "queue_item_id": "Queue Item ID",
    }

    def __init__(self, db: AsyncSession):
        self.db = db

    async def export_stats(
        self,
        format: str = "csv",
        days: int = 30,
        printer_id: int | None = None,
        project_id: int | None = None,
        printer_scope: frozenset[int] | None = None,
    ) -> tuple[bytes, str, str]:
        """Export statistics summary to CSV or Excel format.

        Args:
            format: Export format ('csv' or 'xlsx')
            days: Number of days to include in stats
            printer_id: Filter by printer
            project_id: Filter by project

        Returns:
            Tuple of (file_bytes, filename, content_type)
        """
        from backend.app.services.statistics.failure_analysis import FailureAnalysisService

        # Get failure analysis data (includes stats)
        analysis_service = FailureAnalysisService(self.db)
        analysis = await analysis_service.analyze_failures(
            days=days,
            printer_id=printer_id,
            project_id=project_id,
            printer_scope=printer_scope,
        )

        # Build stats rows
        rows = [
            ["Metric", "Value"],
            ["Period (days)", analysis["period_days"]],
            ["Total Prints", analysis["total_prints"]],
            ["Failed Prints", analysis["failed_prints"]],
            ["Dispatch Errors", analysis["dispatch_failed_prints"]],
            ["Failure Rate (%)", analysis["failure_rate"]],
            [""],
            ["Failures by Reason", ""],
        ]

        for reason, count in analysis["failures_by_reason"].items():
            rows.append([reason, count])

        rows.append([""])
        rows.append(["Failures by Filament", ""])

        for filament, count in analysis["failures_by_filament"].items():
            rows.append([filament, count])

        rows.append([""])
        rows.append(["Failures by Printer", ""])

        for printer, count in analysis["failures_by_printer"].items():
            rows.append([printer, count])

        rows.append([""])
        rows.append(["Weekly Trend", ""])
        rows.append(["Week", "Total", "Failed", "Rate (%)"])

        for week in analysis["trend"]:
            rows.append(
                [
                    week["week_start"],
                    week["total_prints"],
                    week["failed_prints"],
                    week["failure_rate"],
                ]
            )

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

        if format == "xlsx":
            file_bytes = self._generate_xlsx_simple(rows)
            filename = f"stats_export_{timestamp}.xlsx"
            content_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        else:
            file_bytes = self._generate_csv_simple(rows)
            filename = f"stats_export_{timestamp}.csv"
            content_type = "text/csv"

        return file_bytes, filename, content_type

    def _archive_to_row(self, archive: PrintArchive, queue_item_id: int | None, fields: list[str]) -> list[Any]:
        """Convert an archive to a row of values."""
        row = []
        for field in fields:
            if field == "project_name":
                value = archive.project.name if archive.project else None
            elif field == "created_by_username":
                value = archive.created_by.username if archive.created_by else None
            elif field == "queue_item_id":
                value = queue_item_id
            elif field == "total_cost":
                # The figure the archive shows; ``cost`` stays the filament (spec archive-total-cost).
                value = total_cost(archive.cost, archive.energy_cost, archive.wear_cost)
            elif field in ("started_at", "completed_at", "created_at"):
                value = getattr(archive, field)
                if value:
                    value = value.isoformat()
            else:
                value = getattr(archive, field, None)
            row.append(value)
        return row

    def _generate_csv_simple(self, rows: list[list]) -> bytes:
        """Generate CSV file content from simple rows (no separate headers)."""
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerows([csv_literal(value) for value in row] for row in rows)
        return output.getvalue().encode("utf-8")

    def _generate_xlsx_simple(self, rows: list[list]) -> bytes:
        """Generate Excel file content from simple rows."""
        try:
            from openpyxl import Workbook
            from openpyxl.styles import Font
        except ImportError:
            raise ImportError("openpyxl is required for Excel export. Install with: pip install openpyxl")

        wb = Workbook()
        ws = wb.active
        ws.title = "Statistics"

        bold_font = Font(bold=True)

        for row_idx, row in enumerate(rows, 1):
            for col_idx, value in enumerate(row, 1):
                cell = _write_xlsx_cell(ws, row_idx, col_idx, value)
                # Bold section headers
                if col_idx == 1 and value and isinstance(value, str) and value.endswith(":"):
                    cell.font = bold_font

        output = io.BytesIO()
        wb.save(output)
        return output.getvalue()


def _job_that_printed():
    """The queue row an archive was printed by, as a column of the export's query.

    Every print holds a queue row while it runs; only one somebody queued is a job. ``archive_id`` of a queued job names the print it repeats until it starts, so a row counts only when it
    has started and is older than the print itself: a repeat is always queued after it.
    """
    return (
        select(func.max(PrintQueueItem.id))
        .where(
            PrintQueueItem.archive_id == PrintArchive.id,
            PrintQueueItem.origin == "queue",
            PrintQueueItem.started_at.is_not(None),
            PrintQueueItem.created_at <= PrintArchive.created_at,
        )
        .correlate(PrintArchive)
        .scalar_subquery()
    )


async def write_archive_export(
    db: AsyncSession,
    req: "ArchiveExportRequest",
    *,
    visible_to_user_id: int | None,
    printer_scope: frozenset[int] | None,
    tz: tzinfo,
) -> tuple[Path, str]:
    """The archive list as a file: the list's own filters and order (``archive_list_query``).

    Rows are read in batches and written to a scratch file while the request's
    session is open; the caller hands the file out (``table_export.file_response``).
    On any failure the file is removed and the error raised.
    """
    service = ExportService(db)
    fields = req.field_list() or ExportService.DEFAULT_FIELDS
    query = (
        select(PrintArchive, _job_that_printed())
        .options(selectinload(PrintArchive.project), selectinload(PrintArchive.created_by))
        .where(
            *archive_list_where(
                req.list_filters(), visible_to_user_id=visible_to_user_id, printer_scope=printer_scope, tz=tz
            )
        )
        .order_by(*archive_list_order(req.sort_by))
        .execution_options(yield_per=500)
    )
    writer = TableWriter(req, [ExportService.FIELD_LABELS.get(f, f) for f in fields], sheet_title="Archives")
    try:
        async for archive, queue_item_id in await db.stream(query):
            writer.write(service._archive_to_row(archive, queue_item_id, fields))
        path = writer.finish()
    except BaseException:
        writer.discard()
        raise
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return path, f"archives_export_{timestamp}.{req.format}"
