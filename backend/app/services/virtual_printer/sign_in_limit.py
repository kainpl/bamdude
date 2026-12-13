"""Failed virtual-printer sign-ins per source address -- one count for the whole process.

A slicer signs in to a virtual printer over MQTT and FTP with an access code. Personal access
codes (``user_codes``) mean more codes that work, and the same personal code works on every
virtual printer its person may send to. Upstream keeps a count per server, so several virtual
printers and two protocols multiplied the guesses an address could make at those codes; here
every FTP and MQTT server of every virtual printer counts against :data:`SIGN_IN_LIMIT`.

The rules (upstream #1430):

* An attempt is counted BEFORE the code is checked (:meth:`SignInLimiter.admit`): sign-ins in
  parallel cannot all pass the limit first.
* A sign-in that then succeeds takes back that one attempt (:meth:`SignInLimiter.release`), not
  the failures before it: otherwise a person with a code of their own could guess other people's
  codes four at a time between their own sign-ins.

The camera bridge runs in the camera worker, another process, and keeps a limiter of its own.
"""

from __future__ import annotations

import time

MAX_ATTEMPTS = 5
WINDOW_SECONDS = 60.0


class SignInLimiter:
    """Sign-in attempts per source address within a sliding window."""

    def __init__(self, max_attempts: int = MAX_ATTEMPTS, window_seconds: float = WINDOW_SECONDS):
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self._attempts: dict[str, list[float]] = {}

    def _recent(self, source_ip: str) -> list[float]:
        cutoff = time.monotonic() - self.window_seconds
        recent = [t for t in self._attempts.get(source_ip, ()) if t >= cutoff]
        if recent:
            self._attempts[source_ip] = recent
        else:
            # Pruned, so the map cannot grow with every address that ever tried.
            self._attempts.pop(source_ip, None)
        return recent

    def is_limited(self, source_ip: str) -> bool:
        return len(self._recent(source_ip)) >= self.max_attempts

    def admit(self, source_ip: str) -> bool:
        """Count an attempt from ``source_ip``; False (nothing counted) when it is over the limit.

        Synchronous, so the check and the count happen in one step of the event loop.
        """
        if len(self._recent(source_ip)) >= self.max_attempts:
            return False
        self._attempts.setdefault(source_ip, []).append(time.monotonic())
        return True

    def release(self, source_ip: str) -> None:
        """Take back the one attempt counted ahead of a sign-in that succeeded."""
        attempts = self._attempts.get(source_ip)
        if attempts:
            attempts.pop()
            if not attempts:
                self._attempts.pop(source_ip, None)

    def clear(self) -> None:
        self._attempts.clear()


#: Every virtual printer's FTP and MQTT server counts here.
SIGN_IN_LIMIT = SignInLimiter()
