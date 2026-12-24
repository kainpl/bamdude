"""Carry a 3MF designer's own process tweaks across a re-slice (#2622).

A MakerWorld model is often published with deliberate deviations from the stock
Bambu process preset — 5 walls, 100% infill, a 0.1mm first layer. Re-slicing that
file for a different printer used to drop every one of them: ``--load-settings``
is authoritative, so the picked process preset wins over the 3MF's embedded
``Metadata/project_settings.config``.

We do not have to *compute* what the designer changed. BambuStudio already did,
and wrote the answer into the file:

    different_settings_to_system = [
        "enable_support;inner_wall_speed;sparse_infill_density;...",   # [0]  process
        "filament_change_length;filament_prime_volume",                # [1..N] filaments
        "machine_start_gcode;bed_custom_model;...",                    # [-1] printer
    ]

The array is ``1 + len(filament_settings_id) + 1`` long — verified against real
files at 2, 3 and 4 filament slots. Index 0 is exactly the set of process keys
that differ from the system preset, which is the reporter's step 1 for free: no
baseline resolution, no shipping BBL profiles into BamDude, and no new endpoint
on the slicer sidecar (which exposes bundled presets by name only, with no way to
flatten one).

Delivery is the mechanism ``_patch_process_support_settings`` already proved in
#1881: write the values into the process JSON that goes out as ``--load-settings``.
For a "standard" preset pick that JSON is a ``{inherits: …}`` stub, so the keys we
write are the *child* in the inherits chain and win over the flattened parent.

Not every key is safe to carry, though. Real files put ``inner_wall_speed``,
``outer_wall_speed`` and ``prime_tower_max_speed`` in that list — values tuned for
the designer's machine that can be plain wrong, or out of range, on the target.
Those are classified :data:`PRINTER_COUPLED` and offered unticked; the caller
decides. Nothing is applied that the caller did not ask for by name.
"""

from __future__ import annotations

import json
import logging
import re
import zipfile
from collections.abc import Mapping
from copy import copy
from io import BytesIO
from shutil import copyfileobj
from typing import TYPE_CHECKING, Any, NamedTuple

from backend.app.services.process_overrides import REFUSED_KEYS

if TYPE_CHECKING:
    from backend.app.utils.mixed_filaments import SlotMap

logger = logging.getLogger(__name__)

_PROJECT_SETTINGS = "Metadata/project_settings.config"


class DesignOverride(NamedTuple):
    """One process setting the designer changed away from the system preset."""

    key: str
    value: Any
    printer_coupled: bool
    # The keys that ARE the picked process preset (see _PRESET_DEFINING):
    # offered like printer-coupled ones, never pre-selected (upstream 7e77bf58).
    preset_defining: bool = False


# Process keys whose sane value depends on the machine, not on the design intent.
# The designer picked these for *their* printer's kinematics, chamber and hotend;
# carrying them onto another model risks a slice that is merely slower/uglier —
# or a hard range-validation reject from the CLI, which is how the very first
# slicer spike died. Offered, but never pre-selected.
#
# Matching is by exact key OR by suffix/substring rule below, because Bambu's
# process schema has dozens of per-feature speed keys and an exhaustive literal
# list would rot on every slicer release.
_PRINTER_COUPLED_EXACT: frozenset[str] = frozenset(
    {
        "default_acceleration",
        "independent_support_layer_height",
        "precise_z_height",
        "travel_acceleration",
        "enable_wrapping_detection",
    }
)

# Substring rules for the families that are always machine-coupled. Kept
# deliberately narrow: "speed", "acceleration"/"accel" and "jerk" are the
# kinematic families, "fan"/"temperature" follow the hotend and chamber, and
# "prime_tower" follows the target's toolchange hardware.
_PRINTER_COUPLED_SUBSTRINGS: tuple[str, ...] = (
    # Prime-tower geometry (and whether there is one at all) follows the target's
    # extruder count and bed, not the design — a real file carries five of these.
    "prime_tower",
    "_speed",
    "speed_",
    "acceleration",
    "_accel",
    "jerk",
    "fan_speed",
    "_temperature",
    "temperature_",
)


# Process keys whose value IS the preset the user picked: "0.08mm High Quality"
# is not a name with a layer height attached, the layer height is what the
# preset is — and so is the first layer it starts on. Pre-selecting the file's
# value would undo an explicit pick: the 0.08 preset for a MakerWorld file whose
# designer moved layer height to 0.2 sliced at 0.2 under a dropdown reading 0.08.
# The designer's value stays on offer, one tick away.
_PRESET_DEFINING: frozenset[str] = frozenset({"layer_height", "initial_layer_print_height"})


def is_preset_defining(key: str) -> bool:
    """Whether this key is the identity of the picked process preset."""
    return key in _PRESET_DEFINING


def is_printer_coupled(key: str) -> bool:
    """Whether carrying this process key across printer models is risky."""
    if key in _PRINTER_COUPLED_EXACT:
        return True
    lowered = key.lower()
    return any(token in lowered for token in _PRINTER_COUPLED_SUBSTRINGS)


def _split_changed_keys(entry: Any) -> list[str]:
    """Parse one ``different_settings_to_system`` entry into its key names."""
    if not isinstance(entry, str):
        return []
    return [part.strip() for part in entry.split(";") if part.strip()]


def extract_design_process_overrides(zip_bytes: bytes) -> list[DesignOverride]:
    """Process settings the 3MF's designer changed away from the system preset.

    Returns an empty list for anything that is not a BambuStudio-style 3MF
    carrying both ``project_settings.config`` and a well-formed
    ``different_settings_to_system`` — including exports that predate the
    field (Bambu Studio and OrcaSlicer both write it now). Callers treat empty as "nothing to offer",
    which is the pre-feature behaviour.
    """
    try:
        with zipfile.ZipFile(BytesIO(zip_bytes), "r") as zf:
            if _PROJECT_SETTINGS not in zf.namelist():
                return []
            config = json.loads(zf.read(_PROJECT_SETTINGS).decode("utf-8"))
    except (zipfile.BadZipFile, json.JSONDecodeError, UnicodeDecodeError, OSError, KeyError):
        return []
    return overrides_from_config(config)


_MODEL = "3D/3dmodel.model"
_SLICE_INFO = "Metadata/slice_info.config"
# The model's metadata come before its resources, and slice_info's header before its plates; a head longer than
# this holds no slicer's mark.
_HEAD = 256 * 1024
# A project_settings.config is a flat map of a few hundred options; one larger than this is not read for its version.
_PROJECT_SETTINGS_MAX = 16 * 1024 * 1024
# Bambu Studio's version, and the one OrcaSlicer writes beside its own for compatibility: four two-digit parts.
_BAMBU_VERSION = re.compile(r"\d{2}\.\d{2}\.\d{2}\.\d{2}")


def _head(zf: zipfile.ZipFile, name: str) -> str | None:
    try:
        with zf.open(name) as member:
            return member.read(_HEAD).decode("utf-8", "replace")
    except (KeyError, OSError, zipfile.BadZipFile, RuntimeError):
        return None


def _project_version(zf: zipfile.ZipFile) -> str | None:
    try:
        info = zf.getinfo(_PROJECT_SETTINGS)
        if info.file_size > _PROJECT_SETTINGS_MAX:
            return None
        config = json.loads(zf.read(info).decode("utf-8"))
    except (KeyError, OSError, zipfile.BadZipFile, RuntimeError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    version = config.get("version") if isinstance(config, dict) else None
    return version.strip() if isinstance(version, str) and version.strip() else None


def file_slicer(zf: zipfile.ZipFile) -> str | None:
    """Which slicer last wrote a 3MF's settings: ``"orcaslicer"``, ``"bambu_studio"`` or ``None`` when it does not say.

    The Slice dialog reads a file's own settings (#2622) as written under this slicer: a value the two slicers read
    differently is sent only to the one that wrote it. OrcaSlicer passes itself off as Bambu Studio for
    compatibility, so its marks are read release by release:

    * **OrcaSlicer 2.4 and later** add an ``OrcaSlicer-Version`` item to ``Metadata/slice_info.config``'s header,
      which both slicers rewrite at every save, and ``<metadata name="OrcaSlicer">`` to the model. Their
      ``Application`` is ``BambuStudio-<Bambu Studio's version>``, and a minimal published file has no model marks
      at all, so the header decides. Bambu Studio keeps a model's metadata it loaded: a file it saved again still
      carries OrcaSlicer's model mark, and its header then has no ``OrcaSlicer-Version`` – the model mark is
      believed only where the file has no header to say otherwise.
    * **OrcaSlicer 1.9 to 2.3** write their own version where Bambu Studio writes its: ``Application`` of
      ``BambuStudio-2.3.1`` and the ``version`` of ``project_settings.config`` – not Bambu Studio's four two-digit
      parts.
    * **OrcaSlicer 1.6 to 1.8** write Bambu Studio's version form in every place and are read as Bambu Studio's; no
      mark tells them apart.
    """
    header = _head(zf, _SLICE_INFO)
    header = header.split("</header>", 1)[0] if header is not None and "<header" in header else None
    if header is not None and re.search(r'<header_item\s+key="OrcaSlicer-Version"', header):
        return "orcaslicer"
    version = _project_version(zf)
    if version is not None and not _BAMBU_VERSION.fullmatch(version):
        return "orcaslicer"
    model = _head(zf, _MODEL)
    model = model.split("<resources", 1)[0] if model is not None else ""
    if header is None and re.search(r'<metadata\s+name="OrcaSlicer"', model):
        return "orcaslicer"
    application = re.search(r'<metadata\s+name="Application"\s*>\s*BambuStudio-([^<\s]*)', model)
    if application:
        return "bambu_studio" if _BAMBU_VERSION.fullmatch(application.group(1)) else "orcaslicer"
    if header is not None or version is not None:
        # Bambu Studio's header or version, and no other mark: Bambu Studio, or OrcaSlicer before 1.9.
        return "bambu_studio"
    return None


def slicers_keeping_places(zf: zipfile.ZipFile) -> list[str]:
    """The slicers that leave a 3MF's objects where the file puts them.

    A slicer does it for a project of its own kind, told by the model's metadata; the objects of any other
    3MF – a CAD program's – it lays out itself, whatever place the file gives them. Bambu Studio knows its own
    mark alone, OrcaSlicer both.
    """
    model = _head(zf, _MODEL)
    if model is None or "<resources" not in model:
        return ["bambu_studio", "orcaslicer"]  # not said: the slicer decides, as before
    marks = dict(re.findall(r'<metadata\b[^>]*?\bname="([^"]*)"[^>]*>([^<]*)', model.split("<resources", 1)[0]))
    application = marks.get("Application", "")
    if application.startswith("BambuStudio-"):
        return ["bambu_studio", "orcaslicer"]
    if application.startswith("OrcaSlicer-") or marks.get("OrcaSlicer"):
        return ["orcaslicer"]
    return []


def overrides_from_config(config: Any) -> list[DesignOverride]:
    """``extract_design_process_overrides`` on an already-parsed config dict."""
    if not isinstance(config, dict):
        return []

    changed = config.get("different_settings_to_system")
    if not isinstance(changed, list) or not changed:
        return []

    # Sanity-check the layout before trusting index 0. The array should be
    # [process, *filaments, printer]; a file whose length disagrees with its own
    # filament count is one we do not understand, and guessing there could carry
    # printer G-code into the process slot.
    filaments = config.get("filament_settings_id")
    if isinstance(filaments, list) and len(changed) != len(filaments) + 2:
        logger.debug(
            "3MF different_settings_to_system has %d entries for %d filaments "
            "(expected %d) — skipping design-settings carry-over",
            len(changed),
            len(filaments),
            len(filaments) + 2,
        )
        return []

    overrides: list[DesignOverride] = []
    # Index 0 is the process slot — see the layout in the module docstring. The
    # length check above is what earns the right to index it blindly.
    for key in _split_changed_keys(changed[0]):
        if key not in config:
            # Listed as changed but absent from the flattened config — nothing
            # to carry. Seen with keys the slicer renamed between versions.
            continue
        overrides.append(
            DesignOverride(
                key=key,
                value=config[key],
                printer_coupled=is_printer_coupled(key),
                preset_defining=is_preset_defining(key),
            )
        )

    overrides.sort(key=lambda o: o.key)
    return overrides


class FilamentDesignOverride(NamedTuple):
    """One filament setting the designer changed for a slot of the file (G01·Н §12)."""

    key: str
    #: The slot's value (its first entry), as the dialog shows it.
    value: Any
    #: A dual-nozzle project's value per variant, by variant name; empty when it keeps one.
    by_variant: dict[str, Any]
    printer_coupled: bool


def _config_slot_entries(config: dict, key: str, slot: int, count: int) -> list[tuple[str | None, Any]]:
    """The project's entries of ``key`` for 0-based filament ``slot``: one per filament, or on a
    dual-nozzle project one per (filament, variant) laid out by ``filament_self_index``, each with
    its variant's name when ``filament_extruder_variant`` is laid out the same way."""
    values = config.get(key)
    if not isinstance(values, list):
        return []
    names = config.get("filament_extruder_variant")
    names = names if isinstance(names, list) and len(names) == len(values) else [None] * len(values)
    if len(values) == count:
        return [(None, values[slot])]
    owners = config.get("filament_self_index")
    if isinstance(owners, list) and len(owners) == len(values):
        return [
            (name if isinstance(name, str) and name else None, value)
            for owner, name, value in zip(owners, names, values, strict=True)
            if str(owner).strip() == str(slot + 1)
        ]
    return []


def filament_overrides_from_config(config: Any) -> dict[int, list[FilamentDesignOverride]]:
    """Per file slot (from 1), the filament settings its designer changed away from the system
    preset (``different_settings_to_system[slot]``) that the config holds a value for; neither a
    key naming a program or plugin nor the filament's identity is offered."""
    from backend.app.services.filament_overrides import is_read_only

    if not isinstance(config, dict):
        return {}
    changed = config.get("different_settings_to_system")
    filaments = config.get("filament_settings_id")
    if not isinstance(changed, list) or not isinstance(filaments, list) or len(changed) != len(filaments) + 2:
        return {}
    count = len(filaments)
    offered: dict[int, list[FilamentDesignOverride]] = {}
    for slot in range(1, count + 1):
        items = []
        for key in _split_changed_keys(changed[slot]):
            if key in REFUSED_KEYS or is_read_only(key):
                continue
            entries = _config_slot_entries(config, key, slot - 1, count)
            if not entries:
                continue
            by_variant = {name: value for name, value in entries if name} if len(entries) > 1 else {}
            items.append(FilamentDesignOverride(key, entries[0][1], by_variant, is_printer_coupled(key)))
        if items:
            offered[slot] = sorted(items, key=lambda item: item.key)
    return offered


def extract_design_filament_overrides(zip_bytes: bytes) -> dict[int, list[FilamentDesignOverride]]:
    """:func:`filament_overrides_from_config` of a 3MF – read from the ORIGINAL file, by its slots."""
    try:
        with zipfile.ZipFile(BytesIO(zip_bytes), "r") as zf:
            if _PROJECT_SETTINGS not in zf.namelist():
                return {}
            config = json.loads(zf.read(_PROJECT_SETTINGS).decode("utf-8"))
    except (zipfile.BadZipFile, json.JSONDecodeError, UnicodeDecodeError, OSError, KeyError):
        return {}
    return filament_overrides_from_config(config)


def shift_design_overrides(overrides: list[DesignOverride], slot_map: SlotMap | None) -> list[DesignOverride]:
    """The designer's values in the slice's numbering, when slots were added before the file's mixes (G01·Н §13).

    The values are read from the ORIGINAL file, whose numbers are its own; a value naming a slot (the six
    keys a mix can be the value of, and their older names) moves through the map once, as the slicer's
    renumbering moves the geometry. Every other value stays. No map, or none added: the list as given.
    """
    from backend.app.utils.mixed_filaments import renumbered_slot_settings

    if slot_map is None or not slot_map.added:
        return overrides
    shifted = []
    for override in overrides:
        value = renumbered_slot_settings({override.key: override.value}, slot_map)[override.key]
        shifted.append(override._replace(value=value) if value != override.value else override)
    return shifted


def apply_design_overrides(process_json: str, overrides: list[DesignOverride], selected_keys: list[str]) -> str:
    """Write the selected designer values into the outgoing process JSON.

    ``selected_keys`` is authoritative — a key the caller did not name is not
    applied even when it is present in ``overrides``. Returns ``process_json``
    unchanged when nothing is selected or the JSON is unparseable, so a bad
    input degrades to a plain profile slice rather than failing it.
    """
    if not selected_keys or not overrides:
        return process_json

    wanted = set(selected_keys)
    refused = sorted(wanted & REFUSED_KEYS)
    if refused:
        # The file's own settings are no more a way to put a program into the slice than the dialog's are.
        logger.warning("Not carrying design setting(s) that name a program or plugin to run: %s", refused)
    by_key = {o.key: o.value for o in overrides if o.key in wanted and o.key not in REFUSED_KEYS}
    if not by_key:
        return process_json

    try:
        process_cfg = json.loads(process_json)
    except json.JSONDecodeError:
        return process_json
    if not isinstance(process_cfg, dict):
        return process_json

    process_cfg.update(by_key)
    logger.info("Carrying %d design setting(s) onto the picked process preset: %s", len(by_key), sorted(by_key))
    return json.dumps(process_cfg)


def changed_process_keys(before_json: str, after_json: str) -> set[str]:
    """Identify the process keys added or changed after resolving a preset."""
    if before_json == after_json:
        return set()
    try:
        before, after = json.loads(before_json), json.loads(after_json)
    except json.JSONDecodeError:
        return set()
    if not isinstance(before, dict) or not isinstance(after, dict):
        return set()
    return {key for key, value in after.items() if key not in before or before[key] != value}


def record_process_changes(data: bytes, keys: set[str]) -> bytes:
    """Mark the emitted overrides so Bambu Studio reapplies them on reopen."""
    return _record_changes(data, {0: keys})


def record_filament_changes(data: bytes, changed: Mapping[int, set[str]]) -> bytes:
    """Mark each slot's emitted filament settings (slot from 1) the way :func:`record_process_changes`
    marks the process's, so Bambu Studio shows them as the project's own on reopen (G01·Н §12)."""
    return _record_changes(data, {slot: keys for slot, keys in changed.items() if slot >= 1})


def _record_changes(data: bytes, keys_at: Mapping[int, set[str]]) -> bytes:
    """Add ``keys_at[i]`` to ``different_settings_to_system[i]`` (``[process, *filaments, printer]``):
    only keys the config holds, only an index of a filament the file has; the bytes as they were
    when nothing changes or the layout is not understood."""
    if not any(keys_at.values()):
        return data
    try:
        with zipfile.ZipFile(BytesIO(data)) as source:
            if source.namelist().count(_PROJECT_SETTINGS) != 1:
                return data
            config = json.loads(source.read(_PROJECT_SETTINGS))
            if not isinstance(config, dict):
                return data
            changed = config.get("different_settings_to_system")
            filaments = config.get("filament_settings_id")
            if not (isinstance(filaments, list) and isinstance(changed, list) and len(changed) == len(filaments) + 2):
                return data
            touched = False
            for index, keys in keys_at.items():
                if not keys or not 0 <= index <= len(filaments) or not isinstance(changed[index], str):
                    continue
                new_keys = keys.intersection(config).difference(_split_changed_keys(changed[index]))
                if new_keys:
                    changed[index] = ";".join([*_split_changed_keys(changed[index]), *sorted(new_keys)])
                    touched = True
            if not touched:
                return data
            buffer = BytesIO()
            with zipfile.ZipFile(buffer, "w") as output:
                output.comment = source.comment
                for member in source.infolist():
                    if member.filename == _PROJECT_SETTINGS:
                        output.writestr(copy(member), json.dumps(config, ensure_ascii=False).encode("utf-8"))
                    else:
                        with source.open(member) as original, output.open(copy(member), "w") as target:
                            copyfileobj(original, target)
            return buffer.getvalue()
    except (zipfile.BadZipFile, UnicodeDecodeError, json.JSONDecodeError, OSError, RuntimeError):
        return data
