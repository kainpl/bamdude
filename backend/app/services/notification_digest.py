"""The text of a daily digest, in as many messages as the service takes it.

Telegram and Discord refuse a longer message outright. Such a digest never arrived: its events stayed for the next
one, which was longer still, until they were too old. So it is cut between events and nothing is left out (the owner,
2026-12-30; one shortened message was rejected).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any

# How much one message may hold, title and all, by the services' own documentation; ntfy delivers a longer one as a
# file, and the others name no limit or do not say what becomes of a longer message.
MESSAGE_LIMIT = {"telegram": 4096, "discord": 4096}

_NUMBER_ROOM = 12  # " (123/456)" after the title
_LINE_LIMIT = 500  # characters of one event: a title is a line, never a page


def _size(text: str) -> int:
    """As Telegram counts: UTF-16 code units, so an emoji is two."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _local(moment: datetime) -> datetime:
    """A stored time (naive UTC) on the farm's clock, by which the digest is sent."""
    return moment.replace(tzinfo=timezone.utc).astimezone()


def _groups(entries: Iterable[Any], now: datetime) -> list[tuple[str, list[str]]]:
    """``(heading, lines)`` of every kind of event, in the order the kinds first came."""
    by_type: dict[str, list[Any]] = {}
    for entry in entries:
        by_type.setdefault(entry.event_type, []).append(entry)
    groups = []
    for event_type, rows in by_type.items():
        lines = []
        for entry in rows:
            at = _local(entry.created_at)
            # An event a failed digest carried over says which day it is from.
            time = at.strftime("%H:%M" if at.date() == _local(now).date() else "%d.%m %H:%M")
            printer = f"[{entry.printer_name}] " if entry.printer_name else ""
            lines.append(f"  {time} {printer}{entry.title}")
        groups.append((f"== {event_type.replace('_', ' ').title()} ({len(rows)}) ==", lines))
    return groups


def digest_messages(entries: list, now: datetime, *, limit: int | None = None) -> list[tuple[str, str]]:
    """``(title, body)`` of every message of a digest of these queued events; one, unless ``limit`` asks for more.

    A message begins with the heading of the events it goes on with, and an event is never cut in two.
    """
    title = f"Daily Digest - {len(entries)} Events"
    room = None if limit is None else limit - _size(title) - _NUMBER_ROOM
    parts: list[list[str]] = [[]]
    used = 0
    for heading, lines in _groups(entries, now):
        for number, line in enumerate(lines):
            if room is not None and len(line) > _LINE_LIMIT:
                line = line[: _LINE_LIMIT - 1] + "…"
            more = [line] if number else [*([""] if parts[-1] else []), heading, line]
            size = sum(_size(row) + 1 for row in more)
            if room is not None and parts[-1] and used + size > room:
                parts.append([])
                used = 0
                more = [heading, line]
                size = sum(_size(row) + 1 for row in more)
            parts[-1] += more
            used += size
    if len(parts) == 1:
        return [(title, "\n".join(parts[0]))]
    return [(f"{title} ({number}/{len(parts)})", "\n".join(part)) for number, part in enumerate(parts, start=1)]
