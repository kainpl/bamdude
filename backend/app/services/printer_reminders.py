"""The printer's own maintenance reminders («Extended maintenance», stage В).

A Bambu printer asks for maintenance itself, with an HMS code of the ``0501_0400_0003`` family
(«Carbon rods need cleaning now», «… X rail and the Y and Z rods», …). The printer owns a
reminder's life: it shows the code until maintenance is confirmed on its own screen. BamDude
shows it — on the maintenance tasks it concerns and on the printer — and never clears it; a task
marked done here does not silence the printer, and the reminder does not change when a task is
due. This module is the one home of the reminder code → task type mapping; every code of the
family it does not name concerns no task and shows on the printer only.
"""

from __future__ import annotations

from dataclasses import dataclass

from backend.app.models.printer import Printer
from backend.app.services import hms_catalogue

#: The prefix of a reminder's ``full_code``.
REMINDER_FAMILY = "050104000003"

#: The maintenance task types a reminder concerns, by its full code.
TASKS_FOR_REMINDER: dict[str, frozenset[str]] = {
    # Carbon rods need cleaning (X1 family).
    "0501040000030001": frozenset({"clean_carbon_rods"}),
    # Threaded rods need lubrication.
    "0501040000030002": frozenset({"h3c_grease_z_screws", "p3c_xyz_axes"}),
    # Linear rods: clean and lubricate (P2S, X2D).
    "0501040000030003": frozenset({"lubricate_steel_rods", "clean_steel_rods"}),
    # X rail and the Y/Z rods (H2 family, H3C, P3C).
    "0501040000030004": frozenset(
        {
            "lubricate_linear_rails",
            "clean_linear_rails",
            "h3c_lubricate_xy_rails",
            "h3c_grease_z_screws",
            "p3c_xyz_axes",
        }
    ),
    # Tool-change rods.
    "0501040000030005": frozenset({"h3c_oil_swaptek_rack", "p3c_oil_swaptek_rack"}),
}


@dataclass(frozen=True)
class Reminder:
    """One reminder the printer reports now: its code, the catalogue's text, the task types it concerns."""

    code: str
    text: str | None
    type_codes: frozenset[str]


def reminders_of(printer: Printer, lang: str) -> list[Reminder]:
    """The maintenance reminders ``printer`` reports now, by code; none when it has no live state."""
    from backend.app.services.printer_manager import printer_manager

    state = printer_manager.get_status(printer.id)
    if state is None:
        return []
    codes = sorted(
        {
            code
            for code in (getattr(error, "full_code", "") or "" for error in getattr(state, "hms_errors", None) or [])
            if code.startswith(REMINDER_FAMILY)
        }
    )
    device = hms_catalogue.device_for_serial(printer.serial_number)
    return [
        Reminder(
            code=code,
            text=hms_catalogue.describe(device, code, None, lang),
            type_codes=TASKS_FOR_REMINDER.get(code, frozenset()),
        )
        for code in codes
    ]
