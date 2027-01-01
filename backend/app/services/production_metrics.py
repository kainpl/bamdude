"""Read-only Prometheus projections of the existing workshop and spool ledgers.

These are mutable accounting snapshots, not event counters or physical scales.
No collector reserves stock, settles usage or repairs production state.
"""

from collections import defaultdict
from datetime import datetime, timedelta, timezone

from sqlalchemy import case, func, select

from backend.app.models.archive import PrintArchive
from backend.app.models.archive_part import PrintArchivePart
from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer import Printer
from backend.app.models.printer_queue import PrinterQueue
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine
from backend.app.models.spool import Spool
from backend.app.models.spool_assignment import SpoolAssignment
from backend.app.models.spool_usage_history import SERVICE_USAGE_STATUSES, SpoolUsageHistory
from backend.app.services import (
    auto_stock_spool,
    inventory_service,
    order_fulfilment,
    order_metrics,
    spoolman_usage_history,
)
from backend.app.services.archive_total_cost import TOTAL_COST_SQL
from backend.app.services.order_queue import awaiting_auto_row_conditions, live_archive_conditions
from backend.app.services.statistics import outcomes
from backend.app.services.statistics.aggregate import TERMINAL_STATUSES

# Bound hydration and series churn. Never present a truncated order as complete.
MAX_ORDERS = 50
MAX_LINES = 1000
MAX_ARCHIVES = 10000
MAX_PART_ROWS = 100000
WINDOW_DAYS = {"24h": 1, "7d": 7, "30d": 30}


async def stock_metrics(db, emit):
    stats = await inventory_service.inventory_stats(db)
    emit(
        "inventory_spools",
        "Inventory spool records; active excludes archived records",
        stats["active_spools"],
        scope="active",
    )
    emit(
        "inventory_spools",
        "Inventory spool records; active excludes archived records",
        stats["total_spools"],
        scope="all",
    )
    emit(
        "inventory_remaining_grams",
        "Estimated remaining grams on active spools, clamped per spool as in Inventory",
        stats["total_weight_g"],
    )
    emit(
        "inventory_low_stock_spools",
        "Active spools below their configured remaining-weight threshold",
        stats["low_stock_count"],
    )
    free_count, free_grams = (
        await db.execute(
            select(func.count(), func.coalesce(func.sum(Spool.label_weight), 0)).where(
                *auto_stock_spool.available_filters()
            )
        )
    ).one()
    emit("stock_full_spools", "Unused unassigned spools eligible for the existing automatic stock selector", free_count)
    emit(
        "stock_full_grams", "Label grams of unused unassigned spools eligible for automatic stock selection", free_grams
    )
    overdrawn = await db.scalar(
        select(func.count())
        .select_from(Spool)
        .where(Spool.archived_at.is_(None), Spool.weight_used > Spool.label_weight)
    )
    emit("inventory_overdrawn_spools", "Active spools whose accounted consumption exceeds label weight", overdrawn)
    # Per physical slot, not per historical spool; bounded by configured slots.
    for assignment, spool in (await db.execute(select(SpoolAssignment, Spool).join(Spool))).all():
        labels = {
            "printer_id": str(assignment.printer_id),
            "ams_id": str(assignment.ams_id),
            "tray_id": str(assignment.tray_id),
        }
        emit(
            "assigned_spool_balance_grams",
            "Signed label weight minus lifetime usage for the assigned spool; estimate, not a scale",
            spool.label_weight - spool.weight_used,
            **labels,
        )
        emit(
            "assigned_spool_archived",
            "Assigned spool is archived; inspect inventory before relying on its balance",
            int(spool.archived_at is not None),
            **labels,
        )


async def usage_metrics(db, emit, now):
    # Settlement timestamp, not print start time. Failed attempts still consumed
    # filament. Known service corrections remain a separate signed series.
    conditions = {
        label: SpoolUsageHistory.created_at >= now - timedelta(days=days) for label, days in WINDOW_DAYS.items()
    }
    kind = case((SpoolUsageHistory.status.in_(SERVICE_USAGE_STATUSES), "service_adjustment"), else_="print")
    rows = await db.execute(
        select(
            SpoolUsageHistory.printer_id,
            kind.label("kind"),
            *(
                func.sum(case((condition, SpoolUsageHistory.weight_used), else_=0)).label(label)
                for label, condition in conditions.items()
            ),
        )
        .where(
            SpoolUsageHistory.created_at >= now - timedelta(days=max(WINDOW_DAYS.values())),
            SpoolUsageHistory.created_at <= now,
        )
        .group_by(SpoolUsageHistory.printer_id, kind)
    )
    totals = {(row[0], row[1]): row[2:] for row in rows}
    # Keep zeroes for known printers and retain ledger IDs that SQLite did not
    # clear when a printer was deleted.
    printer_ids = set((await db.scalars(select(Printer.id))).all())
    printer_ids.update(printer_id for printer_id, _ in totals if printer_id is not None)
    for printer_id in [*sorted(printer_ids), None]:
        for category in ("print", "service_adjustment"):
            values = totals.get((printer_id, category), (0, 0, 0))
            for window, value in zip(WINDOW_DAYS, values, strict=True):
                emit(
                    "accounted_filament_window_grams",
                    "Signed booked spool-ledger grams by settlement time in a rolling window; gauge, do not rate or increase",
                    value,
                    printer_id=str(printer_id) if printer_id is not None else "unassigned",
                    kind=category,
                    window=window,
                )


async def queue_metrics(db, emit, manager, now):
    auto_pending = await db.scalar(
        select(func.count()).select_from(AutoQueueItem).where(*awaiting_auto_row_conditions())
    )
    printer_pending = await db.scalar(
        select(func.count()).select_from(PrintQueueItem).where(PrintQueueItem.status == "pending")
    )
    for tier, value in (("auto", auto_pending), ("printer", printer_pending)):
        emit(
            "pending_jobs",
            "Waiting jobs by queue tier; assigned AutoQueue rows are not counted twice",
            value,
            tier=tier,
        )
    queues = {q.printer_id: q for q in (await db.scalars(select(PrinterQueue))).all()}
    for printer in (await db.scalars(select(Printer).where(Printer.archived.is_(False)))).all():
        labels = {"printer_id": str(printer.id)}
        emit(
            "printer_maintenance",
            "Printer is in Maintenance Mode; independent of queue pause",
            int(not printer.is_active),
            **labels,
        )
        emit(
            "printer_awaiting_plate_clear",
            "BamDude plate-clear gate is armed; not physical proof of plate contents",
            int(printer.awaiting_plate_clear),
            **labels,
        )
        queue = queues.get(printer.id)
        if queue is not None:
            emit(
                "printer_queue_paused",
                "Operator pause of the per-printer queue, independent of the running print",
                int(queue.is_paused),
                **labels,
            )
            emit(
                "printer_auto_distribute_eligible",
                "Printer queue allows AutoQueue distribution; other gates may still block it",
                int(queue.auto_distribute_eligible),
                **labels,
            )
        client = manager.get_client(printer.id)
        received = client.status_received_at if client is not None else None
        emit(
            "printer_telemetry_timestamp_known",
            "Whether a last local MQTT reception timestamp is available",
            int(received is not None),
            **labels,
        )
        if received is not None:
            emit(
                "printer_telemetry_age_seconds",
                "Age of last locally received MQTT message, not freshness of every individual field",
                max(0, now.replace(tzinfo=timezone.utc).timestamp() - received),
                **labels,
            )
    # Real archive foreign keys only. A queue claim/state is not proof of a
    # current physical print, and several links are kept separate, not guessed.
    rows = await db.execute(
        select(PrintArchive.printer_id, PrintArchive.project_id, PrintArchive.project_line_id, func.count())
        .where(PrintArchive.status == "printing", *live_archive_conditions())
        .group_by(PrintArchive.printer_id, PrintArchive.project_id, PrintArchive.project_line_id)
    )
    for printer_id, order_id, line_id, count in rows:
        emit(
            "running_order_archives",
            "Archives recorded as printing, linked by stored foreign keys; unknown links are explicit",
            count,
            printer_id=str(printer_id) if printer_id is not None else "unknown",
            order_id=str(order_id) if order_id is not None else "unknown",
            line_id=str(line_id) if line_id is not None else "unknown",
        )


async def order_metrics_snapshot(db, emit):
    order_ids = list(
        (
            await db.scalars(
                select(Project.id).where(Project.status == "active").order_by(Project.id).limit(MAX_ORDERS + 1)
            )
        ).all()
    )
    active_count = await db.scalar(select(func.count()).select_from(Project).where(Project.status == "active"))
    emit("active_orders", "Active order records, including any omitted by the bounded detail reader", active_count)
    counts = [len(order_ids)]
    for statement in (
        select(func.count()).select_from(ProjectLine).where(ProjectLine.project_id.in_(order_ids)),
        select(func.count())
        .select_from(PrintArchive)
        .where(PrintArchive.project_id.in_(order_ids), *live_archive_conditions()),
        select(func.count())
        .select_from(PrintArchivePart)
        .join(PrintArchive)
        .where(PrintArchive.project_id.in_(order_ids), *live_archive_conditions()),
    ):
        counts.append(await db.scalar(statement))
    bounded = all(
        n <= limit for n, limit in zip(counts, (MAX_ORDERS, MAX_LINES, MAX_ARCHIVES, MAX_PART_ROWS), strict=True)
    )
    emit(
        "order_details_available",
        "All active orders fit the documented hydration limits; 0 means detail metrics are omitted, not zero production",
        int(bounded),
    )
    if not bounded:
        return
    for ctx in await order_metrics.batch_contexts(db, order_ids):
        awards, uncertain = [], {}
        figures, other = order_metrics.attribute(ctx, part_attributions=awards, uncertain_parts=uncertain)
        fulfilment = await order_fulfilment.state(db, ctx.project, ctx=ctx, figures=figures)
        receipts = {row.line_id: row for row in fulfilment.lines}
        archives = {a.id: a for a in ctx.archives}
        quality = defaultdict(lambda: [0, 0])
        for award in awards:
            index = 0 if archives[award.archive_id].outcome_checked_at is not None else 1
            quality[award.line_id, award.part_id][index] += award.quantity
        unknown = set().union(*uncertain.values()) if uncertain else set()
        missing_rows = any(a.status == "completed" and not ctx.archive_parts_by_archive.get(a.id) for a in ctx.archives)
        labels = {"order_id": str(ctx.project.id)}
        emit(
            "order_quality_coverage_complete",
            "All completed archives have part rows; incomplete history is not evidence of zero defects",
            int(not missing_rows),
            **labels,
        )
        emit(
            "order_recorded_defective_pieces",
            "Recorded defective part rows across this order, including failed attempts; NaN if completed part rows are missing",
            float("nan")
            if missing_rows
            else sum(p.defective for rows in ctx.archive_parts_by_archive.values() for p in rows),
            **labels,
        )
        emit(
            "order_unattributed_archives",
            "Order archives not attributable to a counted line by the canonical reader",
            len(other),
            **labels,
        )
        emit(
            "order_unchecked_archives",
            "Completed order archives without an outcome check; not accepted good output",
            sum(a.status == "completed" and a.outcome_checked_at is None for a in ctx.archives),
            **labels,
        )
        emit(
            "order_can_complete",
            "Order satisfies the existing Workshop completion rules",
            int(fulfilment.can_complete),
            **labels,
        )
        for line in ctx.lines:
            f, receipt = figures[line.id], receipts[line.id]
            line_labels = dict(**labels, line_id=str(line.id), unit="product_units" if f.mode == "product" else "parts")
            for field, value in {
                "ordered": f.quantity,
                "ui_printed": f.units_printed,
                "ui_covered": f.covered_units,
                "ui_remaining": max(0, f.quantity - f.covered_units),
                "from_finished_stock": f.from_finished,
                "from_part_kits": f.from_kit_units,
                "held": receipt.held,
                "issued": receipt.issued,
            }.items():
                emit(
                    "order_line_units",
                    "Canonical Workshop line quantities; ui counts include unchecked outcomes; stock/receipts are not extra production",
                    value,
                    **line_labels,
                    quantity=field,
                )
            for stage, value in (("running", f.prints_in_progress), ("queued", f.prints_queued)):
                emit(
                    "order_line_jobs",
                    "Canonical attributed running archives or waiting jobs across both queue tiers",
                    value,
                    **labels,
                    line_id=str(line.id),
                    stage=stage,
                )
            for part in f.parts:
                part_labels = dict(**labels, line_id=str(line.id), part_id=str(part.part_id))
                known = (line.id, part.part_id) not in unknown
                checked, unchecked = quality[line.id, part.part_id] if known else (float("nan"), float("nan"))
                emit(
                    "order_part_quality_known",
                    "Checked/unchecked attribution is known; 0 is accompanied by NaN quantities, not fabricated zeros",
                    int(known),
                    **part_labels,
                )
                for field, value in {
                    "ui_usable": part.usable,
                    "ui_remaining": part.remaining,
                    "recount_adjustment": part.count_adjustment,
                    "allocated_stock": part.allocated_qty,
                    "checked_net": checked,
                    "unchecked_net": unchecked,
                }.items():
                    emit(
                        "order_part_pieces",
                        "Canonical part quantities; checked/unchecked are attributed net archive output before recounts, not stock receipts",
                        value,
                        **part_labels,
                        quantity=field,
                    )


async def print_cost_metrics(db, emit, now):
    """One bounded aggregation by end time. No parts join: wear_cost already includes accessories.

    Keep the archive's amounts, including estimates. An absent charge has no price, even when
    another component of that print is known. Coverage counts let a reader see partial sums.
    """
    components = {
        "filament": PrintArchive.cost,
        "energy": PrintArchive.energy_cost,
        "wear": PrintArchive.wear_cost,
        "total": TOTAL_COST_SQL,
    }
    # Estimate the usable share of a completed plate from the archive's flat
    # counts. Objects can have different masses and supports are included.
    qty, bad = PrintArchive.quantity, PrintArchive.defective_count
    grams = PrintArchive.filament_used_grams
    usable = case(
        ((qty > 0) & (bad == qty), 0.0),
        ((qty > 0) & (bad >= 0) & (bad < qty) & (grams > 0), grams * (qty - bad) / func.nullif(qty, 0)),
    )
    checks = {
        "checked": PrintArchive.outcome_checked_at.is_not(None),
        "unchecked": PrintArchive.outcome_checked_at.is_(None),
    }
    columns = []
    for days in WINDOW_DAYS.values():
        within = PrintArchive.completed_at >= now - timedelta(days=days)
        columns.append(func.count(case((within, 1))))
        for amount in components.values():
            known = case((within, amount))
            columns.extend((func.sum(known), func.count(known)))
        for check in checks.values():
            plate = within & outcomes.completed() & check
            weight = case((plate, usable))
            columns.extend((func.count(case((plate, 1))), func.count(weight), func.sum(weight)))

    statement = select(*columns).where(
        *live_archive_conditions(),
        PrintArchive.status.in_(TERMINAL_STATUSES),
        outcomes.not_dispatch_failure(),
        PrintArchive.completed_at >= now - timedelta(days=max(WINDOW_DAYS.values())),
        PrintArchive.completed_at <= now,
    )
    values = iter((await db.execute(statement)).one())
    for window in WINDOW_DAYS:
        emit(
            "print_cost_window_prints",
            "Ended print attempts in this rolling window, including failures and cancellations",
            next(values),
            window=window,
        )
        for component in components:
            amount, count = next(values), next(values)
            emit(
                "print_cost_window_amount",
                "Known archive costs in configured currency, including estimates, NaN if none known. Total includes all components",
                float("nan") if amount is None else round(amount, 2),
                window=window,
                component=component,
            )
            emit(
                "print_cost_window_known_prints",
                "Ended prints with this cost recorded, including zero. For total, at least one component is known",
                count,
                window=window,
                component=component,
            )

        for review in checks:
            plates, known, weight = next(values), next(values), next(values)
            emit(
                "print_output_window_prints",
                "Completed plates by outcome review status, including plates with missing weight",
                plates,
                window=window,
                review=review,
            )
            emit(
                "print_output_window_known_prints",
                "Completed plates with a known usable weight estimate, including fully rejected plates at zero grams",
                known,
                window=window,
                review=review,
            )
            emit(
                "print_output_window_estimated_grams",
                "Sum of known usable filament estimates by item count, including supports. Unchecked plates are "
                "provisional. Zero for an empty group, NaN if no plate has a known estimate",
                float("nan") if plates and not known else float(weight or 0),
                window=window,
                review=review,
            )


async def print_loss_metrics(db, emit, now):
    """Filament only. Keep an interrupted run's unverified plate estimate separate."""
    # Same evidence as the archive card. Membership, not a join: a print can use many spools.
    booked = PrintArchive.id.in_(
        select(SpoolUsageHistory.archive_id).where(
            SpoolUsageHistory.archive_id.is_not(None), SpoolUsageHistory.print_contribution_filter()
        )
    ) | PrintArchive.id.in_(spoolman_usage_history.archive_ids_with_usage())
    rejected = outcomes.completed() & (PrintArchive.defective_count > 0)
    reason = case((outcomes.completed(), "defect"), (outcomes.physical_failure(), "failure"), else_="stopped")
    # printed_weight also settles the run by progress without a spool booking. A legacy
    # run may have neither progress nor a printer counter, but still have a booking.
    progress = PrintArchive.stopped_progress
    recorded = progress.between(0, 100) | PrintArchive.printer_counted_grams.is_not(None) | booked
    basis = case((outcomes.completed(), "item_share"), (recorded, "recorded"), else_="unverified")
    qty, bad = PrintArchive.quantity, PrintArchive.defective_count
    share = case((~outcomes.completed(), 1.0), ((qty > 0) & (bad <= qty), bad * 1.0 / func.nullif(qty, 0)))
    grams = PrintArchive.filament_used_grams
    # Zero means unknown except for an observed stop before the first layer.
    weight = case(((~outcomes.completed()) & (progress == 0), 0.0), (grams > 0, grams))
    # Missing weight and missing price are independent. A free spool is a known price.
    losses = (
        select(
            reason.label("reason"),
            basis.label("basis"),
            PrintArchive.completed_at,
            (weight * share).label("grams"),
            (PrintArchive.cost * share).label("cost"),
        )
        .where(
            *live_archive_conditions(),
            rejected | outcomes.physical_failure() | outcomes.stopped(),
            PrintArchive.completed_at.between(now - timedelta(days=max(WINDOW_DAYS.values())), now),
        )
        .subquery()
    )
    columns = []
    for days in WINDOW_DAYS.values():
        within = losses.c.completed_at >= now - timedelta(days=days)
        columns.append(func.count(case((within, 1))))
        for amount in (losses.c.grams, losses.c.cost):
            known = case((within, amount))
            columns.extend((func.count(known), func.sum(known)))
    rows = await db.execute(select(losses.c.reason, losses.c.basis, *columns).group_by(losses.c.reason, losses.c.basis))
    groups = {(row[0], row[1]): iter(row[2:]) for row in rows}
    # Stable series, including empty windows. Unknown amounts never look like zero losses.
    for cause, source in (
        ("defect", "item_share"),
        ("failure", "recorded"),
        ("failure", "unverified"),
        ("stopped", "recorded"),
        ("stopped", "unverified"),
    ):
        values = groups.get((cause, source))
        for window in WINDOW_DAYS:
            labels = {"window": window, "reason": cause, "basis": source}
            count = next(values) if values is not None else 0
            emit(
                "print_loss_window_prints",
                "Rejected or interrupted plates by cause and estimate basis",
                count,
                **labels,
            )
            for suffix, description in (
                ("grams", "Estimated lost filament in grams"),
                ("cost", "Lost filament cost in configured currency"),
            ):
                known, total = (next(values), next(values)) if values is not None else (0, None)
                emit(
                    "print_loss_window_known_prints",
                    "Rejected or interrupted plates with a known value for this component, including zero",
                    known,
                    component=suffix,
                    **labels,
                )
                emit(
                    f"print_loss_window_{suffix}",
                    description + ". Sum of known amounts. Zero for an empty group, NaN if no amount is known. "
                    "Unverified estimates may include the full plate",
                    float("nan") if count and not known else float(total or 0),
                    **labels,
                )


async def parcel_metrics(db, emit, now):
    """Read confirmed carrier bookings by dispatch date without loading any personal fields."""
    from backend.app.models.stock_issue import NpBooking, StockIssue

    fields = []
    for days in WINDOW_DAYS.values():
        inside = StockIssue.created_at >= now - timedelta(days=days)
        cost = case((inside, NpBooking.sender_kopecks))
        fields.extend((func.count(case((inside, 1))), func.count(cost), func.sum(cost)))
    values = (
        await db.execute(
            select(*fields)
            .select_from(NpBooking)
            .join(StockIssue, StockIssue.id == NpBooking.issue_id)
            .where(
                StockIssue.created_at >= now - timedelta(days=max(WINDOW_DAYS.values())),
                StockIssue.created_at <= now,
                NpBooking.waybill.is_not(None),
                NpBooking.waybill == StockIssue.waybill,
            )
        )
    ).one()
    for index, window in enumerate(WINDOW_DAYS):
        count, known, total = values[3 * index : 3 * index + 3]
        emit("shipping_window_dispatches", "Verified Nova Poshta dispatches by dispatch date", count, window=window)
        emit(
            "shipping_window_unknown_expense",
            "Dispatches missing a confirmed sender expense",
            count - known,
            window=window,
        )
        emit(
            "shipping_window_sender_expense_uah",
            "Known sender expense in UAH for the dispatch window",
            float("nan") if count and not known else (total or 0) / 100,
            window=window,
        )


async def collect_production_metrics(db, emit, manager, *, now=None):
    """Use the caller's read session and existing readers; never flush or commit."""
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    with db.no_autoflush:
        await stock_metrics(db, emit)
        await usage_metrics(db, emit, now)
        await print_cost_metrics(db, emit, now)
        await print_loss_metrics(db, emit, now)
        await queue_metrics(db, emit, manager, now)
        await order_metrics_snapshot(db, emit)
        await parcel_metrics(db, emit, now)
    emit(
        "production_snapshot_timestamp_seconds",
        "UTC collection time for production accounting snapshots; individual telemetry has its own age",
        now.replace(tzinfo=timezone.utc).timestamp(),
    )
