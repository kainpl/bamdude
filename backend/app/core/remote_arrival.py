"""Whether what is being done now was asked for from afar.

The entrance for the tunnel marks every request and socket it takes; what the request calls, and the helpers it
waits for, see the mark. The mark ends with the request: a server or a loop that a request from afar happened
to start goes on as any other.
"""

from contextlib import contextmanager
from contextvars import ContextVar

from backend.app.services.remote_access import rules
from backend.app.services.remote_access.groups import RemoteLimits


class _Arrival:
    __slots__ = ("over",)

    def __init__(self) -> None:
        self.over = False


_from_afar: ContextVar[_Arrival | None] = ContextVar("from_afar", default=None)


@contextmanager
def arriving_from_afar():
    arrival = _Arrival()
    token = _from_afar.set(arrival)
    try:
        yield
    finally:
        arrival.over = True
        _from_afar.reset(token)


def arrived_remote() -> bool:
    arrival = _from_afar.get()
    return arrival is not None and not arrival.over


def limits_here() -> RemoteLimits | None:
    """What is left of a person's rights in this request: None at home."""
    return rules.current.in_force() if arrived_remote() else None
