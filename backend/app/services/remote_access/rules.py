"""The list in force from afar and how long it lasts.

The portal sends how many seconds are left, never a date to compare: the farm counts them down itself, so
neither a silent portal nor a changed computer clock makes a package longer.
"""

import math
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from backend.app.services.remote_access.groups import ACTIONS, CLOSED, DEFAULT_STATES, HIDDEN, RANK, RemoteLimits

_MAX_TOLD = 20


def steady_clock() -> float:
    """Seconds that only go forward and count a computer's sleep: a laptop closed for a day has used the day up."""
    if hasattr(time, "CLOCK_BOOTTIME"):
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    if sys.platform == "darwin":
        return time.clock_gettime(time.CLOCK_MONOTONIC)
    return time.monotonic()


@dataclass(frozen=True)
class Term:
    """The dates of the package, for words only."""

    since: datetime
    until: datetime | None


@dataclass(frozen=True)
class Taken:
    """What a new list changed: the groups where more became possible, and what this release does not know."""

    widened: tuple[str, ...]
    ignored: tuple[str, ...]


def _read(actions: object) -> tuple[dict[str, str], tuple[str, ...]]:
    states = dict(DEFAULT_STATES)
    if not isinstance(actions, dict):
        return states, (repr(actions)[:80],)
    ignored = []
    for key, state in actions.items():
        if key in ACTIONS and isinstance(state, str) and state in ACTIONS[key].states:
            states[key] = state
        elif len(ignored) < _MAX_TOLD:
            ignored.append(f"{key}={state}"[:80])
    return states, tuple(ignored)


class RemoteRules:
    """Owned by the event loop; one for the process."""

    def __init__(self, clock: Callable[[], float] = steady_clock) -> None:
        self._clock = clock
        self._limits: RemoteLimits | None = None
        self._open = False
        self._ends: float | None = None
        self.term: Term | None = None

    def take(self, actions: object, seconds_left: float | None, term: Term | None) -> Taken:
        before = self._limits.states if self._limits else DEFAULT_STATES
        states, ignored = _read(actions)
        self._limits = RemoteLimits(states)
        self.term = term
        self._ends = None
        self._open = True
        if seconds_left is not None:
            sane = isinstance(seconds_left, (int, float)) and not isinstance(seconds_left, bool)
            self._ends = self._clock() + (seconds_left if sane and math.isfinite(seconds_left) else 0)
        widened = tuple(key for key in ACTIONS if RANK[states[key]] > RANK[before.get(key, HIDDEN)])
        return Taken(widened, ignored)

    def restore(self, actions: object) -> None:
        """The last list this farm was given, from the database: to compare the next one with, not to open anything."""
        self._limits = RemoteLimits(_read(actions)[0])

    def close(self) -> None:
        self._open = False

    def limits(self) -> RemoteLimits:
        return self._limits or CLOSED

    def in_force(self) -> RemoteLimits:
        """What is allowed this minute: the list, or nothing once the access is closed or its time is out."""
        return self.limits() if self.open_now() else CLOSED

    def open_now(self) -> bool:
        return self._open and (self._ends is None or self._clock() < self._ends)

    def seconds_left(self) -> float | None:
        """None when there is no end, or when nothing was opened."""
        if not self._open or self._ends is None:
            return None
        return max(0.0, self._ends - self._clock())


# The process's one.
current = RemoteRules()
