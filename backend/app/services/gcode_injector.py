"""Auto-Print G-code Injection — where a snippet goes in and what its placeholders say (#422).

``gcode_patcher.py`` writes the copy of the 3MF that goes to the printer; the
operator's snippets go into it at two well-defined anchors:

* **Start snippets** anchor at the ``; MACHINE_START_GCODE_END`` marker that
  Bambu/Orca slicers emit at the bottom of their built-in startup block.
  Bed heat, homing, and nozzle prime are already done at that point — the
  injected snippet runs in the same place a slicer-side custom-start-gcode
  would, so a "set lid LED to red" or "park to back-left" snippet can't
  crash into a not-yet-homed head (A.17 anchor fix).

* **End snippets** are spliced in just before the ``; EXECUTABLE_BLOCK_END``
  marker so they run inside the executable block — Bambu firmware (P1S)
  ignores g-code placed after that marker, which would silently drop the
  snippet (#1516). The printer's own end-gcode (cooldown, tool retract) has
  already executed at that point, so end snippets run after the print is
  structurally done. Falls back to end-of-file append when the marker is
  absent (older / non-Bambu slicers).

Snippets support ``{placeholder}`` substitution against values parsed from
the 3MF gcode-header block (``; HEADER_BLOCK_START`` … ``; HEADER_BLOCK_END``).
The substitution map is keyed on lower-cased + space-to-underscore-normalised
header keys, with Prusa→Bambu aliases so snippets copy-pasted from
PrusaSlicer libraries (``{max_layer_z}``) resolve against Bambu's
``max_z_height`` (A.17 placeholder fix). Without this alias map a literal
``Z{max_layer_z}`` reaches the printer as ``Z0`` and the head crashes.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable

logger = logging.getLogger(__name__)


# Header keys that PrusaSlicer emits but Bambu/Orca don't — map to the
# Bambu equivalent so snippets work across both ecosystems unchanged.
_HEADER_PLACEHOLDER_ALIASES = {
    "max_layer_z": "max_z_height",
    "max_print_height": "max_z_height",
    "total_layers": "total_layer_number",
}

# Matches `; key : value` lines inside the HEADER_BLOCK. Tolerant of extra
# whitespace and `[units]` suffixes on the key (stripped during parse).
_HEADER_KEY_RE = re.compile(r"^;\s*([^:]+?)\s*:\s*(.+?)\s*$")
_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")
START_GCODE_END_MARKER = "; MACHINE_START_GCODE_END"
EXECUTABLE_BLOCK_END_MARKER = "; EXECUTABLE_BLOCK_END"


def parse_gcode_header(lines: Iterable[str]) -> dict[str, str]:
    """Parse the ``; HEADER_BLOCK_START``…``; HEADER_BLOCK_END`` block; reads no line after it.

    Keys are lowercased, ``[units]`` suffixes stripped, and spaces converted
    to underscores so callers can look up ``total_layer_number`` regardless
    of whether the source line is ``; total layer number: 80`` or
    ``; total filament length [mm] : 12155.34``.
    """
    header: dict[str, str] = {}
    in_header = False
    for raw_line in lines:
        line = raw_line.strip()
        if line == "; HEADER_BLOCK_START":
            in_header = True
            continue
        if line == "; HEADER_BLOCK_END":
            break
        if not in_header:
            continue
        m = _HEADER_KEY_RE.match(line)
        if not m:
            continue
        key, value = m.group(1), m.group(2)
        key = re.sub(r"\s*\[[^\]]*\]\s*$", "", key)
        key = key.strip().lower().replace(" ", "_")
        header[key] = value
    return header


def substitute_placeholders(snippet: str, header: dict[str, str]) -> str:
    """Replace ``{var}`` with the matching header value, leaving unknowns intact."""

    def repl(m: re.Match) -> str:
        name = m.group(1)
        value = header.get(name)
        if value is None:
            alias = _HEADER_PLACEHOLDER_ALIASES.get(name)
            if alias is not None:
                value = header.get(alias)
        if value is None:
            logger.warning(
                "G-code injection: placeholder {%s} not found in 3MF header; leaving as-is",
                name,
            )
            return m.group(0)
        return value

    return _PLACEHOLDER_RE.sub(repl, snippet)
