"""The filament type a preset's name states — the fallback for a preset whose settings name none.

A hyphenated type is another material than its base: "Eryone PETG-CF Matte" is PETG-CF, not PETG
(upstream #4006). So the compound types are looked for first, longest first, and only then a base word.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

_SLICER_TYPES = Path(__file__).resolve().parent.parent / "data" / "slicer_filament_types.json"

# In the order they are tried.
_BASES = (
    "PLA", "ABS", "ASA", "PETG", "TPU", "PA", "PC", "PVA", "HIPS", "PET", "PP", "PEI", "PEEK", "PCTG", "PPA",
    "POM", "PPS", "PE", "EVA", "PHA", "BVOH",
)  # fmt: skip
_ALIASES = {"NYLON": "PA"}
_SUPPORT_FOR = re.compile(r"\bSUPPORT\s+FOR\s+")


@lru_cache(maxsize=1)
def _patterns() -> tuple[tuple[re.Pattern[str], str], ...]:
    lists = json.loads(_SLICER_TYPES.read_text(encoding="utf-8"))
    listed = {
        value.upper() for slicer in ("bambu_studio", "orcaslicer") for value in lists[slicer]["values"] if "-" in value
    }
    # A fibre-filled base no slicer lists ("PLA-GF") is still not its base.
    compounds = listed | {f"{base}-{fibre}" for base in _BASES for fibre in ("CF", "GF")}
    ordered = [(name, name) for name in sorted(compounds, key=lambda name: (-len(name), name))]
    ordered += [(name, name) for name in _BASES] + list(_ALIASES.items())
    # A hyphenated type may be written as adjacent words: "PLA Aero" is PLA-AERO.
    return tuple(
        (re.compile(rf"(?<![A-Z0-9]){re.escape(name).replace(chr(92) + '-', '[- ]')}(?![A-Z0-9])"), value)
        for name, value in ordered
    )


def filament_type_in_name(name: str | None) -> str | None:
    """``"Overture PLA Matte @BBL X1C"`` → ``"PLA"``; None when the name states no type.

    "X Support for Y" is a filament of type Y. What follows the ``@`` names a printer.
    """
    text = (name or "").split("@", 1)[0].upper()
    support = _SUPPORT_FOR.search(text)
    for part in ([text[support.end() :]] if support else []) + [text]:
        for pattern, value in _patterns():
            if pattern.search(part):
                return value
    return None
