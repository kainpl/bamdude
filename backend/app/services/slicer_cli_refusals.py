"""A slicer CLI refusal, said by a sentence of ours chosen by the number's name.

The sidecar answers a refusal of the slicer CLI with its number, the plate it
names, which slicer it is, the slicer's own text and its diagnostic
(``slicer_api.SlicerCliRefusal``). The number means different things in the two
slicers (``-25`` is a 3MF feature in Bambu Studio and the statistics export in
OrcaSlicer), so the sentence is chosen by the constant's NAME, read from the
mirror of both tables (``data/slicer_cli_errors.json``, taken from the tags the
sidecar builds by ``scripts/snapshot_slicer_cli_errors.py``).

The message is composed in English where it is raised; the boundary translates
it (``i18n/api_errors.translate_sentence``): a form and the sentence inside it,
one level deep. The slicer's own words go in quotes, which the boundary never
translates – a slicer line such as "Plate 1: …" would otherwise match our plate
form and be translated by half. Both dictionaries are plain assignments listed
in ``scripts/api_error_catalog.FORWARDED_MESSAGE_MAPS``, so the catalog holds
every sentence and form; they are filled by ``str.format``, never an f-string.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

_MIRROR = Path(__file__).resolve().parents[1] / "data" / "slicer_cli_errors.json"

# The slicer's words after our sentence keep their end within this many characters.
WORDS_LIMIT = 500

# One sentence per constant name of either slicer's CLI table (CLI_SUCCESS is
# no refusal). Never starting with "Plate " – the plate form would read it wrong.
SLICER_CLI_REFUSAL_MESSAGES = {
    "CLI_ENVIRONMENT_ERROR": (
        "The slicer could not set up its working environment. Restart the slicer containers and slice again."
    ),
    "CLI_INVALID_PARAMS": (
        "The slicer refused the parameters of this slice, such as a plate the file does not have. "
        "Check the plate and the profiles picked in the Slice dialog."
    ),
    "CLI_FILE_NOTFOUND": "The slicer could not find the files of this slice. Slice again.",
    "CLI_FILELIST_INVALID_ORDER": (
        "The slicer received the files of this slice in an order it does not accept. Slice again."
    ),
    "CLI_CONFIG_FILE_ERROR": (
        "The slicer could not load the selected printer, process or filament profiles. "
        "Check that they belong to this printer, or pick others."
    ),
    "CLI_DATA_FILE_ERROR": (
        "The slicer could not read the model file. Check that it opens in a slicer, or export it again."
    ),
    "CLI_INVALID_PRINTER_TECH": "The selected printer profile is not for an FDM printer. Pick an FDM printer profile.",
    "CLI_UNSUPPORTED_OPERATION": (
        "The slicer does not support an instruction of this slice. "
        "Check that the slicer containers run the version BamDude expects."
    ),
    "CLI_COPY_OBJECTS_ERROR": (
        "The slicer could not copy the objects of the project. Check the project, or slice fewer copies."
    ),
    "CLI_SCALE_TO_FIT_ERROR": (
        "The slicer could not scale an object to fit the plate. Scale the object in the project so that it fits."
    ),
    "CLI_EXPORT_STL_ERROR": (
        "The slicer could not write the STL file. "
        "Slice again; if it repeats, check the free disk space of the slicer containers."
    ),
    "CLI_EXPORT_OBJ_ERROR": (
        "The slicer could not write the OBJ file. "
        "Slice again; if it repeats, check the free disk space of the slicer containers."
    ),
    "CLI_EXPORT_3MF_ERROR": (
        "The slicer could not write the sliced 3MF file. "
        "Slice again; if it repeats, check the free disk space of the slicer containers."
    ),
    "CLI_OUT_OF_MEMORY": (
        "The slicer ran out of memory. Simplify the model, slice one plate at a time, "
        "or give the slicer containers more memory."
    ),
    "CLI_3MF_NOT_SUPPORT_MACHINE_CHANGE": (
        "The slicer cannot move this project to the selected printer. "
        "Pick the printer the project was made for, or change the printer in the project."
    ),
    "CLI_3MF_NEW_MACHINE_NOT_SUPPORTED": (
        "The selected printer is not compatible with this project. Pick a printer the project can be sliced for."
    ),
    "CLI_PROCESS_NOT_COMPATIBLE": (
        "The process profile does not fit the selected printer. "
        "Pick a process profile of this printer in the Slice dialog."
    ),
    "CLI_INVALID_VALUES_IN_3MF": (
        "The project holds settings with values the slicer does not accept. "
        "Open the project in a slicer, correct those settings and save it again."
    ),
    "CLI_POSTPROCESS_NOT_SUPPORTED": (
        "The process profile runs post-processing scripts, which the slicer cannot run on the server. "
        "Remove them from the process profile."
    ),
    "CLI_PRINTABLE_SIZE_REDUCED": (
        "The selected printer's bed is smaller than the bed the project was made for. "
        "Pick a printer with a bed of that size, or fit the project to the smaller bed."
    ),
    "CLI_OBJECT_ARRANGE_FAILED": (
        'The slicer could not arrange the objects on the bed. Turn off "Auto-arrange on the bed" '
        "in the Slice dialog to keep the project's layout, or make room on the plate."
    ),
    "CLI_OBJECT_ORIENT_FAILED": (
        'The slicer could not orient the objects. Turn off "Auto-orient objects" in the Slice dialog.'
    ),
    "CLI_MODIFIED_PARAMS_TO_PRINTER": (
        "The project changes the printer's printable area, printable height or excluded areas, "
        "which the slicer does not accept. Reset these printer settings in the project."
    ),
    "CLI_FILE_VERSION_NOT_SUPPORTED": (
        "The project was saved by a slicer version this slicer does not support, such as a beta. "
        "Save it again in a released version."
    ),
    "CLI_3MF_FEATURE_NOT_SUPPORTED": (
        "The project uses experimental features this slicer does not support. "
        "Turn them off in the project and save it again."
    ),
    "CLI_EXPORT_STATISTICS_ERROR": "The slicer could not write the G-code statistics. Slice again.",
    "CLI_NO_SUITABLE_OBJECTS": (
        'No object lies fully inside the printable area. Turn on "Auto-arrange on the bed" in the Slice dialog, '
        "or move, rotate or scale the object in the project – an object may fit only when rotated."
    ),
    "CLI_VALIDATE_ERROR": (
        "Some slice settings of the project do not work together. "
        "Open the project in a slicer, slice every plate there and correct what it reports."
    ),
    "CLI_OBJECTS_PARTLY_INSIDE": (
        "Some objects reach over the edge of the bed. Move them fully inside the printable area, "
        'or turn on "Auto-arrange on the bed" in the Slice dialog.'
    ),
    "CLI_EXPORT_CACHE_DIRECTORY_CREATE_FAILED": (
        "The slicer could not create a folder for its cache. "
        "Check the free disk space of the slicer containers and slice again."
    ),
    "CLI_EXPORT_CACHE_WRITE_FAILED": (
        "The slicer could not write its cache. Check the free disk space of the slicer containers and slice again."
    ),
    "CLI_IMPORT_CACHE_NOT_FOUND": "The slicer could not find its cache. Slice again.",
    "CLI_IMPORT_CACHE_DATA_CAN_NOT_USE": "The slicer could not read its cache. Slice again.",
    "CLI_IMPORT_CACHE_LOAD_FAILED": "The slicer could not load its cache. Slice again.",
    "CLI_SLICING_TIME_EXCEEDS_LIMIT": (
        "Slicing a plate took longer than the slicer allows. Simplify the model or use a larger layer height."
    ),
    "CLI_TRIANGLE_COUNT_EXCEEDS_LIMIT": "A plate has more triangles than the slicer allows. Simplify the model.",
    "CLI_NO_SUITABLE_OBJECTS_AFTER_SKIP": (
        "No printable object is left to slice once the skipped objects are left out. "
        "Keep at least one printable object on the plate."
    ),
    "CLI_FILAMENT_NOT_MATCH_BED_TYPE": (
        "A filament of this slice cannot be printed on the selected bed plate. "
        "Pick another bed plate in the Slice dialog, or another filament for that slot."
    ),
    "CLI_FILAMENTS_DIFFERENT_TEMP": (
        "The filaments of this slice need print temperatures too far apart to print together. "
        "Pick filaments with closer temperatures."
    ),
    "CLI_OBJECT_COLLISION_IN_SEQ_PRINT": (
        "Printed one by one, the objects collide with the print head. "
        "Space them further apart in the project, or print them by layer."
    ),
    "CLI_OBJECT_COLLISION_IN_LAYER_PRINT": (
        'Objects of the plate overlap. Move them apart in the project, or turn on "Auto-arrange on the bed" '
        "in the Slice dialog."
    ),
    "CLI_SPIRAL_MODE_INVALID_PARAMS": (
        "Some slice settings do not work with spiral vase mode. "
        "Turn spiral vase mode off, or change those settings in the project."
    ),
    "CLI_FILAMENT_CAN_NOT_MAP": (
        "Some filaments cannot be assigned to an extruder of this printer. "
        "Change the filament sides in the Slice dialog, or pick other filaments."
    ),
    "CLI_ONLY_ONE_TPU_SUPPORTED": (
        "A print may use at most one TPU filament. Replace the other TPU filaments of this slice."
    ),
    "CLI_FILAMENTS_NOT_SUPPORTED_BY_EXTRUDER": (
        "Some filaments cannot be printed by the extruder they are assigned to. "
        "Change the filament sides in the Slice dialog, or pick other filaments."
    ),
    "CLI_MIXED_FILAMENT_INVALID": (
        "A mixed filament of the project is invalid: its components are of different filament types, "
        "or it has no filament of its own. Correct the mixed filament in the project."
    ),
    "CLI_SLICING_ERROR": (
        "The slicer could not slice the model. Often a part floats in the air or is too thin and leaves "
        "empty layers, or G-code paths overlap – check the model and its supports."
    ),
    "CLI_GCODE_PATH_CONFLICTS": (
        "G-code paths collide after slicing. Move the prime tower further from the other objects, "
        "or check that the project slices in a slicer."
    ),
    "CLI_GCODE_PATH_IN_UNPRINTABLE_AREA": (
        "After slicing, G-code lies where one extruder of this printer cannot print. "
        "Move the objects, or change the filament sides in the Slice dialog."
    ),
    "CLI_FILAMENT_UNPRINTABLE_ON_FIRST_LAYER": (
        "A filament of the first layer cannot be printed on the selected bed plate. "
        "Pick another bed plate in the Slice dialog, or another filament for the first layer."
    ),
    "CLI_GCODE_PATH_OUTSIDE": (
        "After slicing, G-code lies outside the printable area – often support, the prime tower, a brim or a skirt. "
        "Move the prime tower further inside the plate, or the objects away from its edge."
    ),
    "CLI_GCODE_IN_WRAPPING_DETECT_AREA": (
        "After slicing, G-code lies in the printer's wrapping detection area. "
        "Move the objects away from that area of the plate."
    ),
}

# The plate in front and the slicer's words behind; the words are quoted, so the
# boundary leaves them as the slicer wrote them.
SLICER_CLI_REFUSAL_FORMS = {
    "plate": "Plate {}: {}",
    "says": '{} The slicer says: "{}"',
    "plate_says": 'Plate {}: {} The slicer says: "{}"',
    "unknown": "The slicer refused the slice with error {}.",
}


@lru_cache(maxsize=1)
def _mirror() -> dict:
    return json.loads(_MIRROR.read_text(encoding="utf-8"))


def mirrored_tag(slicer: str) -> str | None:
    """The release of ``slicer`` ("bambu" or "orca") this BamDude was checked with, as a version: ``2.5.4``."""
    table = _mirror().get(slicer)
    return table["tag"].removeprefix("v") if table else None


def _entry(slicer: str, code: int) -> dict | None:
    table = _mirror().get(slicer)
    return table["errors"].get(str(code)) if table else None


def constant_name(slicer: str, code: int) -> str | None:
    """The constant ``code`` names in ``slicer``'s CLI table, or None (a slicer or number the mirror lacks)."""
    entry = _entry(slicer, code)
    return entry["name"] if entry else None


def table_text(slicer: str, code: int) -> str | None:
    """The text ``slicer``'s CLI table writes for ``code``, byte for byte, or None."""
    entry = _entry(slicer, code)
    return entry["text"] if entry else None


def _keep_end(words: str) -> str:
    return words if len(words) <= WORDS_LIMIT else "…" + words[-(WORDS_LIMIT - 1) :]


def compose_refusal(*, slicer: str, code: int, plate: int | None, slicer_text: str, diagnostic: str | None) -> str:
    """The English message of a CLI refusal; the boundary translates it.

    ``plate`` is already decided (≥ 1 to name it, else None). The slicer's words
    are its diagnostic unless that is its table text again, else its own text when
    that is not the table's (an older or newer slicer, OrcaSlicer's own ``-50``);
    for a number the mirror does not know, its text and then a diagnostic that
    differs. Blank words add nothing.
    """
    diagnostic = (diagnostic or "").strip()
    name = constant_name(slicer, code)
    sentence = SLICER_CLI_REFUSAL_MESSAGES.get(name) if name else None
    if sentence is None:
        sentence = SLICER_CLI_REFUSAL_FORMS["unknown"].format(code)
        own = slicer_text.strip()
        words = " ".join(part for part in (own, diagnostic if diagnostic != own else "") if part)
    else:
        table = table_text(slicer, code) or ""
        if diagnostic and diagnostic != table.strip():
            words = diagnostic
        elif slicer_text != table:
            words = slicer_text
        else:
            words = ""
    words = _keep_end(words.strip())
    if plate is not None and words:
        return SLICER_CLI_REFUSAL_FORMS["plate_says"].format(plate, sentence, words)
    if plate is not None:
        return SLICER_CLI_REFUSAL_FORMS["plate"].format(plate, sentence)
    if words:
        return SLICER_CLI_REFUSAL_FORMS["says"].format(sentence, words)
    return sentence
