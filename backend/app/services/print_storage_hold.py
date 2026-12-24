"""Whether a connected printer takes no print for want of a usable SD card (upstream #3993).

The answer is the dispatch's own (``utils/printer_storage.storage_capability_for``), asked before a job is given
to the printer instead of after: every upload to it is refused, so the queue holds its jobs, the AutoQueue
passes it over, the forecast reads its lane as halted and the «To do» list asks a person for the card.
"""

from __future__ import annotations

from backend.app.services.printer_manager import printer_manager
from backend.app.utils.printer_storage import (
    REASON_CARD_UNUSABLE,
    REASON_NO_CARD_NO_INTERNAL,
    dispatch_report_is_complete,
    storage_capability_for,
)

#: The two holds, which are the refusal reasons of the dispatch, and what the queue row's wait says.
WAIT_TEXT = {
    REASON_NO_CARD_NO_INTERNAL: "No SD card",
    REASON_CARD_UNUSABLE: "SD card unreadable or write-protected",
}


def storage_hold(printer_id: int, model: str | None) -> str | None:
    """Why this printer takes no print now, as a key of :data:`WAIT_TEXT`; None when it does or has not said.

    A switched-off printer says nothing: its card may be put in before it is next on. Nor does one that has not
    reported its card since it connected, or an empty slot on a model that may print without a card while the
    printer has not yet said what it supports -- the dispatch waits for that report itself.
    """
    if not printer_manager.is_connected(printer_id):
        return None
    state = printer_manager.get_status(printer_id)
    reason = storage_capability_for(model, state)["reason"]
    if reason is None or dispatch_report_is_complete(model, state):
        return reason
    # Its support flags are in and the one that grants a print without a card is not among them.
    return reason if getattr(state, "print_option_support", None) else None
