"""What a person wrote into a slot through BamDude, until the printer shows it.

A slot door (``configure`` from the dialog, ``filament`` from a slicer's Device
tab) is a person describing the reel in that slot. On a slot with an assigned
spool that is not evidence that the spool left
(``inv-a-spool-sits-in-one-slot-and-leaves-it-on-proof``): the reel is the same,
only its description changed — a different preset, the colour the person reads
on the label, or a slot taken out of AMS backup compatibility by hand.

The auto-unlink pass in ``main.on_ams_change`` compares the live tray with the
assignment's fingerprint, then with what WE advertised
(``ams_advertised_overlay``), then with the spool itself. A person's write
matches none of them when it differs from the spool (#0000FF picked for a
#0066FF reel), and the assignment was deleted as a swap. This record is the
fourth answer: a live tray that shows what a person wrote here keeps the
assignment and takes the new fingerprint.

Why a record and not a fingerprint written by the door: the fingerprint is the
slot BEFORE our write on purpose (``inv-slot-matches-what-we-wrote``). Had the
firmware refused the setting, the tray would stay as it was and differ from a
fingerprint written in advance. The record speaks only once the printer shows
the write, and is dropped then.

In memory: the printer answers within seconds. A restart in that window loses
the record and the next push compares against the old fingerprint, as before.
An unanswered record lapses after ``TTL_SECONDS``.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from backend.app.services.ams_advertised_overlay import slot_key
from backend.app.utils.color_utils import colors_similar

TTL_SECONDS = 600.0


@dataclass(frozen=True)
class PersonWrite:
    tray_info_idx: str
    tray_type: str
    tray_color: str
    written_at: float


_store: dict[tuple[int, int, int], PersonWrite] = {}


def _key(printer_id: int, ams_id: int, tray_id: int) -> tuple[int, int, int]:
    return (printer_id, *slot_key(ams_id, tray_id))


def remember(
    printer_id: int,
    ams_id: int,
    tray_id: int,
    *,
    tray_info_idx: str,
    tray_type: str,
    tray_color: str,
    now: float | None = None,
) -> None:
    """Record a write that left for the printer; the newest write of a slot wins."""
    _store[_key(printer_id, ams_id, tray_id)] = PersonWrite(
        tray_info_idx=(tray_info_idx or "").strip().upper(),
        tray_type=(tray_type or "").strip().upper(),
        tray_color=(tray_color or "").strip().upper(),
        written_at=time.monotonic() if now is None else now,
    )


def forget(printer_id: int, ams_id: int, tray_id: int) -> None:
    _store.pop(_key(printer_id, ams_id, tray_id), None)


def forget_printer(printer_id: int) -> None:
    for key in [k for k in _store if k[0] == printer_id]:
        del _store[key]


def matches_live(printer_id: int, ams_id: int, tray_id: int, live_tray: dict | None, now: float | None = None) -> bool:
    """True when the live tray shows the slot's last person write (preset, type and colour)."""
    key = _key(printer_id, ams_id, tray_id)
    entry = _store.get(key)
    if entry is None or not live_tray:
        return False
    if (time.monotonic() if now is None else now) - entry.written_at > TTL_SECONDS:
        del _store[key]
        return False
    idx = str(live_tray.get("tray_info_idx") or "").strip().upper()
    if entry.tray_info_idx and idx != entry.tray_info_idx:
        return False
    if str(live_tray.get("tray_type") or "").strip().upper() != entry.tray_type:
        return False
    color = str(live_tray.get("tray_color") or "").strip()
    return not color or not entry.tray_color or colors_similar(color, entry.tray_color)
