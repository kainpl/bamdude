"""The first fence for a request from afar: its route is judged before anything of the route runs.

Every permission gate names the rights it asks for on its own function (``remote_needs``), so a route's answer is
read off the route: what its gates ask for, and its row in ``services/remote_access/routes.py``. A route with
neither is refused. At home the fence does nothing.

The second fence is the person: from afar their rights are already the narrower ones (``models/user.py``), and a
route that asks for a right inside its own code meets those.
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, WebSocketException, status
from starlette.requests import HTTPConnection

from backend.app.core.remote_arrival import limits_here
from backend.app.services.remote_access.groups import Need, RemoteLimits
from backend.app.services.remote_access.routes import API, LIVE_VIDEO, NEVER, row_of


@dataclass(frozen=True)
class Asks:
    """The rights a gate asks for: all of them, or any."""

    rights: tuple[str, ...]
    any_of: bool = False

    def met_by(self, limits: RemoteLimits) -> bool:
        answers = [limits.allows(right) for right in self.rights]
        return any(answers) if self.any_of else all(answers)


# An administrator's role, and the tokens and keys of programs on the farm's own network.
ONLY_AT_HOME = Asks((), any_of=True)


def asking(gate: Callable[..., Any], asks: Asks) -> Any:
    gate.remote_needs = asks
    return gate


def asked_of(dependant) -> Iterator[Asks]:
    """What the gates of a route ask for, those inside other dependencies included."""
    for inner in dependant.dependencies:
        asks = getattr(inner.call, "remote_needs", None)
        if asks is not None:
            yield asks
        yield from asked_of(inner)


def route_open(route, method: str, limits: RemoteLimits) -> bool:
    row = row_of(method, route.path)
    asked = list(asked_of(route.dependant))
    if row is NEVER or (row is None and not asked):
        return False
    if isinstance(row, Need) and not limits.meets(row):
        return False
    return all(asks.met_by(limits) for asks in asked)


FIRST_SIGN_IN_AT_HOME = "first_sign_in_at_home"


def refused_from_afar() -> HTTPException:
    return HTTPException(
        status.HTTP_403_FORBIDDEN,
        {"error": "remote_not_allowed", "message": "This is not available when BamDude is opened from afar."},
    )


def first_sign_in_at_home() -> HTTPException:
    """Somebody a directory or a provider knows and this farm does not: an account is made at home alone."""
    return HTTPException(
        status.HTTP_403_FORBIDDEN,
        {
            "error": FIRST_SIGN_IN_AT_HOME,
            "message": "Sign in at home first: BamDude makes no new account when it is opened from afar.",
        },
    )


def _pictures_only() -> HTTPException:
    return HTTPException(
        status.HTTP_403_FORBIDDEN,
        {"error": "remote_snapshot_only", "message": "From afar a camera shows pictures, not live video."},
    )


async def remote_gate(connection: HTTPConnection) -> None:
    """The application's own dependency, so it is solved before any of a route's."""
    limits = limits_here()
    if limits is None:
        return
    socket = connection.scope["type"] == "websocket"
    route = connection.scope["route"]
    if route_open(route, "WEBSOCKET" if socket else connection.scope["method"], limits):
        if route.path.removeprefix(API) in LIVE_VIDEO:
            raise _pictures_only()
        return
    if socket:
        raise WebSocketException(status.WS_1008_POLICY_VIOLATION)
    raise refused_from_afar()
