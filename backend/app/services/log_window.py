"""The support pack's log: the last hours of the app log, sanitized, across the daily rotation.

The live log is ``bamdude.log``; at midnight it rotates into
``bamdude-YYYY-MM-DD.log`` (``core/logging_state.app_log_filename_namer``), so
a 24-hour window reaches into yesterday's archive. Both files are opened once
and their sizes captured, then read twice without ever holding their content:

1. a forward scan over entry headers finds where the window starts in each
   file (the first entry whose header time is inside the window), newest file
   first, against a raw-byte budget that keeps the NEWEST entries. The scan
   starts where the budget reaches, never earlier, so a large archive is read
   only as far as its kept tail; one look back at the entry before says whether
   the budget cut the window. A spent budget only asks a file's last entry;
2. ``log_reader.write_sanitized_log_snapshot`` writes each file from that offset
   to its captured size, by whole logical entries, through the one sanitizer.

A traceback stays with the header line it follows: offsets are only ever taken
at a header, so a window boundary never splits an entry.

Header times are the formatter's local wall-clock time
(``%Y-%m-%d %H:%M:%S,%f``), and ``now`` is local naive time to match.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import BinaryIO

from backend.app.services.log_reader import (
    LOG_ENTRY_BUDGET,
    LOG_LINE_PATTERN,
    _file_checkpoint,
    reverse_log_entries,
    write_sanitized_log_snapshot,
)

LIVE_LOG = "bamdude.log"
_WHITESPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class LogWindow:
    start: datetime | None
    end: datetime | None
    truncated: bool
    reason: str | None
    raw_bytes: int


def _header_time(text: str) -> datetime | None:
    match = LOG_LINE_PATTERN.match(text.rstrip("\r\n"))
    if not match:
        return None
    try:
        return datetime.strptime(_WHITESPACE.sub(" ", match.group(1)), "%Y-%m-%d %H:%M:%S,%f")
    except ValueError:
        return None


def _first_entry_in_window(stream: BinaryIO, size: int, offset: int, cutoff: datetime) -> tuple[int, datetime] | None:
    """The offset and time of the first header at or after ``offset`` whose time is >= ``cutoff``.

    Reads physical lines in bounded pieces; only the start of a physical line
    is asked whether it is a header. ``offset`` inside a line moves to the next one.
    """
    stream.seek(max(offset - 1, 0))
    if offset > 0 and stream.read(1) != b"\n":
        # ``offset`` fell inside a line: finish it, the next one is where entries may start.
        while True:
            _file_checkpoint()
            piece = stream.readline(min(LOG_ENTRY_BUDGET, size - stream.tell()))
            if not piece:
                return None
            if piece.endswith(b"\n"):
                break
    position = stream.tell()
    while position < size:
        _file_checkpoint()
        start = position
        head = stream.readline(min(LOG_ENTRY_BUDGET + 1, size - position))
        if not head:
            return None
        position += len(head)
        tail_open = not head.endswith(b"\n")
        while tail_open and position < size:
            piece = stream.readline(min(LOG_ENTRY_BUDGET, size - position))
            if not piece:
                break
            position += len(piece)
            tail_open = not piece.endswith(b"\n")
        moment = _header_time(head[:LOG_ENTRY_BUDGET].decode("utf-8", errors="replace"))
        if moment is not None and moment >= cutoff:
            return start, moment
    return None


def _last_entry_time(stream: BinaryIO, size: int, lower: int) -> datetime | None:
    for entry in reverse_log_entries(stream, size, lower):
        if entry is not None:
            moment = _header_time(entry.split("\n", 1)[0])
            if moment is not None:
                return moment
    return None


def write_log_window(
    log_dir: Path,
    target: BinaryIO,
    sensitive_strings: Mapping[str, str],
    *,
    now: datetime,
    hours: int = 24,
    max_raw_bytes: int = 200 * 1024 * 1024,
) -> LogWindow:
    """Write the sanitized entries of the last ``hours`` to ``target``, oldest first."""
    cutoff = now - timedelta(hours=hours)
    # Newest first: the live log, then yesterday's archive. A missing file is no error.
    names = [LIVE_LOG, f"bamdude-{now - timedelta(days=1):%Y-%m-%d}.log"]
    streams: list[tuple[BinaryIO, int]] = []
    try:
        for name in names:
            try:
                path = log_dir / name  # SEC-PATH-OK: names built here (the live log, a dated archive)
                stream = open(path, "rb")  # noqa: SIM115 — closed in the finally below
            except FileNotFoundError:
                continue
            streams.append((stream, os.fstat(stream.fileno()).st_size))

        budget = max_raw_bytes
        truncated = False
        # (stream, start offset, size, start time), newest file first.
        plan: list[tuple[BinaryIO, int, int, datetime]] = []
        for stream, size in streams:
            if budget <= 0:
                # Nothing more fits: this file only says whether the cap cut the window.
                last = _last_entry_time(stream, size, 0)
                truncated = last is not None and last >= cutoff
                break
            lower = max(size - budget, 0)
            first = _first_entry_in_window(stream, size, lower, cutoff)
            if first is None:
                # Nothing in the window from ``lower`` on; an entry in it before ``lower`` did not fit.
                last = _last_entry_time(stream, size, 0) if lower else None
                if last is not None and last >= cutoff:
                    truncated = True
                    break
                continue
            start, moment = first
            if start > 0:
                # The entry just before ``start`` (a header boundary) is whole: in the window, it did not fit.
                before = _last_entry_time(stream, start, 0)
                truncated = before is not None and before >= cutoff
            plan.append((stream, start, size, moment))
            budget -= size - start
            if truncated:
                break

        replacements = dict(sensitive_strings)
        raw_bytes = 0
        for stream, start, size, _ in reversed(plan):
            stream.seek(start)
            write_sanitized_log_snapshot(stream, target, size - start, replacements)
            raw_bytes += size - start

        end = None
        if plan:
            newest_stream, newest_start, newest_size, _ = plan[0]
            end = _last_entry_time(newest_stream, newest_size, newest_start)
        return LogWindow(
            start=plan[-1][3] if plan else None,
            end=end,
            truncated=truncated,
            reason="raw_cap" if truncated else None,
            raw_bytes=raw_bytes,
        )
    finally:
        for stream, _ in streams:
            stream.close()
