from collections import defaultdict
from datetime import date, datetime, timedelta, timezone, tzinfo

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.printer_scope import where as printer_scope_where
from backend.app.core.timezones import day_bounds, server_timezone
from backend.app.models.archive import PrintArchive
from backend.app.models.printer import Printer
from backend.app.services import archive_listing
from backend.app.services.statistics import outcomes

# Quality failures only — the printer detected a fault. stopped/cancelled/
# skipped are user/queue interruptions, not failures, so they're excluded from
# the failure rate, the by-reason/filament/printer breakdowns, and the trend
# (#1390); so is a dispatch error, the attempt to START a print (post-rebuild
# D-R7). Total Prints still counts both; they surface in their own buckets.
# ``outcomes.physical_failure()`` is the one predicate.
FAILED_STATUSES = list(outcomes.FAILED_STATUSES)


class FailureAnalysisService:
    """Service for analyzing print failure patterns."""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def analyze_failures(
        self,
        days: int | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        printer_id: int | None = None,
        project_id: int | None = None,
        created_by_id: int | None = None,
        tz: tzinfo | None = None,
        printer_scope: frozenset[int] | None = None,
    ) -> dict:
        """Analyze failure patterns across archives.

        Args:
            days: Number of days to analyze (fallback when no date range)
            date_from: Start date filter (inclusive)
            date_to: End date filter (inclusive)
            printer_id: Optional filter by printer
            project_id: Optional filter by project

        Returns:
            Dictionary with failure analysis results
        """
        # Build base query - separate date vs non-date filters for trend reuse.
        # Exclude "archived" (uploaded but never printed) and trashed rows
        # (deleted_at) — same base as /archives/stats so the Success Rate and
        # Failure Analysis widgets count the exact same population.
        # A calibration print's row is not an archive entry (``archive_listing``).
        base_filter = [
            PrintArchive.status != "archived",
            PrintArchive.deleted_at.is_(None),
            archive_listing.listed_archive_clause(),
        ]
        non_date_filter = list(base_filter)
        all_time = False
        if date_from or date_to:
            # Caller's day boundaries. `tz` is the browser's timezone when the
            # request came from the UI, the deployment's otherwise — a date
            # picker is filled in against the clock on the wall, not UTC.
            day_tz = tz or server_timezone()
            dt_from = day_bounds(date_from, day_tz)[0] if date_from else None
            dt_to = day_bounds(date_to, day_tz)[1] if date_to else None
            if dt_from is not None:
                base_filter.append(PrintArchive.created_at >= dt_from)
            if dt_to is not None:
                base_filter.append(PrintArchive.created_at < dt_to)
            # Compute effective span for trend
            range_start = dt_from if date_from else datetime.now(timezone.utc) - timedelta(days=365)
            range_end = dt_to if date_to else datetime.now(timezone.utc)
            effective_days = max((range_end - range_start).days, 1)
        elif days is not None:
            effective_days = days
            cutoff_date = datetime.now(timezone.utc) - timedelta(days=effective_days)
            base_filter.append(PrintArchive.created_at >= cutoff_date)
        else:
            # "All time" — no created_at cutoff, mirroring /archives/stats when
            # no timeframe is selected. effective_days (trend span) is derived
            # from the oldest matching archive below, once all filters are set.
            all_time = True
            effective_days = 30
        if printer_id:
            non_date_filter.append(PrintArchive.printer_id == printer_id)
        if project_id:
            non_date_filter.append(PrintArchive.project_id == project_id)
        # Ownership scoping (security #2) — restrict to the caller's own runs
        # when they hold archives:read_own but not archives:read_all. Added to
        # non_date_filter so every sub-query (totals, by-reason, trend) inherits it.
        if created_by_id is not None:
            non_date_filter.append(PrintArchive.created_by_id == created_by_id)
        # N62: the prints of the printers the caller reaches, and those bound to no printer.
        if (in_scope := printer_scope_where(printer_scope, PrintArchive.printer_id)) is not None:
            non_date_filter.append(in_scope)
        base_filter.extend(non_date_filter)

        if all_time:
            oldest_result = await self.db.execute(select(func.min(PrintArchive.created_at)).where(and_(*base_filter)))
            oldest = oldest_result.scalar()
            if oldest:
                # SQLite returns naive datetimes — assume UTC so the subtraction
                # against an aware "now" doesn't raise.
                if oldest.tzinfo is None:
                    oldest = oldest.replace(tzinfo=timezone.utc)
                effective_days = max((datetime.now(timezone.utc) - oldest).days, 1)

        # Total counts
        total_result = await self.db.execute(select(func.count(PrintArchive.id)).where(and_(*base_filter)))
        total_prints = total_result.scalar() or 0

        successful_result = await self.db.execute(
            select(func.count(PrintArchive.id)).where(and_(*base_filter, PrintArchive.status == "completed"))
        )
        successful_prints = successful_result.scalar() or 0

        failed_result = await self.db.execute(
            select(func.count(PrintArchive.id)).where(and_(*base_filter, outcomes.physical_failure()))
        )
        failed_prints = failed_result.scalar() or 0

        dispatch_result = await self.db.execute(
            select(func.count(PrintArchive.id)).where(and_(*base_filter, outcomes.dispatch_failure()))
        )
        dispatch_failed_prints = dispatch_result.scalar() or 0

        # Failure rate divides by quality-outcome prints only — a cancelled or
        # skipped print is neither a success nor a failure of the printer, so
        # including it in the denominator silently lowered the displayed rate
        # whenever the user stopped jobs (#1390). Total Prints (the absolute
        # count incl. cancelled) is still returned separately for the caption.
        failure_rate = outcomes.failure_rate(successful_prints, failed_prints)

        # Failures by reason
        reason_result = await self.db.execute(
            select(
                PrintArchive.failure_reason,
                func.count(PrintArchive.id).label("count"),
            )
            .where(and_(*base_filter, outcomes.physical_failure()))
            .group_by(PrintArchive.failure_reason)
            .order_by(func.count(PrintArchive.id).desc())
        )
        failures_by_reason = {(row[0] or "Unknown"): row[1] for row in reason_result.fetchall()}

        # Failures by filament type
        filament_result = await self.db.execute(
            select(
                PrintArchive.filament_type,
                func.count(PrintArchive.id).label("count"),
            )
            .where(and_(*base_filter, outcomes.physical_failure()))
            .group_by(PrintArchive.filament_type)
            .order_by(func.count(PrintArchive.id).desc())
        )
        failures_by_filament = {(row[0] or "Unknown"): row[1] for row in filament_result.fetchall()}

        # Failures by printer
        printer_result = await self.db.execute(
            select(
                PrintArchive.printer_id,
                func.count(PrintArchive.id).label("count"),
            )
            .where(and_(*base_filter, outcomes.physical_failure(), PrintArchive.printer_id.isnot(None)))
            .group_by(PrintArchive.printer_id)
            .order_by(func.count(PrintArchive.id).desc())
        )
        failures_by_printer_id = {row[0]: row[1] for row in printer_result.fetchall()}

        # Get printer names
        if failures_by_printer_id:
            printers_result = await self.db.execute(
                select(Printer.id, Printer.name).where(Printer.id.in_(failures_by_printer_id.keys()))
            )
            printer_names = {row[0]: row[1] for row in printers_result.fetchall()}
            failures_by_printer = {
                printer_names.get(pid, f"Printer {pid}"): count for pid, count in failures_by_printer_id.items()
            }
        else:
            failures_by_printer = {}

        # Failures by hour of day
        failed_archives_result = await self.db.execute(
            select(PrintArchive.started_at).where(
                and_(
                    *base_filter,
                    outcomes.physical_failure(),
                    PrintArchive.started_at.isnot(None),
                )
            )
        )
        failures_by_hour = defaultdict(int)
        for (started_at,) in failed_archives_result.fetchall():
            if started_at:
                hour = started_at.hour
                failures_by_hour[hour] += 1
        # Convert to dict with all 24 hours
        failures_by_hour_complete = {h: failures_by_hour.get(h, 0) for h in range(24)}

        # Recent failures
        recent_result = await self.db.execute(
            select(PrintArchive)
            .where(and_(*base_filter, outcomes.physical_failure()))
            .order_by(PrintArchive.created_at.desc())
            .limit(10)
        )
        recent_failures = [
            {
                "id": a.id,
                "print_name": a.print_name or a.filename,
                "failure_reason": a.failure_reason,
                "filament_type": a.filament_type,
                "printer_id": a.printer_id,
                "created_at": a.created_at.isoformat() if a.created_at else None,
            }
            for a in recent_result.scalars().all()
        ]

        # Failure rate trend (by week)
        trend_data = []
        num_weeks = max(effective_days // 7, 1)
        for i in range(num_weeks):
            week_end = datetime.now(timezone.utc) - timedelta(weeks=i)
            week_start = week_end - timedelta(weeks=1)

            week_filter = [
                PrintArchive.created_at >= week_start,
                PrintArchive.created_at < week_end,
                *non_date_filter,
            ]

            week_total = await self.db.execute(select(func.count(PrintArchive.id)).where(and_(*week_filter)))
            week_successful = await self.db.execute(
                select(func.count(PrintArchive.id)).where(and_(*week_filter, PrintArchive.status == "completed"))
            )
            week_failed = await self.db.execute(
                select(func.count(PrintArchive.id)).where(and_(*week_filter, outcomes.physical_failure()))
            )

            total = week_total.scalar() or 0
            successful = week_successful.scalar() or 0
            failed = week_failed.scalar() or 0
            # Same quality-outcome denominator as the headline rate (#1390).
            rate = outcomes.failure_rate(successful, failed)

            trend_data.append(
                {
                    "week_start": week_start.date().isoformat(),
                    "total_prints": total,
                    "failed_prints": failed,
                    "failure_rate": round(rate, 1),
                }
            )

        trend_data.reverse()  # Oldest first

        return {
            "period_days": effective_days,
            "total_prints": total_prints,
            "failed_prints": failed_prints,
            # «Dispatch errors»: counted in Total Prints, never in the failure rate.
            "dispatch_failed_prints": dispatch_failed_prints,
            "failure_rate": round(failure_rate, 1),
            "failures_by_reason": failures_by_reason,
            "failures_by_filament": failures_by_filament,
            "failures_by_printer": failures_by_printer,
            "failures_by_hour": failures_by_hour_complete,
            "recent_failures": recent_failures,
            "trend": trend_data,
        }
