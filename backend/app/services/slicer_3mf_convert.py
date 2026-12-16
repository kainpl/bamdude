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
  temperature validator happy on multi-plate projects.
"""

from __future__ import annotations

import json
import logging
import re
import zipfile
from io import BytesIO
from pathlib import Path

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
    input's ``<plate>`` block. ``source_3mf_bytes`` provides a fallback for
    per-plate thumbnails the sliced outputs omit (BS with ``--arrange`` rarely
    writes a fresh per-plate preview).

    Single-element input is a passthrough. Empty input raises ``ValueError``.
    """
    if not plate_outputs:
        raise ValueError("merge_plate_3mfs: at least one plate output required")
    ordered = sorted(plate_outputs, key=lambda p: p[0])

    if len(ordered) == 1:
        return ordered[0][1]

    plate_blocks: list[str] = []
    for plate_num, plate_bytes in ordered:
        try:
            with zipfile.ZipFile(BytesIO(plate_bytes), "r") as zf:
                if _SLICE_INFO_PATH not in zf.namelist():
                    continue
                xml = zf.read(_SLICE_INFO_PATH).decode("utf-8", errors="replace")
        except (zipfile.BadZipFile, OSError, KeyError) as exc:
            logger.warning("merge_plate_3mfs: couldn't read plate %d slice_info (%s)", plate_num, exc)
            continue
        match = _PLATE_BLOCK_RE.search(xml)
        if match:
            plate_blocks.append(match.group(0))

    combined_slice_info = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<config>\n"
        "  <header>\n"
        '    <header_item key="X-BBL-Client-Type" value="slicer"/>\n'
        '    <header_item key="X-BBL-Client-Version" value="02.06.00.51"/>\n'
        "  </header>\n" + "\n".join(f"  {block}" for block in plate_blocks) + "\n</config>\n"
    ).encode("utf-8")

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
        zipfile.ZipFile(BytesIO(base_bytes), "r") as base_zf,
        zipfile.ZipFile(out_buf, "w", zipfile.ZIP_DEFLATED) as out_zf,
    ):
        for item in base_zf.infolist():
            base_zip_names.add(item.filename)
            if item.filename == _SLICE_INFO_PATH:
                out_zf.writestr(item, combined_slice_info)
            else:
                out_zf.writestr(item, base_zf.read(item.filename))

        for name, payload in _source_thumbnail_fallback(base_num).items():
            if name not in base_zip_names:
                out_zf.writestr(name, payload)
                base_zip_names.add(name)

        for plate_num, plate_bytes in ordered[1:]:
            wanted = _per_plate_entries(plate_num)
            written: set[str] = set()
            try:
                with zipfile.ZipFile(BytesIO(plate_bytes), "r") as plate_zf:
                    for name in plate_zf.namelist():
                        if name in wanted:
                            out_zf.writestr(name, plate_zf.read(name))
                            written.add(name)
            except (zipfile.BadZipFile, OSError) as exc:
                logger.warning(
                    "merge_plate_3mfs: couldn't read plate %d artifacts (%s); skipping",
                    plate_num,
                    exc,
                )
                continue
            for name, payload in _source_thumbnail_fallback(plate_num).items():
                if name not in written and name not in base_zip_names:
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
    source_3mf: bytes | Path, plate_id: int | None, support_slots: set[int] | None = None
) -> set[int] | None:
    """The 1-indexed filament slots ``plate_id`` prints with, or ``None`` when unknown.

    ``source_3mf`` is the file's bytes, or its path (read without loading it whole;
    a caller on the event loop runs this in a thread).

    ``support_slots`` are the support and region-picker slots of the process
    settings the slice runs with. A caller that knows them passes them: a slot
    picked in the slice dialog is in no file, and a support slot the dialog
    switched off is still in the file (upstream #3736). ``None`` reads them
    from the 3MF's own ``project_settings.config``.

    ``None`` means "treat every slot as used": ``plate_id`` is not a real plate
    (``None``, or ``0`` for slice-all), the source is not a readable 3MF, or it
    carries no plate-extruder metadata. The last case usually means a
    single-filament unsliced project, and reading "no info" as "every slot is
    used" matches the Slice dialog's fail-open default. Callers that rewrite
    slots must leave the person's picks alone on ``None``.
    """
    if plate_id is None or plate_id < 1:
        return None
    from backend.app.utils.threemf_tools import (
        extract_plate_extruder_set_from_3mf,
        extract_support_filament_slots_from_3mf,
    )

    try:
        with zipfile.ZipFile(source_3mf if isinstance(source_3mf, Path) else BytesIO(source_3mf), "r") as zf:
            # Geometry-derived slots (per-object metadata + paint_color) plus
            # the process-derived ones. Supports aren't attached to object
            # geometry, so the geometry pass alone misses PVA-in-support-slot
            # setups (#1881).
            used = extract_plate_extruder_set_from_3mf(zf, plate_id)
            if support_slots is None:
                support_slots = extract_support_filament_slots_from_3mf(zf)
    except (zipfile.BadZipFile, OSError) as exc:
        logger.warning("Plate-filament parse failed (%s); leaving filament list unchanged", exc)
        return None
    # No geometry means "every slot is used". The process slots must not turn
    # that into "only the support slot is used", which would rewrite the
    # model's own filament to the support material (upstream #3736).
    if not used:
        return None
    return used | support_slots


def substitute_unused_plate_filaments(
    source_3mf_bytes: bytes, plate_id: int | None, items: list[str], support_slots: set[int] | None = None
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
    A1 slice on slots the plate doesn't even use. BambuStudio validates every
    loaded filament for printer compatibility too ("filament preset X (slot N)
    is not compatible with printer Y", exit -5), not just material spread.

    Why: the slice modal lets the user pick a filament profile per slot, but
    each plate in a multi-plate project only uses a subset of those slots.
    The modal still submits the unused rows' dropdown values, and BambuStudio
    validates every loaded filament for material compatibility — PLA in a used
    slot + ABS defaulted into an unused slot trips "the temperature difference
    of the filaments used is too large" (exit 194). Substituting unused entries
    with slot 1's filament keeps the array length intact (so the source 3MF's
    per-slot references stay valid) while making the loaded set homogeneous.

    ``support_slots``: see :func:`plate_used_slots`.

    No-op when :func:`plate_used_slots` does not know the plate's slots, or
    ``items`` has fewer than 2 entries.
    """
    if len(items) < 2:
        return items
    used = plate_used_slots(source_3mf_bytes, plate_id, support_slots)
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
    substituted = []
    for idx in range(len(out)):
        slot = idx + 1
        if slot not in used:
            substituted.append(slot)
            out[idx] = _with_own_colour(items[anchor_slot - 1], items[idx])
    if substituted:
        logger.info(
            "Substituted slot-%s filament for unused slot(s) %s on plate %s "
            "(avoids the loaded-filament temp-spread and printer-compat validators)",
            anchor_slot,
            substituted,
            plate_id,
        )
    return out
