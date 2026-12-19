"""An accessory's serial as the stock keeps it (spec equipment-wear §2).

One spelling for every door -- a receipt, an installation before tracking, a printer's module
report -- so one physical unit is one instance: surrounding spaces dropped, letters upper-cased,
empty read as no serial.
"""

from __future__ import annotations


def normalise_serial(value: str | None) -> str | None:
    """``value`` trimmed and upper-cased; None for nothing or only spaces."""
    if value is None:
        return None
    tidy = value.strip().upper()
    return tidy or None
