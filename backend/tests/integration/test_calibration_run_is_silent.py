"""A calibration print's run talks to nobody; the machine acts as for any print.

Step 4 of vault ``60-specs/calibration-print-not-an-archive-entry-spec`` (agreed r4): every
source in the spec's side-effects table — notifications of every kind, the queue's
job notices, the external MQTT relay, the archive websocket events, the finish photo,
energy, timelapse and the AI detector's actions — is silent for such a run. Its
filament is charged, its macros run, its plug switches off as for any print.
"""

from __future__ import annotations

import ast
import inspect
import textwrap
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.app.services import archive_listing
from backend.app.services.print_run_binding import bind_print_run, discard_print_run

# --- the gate ----------------------------------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.asyncio
async def test_the_gate_asks_the_row_the_binding_then_the_printing_row(db_session, archive_factory, printer_factory):
    from backend.app.services.printer_manager import printer_manager

    printer = await printer_factory()
    calibration = await archive_factory(printer.id, status="printing", is_calibration=True)
    regular = await archive_factory(printer.id, status="completed")

    # The named row decides.
    assert await archive_listing.run_talks(db_session, printer.id, archive_id=calibration.id) is False
    assert await archive_listing.run_talks(db_session, printer.id, archive_id=regular.id) is True
    # No binding: the row the printer is printing now.
    assert await archive_listing.run_talks(db_session, printer.id) is False
    # A binding answers first.
    bind_print_run(printer_manager, printer_id=printer.id, archive_id=regular.id, listed=True)
    try:
        assert await archive_listing.run_talks(db_session, printer.id) is True
    finally:
        discard_print_run(printer_manager, printer.id, regular.id)


@pytest.mark.asyncio
async def test_a_bound_calibration_run_silences_the_printers_notifications():
    from backend.app.services.notification_service import NotificationService
    from backend.app.services.printer_manager import printer_manager

    service = NotificationService()
    bind_print_run(printer_manager, printer_id=991_301, archive_id=991_302, listed=False)
    try:
        with patch.object(service, "_send_to_providers", AsyncMock()) as send:
            await service.on_print_progress(991_301, "P", "f", 50, MagicMock())
            await service.on_print_pause(991_301, "P", "f", "user", "User", MagicMock())
            await service.on_first_layer_complete(991_301, "P", "f", 10, MagicMock())
        send.assert_not_awaited()
    finally:
        discard_print_run(printer_manager, 991_301, 991_302)


# --- every source asks the gate ----------------------------------------------------------------------------------


GATED_NOTIFICATIONS = (
    "on_print_start",
    "on_print_complete",
    "on_print_pause",
    "on_print_resume",
    "on_print_progress",
    "on_print_missing_spool_assignment",
    "on_print_usage_not_recorded",
    "on_print_usage_spool_changed",
    "on_ai_failure_detection",
    "on_bed_cooled",
    "on_first_layer_complete",
    "on_pause_coming_up",
    "on_queue_job_started",
)


@pytest.mark.parametrize("method", GATED_NOTIFICATIONS)
def test_every_print_notification_asks_the_gate_first(method):
    from backend.app.services.notification_service import NotificationService

    tree = ast.parse(textwrap.dedent(inspect.getsource(getattr(NotificationService, method))))
    body = tree.body[0].body
    first = body[1] if isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) else body[0]
    assert isinstance(first, ast.If) and "_run_is_silent" in ast.unparse(first.test), method


def _calls_under_calibration_condition(module, names: set[str]) -> list[tuple[str, bool]]:
    """Every awaited call to one of ``names``, and whether an enclosing ``if`` tests the calibration fact."""
    tree = ast.parse(inspect.getsource(module))
    found: list[tuple[str, bool]] = []

    def walk(node, guarded: bool):
        for child in ast.iter_child_nodes(node):
            child_guarded = guarded or (isinstance(child, ast.If) and "is_calibration" in ast.unparse(child.test))
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute) and child.func.attr in names:
                found.append((child.func.attr, guarded))
            walk(child, child_guarded)

    walk(tree, False)
    return found


def test_every_queue_job_notice_skips_a_calibration_row():
    from backend.app.services import background_dispatch, print_scheduler

    names = {"on_queue_job_failed", "on_queue_job_skipped", "on_queue_job_started", "on_filament_deficit"}
    for module in (print_scheduler, background_dispatch):
        calls = _calls_under_calibration_condition(module, names)
        assert calls, module.__name__
        assert all(guarded for _, guarded in calls), (module.__name__, calls)


def test_the_completion_handler_silences_what_reaches_a_person():
    """In ``_on_print_complete_impl`` the relay, the archive websocket event and the spawns of energy, photo,
    notification and layer timelapse sit under ``silent_run``; the plug, maintenance and cleanup do not."""
    from backend.app import main

    tree = ast.parse(textwrap.dedent(inspect.getsource(main._on_print_complete_impl)))
    silenced = {"on_print_complete", "on_archive_updated", "send_archive_updated"}
    spawned_silenced = {
        "_background_energy_calculation",
        "_background_finish_photo",
        "_photo_then_notify",
        "_background_layer_timelapse",
    }
    seen: dict[str, bool] = {}

    def walk(node, guarded: bool, in_nested: bool):
        for child in ast.iter_child_nodes(node):
            nested = in_nested or isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
            child_guarded = guarded or (isinstance(child, ast.If) and "silent_run" in ast.unparse(child.test))
            if not nested and isinstance(child, ast.Call):
                name = child.func.attr if isinstance(child.func, ast.Attribute) else getattr(child.func, "id", "")
                where = ast.unparse(child.func)
                if name in silenced and ("mqtt_relay" in where or "ws_manager" in where):
                    seen[name] = guarded
                if name == "_spawn_finish_task" and child.args and isinstance(child.args[0], ast.Call):
                    target = getattr(child.args[0].func, "id", "")
                    if target in spawned_silenced:
                        seen[target] = guarded
            walk(child, child_guarded, nested)

    walk(tree.body[0], False, False)  # the handler's own body; its inner functions are judged by their spawn
    assert set(seen) >= spawned_silenced | {"on_print_complete", "send_archive_updated"}, seen
    assert all(seen.values()), seen


# --- energy and the AI detector -----------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_no_energy_figure_for_a_calibration_row():
    from types import SimpleNamespace

    from backend.app import main

    archive = SimpleNamespace(id=5, recovery_identity="r", is_calibration=True)
    assert await main._record_energy_start(archive, 1, MagicMock()) is False


@pytest.mark.asyncio
async def test_the_ai_detector_takes_no_action_on_a_calibration_run():
    from backend.app.services import obico_actions
    from backend.app.services.printer_manager import printer_manager

    bind_print_run(printer_manager, printer_id=991_303, archive_id=991_304, listed=False)
    try:
        with (
            patch.object(obico_actions, "_pause_print") as pause,
            patch.object(obico_actions, "_turn_off_linked_plugs", AsyncMock()) as off,
            patch.object(obico_actions, "_notify", AsyncMock()) as notify,
        ):
            await obico_actions.execute_action(991_303, "pause_and_off", "task", 0.9, printer_name="P")
        pause.assert_not_called()
        off.assert_not_awaited()
        notify.assert_not_awaited()
    finally:
        discard_print_run(printer_manager, 991_303, 991_304)
