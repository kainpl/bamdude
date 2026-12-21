"""The archive list's WHERE and ORDER BY — built in one place.

The list (``ArchiveService.list_archives``) and the archive export both ask
this module, so the exported file can never hold something the list does not
show for the same filters, and in the same order.

The function never reads a request: who may see what (owner, printer scope)
and the caller's time zone are explicit arguments, so a door with no gate of
its own (the export's one-time download link) cannot forget them.

Time collections are cut in the caller's zone, as the Stats page cuts its
presets: «This week» from local Monday 00:00, «This month» from local 1st
00:00, «Last 24 hours» rolling. They used to be cut at UTC midnight, so east
of UTC a new month opened hours late.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone, tzinfo

from sqlalchemy import ColumnElement, and_, func, or_, select

from backend.app.core.printer_scope import where as printer_scope_where
from backend.app.core.timezones import day_bounds
from backend.app.models.archive import PrintArchive
from backend.app.models.printer import Printer
from backend.app.services import archive_listing
from backend.app.services.archive_total_cost import TOTAL_COST_SQL

# What the list's «Failed» collection shows and «Hide failed» hides: every print
# that ended without succeeding — the set the frontend's ``isFailureStatus``
# (utils/archiveStatus.ts) paints red. A LIST filter only: the statistics keep
# their own classes (``services/statistics/outcomes``) and are not widened here.
LIST_FAILURE_STATUSES = ("failed", "aborted", "cancelled", "stopped")

# Sorts over what the print actually consumed. Kept as a table rather than an
# if/elif chain — one place to add a column.
#
# ⚠️ ``actual_time_seconds``, not ``print_time_seconds``: the first is what the
# print really took, the second is the slicer's estimate. Sorting a farm's
# history by "longest print" should answer with reality.
#
# «cost» is the print's whole known cost — the one figure the list shows
# (``archive_total_cost``), not the filament column alone.
_MEASURED_SORTS: dict[str, tuple[object, str]] = {
    "cost-desc": (TOTAL_COST_SQL, "desc"),
    "cost-asc": (TOTAL_COST_SQL, "asc"),
    "energy-desc": (PrintArchive.energy_kwh, "desc"),
    "energy-asc": (PrintArchive.energy_kwh, "asc"),
    "filament-desc": (PrintArchive.filament_used_grams, "desc"),
    "filament-asc": (PrintArchive.filament_used_grams, "asc"),
    "duration-desc": (PrintArchive.actual_time_seconds, "desc"),
    "duration-asc": (PrintArchive.actual_time_seconds, "asc"),
}


@dataclass(frozen=True)
class ArchiveListFilters:
    """What a person filtered the archive list by — the list's own query parameters."""

    printer_id: int | None = None
    project_id: int | None = None
    library_file_id: int | None = None
    date_from: date | None = None
    date_to: date | None = None
    search: str | None = None
    collection: str | None = None
    material: str | None = None
    colors: tuple[str, ...] = ()
    color_mode: str = "or"
    favorites_only: bool = False
    hide_failed: bool = False
    hide_duplicates: bool = False
    tag: str | None = None
    outcome: str | None = None


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _collection_start(collection: str, now: datetime, tz: tzinfo) -> datetime | None:
    """Where a time collection begins: rolling 24 h, or the local week's Monday / month's 1st at 00:00."""
    if collection == "recent":
        return now - timedelta(hours=24)
    local_today = now.astimezone(tz).date()
    if collection == "this-week":
        return day_bounds(local_today - timedelta(days=local_today.weekday()), tz)[0]
    if collection == "this-month":
        return day_bounds(local_today.replace(day=1), tz)[0]
    return None


def archive_list_where(
    f: ArchiveListFilters,
    *,
    visible_to_user_id: int | None,
    printer_scope: frozenset[int] | None,
    tz: tzinfo,
    now: datetime | None = None,
) -> list[ColumnElement[bool]]:
    """The archive list's WHERE clauses for ``f``.

    ``visible_to_user_id`` keeps one owner's prints (``archives:read_own``);
    ``printer_scope`` keeps the prints of the printers the caller reaches and
    those bound to no printer (N62); ``tz`` is the zone calendar days and time
    collections are cut in; ``now`` (aware) exists for tests.
    """
    now = now if now is not None else _utcnow()

    # Trashed archives never appear in the main listing — they live in
    # the archive trash bin until restored or hard-deleted by the sweeper.
    # A calibration print's row is not an archive entry (``archive_listing``).
    filters: list[ColumnElement[bool]] = [PrintArchive.deleted_at.is_(None), archive_listing.listed_archive_clause()]

    # Ownership scoping (security #2) — only the caller's own runs.
    if visible_to_user_id is not None:
        filters.append(PrintArchive.created_by_id == visible_to_user_id)
    in_scope = printer_scope_where(printer_scope, PrintArchive.printer_id)
    if in_scope is not None:
        filters.append(in_scope)

    if f.printer_id:
        filters.append(PrintArchive.printer_id == f.printer_id)
    if f.project_id:
        filters.append(PrintArchive.project_id == f.project_id)
    # Library-file filter — every print dispatched from one library file.
    # background_dispatch stamps PrintArchive.library_file_id at dispatch
    # time; external/manual prints have it NULL and never match.
    if f.library_file_id:
        filters.append(PrintArchive.library_file_id == f.library_file_id)

    # Date range: calendar days in ``tz``, the end day inclusive.
    if f.date_from:
        filters.append(PrintArchive.created_at >= day_bounds(f.date_from, tz)[0])
    if f.date_to:
        # Exclusive start of the following day: the whole end day is in.
        filters.append(PrintArchive.created_at < day_bounds(f.date_to, tz)[1])

    if f.outcome == "unchecked":
        from backend.app.services import archive_outcome

        filters.append(archive_outcome.unchecked_clause())

    # Search (LIKE on print_name and filename)
    if f.search and f.search.strip():
        search_term = f"%{f.search.strip()}%"
        filters.append(
            or_(
                PrintArchive.print_name.ilike(search_term),
                PrintArchive.filename.ilike(search_term),
            )
        )

    # Collection presets
    if f.collection:
        start = _collection_start(f.collection, now, tz)
        if start is not None:
            filters.append(PrintArchive.created_at >= start)
        elif f.collection == "favorites":
            filters.append(PrintArchive.is_favorite == True)  # noqa: E712
        elif f.collection == "printed":
            # Any final-status archive — covers a print attempt regardless
            # of outcome. The narrower Failed collection covers the
            # failure subset.
            filters.append(PrintArchive.status.in_(["completed", "failed", "aborted", "cancelled", "stopped"]))
        elif f.collection == "failed":
            filters.append(PrintArchive.status.in_(LIST_FAILURE_STATUSES))
        elif f.collection == "duplicates":
            # Source files that appear more than once, keyed on the same
            # effective_hash = COALESCE(source_content_hash, content_hash) —
            # with the same trashed/NULL guards — as the duplicate badge
            # (get_duplicate_hashes_and_names) and hide_duplicates, so all
            # three agree. content_hash alone missed reprints whose applied
            # patches differ (same source file, different FTP'd bytes).
            eff_hash = func.coalesce(PrintArchive.source_content_hash, PrintArchive.content_hash)
            dup_hashes = (
                select(eff_hash)
                .where(
                    PrintArchive.content_hash.isnot(None),
                    PrintArchive.deleted_at.is_(None),
                    *([in_scope] if in_scope is not None else []),
                )
                .group_by(eff_hash)
                .having(func.count(PrintArchive.id) > 1)
                .scalar_subquery()
            )
            filters.append(eff_hash.in_(dup_hashes))

    # Material filter (comma-separated field)
    if f.material:
        filters.append(PrintArchive.filament_type.ilike(f"%{f.material}%"))

    # Color filter (comma-separated field, OR/AND mode)
    if f.colors:
        color_conditions = [PrintArchive.filament_color.ilike(f"%{c}%") for c in f.colors]
        if f.color_mode == "and":
            filters.append(and_(*color_conditions))  # All must match
        else:
            filters.append(or_(*color_conditions))  # Any must match

    # Favorites toggle
    if f.favorites_only:
        filters.append(PrintArchive.is_favorite == True)  # noqa: E712

    # Hide failed (inverse of the Failed collection — keep the status sets in sync)
    if f.hide_failed:
        filters.append(PrintArchive.status.notin_(LIST_FAILURE_STATUSES))

    # Tag filter (comma-separated field)
    if f.tag:
        filters.append(PrintArchive.tags.ilike(f"%{f.tag}%"))

    # Hide duplicates: collapse reprints of the same *source* file to one row.
    if f.hide_duplicates:
        # A duplicate is a reprint of the same source 3MF, so we key on the
        # chain-root hash effective_hash = COALESCE(source_content_hash,
        # content_hash) — the SAME key the duplicate badge groups on
        # (get_duplicate_hashes_and_names). content_hash is the *patched,
        # FTP'd* bytes and differs per applied-patch outcome (e.g.
        # mesh_mode_fast_check patched on one printer but not another), so
        # keying on it left genuine reprints un-collapsed — that was the bug.
        #
        # The "first per hash" subquery must apply the SAME filters as the
        # outer query (printer, collection, date, non-trashed, …). Keying it
        # globally lets the kept min-id row sit OUTSIDE an active filter — a
        # copy on another printer, or a trashed copy — so `id IN (…)` then
        # matches nothing in the filtered view and every visible copy is
        # wrongly hidden (e.g. printer_id=1 returns zero rows though printer 1
        # has the file).
        #
        # effective_hash can legitimately be NULL — fallback archives created
        # before the 3MF is downloaded, and re-sliced archives, carry neither
        # hash — so those rows are never collapsed (always kept).
        eff_hash = func.coalesce(PrintArchive.source_content_hash, PrintArchive.content_hash)
        first_per_hash = (
            select(func.min(PrintArchive.id))
            .select_from(PrintArchive)
            .where(*filters, eff_hash.isnot(None))
            .group_by(eff_hash)
            .scalar_subquery()
        )
        filters.append(
            or_(
                eff_hash.is_(None),
                PrintArchive.id.in_(first_per_hash),
            )
        )

    return filters


def archive_list_order(sort_by: str) -> list[ColumnElement]:
    """The archive list's ORDER BY for ``sort_by``; an unknown key is ``date-desc``."""
    order_clause = PrintArchive.created_at.desc()  # default
    if sort_by == "date-asc":
        order_clause = PrintArchive.created_at.asc()
    elif sort_by == "name-asc":
        order_clause = func.coalesce(PrintArchive.print_name, PrintArchive.filename).asc()
    elif sort_by == "name-desc":
        order_clause = func.coalesce(PrintArchive.print_name, PrintArchive.filename).desc()
    elif sort_by == "size-desc":
        order_clause = PrintArchive.file_size.desc()
    elif sort_by == "size-asc":
        order_clause = PrintArchive.file_size.asc()
    elif sort_by in _MEASURED_SORTS:
        # What the print actually cost: money, energy, filament, time.
        #
        # ⚠️ **Empty values are held LAST in BOTH directions.** These columns
        # are routinely NULL — an external print has no cost, a printer with
        # no smart plug has no energy, a running print has no duration — and
        # the two backends disagree about where NULL sorts: PostgreSQL puts
        # it high, SQLite low. Left alone, the same click would open on a
        # screenful of blanks on one backend and on data on the other.
        # ``is_(None)`` as the leading key expresses that in plain SQL,
        # which both dialects order identically (False < True).
        column, direction = _MEASURED_SORTS[sort_by]
        order_clause = column.is_(None), (column.asc() if direction == "asc" else column.desc())
    elif sort_by in ("printer-asc", "printer-desc"):
        # A correlated subquery rather than a join: an archive can have no
        # printer at all (an external print, or one whose printer was
        # deleted), and an inner join would drop those rows from a list that
        # is only being re-ordered. COALESCE rather than a NULLS clause,
        # whose support differs between our two backends — and it falls back
        # to the same value the row DISPLAYS (`sliced_for_model`), so the
        # order matches the column on screen instead of an id nobody sees.
        printer_name = select(Printer.name).where(Printer.id == PrintArchive.printer_id).scalar_subquery()
        printer_sort = func.coalesce(printer_name, PrintArchive.sliced_for_model, "")
        order_clause = printer_sort.asc() if sort_by == "printer-asc" else printer_sort.desc()

    # ⚠️ **A stable tiebreak, and it is load-bearing because the list PAGES.**
    # Rows sharing a sort key have no defined order between two queries, so
    # paging a low-cardinality sort — by printer across a farm of twelve, or by
    # a cost every failed print left NULL — could repeat one archive on page 2
    # and skip another entirely. ``id`` is unique and never NULL, so it always
    # orders the ties. The export reads the same order.
    order_clauses = list(order_clause) if isinstance(order_clause, tuple) else [order_clause]
    order_clauses.append(PrintArchive.id.desc())
    return order_clauses
