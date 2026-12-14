"""«Loaded filament first»: a printer queue's job whose filament is not on the printer waits, the jobs behind it run.

Upstream #3587, adapted to the per-printer queue (G02 N12, owner 2026-12-14). Off by default
(``queue_loaded_filament_first``); off, the queue is as strict as ever — its head waits for filament and
nothing behind it starts.

On, the head of a printer's queue that cannot run for want of filament is passed over: its row says what
it waits for, and the row behind it is judged in the same pass. Three findings count, all of them a spool a
person can load or swap:

- the printer is switched off and the trays it last reported cannot run the job — it is not switched on for
  it (``offline_feed.offline_shortfall``; a filament its author may not use is not a wait);
- the routing found no tray for a channel (``WAIT_REASONS``);
- a planned tray's spool holds less than the job needs, by the inventory (``filament_deficit.shortfalls_for``)
  — unless a person said «Print anyway» on the row (``skip_filament_check``).

The wait runs from the later of when the job was queued and when it was scheduled (``wait_suffix``). Once it
is older than ``queue_max_wait_hours`` (48 by default, none = no limit) the job has priority and the queue holds
for it again, as with the setting off. AutoQueue is not changed (owner).

A passed-over row is not its queue's first runnable one: the claim and every verdict leave it out as they
leave out a job cooling after a busy spool (``PrintScheduler._prove_next_row``), so the row behind it can be
claimed. Which rows are passed over is the scheduler's memory of its last judgement, never stored: a restart
judges the head again before anything behind it.

The texts are stored on the row, so they are in the system language (``queue_wait`` namespace).
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from backend.app.i18n import t

LOADED_FIRST_KEY = "queue_loaded_filament_first"
MAX_WAIT_KEY = "queue_max_wait_hours"
MAX_WAIT_DEFAULT = 48
MAX_WAIT_MIN = 1
MAX_WAIT_MAX = 8760

#: The routing refusals a loaded or swapped spool answers. Not a filament the author may not use, a review,
#: a nozzle, a firmware or a state the printer has yet to report: those are not a spool to fetch.
WAIT_REASONS = frozenset(
    {
        "material_mismatch",
        "color_mismatch",
        "variant_mismatch",
        "pinned_source_empty",
        "distinct_sources_required",
        "feed_topology_mismatch",
    }
)

#: The two wait codes a row carries: no tray for its filament, or a tray whose spool is too short. Only the
#: second offers «Print anyway».
WAIT = "filament_wait"
SHORT = "filament_short"
CODES = frozenset({WAIT, SHORT})

NAMESPACE = "queue_wait"


def parse_max_wait(value: str | None) -> int | None:
    """The stored maximum wait: hours, ``None`` for no limit; anything unreadable is the default."""
    if value is None:
        return MAX_WAIT_DEFAULT
    text = str(value).strip()
    if text in {"", "None", "null"}:
        return None
    try:
        hours = int(text)
    except ValueError:
        return MAX_WAIT_DEFAULT
    return min(MAX_WAIT_MAX, max(MAX_WAIT_MIN, hours))


def _aware(moment: datetime) -> datetime:
    return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment


def wait_suffix(item, now: datetime, max_wait_hours: int | None, lang: str) -> tuple[str, bool]:
    """``(suffix, has_priority)`` of a job waiting for filament.

    The wait runs from the later of when the job was queued and when it was scheduled to start: a job
    scheduled for next week has not been waiting since today. Naive datetimes are UTC. No limit: no suffix
    and never priority.
    """
    if max_wait_hours is None:
        return "", False
    now = _aware(now)
    ready_since = _aware(item.created_at) if item.created_at else now
    if item.scheduled_time:
        ready_since = max(ready_since, _aware(item.scheduled_time))
    deadline = ready_since + timedelta(hours=max_wait_hours)
    if now >= deadline:
        return t(lang, NAMESPACE, "has_priority"), True
    hours_left = max(1, math.ceil((deadline - now).total_seconds() / 3600))
    return t(lang, NAMESPACE, "priority_in", hours=hours_left), False


def wait_text(what: str, suffix: str, lang: str) -> str:
    """The row's sentence: what it waits for, and when it gets priority."""
    return t(lang, NAMESPACE, "filament_wait", what=what) + suffix


def _grams(value: float) -> str:
    return f"{value:.0f}"


def describe_shortfalls(shortfalls, loaded: list[dict], lang: str) -> str:
    """The short spools as a row and a notification name them: «PLA in A2 (12 g left, needs 40 g)»."""
    material_by_tray = {
        int(slot["global_tray_id"]): (slot.get("type") or "").strip()
        for slot in loaded
        if isinstance(slot.get("global_tray_id"), int)
    }
    parts = []
    for shortfall in shortfalls:
        material = material_by_tray.get(shortfall.global_tray_id) or t(lang, NAMESPACE, "filament")
        parts.append(
            t(
                lang,
                NAMESPACE,
                "short_slot",
                material=material,
                slot=shortfall.slot_label,
                left=_grams(shortfall.available_grams),
                needed=_grams(shortfall.needed_grams),
            )
        )
    return ", ".join(parts)


def short_notice(printer_name: str, slots: str, lang: str) -> str:
    """The notification's sentence for a short spool: «Not enough filament on X1C: PLA in A2 (…)»."""
    return t(lang, NAMESPACE, "short_notice", printer=printer_name, slots=slots)


def shows_priority(reason: str | None, lang: str) -> bool:
    """Whether a stored reason already says the job has priority (a restart announces nothing twice)."""
    return bool(reason) and reason.endswith(t(lang, NAMESPACE, "has_priority"))
