"""Resolve an AMS slot's K value from the printer's calibration table.

H2-series trays carry no ``k`` field of their own — only ``cali_idx`` — so the K
value on the AMS slot card is looked up in ``state.kprofiles``. That list holds
every nozzle's table at once (``BambuMQTTClient._store_kprofiles`` files the
replies per diameter), and it is not a clean per-nozzle numbering. Both of these
happen (ported from upstream #2854 + #3044):

* Two profiles can share a ``cali_idx`` and differ by extruder — on an H2C one
  spool read 0.018 on the left nozzle and 0.020 on the right. Resolving on
  ``cali_idx`` alone showed the wrong one.
* One profile can be what *both* extruders' slots point at. An X2D's second AMS
  carried exactly the K values of the first — the same entries, tagged with one
  extruder. Demanding an extruder match left every slot on that AMS blank.

The two are told apart by whether the table distinguishes extruders at all:

1. a profile filed under the slot's own extruder wins outright;
2. if the slot's extruder appears nowhere in the table — or the slot's extruder
   is not known — its tagging carries no information about this slot, so match
   on ``cali_idx`` alone, taking the answer only when the candidates agree on
   one K value, with the diameters currently fitted as the tie-break.

Where the slot's extruder DOES hold profiles and none has this index, that is a
real miss: the index means an entry of *that* nozzle's table, and another
nozzle's entry under the same number is a different profile.

⚠️ Divergence from upstream: an AMS the extruder map does not name (it reports
0xE — uninitialised, or behind a Filament Track Switch, whose inlet binding we do
not parse) is treated as UNKNOWN, not as extruder 0. Upstream defaults it to 0,
which on a dual-nozzle machine prints the right hotend's number on a slot that
may feed the left. On a single-nozzle printer the two readings agree.

If neither step singles out one value the answer is ``None``: a blank on the card
is a smaller error than confidently printing the other nozzle's number.
"""

from __future__ import annotations

from collections.abc import Callable

from backend.app.utils.slot_nozzle import slot_extruder, slot_nozzle
from backend.app.utils.tray_ids import state_is_direct_rack


def slot_profile_filament_ids(state, cali_idx: int | None, ams_id: int, tray_id: int) -> set[str]:
    """The filament id(s) of the live profile a slot's ``cali_idx`` names.

    Read off the same table, by the same two steps as the K value below — the
    slot's own extruder first, the index alone only where the table does not
    file that extruder — and inside the table of the nozzle the slot feeds,
    because the index is numbered per nozzle. Empty when the table has no such
    entry: the profile is then unknown, which is not "any filament's".

    A read, nothing else: the callers that put a slot's previous index back ask
    it whether that index is a profile of the filament they are about to name.
    """
    try:
        idx = int(cali_idx) if cali_idx is not None else None
    except (TypeError, ValueError):
        return set()
    if idx is None or idx < 0:
        return set()
    nozzle = slot_nozzle(state, ams_id, tray_id)
    diameter = _diameter(nozzle.diameter)
    own: set[str] = set()
    shared: set[str] = set()
    extruders_filed: set[int] = set()
    for kp in getattr(state, "kprofiles", None) or []:
        try:
            kp_idx = int(kp.slot_id)
            extruder = int(kp.extruder_id or 0)
        except (TypeError, ValueError):
            continue
        extruders_filed.add(extruder)
        if kp_idx != idx or _diameter(kp.nozzle_diameter) != diameter or not kp.filament_id:
            continue
        shared.add(kp.filament_id)
        if extruder == nozzle.extruder:
            own.add(kp.filament_id)
    if nozzle.extruder is not None and (own or nozzle.extruder in extruders_filed):
        return own
    return shared


def build_slot_k_resolver(state) -> Callable[[int | None, int, int], float | None]:
    """Return ``resolve(cali_idx, ams_id, tray_id) -> k value or None``.

    Built once per serialization pass and closed over the state, so the REST
    and WebSocket views of the same card cannot answer differently. For the
    external holder pass ``ams_id=255`` and its stored index (``tray_ids.external_slot_index``).
    """
    # (extruder, cali_idx) -> {nozzle_diameter: k}. More than one inner entry
    # means two nozzles' tables both claim this index on this extruder.
    table: dict[tuple[int, int], dict[str, float]] = {}
    # cali_idx -> [(nozzle_diameter, k)], every extruder together.
    shared: dict[int, list[tuple[str, float]]] = {}
    for kp in getattr(state, "kprofiles", None) or []:
        if kp.slot_id is None or not kp.k_value:
            continue
        try:
            k_value = float(kp.k_value)
            cali_idx = int(kp.slot_id)
        except (TypeError, ValueError):
            continue  # Skip entries with unparseable values
        try:
            extruder = int(kp.extruder_id or 0)
        except (TypeError, ValueError):
            extruder = 0
        nozzle = _diameter(kp.nozzle_diameter)
        table.setdefault((extruder, cali_idx), {})[nozzle] = k_value
        shared.setdefault(cali_idx, []).append((nozzle, k_value))

    extruders_filed = {extruder for extruder, _ in table}
    installed = {_diameter(n.nozzle_diameter) for n in (getattr(state, "nozzles", None) or []) if n.nozzle_diameter}
    # A direct rack (H3C, P3C): one extruder, nine hotends. Studio offers a slot the
    # rows of its hotend's diameter and flow (``AMSMaterialsSetting::update_pa_profile_items``),
    # so a slot's index is looked up among those rows only.
    on_rack = state_is_direct_rack(state)
    rack_rows: dict[int, list[tuple[str, str, float]]] = {}
    if on_rack:
        from backend.app.utils.direct_rack import hotend_flow

        for kp in getattr(state, "kprofiles", None) or []:
            try:
                rack_rows.setdefault(int(kp.slot_id), []).append(
                    (_diameter(kp.nozzle_diameter), hotend_flow(str(kp.nozzle_id or "")[:4]), float(kp.k_value))
                )
            except (TypeError, ValueError):
                continue

    def _agreed(candidates: list[tuple[str, float]]) -> float | None:
        """The one K these candidates describe, or None if they disagree.

        Values rather than entries: two nozzles listing the same number is not
        an ambiguity, it is the shared profile the fallback exists for.
        """
        values = {k for _, k in candidates}
        if len(values) == 1:
            return values.pop()
        live = {k for nozzle, k in candidates if nozzle in installed}
        return live.pop() if len(live) == 1 else None

    def resolve(cali_idx: int | None, ams_id: int, tray_id: int) -> float | None:
        try:
            idx = int(cali_idx) if cali_idx is not None else None
        except (TypeError, ValueError):
            return None
        if idx is None:
            return None
        if on_rack:
            nozzle = slot_nozzle(state, ams_id, tray_id)
            want = _diameter(nozzle.diameter)
            rows = [
                (diameter, k)
                for diameter, flow, k in rack_rows.get(idx, [])
                if diameter == want and (not nozzle.flow or not flow or flow == nozzle.flow)
            ]
            return _agreed(rows) if rows else None
        extruder = slot_extruder(state, ams_id, tray_id)
        if extruder is not None:
            by_nozzle = table.get((extruder, idx))
            if by_nozzle:
                return _agreed(list(by_nozzle.items()))
            if extruder in extruders_filed:
                return None
        candidates = shared.get(idx)
        return _agreed(candidates) if candidates else None

    return resolve


def _diameter(value) -> str:
    """One spelling per diameter, so ``"0.4"`` from the table and ``0.4`` from a
    nozzle report compare equal."""
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return str(value or "")
