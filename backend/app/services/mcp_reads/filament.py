"""Spools and their usage journal: the inventory's own figures, never the archive's.

Two truths about filament (spec mcp-reports): the archive says what a print consumed
(``bamdude_aggregate_prints``), the spool journal says which spool paid for it. This module reads the
journal of the active inventory mode — the built-in ``spool_usage_history`` or, under Spoolman,
the local ``spoolman_usage_history`` of the current Spoolman. It never calls Spoolman itself, so
under Spoolman the spool list is not available here.
"""

from datetime import UTC, datetime
from typing import Literal

from pydantic import Field, model_validator
from sqlalchemy import case, func, select

from backend.app.api.routes.settings import get_setting
from backend.app.core.printer_scope import where as printer_scope_where
from backend.app.models.printer import Printer
from backend.app.models.spool import Spool
from backend.app.models.spool_assignment import SpoolAssignment
from backend.app.models.spool_usage_history import SpoolUsageHistory
from backend.app.models.spoolman_usage_history import SpoolmanUsageHistory
from backend.app.services import spoolman_usage_history
from backend.app.services.farm_diagnostics import paging
from backend.app.services.farm_diagnostics.access import DiagnosticError
from backend.app.services.inventory_service import net_weight_expr
from backend.app.services.mcp_reads import common
from backend.app.services.statistics import aggregate

UsageDimension = Literal["spool", "material", "brand", "color", "printer", "day", "week", "month", "year"]
USAGE_TOOL = "reports.spool_usage"
SPOOLS_TOOL = "reports.spools"


class SpoolsInput(common.RowsPage):
    material: str | None = Field(default=None, min_length=1, max_length=50)
    brand: str | None = Field(default=None, min_length=1, max_length=100)
    include_archived: bool = False


class SpoolUsageInput(common.GroupsPage):
    group_by: list[UsageDimension] = Field(min_length=1, max_length=3)

    @model_validator(mode="after")
    def dimensions(self):
        if len(set(self.group_by)) != len(self.group_by) or sum(dim in common.TIME for dim in self.group_by) > 1:
            raise ValueError("invalid_group_by")
        return self


async def spoolman_mode(db) -> bool:
    return ((await get_setting(db, "spoolman_enabled")) or "").lower() == "true"


async def list_spools(db, access, args: SpoolsInput, request_id):
    started = datetime.now(UTC)
    if await spoolman_mode(db):
        return common.result(request_id, started, {"spools": []}, missing=["spoolman_mode"])
    filters = {"material": args.material, "brand": args.brand, "include_archived": args.include_archived}
    conditions = []
    if not args.include_archived:
        conditions.append(Spool.archived_at.is_(None))
    if args.material:
        conditions.append(Spool.material.icontains(args.material, autoescape=True))
    if args.brand:
        conditions.append(Spool.brand.icontains(args.brand, autoescape=True))
    if args.cursor:
        last, upper = paging.decode(args.cursor, access, SPOOLS_TOOL, filters)
    else:
        last, upper = 0, await db.scalar(select(func.max(Spool.id))) or 0
    records = (
        await db.execute(
            select(Spool, net_weight_expr())
            .where(*conditions, Spool.id > last, Spool.id <= upper)
            .order_by(Spool.id)
            .limit(args.limit + 1)
        )
    ).all()
    wanted = [spool.id for spool, _ in records[: args.limit]]
    slots = {}
    if wanted:
        for assignment in await db.scalars(select(SpoolAssignment).where(SpoolAssignment.spool_id.in_(wanted))):
            # A printer-scoped key sees where a spool sits only on its own printers.
            if access.printer_ids is None or assignment.printer_id in access.printer_ids:
                slots[assignment.spool_id] = {
                    "printer_id": assignment.printer_id,
                    "ams_id": assignment.ams_id,
                    "tray_id": assignment.tray_id,
                }
    rows = [
        {
            "id": spool.id,
            "material": spool.material,
            "subtype": spool.subtype,
            "brand": spool.brand,
            "color_name": spool.color_name,
            "color_hex": spool.rgba,
            "label_weight_g": spool.label_weight,
            "remaining_g": remaining,
            "cost_per_kg": spool.cost_per_kg,
            "archived": spool.archived_at is not None,
            "location": slots.get(spool.id),
            "storage_location": spool.storage_location,
        }
        for spool, remaining in records[: args.limit]
    ]
    count = common.fit(rows)
    page = rows[:count]
    cursor = (
        paging.encode(access, SPOOLS_TOOL, filters, last=page[-1]["id"], upper=upper) if len(records) > count else None
    )
    return common.result(request_id, started, {"spools": page}, cursor=cursor)


def _source(spoolman: bool):
    """The journal of the active mode: its row model and the column behind each dimension."""
    if spoolman:
        row = SpoolmanUsageHistory
        return row, {
            "spool": row.spoolman_spool_id,
            "material": row.material,
            "brand": row.brand,
            "color": row.color_name,
        }
    return SpoolUsageHistory, {
        "spool": SpoolUsageHistory.spool_id,
        "material": Spool.material,
        "brand": Spool.brand,
        "color": Spool.color_name,
    }


METRICS = ("grams", "cost", "cost_unknown_rows", "rows")


def _metric_columns(row):
    return (
        func.sum(func.coalesce(row.weight_used, 0.0)),
        func.sum(row.cost),
        func.sum(case((row.cost.is_(None), 1), else_=0)),
        func.count(),
    )


def _metrics(values) -> dict:
    out = {name: value or 0 for name, value in zip(METRICS, values, strict=True)}
    return {name: round(value, 6) if isinstance(value, float) else value for name, value in out.items()}


async def aggregate_spool_usage(db, access, args: SpoolUsageInput, request_id):
    started = datetime.now(UTC)
    tz = common.zone(args)
    dims = list(args.group_by)
    spoolman = await spoolman_mode(db)
    token = await spoolman_usage_history.current_token(db) if spoolman else None
    # A cursor's offset counts the groups of one journal: the mode and the Spoolman are in its filters.
    journal = f"spoolman:{token or ''}" if spoolman else "inventory"
    filters = {**common.range_filters(args), "group_by": dims, "journal": journal}
    offset = common.page_offset(args.cursor, access, USAGE_TOOL, filters)
    row, columns = _source(spoolman)
    columns["printer"] = Printer.id
    query_columns = [aggregate.bucket_expr(row.created_at) if dim in common.TIME else columns[dim] for dim in dims]
    conditions = common.period(args, row.created_at)
    if (in_scope := printer_scope_where(access.printer_ids, row.printer_id)) is not None:
        conditions.append(in_scope)
    missing = []
    if spoolman:
        if token is None:
            missing.append("spoolman_source_unknown")
        conditions.append(row.source_token == (token or ""))
    else:
        conditions.append(row.print_contribution_filter())

    def selection(*selected):
        query = select(*selected).select_from(row).outerjoin(Printer, Printer.id == row.printer_id)
        if not spoolman:
            query = query.outerjoin(Spool, Spool.id == row.spool_id)
        return query.where(*conditions)

    grouped = (
        await db.execute(
            selection(*query_columns, *_metric_columns(row)).group_by(*query_columns).limit(common.SQL_ROWS_MAX + 1)
        )
    ).all()
    if len(grouped) > common.SQL_ROWS_MAX:
        raise DiagnosticError("range_too_large")
    folded: dict[tuple, list] = {}
    width = len(dims)
    for record in grouped:
        key = tuple(
            common.period_key(value, tz, dim) if dim in common.TIME else value
            for dim, value in zip(dims, record[:width], strict=True)
        )
        target = folded.setdefault(key, [0, None, 0, 0])
        grams, cost, unknown, rows = record[width:]
        target[0] += grams or 0
        target[1] = cost if target[1] is None else target[1] + (cost or 0)
        target[2] += unknown or 0
        target[3] += rows or 0
    ordered = sorted(folded, key=common.sort_key)
    window = ordered[offset : offset + args.limit]
    groups = [
        {"key": dict(zip(dims, key, strict=True)), "labels": {}, "metrics": _metrics(folded[key])} for key in window
    ]
    await _labels(db, dims, groups, spoolman)
    count = common.fit(groups)
    page = groups[:count]
    cursor = (
        paging.encode_position(access, USAGE_TOOL, filters, {"offset": offset + count})
        if offset + count < len(ordered)
        else None
    )
    totals = (await db.execute(selection(*_metric_columns(row)))).one()
    return common.result(
        request_id,
        started,
        {
            "timezone": common.zone_name(tz),
            "source": "spoolman" if spoolman else "inventory",
            "group_by": dims,
            "groups": page,
            "groups_total": len(ordered),
            "totals": _metrics(totals),
        },
        missing=missing,
        cursor=cursor,
    )


async def _labels(db, dims, groups, spoolman: bool) -> None:
    def ids(dim):
        return {group["key"][dim] for group in groups if group["key"][dim] is not None}

    names: dict[str, dict] = {}
    if "printer" in dims and (wanted := ids("printer")):
        names["printer"] = dict(
            (await db.execute(select(Printer.id, Printer.name).where(Printer.id.in_(wanted)))).all()
        )
    if "spool" in dims and not spoolman and (wanted := ids("spool")):
        rows = await db.execute(
            select(Spool.id, Spool.brand, Spool.material, Spool.color_name).where(Spool.id.in_(wanted))
        )
        names["spool"] = {
            spool_id: " ".join(part for part in (brand, material, color) if part)
            for spool_id, brand, material, color in rows.all()
        }
    for group in groups:
        for dim, table in names.items():
            group["labels"][dim] = table.get(group["key"][dim])
