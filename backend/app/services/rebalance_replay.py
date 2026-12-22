"""How the router will deal the auto-queue out — a pure event replay (spec rebalance-tail-time r2).

The rebalancer compares two futures of one farm: a job left where it is, and the same job
replaced by another plate's prints. Both are this one function over plain values: the printers
("lanes") with what they already hold, every job the router can see, and the farm's time rules
read from ``farm_forecast`` — the preparation before a start, the plate service after a print
(with the operator's hours), and the staggered start (the scheduler's own ledger over simulated
time, ``stagger_ledger.SimulatedStagger``: loads fill a group and who waits longest goes first). Nothing here reads the database, a printer or the clock.

**The router, replayed.** A printer that frees is routable at that moment (the queue counts it
busy only while it holds a running print or a queued row), so routing happens in waves at the
moments printers free. In a wave the jobs are taken in the router's order (:func:`router_key`:
position, or SJF's model / ``been_jumped`` / time / position — with the id as the last key,
which ``_fetch_pending`` carries too) and each takes the best free printer it fits, ranked as
``find_eligible_printer`` ranks (``placement_rank``): ready, exact model, colour matches, no deferred rows, the
operator's printer order (C01), the remaining level, the lower id. The order's facts move as the replay runs:
at every print end with a known duration a lane's hours grow by its PRINTING time (never the preparation
before it, never the plate service after it) and its last finish becomes that end. A job that
fits no free printer does not block the next one. With SJF a placement marks its peers
``been_jumped`` (``_mark_jumped_peers``), and the next wave — never the open one — sees it.

**What is not known stays unknown, and spreads only where it can reach.** A print without an
estimate, a printer held with no forecast release (an HA interlock; a busy claim with no timed
print), make a lane's future unknown from that moment ("tainted"). A job routed while a lane it
could print on is tainted might have gone there; a job that starts on a tainted lane starts at
an unknown time; with stagger on, an unknown start makes its groups' later starts unknown, and so does
one that only stands in line for room, because others wait behind its place; with
SJF, an uncertain job makes its model group's later order unknown. Every such job ends
``unknown`` — never at 0, never "nowhere". A job that fits no printer at all is simply never
routed: there is no home for it under the policy that decided its fits.

:func:`components` splits a farm into parts that cannot affect each other — a job and the
printers it fits, printers sharing a stagger group, jobs sharing an SJF group — so a change can
be replayed in its own part only; the result is the same as replaying everything.
"""

from __future__ import annotations

import heapq
from collections import deque
from dataclasses import dataclass, field
from math import inf, nextafter
from typing import TYPE_CHECKING

from backend.app.services.auto_queue_return_policy import returned_printer_rank
from backend.app.services.printer_occupancy import placement_rank
from backend.app.services.printer_pick_order import DEFAULT as DEFAULT_ORDER, PickFacts, advanced, pick_key

if TYPE_CHECKING:
    from backend.app.services.farm_forecast import StaggerPolicy
    from backend.app.services.forecast_operator_hours import OperatorHours
    from backend.app.services.stagger_ledger import SimulatedStagger


@dataclass(frozen=True)
class Held:
    """Work a printer already holds: its running print (``started``) or a row of its own queue."""

    seconds: float | None  # None = no estimate
    prep: float = 0.0
    started: bool = False
    auto_eject: bool = False
    #: Never starts here: a row of an order that may not use this printer keeps it busy for the
    #: router for good, and nothing behind it starts either.
    blocked: bool = False
    not_before: float = 0.0
    #: The printing time inside ``seconds`` when part of it is not printing — a print being
    #: dispatched carries its preparation folded in (a started run's ``prep`` counts as done).
    #: None = all of ``seconds`` prints. Only the printer order's hours read it (C01).
    print_seconds: float | None = None
    #: An archive entry (``archive_listing``): a calibration print advances the printer order's
    #: hours (the machine ran) but never its last real finish.
    listed: bool = True
    #: The queue row it is (``PrintQueueItem.id``), carried only into a recorded :class:`Span`.
    ref: int | None = None


@dataclass(frozen=True)
class Lane:
    """One physical printer — one lane, whatever models it is compatible with."""

    printer_id: int
    held: tuple[Held, ...] = ()
    #: May it receive auto-queue work at all (accepting, online)? A printer that may not still
    #: finishes what it holds, and its starts still take stagger windows.
    routable: bool = True
    #: Ready now — the router's first rank, for a printer that is free now.
    ready: bool = False
    #: What holds its next start now (the plate awaited, a blocking drying cycle).
    waiting: float = 0.0
    #: Held now with no forecast release: an HA interlock, a busy claim with no timed print.
    hold_unknown: bool = False
    #: Its queue starts nothing (paused or in error): what it already holds waits for the operator —
    #: no finish (``"none"``, as no home at all: the agreed exclusion of such a printer) — and the
    #: printer never frees in the forecast. The router places no new work on a halted queue (G03 E-3:
    #: ``auto_queue_eligibility.printers_for_item`` leaves it out, ``printer_occupancy.
    #: require_auto_placement`` refuses it), so the forecast builds such a lane not ``routable``
    #: either. Nothing starts, so it takes no start window and makes no other job uncertain.
    stuck: bool = False
    gap: float = 0.0  # plate service after every print that is not auto-ejected
    requires_operator: bool = False
    #: Its own stagger interval; 0 = the farm's (``farm_forecast``: ``stagger_interval_seconds or`` the policy's).
    interval: float = 0.0
    printer_identity: str | None = None
    has_staged_rows: bool = False
    #: What the operator's printer order reads about this printer now (C01); None = nothing read,
    #: which ranks after every printer with facts.
    pick: PickFacts | None = None


@dataclass(frozen=True)
class Job:
    """A pending auto-queue row as the router sees it."""

    job_id: int
    position: int
    #: The SJF grouping column — the row's raw ``target_model``.
    group: str | None
    seconds: float | None  # None = no estimate
    #: ``(printer_id, exact model, colour matches)`` of every printer that can print it now.
    fits: tuple[tuple[int, bool, int] | tuple[int, bool, int, float], ...] = ()
    been_jumped: bool = False
    auto_eject: bool = False
    prep: float = 0.0
    #: The row's stored time as the router's ORDER BY and its jump marks read it (Codex r1
    #: T-R2): a stored 0 sorts as 0 although its duration is unknown (``seconds`` None, T19).
    #: ``None`` = the same as ``seconds``.
    order_seconds: float | None = None
    last_failed_printer_identities: frozenset[str] = frozenset()


def _order_seconds(job: Job) -> float | None:
    return job.order_seconds if job.order_seconds is not None else job.seconds


class ReplayBudget(Exception):
    """The replay ran out of its work budget before the farm was dealt out."""


@dataclass(frozen=True, slots=True)
class Span:
    """One print as the replay starts it, recorded with ``record=True`` (the queue timeline).

    ``start`` is when it leaves the queue — its preparation, then ``print_start`` — and ``finish``
    when it ends; None when it has no estimate, so the lane's future from ``start`` is unknown.
    ``exact`` is False when the replay cannot vouch for the moment (a tainted lane, a stagger group
    that shares its doubt): the bar is the replay's guess, and the job's own outcome is unknown.
    """

    printer_id: int
    start: float
    print_start: float
    finish: float | None
    #: The auto-queue job it is, or the queue row a lane already held (``Held.ref``); both None
    #: for the running head and for a held row nobody named.
    job: int | None = None
    ref: int | None = None
    started: bool = False
    exact: bool = True


@dataclass
class Replay:
    finish: dict[int, float] = field(default_factory=dict)  # job → when its print ends
    unknown: set[int] = field(default_factory=set)  # job → its end cannot be known
    lane_of: dict[int, int] = field(default_factory=dict)  # job → the printer the router gives it
    routed_at: dict[int, float] = field(default_factory=dict)
    ready_when_routed: dict[int, bool] = field(default_factory=dict)
    work: int = 0
    #: Stopped before the farm was dealt out (``watch`` / ``until`` / ``horizon``): a watched job
    #: that is still ``"none"`` starts after ``until`` — never earlier.
    cut: bool = False
    #: Every print started, in start order — only with ``record=True``.
    spans: list[Span] = field(default_factory=list)

    def outcome(self, job_id: int) -> tuple[str, float | None]:
        """``("known", t)``, ``("unknown", None)``, or ``("none", None)`` — it never prints in the
        forecast: no printer fits it, or the one it is placed on starts nothing (``Lane.stuck``)."""
        if job_id in self.unknown:
            return "unknown", None
        if job_id in self.finish:
            return "known", self.finish[job_id]
        return "none", None


def router_key(job: Job, *, sjf: bool, jumped: bool | None = None, null_group_first: bool = True) -> tuple:
    """The router's order (``auto_queue_scheduler._fetch_pending``), with the id as its last key.

    SJF: the model column first (NULL first, as SQLite sorts it), ``been_jumped`` DESC, the
    time ASC with no estimate last, then the position; otherwise the position. The id breaks
    ties that were undefined before both sides carried it.
    """
    if not sjf:
        return (job.position, job.job_id)
    marked = job.been_jumped if jumped is None else jumped
    # ``ORDER BY target_model`` puts NULL first on SQLite and last on PostgreSQL; the router's
    # SQL is left as it is, so the replay follows the database it reads (Codex r1 T-R2).
    group = ((0 if null_group_first else 2), "") if job.group is None else (1, job.group)
    stored = _order_seconds(job)
    seconds = (0, stored) if stored is not None else (1, 0.0)
    return (group, 0 if marked else 1, seconds, job.position, job.job_id)


def jumps(started: Job, peer: Job, *, peer_jumped: bool) -> bool:
    """Whether placing ``started`` marks ``peer`` ``been_jumped`` (``_mark_jumped_peers``)."""
    mine, theirs = _order_seconds(started), _order_seconds(peer)
    if mine is None or peer_jumped or started.group is None or peer.group != started.group:
        return False
    if peer.position >= started.position:
        return False
    return theirs is None or theirs > mine


@dataclass(slots=True)
class _Run:
    seconds: float | None
    prep: float
    auto_eject: bool
    started: bool = False
    job: int | None = None
    blocked: bool = False
    not_before: float = 0.0
    print_seconds: float | None = None
    listed: bool = True
    ref: int | None = None


def _asks_now(runs: deque[_Run]) -> bool:
    """Whether the lane's first due row is one that asks for a staggered start at once."""
    due = next((run for run in runs if run.not_before <= 0), None)
    return due is not None and not due.started and not due.blocked


def replay(
    lanes: list[Lane] | tuple[Lane, ...],
    jobs: list[Job] | tuple[Job, ...],
    *,
    sjf: bool = False,
    stagger: StaggerPolicy | None = None,
    operator_hours: OperatorHours | None = None,
    budget: int | None = None,
    watch: frozenset[int] | set[int] | None = None,
    until: float | None = None,
    null_group_first: bool = True,
    order: str = DEFAULT_ORDER,
    record: bool = False,
    horizon: float | None = None,
) -> Replay:
    """Deal ``jobs`` out over ``lanes`` from now on, as the router would; see the module docstring.

    With ``watch``, stop once every watched job has a known start or is unknown — a print's end
    is fixed when it starts — or, with ``until`` too, once the clock passes it: a watched job not
    started by then ends later. A trial needs no more than that (spec T20–T21); each answer it
    gives is the whole replay's.

    ``record`` keeps every start as a :class:`Span` (the queue timeline); ``horizon`` stops the
    replay once its clock passes it, whatever is watched — what starts later is not drawn.
    """
    out = Replay()
    lanes = sorted(lanes, key=lambda lane: lane.printer_id)
    by_pid = {lane.printer_id: lane for lane in lanes}
    jobs = list(jobs)
    n = len(jobs)
    # Per job: its fit printers that are lanes here, as a dict printer → rank tail.
    # One dict per distinct set of fits: hundreds of copies of one job share it, and a replay
    # that allocates per copy and printer feeds the collector (T22: a full collection stalls the
    # event loop too).
    # A class is one distinct set of fits: its jobs in the router's order, with a cursor past
    # the ones already dealt (each job is dealt once, so the cursors move forward only). The
    # best job for the free printers is the best head among the classes that fit one of them —
    # what scanning every printer's own list gave, set up per class instead of per copy and
    # printer.
    class_of_fits: dict[tuple, int] = {}
    fit: list[dict[int, tuple[bool, int, float]]] = []  # per class
    cls: list[int] = []  # per job: its class
    for job in jobs:
        c = class_of_fits.get(job.fits)
        if c is None:
            c = class_of_fits[job.fits] = len(fit)
            fit.append(
                {
                    entry[0]: (entry[1], entry[2], entry[3] if len(entry) == 4 else 0)
                    for entry in job.fits
                    if entry[0] in by_pid and by_pid[entry[0]].routable
                }
            )
        cls.append(c)
    class_jobs: list[list[int]] = [[] for _ in fit]
    for j in range(n):
        class_jobs[cls[j]].append(j)
    lane_classes: dict[int, list[int]] = {}
    for c, fitted in enumerate(fit):
        for pid in fitted:
            lane_classes.setdefault(pid, []).append(c)
    #: The earliest moment any printer of a class is tainted — ``uncertain`` in one lookup.
    class_taint: list[float] = [inf] * len(fit)
    jumped = [job.been_jumped for job in jobs]
    keys = [router_key(job, sjf=sjf, null_group_first=null_group_first) for job in jobs]
    done = [False] * n
    group_jobs: dict[str, list[int]] = {}
    if sjf:
        for j, job in enumerate(jobs):
            if job.group is not None:
                group_jobs.setdefault(job.group, []).append(j)
    cursor: list[int] = [0] * len(fit)
    #: Each job's place in the order the open wave was sorted in. A mark changes ``keys`` for
    #: the NEXT wave; the open one keeps its order, as the router's pass keeps the list it
    #: fetched (T10) — comparing the marked keys inside a wave would let a job jump it.
    rank: list[int] = [0] * n

    def rebuild() -> None:
        for place, j in enumerate(sorted(range(n), key=keys.__getitem__)):
            rank[j] = place
        for c, members in enumerate(class_jobs):
            members.sort(key=rank.__getitem__)
            cursor[c] = 0

    rebuild()
    dirty = False

    tainted: dict[int, float] = {}
    group_taint: dict[str, float] = {}
    peers: dict[int, frozenset[int]] = {}
    if stagger is not None:
        groups = {lane.printer_id: set(stagger.resolver.groups_for(lane.printer_id)) for lane in lanes}
        for lane in lanes:
            mine = groups[lane.printer_id]
            peers[lane.printer_id] = frozenset(
                pid for pid, theirs in groups.items() if pid != lane.printer_id and mine & theirs
            )
    gate: SimulatedStagger | None = None  # opened below, once the lanes say whose live number counts

    queue: dict[int, deque[_Run]] = {lane.printer_id: deque() for lane in lanes}
    ready_at: dict[int, float] = {}
    initially_free: set[int] = set()
    heap: list[tuple[float, int, int]] = []
    free: set[int] = set()
    next_start: dict[int, float] = {}

    def spend(units: int = 1) -> None:
        out.work += units
        if budget is not None and out.work > budget:
            raise ReplayBudget()

    def taint(pid: int, at: float) -> None:
        reached = [pid]
        while reached:
            pid = reached.pop()
            if at < tainted.get(pid, inf):
                tainted[pid] = at
                for c in lane_classes.get(pid, ()):
                    if at < class_taint[c]:
                        class_taint[c] = at
                if gate is not None and gate.stands(pid):
                    reached.extend(peers[pid])  # it holds a place in its groups, now for an unknown time

    def taint_groups(pid: int, at: float) -> None:
        for other in peers.get(pid, ()):
            taint(other, at)

    def has_pending(c: int) -> bool:
        members = class_jobs[c]
        at = cursor[c]
        while at < len(members) and done[members[at]]:
            at += 1
        cursor[c] = at
        return at < len(members)

    def freeze(pid: int, at: float) -> None:
        """The lane's future is unknown from ``at``: whatever waits on it ends unknown.

        Its start group shares the uncertainty only when something can still start there — a
        queued run, or a pending job that may be routed to it once it frees: a printer nothing
        can reach takes no window, whenever its print ends (final review C1)."""
        taint(pid, at)
        if any(not run.started for run in queue[pid]) or any(has_pending(c) for c in lane_classes.get(pid, ())):
            taint_groups(pid, at)
        for run in queue[pid]:
            if run.job is not None:
                out.unknown.add(run.job)
        queue[pid].clear()

    def service(lane: Lane, finish: float, auto_eject: bool) -> float:
        gap = 0.0 if auto_eject else lane.gap
        if operator_hours is not None and lane.requires_operator and not auto_eject:
            return operator_hours.service_finish(finish, gap)
        return finish + gap

    def schedule_start(pid: int, at: float) -> None:
        if at < next_start.get(pid, inf):
            next_start[pid] = at
            heapq.heappush(heap, (at, 1, pid))

    staged_peers: set[int] = set()
    after_snapshot = nextafter(0.0, inf)
    for lane in lanes:
        pid = lane.printer_id
        held = [h for h in lane.held if h.seconds is None or h.seconds > 0]
        for h in held:
            queue[pid].append(
                _Run(
                    h.seconds,
                    0.0 if h.started else h.prep,
                    h.auto_eject,
                    started=h.started,
                    blocked=h.blocked,
                    not_before=h.not_before,
                    print_seconds=h.print_seconds,
                    listed=h.listed,
                    ref=h.ref,
                )
            )
        if lane.has_staged_rows:
            # The first placement wave has the router's snapshot. A stage makes
            # later waves uncertain, and any start on this lane uncertain now.
            taint(pid, after_snapshot)
            tainted[pid] = 0.0
            if not lane.stuck:
                staged_peers.update(peers.get(pid, ()))
        holding = any(h.not_before <= 0 for h in held)
        if not holding and lane.routable:
            ready_at[pid] = inf if lane.hold_unknown else lane.waiting
            initially_free.add(pid)
            heapq.heappush(heap, (0.0, 0, pid))
        if held:
            if held[0].started:
                schedule_start(pid, 0.0)
            elif holding and lane.hold_unknown:
                freeze(pid, 0.0)
            else:
                schedule_start(pid, max(lane.waiting, min(h.not_before for h in held)))

    if stagger is not None:
        gate = stagger.simulate(
            {
                lane.printer_id
                for lane in lanes
                if lane.waiting <= 0 and not lane.stuck and not lane.hold_unknown and _asks_now(queue[lane.printer_id])
            }
        )

    # Releasing a staged row can take a shared stagger slot before another
    # printer starts, even for jobs placed in the known first routing wave.
    for pid in staged_peers:
        taint(pid, after_snapshot)

    # The printer order's facts, advanced at every known print end (C01): what the router will
    # read when the lane frees. A free lane never has a print running, so a print's facts can be
    # taken when it starts.
    picks: dict[int, PickFacts | None] = {lane.printer_id: lane.pick for lane in lanes}

    def is_ready(pid: int, t: float) -> bool:
        if t == 0.0 and pid in initially_free:
            # The pass's fact and the router's rank (spec A19, T-A25) — never a forecast.
            return by_pid[pid].ready
        return ready_at.get(pid, inf) <= t

    def uncertain(j: int, t: float) -> bool:
        if class_taint[cls[j]] <= t:
            return True
        return sjf and jobs[j].group is not None and group_taint.get(jobs[j].group, inf) <= t

    def assign(j: int, pid: int, t: float) -> None:
        nonlocal dirty
        spend()
        job = jobs[j]
        done[j] = True
        free.discard(pid)
        out.lane_of[job.job_id] = pid
        out.routed_at[job.job_id] = t
        out.ready_when_routed[job.job_id] = is_ready(pid, t)
        doubtful = uncertain(j, t) or tainted.get(pid, inf) <= t
        if doubtful:
            out.unknown.add(job.job_id)
            taint(pid, t)
            if sjf and job.group is not None:
                group_taint[job.group] = min(group_taint.get(job.group, inf), t)
        queue[pid].append(_Run(job.seconds, job.prep, job.auto_eject, job=job.job_id))
        if by_pid[pid].stuck:
            pass  # never prints there without the operator: no finish, and the printer never frees
        elif ready_at[pid] == inf:
            freeze(pid, t)
        else:
            schedule_start(pid, max(t, ready_at[pid]))
        if sjf and _order_seconds(job) is not None and job.group is not None:
            for k in group_jobs[job.group]:
                if not done[k] and jumps(job, jobs[k], peer_jumped=jumped[k]):
                    jumped[k] = True
                    keys[k] = router_key(jobs[k], sjf=True, jumped=True, null_group_first=null_group_first)
                    dirty = True

    def wave(t: float) -> None:
        nonlocal dirty
        if dirty:
            rebuild()
            dirty = False
        while free:
            best = -1
            seen: set[int] = set()
            for pid in free:
                for c in lane_classes.get(pid, ()):
                    if c in seen:
                        continue
                    seen.add(c)
                    members = class_jobs[c]
                    at = cursor[c]
                    while at < len(members) and done[members[at]]:
                        at += 1
                        spend()
                    cursor[c] = at
                    if at < len(members) and (best < 0 or rank[members[at]] < rank[best]):
                        best = members[at]
            if best < 0:
                free.clear()  # nothing pending fits a free printer, now or later
                return
            fitted = fit[cls[best]]
            choice = max(
                (pid for pid in free if pid in fitted),
                key=lambda pid: returned_printer_rank(
                    jobs[best].last_failed_printer_identities,
                    by_pid[pid].printer_identity,
                    placement_rank(
                        is_ready(pid, t),
                        fitted[pid][0],
                        fitted[pid][1],
                        by_pid[pid].has_staged_rows or any(run.not_before > t for run in queue[pid]),
                        pid,
                        pick=pick_key(order, picks.get(pid)),
                        remaining_rank=fitted[pid][2],
                    ),
                ),
            )
            assign(best, choice, t)

    def is_doubtful(pid: int, t: float, run: _Run) -> bool:
        return tainted.get(pid, inf) <= t or (not run.started and pid in staged_peers)

    def ask(question, *args):
        """One question to the gate, charged by how many starts it had to look at."""
        before = gate.asked
        answer = question(*args)
        spend(gate.asked - before)
        return answer

    def start(pid: int, t: float, *, has_room: bool = False) -> None:
        """The lane's next start is due at ``t`` -- or, with ``has_room``, its turn in the line came. The row
        is chosen here either way: one that fell due while the lane stood goes first."""
        lane = by_pid[pid]
        if not queue[pid]:
            return
        # Future work keeps its position but yields until due. At the actual
        # start time a newly due row ahead of the placement takes precedence.
        for index, candidate in enumerate(queue[pid]):
            if candidate.not_before <= t:
                position, run = index, candidate
                break
            spend()
        else:
            schedule_start(pid, min(run.not_before for run in queue[pid]))
            return
        free.discard(pid)
        if not run.started and (lane.stuck or run.blocked):
            if gate is not None:
                gate.drop(pid)
            return  # starts nothing, for good: the printer stays held, with no window
        if not run.started and lane.hold_unknown:
            freeze(pid, t)  # held with no forecast release: when it starts nobody knows
            return
        doubtful = is_doubtful(pid, t, run)
        if not run.started and gate is not None:
            if not has_room and not ask(gate.arrive, t, pid):
                if doubtful:
                    taint_groups(pid, t)
                return
            gate.start(t, pid, stagger.window(run.prep, lane.interval or stagger.interval_seconds))
        del queue[pid][position]
        if doubtful and not run.started:
            taint_groups(pid, t)
        if run.seconds is None:
            if record:
                out.spans.append(Span(pid, t, t + run.prep, None, run.job, run.ref, run.started, not doubtful))
            if run.job is not None:
                out.unknown.add(run.job)
            freeze(pid, t)
            return
        finish = t + run.prep + run.seconds
        if record:
            exact = not doubtful and (run.job is None or run.job not in out.unknown)
            out.spans.append(Span(pid, t, t + run.prep, finish, run.job, run.ref, run.started, exact))
        printing = run.seconds if run.print_seconds is None else run.print_seconds
        picks[pid] = advanced(picks.get(pid), seconds=printing, finished_at=finish, listed=run.listed)
        if run.job is not None:
            if doubtful:
                out.unknown.add(run.job)
            elif run.job not in out.unknown:
                out.finish[run.job] = finish
        ready = service(lane, finish, run.auto_eject)
        if run.started:
            ready = max(ready, lane.waiting)
        remaining = queue[pid]
        next_due = (
            0.0
            if remaining and remaining[0].not_before <= finish
            else min((row.not_before for row in remaining), default=inf)
        )
        if next_due < inf:
            schedule_start(pid, max(ready, next_due))
        if lane.routable and next_due > finish:
            ready_at[pid] = inf if lane.hold_unknown else ready
            heapq.heappush(heap, (finish, 0, pid))

    watching = None if watch is None else frozenset(watch)
    while True:
        window_end = gate.next_end() if gate is not None else None
        if not heap and window_end is None:
            break
        t = heap[0][0] if window_end is None or (heap and heap[0][0] <= window_end) else window_end
        if horizon is not None and t > horizon:
            out.cut = True
            break
        if watching is not None and (
            (until is not None and t > until) or all(j in out.finish or j in out.unknown for j in watching)
        ):
            out.cut = True
            break
        while heap and heap[0][0] == t and heap[0][1] == 0:
            _, _, pid = heapq.heappop(heap)
            spend()
            free.add(pid)
        if free:
            wave(t)
        if gate is not None:
            while (longest := ask(gate.ready, t)) is not None:
                start(longest, t, has_room=True)
        while heap and heap[0][0] == t and heap[0][1] == 1:
            _, _, pid = heapq.heappop(heap)
            spend()
            if next_start.get(pid) == t:
                del next_start[pid]
                start(pid, t)

    for j, job in enumerate(jobs):
        if not done[j] and class_taint[cls[j]] < inf:
            out.unknown.add(job.job_id)
    for job_id in out.unknown:
        out.finish.pop(job_id, None)
    return out


def components(
    lanes: list[Lane] | tuple[Lane, ...],
    jobs: list[Job] | tuple[Job, ...],
    *,
    sjf: bool = False,
    stagger: StaggerPolicy | None = None,
) -> list[tuple[frozenset[int], frozenset[int]]]:
    """The farm split into ``(printer ids, job ids)`` parts that cannot affect each other.

    Joined: a job and every printer it fits; printers sharing a stagger group; with SJF, jobs
    sharing a model group (a placement re-orders its group). A part replayed alone ends exactly
    as it does in the whole replay.

    Asked once per committed move over hundreds of copies of one job, so it joins each distinct
    set of fit printers once and hangs every job on it, over integer nodes.
    """
    lane_ids = sorted({lane.printer_id for lane in lanes})
    index = {pid: i for i, pid in enumerate(lane_ids)}
    parent = list(range(len(lane_ids)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    if stagger is not None:
        first: dict[object, int] = {}
        for pid in lane_ids:
            for group in stagger.resolver.groups_for(pid):
                if group in first:
                    union(first[group], index[pid])
                else:
                    first[group] = index[pid]
    anchors: dict[tuple, int | None] = {}
    groups: dict[str, int] = {}
    nodes: list[int] = []
    for job in jobs:
        anchor = anchors.get(job.fits, -1)
        if anchor == -1:
            fitted = [index[pid] for pid, *_ in job.fits if pid in index]
            anchor = fitted[0] if fitted else None
            for other in fitted[1:]:
                union(fitted[0], other)
            anchors[job.fits] = anchor
        if anchor is None:
            # A job no printer here fits: a part of its own, unless its SJF group joins it.
            parent.append(len(parent))
            anchor = len(parent) - 1
        if sjf and job.group is not None:
            if job.group in groups:
                union(groups[job.group], anchor)
            else:
                groups[job.group] = anchor
        nodes.append(anchor)
    parts: dict[int, tuple[set[int], set[int]]] = {}
    for pid in lane_ids:
        parts.setdefault(find(index[pid]), (set(), set()))[0].add(pid)
    for job, node in zip(jobs, nodes, strict=True):
        parts.setdefault(find(node), (set(), set()))[1].add(job.job_id)
    return [(frozenset(printers), frozenset(members)) for printers, members in parts.values()]
