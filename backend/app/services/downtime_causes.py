"""Which printer a downtime cause is offered for — one rule, for the web, the bot and the refusal.

A cause names the printer models it fits (``printer_models``, ``["*"]`` — every model; a model is
matched by ``utils.printer_models.model_key``, so "C12", "Bambu Lab P1S" and "P1S" are one) and
may be for Swap Mode printers only (``swap_mode_only``). A cause fits a printer when both say so;
a record whose printer is gone has no printer to judge, and every cause fits it.

What fits is a matter of offering: a record keeps the cause it has when its printer's model or
Swap Mode changes later, and may be given it again (as an archived cause it already has).
"""

from __future__ import annotations

import json
from collections.abc import Iterable

from backend.app.models.downtime import DowntimeCause
from backend.app.models.printer import Printer
from backend.app.utils.printer_model_names import PRINTER_MODEL_DISPLAY_NAMES
from backend.app.utils.printer_models import model_key

EVERY_MODEL = "*"

#: The model names a cause may name — the ones the maintenance types' picker offers.
KNOWN_MODELS = frozenset(PRINTER_MODEL_DISPLAY_NAMES)


def models_of(cause: DowntimeCause) -> list[str]:
    """The models a cause names; an unreadable or empty list reads as every model."""
    try:
        models = json.loads(cause.printer_models) if cause.printer_models else []
    except (TypeError, ValueError):
        models = []
    models = [str(model) for model in models if model] if isinstance(models, list) else []
    return models or [EVERY_MODEL]


def stored_models(models: Iterable[str]) -> str:
    """A list as it is stored: ``*`` among others is every model; order kept, repeats dropped."""
    picked = list(dict.fromkeys(model.strip() for model in models if model and model.strip()))
    if not picked or EVERY_MODEL in picked:
        picked = [EVERY_MODEL]
    return json.dumps(picked)


def fits(cause: DowntimeCause, printer: Printer | None) -> bool:
    """Whether the cause is offered for this printer (``None`` — a printer that is gone)."""
    if printer is None:
        return True
    if cause.swap_mode_only and not printer.swap_mode_enabled:
        return False
    models = models_of(cause)
    if EVERY_MODEL in models:
        return True
    return bool(printer.model) and model_key(printer.model) in {model_key(model) for model in models}


def fits_all(cause: DowntimeCause, printers: Iterable[Printer | None]) -> bool:
    """Whether the cause is offered for every one of these printers."""
    return all(fits(cause, printer) for printer in printers)
