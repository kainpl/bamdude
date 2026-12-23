"""Current cost inputs and coverage of finished attempts, restricted to the caller's printers."""

from datetime import UTC, datetime

from sqlalchemy import func, select

from backend.app.models.archive import PrintArchive
from backend.app.models.asset_valuation import AssetValuation
from backend.app.models.printer import Printer
from backend.app.models.settings import Settings
from backend.app.models.smart_plug import SmartPlug
from backend.app.services import asset_valuations, energy_price
from backend.app.services.farm_diagnostics import paging
from backend.app.services.farm_diagnostics.access import printer_scope
from backend.app.services.mcp_reads import common
from backend.app.services.order_queue import live_archive_conditions
from backend.app.services.statistics import outcomes
from backend.app.services.statistics.aggregate import TERMINAL_STATUSES

TOOL = "reports.printer_economics"


async def _coverage(db, ids, args):
    """Use the exporter's completed-at population, with the reports' exclusive upper bound."""
    archive = PrintArchive
    statement = (
        select(
            archive.printer_id,
            func.count().label("attempts"),
            func.count(archive.cost).label("filament_cost"),
            func.count(archive.energy_kwh).label("energy_kwh"),
            func.count(archive.energy_cost).label("energy_cost"),
            func.count(archive.wear_cost).label("wear_cost"),
        )
        .where(
            archive.printer_id.in_(ids),
            *live_archive_conditions(),
            archive.status.in_(TERMINAL_STATUSES),
            outcomes.not_dispatch_failure(),
            archive.completed_at >= common.utc_naive(args.from_),
            archive.completed_at < common.utc_naive(args.to),
        )
        .group_by(archive.printer_id)
    )
    return {r.printer_id: r for r in await db.execute(statement)}


def _row(printer, valuation, plugs, counts):
    runtime = (printer.runtime_seconds or 0) / 3600
    standing = asset_valuations.standing_at(valuation, runtime) if valuation else None
    return {
        "id": printer.id,
        "name": printer.name,
        "hours": runtime + (printer.print_hours_offset or 0),
        "flat_rate_per_hour": printer.wear_cost_per_hour,
        "depreciation": {
            "residual_value": standing.residual_now,
            "remaining_hours": standing.remaining_now,
            "rate_per_hour": standing.rate,
            "fully_depreciated": standing.fully_depreciated,
        }
        if standing
        else None,
        "bound_plugs": plugs,
        "attempts": counts.attempts if counts else 0,
        "known_attempts": {
            field: getattr(counts, field) if counts else 0
            for field in ("filament_cost", "energy_kwh", "energy_cost", "wear_cost")
        },
    }


async def printer_economics(db, access, args, request_id):
    started = datetime.now(UTC)
    filters = {"from": args.from_.isoformat(), "to": args.to.isoformat()}
    scope = (printer_scope(access, Printer.id), Printer.archived.is_(False))
    if args.cursor:
        last, upper = paging.decode(args.cursor, access, TOOL, filters)
    else:
        last = 0
        upper = await db.scalar(select(func.max(Printer.id)).where(*scope)) or 0

    printers = (
        await db.execute(
            select(
                Printer.id,
                Printer.name,
                Printer.runtime_seconds,
                Printer.print_hours_offset,
                Printer.wear_cost_per_hour,
            )
            .where(*scope, Printer.id > last, Printer.id <= upper)
            .order_by(Printer.id)
            .limit(args.limit + 1)
        )
    ).all()
    ids = [p.id for p in printers[: args.limit]]
    latest = (
        select(func.max(AssetValuation.id))
        .where(AssetValuation.printer_id.in_(ids))
        .group_by(AssetValuation.printer_id)
    )
    values = {
        v.printer_id: v
        for v in (
            await db.execute(
                select(
                    AssetValuation.id,
                    AssetValuation.printer_id,
                    AssetValuation.anchor,
                    AssetValuation.remaining_life,
                    AssetValuation.residual_value,
                ).where(AssetValuation.id.in_(latest))
            )
        ).all()
    }
    plugs = dict(
        (
            await db.execute(
                select(SmartPlug.printer_id, func.count())
                .where(SmartPlug.printer_id.in_(ids))
                .group_by(SmartPlug.printer_id)
            )
        ).all()
    )
    counts = await _coverage(db, ids, args)
    rows = [_row(p, values.get(p.id), plugs.get(p.id, 0), counts.get(p.id)) for p in printers[: args.limit]]
    page = rows[: common.fit(rows)]
    cursor = (
        paging.encode(access, TOOL, filters, last=page[-1]["id"], upper=upper) if len(printers) > len(page) else None
    )
    data = {"printers": page, "completed_at": filters}
    if access.permits("settings:read"):
        source = await db.scalar(select(Settings.value).where(Settings.key == energy_price.SOURCE_SETTING_KEY))
        data["current_tariff"] = {
            "per_kwh": await energy_price.stored_price(db),
            "source": source if source in energy_price.PRICE_SOURCES else energy_price.PRICE_SOURCE_FIXED,
        }
    return common.result(request_id, started, data, cursor=cursor)
