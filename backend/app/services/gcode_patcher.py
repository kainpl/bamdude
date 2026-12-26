"""3MF gcode post-processor — patches gcode inside a 3MF archive.

Current transforms:
    * **mesh_mode_fast_check_off** — comments out the ``M970`` commands
      (``M970``, ``M970.2``, ``M970.3``) in the start gcode of every plate.
      They measure the frame's resonance before each print: the "Quick
      Vibration Check" of our interface, the block Bambu's start gcode
      calls ``mech mode fast check`` or ``mech mode sweep``. (The key says
      "mesh" by an old slip; the check has nothing to do with the bed mesh.)
      Commenting them out is the only way to skip the check — there is no
      runtime MQTT parameter for it.
    * **gcode_injection** (#422) — splices operator-defined start/end
      snippets into one specific plate's gcode at the anchors named in
      ``gcode_injector.py``, with ``{placeholder}`` substitution from the
      3MF gcode header.

The gcode never stands in memory whole (#165): a 60 MB 3MF holds hundreds of
megabytes of it, and a small server has no room for that several times over.
A plate is read in blocks of whole lines, first to learn what changes in it
and where, then again while the copy is written. Both transforms go into that
one copy; md5 sidecars are recomputed only for plates that were actually
modified, and every other member is copied as it is.

The patcher operates on a **copy** of the source file. The original in
the library / archive dir is never modified so ``file_hash`` /
``content_hash`` stays valid and dedup continues to work. The dispatch
pipeline passes the patched copy to FTP upload and records
``source_content_hash`` (original) + ``applied_patches`` on the archive
row so the chain-of-custody mechanism in ``services/archive.py`` keeps
everything linked.
"""

from __future__ import annotations

import copy
import hashlib
import io
import logging
import re
import shutil
import tempfile
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

from backend.app.services.gcode_injector import (
    EXECUTABLE_BLOCK_END_MARKER,
    START_GCODE_END_MARKER,
    parse_gcode_header,
    substitute_placeholders,
)

logger = logging.getLogger(__name__)

# How much of a member is held at a time.
_BLOCK_BYTES = 1024 * 1024

_PLATE_ENTRY_RE = re.compile(r"Metadata/[Pp]late_\d+\.gcode$")

# The place for the semicolon in front of an uncommented M970, M970.2 or M970.3:
# after the line's indent. All of them measure; X1, P1 and A1 mini have no
# M970.2, the other models do. The slicer's own copy of the start G-code (one
# ``; machine_start_gcode = …`` line at the head of the file, metadata for
# slicing again) begins with a semicolon, so it is never one of them.
_M970_RE = re.compile(rb"^([^\S\r\n]*)(?=M970(?:\.\d+)?(?:\s|$))", re.MULTILINE)


@dataclass(frozen=True)
class GcodeInjectionSpec:
    """Per-dispatch G-code injection request (#422).

    ``plate_id`` is 1-indexed; ``start_gcode`` / ``end_gcode`` are the
    operator-defined snippets resolved from ``gcode_snippets`` for the
    target printer model. Either side can be empty/None.
    """

    plate_id: int
    start_gcode: str | None
    end_gcode: str | None


@dataclass
class _PlateChange:
    """What the copy changes in one plate's G-code."""

    comment_m970: bool = False
    # (offset in the source's G-code, the text that goes in there), ascending.
    # An offset is always the start of a line or the end of the file.
    insertions: list[tuple[int, bytes]] = field(default_factory=list)


@dataclass
class _PlateScan:
    """What one reading of a plate's G-code found; the offsets are starts of lines."""

    m970_lines: int = 0
    start_marker_at: int | None = None
    end_marker_at: int | None = None
    size: int = 0
    ends_with_newline: bool = False


def _line_blocks(member: IO[bytes]) -> Iterator[bytes]:
    """The member in blocks of whole lines; only the last one may lack its newline."""
    rest: list[bytes] = []
    while chunk := member.read(_BLOCK_BYTES):
        cut = chunk.rfind(b"\n") + 1
        if not cut:
            rest.append(chunk)
            continue
        yield b"".join([*rest, chunk[:cut]])
        rest = [chunk[cut:]]
    if last := b"".join(rest):
        yield last


def _scan_plate(member: IO[bytes]) -> _PlateScan:
    scan = _PlateScan()

    def line_of(marker: str, block: bytes) -> int | None:
        found = block.find(marker.encode())
        return None if found == -1 else scan.size + block.rfind(b"\n", 0, found) + 1

    for block in _line_blocks(member):
        if b"M970" in block:
            scan.m970_lines += len(_M970_RE.findall(block))
        if scan.start_marker_at is None:
            scan.start_marker_at = line_of(START_GCODE_END_MARKER, block)
        if scan.end_marker_at is None:
            scan.end_marker_at = line_of(EXECUTABLE_BLOCK_END_MARKER, block)
        scan.size += len(block)
        scan.ends_with_newline = block.endswith(b"\n")
    return scan


def _changed_gcode(member: IO[bytes], change: _PlateChange) -> Iterator[bytes]:
    """The plate's G-code as the copy holds it, block by block."""

    def commented(lines: bytes) -> bytes:
        return _M970_RE.sub(rb"\1;", lines) if change.comment_m970 and b"M970" in lines else lines

    waiting = list(change.insertions)
    position = 0
    for block in _line_blocks(member):
        taken = 0
        while waiting and waiting[0][0] < position + len(block):
            offset, text = waiting.pop(0)
            yield commented(block[taken : offset - position])
            yield text
            taken = offset - position
        yield commented(block[taken:])
        position += len(block)
    for _, text in waiting:
        yield text


def _injected_text(
    source: zipfile.ZipFile, plate: str, scan: _PlateScan, start_gcode: str, end_gcode: str
) -> list[tuple[int, bytes]]:
    """Where the snippets go in this plate, and what goes there."""
    with io.TextIOWrapper(source.open(plate), encoding="utf-8", errors="replace") as lines:
        header = parse_gcode_header(lines)

    def text_of(snippet: str) -> bytes:
        return substitute_placeholders(snippet, header).rstrip("\n").encode("utf-8") + b"\n"

    insertions: list[tuple[int, bytes]] = []
    if start_gcode:
        offset = scan.start_marker_at
        if offset is None:
            logger.warning(
                "G-code injection: '%s' not found, prepending start snippet to whole file", START_GCODE_END_MARKER
            )
            offset = 0
        insertions.append((offset, text_of(start_gcode)))
    if end_gcode:
        offset, text = scan.end_marker_at, text_of(end_gcode)
        if offset is None:
            logger.warning(
                "G-code injection: '%s' not found, appending end snippet to file end", EXECUTABLE_BLOCK_END_MARKER
            )
            offset = scan.size
            if not scan.ends_with_newline:
                text = b"\n" + text
        insertions.append((offset, text))
    # Stable: on one line the start snippet stays before the end one.
    return sorted(insertions, key=lambda insertion: insertion[0])


def _plan_changes(
    source: zipfile.ZipFile, mesh_mode_fast_check_off: bool, gcode_injection: GcodeInjectionSpec | None
) -> tuple[dict[str, _PlateChange], list]:
    """Which plates change and how, with the ``applied_patches`` that say so."""
    plates = [name for name in source.namelist() if _PLATE_ENTRY_RE.match(name)]
    if not plates:
        return {}, []

    target: str | None = None
    start_gcode = end_gcode = ""
    if gcode_injection is not None:
        start_gcode = (gcode_injection.start_gcode or "").strip()
        end_gcode = (gcode_injection.end_gcode or "").strip()
        if start_gcode or end_gcode:
            target = f"Metadata/plate_{gcode_injection.plate_id}.gcode"
            if target not in plates:
                # Fall back to first plate so a stale plate_id from the queue
                # item still produces a useful injection rather than silently
                # no-op'ing.
                target = plates[0]

    scans: dict[str, _PlateScan] = {}
    for plate in plates:
        if mesh_mode_fast_check_off or plate == target:
            with source.open(plate) as member:
                scans[plate] = _scan_plate(member)

    changes: dict[str, _PlateChange] = {}
    applied: list = []

    if mesh_mode_fast_check_off:
        for plate, scan in scans.items():
            if scan.m970_lines:
                changes[plate] = _PlateChange(comment_m970=True)
        if changes:
            applied.append("mesh_mode_fast_check_off")
            logger.info(
                "[PATCHER] mesh_mode_fast_check_off: commented %d M970 line(s) across %d plate(s)",
                sum(scan.m970_lines for scan in scans.values()),
                len(plates),
            )

    if gcode_injection is not None and target is not None:
        try:
            insertions = _injected_text(source, target, scans[target], start_gcode, end_gcode)
        except Exception as exc:
            # Don't take the print down on snippet typos / malformed 3MF.
            logger.warning("[PATCHER] gcode_injection failed for %s: %s", target, exc)
        else:
            changes.setdefault(target, _PlateChange()).insertions = insertions
            applied.append({"name": "gcode_injection", "plate_id": gcode_injection.plate_id})
            logger.info(
                "[PATCHER] gcode_injection applied to %s (start=%d, end=%d)", target, len(start_gcode), len(end_gcode)
            )

    return changes, applied


def _store_gcode(member: IO[bytes], change: _PlateChange, write: Callable[[bytes], object] | None) -> bytes:
    """Write the plate's changed G-code (``None``: only hash it) and answer its ``.gcode.md5`` sidecar.

    Uppercase hex, no newline: the form Bambu's own sidecars have on disk. P1S
    rejects a file whose sidecar is stale with HMS 0500-4003."""
    digest = hashlib.md5(usedforsecurity=False)  # Not a security hash (ruff S324).
    for block in _changed_gcode(member, change):
        digest.update(block)
        if write is not None:
            write(block)
    return digest.hexdigest().upper().encode("ascii")


def _write_copy(source: zipfile.ZipFile, copy_path: Path, changes: dict[str, _PlateChange]) -> None:
    """Write every member of the source, in its order, with the planned changes."""
    plate_of = {f"{plate}.md5": plate for plate in changes}
    sidecars: dict[str, bytes] = {}

    with zipfile.ZipFile(copy_path, "w") as target:
        for name in source.namelist():
            # The member keeps its own ZipInfo (compress_type + date_time): a
            # re-DEFLATE'd STORE'd preview PNG is one the P1S preview parser
            # can't read (#1516). A copy of it, because writing sets the sizes,
            # the CRC and the offset, which the source is still read by.
            info = copy.copy(source.getinfo(name))
            plate = plate_of.get(name)
            if plate is not None and plate not in sidecars:  # stored before its plate
                with source.open(plate) as member:
                    sidecars[plate] = _store_gcode(member, changes[plate], None)
            with source.open(name) as member, target.open(info, "w") as written:
                if plate is not None:
                    written.write(sidecars[plate])
                elif name in changes:
                    sidecars[name] = _store_gcode(member, changes[name], written.write)
                else:
                    shutil.copyfileobj(member, written, _BLOCK_BYTES)


def apply_3mf_transforms(
    source_3mf: Path,
    *,
    mesh_mode_fast_check_off: bool = False,
    gcode_injection: GcodeInjectionSpec | None = None,
) -> tuple[Path, list]:
    """Write one copy of the 3MF with every requested transform in it.

    Folds the M970-commenting pass and the gcode-injection pass into a
    single copy: a job that needs both is repacked once, not twice. Holds a
    block of the G-code at a time, whatever the file's size.

    Returns ``(out_path, applied_patches)``.

    * ``out_path`` is ``source_3mf`` (passthrough) when no transform
      would change any byte (e.g. the operator switched the vibration
      check off but the file already has every M970 commented — common with
      Swaplist exports). The caller can hand the source straight to FTP
      and skip the temp-file cleanup.
    * Otherwise it's a freshly-allocated temp file under
      ``tempfile.mkdtemp(prefix='bamdude_patch_')``; the caller is
      responsible for removing the parent dir after upload.
    * ``applied_patches`` is the list to feed into ``archive_print``'s
      ``applied_patches`` JSON column for chain-of-custody. Format mixes
      strings (legacy ``"mesh_mode_fast_check_off"``) and dicts (richer
      transforms like ``{"name": "gcode_injection", "plate_id": N}``).

    Failures fall back to the original source — never raise. A snippet
    typo or malformed 3MF can't take a print job down.
    """
    if not source_3mf.exists():
        logger.warning("[PATCHER] Source file not found: %s", source_3mf)
        return source_3mf, []

    if not mesh_mode_fast_check_off and gcode_injection is None:
        return source_3mf, []  # No-op — caller asked for no transforms.

    temp_dir: str | None = None
    try:
        with zipfile.ZipFile(source_3mf, "r") as source:
            changes, applied = _plan_changes(source, mesh_mode_fast_check_off, gcode_injection)
            if not changes:
                return source_3mf, []
            temp_dir = tempfile.mkdtemp(prefix="bamdude_patch_")
            temp_path = Path(temp_dir) / source_3mf.name
            _write_copy(source, temp_path, changes)
    except Exception:
        logger.warning("[PATCHER] Cannot transform 3MF %s, sending it as it is", source_3mf, exc_info=True)
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)
        return source_3mf, []

    return temp_path, applied
