"""A queue row's print time — one reader shared by the queue route and the
farm forecast (#2573, farm-forecast task 1).

Moved out of ``api/routes/print_queue.py``, which used to keep this cache to
itself even though the forecast loader (task 3) needs the exact same "what is
this row's estimated print time" answer. Behaviour is unchanged: archive-first
(row estimate, then the plate's if the 3MF is on disk), else the library
file's metadata + plate.
"""

import logging
import time
import zipfile
from collections import OrderedDict
from pathlib import Path
from stat import S_ISREG
from threading import Lock
from typing import NamedTuple

import defusedxml.ElementTree as ET

from backend.app.core.config import settings
from backend.app.models.archive import PrintArchive
from backend.app.models.library import LibraryFile
from backend.app.services.printer_feed_snapshot import PrinterFeedSnapshot
from backend.app.services.product_composition import plate_filaments
from backend.app.services.queue_source_descriptor import QueueSourceDescriptor
from backend.app.utils.filament_types import filament_types_compatible, routing_filament_type, support_slot_type
from backend.app.utils.threemf_tools import (
    extract_bed_type_from_3mf,
    extract_filament_usage_from_3mf,
    plate_picture_entry,
)

logger = logging.getLogger(__name__)


def extract_print_time_from_3mf(file_path: Path, plate_id: int | None = None) -> int | None:
    """Extract print time (prediction) from a 3MF file.

    Args:
        file_path: Path to the 3MF file
        plate_id: Optional plate index to filter for (for multi-plate files)

    Returns:
        Print time in seconds, or None if not found
    """
    try:
        with zipfile.ZipFile(file_path, "r") as zf:
            if "Metadata/slice_info.config" not in zf.namelist():
                return None

            content = zf.read("Metadata/slice_info.config").decode()
            root = ET.fromstring(content)

            if plate_id is not None:
                for plate_elem in root.findall(".//plate"):
                    plate_index = None
                    for meta in plate_elem.findall("metadata"):
                        if meta.get("key") == "index":
                            try:
                                plate_index = int(meta.get("value", "0"))
                            except ValueError:
                                pass  # Skip plate with unparseable index
                            break

                    if plate_index == plate_id:
                        for meta in plate_elem.findall("metadata"):
                            if meta.get("key") == "prediction":
                                try:
                                    return int(meta.get("value", "0"))
                                except ValueError:
                                    return None
                        break
            else:
                plate_elem = root.find(".//plate")
                if plate_elem is not None:
                    for meta in plate_elem.findall("metadata"):
                        if meta.get("key") == "prediction":
                            try:
                                return int(meta.get("value", "0"))
                            except ValueError:
                                return None
    except Exception as e:
        logger.warning("Failed to extract print time from %s: %s", file_path, e)

    return None


# Per-plate 3MF metadata cache for queue listing (#2573). A queue poll enriches
# every row, and each row previously opened + parsed its 3MF THREE times (print
# time, filament usage, bed type). On a farm with a busy queue, several browsers
# polling every few seconds re-parsed the same unchanged files constantly. Cache
# the combined facts keyed by file revision — an unchanged file is parsed at most
# once; a replaced/edited file (different mtime/size) re-parses automatically.
# LRU-bounded so it can't grow without limit. Locked because FastAPI runs handlers
# across a thread pool.
#
# ⚠️ The entry carries the per-slot filament LIST as well as the summed weight, and
# that is not redundancy: the weight is `sum(f["used_g"] …)` of exactly that list,
# so the order page's "what does this order still need" reader (which wants the
# list) and the queue card (which wants the sum) are one parse, not two. It used to
# be two — and the list side had no cache at all, so a quantity-20 line opened the
# same ZIP twenty times per request.
_PLATE_META_CACHE: "OrderedDict[tuple, _PlateFacts]" = OrderedDict()
_PLATE_META_LOCK = Lock()
_PLATE_META_MAX = 512


class _PlateFacts(NamedTuple):
    """Everything one plate of one file revision can be asked, read in one pass."""

    print_time: int | None
    filament_grams: float
    bed_type: str | None
    filaments: tuple[dict, ...]


_NO_FACTS = _PlateFacts(None, 0.0, None, ())


def _plate_facts(file_path: Path, plate_id: int | None) -> _PlateFacts:
    """The cached facts for one plate of one file revision — the only parser here.

    ``_NO_FACTS`` when there is no regular file there, which is how a missing
    snapshot object answers nothing rather than raising — and ⚠️ **a regular file,
    not merely something that stats**: an archive created at print start carries
    ``file_path=""`` until its 3MF arrives, and an empty path resolves to the data
    DIRECTORY, which `stat()` happily describes. The three parsers below then each
    opened the data directory as a ZIP and logged "Is a directory" on every poll
    (#2573). The callers' own ``is_file()`` guards stay; this closes the case for
    the ones that do not have one.
    """
    try:
        st = file_path.stat()
    except OSError:
        return _NO_FACTS
    if not S_ISREG(st.st_mode):
        return _NO_FACTS
    key = (str(file_path), plate_id, st.st_mtime_ns, st.st_size)
    with _PLATE_META_LOCK:
        hit = _PLATE_META_CACHE.get(key)
        if hit is not None:
            _PLATE_META_CACHE.move_to_end(key)
            return hit

    filaments = tuple(extract_filament_usage_from_3mf(file_path, plate_id) or ())
    facts = _PlateFacts(
        print_time=extract_print_time_from_3mf(file_path, plate_id),
        filament_grams=sum(f["used_g"] for f in filaments),
        bed_type=extract_bed_type_from_3mf(file_path, plate_id),
        filaments=filaments,
    )

    with _PLATE_META_LOCK:
        _PLATE_META_CACHE[key] = facts
        _PLATE_META_CACHE.move_to_end(key)
        while len(_PLATE_META_CACHE) > _PLATE_META_MAX:
            _PLATE_META_CACHE.popitem(last=False)
    return facts


def plate_metadata_cached(file_path: Path, plate_id: int | None) -> tuple[int | None, float, str | None]:
    """Return (print_time_seconds, filament_grams, bed_type) for a plate, cached
    by file revision so queue polling parses each 3MF once instead of 3x (#2573)."""
    facts = _plate_facts(file_path, plate_id)
    return facts.print_time, facts.filament_grams, facts.bed_type


def plate_filaments_cached(file_path: Path, plate_id: int | None) -> list[dict] | None:
    """The per-slot filaments of one plate, out of the same entry as the weight.

    ``None`` — never ``[]`` — when the file said nothing, because every caller
    reads "no readable plate" off that (``filament_needs.QueuedNeed.filaments``
    is documented as ``None = the row has no readable plate``, and an empty list
    would be counted as "needs nothing").
    """
    return [dict(f) for f in _plate_facts(file_path, plate_id).filaments] or None


# The same discipline for the row's PICTURE (m173, spec §4 / A09). A queue row
# has to say whether it HAS one before anything asks for it — otherwise the UI is
# guessing, and a list of fifty rows must not become fifty archive reads. So the
# question "which entry is this plate's render" is answered from the container's
# central directory (a namelist read, no decompression) and cached under the same
# key shape as the metadata above: an unchanged file is asked once.
#
# ⚠️ Separate from ``_PLATE_META_CACHE`` on purpose rather than a fourth value in
# its tuple: that tuple is returned by a public helper with three callers outside
# this module, and widening it would reach all of them for a value none of them
# wants. Both caches carry the same key and the same LRU bound.
#
# ⚠️ **Nothing has to invalidate either one.** The key is the file's own revision
# (path + mtime + size), so a replaced file re-reads itself — and a snapshot's
# path is content-addressed and immutable (S3), which makes the entry provably
# still valid for exactly the files this reader is for.
_PLATE_PICTURE_CACHE: "OrderedDict[tuple, str | None]" = OrderedDict()
_PLATE_PICTURE_LOCK = Lock()
_PLATE_PICTURE_MAX = 512


def plate_picture_cached(file_path: Path, plate_id: int | None) -> str | None:
    """The ZIP entry of a plate's render inside ``file_path``, cached by revision.

    ``None`` for a file that is missing, is not a container, or simply does not
    render that plate — a missing picture is not an error (spec §4: the UI shows
    its honest empty state), so nothing here raises and nothing logs per poll.
    """
    try:
        st = file_path.stat()
    except OSError:
        return None
    key = (str(file_path), plate_id, st.st_mtime_ns, st.st_size)
    with _PLATE_PICTURE_LOCK:
        if key in _PLATE_PICTURE_CACHE:
            _PLATE_PICTURE_CACHE.move_to_end(key)
            return _PLATE_PICTURE_CACHE[key]

    entry: str | None = None
    try:
        with zipfile.ZipFile(file_path, "r") as zf:
            entry = plate_picture_entry(zf, plate_id)
    except (OSError, zipfile.BadZipFile):
        entry = None

    with _PLATE_PICTURE_LOCK:
        _PLATE_PICTURE_CACHE[key] = entry
        _PLATE_PICTURE_CACHE.move_to_end(key)
        while len(_PLATE_PICTURE_CACHE) > _PLATE_PICTURE_MAX:
            _PLATE_PICTURE_CACHE.popitem(last=False)
    return entry


def plate_picture_for_row(*, plate_id: int | None, descriptor: QueueSourceDescriptor | None) -> str | None:
    """The entry holding the picture of a job's OWN captured bytes, or ``None``.

    ``None`` for a legacy row — it has no snapshot, so its picture still comes
    from whichever original row it names — and ``None`` for a snapshot whose
    object is gone, broken, or carries no render of this plate. Never a fall back
    to another file (S7) and never to another plate.

    The plate precedence is the one every other snapshot reader uses:
    ``plate_id or descriptor.plate_fallback``.
    """
    if descriptor is None:
        return None
    return plate_picture_cached(descriptor.path, plate_id or descriptor.plate_fallback)


def plate_metadata_for_row(
    *, plate_id: int | None, descriptor: QueueSourceDescriptor | None
) -> tuple[int | None, float, str | None]:
    """``(print_time, filament_grams, bed_type)`` of a job's own captured bytes (m173).

    The snapshot is the source of truth for what a queued job IS (spec §4, A09):
    its original row may be gone, and while it exists it may have been re-sliced
    since — A03 says the job keeps the bytes it accepted, so the card has to
    describe those. One call, three values, because the three parsers share one
    cache entry.

    **Where the answer is cached:** the module-level LRU above, keyed by the file's
    own revision — the same one the original path has always used. For a
    content-addressed immutable object that key can never go stale, so a queue poll
    opens the ZIP once per (object, plate) and every later poll of every row is a
    dict lookup.

    ``(None, 0.0, None)`` for a job with no snapshot, and for one whose object is
    missing or unreadable — never a fall back to another file (S7).
    """
    if descriptor is None:
        return None, 0.0, None
    return plate_metadata_cached(descriptor.path, plate_id or descriptor.plate_fallback)


def _recorded_estimate(archive: PrintArchive | None, library_file: LibraryFile | None) -> int | None:
    """The estimate already stored on a row — column reads only, no disk access."""
    if archive is not None and archive.deleted_at is None:
        return archive.print_time_seconds
    if library_file is not None:
        seconds = (library_file.file_metadata or {}).get("print_time_seconds")
        return int(seconds) if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) else None
    return None


def print_time_for_row(
    *,
    archive: PrintArchive | None,
    library_file: LibraryFile | None,
    plate_id: int | None,
    descriptor: QueueSourceDescriptor | None = None,
) -> int | None:
    """A queue row's print time, the way the queue response derives it.

    The job's own captured bytes first when it has them (m173). Then archive (its
    own estimate, then the plate's if the 3MF is on disk), else the library file
    (its metadata, then the plate's). ``None`` = the row has no estimate — callers
    must not invent one. ``is_file()``, never ``exists()``: a blank ``file_path``
    resolves to the data directory.

    ⚠️ **A job with a snapshot never has its ORIGINAL FILE re-read for this.** When
    the object says nothing — no ``prediction`` on that plate, or the object is
    missing or ``broken`` — the fallback is the row's recorded *column*, which was
    read out of the bytes the job accepted and is therefore about the right file.
    The original's file on disk is not: it may have been re-sliced since (A03), and
    showing a number out of bytes this job will not print is the exact thing this
    feature exists to stop. ``filaments_for_row`` refuses in the same case, and the
    two readers must agree. A job with neither answers ``None``.
    """
    if descriptor is not None:
        facts = plate_metadata_for_row(plate_id=plate_id, descriptor=descriptor)
        if facts[0] is not None:
            return facts[0]
        return _recorded_estimate(archive, library_file)
    if archive is not None and archive.deleted_at is None:
        seconds = archive.print_time_seconds
        if plate_id:
            path = settings.base_dir / archive.file_path
            if path.is_file():
                plate_time, _grams, _bed = plate_metadata_cached(path, plate_id)
                if plate_time is not None:
                    seconds = plate_time
        return seconds
    if library_file is not None:
        meta = library_file.file_metadata or {}
        seconds = meta.get("print_time_seconds")
        if plate_id:
            raw = Path(library_file.file_path)
            path = raw if raw.is_absolute() else settings.base_dir / library_file.file_path
            if path.is_file():
                plate_time, _grams, _bed = plate_metadata_cached(path, plate_id)
                if plate_time is not None:
                    seconds = plate_time
        return int(seconds) if isinstance(seconds, (int, float)) else None
    return None


def filaments_for_row(
    *,
    archive: PrintArchive | None,
    library_file: LibraryFile | None,
    plate_id: int | None,
    descriptor: QueueSourceDescriptor | None = None,
) -> list[dict] | None:
    """The slicer's filaments (type, colour, ``used_g``) of a queue row's plate.

    A job with a captured source reads that (m173) — the bytes it will actually
    print, whatever became of the row it came from. Library rows read the metadata
    already on the row — plate ``plate_id``, or the whole file when the row names
    none. Archive rows read the 3MF on disk; an archive without its file answers
    ``None``, never a guess.

    ⚠️ Both file-reading branches go through the **revision-keyed cache**, and for
    this reader that is not an optimisation but a correctness-of-cost matter: its
    callers ask it once per row on polled pages (every PENDING ROW of every active
    order, every row of the Queue page), so a quantity-20 line queued from one file
    meant twenty opens of the same ZIP per request. The cache makes it one per
    (object, plate) — and for a captured object that entry is valid for ever, the
    key being content-addressed.
    """
    if descriptor is not None:
        return plate_filaments_cached(descriptor.path, plate_id or descriptor.plate_fallback)
    if archive is not None and archive.deleted_at is None:
        path = settings.base_dir / archive.file_path
        return plate_filaments_cached(path, plate_id) if archive.file_path else None
    if library_file is not None:
        filaments = plate_filaments(library_file.file_metadata, plate_id or 0)
        return filaments or None
    return None


def filament_badge(filaments: list[dict] | None) -> tuple[str | None, str | None] | None:
    """``(types, colours)`` of the filaments a plate uses: a queue card's filament line.

    Only filaments the plate uses -- a positive usage, or a support filament the slicer
    weighs at 0.00 g and marks used (``slicer_used``, upstream #3939, which lists it on the
    queue card; the archive's own summary stays on the weighed ones) -- each type and
    each colour once, in the order listed; types
    joined ``", "``, colours ``","``. Both readers' keys are taken — the 3MF on disk
    says ``used_g``, a library row's stored plate ``used_grams``.

    ``None`` when the plate names no filament in use, so the caller keeps the
    description it had rather than blanking it.
    """
    types: list[str] = []
    colors: list[str] = []
    for filament in filaments or ():
        grams = filament.get("used_g", filament.get("used_grams"))
        # A support filament the slicer weighs at 0.00 g and marks used is one the plate uses
        # (upstream #3939: the queue card lists it).
        if type(grams) not in (int, float) or not (grams > 0 or (grams == 0 and filament.get("slicer_used"))):
            continue
        kind = str(filament.get("type") or "").strip()
        color = str(filament.get("color") or "").strip()
        if kind and kind not in types:
            types.append(kind)
        if color and color not in colors:
            colors.append(color)
    if not types and not colors:
        return None
    return ", ".join(types) or None, ",".join(colors) or None


class TrayPlan(NamedTuple):
    """The trays a queue row's slots will take, as far as anything has decided them.

    ``trays``: slicer slot (1-based) → global tray id. ``overrides``: the intent's
    filament overrides, so a tray is judged against what routing asks the channel
    for. ``twins``: an empty pinned tray may be fed from its AMS Backup twin, as
    routing allows for a row with an intent (``filament_routing.backup_twins``).
    """

    trays: dict[int, int]
    overrides: tuple[dict, ...] = ()
    twins: bool = False


def _tray_ids(mapping: object) -> dict[int, int]:
    """``mapping[slot_id - 1]`` is the slot's global tray (``archive_colors`` reads it so)."""
    if not isinstance(mapping, list):
        return {}
    return {
        slot: tray
        for slot, tray in enumerate(mapping, 1)
        if isinstance(tray, int) and not isinstance(tray, bool) and tray >= 0
    }


def row_tray_plan(item) -> TrayPlan | None:
    """Which trays a queue row's slots take — only where something decided them.

    A row the dispatch has sent (started, no longer pending) prints from the mapping
    the dispatch recorded. A row still to run takes trays only by a pin
    (``filament_policy.queue_policy``: the person's, or a row older than the intent,
    whose mapping is its pin); an automatic row's ``ams_mapping`` is the dialog's
    suggestion, or the last run's, and the dispatcher plans again at the start, so it
    names no tray. ``None``: nothing to name.
    """
    from backend.app.services.filament_policy import decode, queue_policy

    policy = queue_policy(item)
    if item.status != "pending" and item.started_at is not None:
        trays = _tray_ids(decode(item.ams_mapping))
        return TrayPlan(trays, tuple(policy.filament_overrides)) if trays else None
    if policy.mode != "pinned" or policy.review_required:
        return None
    trays = {
        slot: pin["source_id"]
        for slot, pin in policy.physical_pins.items()
        if isinstance(pin.get("source_id"), int) and pin["source_id"] >= 0
    }
    if not trays:
        return None
    return TrayPlan(trays, tuple(policy.filament_overrides), twins=item.filament_routing is not None)


# One listing asks for many rows of few printers; each mapped row would otherwise rebuild
# its printer's whole feed snapshot. A second is shorter than any poll and longer than a listing.
_DISPLAY_FEED_SECONDS = 1.0
_DISPLAY_FEEDS: dict[int, tuple[float, PrinterFeedSnapshot]] = {}


def display_feed(printer_id: int) -> PrinterFeedSnapshot:
    """The printer's feed snapshot for showing a row's trays, read once per listing."""
    from backend.app.services.printer_manager import printer_manager

    now = time.monotonic()
    cached = _DISPLAY_FEEDS.get(printer_id)
    if cached is not None and now - cached[0] < _DISPLAY_FEED_SECONDS:
        return cached[1]
    feed = printer_manager.get_feed_snapshot(printer_id)
    _DISPLAY_FEEDS[printer_id] = (now, feed)
    return feed


def filament_pairs(
    filaments: list[dict] | None,
    *,
    plan: TrayPlan | None = None,
    snapshot: PrinterFeedSnapshot | None = None,
) -> list[dict] | None:
    """Each filament a plate uses as its material and colour together (upstream #3742).

    The badge above lists types and colours apart, each once, so «PLA · Bone White»
    cannot be read back off it. Same filter and order as the badge: positive usage,
    as listed; a pair is listed once. ``None`` when the plate names none in use.

    A slot ``plan`` sends to a tray (``row_tray_plan``) also names that tray —
    ``tray``, see ``mapped_tray`` — so the row says what it will print from, not only
    what the file was sliced with (owner, 2026-12-21). Two slots of one filament on
    two trays are two entries; a slot the plan leaves out has no ``tray`` key.
    """
    pairs: list[dict] = []
    for filament in filaments or ():
        grams = filament.get("used_g", filament.get("used_grams"))
        if type(grams) not in (int, float) or not grams > 0:
            continue
        pair = {
            "type": str(filament.get("type") or "").strip() or None,
            "color": str(filament.get("color") or "").strip() or None,
        }
        if not (pair["type"] or pair["color"]):
            continue
        tray = mapped_tray(filament, plan, snapshot) if plan is not None else None
        if tray is not None:
            pair["tray"] = tray
        if pair not in pairs:
            pairs.append(pair)
    return pairs or None


def _tray_label(tray_id: int, snapshot: PrinterFeedSnapshot | None) -> str:
    from backend.app.services.spool_assignment_notifications import _slot_label_from_global_tray
    from backend.app.utils.printer_models import is_dual_nozzle_model, normalize_model_name

    layout = snapshot.layout if snapshot is not None else None
    if (
        tray_id in (254, 255)
        and snapshot is not None
        and not snapshot.layout.direct_rack
        and not is_dual_nozzle_model(normalize_model_name(snapshot.model))
    ):
        return "Ext"  # one external input: no left or right to name
    return _slot_label_from_global_tray(tray_id, layout)


def _wanted_type(filament: dict, override: dict | None, held: str | None) -> str:
    """The material routing asks this channel for (``filament_routing.effective_slots``).

    A slot read without its preset id (a library row's stored metadata) cannot tell a
    support filament from its base; the tray's own type decides then, as
    ``support_slot_type`` lets a fingerprint do — a mismatch is only claimed when known.
    """
    if override and override.get("type"):
        return routing_filament_type(override["type"], override.get("tray_info_idx"))
    family = filament.get("tray_info_idx")
    if family:
        return routing_filament_type(filament.get("type"), family)
    return support_slot_type(filament.get("type"), None, fingerprint_type=held)


def mapped_tray(filament: dict, plan: TrayPlan, snapshot: PrinterFeedSnapshot | None) -> dict | None:
    """The tray ``plan`` sends ``filament``'s slot to, as a queue row shows it.

    The content is the feed snapshot's — what routing judges, the spool's material
    and colour — and ``mismatch`` is routing's own predicate against what it asks the
    channel for. A tray the snapshot does not list holds no filament the printer
    reports (``empty``) only when the printer is heard from and reports that kind of
    input; otherwise (disconnected, an incomplete report, a direct rack, which leaves
    out a tray of unknown colour) its content is simply unknown. For a tray the
    printer lists no filament in, ``backups`` names the AMS Backup trays of a material
    routing may take, when routing may feed this row from one (``plan.twins``) — as
    candidates only: routing also weighs a forced colour, the nozzle and the author's
    filaments, so the row never claims which one it takes.
    ``wanted``: on a mismatch, the material routing asks the channel for.
    """
    from backend.app.services.filament_routing import backup_twins

    slot_id = filament.get("slot_id")
    if not isinstance(slot_id, int) or isinstance(slot_id, bool):
        return None
    tray_id = plan.trays.get(slot_id)
    if tray_id is None:
        return None
    tray = {
        "label": _tray_label(tray_id, snapshot),
        "type": None,
        "color": None,
        "mismatch": False,
        "empty": False,
        "backups": [],
        "wanted": None,
    }
    if snapshot is None or not snapshot.connected:
        return tray
    override = next((o for o in plan.overrides if o.get("slot_id") == slot_id), None)
    sources = {s.id: s for s in snapshot.sources}
    source = sources.get(tray_id)
    if source is not None:
        tray["type"] = (source.reported_material or source.material or "").strip() or None
        tray["color"] = (source.color or "").strip() or None
        wanted = _wanted_type(filament, override, source.material)
        tray["mismatch"] = bool(wanted) and not filament_types_compatible(source.material, wanted)
        if tray["mismatch"]:
            tray["wanted"] = wanted  # an override's material, not the file's, when one asks
        return tray
    reports = snapshot.external_known if snapshot.layout.is_external(tray_id) else snapshot.ams_known
    tray["empty"] = reports and not snapshot.incomplete and not snapshot.layout.direct_rack
    if plan.twins and tray["empty"]:
        tray["backups"] = [
            _tray_label(twin.id, snapshot)
            for twin in (sources[t] for t in sorted(backup_twins(tray_id, snapshot)) if t in sources)
            if filament_types_compatible(twin.material, _wanted_type(filament, override, twin.material))
        ]
    return tray
