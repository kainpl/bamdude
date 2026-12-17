"""Per-slice 3MF input normalisation for the slicer pipeline.

This module exposes helpers used by the cross-printer / cross-nozzle-class
re-slice path (#1325/#1493). The original two-pass cross-nozzle-class
config-splice idea was replaced by a simpler approach: forwarding the
sidecar's existing ``--arrange`` flag (see ``slicer_api.slice_with_profiles``
and ``_run_slicer_with_fallback`` in ``api/routes/library.py``). BambuStudio
itself reconciles the embedded ``project_settings.config`` against the target
printer when ``--arrange`` is on, so BamDude never reproduces that schema
logic locally.

What remains:
- ``count_plates_in_3mf`` — how many plates the source defines (slice-all loop).
- ``extract_source_printer_model`` — canonical model code of the source 3MF.
- ``merge_plate_3mfs`` — combine N single-plate slices into one multi-plate 3MF.
- ``substitute_unused_plate_filaments`` — keep BambuStudio's loaded-filament
  printer-compatibility check happy on multi-plate projects.
"""

from __future__ import annotations

import json
import logging
import re
import zipfile
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING

from defusedxml import DefusedXmlException

if TYPE_CHECKING:
    from backend.app.utils.mixed_filaments import SlotMap

logger = logging.getLogger(__name__)

_PROJECT_SETTINGS_PATH = "Metadata/project_settings.config"
_MODEL_SETTINGS_PATH = "Metadata/model_settings.config"
_SLICE_INFO_PATH = "Metadata/slice_info.config"


def count_plates_in_3mf(zip_bytes: bytes) -> int:
    """Number of plates the source 3MF defines, or ``0`` if it isn't a
    parseable 3MF / has no plate metadata. Used by the cross-class slice-all
    loop (#1493) to know how many ``--slice N`` calls to dispatch before
    merging the per-plate outputs into one multi-plate 3MF.
    """
    try:
        with zipfile.ZipFile(BytesIO(zip_bytes), "r") as zf:
            if _MODEL_SETTINGS_PATH not in zf.namelist():
                return 0
            xml = zf.read(_MODEL_SETTINGS_PATH).decode("utf-8", errors="replace")
    except (zipfile.BadZipFile, OSError, KeyError):
        return 0
    # Each ``<plate>`` carries exactly one ``plater_id`` metadata entry.
    return len(re.findall(r'<metadata key="plater_id" value="(\d+)"', xml))


def extract_source_printer_model(zip_bytes: bytes) -> str | None:
    """Canonical short model code (e.g. ``"X1C"``, ``"H2D"``) for the 3MF's
    embedded ``printer_model`` field, or ``None`` if the input isn't a 3MF,
    has no embedded settings, the field is missing, or the model isn't
    recognised. Canonicalised via :func:`normalize_printer_model` (the raw
    field is ``"Bambu Lab H2D"``, not ``"H2D"``).
    """
    from backend.app.utils.printer_models import normalize_printer_model

    try:
        with zipfile.ZipFile(BytesIO(zip_bytes), "r") as zf:
            if _PROJECT_SETTINGS_PATH not in zf.namelist():
                return None
            cfg = json.loads(zf.read(_PROJECT_SETTINGS_PATH).decode("utf-8"))
    except (zipfile.BadZipFile, json.JSONDecodeError, UnicodeDecodeError, OSError, KeyError):
        return None
    if not isinstance(cfg, dict):
        return None
    raw = cfg.get("printer_model")
    if not raw:
        return None
    canonical = normalize_printer_model(str(raw))
    return canonical or None


_PLATE_BLOCK_RE = re.compile(r"<plate>.*?</plate>", re.DOTALL)
_SLICE_INFO_HEADER_RE = re.compile(r"<header>.*?</header>", re.DOTALL)
_MODEL_SETTINGS_PLATE_RE = re.compile(r"[ \t]*<plate>.*?</plate>", re.DOTALL)
_PLATER_ID_RE = re.compile(r'<metadata key="plater_id" value="(\d+)"\s*/>')
_MODEL_INSTANCE_RE = re.compile(r"[ \t]*<model_instance>.*?</model_instance>\n?", re.DOTALL)
_FILAMENT_SEQUENCE_PATH = "Metadata/filament_sequence.json"
_PLATE_GCODE_RE = re.compile(r"Metadata/plate_(\d+)\.gcode")
_MODEL_SETTINGS_RELS_PATH = "Metadata/_rels/model_settings.config.rels"
_GCODE_RELATIONSHIP_TYPE = "http://schemas.bambulab.com/package/2021/gcode"
_DEFAULT_SLICE_INFO_HEADER = (
    "<header>\n"
    '    <header_item key="X-BBL-Client-Type" value="slicer"/>\n'
    '    <header_item key="X-BBL-Client-Version" value="02.06.00.51"/>\n'
    "  </header>"
)


def _model_settings_plates(xml: str) -> dict[int, str]:
    """``model_settings.config``'s ``<plate>`` blocks by ``plater_id``."""
    plates: dict[int, str] = {}
    for match in _MODEL_SETTINGS_PLATE_RE.finditer(xml):
        plater_id = _PLATER_ID_RE.search(match.group(0))
        if plater_id:
            plates[int(plater_id.group(1))] = match.group(0)
    return plates


def _merged_model_settings(base_xml: str, plate_xmls: dict[int, str]) -> str:
    """*base_xml* with each plate's ``<plate>`` block taken from that plate's own slice (upstream #3898).

    A single-plate slice fills in only its own plate's block (G-code file,
    filament map, thumbnails); the other plates' blocks stay as they were
    before slicing, with no G-code file. Each plate's metadata therefore
    comes from its own output. The objects placed on it (``model_instance``)
    stay the base's: they refer to the base's objects, and a plate's own
    output numbers its objects independently.
    """
    base_plates = _model_settings_plates(base_xml)
    merged = base_xml
    for plate_num, plate_xml in plate_xmls.items():
        own = _model_settings_plates(plate_xml).get(plate_num)
        base_block = base_plates.get(plate_num)
        if own is None or base_block is None:
            continue
        instances = "".join(m.group(0) for m in _MODEL_INSTANCE_RE.finditer(base_block))
        block = _insert_before_close(_MODEL_INSTANCE_RE.sub("", own), instances)
        merged = merged.replace(base_block, block, 1)
    return merged


def _insert_before_close(block: str, inner: str) -> str:
    """*block* with *inner* placed just before its closing ``</plate>`` line."""
    if not inner:
        return block
    close = block.rfind("</plate>")
    line_start = block.rfind("\n", 0, close) + 1
    return block[:line_start] + inner + block[line_start:]


def _merged_filament_sequence(base_json: bytes, plate_jsons: dict[int, bytes]) -> bytes | None:
    """``filament_sequence.json`` with each plate's entry taken from that plate's own slice (upstream #3898).

    ``None`` when the base's file does not read as a JSON object, so the
    caller keeps it as it is.
    """
    try:
        merged = json.loads(base_json)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(merged, dict):
        return None
    for plate_num, raw in plate_jsons.items():
        key = f"plate_{plate_num}"
        try:
            own = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if isinstance(own, dict) and key in own:
            merged[key] = own[key]
    return json.dumps(merged, separators=(",", ":")).encode("utf-8")


def _gcode_relationships(gcode_names: list[str]) -> bytes:
    """``model_settings.config.rels`` listing every plate's G-code, as Bambu Studio writes it."""
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">',
    ]
    for index, name in enumerate(gcode_names, start=1):
        lines.append(f' <Relationship Target="/{name}" Id="rel-{index}" Type="{_GCODE_RELATIONSHIP_TYPE}"/>')
    lines.append("</Relationships>")
    return ("\n".join(lines) + "\n").encode("utf-8")


def merge_plate_3mfs(
    plate_outputs: list[tuple[int, bytes]],
    source_3mf_bytes: bytes | None = None,
) -> bytes:
    """Combine N single-plate sliced 3MFs into one multi-plate 3MF.

    Used by the cross-class slice-all loop (#1493) where each plate is sliced
    independently against the target printer (BS CLI's ``--arrange`` is
    project-wide, so a single ``--slice 0`` would consolidate every plate's
    objects onto one bed). Each input is a single-plate 3MF whose
    ``Metadata/plate_N.*`` entries already carry the right plate index.

    Strategy: the first plate's 3MF is the base (its project_settings.config,
    3dmodel, Auxiliaries carry forward); per-plate artifacts from the other
    inputs are overlaid; ``slice_info.config`` is re-assembled from each
    input's ``<plate>`` block under the slicer's own header, and each plate's
    block of ``model_settings.config``, its ``filament_sequence.json`` entry
    and its G-code relationship come from that plate's own output (upstream
    #3898). ``source_3mf_bytes`` provides a fallback for
    per-plate thumbnails the sliced outputs omit (BS with ``--arrange`` rarely
    writes a fresh per-plate preview).

    Single-element input is a passthrough. Empty input raises ``ValueError``.
    """
    if not plate_outputs:
        raise ValueError("merge_plate_3mfs: at least one plate output required")
    ordered = sorted(plate_outputs, key=lambda p: p[0])

    if len(ordered) == 1:
        return ordered[0][1]

    from backend.app.utils.threemf_tools import repair_3mf_model_settings

    def _per_plate_entries(n: int) -> set[str]:
        return {
            f"Metadata/plate_{n}.gcode",
            f"Metadata/plate_{n}.gcode.md5",
            f"Metadata/plate_{n}.json",
            f"Metadata/plate_{n}.png",
            f"Metadata/plate_{n}_small.png",
            f"Metadata/plate_no_light_{n}.png",
            f"Metadata/top_{n}.png",
            f"Metadata/pick_{n}.png",
        }

    # Read each plate's output once: its <plate> block of slice_info.config,
    # its own entry of model_settings.config and filament_sequence.json
    # (upstream #3898), and the per-plate artifacts to overlay. The <plate>
    # blocks are taken as text, so the unescaped values the CLI writes
    # elsewhere in model_settings.config don't matter here; the base is
    # repaired below, as it is what the merged file carries. A plate whose
    # output can't be read is skipped -- better to ship a partial multi-plate
    # 3MF than to fail the whole merge.
    slice_info_blocks: list[str] = []
    slice_info_header = _DEFAULT_SLICE_INFO_HEADER
    plate_model_settings: dict[int, str] = {}
    plate_sequences: dict[int, bytes] = {}
    plate_artifacts: dict[int, dict[str, bytes]] = {}
    for index, (plate_num, plate_bytes) in enumerate(ordered):
        try:
            with zipfile.ZipFile(BytesIO(plate_bytes), "r") as zf:
                names = set(zf.namelist())
                slice_info = (
                    zf.read(_SLICE_INFO_PATH).decode("utf-8", errors="replace") if _SLICE_INFO_PATH in names else None
                )
                if _MODEL_SETTINGS_PATH in names:
                    plate_model_settings[plate_num] = zf.read(_MODEL_SETTINGS_PATH).decode("utf-8", errors="replace")
                if _FILAMENT_SEQUENCE_PATH in names:
                    plate_sequences[plate_num] = zf.read(_FILAMENT_SEQUENCE_PATH)
                if index > 0:
                    plate_artifacts[plate_num] = {
                        name: zf.read(name) for name in _per_plate_entries(plate_num) if name in names
                    }
        except (zipfile.BadZipFile, OSError, KeyError) as exc:
            logger.warning("merge_plate_3mfs: couldn't read plate %d (%s); skipping", plate_num, exc)
            continue
        if slice_info is None:
            continue
        match = _PLATE_BLOCK_RE.search(slice_info)
        if match:
            slice_info_blocks.append(match.group(0))
        # The header (slicer version) as the slicer wrote it, from the first
        # plate that has one.
        header = _SLICE_INFO_HEADER_RE.search(slice_info)
        if header and slice_info_header is _DEFAULT_SLICE_INFO_HEADER:
            slice_info_header = header.group(0)

    combined_slice_info = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<config>\n"
        f"  {slice_info_header}\n" + "\n".join(f"  {block}" for block in slice_info_blocks) + "\n</config>\n"
    ).encode("utf-8")

    def _source_thumbnail_fallback(plate_num: int) -> dict[str, bytes]:
        if source_3mf_bytes is None:
            return {}
        wanted = {
            f"Metadata/plate_{plate_num}.png",
            f"Metadata/plate_{plate_num}_small.png",
        }
        found: dict[str, bytes] = {}
        try:
            with zipfile.ZipFile(BytesIO(source_3mf_bytes), "r") as src_zf:
                for name in src_zf.namelist():
                    if name in wanted:
                        found[name] = src_zf.read(name)
        except (zipfile.BadZipFile, OSError) as exc:
            logger.warning("merge_plate_3mfs: source thumbnail fallback failed (%s)", exc)
        return found

    base_num, base_bytes = ordered[0]
    out_buf = BytesIO()
    base_zip_names: set[str] = set()
    with (
        zipfile.ZipFile(BytesIO(repair_3mf_model_settings(base_bytes)), "r") as base_zf,
        zipfile.ZipFile(out_buf, "w", zipfile.ZIP_DEFLATED) as out_zf,
    ):
        base_names = set(base_zf.namelist())
        # Every plate's G-code the merged file carries, for the rels the
        # slicer lists them in (upstream #3898).
        gcode_names = sorted(
            {name for name in base_names if _PLATE_GCODE_RE.fullmatch(name)}
            | {name for artifacts in plate_artifacts.values() for name in artifacts if _PLATE_GCODE_RE.fullmatch(name)},
            key=lambda name: int(name.removeprefix("Metadata/plate_").removesuffix(".gcode")),
        )

        # Pass 1: emit base entries, with the files every plate writes its own
        # part of merged. Track which per-plate-N thumbnails the base actually
        # had so the fallback below can fill in the ones that are missing.
        for item in base_zf.infolist():
            base_zip_names.add(item.filename)
            payload = base_zf.read(item.filename)
            if item.filename == _SLICE_INFO_PATH:
                payload = combined_slice_info
            elif item.filename == _MODEL_SETTINGS_PATH:
                payload = _merged_model_settings(
                    payload.decode("utf-8", errors="replace"), plate_model_settings
                ).encode("utf-8")
            elif item.filename == _FILAMENT_SEQUENCE_PATH:
                payload = _merged_filament_sequence(payload, plate_sequences) or payload
            elif item.filename == _MODEL_SETTINGS_RELS_PATH and gcode_names:
                payload = _gcode_relationships(gcode_names)
            out_zf.writestr(item, payload)

        for name, payload in _source_thumbnail_fallback(base_num).items():
            if name not in base_zip_names:
                out_zf.writestr(name, payload)
                base_zip_names.add(name)

        # Pass 2: overlay per-plate artifacts from the other plates' 3MFs,
        # falling back to the source for any plate-N thumbnails the slicer
        # didn't write.
        for plate_num, artifacts in plate_artifacts.items():
            for name, payload in artifacts.items():
                out_zf.writestr(name, payload)
            for name, payload in _source_thumbnail_fallback(plate_num).items():
                if name not in artifacts and name not in base_zip_names:
                    out_zf.writestr(name, payload)

    return out_buf.getvalue()


def _with_own_colour(anchor_json: str, own_json: str) -> str:
    """*anchor_json* carrying *own_json*'s ``filament_colour`` (upstream #3355).

    The substitution exists for the slicer's material and printer checks,
    which never read the colour. Copying the anchor's colour too recoloured
    the slot in the sliced file, and the print's AMS matching then followed
    it — so a slot wrongly taken for unused (painted filaments were, for as
    long as ``paint_color`` was misread) printed in another slot's colour.

    The anchor's own text is returned untouched when there is nothing to
    carry: a profile that is not a JSON object, a slot with no colour of its
    own, or one whose colour is already the anchor's.
    """
    try:
        anchor = json.loads(anchor_json)
        own = json.loads(own_json)
    except (json.JSONDecodeError, TypeError):
        return anchor_json
    if not isinstance(anchor, dict) or not isinstance(own, dict) or "filament_colour" not in own:
        return anchor_json
    if anchor.get("filament_colour") == own["filament_colour"]:
        return anchor_json
    return json.dumps({**anchor, "filament_colour": own["filament_colour"]})


def plate_used_slots(
    source_3mf: bytes | Path,
    plate_id: int | None,
    support_slots: set[int] | None = None,
    slot_map: SlotMap | None = None,
) -> set[int] | None:
    """The 1-indexed filament slots ``plate_id`` prints with, or ``None`` when unknown.

    ``source_3mf`` is the file's bytes, or its path (read without loading it whole;
    a caller on the event loop runs this in a thread).

    ``support_slots`` are the support and region-picker slots of the process
    settings the slice runs with. A caller that knows them passes them: a slot
    picked in the slice dialog is in no file, and a support slot the dialog
    switched off is still in the file (upstream #3736). ``None`` reads them
    from the 3MF's own ``project_settings.config`` and what the plate's objects
    set for themselves in ``model_settings.config``.

    The plate's own slots are :func:`plate_model_slots`: its geometry, else
    the filaments its slice used. The Slice dialog marks a slot used by the
    same function (``services/dialog_filaments``) and adds the same process
    slots of its own settings, so a row it offers is a slot this keeps.

    A mixed filament prints its components (G01·Н §6): on this FINAL set –
    geometry, tool changes and process slots – each mix of the project adds
    the components of its recipe (``project_settings.config``, never a
    previous slice's ``<mixed_filament>``), so a mix only a support interface
    or an object's walls print keeps its components too. The mix's own slot
    stays in the set. ``slot_map`` (slots added before the mixes, §13) puts
    what the file names – its geometry, its process slots, the recipes – in
    the slice's numbering; ``support_slots`` a caller passes are the slice's
    own numbers already.

    ``None`` means "treat every slot as used": ``plate_id`` is not a real plate
    (``None``, or ``0`` for slice-all), the source is not a readable 3MF, or it
    names neither the plate's objects' filaments nor its slice's. The last case
    usually means a single-filament unsliced project, and reading "no info" as
    "every slot is used" matches the Slice dialog's fail-open default. Callers
    that rewrite slots must leave the person's picks alone on ``None``.
    """
    if plate_id is None or plate_id < 1:
        return None
    from backend.app.utils.mixed_filaments import project_mixes, with_mix_components
    from backend.app.utils.threemf_tools import (
        ZIP_READ_ERRORS,
        extract_support_filament_slots_from_3mf,
        plate_model_slots,
    )

    def renumber(slots: set[int] | None) -> set[int] | None:
        if slots is None or slot_map is None:
            return slots
        return {slot_map.new(slot) for slot in slots}

    try:
        with zipfile.ZipFile(source_3mf if isinstance(source_3mf, Path) else BytesIO(source_3mf), "r") as zf:
            # Geometry-derived slots (per-object metadata, paint_color, height
            # ranges, tool changes) plus the process-derived ones. Supports aren't attached to
            # object geometry, so the geometry pass alone misses
            # PVA-in-support-slot setups (#1881).
            used = renumber(plate_model_slots(zf, plate_id))
            if support_slots is None:
                support_slots = renumber(extract_support_filament_slots_from_3mf(zf, plate_id))
            mixes = project_mixes(zf)
    except (DefusedXmlException, *ZIP_READ_ERRORS) as exc:
        # DefusedXmlException: a model_settings the safe parser refuses (a DOCTYPE
        # with entities) tells nothing about the plate either.
        logger.warning("Plate-filament parse failed (%s); leaving filament list unchanged", exc)
        return None
    # No geometry means "every slot is used". The process slots must not turn
    # that into "only the support slot is used", which would rewrite the
    # model's own filament to the support material (upstream #3736).
    if not used:
        return None
    if slot_map is not None:
        mixes = tuple(slot_map.renumbered(mix) for mix in mixes)
    return with_mix_components(used | support_slots, mixes)


_PLATE_MAP_MODE_RE = re.compile(r'<metadata\s+key="filament_map_mode"\s+value="([^"]*)"\s*/>')
_PLATE_MAPS_RE = re.compile(r'<metadata\s+key="filament_maps"\s+value="([^"]*)"\s*/>')


_PLATE_MAPS_VALUE_RE = re.compile(r'(<metadata\s+key="filament_maps"\s+value=")([^"]*)("\s*/>)')


def renumbered_plate_maps(model_settings: str, slot_map: SlotMap | None) -> str:
    """``model_settings.config`` text with each plate's ``filament_maps`` in the slice's numbering (G01·Н §13).

    The slicer's renumbering leaves the plate maps alone, so the farm writes them: an entry for each
    added slot goes after the physical slots' – before the mixes' in a map of every slot (M1), at the
    end of a map of the physical slots (M6). An added slot's entry is ``1``, there for the length the CLI
    reads, never a pin (the nozzle plan places the slot). A map shorter than the physical slots is left
    as it is.
    """
    if slot_map is None or not slot_map.added:
        return model_settings

    def grow(match: re.Match) -> str:
        entries = match.group(2).split()
        if len(entries) < slot_map.physical:
            return match.group(0)
        cut = slot_map.physical
        grown = [*entries[:cut], *(["1"] * slot_map.added), *entries[cut:]]
        return f"{match.group(1)}{' '.join(grown)}{match.group(3)}"

    return _PLATE_MAPS_VALUE_RE.sub(grow, model_settings)


def plate_manual_maps(source_3mf: bytes | Path, slot_map: SlotMap | None = None) -> dict[int, list[int]]:
    """Each plate's own filament map (slicer extruder per filament, from 1), for the plates
    whose own ``filament_map_mode`` is Manual in ``model_settings.config`` (Bambu Studio 2.x;
    upstream ``has_manual_plate_filament_map``). Anything unreadable — no file, a plate
    without its id, an entry that is no extruder — is no map at all: ``{}``.

    ``slot_map`` (slots added before the mixes, G01·Н §13): the maps in the slice's numbering, as
    :func:`renumbered_plate_maps` writes them into the copy the slicer cuts."""
    from backend.app.utils.threemf_tools import ZIP_READ_ERRORS

    try:
        with zipfile.ZipFile(source_3mf if isinstance(source_3mf, Path) else BytesIO(source_3mf), "r") as zf:
            if _MODEL_SETTINGS_PATH not in zf.namelist():
                return {}
            xml = renumbered_plate_maps(zf.read(_MODEL_SETTINGS_PATH).decode("utf-8"), slot_map)
    except (UnicodeDecodeError, *ZIP_READ_ERRORS) as exc:
        logger.warning("Plate filament maps unreadable (%s); no plate keeps its own map", exc)
        return {}
    maps: dict[int, list[int]] = {}
    for block in _MODEL_SETTINGS_PLATE_RE.finditer(xml):
        text = block.group(0)
        mode = _PLATE_MAP_MODE_RE.search(text)
        if mode is None or mode.group(1).strip().lower() != "manual":
            continue
        plater_id = _PLATER_ID_RE.search(text)
        entries = _PLATE_MAPS_RE.search(text)
        values = entries.group(1).split() if entries else []
        if plater_id is None or not values or not all(v.isdigit() and int(v) >= 1 for v in values):
            logger.warning("A Manual plate's filament map is unreadable; no plate keeps its own map")
            return {}
        maps[int(plater_id.group(1))] = [int(v) for v in values]
    return maps


def profile_filament_type(profile_json: str) -> str | None:
    """The ``filament_type`` a filament profile JSON names, or ``None``."""
    try:
        profile = json.loads(profile_json)
    except (json.JSONDecodeError, TypeError):
        return None
    value = profile.get("filament_type") if isinstance(profile, dict) else None
    if isinstance(value, list):
        value = value[0] if value else None
    return value.strip() or None if isinstance(value, str) else None


def _mix_components(source_3mf: bytes | Path, slot_map: SlotMap | None) -> set[int]:
    """Every slot a mix of the project is made of, in the slice's numbering."""
    from backend.app.utils.mixed_filaments import project_mixes
    from backend.app.utils.threemf_tools import ZIP_READ_ERRORS

    try:
        with zipfile.ZipFile(source_3mf if isinstance(source_3mf, Path) else BytesIO(source_3mf), "r") as zf:
            mixes = project_mixes(zf)
    except ZIP_READ_ERRORS:
        return set()
    if slot_map is not None:
        mixes = tuple(slot_map.renumbered(mix) for mix in mixes)
    return {component for mix in mixes for component in mix.components}


def substitute_unused_plate_filaments(
    source_3mf_bytes: bytes,
    plate_id: int | None,
    items: list[str],
    support_slots: set[int] | None = None,
    slot_map: SlotMap | None = None,
) -> list[str]:
    """Replace any filament-list entry whose 1-indexed slot isn't used by
    ``plate_id`` with the entry from the plate's lowest *used* slot — its
    profile, that is; the slot keeps its own ``filament_colour``
    (:func:`_with_own_colour`).

    The anchor is the lowest used slot, NOT slot 1 (upstream #2628). Slot 1 is
    itself unused on plenty of plates, and anchoring there did the two things
    this function exists to prevent: the substitution became a no-op for the
    slot that needed it most, and — with more than one unused slot — it
    propagated slot 1's own preset (in the reported case an ``@Bambu Lab H2D``
    profile baked into the source 3MF) into every other unused slot, blocking an
    A1 slice on slots the plate doesn't even use: BambuStudio checks every
    loaded filament profile against the printer ("filament preset X (slot N)
    is not compatible with printer Y", exit -5), the slots the plate prints
    with or not.

    Why: the slice modal lets the user pick a filament profile per slot, but
    each plate in a multi-plate project only uses a subset of those slots.
    The modal still submits the unused rows' dropdown values, and that check
    reads them all. Substituting unused entries with the anchor's filament
    keeps the array length intact (so the source 3MF's per-slot references
    stay valid) while every loaded profile is one the plate prints with.

    The temperature check ("the temperature difference of the filaments used
    is too large", exit 194) is no reason for it: it reads only the filaments
    the plate prints with (``Print::extruders()``), in OrcaSlicer and in every
    Bambu Studio that had it (2.9.1 removed it), so no unused slot trips it.

    ``support_slots``, ``slot_map``: see :func:`plate_used_slots`.

    A slot the plate does not print that is a component of a mix of the
    project (any mix: the CLI checks every one, G01·Н §9) takes the profile of
    the lowest printed slot of its own requested ``filament_type`` instead, or
    keeps its own when no printed slot has that type: the lowest printed slot
    of another type would make the mix one of two materials for the CLI.

    No-op when :func:`plate_used_slots` does not know the plate's slots, or
    ``items`` has fewer than 2 entries.
    """
    if len(items) < 2:
        return items
    used = plate_used_slots(source_3mf_bytes, plate_id, support_slots, slot_map)
    if used is None:
        return items
    out = list(items)
    # Anchor on the lowest used slot that actually exists in the list. A plate
    # can reference a slot beyond the submitted list (a truncated or mismatched
    # pick set) — those can't be an anchor, and if none of the used slots is in
    # range there is nothing trustworthy to copy from, so leave the user's picks
    # alone rather than inventing a substitution.
    in_range_used = sorted(s for s in used if 1 <= s <= len(out))
    if not in_range_used:
        return items
    anchor_slot = in_range_used[0]
    components = _mix_components(source_3mf_bytes, slot_map)
    substituted = []
    for idx in range(len(out)):
        slot = idx + 1
        if slot not in used:
            anchor = anchor_slot
            if slot in components:
                own_type = profile_filament_type(items[idx])
                anchor = next(
                    (s for s in in_range_used if own_type and profile_filament_type(items[s - 1]) == own_type), None
                )
                if anchor is None:
                    continue
            substituted.append(slot)
            out[idx] = _with_own_colour(items[anchor - 1], items[idx])
    if substituted:
        logger.info(
            "Substituted slot-%s filament for unused slot(s) %s on plate %s "
            "(avoids the loaded-filament printer-compatibility check)",
            anchor_slot,
            substituted,
            plate_id,
        )
    return out
