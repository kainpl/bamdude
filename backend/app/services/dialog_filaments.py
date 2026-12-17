"""What a file's filament-requirements endpoint answers the Slice and Print dialogs.

The library and archive endpoints (``GET …/filament-requirements``) read one 3MF
the same way, and the whole read runs in a worker thread, never on the event
loop: a large project's ``slice_info.config``, ``model_settings.config``,
``3dmodel.model`` and plate settings take real time to inflate and parse.

The read comes in two halves around the one awaited step between them, the
preview slice that answers for an unsliced project whose plate names no
filament (:func:`read_plate_filaments` says when it is needed):

1. :func:`read_plate_filaments` – the plate's filament rows, what its objects
   set for themselves and the project's own slot settings;
2. :func:`finish_plate_filaments` – the rows sorted and given their nozzle,
   rack group and the plate's track-switch plan.

Which rows the Slice dialog marks used is :func:`plate_model_slots` with the
components of every mix among them (``with_mix_components``, G01·Н §6), the same
set the slice job's filament substitution starts from
(``slicer_3mf_convert.plate_used_slots``); the dialog adds the process slots of
its own settings, and the components of a mix they name, as the job adds those
of the settings it runs with.
"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import defusedxml.ElementTree as ET
from defusedxml import DefusedXmlException

from backend.app.services.filament_requirements import annotate_rack_groups
from backend.app.services.track_switch_plan import read_track_switch_plan
from backend.app.utils.mixed_filaments import (
    has_layer_height_profile,
    mix_dict,
    mixes_follow_physical,
    physical_slot_count,
    plate_mix_components,
    plate_mixes,
    project_mixes,
    with_mix_components,
)
from backend.app.utils.threemf_tools import (
    ZIP_READ_ERRORS,
    expand_to_project_slots,
    extract_nozzle_mapping_from_3mf,
    extract_plate_extruder_set_from_3mf,
    extract_project_filaments_from_3mf,
    extract_support_filament_slots_from_3mf,
    plate_model_slots,
    plate_object_slot_settings,
    plate_tool_change_slots,
    project_slot_settings,
    read_model_settings,
    slice_filament_is_used,
)


@dataclass
class PlateFilaments:
    """The first half of an answer (:func:`read_plate_filaments`)."""

    filaments: list[dict] = field(default_factory=list)
    # What each object on the plate sets for itself: ``{"own": …, "parts": […]}``.
    object_slot_settings: list[dict[str, object]] = field(default_factory=list)
    # ``threemf_tools.project_slot_settings``: the project's own, as each kind of slice reads them.
    project_slot_settings: dict[str, object] = field(default_factory=dict)
    # An unsliced project whose plate names no filament: a preview slice says which rows are used.
    needs_preview: bool = False
    # The mixes the plate prints (``mixed_filaments.mix_dict``, the file's slot numbers): never rows.
    mixed_filaments: list[dict] = field(default_factory=list)
    # The Slice dialog only (``full_slots``): every mix of the project – its recipes expand the
    # process slots of the dialog's own settings – how many slots are physical, whether the mixes
    # stand after them, and whether the project has a variable layer height.
    project_mixes: list[dict] = field(default_factory=list)
    # The Slice dialog only: per plate, the slots of the mixes its geometry prints (:func:`plates_model_mixes`).
    model_mixes: dict[int, list[int]] = field(default_factory=dict)
    physical_slots: int | None = None
    mixes_follow_physical: bool = True
    variable_layer_height: bool = False


def _slice_info_rows(zf: zipfile.ZipFile, plate_id: int | None) -> list[dict]:
    """The filaments ``slice_info.config`` says the plate (or, without one, the file) used."""
    if "Metadata/slice_info.config" not in zf.namelist():
        return []
    root = ET.fromstring(zf.read("Metadata/slice_info.config").decode())
    if plate_id is None:
        elements = root.findall(".//filament")
        components = plate_mix_components(root)
    else:
        elements = []
        components = frozenset()
        for plate_elem in root.findall(".//plate"):
            plate_index = None
            for meta in plate_elem.findall("metadata"):
                if meta.get("key") == "index":
                    try:
                        plate_index = int(meta.get("value", ""))
                    except ValueError:
                        pass  # Skip plate with non-numeric index value
                    break
            if plate_index == plate_id:
                elements = plate_elem.findall("filament")
                components = plate_mix_components(plate_elem)
                break
    rows = []
    for filament_elem in elements:
        filament_id = filament_elem.get("id")
        used_m = filament_elem.get("used_m", "0")
        try:
            used_grams = float(filament_elem.get("used_g", "0"))
        except (ValueError, TypeError):
            used_grams = 0
        if slice_filament_is_used(filament_elem, used_grams, mix_components=components) and filament_id:
            rows.append(
                {
                    "slot_id": int(filament_id),
                    "type": filament_elem.get("type", ""),
                    "color": filament_elem.get("color", ""),
                    "used_grams": round(used_grams, 1),
                    "used_meters": float(used_m) if used_m else 0,
                    "tray_info_idx": filament_elem.get("tray_info_idx", ""),
                    # Sliced output already pre-filtered to the used filaments, so
                    # every entry that survives is used by this plate. SliceModal
                    # uses the flag to enable/disable rows; print-dispatch
                    # consumers ignore it.
                    "used_in_plate": True,
                }
            )
    return rows


def read_plate_filaments(file_path: Path, plate_id: int | None, full_slots: bool) -> PlateFilaments:
    """The first half of the answer for ``plate_id`` of the 3MF at ``file_path``. A worker thread's job.

    ``full_slots`` (the Slice dialog only) widens the rows to every project
    slot (#2712) and marks a row used when :func:`plate_model_slots` names its
    slot – the plate's geometry, else what its slice used – or a mix among
    those slots is made of it (``with_mix_components``, G01·Н §6), rather than
    when an earlier slice did: a slot that slice printed only for supports since
    switched off is not the plate's, and a row the dialog offers must be one
    the slice job keeps. Print-time AMS matching leaves it off and gets the
    used-only list it depends on.

    Raises whatever reading the file raises; the caller logs it and answers
    with no rows.
    """
    out = PlateFilaments()
    with zipfile.ZipFile(file_path, "r") as zf:
        filaments = _slice_info_rows(zf, plate_id)
        # The project's mixes: a mix the plate's objects print opens the rows of its components (§6).
        mixes = project_mixes(zf)
        read: dict[str, set[int] | None] = {}

        def model_slots() -> set[int] | None:
            # Read only when asked, and once: the geometry of a large mesh takes time, and
            # print-time matching needs none.
            if "model" not in read:
                read["model"] = plate_model_slots(zf, plate_id) if plate_id is not None and plate_id > 0 else None
            return read["model"]

        # Re-slicing a source that already carries slice_info (#2712). The rows
        # above answer "what does this plate consume", which is what print-time
        # AMS matching needs. The slice modal needs "what slots exist", because
        # its list is positional and the CLI binds entry N to slot N — so a
        # source using only slot 4 handed the user's single pick to slot 1 and
        # sliced slot 4 with the source's embedded default. Widen here rather
        # than in the modal, so the print path keeps the narrow list it depends on.
        if full_slots and filaments:
            filaments = expand_to_project_slots(zf, filaments)
            if (own := model_slots()) is not None:
                own = with_mix_components(own, mixes)
                for filament in filaments:
                    filament["used_in_plate"] = filament["slot_id"] in own

        # What the plate's objects set for themselves, sliced file or not: the
        # slice lays it over its settings for every 3MF, and the dialog lays it
        # over its own.
        if plate_id is not None:
            out.object_slot_settings = [
                {"own": own, "parts": parts} for own, parts in plate_object_slot_settings(zf, plate_id)
            ]
        out.project_slot_settings = project_slot_settings(zf)

        # Unsliced project files: slice_info had no per-plate data. Return the
        # FULL project_settings.config AMS slot list so the slicer CLI receives
        # a profile for every project slot (otherwise it silently fills the gap
        # from embedded defaults — the source's grey support filament leaks into
        # the output even when the user picked white). The rows the plate's
        # objects print with are marked used; the SliceModal disables the rest
        # so the user only interacts with the dropdowns that matter, while the
        # backend still has the complete list to pass to the CLI. A preview
        # slice answers only a plate whose file does not say (upstream #3797).
        if not filaments:
            filaments = extract_project_filaments_from_3mf(zf)
            used = model_slots() if filaments and plate_id is not None else None
            out.needs_preview = bool(filaments) and plate_id is not None and not used
            mark_used(filaments, with_mix_components(used, mixes) if used else used)

        # The plate's mixes, listed apart from the rows (spec §8): a sliced plate's own
        # ``<mixed_filament>``; an unsliced one's among the slots its objects and the file's
        # process settings print with – every mix when its objects say nothing.
        printed = None
        if mixes and plate_id is not None and plate_id > 0 and (own := model_slots()):
            printed = own | extract_support_filament_slots_from_3mf(zf, plate_id)
        out.mixed_filaments = [mix_dict(mix) for mix in plate_mixes(zf, plate_id, printed)]
        if full_slots:
            out.project_mixes = [mix_dict(mix) for mix in mixes]
            out.model_mixes = plates_model_mixes(zf, mixes)
            out.physical_slots = physical_slot_count(zf)
            out.mixes_follow_physical = mixes_follow_physical(zf)
            out.variable_layer_height = has_layer_height_profile(zf)
    out.filaments = filaments
    return out


def mix_fields(plate: PlateFilaments | None, full_slots: bool) -> dict[str, object]:
    """The mix part of a requirements answer, the library's and the archive's alike.

    ``mixed_filaments`` always; for the Slice dialog (``full_slots``) also the
    project's mixes, the physical slot count, whether the mixes stand after the
    physical slots and whether the project has a variable layer height. A read
    that failed (``plate`` ``None``) answers no mixes.
    """
    plate = plate or PlateFilaments()
    out: dict[str, object] = {"mixed_filaments": plate.mixed_filaments}
    if full_slots:
        out.update(
            project_mixes=plate.project_mixes,
            model_mixes=plate.model_mixes,
            physical_slots=plate.physical_slots,
            mixes_follow_physical=plate.mixes_follow_physical,
            variable_layer_height=plate.variable_layer_height,
        )
    return out


def plates_model_mixes(zf: zipfile.ZipFile, mixes) -> dict[int, list[int]]:
    """Per plate of the file, the slots of ``mixes`` its geometry prints – the Slice dialog's ``model_mixes``.

    The dialog's mix block is the project's mixes among its OWN final slot set (spec §6, §9): the
    geometry here, the process slots of the dialog's settings on top. ``mixed_filaments`` is the plate's
    as designed – the file's process slots in it too – so a support mix the dialog's settings leave out
    would stay listed. The geometry is the plate's objects, parts and paint and its tool changes, never
    ``plate_model_slots``' fallback to what a slice used (physical slots only, which would hide the
    plate's mixes); a plate whose objects name no slot is left out, and the dialog reads its mixes as
    designed.
    """
    if not mixes:
        return {}
    try:
        root = read_model_settings(zf)
    except (KeyError, ET.ParseError, DefusedXmlException, *ZIP_READ_ERRORS):
        return {}
    out: dict[int, list[int]] = {}
    for plate in root.findall(".//plate"):
        value = next(
            (meta.get("value") or "" for meta in plate.findall("metadata") if meta.get("key") == "plater_id"), ""
        )
        if not value.isdigit() or int(value) in out:
            continue
        plate_id = int(value)
        geometry = extract_plate_extruder_set_from_3mf(zf, plate_id)
        if geometry:
            geometry |= plate_tool_change_slots(zf, plate_id)
            out[plate_id] = [mix.slot for mix in mixes if mix.slot in geometry]
    return out


def mark_used(filaments: list[dict], used: set[int] | None) -> None:
    """Mark each project row used when ``used`` names its slot – every row when ``used`` is empty or unknown.

    Better to over-enable dropdowns than under-enable and leave the user
    unable to pick a filament the plate actually uses.
    """
    for filament in filaments:
        filament["used_in_plate"] = not used or filament["slot_id"] in used


def finish_plate_filaments(
    file_path: Path, filaments: list[dict], plate_id: int | None, nozzle_plate_id: int | None
) -> dict | None:
    """The second half: ``filaments`` sorted and given their nozzle and rack group. A worker thread's job.

    ``plate_id`` is the plate whose rack groups and track-switch plan apply,
    ``nozzle_plate_id`` the one whose nozzle mapping does (an archive asked for
    no plate answers for the plate it printed). Returns the plate's Filament
    Track Switch inputs for the print dialog's inlet recommendation (``None``
    when the file has none). Mutates ``filaments`` in place.
    """
    filaments.sort(key=lambda x: x["slot_id"])
    with zipfile.ZipFile(file_path, "r") as zf:
        # Enrich with nozzle mapping for dual-nozzle printers — of the plate
        # asked: a multi-plate file may put the same slot on a different nozzle
        # on each plate, and unscoped the last plate in the file won (upstream
        # 19212d066).
        nozzle_mapping = extract_nozzle_mapping_from_3mf(zf, nozzle_plate_id)
        if nozzle_mapping:
            for filament in filaments:
                filament["nozzle_id"] = nozzle_mapping.get(filament["slot_id"])
        # The slicer's Filament Track Switch inputs. A separate block, read by
        # the dialog only — nothing that matches or dispatches reads it.
        track_switch_plan = read_track_switch_plan(zf, plate_id)
    # Nozzle-rack machines (upstream #1784): the print dialog offers a rack
    # position per filament group, which needs the group table as well as the
    # carriage above.
    annotate_rack_groups(filaments, file_path, plate_id)
    return track_switch_plan
