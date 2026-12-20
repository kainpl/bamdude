"""Our files on the printers: reuse instead of a new upload, park instead of delete (spec reprint-from-printer-storage).

The ONE writer of ``printer_file_records`` and the one reader of the hold and the proof.

- **Reuse.** A dispatch whose bytes already lie on this printer, proven ours, takes them back into
  the card root with a RENAME (or prints them in place on internal storage) and sends the ordinary
  start command, with no upload. Any doubt about the content is an ordinary upload.
- **The proof.** Taken once, from the listing right after our own upload, and only when the listed
  size is the size of the file we sent: every later step must find the same size and minute again.
  A RENAME keeps the minute; a baseline is never retaken from a listing, so bytes somebody else put
  under our name (Bambu Studio's «Send») never become ours.
- **The rule.** Our file is in the card root only while our print runs: every way a run ends
  without a print parks or deletes it, and a crash is closed on the next connect. A run's end is
  proven only by our live end, a newer observed start of another file, or a person's Info close --
  never by the reconcile's close, which is also what a printer offering to resume looks like.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

#: In the root, the start provably not sent (dispatch phase ``prepared``).
STAGED = "staged"
#: The start may have gone out: written in the transaction of the dispatch phase ``sending``.
STARTED = "started"
#: Our live end of that run: ``on_print_complete`` reached the cleanup for its archive.
ENDED = "ended"
#: Outside the root (``/cache``), or left in place on internal storage after its print.
PARKED = "parked"

#: Listing qualities whose minute is a proof. ``date_only`` and ``unknown`` never are.
PROOF_QUALITIES = frozenset({"year_inferred", "exact"})

CACHE_PREFIX = "/cache/"


def _is_cache_path(path: str | None) -> bool:
    return bool(path) and path.startswith(CACHE_PREFIX)


def root_path(name: str) -> str:
    return "/" + name.lstrip("/").rsplit("/", 1)[-1]


def cache_path(name: str) -> str:
    return CACHE_PREFIX + name.lstrip("/").rsplit("/", 1)[-1]


def proof_holds(record, entry: dict | None) -> bool:
    """Whether the listing ``entry`` still shows the bytes our upload left (spec §2)."""
    if entry is None or record.proof_void or record.proof_size is None or record.proof_mtime is None:
        return False
    if record.proof_mtime_quality not in PROOF_QUALITIES:
        return False
    return (
        entry.get("size") == record.proof_size
        and entry.get("mtime_quality") == record.proof_mtime_quality
        and entry.get("mtime") == record.proof_mtime
    )


@dataclass(frozen=True)
class RepairDecision:
    """What a record left with ``moving_to`` becomes, by where the listing found the file."""

    #: The record's path after the repair; ``None`` = the record goes.
    path: str | None
    state: str | None
    void: bool
    delete_cache_copy: bool


def repair_decision(record, *, in_root: bool, in_cache: bool) -> RepairDecision:
    """The spec's repair table (§2): outside the root a record is always ``parked``.

    A move toward the root is a *return*; toward ``/cache`` a *park*. A file found in the root after
    a return waits for a start that will never come (``staged``); after a park it did not move and
    keeps its state. Found in both places, the proof is void and the ``/cache`` copy goes.
    """
    paths = (record.path, record.moving_to)
    root = next((p for p in paths if p and not _is_cache_path(p)), None) or root_path(record.path)
    cache = next((p for p in paths if _is_cache_path(p)), None) or cache_path(record.path)
    is_return = record.moving_to is not None and not _is_cache_path(record.moving_to)
    root_state = STAGED if is_return else record.state
    if in_root and in_cache:
        return RepairDecision(root, root_state, True, True)
    if in_root:
        return RepairDecision(root, root_state, False, False)
    if in_cache:
        return RepairDecision(cache, PARKED, False, False)
    return RepairDecision(None, None, False, False)


def start_names(gcode_file: str | None, subtask_name: str | None) -> set[str]:
    """The stems a start's names stand for, the guard's way; the H2 / X archive member names nothing."""
    from backend.app.services.printer_file_guard import _is_archive_member, _stems

    if _is_archive_member(gcode_file):
        gcode_file = None
    return _stems(gcode_file, subtask_name)


def start_supersedes(
    record, *, started_archive_id: int | None, gcode_file: str | None, subtask_name: str | None
) -> bool:
    """Whether an observed start proves the end of ``record``'s run (spec §7 (b)).

    Only a ``started`` record, only a start of another execution, and only of another file: a start
    of the same file is the printer resuming that run, and a start it cannot name proves nothing.
    """
    from backend.app.services.printer_file_guard import _stems

    if record.state != STARTED:
        return False
    if started_archive_id is not None and started_archive_id == record.archive_id:
        return False
    started = start_names(gcode_file, subtask_name)
    if not started:
        return False
    return not (started & _stems(record.path))


def end_is_proven(record) -> bool:
    """Our live end, a newer start of another file, or a person's Info close (spec §7)."""
    return record.state == ENDED or bool(record.superseded) or bool(record.person_closed)


# ---------------------------------------------------------------------------
# The reservation (spec §5.2): a dispatch's name, from before its search until its ``finally``.
# The file guard reads it as the next print's file (one file and the bulk card clear alike), the
# post-print cleanup leaves it alone, and no start is ever adopted from it -- unlike
# ``main.register_expected_print``, which would act for the whole upload, with its TTL, and be
# taken by any start of the same name. Keyed by printer id, so a deleted printer's entries go
# with it (``printer_deletion._ID_KEYED``).
# ---------------------------------------------------------------------------

#: printer id -> file stem -> the execution archive that reserved it.
_reservations: dict[int, dict[str, int]] = {}
#: printer id -> the lock of every write that moves a file or writes its obligation (spec §2).
_locks: dict[int, asyncio.Lock] = {}
#: printer id -> the live background sweep of that printer (spec §8).
_idle_tasks: dict[int, asyncio.Task] = {}


def _name_stems(path: str) -> set[str]:
    from backend.app.services.printer_file_guard import _stems

    return _stems(path)


def reserve(printer_id: int, name: str, archive_id: int) -> None:
    """Reserve ``name`` (root and ``/cache`` alike) for the dispatch of ``archive_id``."""
    entries = _reservations.setdefault(printer_id, {})
    for stem in _name_stems(name):
        entries[stem] = archive_id


def release(printer_id: int, name: str, archive_id: int) -> None:
    """Take back this dispatch's own entries; another dispatch's stay."""
    entries = _reservations.get(printer_id)
    if not entries:
        return
    for stem in _name_stems(name):
        if entries.get(stem) == archive_id:
            del entries[stem]
    if not entries:
        _reservations.pop(printer_id, None)


def reserved_archive(printer_id: int, path: str) -> int | None:
    """The archive whose dispatch reserved this file's name, if any."""
    entries = _reservations.get(printer_id)
    if not entries:
        return None
    for stem in _name_stems(path):
        if stem in entries:
            return entries[stem]
    return None


def has_reservation(printer_id: int) -> bool:
    return bool(_reservations.get(printer_id))
