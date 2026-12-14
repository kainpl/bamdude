"""What a placeholder resolves to, for one spool – or one order (G04 · N30).

⚠️ **Built here and nowhere else.** The preview endpoint, the PDF path and the
device path all print the same label, so they must all fill it in the same way
— a second builder is how a preview starts disagreeing with what comes out of
the printer, and that disagreement is invisible until somebody holds both.

Every value is a string, already formatted. Rounding a weight in the renderer
would make the number depend on which backend drew it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from backend.app.models.spool import Spool
from backend.app.services.label_barcode import BarcodeError, spool_ean13
from backend.app.services.label_template import ORDER_PLACEHOLDERS, PLACEHOLDERS
from backend.app.services.spool_label_identity import local_spool_label_link
from backend.app.services.spoolman_weights import spool_net_weight, spool_price_per_gram


def _num(value: float | int | None, decimals: int = 0) -> str:
    """A number as a label prints it: no trailing zeros, no ``None``."""
    if value is None:
        return ""
    if decimals == 0:
        return str(int(round(value)))
    text = f"{value:.{decimals}f}".rstrip("0").rstrip(".")
    return text or "0"


def _hex(rgba: str | None) -> str:
    """``RRGGBBAA`` → ``#RRGGBB``.

    The alpha is dropped rather than rendered: it describes a filament's
    translucency, and printing ``#FF3300FF`` on a shelf label reads as noise.
    """
    if not rgba:
        return ""
    token = rgba.strip().lstrip("#")
    return f"#{token[:6].upper()}" if token else ""


def _temperature_range(low: Any, high: Any) -> str:
    """``220–240 °C``, one bound alone, or nothing.

    Written out here because a range cannot be assembled in a template: with one
    bound missing ``{min}–{max} °C`` would print a dangling dash.
    """
    bounds = sorted({int(value) for value in (low, high) if value})
    if not bounds:
        return ""
    return f"{'–'.join(str(bound) for bound in bounds)} °C"


def _day(value: Any) -> str:
    """A date or an ISO timestamp as ``YYYY-MM-DD``; anything else as nothing."""
    if value is None:
        return ""
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d")
    text = str(value)[:10]
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        return ""
    return text


def _hex_all(rgba: str | None, extra_colors: str | None) -> str:
    """Every colour a spool has, comma-separated, for the swatch element."""
    tokens = [t for t in ((rgba or "").strip().lstrip("#"),) if t]
    for part in (extra_colors or "").split(","):
        token = part.strip().lstrip("#")
        if token:
            tokens.append(token)
    return ",".join(tokens)


def spool_context(
    spool: Spool,
    *,
    deeplink_base: str,
    display_name: str | None = None,
) -> dict[str, str]:
    """Fill in every placeholder for a local-inventory spool.

    ``display_name`` is what the Inventory table shows — composed client-side
    from the user's naming template — and wins when given, so the label matches
    the screen it was printed from. Without one, the same fallback chain the
    label API has always used applies.
    """
    label_weight = spool.label_weight or 0
    used = spool.weight_used or 0.0
    remaining = max(label_weight - used, 0.0)
    remaining_pct = (remaining / label_weight * 100) if label_weight else 0.0

    name = (display_name or "").strip() or (
        spool.color_name or spool.slicer_filament_name or f"{spool.brand or ''} {spool.material}".strip()
    )

    try:
        ean = spool_ean13(spool.id)
    except BarcodeError:
        # An id past twelve digits is not a reason to refuse the whole label —
        # the barcode element warns on its own when it cannot draw.
        ean = ""

    return {
        "id": str(spool.id),
        "brand": spool.brand or "",
        "material": spool.material or "",
        "subtype": spool.subtype or "",
        "color_name": spool.color_name or "",
        "slicer_filament_name": spool.slicer_filament_name or "",
        "note": spool.note or "",
        "label_weight_g": _num(label_weight),
        "label_weight_kg": _num(label_weight / 1000, 2),
        "remaining_g": _num(remaining),
        "remaining_kg": _num(remaining / 1000, 2),
        # ⚠️ With the sign, because that is how the same token reads in the
        # inventory table. A label and the row it was printed from disagreeing
        # about one field is discovered at a shelf.
        "remaining_pct": f"{_num(remaining_pct)}%",
        "color_hex": _hex(spool.rgba),
        "color_hex_all": _hex_all(spool.rgba, spool.extra_colors),
        "cost_per_kg": _num(spool.cost_per_kg, 2) if spool.cost_per_kg is not None else "",
        "purchase_date": spool.purchase_date.strftime("%Y-%m-%d") if spool.purchase_date else "",
        "filament_diameter": spool.filament_diameter or "",
        "lot": str(spool.lot) if spool.lot is not None else "",
        "material_number": getattr(spool, "material_number", None) or "",
        "display_name": name or (spool.material or ""),
        "deeplink": local_spool_label_link(deeplink_base, spool.id, getattr(spool, "label_identity", None)),
        "ean": ean,
        "storage_location": getattr(spool, "storage_location", None) or "",
        # The spool's OWN range — what its form holds. A family's or a preset's
        # is resolved per printer and is not a fact about the spool.
        "nozzle_temp": _temperature_range(
            getattr(spool, "nozzle_temp_min", None), getattr(spool, "nozzle_temp_max", None)
        ),
        "added_date": _day(getattr(spool, "created_at", None)),
    }


def spoolman_context(
    raw: dict[str, Any],
    *,
    deeplink_base: str,
    display_name: str | None = None,
) -> dict[str, str]:
    """The same vocabulary, filled from a Spoolman ``/spool`` payload.

    Spoolman models a spool with no name of its own, so the display name comes
    off the embedded filament. Fields Spoolman does not carry resolve to empty
    rather than being omitted — an absent key would survive as ``{lot}`` on the
    printed label, which is worse than a gap.

    ⚠️ **The descriptive fields come through ``_map_spoolman_spool``** — the
    mapper the Filaments page shows a Spoolman spool by — so the label and the
    row it was printed from agree, and a spool held in Spoolman prints the label
    the same spool held locally would. Reading the raw payload here instead left
    the subtype empty on every Spoolman label (upstream bf7fc67dc).
    """
    from backend.app.api.routes._spoolman_helpers import _map_spoolman_spool

    filament = raw.get("filament") or {}
    spool_id = int(raw.get("id") or 0)
    try:
        mapped: dict[str, Any] = dict(_map_spoolman_spool(raw))
    except ValueError:
        # No usable id. The route never sends one; a label still has to come out.
        mapped = {}

    # The spool's own size and price before its filament's — the figures the
    # Filaments page shows and a print is charged (``spoolman_weights``).
    initial = spool_net_weight(raw)
    per_gram = spool_price_per_gram(raw)
    remaining = raw.get("remaining_weight")
    used = raw.get("used_weight")
    if remaining is None and initial is not None and used is not None:
        remaining = max(float(initial) - float(used), 0.0)

    # ⚠️ Only a colour Spoolman actually states. The mapper answers grey for a
    # filament with none, which suits a list row; on a label it would print a
    # grey block and "#808080" for a colour nobody entered.
    rgba = mapped.get("rgba") if filament.get("color_hex") else None

    try:
        ean = spool_ean13(spool_id)
    except BarcodeError:
        ean = ""

    # ⚠️ A colour name somebody stored, never the mapper's stand-in: with none
    # stored it answers the subtype ("Matte"), which is not a colour. The
    # filament's name is what this field read before, and stays the fallback.
    stored_color = "" if mapped.get("color_name_is_synthesized") else (mapped.get("color_name") or "")
    filament_name = (filament.get("name") or "").strip()

    name = (display_name or "").strip() or stored_color or filament_name or filament.get("material") or "Spool"

    return {
        "id": str(spool_id),
        "brand": mapped.get("brand") or "",
        "material": mapped.get("material") or "",
        "subtype": mapped.get("subtype") or "",
        "color_name": stored_color or filament_name,
        "slicer_filament_name": mapped.get("slicer_filament_name") or "",
        "note": mapped.get("note") or "",
        "label_weight_g": _num(initial) if initial is not None else "",
        "label_weight_kg": _num(float(initial) / 1000, 2) if initial else "",
        "remaining_g": _num(remaining) if remaining is not None else "",
        "remaining_kg": _num(float(remaining) / 1000, 2) if remaining else "",
        "remaining_pct": f"{_num(float(remaining) / float(initial) * 100)}%" if remaining and initial else "",
        "color_hex": _hex(rgba),
        "color_hex_all": _hex_all(rgba, mapped.get("extra_colors")),
        "cost_per_kg": _num(per_gram * 1000, 2) if per_gram else "",
        "purchase_date": "",
        "filament_diameter": _num(filament.get("diameter"), 2) if filament.get("diameter") else "",
        "lot": "",
        # Spoolman's own article number of the filament.
        "material_number": mapped.get("material_number") or "",
        "display_name": name,
        "deeplink": f"{deeplink_base}/inventory?spool={spool_id}",
        "ean": ean,
        "storage_location": mapped.get("storage_location") or "",
        # Spoolman holds one extruder temperature, so this is one bound.
        "nozzle_temp": _temperature_range(mapped.get("nozzle_temp_min"), mapped.get("nozzle_temp_max")),
        "added_date": _day(mapped.get("created_at")),
    }


def order_link(order_id: int, *, deeplink_base: str) -> str:
    """Where a phone scanning an order label lands: the order's own page."""
    return f"{deeplink_base}/projects/{order_id}"


def order_context(
    *,
    order_id: int,
    code: str,
    name: str,
    customer: str | None,
    color: str | None,
    due_date: Any,
    quantity: int | None,
    note: str | None,
    parts_printed: int | None,
    parts_ordered: int | None,
    last_print_day: str,
    deeplink_base: str,
) -> dict[str, str]:
    """Every order placeholder for one order, as a label prints it.

    The facts are read by the caller (``services/order_labels``) – this only
    formats them, so the preview, the PDF and the device fill a label one way.

    ⚠️ ``due_date`` is a CALENDAR date: the order form writes the day a person
    picked as midnight, and the order page prints that day as it is. Moving it
    into a time zone would print the day before for anybody west of UTC, so its
    first ten characters are the date. ``last_print_day`` is a moment, and the
    caller has already turned it into the printing person's day.
    """
    return {
        "order_id": str(order_id),
        "order_code": code,
        "order_name": name or "",
        "customer": customer or "",
        "due_date": _day(due_date),
        "quantity": "" if quantity is None else str(quantity),
        "order_note": (note or "").strip(),
        "parts_printed": "" if parts_printed is None else str(parts_printed),
        "parts_ordered": "" if parts_ordered is None else str(parts_ordered),
        "last_print_date": last_print_day,
        "order_link": order_link(order_id, deeplink_base=deeplink_base),
        "order_color": (color or "").strip().lstrip("#"),
    }


def example_context(*, deeplink_base: str = "https://bamdude.local", subject: str = "spool") -> dict[str, str]:
    """What the editor shows before a spool – or an order – is picked.

    The placeholders carry their own examples so the picker and the preview
    agree — an editor that previewed with invented values would teach a layout
    against text nothing ever produces.
    """
    if subject == "order":
        context = {p.key: p.example for p in ORDER_PLACEHOLDERS}
        context["order_link"] = order_link(12, deeplink_base=deeplink_base)
        return context
    context = {p.key: p.example for p in PLACEHOLDERS}
    context["deeplink"] = f"{deeplink_base}/inventory?spool=42"
    context.setdefault("color_hex_all", "FF3300")
    return context


__all__ = ["example_context", "order_context", "order_link", "spool_context", "spoolman_context"]
