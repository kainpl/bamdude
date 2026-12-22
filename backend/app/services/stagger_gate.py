"""The staggered start's live state: which printers hold a place while they heat (spec stagger-printer-load §5).

``PrintScheduler.stagger`` is the one gate of the process. A place belongs to an ATTEMPT -- one try
at starting one print -- and lives in three parts:

1. Preparation (leave given → start command): the file uploads, macros run, the bed may preheat. The
   place never ends by time, because the printer still shows the PREVIOUS print and says nothing
   about this one. Only the attempt's own preheat stage starts its interval early: that bed is warm.
2. The start command, then the printer's answer («the print is running»): each starts the clock anew,
   because the heating starts now; a place that went out meanwhile is taken again. Not for a bed this
   attempt has already warmed: its heating is behind it, so the interval counts out from there.
3. After that the printer's own state and bed decide.

An attempt that ends before its command gives its place back (``end``), and only its own: one that
ends late never takes away the place of the attempt that came after it.

Who has no room takes a NUMBER and goes before everybody who asks later (spec §4). A number is given
on the first question and kept while it is asked again, allowed or refused, until the place is taken:
so nobody takes room that was given a moment ago and not yet used. A queue's number belongs to the
printer, not to a row; the pass drops the numbers of the printers that did not ask.

In memory, like the slots always were; a restart begins anew.
"""

from __future__ import annotations

import logging
import time
from itertools import count

from backend.app.services.printer_manager import printer_manager
from backend.app.services.stagger_groups import GroupKey
from backend.app.services.stagger_ledger import NumberKey, Resolver, StaggerLedger

logger = logging.getLogger(__name__)

# How long after its command a place is held for a printer that has not shown the print yet, though
# nobody waits for its answer any more. Its reported state still belongs to the PREVIOUS print, and
# the runner may give up first: 90 s without an echo, 180 s past one -- while an H2D Pro leaves FINISH
# up to 210 s after the command. So this is longer than the slowest known start; and bounded, for a
# place held for ever would stop the farm just as surely as releasing one too early overloads it.
SETTLE_SECONDS = 240.0
#: A bed target set a moment ago may not be on the printer's status yet; a «warm» bed read before
#: this has passed can be the previous print's.
_TARGET_ECHO_SECONDS = 10.0
_ACTIVE_STATES = ("RUNNING", "PREPARE", "PAUSE")


class StaggerSlot:
    """One printer's place while it is about to heat, or heats."""

    __slots__ = (
        "printer_id",
        "attempt",
        "interval_seconds",
        "started_at",
        "commanded",
        "preheating_since",
        "warm",
        "temp_reached_at",
        "saw_active",
    )

    def __init__(self, printer_id: int, interval_seconds: int, *, attempt: str | None, commanded: bool) -> None:
        self.printer_id = printer_id
        self.attempt = attempt
        self.interval_seconds = interval_seconds
        #: The clock: the leave, then the command, then the answer.
        self.started_at = time.monotonic()
        self.commanded = commanded
        self.preheating_since: float | None = None
        #: The attempt's own preheat stage brought the bed to its target.
        self.warm = False
        self.temp_reached_at: float | None = None
        # Whether the printer has been seen actually running the print this place was taken for.
        # Until then its reported state still describes the PREVIOUS print, and reading a terminal
        # state there as "this one is over" releases the place before the bed has begun to heat.
        self.saw_active = False


class StaggerGate:
    def __init__(self) -> None:
        self.slots: list[StaggerSlot] = []
        #: The attempts that warmed their bed themselves, by printer: they take no second place.
        self._warmed: dict[str, int] = {}
        #: The attempts whose start command is out and whose printer has not answered yet.
        self._unanswered: set[str] = set()
        #: Who waits for room, or was just given it; the smaller number has waited longer.
        self.numbers: dict[NumberKey, int] = {}
        self._next_number = count(1)

    # ── room ──────────────────────────────────────────────────────────────

    def ledger(self, resolver: Resolver, concurrent: int) -> StaggerLedger:
        """The count of this moment, built anew: tags, loads and limits may have changed."""
        ledger = StaggerLedger(resolver, concurrent)
        for slot in self.slots:
            ledger.occupy(slot.printer_id)
        for key, order in self.numbers.items():
            ledger.wait(key, order)
        return ledger

    def ask(self, key: NumberKey, resolver: Resolver, concurrent: int) -> list[GroupKey]:
        """The groups with no room for this start; empty = it may take its place now."""
        order = self.numbers.get(key)
        if order is None:
            order = self.numbers[key] = next(self._next_number)
        return self.ledger(resolver, concurrent).room(key[1], order)

    def peek(self, printer_id: int, resolver: Resolver, concurrent: int) -> list[GroupKey]:
        """The same question from somebody who will not wait: no number, behind everybody who has one."""
        return self.ledger(resolver, concurrent).room(printer_id)

    def drop(self, key: NumberKey) -> bool:
        return self.numbers.pop(key, None) is not None

    def finish_printer(self, printer_id: int, asked: bool) -> None:
        """The queue pass is done with a printer's rows; none asked for room -- it waits for something else."""
        if not asked:
            self.drop(("queue", printer_id))

    def finish_pass(self, asked: set[int]) -> None:
        """The queue pass ended: only the printers that asked in it still wait."""
        for door, printer_id in list(self.numbers):
            if door == "queue":
                self.finish_printer(printer_id, printer_id in asked)

    # ── an attempt's place ────────────────────────────────────────────────

    def _slot_of(self, attempt: str) -> StaggerSlot | None:
        return next((s for s in self.slots if s.attempt == attempt), None)

    def _take(self, printer_id: int, interval_seconds: int, *, attempt: str | None, commanded: bool) -> None:
        """The ONE place a slot is made; the printer's earlier one is replaced."""
        self.slots = [s for s in self.slots if s.printer_id != printer_id]
        self.slots.append(StaggerSlot(printer_id, interval_seconds, attempt=attempt, commanded=commanded))
        logger.info(
            "Stagger: printer %d %s (interval=%ds), %d printers hold a place",
            printer_id,
            "started" if commanded else "prepares its start",
            interval_seconds,
            len(self.slots),
        )

    def prepare(self, printer_id: int, attempt: str, interval_seconds: int) -> None:
        """Leave was given: the attempt holds the printer's place from here, and the printer waits no more."""
        for key in [key for key in self.numbers if key[1] == printer_id]:
            self.drop(key)
        self._take(printer_id, interval_seconds, attempt=attempt, commanded=False)

    def preheating(self, attempt: str) -> None:
        """The attempt's preheat stage has set the bed's target."""
        slot = self._slot_of(attempt)
        if slot is not None and not slot.commanded:
            slot.preheating_since = time.monotonic()

    def commanded(self, printer_id: int, attempt: str, interval_seconds: int) -> None:
        """The start command is out: the bed heats from now, or once the printer gets to it."""
        self._unanswered.add(attempt)
        slot = self._slot_of(attempt)
        if slot is not None:
            self._read_bed(slot)
        if attempt in self._warmed:
            if slot is not None:
                slot.commanded = True
            return
        self._take(printer_id, interval_seconds, attempt=attempt, commanded=True)

    def answered(self, printer_id: int, attempt: str, interval_seconds: int) -> None:
        """The printer shows the print running -- up to minutes after the command."""
        self._unanswered.discard(attempt)
        if attempt not in self._warmed:
            self._take(printer_id, interval_seconds, attempt=attempt, commanded=True)

    def observed(self, printer_id: int, interval_seconds: int) -> None:
        """The printer heats for a print, seen on the printer itself: started from its screen or a
        slicer, running at our start-up -- or one we sent, whose attempt keeps its place."""
        if printer_id in self._warmed.values():
            return
        slot = next((s for s in self.slots if s.printer_id == printer_id), None)
        attempt = slot.attempt if slot is not None and slot.commanded else None
        self._take(printer_id, interval_seconds, attempt=attempt, commanded=True)
        self.slots[-1].saw_active = True  # it is running now: its clock does not wait for a pass to look

    def end(self, attempt: str) -> bool:
        """The attempt is over. True when that gave a place back: its command never went out."""
        self._warmed.pop(attempt, None)
        self._unanswered.discard(attempt)
        slot = self._slot_of(attempt)
        if slot is None or slot.commanded:
            return False
        self.slots.remove(slot)
        logger.info("Stagger: printer %d gave its place back, no start was sent", slot.printer_id)
        return True

    # ── the printers' word ────────────────────────────────────────────────

    def refresh(self, wait_for_bed: bool) -> bool:
        """Read the beds and drop the places that are over; True when a view of them changed."""
        reached = [self._read_bed(slot) for slot in self.slots]
        kept = [slot for slot in self.slots if self._holds(slot, wait_for_bed)]
        changed = any(reached) or len(kept) != len(self.slots)
        self.slots = kept
        return changed

    def _read_bed(self, slot: StaggerSlot) -> bool:
        """Note the moment the bed reached its target; True when it is noted now."""
        if slot.temp_reached_at is not None:
            return False
        now = time.monotonic()
        if not slot.commanded and (slot.preheating_since is None or now - slot.preheating_since < _TARGET_ECHO_SECONDS):
            return False  # what the printer shows is the previous print's
        state = printer_manager.get_status(slot.printer_id)
        if not state:
            return False
        bed = state.temperatures.get("bed", 0)
        target = state.temperatures.get("bed_target", 0)
        if target <= 0 or abs(bed - target) > 1.0:
            return False
        slot.temp_reached_at = now
        if not slot.commanded and slot.attempt is not None:
            slot.warm = True
            self._warmed[slot.attempt] = slot.printer_id
        logger.info("Stagger: printer %d bed reached %.1f°C (target %.1f°C)", slot.printer_id, bed, target)
        return True

    def _holds(self, slot: StaggerSlot, wait_for_bed: bool) -> bool:
        now = time.monotonic()
        if slot.warm and slot.temp_reached_at is not None:
            return now - slot.temp_reached_at < slot.interval_seconds
        if not slot.commanded:
            return True

        state = printer_manager.get_status(slot.printer_id)
        live = state.state if state else None
        if live in _ACTIVE_STATES:
            # From here on its state describes THIS print, so a terminal
            # state below really does mean the slot's work is over. The clock starts here too: our
            # wait for the answer may have ended long ago, and nobody reports PREPARE to the gate.
            if not slot.saw_active:
                slot.saw_active, slot.started_at = True, now
        over = slot.saw_active and state is not None and live not in _ACTIVE_STATES
        if slot.attempt in self._unanswered and not over:
            # The start is on its way and may begin to heat at any moment. ``answered`` starts the
            # clock, ``end`` always closes the wait, and past it ``SETTLE_SECONDS`` decides.
            return True
        if state and live not in _ACTIVE_STATES:
            # ⚠️ A printer that has been told to start but has not yet still reports the PREVIOUS
            # print's terminal state -- FINISH, or IDLE on some firmware. Releasing the slot on that
            # reading is how eleven beds came on at once on a farm configured for two: every acquire
            # re-ran this cleanup, evicted the printers still showing FINISH, and found the slots
            # free again (2026-08-19). Bounded, so a start that never happens cannot hold a slot
            # for ever.
            if not slot.saw_active and now - slot.started_at < SETTLE_SECONDS:
                return True
            # Printer finished/failed/offline - don't hold the slot
            if live == "IDLE":
                return False
            return slot.temp_reached_at is not None and now - slot.temp_reached_at < slot.interval_seconds

        if wait_for_bed:
            return slot.temp_reached_at is None or now - slot.temp_reached_at < slot.interval_seconds
        return now - slot.started_at < slot.interval_seconds

    def heats(self, slot: StaggerSlot, wait_for_bed: bool) -> bool:
        """Whether the place's interval has not begun: the start is prepared or not answered yet, or the bed warms."""
        if slot.attempt in self._unanswered and not slot.warm:
            return True
        return slot.temp_reached_at is None and (wait_for_bed or not slot.commanded)

    def seconds_to_free(self, slot: StaggerSlot, wait_for_bed: bool) -> int:
        """Until the place is free: the whole interval while it has not begun."""
        if self.heats(slot, wait_for_bed):
            return max(0, int(slot.interval_seconds))
        since = slot.started_at
        if slot.temp_reached_at is not None and (wait_for_bed or slot.warm):
            since = slot.temp_reached_at
        return max(0, int(slot.interval_seconds - (time.monotonic() - since)))
