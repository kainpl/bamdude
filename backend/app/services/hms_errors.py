"""Why a print is paused.

⚠️ This module used to also carry ``HMS_ERROR_DESCRIPTIONS`` — 853 entries
lifted from ha-bambulab, keyed by short code and the same for every model. It
disagreed with Bambu's own catalogue in 159 places, and not cosmetically:
``0300_401F`` was "The hotend is not installed" where Bambu's X2D text says
"The **right** hotend is not installed". On a two-nozzle machine that is a
different fault. Descriptions now come from ``hms_catalogue``, per model.
"""

from dataclasses import dataclass

from backend.app.utils.tray_ids import AMS_HT_FIRST_ID

PAUSE_REASON_CODES: dict[str, str] = {
    # Maps HMS code → normalised pause-reason key. The dispatch path uses the
    # key for routing/filtering (frontend can highlight "filament_runout"
    # uniformly regardless of which exact HMS variant fired); the
    # human-readable text comes from ``HMS_ERROR_DESCRIPTIONS`` so we don't
    # double-maintain copy.
    "0300_8001": "user",
    "0300_8004": "filament_runout",
    "0300_8015": "filament_runout",
    "07FE_8030": "filament_runout",
    "07FF_8030": "filament_runout",
    "0300_800F": "door_open",
    "0300_8042": "door_open",
    "0300_804B": "door_open",
    "0500_8089": "presence_check",
    "0300_8013": "file_pause_command",
    "0300_8002": "ai_first_layer_defect",
    "0300_8003": "ai_spaghetti",
    "0300_800A": "ai_spaghetti",
    "0300_8017": "foreign_object",
}

# Fallback copy for the normalised reason keys, used when the catalogue has no
# description for the code — which since the catalogue went to 14 models means,
# in practice, BamDude's OWN pauses (plate objects, Obico) that raise no HMS
# code at all.
#
# ⚠️ **This table is the last resort, not the source.** The strings live in
# ``data/pause_reasons_{en,uk}.json`` and are read through ``t()``; the dict
# below answers only when a key is missing there, because ``t()`` returns the
# KEY on a miss and "filament_runout" in front of an operator is worse than
# English prose.
PAUSE_REASON_LABELS: dict[str, str] = {
    "user": "Paused by user",
    "filament_runout": "Filament runout",
    "door_open": "Door / cover open",
    "presence_check": "Presence-check failed",
    "file_pause_command": "G-code pause command",
    "ai_first_layer_defect": "AI: first-layer defect",
    "ai_spaghetti": "AI: spaghetti / pile-up",
    "foreign_object": "Foreign object on heatbed",
    "plate_objects": "Objects detected on plate",
    "plate_check_unavailable": "Plate check unavailable",
    "hms_other": "HMS error",
    "unknown": "Unknown",
}


def _label(key: str, lang: str) -> str:
    """The generic reason text for a normalised key, in ``lang``.

    Its own namespace rather than ``notification_templates`` on purpose: that
    file seeds a DB table of templates, and a pause reason is not a template.
    ``measurements`` is the precedent — a small file read only through ``t()``.
    """
    from backend.app.i18n import t

    text = t(lang, "pause_reasons", key)
    return PAUSE_REASON_LABELS.get(key, key) if text == key else text


def _describe(device: str, short_code: str, lang: str) -> str | None:
    """Bambu's own text for a code, or ``None``.

    ⚠️ ``device`` may be empty — a pause can be classified before we know which
    machine it came from. Then there is no description and the caller falls back
    to its generic label, which is exactly what happened for every code before
    this catalogue existed.

    ⚠️ ``lang`` is not optional on purpose. It used to be omitted here, and the
    default quietly made every pause reason English — in the app and in
    Telegram — while the same catalogue served the error dialog in Ukrainian
    correctly, because that caller did pass it. A parameter that defaults to a
    language is a parameter that gets forgotten.
    """
    from backend.app.services.hms_catalogue import describe

    return describe(device, None, short_code.replace("_", ""), lang) if device else None


def classify_pause_reason(
    hms_codes: list[str] | None,
    expected_reason: str | None = None,
    device: str = "",
    lang: str | None = None,
) -> tuple[str, str, str | None]:
    """Resolve a pause's normalised reason key + human-readable text.

    Args:
        hms_codes: HMS codes currently active on the printer, in the
            ``MMMM_EEEE`` short form this module is keyed by — i.e.
            ``[e.short_code for e in PrinterState.hms_errors]``. May be ``None``.
            ⚠️ Not ``HMSError.code``: that is ``0x8004`` and matches no key here.
        expected_reason: Reason hint planted by an internal pause-trigger
            (e.g. plate-detect setting ``"plate_objects"`` before issuing
            the pause command). Wins over HMS classification when set —
            internal pauses don't always raise an HMS code, and when they
            do the HMS code is generic ("paused by user").
        lang: Language for the HMS description. Defaults to the system
            language held in process memory — this runs on the sync MQTT
            push path, which cannot await a settings read.

    Returns:
        ``(reason_code, reason_label, hms_code)`` — ``reason_code`` is the
        normalised key for routing/filtering; ``reason_label`` is the
        operator-facing string used in notification ``{reason}`` variable;
        ``hms_code`` is the matched HMS code or ``None``.
    """
    if lang is None:
        from backend.app.i18n import current_language

        lang = current_language()

    if expected_reason and expected_reason in PAUSE_REASON_LABELS:
        return expected_reason, _label(expected_reason, lang), None

    if hms_codes:
        for code in hms_codes:
            normalised = code.upper()
            if normalised in PAUSE_REASON_CODES:
                key = PAUSE_REASON_CODES[normalised]
                # Prefer the precise HMS description over the generic label —
                # operators want to see "The door seems to be open, so
                # printing was paused." not just "Door / cover open".
                desc = _describe(device, normalised, lang) or _label(key, lang)
                return key, desc, normalised
        # Unknown HMS code — surface the first one so operators can search
        # for it instead of getting a useless "Unknown".
        first = hms_codes[0].upper()
        desc = _describe(device, first, lang) or _label("hms_other", lang)
        return "hms_other", desc, first

    return "unknown", _label("unknown", lang), None


# ---------------------------------------------------------------------------
# Runout classification (spec: docs/superpowers/specs/2026-08-23-filament-
# usage-accuracy-design.md §2). ⚠️ FULL ecodes only — the short ``MMMM_EEEE``
# form collapses distinct errors: ``12FF2000_00020001`` (holder ran out) and
# ``12FF8000_00020001`` (tangled/stuck) both shorten to ``12FF_0001``, observed
# live on an A1 mini 2026-08-23. A jam must never classify as a ZEROING
# runout (it gets at most the ``ambiguous`` kind — timeline marker only), and
# a spool whose slot was guessed is never zeroed — so unknown codes return
# None and ambiguity is an explicit kind, not a fallthrough.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RunoutMatch:
    kind: str  # pause | autoswitch | external | ambiguous
    scope: str  # ams_slot | ams_unit | rack_slot | external | generic
    slot_in_unit: int | None  # 0-3 for ams_slot scope, 0-8 for rack_slot (the slot of the rack AMS)
    external_tray: int | None  # 247-255 for external scope (the input id the code names)
    transitional: bool  # purge-phase codes fold into the slot's existing event
    #: False for a code that names no source ("the filament specified in the slicer has been
    #: used up", ``07FF8030``): a direct rack never pins it on the PrintTool its unit byte reads as.
    names_source: bool = True
    #: The AMS unit the code names (``07uu`` / ``12uu`` → ``uu``, ``18uu`` → AMS-HT ``128 + uu``),
    #: the 8-char twin ``07uu8011`` included; None when the code names none. The resolver takes it
    #: only when the printer lists that unit.
    unit: int | None = None


# 16-char hms[] family, modules 07 (AMS, units 00-07 = A-H), 18 (AMS-HT, units 00-07) and 12
# (the A1 family's AMS Lite, units 00-03; catalogues 030 / 039 / 26A, part 2k only):
# part 2k names slot k inside the unit the unit byte names (BS catalogues: "AMS B Slot 4" is
# 0701_23); parts 71-73 name the slot of a feed failure (``00020005``; 70 is the unit's, see
# below) or a failed pull-out (``00020001``, no runout), and ``70`` + ``00020007`` is the unit's
# "put a new filament into the same slot".
_AMS_SLOT_RUNOUT_SUFFIXES: dict[str, tuple[str, bool]] = {
    "00020001": ("pause", False),  # ran out, waiting for a new filament
    "00030002": ("autoswitch", False),  # ran out, switched to the backup slot
    "00030001": ("pause", True),  # ran out, purging the old filament
    "00020005": ("pause", True),  # ran out, purge went abnormal
}

# 16-char external family ``07Fx_2000`` (x = the input id: FE / FF on every printer — left /
# right or the only one — and F7-FD on a direct rack, PrintTool 9-3). Kind ``external``, as its
# 8-char twin ``07Fx8011`` gives — never the AMS table's ``pause``: hms[] entries are read
# before print_error and the first match decides the episode's kind (N01 D §7, review D1-02).
_EXTERNAL_RUNOUT_SUFFIXES: dict[str, tuple[str, bool]] = {
    "00020001": ("external", False),  # external filament (for PrintTool n) has run out
    "00030002": ("autoswitch", False),  # PrintTool n ran out, switched to a slot with the same filament
    "00020005": ("external", True),  # ran out, purging the old filament failed
}

# 8-char print_error path: device byte + unit byte + error half.
_EXTERNAL_ERROR_HALVES = ("8011", "801A", "8030", "C030")
# Halves whose text names no source: "The filament specified in the slicer has been used up".
_UNNAMED_SOURCE_HALVES = ("8030", "C030")
# A direct rack's per-PrintTool inputs other than 254 / 255 (BS62 catalogues 32X / 331).
_RACK_INPUT_UNITS = frozenset(f"F{x}" for x in "789ABCD")
_RACK_SLOT_DIGITS = "012345678"
_AMS_SLOT_DIGITS = "0123"
# Units 00-07 of modules 07 (AMS A-H) and 18 (AMS-HT A-H), 00-03 of module 12 (AMS Lite), as
# the catalogues name them.
_AMS_UNIT_BYTES = frozenset(f"0{x}" for x in "01234567")
_LITE_UNIT_BYTES = frozenset(f"0{x}" for x in "0123")


def _ams_unit_of(code: str) -> int | None:
    """The AMS unit a code names: ``07uu`` / ``12uu`` → ``uu``, ``18uu`` → AMS-HT ``128 + uu``.

    The same bytes in a 16-char code and its 8-char twin (``0701_2300…`` / ``07018011``).
    """
    if code[:2] == "12":
        return int(code[2:4], 16) if code[2:4] in _LITE_UNIT_BYTES else None
    if code[2:4] not in _AMS_UNIT_BYTES:
        return None
    if code[:2] == "07":
        return int(code[2:4], 16)
    if code[:2] == "18":
        return AMS_HT_FIRST_ID + int(code[2:4], 16)
    return None


def classify_runout_ecode(full_code: str) -> RunoutMatch | None:
    """Classify a FULL ecode as a runout signal, or ``None`` for everything else.

    16-char codes come from the ``hms[]`` path (``HMSError.full_code``), 8-char
    ones from ``print_error``. Kinds: ``pause`` (printer waits for filament),
    ``autoswitch`` (AMS backup took over, no pause), ``external`` (spool holder
    / external feed), ``ambiguous`` (a unit-less generic code — journal
    timeline only, never a zero correction).
    """
    code = (full_code or "").upper()

    if len(code) == 16:
        unit = _ams_unit_of(code)
        if unit is not None and code[6:8] == "00" and code[5] in _AMS_SLOT_DIGITS:
            part, slot = code[4], int(code[5])
            if part == "2" and code[8:] in _AMS_SLOT_RUNOUT_SUFFIXES:
                kind, transitional = _AMS_SLOT_RUNOUT_SUFFIXES[code[8:]]
                return RunoutMatch(kind, "ams_slot", slot, None, transitional, unit=unit)
            if part == "7" and code[8:] == "00020005":
                # "Failed to feed the AMS B Slot 4 filament" (BS62 catalogues, H3C / P3C
                # included): a feed failure, not a runout. A reel's end can present as one, so a
                # timeline marker — never a zero correction, the A1 holder jam's rule and the
                # rack's 2A0k8006 (N01 D acceptance A1-01). Part 7k's 00020001 ("Failed to pull
                # out the filament") is no runout at all and falls through to None.
                # Parts 71-73 name slots 2-4 in every catalogue that has them; 70 names slot 1
                # only in the newer ones — on the X1 / P1 (00M, 00W, 01P, 01S, 03W) it is "Failed
                # to feed the filament outside the AMS", so 70 stays the unit's.
                if slot == 0:
                    return RunoutMatch("ambiguous", "ams_unit", None, None, False, unit=unit)
                return RunoutMatch("ambiguous", "ams_slot", slot, None, False, unit=unit)
            if part == "7" and slot == 0 and code[8:] == "00020007":
                # Unit-scoped generic ("put a new filament into the same slot in
                # AMS") — the paired non-transitional per-slot code carries the
                # boundary, this one only confirms it.
                return RunoutMatch("pause", "ams_unit", None, None, True, unit=unit)
            return None
        if code.startswith("12FF20") and code[8:] in ("00020001", "00020002"):
            # A1-family spool holder: ran out / empty. 12FF80xx is the jam half.
            return RunoutMatch("external", "external", None, 254, False)
        if code.startswith("12FF80") and code[8:] == "00020001":
            # A1-family holder jam ("may be tangled or stuck") — the other half
            # of the reused 12FF_0001 short form. A reel's taped tail presents
            # as a jam, and the human may answer it with a fresh spool (measured
            # live 2026-08-25: replaced + reassigned mid-pause, and the journal
            # had nothing to attach the assignment to). Ambiguous puts the
            # timeline marker in so that assignment becomes a spool_loaded
            # boundary — never a zero correction, and untangle-and-resume with
            # the same reel journals no boundary at all.
            return RunoutMatch("ambiguous", "external", None, 254, False)
        if code.startswith("2A00") and code[5] in _RACK_SLOT_DIGITS and code[6:8] == "00":
            # A direct rack's AMS 3H / 3P (module 2A, BS62 catalogues 32X / 331): part 2k is
            # slot k with the AMS suffixes, part 7k the slot's "load new filament into the
            # same slot, then Continue" — it confirms the per-slot code, like 0700_70.
            slot = int(code[5])
            if code[4] == "2" and code[8:] in _AMS_SLOT_RUNOUT_SUFFIXES:
                kind, transitional = _AMS_SLOT_RUNOUT_SUFFIXES[code[8:]]
                return RunoutMatch(kind, "rack_slot", slot, None, transitional)
            if code[4] == "7" and code[8:] == "00020007":
                return RunoutMatch("pause", "rack_slot", slot, None, True)
            return None
        if (
            (code[:2] == "07" and (code[2:4] in _RACK_INPUT_UNITS or code[2:4] in ("FE", "FF")))
            or (code[:2] == "18" and code[2:4] in ("FE", "FF"))
        ) and code[6:8] == "00":
            # 18FE / 18FF: "External filament of left / right extruder has run out" in the AMS-HT
            # module's numbering, as its 8-char twin 18FE8011 already reads.
            tray = int(code[2:4], 16)
            if code[4:6] == "20" and code[8:] in _EXTERNAL_RUNOUT_SUFFIXES:
                kind, transitional = _EXTERNAL_RUNOUT_SUFFIXES[code[8:]]
                return RunoutMatch(kind, "external", None, tray, transitional)
            if code[4:6] == "70" and code[8:] == "00020007":
                # "Filament ran out from PrintTool n. Put new filament into the same PrintTool."
                return RunoutMatch("external", "external", None, tray, True)
        return None

    if len(code) == 8:
        device, unit, half = code[:2], code[2:4], code[4:]
        if code == "03008015":
            return RunoutMatch("external", "external", None, 254, False)
        if code == "03008004":
            return RunoutMatch("ambiguous", "generic", None, None, False)
        if device == "2A" and unit[0] == "0" and unit[1] in _RACK_SLOT_DIGITS:
            slot = int(unit[1])
            if half in ("8011", "801A"):
                return RunoutMatch("pause", "rack_slot", slot, None, False)
            if half == "8006":
                # P3C: "has run out or is not inserted"; H3C: "Failed to feed the filament into
                # AMS 3H slot k". A reel's end can present as a failed feed — a timeline marker,
                # never a zero correction (the A1 holder jam's rule, review D1-01).
                return RunoutMatch("ambiguous", "rack_slot", slot, None, False)
            return None
        if device in ("07", "12", "18"):
            if unit == "FE" and half in _EXTERNAL_ERROR_HALVES:
                return RunoutMatch("external", "external", None, 254, False, half not in _UNNAMED_SOURCE_HALVES)
            if unit == "FF" and half in _EXTERNAL_ERROR_HALVES:
                # H2-series FF is the right/aux external; on the A1 family the
                # holder is the only external feed and reports as 254.
                tray = 254 if device == "12" else 255
                return RunoutMatch("external", "external", None, tray, False, half not in _UNNAMED_SOURCE_HALVES)
            if device == "07" and unit in _RACK_INPUT_UNITS and half in ("8011", "801A"):
                # A direct rack's input of PrintTool 3-9 (BS62 32X / 331): never "an AMS unit".
                return RunoutMatch("external", "external", None, int(unit, 16), False)
            if half in ("8011", "801A") and unit not in ("FE", "FF") and unit not in _RACK_INPUT_UNITS:
                # The twin names its unit in the same byte: the resolver takes the loaded tray
                # only when it is that unit's (acceptance R1-02), so a twin beside another unit's
                # slot code adds no second episode on the tray that is feeding.
                return RunoutMatch("pause", "ams_unit", None, None, False, unit=_ams_unit_of(code))
        return None

    return None
