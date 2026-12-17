"""3MF file parsing utilities for filament tracking.

This module provides functions to parse Bambu Lab 3MF files and extract
per-layer filament usage data from the embedded G-code. This enables
accurate partial usage reporting for multi-material prints.
"""

import io
import json
import logging
import math
import re
import zipfile
import zlib
from collections.abc import Iterable
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path

# Parsing goes through defusedxml; the element type it hands back is the
# stdlib one, and defusedxml does not re-export it, so annotations name it
# directly.
from xml.etree.ElementTree import Element as XmlElement

import defusedxml.ElementTree as ET
from defusedxml import DefusedXmlException

logger = logging.getLogger(__name__)
_ZIP_FILE_TYPE = zipfile.ZipFile

# What reading one entry of a 3MF can raise beyond a missing name: a damaged
# archive (a bad CRC included), a truncated or corrupt deflate stream, a
# compression ``zipfile`` cannot read, and the I/O under them.
ZIP_READ_ERRORS = (zipfile.BadZipFile, OSError, EOFError, zlib.error, NotImplementedError)

# Flags newer Bambu Studio writes on each plate filament in slice_info. Any one
# "true" means the G-code switches to that filament, however little it prints.
_SLICER_USED_FLAGS = ("directly_used", "used_for_object", "used_for_support")


def slice_filament_is_used(
    filament_elem: XmlElement, used_grams: float, mix_components: frozenset[int] = frozenset()
) -> bool:
    """Does the printed plate feed this slice_info ``<filament>``? (upstream #3939)

    Weighed above 0 g, or marked used by the slicer: a support filament can
    print so little that ``used_g`` rounds to 0.00 while the G-code still
    switches to it, and an AMS mapping without it fails on the printer with
    "Failed to get AMS mapping table". A 0 g filament the slicer does not mark
    is one the plate does not use – unless it is a component of a mix the
    plate prints (``mix_components``, ``mixed_filaments.plate_mix_components``
    of the plate): a 90/10 mix on a small label weighs its 10 % at 0 g, and
    the mapping needs that spool all the same. Every caller names the plate's
    components (``test_mixed_filament_readers``).

    The readers that ask what the plate needs and shows (requirements, mapping,
    routing, the preview colours, the plate lists) take this; the readers that
    weigh (``printed_weight``, the archive's colour and type summaries) keep
    ``used_g``.
    """
    if used_grams > 0:
        return True
    if any((filament_elem.get(flag) or "").strip().lower() == "true" for flag in _SLICER_USED_FLAGS):
        return True
    try:
        return int(filament_elem.get("id") or "") in mix_components
    except ValueError:
        return False


# Keys in ``Metadata/project_settings.config`` that Bambu Studio writes an
# "inherit / unset" marker into, mapped to the marker it uses for that key. The
# slicer CLI's ``StaticPrintConfig`` validator runs against the embedded
# settings BEFORE ``--load-settings`` overrides apply, so a marker the CLI's own
# range check rejects makes it exit before our presets are ever consulted.
#
# Two conventions, two markers (upstream 9a837d19):
#   "-1" — inherit from the parent process preset (#1201, MakerWorld P2S 3MFs);
#   "0"  — "use the object's filament", Bambu Studio's default for the three
#          feature-filament indices (#3030). Bambu Studio and OrcaSlicer 2.4+
#          accept 0; OrcaSlicer 2.3 and earlier used a 1-based scheme and
#          reject it — and sidecar images are version-tagged.
# The key is REMOVED, not rewritten: the CLI then uses its own compiled default,
# which is 0 where 0 was legal and 1 on the older builds — "the active filament"
# either way. Allowlisted, never "strip every marker-shaped value": z_offset,
# translations, a filament index somebody really set, a raft field at 0 — all
# legitimate. The buckets must not bleed. Add entries as reports surface: the
# slicer names the offending field ("<field>: <value> not in range [...]").
PROJECT_SETTINGS_SENTINELS: dict[str, str] = {
    "raft_first_layer_expansion": "-1",
    "tree_support_wall_count": "-1",
    "prime_tower_brim_width": "-1",
    "wall_filament": "0",
    "sparse_infill_filament": "0",
    "solid_infill_filament": "0",
}

PROJECT_SETTINGS_PATH = "Metadata/project_settings.config"


# One G-code line, at most. Streaming bounds memory per line only: a member
# with no line ends would otherwise become one string as large as the member
# (up to the 1 GiB G-code limit). Real lines are short — moves are tens of
# bytes, the config block's longest values a few KB — so 1 Mi chars is far
# above any slicer's output and far below a memory problem.
_MAX_GCODE_LINE_CHARS = 1 << 20


def _bounded_gcode_lines(text: io.TextIOBase) -> Iterable[str]:
    """Yield the lines of a text stream; refuse a line over the bound."""
    while True:
        line = text.readline(_MAX_GCODE_LINE_CHARS + 1)
        if not line:
            return
        if len(line) > _MAX_GCODE_LINE_CHARS:
            raise ValueError(f"G-code line longer than {_MAX_GCODE_LINE_CHARS} characters")
        yield line


def _is_sentinel(value: object, sentinel: str) -> bool:
    """Does ``value`` carry ``sentinel``, as text or as a JSON number?

    Bambu Studio writes every value as a string, but a 3MF round-tripped
    through another tool can carry a number. ``bool`` is excluded: it is an
    ``int`` subclass, and ``False`` must never match a ``0`` marker.
    """
    if isinstance(value, bool):
        return False
    if isinstance(value, (str, int)):
        return str(value) == sentinel
    return False


MODEL_SETTINGS_PATH = "Metadata/model_settings.config"

# One ``<metadata key=".." value=".."/>`` line of a model_settings.config, its
# value taken greedily up to the line's closing ``"/>``. Bambu Studio writes
# each on a line of its own.
_METADATA_VALUE_LINE = re.compile(rb'^(\s*<metadata key="[^"]*" value=")(.*)("\s*/>\s*)$')


def repair_model_settings_xml(data: bytes) -> bytes:
    """A ``model_settings.config`` with the quotes inside its values escaped (upstream #3898).

    Bambu Studio's command-line slicer, given settings files, copies the
    process settings onto every object and writes a list value with its own
    quotes unescaped: ``value=""Bambu Lab H3C 0.4 nozzle""`` (BambuStudio#9699).
    The XML then does not parse: Bambu Studio and its slicer refuse the file,
    and our own readers lose the plate and object names and the slots a plate
    prints with. Each such value gets its inner ``"`` written as ``&quot;``,
    which is what the value means.

    Returns ``data`` unchanged when it parses already, or when the repair
    would not make it parse – a file the safe parser refuses (a DOCTYPE with
    entities, which no slicer writes) included.
    """
    try:
        ET.fromstring(data)
        return data
    except ET.ParseError:
        pass
    except DefusedXmlException:
        return data
    lines = data.split(b"\n")
    repaired_lines = 0
    for index, line in enumerate(lines):
        match = _METADATA_VALUE_LINE.match(line)
        if match and b'"' in match.group(2):
            lines[index] = match.group(1) + match.group(2).replace(b'"', b"&quot;") + match.group(3)
            repaired_lines += 1
    if not repaired_lines:
        return data
    repaired = b"\n".join(lines)
    try:
        ET.fromstring(repaired)
    except (ET.ParseError, DefusedXmlException):
        return data
    logger.info("model_settings.config: escaped the quotes in %d value(s) the slicer wrote unescaped", repaired_lines)
    return repaired


def read_model_settings(zf: zipfile.ZipFile) -> XmlElement:
    """A 3MF's ``model_settings.config``, parsed through :func:`repair_model_settings_xml`.

    Raises ``KeyError`` when the archive has none, ``ParseError`` when it
    does not parse even after the repair, and ``DefusedXmlException`` when the
    safe parser refuses it (a DOCTYPE with entities: the repair leaves such a
    file as it is).
    """
    return ET.fromstring(repair_model_settings_xml(zf.read(MODEL_SETTINGS_PATH)))


def repair_3mf_model_settings(zip_bytes: bytes) -> bytes:
    """``zip_bytes`` with its ``model_settings.config`` repaired (:func:`repair_model_settings_xml`).

    Every other entry is kept byte for byte. Returns the input unchanged when
    nothing needs repairing, and for anything that is not a readable zip.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zin:
            if MODEL_SETTINGS_PATH not in zin.namelist():
                return zip_bytes
            original = zin.read(MODEL_SETTINGS_PATH)
            repaired = repair_model_settings_xml(original)
            if repaired is original:
                return zip_bytes
            dst = io.BytesIO()
            with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
                for item in zin.infolist():
                    zout.writestr(item, repaired if item.filename == MODEL_SETTINGS_PATH else zin.read(item.filename))
            return dst.getvalue()
    except (zipfile.BadZipFile, OSError):
        return zip_bytes


def sanitize_project_settings_sentinels(zip_bytes: bytes) -> bytes:
    """Strip the allowlisted inherit/unset markers from a 3MF's ``project_settings.config``.

    Only a key from ``PROJECT_SETTINGS_SENTINELS``, and only when it holds that
    key's marker. The rest of the config — and every other zip entry — is
    preserved; the file still parses, so ``StaticPrintConfig`` initialises and
    the slicer falls back to ``--load-settings`` or its own default for the
    removed key. Returns the input bytes unchanged whenever there is nothing to
    do or the file cannot be read, so callers pass the result on blind. Used by
    the real slice AND the preview slice (upstream 9a837d19).
    """
    from io import BytesIO

    try:
        with zipfile.ZipFile(BytesIO(zip_bytes), "r") as zin:
            if PROJECT_SETTINGS_PATH not in zin.namelist():
                return zip_bytes
            try:
                config = json.loads(zin.read(PROJECT_SETTINGS_PATH).decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                return zip_bytes
            if not isinstance(config, dict):
                return zip_bytes
            removed = {
                key: sentinel
                for key, sentinel in PROJECT_SETTINGS_SENTINELS.items()
                if _is_sentinel(config.get(key), sentinel)
            }
            if not removed:
                return zip_bytes
            for key in removed:
                config.pop(key, None)
            patched = json.dumps(config)
            logger.info(
                "3MF sanitiser: removed inherit markers %s — the slicer uses its defaults for those keys",
                sorted(f"{key}={sentinel}" for key, sentinel in removed.items()),
            )
            dst = BytesIO()
            with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
                for item in zin.infolist():
                    if item.filename == PROJECT_SETTINGS_PATH:
                        zout.writestr(item, patched)
                    else:
                        zout.writestr(item, zin.read(item.filename))
            return dst.getvalue()
    except (zipfile.BadZipFile, OSError):
        return zip_bytes


def _zip_source(source: Path | zipfile.ZipFile):
    """Internal read seam; an owned archive stays open across extractors."""
    return nullcontext(source) if isinstance(source, _ZIP_FILE_TYPE) else zipfile.ZipFile(source, "r")


# Default filament properties
DEFAULT_FILAMENT_DIAMETER = 1.75  # mm
DEFAULT_FILAMENT_DENSITY = 1.24  # g/cm³ (PLA)


# BambuStudio serialises bool config options as string "1"/"0" in
# project_settings.config, but forks and older versions occasionally write real
# booleans or ints — so accept anything that is not unambiguously falsy.
#
# ⚠️ A MISSING key counts as off: a 3MF that never declares ``enable_support``
# gives no support intent to act on.
_SUPPORTS_DISABLED_VALUES = (False, 0, "0", "false", "False", "", None)


def supports_enabled_in_config(cfg: dict[str, object]) -> bool:
    """Whether a 3MF's ``project_settings.config`` has supports switched on.

    What the slice route's process-preset carry-over (#1881) asks: it carries
    the support keys of a file with supports on. Whether the support slots
    print at all is a wider question, :func:`support_material_in_config`.
    """
    return cfg.get("enable_support") not in _SUPPORTS_DISABLED_VALUES


#: The support settings a slice with profiles carries from a file over the picked process preset (#1881).
SUPPORT_CARRY_KEYS = ("enable_support", "support_filament", "support_interface_filament", "support_type")


def support_carry(cfg: dict[str, object]) -> dict[str, object]:
    """What a slice with profiles carries from the file's settings over the picked process preset (#1881).

    Bambu's shipped process presets switch supports off, and ``--load-settings``
    replaces the file's: without the carry a file with supports on – PVA in its
    interface slot – slices with none. One way only: a file with supports off
    carries nothing, so a preset that switched them on keeps them. Older key
    names are carried under their current ones (:func:`normalise_slot_keys`),
    as the slicer reads them. The slice route lays this over the process JSON,
    less the keys the person unticked among the designer's (#2942); the Slice
    dialog lays it over the preset's values the same way.
    """
    cfg = normalise_slot_keys(cfg)
    if not supports_enabled_in_config(cfg):
        return {}
    return {key: cfg[key] for key in SUPPORT_CARRY_KEYS if key in cfg}


def _counts_layers(value: object) -> bool:
    """A layer count (``raft_layers``, ``enforce_support_layers``) above 0.

    A one-element list is unwrapped by the caller, :func:`process_slots_in_config`.
    """
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return False
    try:
        return int(value) > 0
    except ValueError:
        return False


def support_material_in_config(cfg: dict[str, object]) -> bool:
    """Whether these settings print support material, so the support slots print.

    Bambu Studio's ``has_support_material()`` (OrcaSlicer's is the same):
    supports switched on, support enforced for the first layers
    (``enforce_support_layers`` > 0), or a raft (``raft_layers`` > 0) – a raft
    prints with the support filaments while ``enable_support`` is off.
    """
    return (
        supports_enabled_in_config(cfg)
        or _counts_layers(cfg.get("enforce_support_layers"))
        or _counts_layers(cfg.get("raft_layers"))
    )


# A plate holds a handful of slicer pauses; this only bounds a hostile file.
MAX_PAUSE_POINTS = 512


class GcodeLayerScan(dict):
    """The per-layer usage map, plus the slicer pauses the same pass met.

    ``pause_points`` is ``((layer, slicer_minutes_left | None), ...)`` in print
    order: one point per layer that holds a slicer pause (``M400 U1`` --
    BambuStudio's and OrcaSlicer's ``machine_pause_gcode``), with the last
    normal-mode ``M73 R`` read before it. It is empty when the layer numbers
    cannot be compared with a live layer counter: a plate printed object by
    object restarts them for each object.
    """

    pause_points: tuple[tuple[int, int | None], ...] = ()


def parse_gcode_layer_filament_usage(gcode_content: str | Iterable[str]) -> GcodeLayerScan:
    """Parse G-code to extract per-layer, per-filament cumulative extrusion in mm.

    This function tracks filament extrusion across layers and tool changes,
    building a cumulative usage map that can be used to calculate partial
    usage at any layer.

    Args:
        gcode_content: The raw G-code content as a string

    Returns:
        A nested dictionary mapping layer numbers to filament usage:
        {layer: {filament_id: cumulative_mm}, ...}

    Example:
        {0: {0: 125.5}, 1: {0: 250.0, 1: 50.0}, 2: {0: 375.0, 1: 150.0}}

        This shows:
        - Layer 0: filament 0 used 125.5mm cumulative
        - Layer 1: filament 0 used 250mm cumulative, filament 1 used 50mm
        - Layer 2: filament 0 used 375mm cumulative, filament 1 used 150mm

    G-code commands parsed:
        - M73 L<layer>: Layer change marker
        - M620 S<filament>: Filament/tool change (S255 = unload)
        - M82/M83: Absolute or relative E coordinates (default: relative)
        - G92 E<position>: Set the E coordinate without feeding filament
        - G0/G1/G2/G3 E<amount>: Extrusion moves
        - M400 U1 / M73 R<minutes>: slicer pauses (see ``GcodeLayerScan``)
    """
    layer_filaments = GcodeLayerScan()
    # Pauses do not depend on the extrusion mode or on a comment being skipped:
    # they are collected by this pass and attached to whatever it returns.
    pauses: list[tuple[int, int | None]] = []
    paused_layers: set[int] = set()
    seen_layer = False
    comparable_layers = True  # False once the numbers restart or the file says "by object"
    slicer_minutes_left: int | None = None
    absolute_extrusion = False
    e_position = 0.0  # the E coordinate, for absolute extrusion (M82)
    current_layer = 0
    active_filament: int | None = None
    cumulative_extrusion: dict[int, float] = {}  # filament_id -> total mm

    # A string is split here; an iterable of lines (a streamed archive member,
    # see ``extract_layer_filament_usage_from_3mf``) is read as it comes — the
    # whole G-code is never held at once. Each line is stripped below, so a
    # streamed line's own line end changes nothing.
    lines = gcode_content.splitlines() if isinstance(gcode_content, str) else gcode_content
    for line in lines:
        line = line.strip()
        if not line:
            continue

        # Handle comments - skip but check for layer markers
        if line.startswith(";"):
            # Some slicers use comment-based layer markers
            # e.g., "; CHANGE_LAYER" or ";LAYER_CHANGE"
            if comparable_layers and "print_sequence" in line:
                key, _, value = line.lstrip("; ").partition("=")
                if key.strip() == "print_sequence" and value.strip().lower() == "by object":
                    comparable_layers = False
            continue

        # Split line into command and inline comment
        if ";" in line:
            line = line.split(";")[0].strip()

        # Extract command and parameters
        parts = line.split()
        if not parts:
            continue
        cmd = parts[0].upper()

        # Layer change: M73 L<layer>
        # Bambu printers use M73 with L parameter for layer indication
        if cmd == "M73":
            for part in parts[1:]:
                part_upper = part.upper()
                if part_upper.startswith("L"):
                    try:
                        new_layer = int(part[1:])
                        # Save current state before layer change
                        if cumulative_extrusion:
                            layer_filaments[current_layer] = cumulative_extrusion.copy()
                        if seen_layer and new_layer < current_layer:
                            comparable_layers = False
                        seen_layer = True
                        current_layer = new_layer
                    except ValueError:
                        pass  # Skip G-code lines with unparseable layer numbers
                elif part_upper.startswith("R"):
                    # Normal-mode minutes left; the silent mode's ``Q``/``S`` pair is another clock.
                    try:
                        slicer_minutes_left = max(0, int(part[1:]))
                    except ValueError:
                        pass  # A broken value keeps the last good one

        # A slicer pause. One point per layer; before the first layer marker it
        # is part of the start sequence, not a pause on a layer.
        elif cmd == "M400":
            if (
                seen_layer
                and current_layer > 0
                and current_layer not in paused_layers
                and len(pauses) < MAX_PAUSE_POINTS
                and any(part.upper() == "U1" for part in parts[1:])
            ):
                paused_layers.add(current_layer)
                pauses.append((current_layer, slicer_minutes_left))

        # Absolute extrusion (M82): a move's E is a position, so what it feeds is
        # the step from the last position (G92 sets it without feeding). Bambu
        # G-code is relative (M83); other slicers' absolute files used to fall
        # back to the linear estimate (upstream #3716).
        elif cmd in ("M82", "M83"):
            absolute_extrusion = cmd == "M82"
        elif cmd == "G92":
            for part in parts[1:]:
                if part.upper().startswith("E"):
                    try:
                        e_position = float(part[1:])
                    except ValueError:
                        pass  # An unparseable reset keeps the last position

        # Filament change: M620 S<filament>
        # Bambu uses M620 for AMS filament switching
        # S255 means full unload (no active filament)
        elif cmd == "M620":
            for part in parts[1:]:
                part_upper = part.upper()
                if part_upper.startswith("S"):
                    filament_str = part[1:]
                    if filament_str == "255":
                        # Full unload - no active filament
                        active_filament = None
                    else:
                        try:
                            # Extract digits (e.g., "0A" -> 0, "1" -> 1)
                            match = re.match(r"(\d+)", filament_str)
                            if match:
                                active_filament = int(match.group(1))
                        except (ValueError, AttributeError):
                            pass  # Skip unparseable filament switch commands

        # Extrusion moves: G0/G1/G2/G3 with E parameter
        # Only G1 typically has extrusion, but check all for safety
        elif cmd in ("G0", "G1", "G2", "G3"):
            for part in parts[1:]:
                part_upper = part.upper()
                if part_upper.startswith("E"):
                    try:
                        value = float(part[1:])
                    except ValueError:
                        continue  # Skip G-code lines with unparseable extrusion values
                    # The E coordinate advances whether or not a filament is selected.
                    extrusion = value - e_position if absolute_extrusion else value
                    e_position = value if absolute_extrusion else e_position + value
                    # Only count positive extrusion (not retractions)
                    if active_filament is not None and extrusion > 0:
                        current = cumulative_extrusion.get(active_filament, 0)
                        cumulative_extrusion[active_filament] = current + extrusion

    # Save final layer state
    if cumulative_extrusion:
        layer_filaments[current_layer] = cumulative_extrusion.copy()

    if comparable_layers:
        layer_filaments.pause_points = tuple(pauses)
    return layer_filaments


def mm_to_grams(
    length_mm: float,
    diameter_mm: float = DEFAULT_FILAMENT_DIAMETER,
    density_g_cm3: float = DEFAULT_FILAMENT_DENSITY,
) -> float:
    """Convert filament length in mm to weight in grams.

    Uses the formula: mass = volume × density
    where volume = π × r² × length

    Args:
        length_mm: Length of filament in millimeters
        diameter_mm: Filament diameter in millimeters (default: 1.75)
        density_g_cm3: Material density in g/cm³ (default: 1.24 for PLA)

    Returns:
        Weight in grams
    """
    radius_cm = (diameter_mm / 2) / 10  # Convert mm to cm
    length_cm = length_mm / 10  # Convert mm to cm
    volume_cm3 = math.pi * radius_cm * radius_cm * length_cm
    return volume_cm3 * density_g_cm3


def extract_layer_filament_usage_from_3mf(
    file_path: Path | zipfile.ZipFile, plate_id: int | None = None
) -> dict[int, dict[int, float]] | None:
    """Extract per-layer filament usage from a 3MF file's embedded G-code.

    ⚠️ **Pass the plate.** This used to take ``gcode_files[0]`` — the first
    ``.gcode`` member in whatever order the ZIP happens to store them — with a
    comment saying "typically only one per 3MF export". On a multi-plate file
    that is simply untrue, and a Bambu Studio export can store plate 2 first, so
    the per-layer figures were measured against a plate the printer never ran.
    Both inventory backends consume this, so partial-usage tracking and the
    Spoolman debit were wrong together and in the same direction (upstream
    `454457a0`).

    ⚠️ This is the same family as the ``plate_number`` inertness that made Skip
    Objects cancel the wrong part: identifying a plate by position rather than
    by name, and failing silently onto plate 1.

    Falls back to the lowest-numbered plate when no id is given or the named one
    is absent — deterministic, unlike ZIP order, and the same plate the rest of
    the code means by "the first one".

    Args:
        file_path: Path to the 3MF file
        plate_id: 1-based plate the print actually used

    Returns:
        Dictionary mapping layers to filament usage, or None if parsing fails.
        Format: {layer: {filament_id: cumulative_mm}, ...}

        The map is a ``GcodeLayerScan``: its ``pause_points`` are the slicer
        pauses of the plate that was NAMED. The usage fallback to another plate
        never lends that plate's pauses -- a pause is shown against a live
        layer, so it must come from the plate that is printing.
    """
    try:
        with _zip_source(file_path) as zf:
            gcode_files = [f for f in zf.namelist() if f.endswith(".gcode")]
            if not gcode_files:
                return None

            gcode_path = None
            plate_is_named = len(gcode_files) == 1 and not plate_id
            if plate_id:
                wanted = f"plate_{int(plate_id)}.gcode"
                gcode_path = next((f for f in gcode_files if f.endswith(wanted)), None)
                plate_is_named = gcode_path is not None
            if gcode_path is None:
                # Lowest plate number, then name, so the answer never depends on
                # how the archive was written.
                def _plate_no(name: str) -> tuple[int, str]:
                    stem = name.rsplit("/", 1)[-1]
                    digits = "".join(c for c in stem if c.isdigit())
                    return (int(digits) if digits else 1 << 30, name)

                gcode_path = sorted(gcode_files, key=_plate_no)[0]
            # Streamed line by line: reading the member whole held its bytes,
            # their text and a list of every line at once (~1.4 GiB for a
            # 305 MiB plate), which the 1 GiB G-code limit could not afford.
            with zf.open(gcode_path) as member:
                text = io.TextIOWrapper(member, encoding="utf-8", errors="ignore", newline=None)
                # An overlong line raises here and is caught below: the timeline
                # is unavailable, the metadata totals are not touched.
                scan = parse_gcode_layer_filament_usage(_bounded_gcode_lines(text))
            if not plate_is_named:
                scan.pause_points = ()
            return scan
    except Exception:
        return None


def get_cumulative_usage_at_layer(
    layer_usage: dict[int, dict[int, float]],
    target_layer: int,
) -> dict[int, float]:
    """Get cumulative filament usage (in mm) up to and including target_layer.

    Args:
        layer_usage: The output from parse_gcode_layer_filament_usage()
        target_layer: The layer number to get usage for

    Returns:
        Dictionary of {filament_id: cumulative_mm} for each filament used
        up to target_layer. Returns empty dict if no data available.
    """
    if not layer_usage:
        return {}

    # Find the highest recorded layer <= target_layer
    # (we store snapshots at layer changes, so we need the closest one)
    relevant_layers = [layer for layer in layer_usage if layer <= target_layer]
    if not relevant_layers:
        return {}

    max_layer = max(relevant_layers)
    return layer_usage.get(max_layer, {})


def slot_progress_fraction(
    layer_usage: dict[int, dict[int, float]] | None,
    filament_id: int,
    target_layer: int,
) -> float | None:
    """How far along its OWN extrusion timeline a filament is at a layer, 0..1.

    ⚠️ The gcode's E-moves are NOT the whole consumption: flush/purge on a
    filament change happens inside firmware macros (M620/M621) and never
    appears as extrusion in the plate gcode — measured live 2026-08-28 on a
    swap-every-layer print, where the slicer's per-slot totals said 46.35 g
    and the entire gcode E-sum was 6.8 g. Absolute mm→grams therefore
    under-counts swap-heavy prints many times over. The timeline is still
    perfectly good as a PROGRESS measure, so consumers multiply this fraction
    by the slicer's per-slot estimate (which includes the flush model):
    proportional along the way, exact at completion.

    Returns None when there is no usable data for the slot (caller falls back
    to the linear layer-ratio).
    """
    if not layer_usage:
        return None
    final = layer_usage.get(max(layer_usage), {}).get(filament_id, 0)
    if final <= 0:
        return None
    at_layer = get_cumulative_usage_at_layer(layer_usage, target_layer).get(filament_id, 0)
    return min(at_layer / final, 1.0)


def partial_slot_grams(
    filament_usage: list[dict],
    layer_usage: dict[int, dict[int, float]] | None,
    target_layer: int,
) -> dict[int, float]:
    """What each slot of a print that stopped at ``target_layer`` used, in grams.

    The one measure of a stopped print's weight, for BOTH inventory writers
    (``usage_tracker`` and ``spoolman_tracking``): the slicer's per-slot
    estimate times :func:`slot_progress_fraction` — never the G-code's own
    grams, which miss every flush and count every un-retract.

    A slot with no estimate, or one the timeline says nothing about, is absent:
    the caller sizes it some other way (the progress percentage).
    """
    grams: dict[int, float] = {}
    estimates = {u.get("slot_id", 0): u.get("used_g", 0) for u in filament_usage}
    for slot_id, estimate in estimates.items():
        if estimate <= 0:
            continue
        fraction = slot_progress_fraction(layer_usage, slot_id - 1, target_layer)
        if fraction is not None:
            grams[slot_id] = estimate * fraction
    return grams


def extract_filament_properties_from_3mf(file_path: Path | zipfile.ZipFile) -> dict[int, dict]:
    """Extract filament properties (density, diameter, type) from 3MF metadata.

    Args:
        file_path: Path to the 3MF file

    Returns:
        Dictionary mapping filament IDs to their properties:
        {filament_id: {"diameter": 1.75, "density": 1.24, "type": "PLA"}, ...}

        Note: filament_id is 1-based (matches slot_id in slice_info.config)
    """
    properties: dict[int, dict] = {}
    try:
        with _zip_source(file_path) as zf:
            # Try slice_info.config first for filament types
            if "Metadata/slice_info.config" in zf.namelist():
                content = zf.read("Metadata/slice_info.config").decode()
                root = ET.fromstring(content)
                for f in root.findall(".//filament"):
                    try:
                        # id is 1-based in slice_info.config
                        fid = int(f.get("id", 0))
                        properties[fid] = {
                            "type": f.get("type", "PLA"),
                            "diameter": DEFAULT_FILAMENT_DIAMETER,
                            "density": DEFAULT_FILAMENT_DENSITY,
                        }
                    except ValueError:
                        pass  # Skip filament entries with unparseable IDs

            # Try project_settings.config for density values
            if "Metadata/project_settings.config" in zf.namelist():
                content = zf.read("Metadata/project_settings.config").decode()
                try:
                    data = json.loads(content)
                    densities = data.get("filament_density", [])
                    for i, density in enumerate(densities):
                        # project_settings uses 0-based indexing, convert to 1-based
                        fid = i + 1
                        if fid not in properties:
                            properties[fid] = {
                                "type": "",
                                "diameter": DEFAULT_FILAMENT_DIAMETER,
                            }
                        try:
                            properties[fid]["density"] = float(density)
                        except (ValueError, TypeError):
                            properties[fid]["density"] = DEFAULT_FILAMENT_DENSITY
                except json.JSONDecodeError:
                    pass  # Skip malformed project_settings.config JSON
    except Exception:
        pass  # Return whatever properties were collected before the error

    return properties


def _first_settings_id(value: object) -> str | None:
    """A ``*_settings_id`` value is usually a string, occasionally a list (one
    entry per extruder). Return the first non-empty string, else None."""
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, list):
        for item in value:
            if isinstance(item, str) and item.strip():
                return item.strip()
    return None


def extract_embedded_presets_from_3mf(zf: zipfile.ZipFile) -> dict[str, str | None]:
    """Read the printer / process preset names a 3MF project was prepared with.

    BambuStudio / OrcaSlicer write the chosen preset names into
    ``Metadata/project_settings.config`` (``printer_settings_id`` and
    ``print_settings_id``). The SliceModal uses them to default its printer
    and process dropdowns to what the file was sliced for (#1325) instead of
    blindly taking the first listed preset.

    Returns ``{"printer": <name|None>, "process": <name|None>}``. Every failure
    mode (missing config, malformed JSON, unexpected shape) yields ``None``
    values so the modal falls back to its own defaults.
    """
    result: dict[str, str | None] = {"printer": None, "process": None}
    try:
        if "Metadata/project_settings.config" not in zf.namelist():
            return result
        data = json.loads(zf.read("Metadata/project_settings.config").decode())
    except (KeyError, ValueError, OSError):
        return result
    if not isinstance(data, dict):
        return result
    result["printer"] = _first_settings_id(data.get("printer_settings_id"))
    result["process"] = _first_settings_id(data.get("print_settings_id"))
    return result


def extract_embedded_filament_presets_from_3mf(zf: zipfile.ZipFile) -> list[str | None]:
    """The filament preset a 3MF project names for each slot, in slot order.

    ``filament_settings_id`` of ``Metadata/project_settings.config`` — one name
    per filament slot (index 0 is slot 1). The SliceModal offers each as that
    slot's default, as it does the printer and the process
    (:func:`extract_embedded_presets_from_3mf`). A slot that names nothing is
    ``None`` and keeps its place; anything unreadable is an empty list, and the
    modal falls back to its own pick.
    """
    try:
        if "Metadata/project_settings.config" not in zf.namelist():
            return []
        data = json.loads(zf.read("Metadata/project_settings.config").decode())
    except (KeyError, ValueError, OSError):
        return []
    if not isinstance(data, dict):
        return []
    value = data.get("filament_settings_id")
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    return [item.strip() if isinstance(item, str) and item.strip() else None for item in value]


# Bound on the dense slot list. The slot IDs are whatever the file says, so a
# corrupt or hostile 3MF declaring `filament id="50000000"` would otherwise
# allocate a fifty-million-entry list on the dispatch path.
_MAX_DENSE_FILAMENT_SLOTS = 64


def extract_slot_extruders_from_3mf(file_path: Path, plate_id: int | None = None) -> list[int] | None:
    """Per-slot extruder assignment as a dense list, or None.

    Same data as :func:`extract_nozzle_mapping_from_3mf`, reshaped for the
    dispatcher: index 0 is filament slot 1, and a slot this file does not print
    is ``-1``. Nozzle-rack printers (H2C) need it to build the physical
    ``nozzle_mapping`` the firmware expects — without one they fall back to
    picking a nozzle themselves, which can level with one hotend and print with
    another, several millimetres off the bed (upstream #2800).

    ``plate_id`` scopes the answer to the plate actually being dispatched. A
    multi-plate 3MF carries one filament list per plate and they need not agree,
    so without it a slot can take its extruder from a plate this print is not
    going to run.

    Takes a path rather than an open archive because the dispatcher is handling
    the file, not the zip, and a broken file there must not take the print down:
    an unreadable or non-3MF path returns None, and the caller dispatches
    exactly as it did before this existed.
    """
    try:
        with zipfile.ZipFile(file_path) as zf:
            by_slot = extract_nozzle_mapping_from_3mf(zf, plate_id=plate_id)
            if by_slot and _plate_needs_several_rack_nozzles(zf, plate_id):
                return None
    except (zipfile.BadZipFile, OSError) as exc:
        logger.warning("Failed to read nozzle mapping from %s: %s", file_path, exc)
        return None

    if not by_slot:
        return None

    highest_slot = max(by_slot)
    if highest_slot < 1 or highest_slot > _MAX_DENSE_FILAMENT_SLOTS:
        logger.warning(
            "Ignoring nozzle mapping from %s: highest filament slot %s is out of range",
            file_path,
            highest_slot,
        )
        return None
    return [by_slot.get(slot, -1) for slot in range(1, highest_slot + 1)]


@dataclass(frozen=True)
class RackGroup:
    """One filament group on a nozzle-rack plate, and what hotend it needs.

    A group is the slicer's *logical* nozzle. On an H2C the rack carriage hosts
    six of them, so several groups share one extruder index -- exactly the case
    the dispatch path's :func:`_plate_needs_several_rack_nozzles` withholds a
    mapping for, because the physical rack position per group is the
    operator's choice and is stated nowhere in the file.
    """

    group_id: int
    on_rack: bool
    nozzle_diameter: str
    volume_type: str
    # Only a hint, for preferring a rack position already loaded with this
    # colour. Excluded from equality on purpose: two filaments may share a
    # group and differ in colour without the group being contradictory, and
    # the agreement check below must not reject that file.
    filament_color: str = field(default="", compare=False)


@dataclass(frozen=True)
class RackPlan:
    """Everything a rack dispatch needs from the 3MF, short of the choice itself.

    ``slot_groups`` is dense: index 0 is filament slot 1, and a slot the plate
    does not print is ``-1``, matching :func:`extract_slot_extruders_from_3mf`.
    ``groups`` is keyed by group id.
    """

    slot_groups: list[int]
    groups: dict[int, RackGroup]

    @property
    def rack_group_ids(self) -> list[int]:
        """Groups needing a rack position, lowest first, for stable assignment."""
        return sorted(gid for gid, group in self.groups.items() if group.on_rack)

    def group_dicts(self) -> dict[int, dict]:
        """The groups as plain dicts, the form the resolver and the API take.

        Keeps one definition of the shape rather than two that can drift: the
        dispatcher resolves against it and the print dialog renders from it.
        """
        return {
            gid: {
                "on_rack": group.on_rack,
                "nozzle_diameter": group.nozzle_diameter,
                "volume_type": group.volume_type,
                "filament_color": group.filament_color,
            }
            for gid, group in self.groups.items()
        }


def extract_rack_plan_from_3mf(file_path: Path, plate_id: int | None = None) -> RackPlan | None:
    """What a nozzle-rack plate needs per group, or None (upstream #1784, 3954d3a7).

    :func:`extract_nozzle_mapping_from_3mf` answers "which carriage"; the
    dispatch path withholds that answer when a plate needs several hotends off
    one rack. This answers the question underneath it -- which groups exist,
    which of them are rack-bound, and what nozzle each one wants -- so the
    caller can pair it with a chosen rack position and build a mapping the
    other cannot.

    Measured basis (upstream's H2C, 2026-08-14): the same plate was sent twice
    with different rack picks and every member of the two 3MFs was identical
    bar float noise -- ``group_id`` values, the toolchange stream and the
    ``NOZZLE_CHANGE`` markers included. The pick lives only in the dispatched
    ``nozzle_mapping``, so nothing here can or should derive it.

    Returns None whenever the plate cannot be described completely: a partial
    plan would place some slots and leave others at "not printed", which is the
    contradiction the firmware rejects as HMS 0500-4047.

    ⚠️ A filament whose ``used_g`` is exactly 0 is no part of the plan
    (``_known_unused_filament``, the rule ``extract_nozzle_mapping_from_3mf``
    already follows) -- a divergence from upstream, which reads every listed
    filament and so loses the whole plan to an unused channel without a group.

    Takes a path rather than an open archive for the same reason
    :func:`extract_slot_extruders_from_3mf` does -- the dispatcher is holding
    the file, and a broken one must not take the print down.
    """
    try:
        with zipfile.ZipFile(file_path) as zf:
            return _rack_plan(zf, plate_id=plate_id)
    except (zipfile.BadZipFile, OSError) as exc:
        logger.warning("Failed to read rack plan from %s: %s", file_path, exc)
        return None
    except Exception:
        logger.exception("Unreadable rack plan in %s", file_path)
        return None


def _rack_plan(zf: zipfile.ZipFile, plate_id: int | None) -> RackPlan | None:
    """Body of :func:`extract_rack_plan_from_3mf`, on an already-open archive."""
    names = zf.namelist()
    if "Metadata/project_settings.config" not in names:
        return None
    if "Metadata/slice_info.config" not in names:
        return None

    data = json.loads(zf.read("Metadata/project_settings.config").decode())
    physical_extruder_map = data.get("physical_extruder_map")
    if not physical_extruder_map or len(physical_extruder_map) <= 1:
        return None

    # Which slicer extruder is the rack, taken from the file rather than a
    # constant: the rack is the carriage that can address more than one nozzle.
    # ``extruder_max_nozzle_count`` is ['1', '6'] on an H2C, and reading it here
    # means a future rack of a different size needs no change.
    rack_indices: set[int] = set()
    for index, count in enumerate(data.get("extruder_max_nozzle_count") or []):
        try:
            if int(count) > 1:
                rack_indices.add(index)
        except (TypeError, ValueError):
            return None
    if not rack_indices:
        return None

    si_root = ET.fromstring(zf.read("Metadata/slice_info.config").decode())
    plates = _plates_in_scope(si_root, plate_id)
    group_extruders = _group_extruder_indices(plates)
    if not group_extruders:
        return None

    filament_elems = [
        elem
        for plate in plates
        for elem in plate.findall(".//filament")
        if not _known_unused_filament(elem, _plate_mix_components(plate))
    ]
    if not filament_elems:
        return None

    slot_groups: dict[int, int] = {}
    groups: dict[int, RackGroup] = {}
    for elem in filament_elems:
        group_id_str = elem.get("group_id")
        slot_id_str = elem.get("id")
        if group_id_str is None or not slot_id_str:
            # One ungrouped filament makes the plan partial, and a partial plan
            # dispatches the ungrouped slot as unprinted.
            return None
        try:
            group_id = int(group_id_str)
            slot_id = int(slot_id_str)
        except (TypeError, ValueError):
            return None

        extruder_index = group_extruders.get(group_id)
        if extruder_index is None or not 0 <= extruder_index < len(physical_extruder_map):
            return None

        # Two plates in scope may name the same slot; they must agree, or the
        # dispatched plate is ambiguous.
        if slot_groups.setdefault(slot_id, group_id) != group_id:
            return None

        group = RackGroup(
            group_id=group_id,
            on_rack=extruder_index in rack_indices,
            nozzle_diameter=(elem.get("nozzle_diameter") or "").strip(),
            volume_type=(elem.get("volume_type") or "").strip(),
            filament_color=(elem.get("color") or "").strip(),
        )
        # Filaments sharing a group must want the same hotend, or "the group is
        # one nozzle" is not true and no single position can serve them.
        if groups.setdefault(group_id, group) != group:
            return None

    highest_slot = max(slot_groups)
    if highest_slot < 1 or highest_slot > _MAX_DENSE_FILAMENT_SLOTS:
        return None

    return RackPlan(
        slot_groups=[slot_groups.get(slot, -1) for slot in range(1, highest_slot + 1)],
        groups=groups,
    )


def _plate_needs_several_rack_nozzles(zf: zipfile.ZipFile, plate_id: int | None) -> bool:
    """Whether the plate's nozzle table puts two groups on one extruder (upstream 45dc139c).

    Two groups on one extruder means that extruder is a nozzle rack and the
    plate wants a *different* hotend from it per group. Which dock each group
    takes is the slicer's choice against the rack's live contents and is stated
    nowhere in the file — upstream's plate carried identical diameter and
    volume type on both rack groups, and BambuStudio still dispatched them to
    16 and 18. The #2800 fallback this guards can name only one dock, and
    answering anyway is what printed in mid-air, so it sends no
    ``nozzle_mapping`` and the firmware picks. The per-group pick itself is
    resolved before this path is ever asked (:func:`extract_rack_plan_from_3mf`,
    upstream #1784); the guard stays for the plate that pick could not place.

    ⚠️ Asked only on the dispatch path. Which CARRIAGE each slot prints from is
    known either way — both rack slots are extruder 0 — and routing, the
    archive and the library read that through ``extract_nozzle_mapping_from_3mf``;
    upstream withholds the whole mapping there, which here would refuse the plate
    in routing. A file without a table (every H2D slice) never answers True.
    """
    try:
        if "Metadata/slice_info.config" not in zf.namelist():
            return False
        root = ET.fromstring(zf.read("Metadata/slice_info.config").decode())
    except (KeyError, ET.ParseError, ValueError):  # ValueError covers decode and defusedxml refusals
        return False
    table = _group_extruder_indices(_plates_in_scope(root, plate_id))
    if table and len(set(table.values())) < len(table):
        logger.warning(
            "Omitting nozzle_mapping: groups %s share extruders %s, so the plate needs more than "
            "one nozzle from the rack and their dock positions are not derivable from the file",
            sorted(table),
            sorted(set(table.values())),
        )
        return True
    return False


def _plates_in_scope(si_root: XmlElement, plate_id: int | None) -> list[XmlElement]:
    """The ``<plate>`` elements a lookup should read, narrowed to one if asked.

    A 3MF holds every plate in the project, each with its own filament list, and
    two plates may assign the same slot to different extruders. Falls back to
    every plate when no id is given or none matches, which is what this module
    did before plates were distinguished at all.

    ⚠️ Bambu identifies a plate with ``<metadata key="index" value="N"/>``
    INSIDE ``<plate>``, never a ``plate_idx`` attribute — the same trap that
    made ``plate_number`` inert for months.
    """
    plates = si_root.findall(".//plate")
    if not plates:
        return [si_root]
    if plate_id is None:
        return plates
    for plate in plates:
        for metadata in plate.findall("metadata"):
            if metadata.get("key") != "index":
                continue
            try:
                if int(metadata.get("value") or "") == plate_id:
                    return [plate]
            except (TypeError, ValueError):
                pass
    return plates


def _group_extruder_indices(plates: list[XmlElement]) -> dict[int, int] | None:
    """Map each filament group to the slicer extruder index it prints on.

    ``slice_info.config`` states this directly, as
    ``<nozzle id="<group>" extruder_id="<1-based extruder>"/>``.

    ⚠️ **Reading it is what makes a nozzle-rack printer work.** On every other
    dual-nozzle Bambu the group id IS the extruder index, so it was read as one.
    On the H2C it is not: the rack carriage can host six hotends to the fixed
    carriage's one, so the slicer emits a group per *nozzle* rather than per
    carriage, and a plate can carry groups 0, 1 and 2 against a two-entry
    ``physical_extruder_map``.

    Returns None when the file states no table, or when two plates in scope
    disagree about a group — the caller then keeps treating the group id as the
    extruder index, which is what every H2D file wants and what this module has
    always done.
    """
    table: dict[int, int] = {}
    for plate in plates:
        for nozzle in plate.findall(".//nozzle"):
            try:
                group_id = int(nozzle.get("id") or "")
                extruder_index = int(nozzle.get("extruder_id") or "") - 1
            except (TypeError, ValueError):
                return None
            if extruder_index < 0:
                return None
            if table.setdefault(group_id, extruder_index) != extruder_index:
                return None
    return table or None


def _known_unused_filament(filament: XmlElement, mix_components: frozenset[int]) -> bool:
    """Only explicit zero usage proves a channel irrelevant to nozzle routing -- and not even
    that when the slicer marks the filament used: a support filament weighed at 0.00 g is still
    switched to by the G-code, so its nozzle is part of the plan (upstream #3939); nor for a
    component of a mix its plate prints (``mix_components``)."""
    try:
        used = float(filament.get("used_g"))
    except (TypeError, ValueError):
        return False
    return used == 0 and not slice_filament_is_used(filament, used, mix_components=mix_components)


def _plate_mix_components(plate: XmlElement) -> frozenset[int]:
    from backend.app.utils.mixed_filaments import plate_mix_components

    return plate_mix_components(plate)


def extract_nozzle_mapping_from_3mf(zf: zipfile.ZipFile, plate_id: int | None = None) -> dict[int, int] | None:
    """Extract per-slot nozzle/extruder mapping from a 3MF file.

    On dual-nozzle printers, each used filament slot is assigned
    to a specific nozzle. The slicer may override user preferences when using
    "Auto For Flush" mode, so the actual assignment comes from slice_info.config
    group_id attributes, not from the user's filament_nozzle_map preference.

    Priority:
        1. group_id on <filament> elements in slice_info.config (actual
           assignment), resolved through the file's own group-to-extruder table
        2. when NO filament carries a group_id: ``filament_map`` in
           project_settings.config, the slicer extruder per filament (from 1)

    Both are mapped through physical_extruder_map to get MQTT extruder IDs (0=right, 1=left).

    ``extruder_nozzle_stats`` (which extruders have nozzles) is read only when it has
    an entry per extruder: an H3C project's one entry, sliced for an H2D, put the
    whole plate on the left. Its "one active extruder" shortcut applies only when no
    filament carries a group_id. This deviates from upstream (#3814), whose shortcut
    beats a single group_id: the CLI keeps the source project's stats when the
    machine did not change, so a project designed on one nozzle and sliced with the
    map [2] says both "only the left is active" and group_id=1 — the group is the
    slice's own answer.

    ``filament_nozzle_map`` is never read: in Bambu Studio it is a ``comDevelop``
    nozzle index for printers whose hotend is the extruder, typically ``{1}``, and
    read as an extruder from 0 it put the filament on the right. Priority 2 serves
    Bambu Studio files without group_id; OrcaSlicer always writes group_id, and its
    project ``filament_map`` is not its grouping.

    ⚠️ **Returns None rather than a partial answer** whenever a filament the
    plate prints cannot be placed. The gap does not stay a gap downstream: the
    dense form fills it with -1, which already means "slot not printed", and
    dispatching that against an ``ams_mapping`` that *does* name a tray for the
    slot is a contradiction the firmware rejects outright with HMS 0500-4047,
    "the available hotend quantity or model does not match the sliced file".
    Giving no mapping at all costs only the firmware's own nozzle pick.

    Args:
        zf: An open ZipFile of the 3MF archive
        plate_id: 1-based plate to read, or None for every plate in the file

    Returns:
        Dictionary mapping {slot_id: extruder_id} for dual-nozzle files,
        or None if single-nozzle, missing data, unplaceable, or parse error.
    """
    try:
        if "Metadata/project_settings.config" not in zf.namelist():
            return None

        content = zf.read("Metadata/project_settings.config").decode()
        data = json.loads(content)

        physical_extruder_map = data.get("physical_extruder_map")
        if not physical_extruder_map or len(physical_extruder_map) <= 1:
            return None  # Single-nozzle printer

        # Detect single-active-extruder: dual-nozzle 3MF with only one nozzle installed.
        # extruder_nozzle_stats format: ["Standard#1|High Flow#0", "Standard#0"]
        # Each entry = one extruder. #N = count of nozzles of that type (0 = none).
        active_extruders = []
        stats = data.get("extruder_nozzle_stats") or []
        if isinstance(stats, list) and len(stats) == len(physical_extruder_map):
            for stats_str in stats:
                nozzle_counts = [n.partition("#")[2] for n in str(stats_str).split("|")]
                active_extruders.append(1 if any(c not in ("0", "") for c in nozzle_counts) else 0)

        # Parse slice_info.config once — both the single-active shortcut and the
        # group_id path below read its filament elements. distinct_group_ids tells us
        # whether the slice genuinely uses more than one nozzle group.
        si_root: XmlElement | None = None
        filament_elems: list[XmlElement] = []
        group_extruders: dict[int, int] | None = None
        distinct_group_ids: set[int] = set()
        if "Metadata/slice_info.config" in zf.namelist():
            si_content = zf.read("Metadata/slice_info.config").decode()
            si_root = ET.fromstring(si_content)
            plates = _plates_in_scope(si_root, plate_id)
            group_extruders = _group_extruder_indices(plates)
            filament_elems = [
                elem
                for plate in plates
                for elem in plate.findall(".//filament")
                if not _known_unused_filament(elem, _plate_mix_components(plate))
            ]
            for filament_elem in filament_elems:
                group_id_str = filament_elem.get("group_id")
                if group_id_str is not None:
                    try:
                        distinct_group_ids.add(int(group_id_str))
                    except (ValueError, TypeError):
                        pass

        # Single-active-extruder shortcut: a dual-nozzle 3MF sliced with only one nozzle
        # installed maps every filament to that nozzle. Only when no filament carries a
        # group_id — a group is the slice's own per-filament answer and is never
        # collapsed to one nozzle, however the stats read (#1825, #3814).
        if active_extruders and sum(active_extruders) == 1 and not distinct_group_ids:
            # Only one extruder has nozzles - map all filaments to it directly
            nozzle_mapping: dict[int, int] = {}
            active_idx = active_extruders.index(1)
            target_extruder = int(physical_extruder_map[active_idx])
            for filament_elem in filament_elems:
                try:
                    nozzle_mapping[int(filament_elem.get("id"))] = target_extruder
                except (ValueError, TypeError):
                    pass
            return nozzle_mapping or None

        # Priority 1: Use group_id from slice_info filament elements.
        # This reflects the actual slicer assignment (respects "Auto For Flush").
        nozzle_mapping: dict[int, int] = {}
        ungrouped = 0
        for filament_elem in filament_elems:
            group_id_str = filament_elem.get("group_id")
            filament_id_str = filament_elem.get("id")
            if not filament_id_str:
                continue
            if group_id_str is None:
                # Counted rather than returned on: a file where *no* filament
                # carries a group falls through to Priority 2 as it always has.
                # Only a file that groups some and not others is unplaceable.
                ungrouped += 1
                continue
            try:
                group_id = int(group_id_str)
                slot_id = int(filament_id_str)
            except (ValueError, TypeError):
                logger.warning(
                    "Ignoring nozzle mapping: unreadable filament id=%r group_id=%r",
                    filament_id_str,
                    group_id_str,
                )
                return None
            # The group id is an extruder index only where the file states no
            # table of its own — true of every H2D slice, not of an H2C one.
            extruder_index = group_id if group_extruders is None else group_extruders.get(group_id)
            if extruder_index is None or not 0 <= extruder_index < len(physical_extruder_map):
                logger.warning(
                    "Ignoring nozzle mapping: filament slot %s is in group %s, which "
                    "resolves to extruder %r outside physical_extruder_map %r",
                    slot_id,
                    group_id,
                    extruder_index,
                    physical_extruder_map,
                )
                return None
            nozzle_mapping[slot_id] = int(physical_extruder_map[extruder_index])

        if nozzle_mapping and ungrouped:
            logger.warning(
                "Ignoring nozzle mapping: %d filament(s) carry no group_id while %d do, "
                "so the ungrouped slots would dispatch as unprinted",
                ungrouped,
                len(nozzle_mapping),
            )
            return None

        if nozzle_mapping:
            return nozzle_mapping

        # Priority 2: no filament is grouped — the slicer extruder per filament
        # (``filament_map``, from 1). ``filament_nozzle_map`` is never read (see above).
        filament_map = data.get("filament_map")
        if not isinstance(filament_map, list) or not filament_map:
            return None

        for i, slicer_ext_str in enumerate(filament_map):
            slot_id = i + 1
            try:
                slicer_ext = int(slicer_ext_str) - 1
                if 0 <= slicer_ext < len(physical_extruder_map):
                    nozzle_mapping[slot_id] = int(physical_extruder_map[slicer_ext])
            except (ValueError, TypeError, IndexError):
                pass

        return nozzle_mapping if nozzle_mapping else None
    except Exception:
        return None


def extract_build_volume_from_3mf(zf: zipfile.ZipFile) -> dict[str, float] | None:
    """The printer's bed as the 3MF was prepared for it, or None (upstream #3813).

    ``{"x", "y", "z"}`` in mm, from ``project_settings.config``: the size of
    ``printable_area`` (a list like ``["0x0", "350x0", "350x320", "0x320"]``,
    corners that may carry decimals or start below 0) and
    ``printable_height``. A side the file does not state is 256, the viewers'
    default; None when it states neither, so a viewer keeps its own. Never
    raises.
    """
    try:
        data = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
    except Exception:  # noqa: BLE001 -- no config, unreadable or not JSON: the file states no bed
        return None
    if not isinstance(data, dict):
        return None
    xs: list[float] = []
    ys: list[float] = []
    area = data.get("printable_area")
    for corner in area if isinstance(area, list) else []:
        parts = corner.split("x") if isinstance(corner, str) else []
        if len(parts) != 2:
            continue
        try:
            x, y = float(parts[0]), float(parts[1])
        except ValueError:
            continue
        if math.isfinite(x) and math.isfinite(y):
            xs.append(x)
            ys.append(y)
    width = max(xs) - min(xs) if xs else 0.0
    depth = max(ys) - min(ys) if ys else 0.0
    # Finite corners can still span past a float (-1e308 to 1e308): such a bed is no bed,
    # and an infinite one would fail the JSON answer that carries it.
    has_area = math.isfinite(width) and math.isfinite(depth) and width > 0 and depth > 0
    height = data.get("printable_height")
    if isinstance(height, list):
        height = height[0] if height else None
    try:
        z = float(str(height))
    except (TypeError, ValueError):
        z = 0.0
    has_height = math.isfinite(z) and z > 0
    if not has_area and not has_height:
        return None
    return {
        "x": width if has_area else 256.0,
        "y": depth if has_area else 256.0,
        "z": z if has_height else 256.0,
    }


def sliced_weight_grams(source: Path | zipfile.ZipFile) -> float | None:
    """The slicer's own weight of a sliced 3MF: the sum of every plate's ``weight`` in its slice_info.

    One plate's file names one plate; plates sliced one at a time and merged name each of theirs.
    ``None`` when the file names no weight (a source 3MF, a slice_info without the key): the
    caller then falls back to the figure the slicer service reported, which older sidecar images
    took from the first filament of a multi-colour print alone (upstream #3764).
    """
    try:
        with _zip_source(source) as zf:
            root = ET.fromstring(zf.read("Metadata/slice_info.config"))
    except (KeyError, OSError, zipfile.BadZipFile, ET.ParseError, ValueError):  # ValueError: defusedxml refusals
        return None
    total = 0.0
    for plate in root.iter("plate"):
        for metadata in plate.findall("metadata"):
            if metadata.get("key") != "weight":
                continue
            try:
                total += float(metadata.get("value") or 0)
            except ValueError:
                continue  # a malformed weight is no weight
    return round(total, 2) if total > 0 else None


def extract_filament_usage_from_3mf(file_path: Path | zipfile.ZipFile, plate_id: int | None = None) -> list[dict]:
    """Extract per-filament total usage from 3MF slice_info.config.

    This extracts the slicer-estimated total usage per filament slot,
    not the per-layer breakdown.

    Args:
        file_path: Path to the 3MF file
        plate_id: Optional plate index to filter for (for multi-plate files)

    Returns:
        List of filament usage dictionaries:
        [{"slot_id": 1, "used_g": 50.5, "type": "PLA", "color": "#FF0000", "tray_info_idx": "GFA00",
          "slicer_used": True}, ...]
        ``tray_info_idx`` is the slot's preset id — what ``usage_attribution.filament_of_slicer``
        reads as the slot's material (G03 §H0).
        ``slicer_used`` is ``slice_filament_is_used``: a support filament weighed at
        0.00 g that the G-code still switches to is marked used (upstream #3939).
    """
    filament_usage = []
    try:
        with _zip_source(file_path) as zf:
            if "Metadata/slice_info.config" not in zf.namelist():
                return []

            content = zf.read("Metadata/slice_info.config").decode()
            root = ET.fromstring(content)

            if plate_id is not None:
                # Find the plate element with matching index
                for plate_elem in root.findall(".//plate"):
                    plate_index = None
                    for meta in plate_elem.findall("metadata"):
                        if meta.get("key") == "index":
                            try:
                                plate_index = int(meta.get("value", "0"))
                            except ValueError:
                                pass
                            break

                    if plate_index == plate_id:
                        components = _plate_mix_components(plate_elem)
                        for f in plate_elem.findall("filament"):
                            filament_id = f.get("id")
                            used_g = f.get("used_g", "0")
                            try:
                                used_amount = float(used_g)
                                if filament_id:
                                    filament_usage.append(
                                        {
                                            "slot_id": int(filament_id),
                                            "used_g": used_amount,
                                            "type": f.get("type", ""),
                                            "color": f.get("color", ""),
                                            "tray_info_idx": f.get("tray_info_idx", ""),
                                            "slicer_used": slice_filament_is_used(
                                                f, used_amount, mix_components=components
                                            ),
                                        }
                                    )
                            except (ValueError, TypeError):
                                pass
                        break
            else:
                # No plate_id specified - extract all filaments
                components = _plate_mix_components(root)
                for f in root.findall(".//filament"):
                    filament_id = f.get("id")
                    used_g = f.get("used_g", "0")
                    try:
                        used_amount = float(used_g)
                        if filament_id:
                            filament_usage.append(
                                {
                                    "slot_id": int(filament_id),
                                    "used_g": used_amount,
                                    "type": f.get("type", ""),
                                    "color": f.get("color", ""),
                                    "tray_info_idx": f.get("tray_info_idx", ""),
                                    "slicer_used": slice_filament_is_used(f, used_amount, mix_components=components),
                                }
                            )
                    except (ValueError, TypeError):
                        pass  # Skip filament entries with unparseable usage values

    except Exception:
        pass  # Return whatever usage data was collected before the error

    return filament_usage


def extract_bed_type_from_3mf(file_path: Path, plate_id: int | None = None) -> str | None:
    """Extract the build plate type (``curr_bed_type``) for a specific plate (#1281).

    ``archive.bed_type`` is captured at ingest time but is one value per archive
    (the first plate's ``curr_bed_type`` — see ``services/archive.py``). For a
    multi-plate 3MF where different plates target different beds (e.g. a 40-plate
    file mixing PEI + Engineering), the archive-level value lies. When a queue
    item or print modal targets a specific plate, this re-reads the 3MF and
    returns that plate's actual bed type.

    Args:
        file_path: Path to the 3MF file.
        plate_id: Plate index to filter for; if None, returns the first plate's
            ``curr_bed_type`` (matches the archive-level capture).

    Returns:
        Bed type string (e.g. "Textured PEI Plate"), or None if not found.
    """
    try:
        with zipfile.ZipFile(file_path, "r") as zf:
            if "Metadata/slice_info.config" not in zf.namelist():
                return None

            content = zf.read("Metadata/slice_info.config").decode()
            root = ET.fromstring(content)

            for plate_elem in root.findall(".//plate"):
                plate_index = None
                bed_value: str | None = None
                for meta in plate_elem.findall("metadata"):
                    key = meta.get("key")
                    if key == "index":
                        try:
                            plate_index = int(meta.get("value", "0"))
                        except ValueError:
                            pass  # Skip plate with unparseable index
                    elif key == "curr_bed_type" and meta.get("value"):
                        bed_value = (meta.get("value") or "").strip()

                if plate_id is None:
                    # First plate wins when no plate_id is requested.
                    return bed_value
                if plate_index == plate_id:
                    return bed_value
    except Exception:
        pass  # Return None on any failure rather than raising — caller decides

    return None


def extract_project_filaments_from_3mf(zf: zipfile.ZipFile) -> list[dict]:
    """Project-wide AMS slot config from ``Metadata/project_settings.config``.

    Returns one dict per configured AMS slot in slot order (1-indexed), with
    ``type`` and ``color`` populated from the project's ``filament_type`` and
    ``filament_colour`` arrays. ``used_grams`` / ``used_meters`` are 0 because
    project_settings carries the configuration, not per-print usage — the
    fields exist for shape compatibility with the slice_info-derived list.

    The SliceModal needs this on **unsliced** project files: slice_info.config
    is empty until Bambu Studio has actually sliced the project, but the user
    can still pick filament profiles for a slice we're about to perform.

    A mixed filament is no row: the rows are the physical slots, the mixes
    after them (G01·Н §9, ``utils/mixed_filaments``).
    """
    from backend.app.utils.mixed_filaments import mixed_slots

    if "Metadata/project_settings.config" not in zf.namelist():
        return []
    try:
        proj = json.loads(zf.read("Metadata/project_settings.config").decode())
    except (ValueError, OSError):
        return []
    if not isinstance(proj, dict):
        return []
    types_arr = proj.get("filament_type") or []
    colors_arr = proj.get("filament_colour") or []
    slot_count = max(
        len(types_arr) if isinstance(types_arr, list) else 0,
        len(colors_arr) if isinstance(colors_arr, list) else 0,
    )
    mixes = mixed_slots(zf)
    out: list[dict] = []
    for i in range(slot_count):
        if i + 1 in mixes:
            continue
        out.append(
            {
                "slot_id": i + 1,
                "type": types_arr[i] if i < len(types_arr) and isinstance(types_arr[i], str) else "",
                "color": colors_arr[i] if i < len(colors_arr) and isinstance(colors_arr[i], str) else "",
                "used_grams": 0,
                "used_meters": 0,
            }
        )
    return out


def expand_to_project_slots(zf: zipfile.ZipFile, used: list[dict]) -> list[dict]:
    """Widen a used-only filament list to one entry per project slot (#2712).

    ``used`` is the slice_info-derived list: only the slots whose G-code
    actually consumed filament, each carrying real usage figures. That is the
    right answer for print-time AMS matching, and the **wrong** one for the
    slice modal, because the list the modal builds is *positional* — index 0 is
    slot 1, all the way down to the ``filament_N.json`` parts handed to the
    slicer CLI. A source whose only used slot is 4 therefore produced a single
    dropdown whose pick the CLI bound to slot 1, leaving slot 4 — the one the
    model actually prints with — on whatever the source had baked in.

    Returns the project's slots in slot order, each flagged ``used_in_plate``.
    Rows present in ``used`` are kept whole, so their usage figures, resolved
    type/colour and ``tray_info_idx`` survive; the rest come from the project
    configuration with zero usage. A used slot beyond the project's slot count
    is appended rather than dropped — the caller asked for a superset, and
    silently losing the one slot that prints would be the original bug again.

    ``used`` comes back unchanged when the file carries no project settings to
    widen against: a narrower-than-ideal list still prints correctly, an
    invented one might not. A mixed filament is no row, here either (G01·Н §9).
    """
    from backend.app.utils.mixed_filaments import mixed_slots

    project = extract_project_filaments_from_3mf(zf)
    if not project:
        return used

    mixes = mixed_slots(zf)
    by_slot = {f["slot_id"]: f for f in used if f.get("slot_id") not in mixes}
    out: list[dict] = []
    for slot in project:
        known = by_slot.pop(slot["slot_id"], None)
        if known is not None:
            known["used_in_plate"] = True
            out.append(known)
        else:
            slot["used_in_plate"] = False
            out.append(slot)
    # Anything slice_info reported that the project does not declare.
    for leftover in by_slot.values():
        leftover["used_in_plate"] = True
        out.append(leftover)
    out.sort(key=lambda f: f["slot_id"])
    return out


def _first_plate_index(zf: zipfile.ZipFile) -> int | None:
    """The index of the file's first declared plate, or ``None`` when unknown.

    Only callers that name no plate of their own use this.  The legacy archive
    preview may guess plate 1 for incomplete metadata, but a queue row must not:
    it would present a render for a plate the row cannot prove it represents.
    """
    if "Metadata/slice_info.config" not in zf.namelist():
        return None
    try:
        root = ET.fromstring(zf.read("Metadata/slice_info.config").decode())
    except Exception:  # a truncated or non-XML config — not a plate statement
        return None
    plates = root.findall(".//plate")
    if not plates:
        return None
    for metadata in plates[0].findall("metadata"):
        if metadata.get("key") == "index":
            try:
                return int(metadata.get("value") or "")
            except ValueError:
                return None
    return None


def plate_picture_entry(zf: zipfile.ZipFile, plate_id: int | None) -> str | None:
    """The ZIP entry holding the slicer's render of one plate, or ``None``.

    The picture a queued job shows is recoverable from the bytes it owns (spec
    §4, A09), and this is where the entry is named — once, so the queue's flag
    and the route that serves it cannot disagree about which plate was meant.

    ⚠️ Bambu identifies a plate with ``<metadata key="index" value="N"/>``
    **inside** ``<plate>``, never a ``plate_idx`` attribute, so a caller that
    names no plate is answered through the same child metadata
    :func:`_plates_in_scope` reads — the trap that made ``plate_number`` inert
    for months.

    **No fallback to another plate's render**, deliberately, and unlike the
    legacy ``archives.get_plate_preview`` chain: plate 1's picture shown for a
    plate-3 job is a lying picture, and the plate is exactly what a multi-plate
    queue row is about. ``Metadata/plate_N_small.png`` is not the picture either
    — it is the printer's list icon, a different image at a different size.
    """
    index = plate_id if plate_id is not None else _first_plate_index(zf)
    if index is None:
        return None
    entry = f"Metadata/plate_{index}.png"
    return entry if entry in zf.namelist() else None


# paint_color attr on <triangle> elements (per-face filament painting).
_PAINT_COLOR_ATTR_RE = re.compile(rb'paint_color="([0-9A-Fa-f]+)"')
# The tags and attributes Pass 2 of extract_plate_extruder_set_from_3mf reads out of 3D/3dmodel.model,
# with or without a namespace prefix (``p:path``). ``object\b`` leaves ``<objects>`` alone, ``component\b``
# leaves ``<components>`` alone; ``\s`` before ``id`` leaves ``objectid`` alone (upstream #3792).
# ⚠️ ``[^<>]``, not upstream's ``[^>]``: the file is the uploader's, and a tag that never closes made every
# later ``<object`` scan to the end of the entry — quadratic. An attribute value holds no raw ``<`` in XML,
# so a tag's attributes end at the next tag at the latest and the scan stays linear.
_MODEL_OBJECT_TAG_RE = re.compile(rb"<(?:[\w.-]+:)?object\b([^<>]*)>")
_MODEL_COMPONENT_TAG_RE = re.compile(rb"<(?:[\w.-]+:)?component\b([^<>]*)>")
_MODEL_ID_ATTR_RE = re.compile(rb'\sid="([^"]+)"')
_MODEL_OBJECTID_ATTR_RE = re.compile(rb'\sobjectid="([^"]+)"')
_MODEL_PATH_ATTR_RE = re.compile(rb'\s(?:[\w.-]+:)?path="([^"]+)"')


# BambuStudio's ``MAX_FILAMENT_COUNT`` (Model.hpp, v02.09.01.70: 32 physical +
# 64 mixed filaments) — the highest state a painted leaf can carry; its loader
# reads anything above as unpainted.
MAX_PAINT_STATE = 96
# The slicer has no limit on one triangle's string. Real ones are tens to a few
# thousand digits (one digit per node of that triangle's subdivision); a
# million is far past any brush and bounds the work a hostile file can ask for.
MAX_PAINT_DIGITS = 1_000_000


def _painted_states(paint_color: bytes | str) -> set[int]:
    """Filament numbers (1-based) a triangle's ``paint_color`` paints with.

    The string is BambuStudio's TriangleSelector tree, read as its own loader
    does (``FacetsAnnotation::set_triangle_from_string`` +
    ``TriangleSelector::deserialize``, mirrored from v02.09.01.70 — code
    parity, the slicer was not run): one hex digit per 4-bit node, **the last
    digit is the first node**. In a node, bits 0-1 are the number of split
    sides. A split node (1-3) keeps its special side in bits 2-3 and is
    followed by ``split + 1`` children. A leaf keeps its state in bits 2-3:
    0 unpainted, 1 or 2 that filament; ``0b11`` there means the state is
    written after it as ``state - 3`` — every ``0xF`` digit adds 15 and the
    first other digit ends the number. So filament 1 is ``4``, 2 is ``8``, 3 is
    ``0C``, 18 is ``0FC``, 33 is ``0FFC``.

    Reading each digit as a filament number (upstream #3355) left the painted
    filaments out and invented others. Unpainted leaves print with the
    object's or part's own filament, which the caller counts.

    As in the slicer: a string with anything but ``0-9A-F`` paints nothing, a
    stream that ends early keeps what was read before it ended, digits left
    over once the tree is complete are ignored, and a state above the filament
    count is unpainted (``clamp_paint_state``).

    The file is not ours: at most :data:`MAX_PAINT_DIGITS` digits of one
    attribute are read — a longer one is a stream that ends early.
    """
    if isinstance(paint_color, str):
        paint_color = paint_color.encode("ascii", "replace")
    # Only the end of an over-long string is read (the tree starts there), and
    # the digits are read in place: no list of them is built.
    if len(paint_color) > MAX_PAINT_DIGITS:
        paint_color = paint_color[-MAX_PAINT_DIGITS:]
    if paint_color.translate(None, b"0123456789ABCDEF"):
        return set()
    states: set[int] = set()
    pos = len(paint_color) - 1  # the last digit is the first node
    pending = 1  # nodes of the tree still to read
    while pending and pos >= 0:
        pending -= 1
        char = paint_color[pos]
        code = char - 0x30 if char <= 0x39 else char - 0x37
        pos -= 1
        split_sides = code & 0b11
        if split_sides:
            pending += split_sides + 1
            continue
        if code & 0b1100 == 0b1100:
            run = 0
            while pos >= 0 and paint_color[pos] == 0x46:  # "F"
                run += 1
                pos -= 1
            if pos < 0:
                break  # the number never ended: the stream is truncated
            char = paint_color[pos]
            state = (char - 0x30 if char <= 0x39 else char - 0x37) + 15 * run + 3
            pos -= 1
        else:
            state = code >> 2
        if 0 < state <= MAX_PAINT_STATE:
            states.add(state)
    return states


def extract_plate_extruder_set_from_3mf(zf: zipfile.ZipFile, plate_id: int) -> set[int]:
    """Extruder/AMS slot indices (1-indexed) used by objects on ``plate_id``.

    Three sources are unioned because Bambu Studio splits per-object extruder
    info across THREE places depending on how the user assigned colours:

    1. ``model_settings.config`` — top-level ``<metadata key="extruder">``
       on each ``<object>`` (the "default extruder" for the whole object).
    2. ``model_settings.config`` — per-``<part>`` ``<metadata key="extruder">``
       overrides (used when the user split an object into multiple parts
       with distinct filaments).
    3. ``paint_color`` attributes on individual ``<triangle>`` elements
       (used when the user "painted" a face with a different filament) — in
       the object's ``3D/Objects/object_*.model``, or in ``3D/3dmodel.model``
       itself when the mesh is kept there. Decoded by
       :func:`_painted_states`. **Every painted leaf counts, however small**:
       the slicer prints that facet with that filament
       (``ModelVolume::get_extruders``), so the slot is used. There is no
       noise threshold — the one that used to be here only hid misread digits.

    Without (3) the painted-face data is invisible: model_settings says
    every object on a multi-color plate uses extruder 1 by default but the
    actual print also uses the filaments painted on (#1150 follow-up).

    A fourth source is the object's height ranges (``layer_config_ranges.xml``,
    :func:`_height_range_slots`): a band printed with a filament of its own, or
    with its own wall or infill filament. Like the three above, it is the
    file's and no slice setting changes it.

    An archive, an entry or a ``model_settings.config`` that cannot be read
    names nothing from that source.
    """
    if MODEL_SETTINGS_PATH not in zf.namelist():
        return set()
    try:
        root = read_model_settings(zf)
    except (ET.ParseError, DefusedXmlException, *ZIP_READ_ERRORS):
        return set()

    # Pass 1: object → set of extruders from XML metadata (sources 1 + 2)
    # plus the per-object .model file path so we can later scan source 3.
    object_extruders: dict[str, set[int]] = {}
    object_model_paths: dict[str, list[str]] = {}
    # Paint on a mesh kept inside 3D/3dmodel.model itself, by object id.
    inline_paint: dict[str, set[int]] = {}
    # The objects in the order the build names them: height ranges name an object by its place in it.
    build_order: list[str] = []
    for obj_elem in root.findall(".//object"):
        obj_id = obj_elem.get("id")
        if not obj_id:
            continue
        extruders: set[int] = set()
        top = obj_elem.find("metadata[@key='extruder']")
        if top is not None:
            try:
                v = int(top.get("value", "0"))
                if v > 0:
                    extruders.add(v)
            except (ValueError, TypeError):
                pass
        for part_elem in obj_elem.findall(".//part"):
            part_ext = part_elem.find("metadata[@key='extruder']")
            if part_ext is None:
                continue
            try:
                v = int(part_ext.get("value", "0"))
                if v > 0:
                    extruders.add(v)
            except (ValueError, TypeError):
                pass
        object_extruders[obj_id] = extruders

    # Pass 2: 3dmodel.model maps each <object id="N"> to its component .model file path(s), or to
    # components in this same file, or keeps the object's mesh — and its paint — inline. Read as bytes
    # with the same kind of regex as Pass 3, never as a tree (upstream #3792): for an inline mesh this
    # entry is the whole model, and decoding it and building an ElementTree took about 18 times its size
    # (1.9 GB for a 104 MB mesh).
    if "3D/3dmodel.model" in zf.namelist():
        try:
            data = zf.read("3D/3dmodel.model")
        except ZIP_READ_ERRORS:
            data = b""  # No 3dmodel — paint scan just won't apply
        build_order = _build_object_order(data)
        inline_components: dict[str, list[str]] = {}
        objects = list(_MODEL_OBJECT_TAG_RE.finditer(data))
        for index, obj_match in enumerate(objects):
            id_match = _MODEL_ID_ATTR_RE.search(obj_match.group(1))
            if not id_match:
                continue
            oid = id_match.group(1).decode(errors="ignore")
            # Objects are not nested in a 3MF: this one runs to the next.
            body_end = objects[index + 1].start() if index + 1 < len(objects) else len(data)
            paths = []
            for comp in _MODEL_COMPONENT_TAG_RE.finditer(data, obj_match.end(), body_end):
                path_match = _MODEL_PATH_ATTR_RE.search(comp.group(1))
                if path_match:
                    paths.append(path_match.group(1).decode(errors="ignore").lstrip("/"))
                elif part_match := _MODEL_OBJECTID_ATTR_RE.search(comp.group(1)):
                    # A component in this same file.
                    inline_components.setdefault(oid, []).append(part_match.group(1).decode(errors="ignore"))
            if paths:
                object_model_paths[oid] = paths
            painted: set[int] = set()
            # Whole-triangle paints repeat ("4", "8", ...): decode each string once.
            for paint in {m.group(1) for m in _PAINT_COLOR_ATTR_RE.finditer(data, obj_match.end(), body_end)}:
                painted |= _painted_states(paint)
            if painted:
                inline_paint[oid] = painted
        for oid, parts in inline_components.items():
            painted = set().union(*(inline_paint.get(part, set()) for part in parts))
            if painted:
                inline_paint[oid] = inline_paint.get(oid, set()) | painted

    # Pass 3: scan paint_color attrs in each per-object .model file. Cache
    # by file path because two objects often share the same component tree.
    paint_cache: dict[str, set[int]] = {}

    def _scan_paint(path: str) -> set[int]:
        if path in paint_cache:
            return paint_cache[path]
        out: set[int] = set()
        if path not in zf.namelist():
            paint_cache[path] = out
            return out
        try:
            data = zf.read(path)
        except ZIP_READ_ERRORS:
            paint_cache[path] = out
            return out
        # Whole-triangle paints repeat ("4", "8", ...): decode each string once.
        for paint in {match.group(1) for match in _PAINT_COLOR_ATTR_RE.finditer(data)}:
            out |= _painted_states(paint)
        paint_cache[path] = out
        return out

    range_slots = _height_range_slots(zf, build_order)

    # Collect extruders for objects on the requested plate.
    used: set[int] = set()
    for obj_id in _plate_object_ids(root, plate_id):
        used.update(object_extruders.get(obj_id, set()))
        used.update(inline_paint.get(obj_id, set()))
        used.update(range_slots.get(obj_id, set()))
        for path in object_model_paths.get(obj_id, []):
            used.update(_scan_paint(path))
    return used


LAYER_CONFIG_RANGES_PATH = "Metadata/layer_config_ranges.xml"
_MODEL_BUILD_TAG_RE = re.compile(rb"<(?:[\w.-]+:)?build\b")
_MODEL_ITEM_TAG_RE = re.compile(rb"<(?:[\w.-]+:)?item\b([^<>]*)>")


def _build_object_order(model: bytes) -> list[str]:
    """The ids of the objects ``3D/3dmodel.model``'s build names, each once, in the order it first names them.

    Both slicers number the objects they load in this order, from 0
    (``_create_object_instance``), and ``layer_config_ranges.xml`` names an
    object by that number plus one.
    """
    build = _MODEL_BUILD_TAG_RE.search(model)
    if build is None:
        return []
    ids = (
        match.group(1).decode(errors="ignore")
        for item in _MODEL_ITEM_TAG_RE.finditer(model, build.end())
        if (match := _MODEL_OBJECTID_ATTR_RE.search(item.group(1)))
    )
    return list(dict.fromkeys(ids))


def _height_range_slots(zf: zipfile.ZipFile, build_order: list[str]) -> dict[str, set[int]]:
    """The slots each object's height ranges print with, by object id.

    ``Metadata/layer_config_ranges.xml`` keeps the settings a person gave a band
    of an object's height: ``<object id="N">`` (N counts the build's objects from
    1, :func:`_build_object_order`), each ``<range>`` with ``<option
    opt_key="…">value</option>`` children. A band's ``extruder`` prints its
    walls and infill with that slot; its wall and infill pickers name slots of
    their own. Bambu Studio counts every one of them above 0 among the slots a
    print uses (``Print::extruders``), and so does this. The first entry for an
    object counts, as in the slicer; a file without one, or one that cannot be
    read, names none.
    """
    if LAYER_CONFIG_RANGES_PATH not in zf.namelist() or not build_order:
        return {}
    try:
        root = ET.fromstring(zf.read(LAYER_CONFIG_RANGES_PATH))
    except (ET.ParseError, DefusedXmlException, *ZIP_READ_ERRORS):
        return {}
    out: dict[str, set[int]] = {}
    for obj in root.findall("object"):
        try:
            index = int(obj.get("id", ""))
        except ValueError:
            continue
        if not 1 <= index <= len(build_order) or build_order[index - 1] in out:
            continue
        slots: set[int] = set()
        for band in obj.findall("range"):
            options = {
                opt.get("opt_key"): (opt.text or "").strip() for opt in band.findall("option") if opt.get("opt_key")
            }
            options = normalise_slot_keys(options)
            for key in RANGE_SLOT_KEYS:
                slot = _slot_number(options.get(key))
                if slot:
                    slots.add(slot)
        out[build_order[index - 1]] = slots
    return out


def _slot_number(raw: object) -> int | None:
    """The slot a slot key's value names, or ``None`` (0 is "the object's own filament")."""
    if isinstance(raw, list) and len(raw) == 1:
        raw = raw[0]
    if isinstance(raw, bool) or not isinstance(raw, (int, str)):
        return None
    try:
        slot = int(raw)
    except (ValueError, TypeError):
        return None
    return slot if slot > 0 else None


def empty_plates(zf: zipfile.ZipFile) -> set[int]:
    """The plates ``model_settings.config`` declares with no object on them; none when it does not read.

    Such a plate prints nothing, which is not "the file does not say": the plate
    lists, the Slice dialog, its mix preview and the slice door give it no mix
    (G01·Н). A file that declares no object at all names none – Bambu Studio's
    print-job 3MF carries every plate without its model (``SaveStrategy::SkipModel``),
    so no plate of it can be judged (review r4, F2). The first ``<plate>`` of a
    ``plater_id`` decides, as in :func:`_plate_object_ids`.
    """
    try:
        root = read_model_settings(zf)
    except (KeyError, ET.ParseError, DefusedXmlException, *ZIP_READ_ERRORS):
        return set()
    if root.find(".//object") is None:
        return set()
    seen: set[int] = set()
    empty: set[int] = set()
    for plate_elem in root.findall(".//plate"):
        value = next((m.get("value") or "" for m in plate_elem.findall("metadata") if m.get("key") == "plater_id"), "")
        try:
            plate_id = int(value)
        except ValueError:
            continue
        if plate_id in seen:
            continue
        seen.add(plate_id)
        if not plate_elem.findall("model_instance"):
            empty.add(plate_id)
    return empty


def _plate_object_ids(root: XmlElement, plate_id: int) -> list[str]:
    """The ids of the objects ``model_settings.config`` places on ``plate_id``, each once.

    The plate is the ``<plate>`` whose ``plater_id`` is ``plate_id`` (the first
    such); its objects are its ``model_instance`` entries' ``object_id``.
    """
    for plate_elem in root.findall(".//plate"):
        plater_id = None
        for meta in plate_elem.findall("metadata"):
            if meta.get("key") == "plater_id":
                try:
                    plater_id = int(meta.get("value", ""))
                except (ValueError, TypeError):
                    pass
                break
        if plater_id != plate_id:
            continue
        ids = (
            inst_meta.get("value")
            for inst in plate_elem.findall("model_instance")
            for inst_meta in inst.findall("metadata")
            if inst_meta.get("key") == "object_id"
        )
        return list(dict.fromkeys(obj_id for obj_id in ids if obj_id))
    return []


def extract_support_filament_slots_from_3mf(zf: zipfile.ZipFile, plate_id: int | None = None) -> set[int]:
    """Slots the file's own process settings print with beyond the geometry: support and region pickers.

    Supports aren't attached to object geometry — they're generated by
    the slicer's process pass — so :func:`extract_plate_extruder_set_from_3mf`,
    which walks per-object extruder metadata + paint_color triangles,
    doesn't see them. Callers that need the complete set of slots a
    plate print will exercise (e.g. the SliceModal's filament-
    substitution logic) must union this in — otherwise a support-only
    slot (typical PLA-model + PVA-support setup) looks "unused" and its
    user-picked profile gets silently overwritten with slot 1's,
    producing a single-material print (#1881).

    The wall, surface and infill pickers name slots the same way and count
    too (:func:`process_slots_in_config`, upstream #3736), Bambu Studio's own
    only when the designer picked them (:func:`file_slot_settings`).

    With ``plate_id``, what the plate's objects set for themselves in
    ``model_settings.config`` counts too (:func:`plate_object_slot_settings`):
    an object with supports or a raft of its own prints its support slots while
    the project's supports are off, and an object's or a part's wall or infill
    picker prints its slot.

    Returns the empty set when no such key names a slot (supports off for the
    support pair, 0 == "same as model") or the project has no readable
    settings and no object settings of its own.
    """
    base = file_slot_settings(read_project_settings(zf))
    objects = plate_object_slot_settings(zf, plate_id) if plate_id is not None else []
    return plate_process_slots(base, objects)


# Process keys whose value names a filament slot (1..N, 0 = "the object's own
# filament"). The support pair only counts while support material prints; the
# region pickers (walls, surfaces, infill) count whenever they name a slot
# (upstream #3736): OrcaSlicer's ``*_filament_id`` and Bambu Studio's own
# ``wall_filament`` / ``sparse_infill_filament`` / ``solid_infill_filament``
# (which OrcaSlicer also reads, as older names of its own). OrcaSlicer's
# ``wipe_tower_filament`` prints the prime tower while there is one; Bambu
# Studio has no such key. OrcaSlicer adds it to the plate's filaments only
# while the tower prints and the plate's objects, supports and tool changes
# name more than one filament between them, one named twice counting twice
# (``Print::extruders`` then ``append_wipe_tower_extruder``: the list's size
# before its duplicates go); the count takes it whenever the tower is on
# (:func:`plate_process_slots` says why).
SUPPORT_SLOT_KEYS = ("support_filament", "support_interface_filament")
PRIME_TOWER_SLOT_KEYS = ("wipe_tower_filament",)
BAMBU_REGION_SLOT_KEYS = ("wall_filament", "sparse_infill_filament", "solid_infill_filament")
REGION_SLOT_KEYS = (
    "outer_wall_filament_id",
    "inner_wall_filament_id",
    "top_surface_filament_id",
    "bottom_surface_filament_id",
    "internal_solid_filament_id",
    "sparse_infill_filament_id",
    *BAMBU_REGION_SLOT_KEYS,
)
# The keys an object may set for itself: the switches of support material and
# the keys of support and regions that name a slot.
OBJECT_SLOT_KEYS = ("enable_support", "enforce_support_layers", "raft_layers", *SUPPORT_SLOT_KEYS, *REGION_SLOT_KEYS)
# Every process key the slot count reads: an object's, and the prime tower's
# switch and slot, which are the print's alone.
PROCESS_SLOT_KEYS = (*OBJECT_SLOT_KEYS, "enable_prime_tower", *PRIME_TOWER_SLOT_KEYS)
# A height range's keys that name a slot (Bambu Studio's ``Print::extruders``):
# ``extruder`` prints the band's walls and infill with one filament, the region
# pickers a part of it.
RANGE_SLOT_KEYS = ("extruder", *REGION_SLOT_KEYS)

# Older names of these keys, each with the name both slicers read it as (their
# ``handle_legacy``): PrusaSlicer's ``*_extruder`` names and the prime tower's
# first switch. OrcaSlicer's own earlier region names follow; it reads a "1" in
# one of them as "0", the object's own filament, and Bambu Studio does not know
# them at all, so a "1" there names no slot.
_LEGACY_SLOT_KEYS = {
    "enable_wipe_tower": "enable_prime_tower",
    "support_material_enforce_layers": "enforce_support_layers",
    "support_material_extruder": "support_filament",
    "support_material_interface_extruder": "support_interface_filament",
    "wipe_tower_extruder": "wipe_tower_filament",
    "perimeter_extruder": "wall_filament",
    "infill_extruder": "sparse_infill_filament",
    "solid_infill_extruder": "solid_infill_filament",
}
_ORCA_LEGACY_REGION_KEYS = {
    "wall_filament_id": "outer_wall_filament_id",
    "outer_wall_filament": "outer_wall_filament_id",
    "inner_wall_filament": "inner_wall_filament_id",
    "top_solid_infill_filament": "top_surface_filament_id",
    "bottom_solid_infill_filament": "bottom_surface_filament_id",
}
# Every process key whose value names a slot, under its current name or an older one: what a
# renumbering of the file's slots moves (``mixed_filaments.renumbered_slot_settings``, G01·Н §13).
SLOT_VALUE_KEYS = frozenset(
    (*SUPPORT_SLOT_KEYS, *REGION_SLOT_KEYS, *PRIME_TOWER_SLOT_KEYS)
    + tuple(
        old for old, new in _LEGACY_SLOT_KEYS.items() if new not in ("enable_prime_tower", "enforce_support_layers")
    )
    + tuple(_ORCA_LEGACY_REGION_KEYS)
)


def normalise_slot_keys(cfg: dict[str, object]) -> dict[str, object]:
    """``cfg`` with the older names of the slot keys under the names the slicers read them as.

    A key already under its current name wins over an older one. Everything
    else is kept as it is.
    """
    out = dict(cfg)
    for old, new in (*_LEGACY_SLOT_KEYS.items(), *_ORCA_LEGACY_REGION_KEYS.items()):
        if old not in out:
            continue
        value = out.pop(old)
        if old in _ORCA_LEGACY_REGION_KEYS and _slot_number(value) == 1:
            value = "0"
        out.setdefault(new, value)
    return out


def read_project_settings(zf: zipfile.ZipFile) -> dict[str, object]:
    """A 3MF's ``project_settings.config``; empty when it has none or it cannot be read."""
    if PROJECT_SETTINGS_PATH not in zf.namelist():
        return {}
    try:
        cfg = json.loads(zf.read(PROJECT_SETTINGS_PATH).decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, *ZIP_READ_ERRORS):
        return {}
    return cfg if isinstance(cfg, dict) else {}


def file_slot_settings(cfg: dict[str, object]) -> dict[str, object]:
    """A 3MF's ``project_settings.config`` as the slot readers take it.

    Bambu Studio up to 2.3 wrote its three region pickers into every project as
    ``"1"``, a default the part's own filament overrode; from 2.4 the default is
    ``"0"``. A file's value is the designer's only when the file lists the key
    among the process settings it changed from the system preset
    (``different_settings_to_system``, entry 0), so an unlisted one is left
    out: the way the Bambu Studio that wrote it read it, the way OrcaSlicer reads
    a legacy ``"1"`` (as Default), and the way every profile slice sees it (the
    resolved preset's ``"0"`` replaces the file's). Bambu Studio from 2.9.1
    slicing such a file *as designed* does print walls and infill with slot 1,
    but that slice loads none of the filament profiles this count decides.

    Older key names are read under their current ones (:func:`normalise_slot_keys`).
    """
    changed = cfg.get("different_settings_to_system")
    picked: set[str] = set()
    if isinstance(changed, list) and changed and isinstance(changed[0], str):
        picked = {part.strip() for part in changed[0].split(";")}
    picked |= {_LEGACY_SLOT_KEYS[key] for key in picked if key in _LEGACY_SLOT_KEYS}
    cfg = normalise_slot_keys(cfg)
    return {k: v for k, v in cfg.items() if k not in BAMBU_REGION_SLOT_KEYS or k in picked}


def project_slot_settings(zf: zipfile.ZipFile) -> dict[str, object]:
    """The project's own slot settings (:data:`PROCESS_SLOT_KEYS`), as each kind of slice reads them.

    ``designer``: what a slice with profiles takes from the file when it cannot
    learn the picked preset's own values – the designer's picks only
    (:func:`file_slot_settings`), as the slice route falls back to them.

    ``support_carry``: what a slice with profiles carries from the file over the
    picked preset whatever it resolves to (:func:`support_carry`).

    ``as_designed``: what a slice as designed runs with, per slicer. The file's
    settings are the slice's own there, so nothing is filtered: Bambu Studio
    prints a wall or infill picker of "1" with slot 1 (from 2.9.1, its global
    feature filament) and has no prime tower slot; OrcaSlicer reads a Bambu
    Studio picker of "1" as "0", the object's own filament (``handle_legacy``).
    """
    cfg = read_project_settings(zf)
    designer = file_slot_settings(cfg)
    current = normalise_slot_keys(cfg)
    orca = {k: ("0" if k in BAMBU_REGION_SLOT_KEYS and _slot_number(v) == 1 else v) for k, v in current.items()}

    def slot_keys(settings: dict[str, object], keys: tuple[str, ...] = PROCESS_SLOT_KEYS) -> dict[str, object]:
        return {k: settings[k] for k in keys if k in settings}

    return {
        "designer": slot_keys(designer),
        "support_carry": support_carry(cfg),
        "as_designed": {
            "bambu_studio": slot_keys(current, OBJECT_SLOT_KEYS),
            "orcaslicer": slot_keys(orca),
        },
    }


def process_slots_in_config(cfg: dict[str, object]) -> set[int]:
    """The slots a set of process settings prints with beyond the object geometry.

    Support / support-interface slots while support material prints (supports
    on, enforced support layers or a raft), the slots the region pickers name
    (walls, surfaces, infill), and OrcaSlicer's prime tower slot while the
    prime tower is on. Read from a 3MF's ``project_settings.config`` above, and
    by the slice route from the settings the slice really runs with (upstream
    #3736): a slot picked in the slice dialog lives only there. Older key names
    count under their current ones (:func:`normalise_slot_keys`).
    """
    # A preset JSON may carry a value as a one-element list.
    cfg = normalise_slot_keys({k: v[0] if isinstance(v, list) and len(v) == 1 else v for k, v in cfg.items()})
    keys = REGION_SLOT_KEYS + (SUPPORT_SLOT_KEYS if support_material_in_config(cfg) else ())
    if cfg.get("enable_prime_tower") not in _SUPPORTS_DISABLED_VALUES:
        keys += PRIME_TOWER_SLOT_KEYS
    # Slot 0 means "same as model" — no dedicated slot to preserve.
    return {slot for key in keys if (slot := _slot_number(cfg.get(key)))}


ObjectSlotSettings = tuple[dict[str, str], list[dict[str, str]]]


def plate_object_slot_settings(zf: zipfile.ZipFile, plate_id: int) -> list[ObjectSlotSettings]:
    """The slot settings each object on ``plate_id`` sets for itself, and each of its parts.

    ``model_settings.config`` keeps the settings a person changed on one object
    (``<metadata>`` under its ``<object>``) or one part or modifier (under its
    ``<part>``); the slicer lays them over the project's process settings,
    object over project and part over object. An object's are the keys of
    :data:`OBJECT_SLOT_KEYS`; a part's only the region pickers
    (:data:`REGION_SLOT_KEYS`): support material is the object's. Every value
    here was set on purpose, so none is filtered the way
    :func:`file_slot_settings` filters the project's. Older key names are read
    under their current ones (:func:`normalise_slot_keys`).

    What an object's height ranges print with is the plate's geometry, not
    these settings (:func:`extract_plate_extruder_set_from_3mf`).

    Empty when the file has no readable ``model_settings.config`` or the plate
    no objects: the project's settings then decide alone.
    """
    if MODEL_SETTINGS_PATH not in zf.namelist():
        return []
    try:
        root = read_model_settings(zf)
    except (ET.ParseError, DefusedXmlException, *ZIP_READ_ERRORS):
        # A model_settings the safe parser refuses (a DOCTYPE with entities), or one
        # that cannot be read, names no setting either.
        return []
    objects = {obj.get("id"): obj for obj in root.findall(".//object") if obj.get("id")}
    out: list[ObjectSlotSettings] = []
    for obj_id in _plate_object_ids(root, plate_id):
        obj = objects.get(obj_id)
        if obj is None:
            continue
        own = _slot_metadata(obj, OBJECT_SLOT_KEYS)
        parts = [_slot_metadata(part, REGION_SLOT_KEYS) for part in obj.findall("part")]
        out.append((own, [part for part in parts if part]))
    return out


def _slot_metadata(elem: XmlElement, keys: tuple[str, ...]) -> dict[str, str]:
    """``keys`` among ``elem``'s own ``<metadata key=… value=…>`` children, older names read as current."""
    found = {meta.get("key"): meta.get("value", "") for meta in elem.findall("metadata") if meta.get("key")}
    return {k: v for k, v in normalise_slot_keys(found).items() if k in keys}


def plate_model_slots(zf: zipfile.ZipFile, plate_id: int) -> set[int] | None:
    """The slots ``plate_id``'s objects print with by themselves, or ``None`` when the file does not say.

    The plate's geometry (:func:`extract_plate_extruder_set_from_3mf`: object
    and part filaments, paint, height ranges); for a file that names none of
    it, the filaments its slice of the plate used (``slice_info.config``),
    which cover the geometry. The filaments the plate's tool changes switch to
    count as well (:func:`plate_tool_change_slots`), once the file has said
    the rest: a tool change alone does not make an unknown plate known. What
    process settings add – supports, region pickers, the prime tower – is not
    here: that depends on the settings a slice runs with
    (:func:`plate_process_slots`).
    """
    used = extract_plate_extruder_set_from_3mf(zf, plate_id)
    if not used:
        used = {f["slot_id"] for f in extract_filament_usage_from_3mf(zf, plate_id) if f["slicer_used"]}
    if not used:
        return None
    return used | plate_tool_change_slots(zf, plate_id)


CUSTOM_GCODE_PATH = "Metadata/custom_gcode_per_layer.xml"
# ``CustomGCode::Type::ToolChange`` in both slicers (ColorChange, PausePrint,
# ToolChange, Template, Custom); a file from before the ``type`` attribute
# names a tool change by its ``gcode``.
_TOOL_CHANGE_TYPE = "2"
_TOOL_CHANGE_GCODE = "tool_change"


def plate_tool_change_slots(zf: zipfile.ZipFile, plate_id: int) -> set[int]:
    """The slots ``plate_id``'s tool changes switch to (``Metadata/custom_gcode_per_layer.xml``).

    A tool change placed at a layer prints the plate from there with another
    filament. Both slicers count it among the filaments a plate prints with
    (``Print::extruders(true)``: every ``ToolChange`` of the plate), which is
    what their filament checks read, so its slot is one the slice keeps. The
    file lists each plate's codes under ``<plate>`` with its ``<plate_info
    id>``; a file with no ``<plate>`` holds plate 1's codes directly, as both
    slicers read it.

    A slot past the file's filament list names no row and no profile, so it is
    not checked here. Empty when the file has no such entry or it cannot be
    read: the rest of the plate then decides.
    """
    if CUSTOM_GCODE_PATH not in zf.namelist():
        return set()
    try:
        root = ET.fromstring(zf.read(CUSTOM_GCODE_PATH))
    except (ET.ParseError, DefusedXmlException, *ZIP_READ_ERRORS) as exc:
        logger.warning("custom_gcode_per_layer.xml unreadable (%s); its tool changes name no slot", exc)
        return set()
    if root.tag != "custom_gcodes_per_layer":
        return set()
    plates = root.findall("plate")
    if not plates:
        codes = root.findall("layer") if plate_id == 1 else []
    else:
        codes = []
        for plate in plates:
            info = plate.find("plate_info")
            if info is not None and info.get("id", "").strip() == str(plate_id):
                codes.extend(plate.findall("layer"))
    slots: set[int] = set()
    for code in codes:
        kind = code.get("type")
        is_tool_change = (
            kind.strip() == _TOOL_CHANGE_TYPE if kind is not None else code.get("gcode") == _TOOL_CHANGE_GCODE
        )
        if not is_tool_change:
            continue
        try:
            slot = int(code.get("extruder", ""))
        except ValueError:
            continue
        if slot > 0:
            slots.add(slot)
    return slots


def plate_process_slots(cfg: dict[str, object], objects: list[ObjectSlotSettings]) -> set[int]:
    """The slots ``cfg`` prints with on a plate whose objects lay their own settings over it.

    :func:`process_slots_in_config` of ``cfg``, of each object's settings over
    ``cfg``, and of each of its parts' over the object's
    (:func:`plate_object_slot_settings`). ``cfg`` counts on its own as well, so
    a plate whose every object switches supports off still keeps the support
    slot: counting a slot as used only leaves the person's pick for it alone.

    The values are read as Bambu Studio reads them, and every part counts. A
    negative volume or a support blocker or enforcer builds no region in either
    slicer; OrcaSlicer reads a Bambu Studio picker "1" – an object's, a part's,
    one under an older name such as ``perimeter_extruder`` – as "the object's
    own filament" (``handle_legacy``; a slice as designed reads the project's
    that way already, :func:`project_slot_settings`), and adds its prime tower
    filament only while the plate's objects, supports and tool changes name
    more than one filament between them, one named twice counting twice. So the
    count can be wider than what prints, never narrower, on purpose: a slot
    left out of it takes another slot's profile, which is wrong for a slot the
    plate prints with, while a slot kept only keeps the profile picked for it.
    """
    slots = process_slots_in_config(cfg)
    for own, parts in objects:
        effective = {**cfg, **own}
        slots |= process_slots_in_config(effective)
        for part in parts:
            slots |= process_slots_in_config({**effective, **part})
    return slots
