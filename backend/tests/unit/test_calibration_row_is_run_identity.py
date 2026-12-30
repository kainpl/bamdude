"""A calibration row is the run's identity, not an archive entry — the guards.

Vault ``60-specs/calibration-print-not-an-archive-entry-spec`` (agreed r4), invariant
``docs/development/invariants/archive.md`` › "A calibration row is the run's identity, not an
archive entry". A calibration print BamDude sends keeps its ``print_archives`` row for the print
machinery, but no reader that shows or counts the archive to a person sees it. The rule lives in
``services/archive_listing.py``; these scans keep a new reader from forgetting it:

1. nobody but ``archive_listing`` reads ``PrintArchive.is_calibration`` (the writer passes it as a
   keyword; ``PrintQueueItem.is_calibration`` is the queue row's own column and not this rule);
2. every function that reads ``print_archives`` asks the rule — itself or through a helper that
   asks — or is named below with the reason it may see a calibration row;
3. every route with an ``{archive_id}`` in its path asks the rule before it answers.
"""

from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
LISTING = "services/archive_listing.py"

# The names that ask the rule: ``archive_listing``'s own, and the helpers that ask it for their callers
# (each one is checked to ask, below — a helper that stopped asking would vouch for nobody).
LISTING_NAMES = frozenset(
    {
        "listed_archive_clause",
        "unlisted_column",
        "is_listed",
        "run_is_listed",
        "printer_run_is_listed",
        "run_talks",
        "calibration_archive_ids",
    }
)
DELEGATES: dict[str, str] = {
    "_ensure_archive_visible": "api/routes/archives.py",
    "ensure_may_print_from_archive": "api/routes/archives.py",
    "_archive_slice_source": "api/routes/archives.py",
    "unchecked_clause": "services/archive_outcome.py",
    "live_archive_conditions": "services/order_queue.py",
    "counted": "services/statistics/outcomes.py",
    "base_filters": "services/statistics/aggregate.py",
}
ASKS = LISTING_NAMES | DELEGATES.keys()

RUN = "the run's machinery (start, binding, dispatch, completion, reconciliation, recovery): it addresses the run by its row"
LIVE = "the live print on the printer card and the bot (cover, objects, projection): a calibration run is shown live, as Bambu Studio's is"
ACCOUNTING = "filament, energy and cost accounting: a calibration print's filament is charged"
FILES = "the row's files and the references to them (write, attach, delete, cleanup, retention, restore)"
QUEUE = "a queue row's source and its return: the calibration queue row is machinery"
GATED = "reached only through a door that asked the rule first, or given the caller's filters"
TRASH = "the trash holds only rows a person deleted, and the delete door refuses a calibration row"
NO_ORDER = "orders and the AutoQueue: a calibration print belongs to no order and never comes from the AutoQueue"
SUPPORT = "the support bundle keeps calibration rows (owner's decision, spec r4)"
PRUNE = "the calibration 3MF prune: it reads calibration rows by design"
LIST = (
    "the archive list and its export: filtered by services/archive_list_query.archive_list_where, which asks the rule"
)

ALLOWED: dict[str, str] = {
    # api/routes
    "api/routes/archive_purge.py::list_archive_trash": TRASH,
    "api/routes/archive_purge.py::_load_trashed_archive": TRASH,
    "api/routes/archive_purge.py::empty_archive_trash": TRASH,
    "api/routes/archives.py::_lock_exit_orders": NO_ORDER,
    "api/routes/archives.py::backfill_content_hashes": FILES,
    "api/routes/archives.py::slice_archive._run": GATED,
    "api/routes/auto_queue.py::auto_queue_stats": NO_ORDER,
    "api/routes/makerworld.py::redownload_import": FILES,
    "api/routes/media_downloads.py::_still_shown": GATED,
    "api/routes/media_downloads.py::_still_shown.check": GATED,
    "api/routes/print_queue.py::_stop_unbound_attempt": RUN,
    "api/routes/printers.py::_delete_printer_rows": FILES,
    "api/routes/printers.py::_delete_printer_queue_rows": FILES,
    "api/routes/printers.py::resolve_current_archive_id": RUN,
    "api/routes/printers.py::get_printer_cover": LIVE,
    "api/routes/printers.py::_JobNames.of": LIVE,
    "api/routes/printers.py::debug_simulate_print_complete": RUN,
    "api/routes/printers.py::get_printable_objects": LIVE,
    "api/routes/projects.py::_delete_project_in_lanes": NO_ORDER,
    "api/routes/smart_plugs.py::_void_inflight_energy": ACCOUNTING,
    "api/routes/statistics.py::recalculate_all_costs": ACCOUNTING,
    "api/routes/support.py::_build_support_info": SUPPORT,
    "core/api_key_scope.py::_archives": GATED,
    # main
    "main.py::on_print_start": RUN,
    "main.py::_capture_timelapse_baseline_at_start": RUN,
    "main.py::_capture_finish_photo_from_timelapse": RUN,
    "main.py::_download_for_adopted_print": RUN,
    "main.py::_recover_running_print": RUN,
    "main.py::_completion_conflicts_with_active_queue": RUN,
    "main.py::_hold_for_owed_swap": RUN,
    "main.py::_on_print_complete_impl._cleanup_printer_after_print": RUN,
    "main.py::_on_print_complete_impl._background_finish_photo": RUN,
    "main.py::_on_print_complete_impl._background_notifications": RUN,
    "main.py::_on_print_complete_impl._background_layer_timelapse": RUN,
    # the archive's own services
    "services/archive.py::_attach_output_is_durably_referenced": FILES,
    "services/archive.py::ArchiveService.archive_print": FILES,
    "services/archive.py::ArchiveService._attach_3mf_to_archive_locked": FILES,
    "services/archive.py::ArchiveService.get_archive": GATED,
    "services/archive.py::ArchiveService.list_archives": LIST,
    "services/archive.py::ArchiveService._delete_archive_locked": FILES,
    "services/archive.py::ArchiveService._delete_archive_locked.remove": FILES,
    "services/archive.py::ArchiveService.cleanup_archive_removal": FILES,
    "services/archive.py::_convert_timelapse_to_mp4_owned": FILES,
    "services/archive_cleanup_service.py::ArchiveCleanupService._plan_groups": FILES,
    "services/archive_comparison.py::ArchiveComparisonService.compare_archives": GATED,
    "services/archive_download_retry.py::ArchiveDownloadRetryService.start": RUN,
    "services/archive_download_retry.py::ArchiveDownloadRetryService.retry_printer_archives": RUN,
    "services/archive_download_retry.py::ArchiveDownloadRetryService._do_retry": RUN,
    "services/archive_download_retry.py::ArchiveDownloadRetryService._attach": RUN,
    "services/archive_download_retry.py::ArchiveDownloadRetryService.attach_given_file": RUN,
    "services/archive_media.py::_still_shown_elsewhere": FILES,
    "services/archive_parts.py::refresh_archive_parts": FILES,
    "services/archive_purge.py::ArchivePurgeService.empty_trash": TRASH,
    "services/archive_purge.py::ArchivePurgeService._sweep": TRASH,
    "services/archive_write_scope.py::fresh_parts": RUN,
    "services/archive_write_scope.py::load_active_archive_for_write": RUN,
    "services/archive_write_scope.py::lock_order_prints": RUN,
    "services/archive_write_scope.py::lock_prints": RUN,
    "services/calibration_archive_prune.py::session_ended": PRUNE,
    "services/calibration_archive_prune.py::_remove_if_unreferenced": PRUNE,
    "services/calibration_service.py::reconcile_session_status": RUN,
    "services/finish_photo_store.py::photos_dir_at_write": FILES,
    "services/finish_photo_store.py::discard": FILES,
    "services/finish_photo_store.py::settle_uncertain": FILES,
    "services/git_restore_identity.py::candidates": FILES,
    "services/git_restore_identity.py::usage_basis": ACCOUNTING,
    "services/library_delete_cleanup.py::_remove_version_bytes": FILES,
    "services/library_delete_scope.py::footprint": FILES,
    "services/library_trash.py::LibraryTrashService._active_archive_refs": FILES,
    "services/publication_authority.py::original_source_access": FILES,
    "services/publication_authority.py::original_source_access.check": FILES,
    "services/queue_source_release.py::independent_archive_bytes": FILES,
    "services/user_content_delete.py::plan": FILES,
    "services/user_content_delete.py::_keep_checks": FILES,
    "services/user_content_delete.py::delete_content": FILES,
    # the run
    "services/background_dispatch.py::_original_identities": RUN,
    "services/background_dispatch.py::_keep_nozzle_plan": RUN,
    "services/dispatch_phase.py::advance": RUN,
    # A wait names the print it paused, a calibration run's too: its pause counts like any (spec downtime-waits §11.2).
    "services/downtime_waits.py::open_wait": RUN,
    "services/filament_deferred.py::abort_execution_archive": RUN,
    "services/filament_deferred.py::swap_start_may_have_run": RUN,
    "services/filament_deferred.py::defer_claim": RUN,
    "services/first_layer_announcement.py::claim": RUN,
    "services/interrupted_dispatch.py::_settle": RUN,
    "services/macro_trigger.py::_selected_macro_ids": RUN,
    "services/macro_trigger.py::fire_layer_macros": RUN,
    "services/notification_service.py::NotificationService._with_archive_identity": GATED,
    "services/plate_answers.py::answer_plate_run": RUN,
    "services/plate_hold.py::_refuse_a_legacy_row_with_no_file": RUN,
    "services/plate_hold.py::waiting_archive": RUN,
    "services/print_claims.py::observe_claim": RUN,
    "services/print_execution.py::decide_start": RUN,
    "services/print_execution.py::_check_candidates": RUN,
    "services/print_execution.py::recheck_start": RUN,
    "services/print_execution.py::_publish_start_locked": RUN,
    "services/print_reconciliation.py::_reconcile_complete_archive": RUN,
    "services/print_reconciliation.py::_recover_checkpoint_locked": RUN,
    "services/print_reconciliation.py::_reconcile": RUN,
    "services/print_reconciliation.py::_repair_terminal_queue_items": RUN,
    "services/print_reconciliation.py::_still_the_row_this_sweep_closed": RUN,
    "services/print_reconciliation.py::_stranded_swaps": RUN,
    "services/print_reconciliation.py::_resolve_pending_swaps": RUN,
    "services/print_reconciliation.py::_resolve_pending_swaps.resolve": RUN,
    "services/print_reconciliation.py::_another_run_active": RUN,
    "services/print_reconciliation.py::_swap_record_hold": RUN,
    "services/print_reconciliation.py::_load_objects_for_a_print_already_running": RUN,
    "services/print_reconciliation.py::release_interrupted_dispatch_claims": RUN,
    "services/print_scheduler.py::PrintScheduler._get_job_name": RUN,
    "services/print_scheduler.py::PrintScheduler._cancel_item": RUN,
    "services/print_scheduler.py::PrintScheduler._fail_attempt": RUN,
    "services/print_scheduler.py::PrintScheduler._start_print": RUN,
    "services/print_scheduler.py::PrintScheduler._dispatch_queued_attempt": RUN,
    "services/print_state_recovery_store.py::read_facts": RUN,
    "services/print_state_recovery_store.py::list_issues_page": RUN,
    "services/printer_file_guard.py::release_own_unacknowledged": RUN,
    "services/printer_file_reuse.py::_own_archive": RUN,
    "services/printer_manager.py::PrinterManager.arm_awaiting_plate_clear": RUN,
    "services/queue_batch.py::direct_print_capture_plan": RUN,
    "services/queue_batch.py::claim_printer_for_direct_print": RUN,
    "services/queue_batch.py::claim_printer_for_direct_print.build": RUN,
    "services/queue_batch.py::enqueue_batch_copies": GATED,
    "services/queue_batch.py::enqueue_batch_copies.attach": GATED,
    "services/auto_queue_scheduler.py::AutoQueueScheduler._job_name": NO_ORDER,
    "services/telegram_handlers/common.py::queue_item_names": QUEUE,
    "services/telegram_handlers/skip_objects_scene.py::_plate_picture": LIVE,
    "services/usage_projection.py::compute_usage_projection": LIVE,
    "services/queue_virtual.py::build_virtual_current_prints": QUEUE,
    # the queue row's source and its return
    "services/auto_queue_return.py::_locked_rows": NO_ORDER,
    "services/auto_queue_return.py::_precheck_return": NO_ORDER,
    "services/auto_queue_return.py::return_ready": NO_ORDER,
    "services/auto_queue_unsent_return.py::_build_return": NO_ORDER,
    "services/connector_submissions.py::observations": NO_ORDER,
    "services/export.py::write_archive_export": LIST,
    "services/filament_intake.py::item_source": QUEUE,
    "services/filament_intake.py::_legacy_swap_fact": QUEUE,
    "services/filament_needs.py::queued_needs_of": QUEUE,
    "services/order_auto_eject.py::capture": NO_ORDER,
    "services/order_auto_eject.py::automatic_predecessor": NO_ORDER,
    "services/order_auto_eject.py::dispatch_check": NO_ORDER,
    "services/order_resources.py::pending": NO_ORDER,
    "services/print_pieces.py::keep_used": NO_ORDER,
    "services/telegram_handlers/defects.py::_load": GATED,
    "services/telegram_handlers/defects.py::_finish": GATED,
    # accounting
    "services/library_usage.py::_increment_locked": ACCOUNTING,
    "services/print_usage_journal.py::active_tail_archive": ACCOUNTING,
    "services/print_usage_journal.py::tail_archive": ACCOUNTING,
    "services/print_usage_journal.py::active_archive_id": ACCOUNTING,
    "services/print_usage_journal.py::prune_finished": ACCOUNTING,
    "services/printed_weight.py::settle_stopped_print": ACCOUNTING,
    "services/spoolman_source_changes.py::protected_print_exists": ACCOUNTING,
    "services/spoolman_tracking.py::_apply_spool_charges_to_archive": ACCOUNTING,
    "services/spoolman_tracking.py::_apply_spool_colors_to_archive": ACCOUNTING,
    "services/spoolman_tracking.py::_apply_spool_types_to_archive": ACCOUNTING,
    "services/spoolman_tracking.py::_start_snapshot": ACCOUNTING,
    "services/spoolman_usage_history.py::record_print": ACCOUNTING,
    "services/statistics/aggregate.py::_by_printer": GATED,
    "services/usage_reprice.py::_estimate_shares": ACCOUNTING,
    "services/usage_reprice.py::reprice": ACCOUNTING,
    "services/usage_tracker.py::_lock_usage_archive": ACCOUNTING,
    "services/usage_tracker.py::_on_print_complete": ACCOUNTING,
    "services/usage_tracker.py::_track_from_3mf": ACCOUNTING,
    # A calibration run wears the printer, its accessories and its parts like any run (spec equipment-wear §5).
    "services/spare_parts_stock.py::_unwritten_hours": ACCOUNTING,
    "services/wear_cost.py::write_missed_rows": ACCOUNTING,
    "services/wear_cost.py::write_rows": ACCOUNTING,
    "services/wear_cost.py::write_rows.load": ACCOUNTING,
}


def _modules():
    for path in sorted(APP.rglob("*.py")):
        rel = path.relative_to(APP).as_posix()
        if rel.startswith("migrations/"):
            continue
        yield rel, ast.parse(path.read_text(encoding="utf-8"))


def _functions(tree: ast.AST):
    """Every function with its qualified name (``Class.method``, ``outer.inner``)."""

    def visit(node, prefix):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = f"{prefix}{child.name}"
                yield name, child
                yield from visit(child, f"{name}.")
            elif isinstance(child, ast.ClassDef):
                yield from visit(child, f"{prefix}{child.name}.")
            else:
                yield from visit(child, prefix)

    yield from visit(tree, "")


def _reads_archives(fn: ast.AST) -> bool:
    """``select(PrintArchive…)``, ``db.get(PrintArchive, …)``, ``func.count(PrintArchive.id)``."""
    for node in ast.walk(fn):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
        first = node.args[0]
        if called in ("select", "get", "count") and isinstance(first, ast.Name) and first.id == "PrintArchive":
            return True
        if (
            called in ("select", "count")
            and isinstance(first, ast.Attribute)
            and isinstance(first.value, ast.Name)
            and first.value.id == "PrintArchive"
        ):
            return True
    return False


def _names(fn: ast.AST) -> set[str]:
    out = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Name):
            out.add(node.id)
        elif isinstance(node, ast.Attribute):
            out.add(node.attr)
    return out


def _asks(fn: ast.AST) -> bool:
    return bool(_names(fn) & ASKS)


def _scan() -> tuple[int, dict[str, bool]]:
    readers: dict[str, bool] = {}
    for rel, tree in _modules():
        if rel == LISTING:
            continue
        for name, fn in _functions(tree):
            if _reads_archives(fn):
                readers[f"{rel}::{name}"] = _asks(fn)
    return len(readers), readers


def test_only_the_listing_reads_the_column():
    """``PrintArchive.is_calibration`` or ``<archive>.is_calibration`` outside ``archive_listing``."""
    offenders = []
    for rel, tree in _modules():
        if rel == LISTING:
            continue
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Attribute) and node.attr == "is_calibration"):
                continue
            owner = node.value
            owner_name = owner.id if isinstance(owner, ast.Name) else getattr(owner, "attr", "")
            if owner_name == "PrintArchive" or "archive" in owner_name.lower():
                offenders.append(f"{rel}:{node.lineno}")
    assert offenders == [], "ask services/archive_listing.py, never the column: " + ", ".join(offenders)


def test_every_archive_reader_asks_the_rule_or_says_why_not():
    count, readers = _scan()
    assert count > 100, f"the scan found only {count} archive readers – it no longer sees the code"
    missing = sorted(name for name, asks in readers.items() if not asks and name not in ALLOWED)
    assert missing == [], (
        "these read print_archives without asking services/archive_listing.py – a calibration print's row "
        "would reach a person. Ask the rule, or name the function in ALLOWED with the reason it may see one: "
        + ", ".join(missing)
    )


def test_the_allowlist_is_live():
    """An entry that asks now, or no longer reads the archive, is dropped — it would vouch for a later reader."""
    _, readers = _scan()
    stale = sorted(name for name in ALLOWED if readers.get(name, True))
    assert stale == [], "drop these from ALLOWED (gone, renamed, no longer reading, or now asking): " + ", ".join(stale)


def test_each_delegate_asks_the_rule():
    trees = dict(_modules())
    for helper, rel in DELEGATES.items():
        found = [fn for name, fn in _functions(trees[rel]) if name.rsplit(".", 1)[-1] == helper]
        assert found, f"{rel} no longer defines {helper}"
        others = LISTING_NAMES | (DELEGATES.keys() - {helper})
        assert all(_names(fn) & others for fn in found), f"{rel}::{helper} no longer asks archive_listing"


# Services a route hands its archive to, whose functions ask the rule for it (their gate).
ROUTE_GATE_MODULES = {
    "services/swap_source_declarations.py",  # _gate: the swap declaration routes
    "services/swap_job_refresh.py",  # _source_gate: the swap declaration's jobs
}

# Archive routes that answer without asking, and why.
ROUTE_EXCEPTIONS: dict[str, str] = {
    "DELETE /api/v1/archives/trash/{archive_id}": TRASH,
    "POST /api/v1/archives/trash/{archive_id}/restore": TRASH,
    "GET /api/v1/archives/{archive_id}/timelapse/edit-jobs": "a person's own edit jobs; one is opened only by "
    "POST …/timelapse/process, which asks the rule (timelapse_edits._shown_video)",
    "GET /api/v1/archives/{archive_id}/timelapse/edit-jobs/{job_id}": "as above",
    "DELETE /api/v1/archives/{archive_id}/timelapse/edit-jobs/{job_id}": "as above",
}


def _route_askers() -> set[str]:
    """Function names in the route modules (and their gate services) that ask the rule — themselves or
    through such a function."""
    defs: dict[str, list[ast.AST]] = {}
    for rel, tree in _modules():
        if rel.startswith("api/routes/") or rel in ROUTE_GATE_MODULES:
            for name, fn in _functions(tree):
                defs.setdefault(name.rsplit(".", 1)[-1], []).append(fn)
    asking = set(ASKS)
    changed = True
    while changed:
        changed = False
        for name, fns in defs.items():
            if name not in asking and any(_names(fn) & asking for fn in fns):
                asking.add(name)
                changed = True
    return asking


def test_every_archive_route_asks_the_rule():
    from fastapi.routing import APIRoute

    from backend.app.main import app

    asking = _route_askers()
    routes = [r for r in app.routes if isinstance(r, APIRoute) and "{archive_id}" in r.path]
    assert len(routes) > 50, f"only {len(routes)} archive routes found – the walk no longer sees the app"
    offenders = sorted(
        f"{sorted(r.methods)[0]} {r.path}"
        for r in routes
        if r.endpoint.__name__ not in asking and f"{sorted(r.methods)[0]} {r.path}" not in ROUTE_EXCEPTIONS
    )
    known = {f"{sorted(r.methods)[0]} {r.path}" for r in routes}
    assert ROUTE_EXCEPTIONS.keys() <= known, "drop these gone routes from ROUTE_EXCEPTIONS: " + ", ".join(
        sorted(ROUTE_EXCEPTIONS.keys() - known)
    )
    assert offenders == [], "these archive routes answer without asking services/archive_listing.py: " + ", ".join(
        offenders
    )
