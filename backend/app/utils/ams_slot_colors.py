"""The colours an AMS slot is given with a spool (Bambu Studio's ``cols`` / ``ctype``, upstream #3767).

A printer that advertises manual multi-colour editing (bit 23 of ``fun2``,
``is_support_filament_manual_multi_color``; the H3C among them) takes a
configured slot's colour from ``cols`` and ``ctype`` in
``ams_filament_setting``, not from ``tray_color``. Bambu Studio sends them only
to such a printer, and always there: the picked colours in ``cols``, and in
``ctype`` 0 for a gradient, 1 for a multi-colour filament and 2 for one colour
(``DevFilaColorType``, ``AMSMaterialsSetting.cpp``). Other printers get neither
field. The MQTT client decides that (``ams_set_filament_setting``); this
module says what a spool's colours are.

A spool keeps its colours as stops (``extra_colors``), the stops its swatch is
drawn from (``filamentSwatchHelpers.buildColorLayer``): with two or more they
are the slot's colours; with fewer the spool is one colour, ``rgba``, which
``tray_color`` carries.
"""

from __future__ import annotations

import re

CTYPE_GRADIENT = 0
CTYPE_MULTI = 1
CTYPE_SINGLE = 2

_HEX_RE = re.compile(r"^[0-9A-Fa-f]{6}([0-9A-Fa-f]{2})?$")

# Filaments whose colours sit side by side in the strand, not one after the
# other along it: what the swatch draws as segments or a wheel.
_MULTI_WORDS = ("multicolor", "multi-color", "multi color", "dual-color", "dual color", "tri-color", "tri color")

_NO_TAG = {"", "0" * 16, "0" * 32}


def _rgba(token: str) -> str | None:
    token = token.strip().lstrip("#")
    if not _HEX_RE.match(token):
        return None
    return (token if len(token) == 8 else token + "FF").upper()


def spool_stops(
    extra_colors: str | None,
    *,
    subtype: str | None = None,
    effect_type: str | None = None,
    multi_color_direction: str | None = None,
) -> tuple[list[str], int]:
    """``(cols, ctype)`` of a spool of several colours; ``([], CTYPE_SINGLE)`` for one colour.

    Several stops are a multi-colour filament when Spoolman says the strands
    lie side by side (``coaxial``), or the subtype or effect names a dual / tri
    / multi-colour filament; otherwise a gradient, as Spoolman's
    ``longitudinal`` and a Gradient subtype say.
    """
    stops = [c for c in (_rgba(t) for t in (extra_colors or "").split(",")) if c]
    if len(stops) < 2:
        return [], CTYPE_SINGLE
    direction = (multi_color_direction or "").strip().lower()
    if direction == "coaxial":
        return stops, CTYPE_MULTI
    if direction == "longitudinal":
        return stops, CTYPE_GRADIENT
    words = f"{subtype or ''} {effect_type or ''}".lower()
    if any(word in words for word in _MULTI_WORDS):
        return stops, CTYPE_MULTI
    return stops, CTYPE_GRADIENT


def tag_tray_colors(tray: object, tray_uuid: str | None, tag_uid: str | None) -> tuple[list[str], int] | None:
    """The slot's own ``cols`` / ``ctype`` when it holds the spool's RFID tag, else None.

    The tag set the slot's colours, all of them for a multi-colour Bambu spool;
    a spool row made from the tag may know only one. Sending that one back
    would flatten the slot.
    """
    if not isinstance(tray, dict):
        return None
    slot_uuid = str(tray.get("tray_uuid") or "").upper()
    slot_uid = str(tray.get("tag_uid") or "").upper()
    same_tag = (slot_uuid not in _NO_TAG and slot_uuid == (tray_uuid or "").upper()) or (
        slot_uid not in _NO_TAG and slot_uid == (tag_uid or "").upper()
    )
    raw_cols = tray.get("cols")
    if not same_tag or not isinstance(raw_cols, list):
        return None
    cols = [c for c in (_rgba(str(t)) for t in raw_cols) if c]
    if not cols:
        return None
    ctype = tray.get("ctype")
    if len(cols) < 2 or isinstance(ctype, bool) or ctype not in (CTYPE_GRADIENT, CTYPE_MULTI):
        ctype = CTYPE_SINGLE
    return cols, ctype
