"""``PUBLIC_API_PATTERNS`` opens exactly the routes it names, and nothing else.

``main.py::auth_middleware`` skips its blanket JWT gate for any request whose
path matches one of these patterns. Every route behind them still carries its
own gate — a stream token, an overlay token, a one-shot nonce, a download
token, or a plain ``RequirePermission`` — so a wide pattern never *exposed*
anything. What it did do was remove the middleware's defence in depth from
routes nobody had listed, silently:

* the entries were plain SUBSTRINGS tested with ``in path``, so ``"/timelapse"``
  (commented "the timelapse video") also opened the six write routes beside it,
  ``"/camera/stream"`` opened ``POST /printers/camera/stream-token``,
  ``"/auth/oidc/providers"`` opened the provider CRUD, and ``"/thumbnail"`` was
  satisfied by a CLIENT-NAMED tail — ``…/card-download/thumbnail.txt`` sailed
  past the middleware and was refused only by the route's own permission;
* one entry (``"/auth/2fa/send-code"``) named a route that does not exist,
  while the email-OTP sender the login page actually calls
  (``/auth/2fa/email/send``) was left outside the list, so the second factor
  could never send its code.

The patterns are now anchored regexes, one per intended route. This file is the
table of what "intended" means: ``PUBLIC_ROUTES`` below lists every route
template the whitelist is allowed to open, and the sweep fails in BOTH
directions — a route that matches and is not in the table, and a table entry
nothing matches.

Each entry also names the GATE that is left once the middleware steps aside — a
stream / overlay / camwall token dependency, a credential the handler reads out
of the path or body, or ``anonymous`` where there is deliberately none. That
column is checked too, so "this route has no gate" is always a decision on the
record rather than something to reconstruct later.

⚠️ The middleware runs BEFORE routing. There is no matched route to consult
there, only the raw path — which is why the patterns must be anchored and why
``.+`` may appear only where the ROUTE ITSELF declares ``{x:path}``.
"""

import re

import pytest
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient

from backend.app.core.remote_gate import remote_gate
from backend.app.main import PUBLIC_API_PATTERNS, app
from backend.tests.auth_helpers import mint_test_authority

# How a whitelisted route proves the caller may have what it serves. Skipping
# the middleware's blanket JWT gate is all a pattern does; this column says what
# is left standing behind it, per route:
#
# * ``stream-token`` / ``overlay-token`` / ``camwall-token`` — a scoped token in
#   the query string, checked by a route DEPENDENCY (the camera surface);
# * ``media-token`` — a signed-in user's media token in the query string, or the
#   ordinary headers, checked by a route DEPENDENCY that also applies the
#   resource's own permission and ownership rule (the pictures and videos that
#   are not the camera — audit D9 a2);
# * ``slicer-token`` / ``pre-auth`` / ``nonce`` — an unguessable credential the
#   HANDLER reads out of the path or the body: a download token for the slicer
#   protocol handlers, the login flow's pre-auth / bridge tokens, Obico's
#   one-shot frame nonce;
# * ``anonymous`` — no gate at all, and that is the decision: the bytes are
#   public to anyone who can already reach the install. Saying so here is the
#   point of the tag — a gate-less entry is otherwise indistinguishable from an
#   oversight.
#
# ``setup`` is in the vocabulary and used by no pattern: the setup-gate routes
# are whitelisted by exact path in ``PUBLIC_API_ROUTES``, not by a pattern.

#: Which dependency FACTORY each dependency gate means, by the qualified name of
#: the closure it returns. Checking the tag against this and not merely against
#: "carries some dependency" is what makes the column a claim about the code:
#: all three closures are named ``checker``, as is
#: ``require_ownership_permission``'s, so on the bare name a route that traded
#: its stream token for an ordinary permission still read as gated.
_GATE_DEPENDENCY: dict[str, tuple[str, ...]] = {
    "stream-token": ("require_camera_stream_token",),
    # A printer camera for an <img> (the token) or for a header-authenticated client such as the slicer
    # connector (addendum C4): one dependency, two doors, no fallback between them.
    "token-or-headers": ("require_camera_token_or_headers",),
    "overlay-token": ("require_overlay_token",),
    "camwall-token": ("require_camwall_token",),
    "monitor-token": ("kiosk_access",),
    # Two factories, one gate: a resource with an ownership rule takes the
    # ownership form, one without takes the permission form.
    "media-token": ("require_media_ownership_permission", "require_media_permission", "require_media_any_permission"),
    # A one-time grant in the path, spent by the dependency itself (G10 D).
    "download-grant": ("require_media_download_grant",),
}
#: Where each real factory is defined. A qualified name says what a closure is
#: CALLED; a function with no check in it, named ``require_media_permission`` in
#: some other module, has the same one. A closure's ``__module__`` is the module
#: its factory was written in, so the pair is what identifies the gate.
_AUTH_MODULE = "backend.app.core.auth"
_FACTORY_MODULE: dict[str, str] = {
    factory: _AUTH_MODULE for factories in _GATE_DEPENDENCY.values() for factory in factories
} | {"kiosk_access": "backend.app.api.routes.monitor"}
_DEPENDENCY_GATES = frozenset(_GATE_DEPENDENCY)
_HANDLER_GATES = frozenset({"slicer-token", "pre-auth", "nonce"})
_GATES = _DEPENDENCY_GATES | _HANDLER_GATES | frozenset({"anonymous", "setup"})

# Every route template ``PUBLIC_API_PATTERNS`` is meant to open — ``(gate, why)``.
# A path is listed when ANY of its methods needs the gate skipped: the
# middleware sees a path, not a method, so ``DELETE /archives/1/timelapse``
# rides in on the ``<video>`` GET beside it and is stopped by its own
# ownership permission instead. The gate describes the route the entry was
# WRITTEN for — the GET where a path carries several methods.
PUBLIC_ROUTES: dict[str, tuple[str, str]] = {
    # Images an <img src> loads, which cannot carry an Authorization header.
    # Since audit D9 a2 they take a signed-in user's MEDIA token and apply the
    # resource's own permission and ownership rule — until then most were
    # anonymous (any thumbnail, plate or timelapse to anyone who guessed an id)
    # and the rest borrowed the camera token (``camera:view``, and no owner).
    "/api/v1/archives/{archive_id}/thumbnail": ("media-token", "archive card thumbnail"),
    "/api/v1/library/files/{file_id}/thumbnail": ("media-token", "library card thumbnail"),
    "/api/v1/archives/{archive_id}/plate-thumbnail/{plate_index}": ("media-token", "per-plate thumbnail"),
    "/api/v1/library/files/{file_id}/plate-thumbnail/{plate_index}": ("media-token", "per-plate thumbnail"),
    "/api/v1/archives/{archive_id}/plate-preview": ("media-token", "plate preview, loaded like its siblings"),
    "/api/v1/archives/{archive_id}/project-image/{image_path:path}": ("media-token", "pictures inside the 3MF"),
    "/api/v1/archives/{archive_id}/qrcode": ("media-token", "QR image for the print"),
    "/api/v1/archives/{archive_id}/timelapse": ("media-token", "timelapse <video>"),
    "/api/v1/library/files/{file_id}/card-file/{zip_path:path}": ("media-token", "model-card pictures"),
    "/api/v1/library/files/{file_id}/image": ("media-token", "an image file, opened in the viewer"),
    "/api/v1/library/files/{file_id}/photos/{photo_id}/image": ("media-token", "a photo attached to a file"),
    "/api/v1/library/files/{file_id}/photos/{photo_id}/thumbnail": ("media-token", "its small copy in the gallery"),
    "/api/v1/downtime/records/{record_id}/photos/{photo_id}/image": ("media-token", "a downtime record's photo"),
    "/api/v1/downtime/records/{record_id}/photos/{photo_id}/thumbnail": ("media-token", "its small copy in the record"),
    "/api/v1/products/{product_id}/attachment-image/{filename}": ("media-token", "product gallery"),
    "/api/v1/products/{product_id}/cover-image": ("media-token", "product cover"),
    "/api/v1/product-parts/{part_id}/image": ("media-token", "a part's picture"),
    "/api/v1/products/{product_id}/files/{library_file_id}/plates/{plate_index}/objects/{identify_id}/image": (
        "media-token",
        "a plate object's picture -- the editor's gallery, the unassigned chips",
    ),
    "/api/v1/projects/{project_id}/cover-image": ("media-token", "order cover"),
    "/api/v1/printers/{printer_id}/camera-cover": ("media-token", "current job's cover – a picture, not the camera"),
    "/api/v1/makerworld/imports/{library_file_id}/cover": ("media-token", "MakerWorld import cover"),
    "/api/v1/makerworld/imports/{library_file_id}/cover-variant": ("media-token", "MakerWorld variant cover"),
    "/api/v1/makerworld/thumbnail": ("media-token", "MakerWorld CDN proxy for <img>, SSRF-allowlisted upstream"),
    "/api/v1/model-sources/manyfold/models/{model_id}/preview": (
        "media-token",
        "a Manyfold model's preview for <img>, fetched by model id from the configured instance only",
    ),
    "/api/v1/drukarmy/pictures/{key}": (
        "media-token",
        "a DrukArmy request's picture for <img>, fetched by a key an answer gave, never by an address",
    ),
    "/api/v1/drukarmy/photos/{photo_id}": ("media-token", "a photo of what was printed for an order"),
    "/api/v1/archives/{archive_id}/photos/{filename}": (
        "media-token",
        "an archive's photos for <img>, like its other pictures (owner, 2026-11-17)",
    ),
    # Anonymous by decision (owner, 2026-11-17): a notification links a camera
    # frame for services and people without a session. What is served is a copy
    # with an unguessable name that lives three days — never the archive's photo.
    "/api/v1/media-downloads/{grant}/{filename}": (
        "download-grant",
        "a browser's native download of a prepared job: a navigation carries no header; the grant is one use",
    ),
    "/api/v1/archives/export/dl/{grant}/{filename}": (
        "download-grant",
        "a browser's native download of an archive export: a navigation carries no header; "
        "the grant is one use and bound to the export's parameters",
    ),
    "/api/v1/inventory/spools/export/dl/{grant}/{filename}": (
        "download-grant",
        "a browser's native download of a spool export: a navigation carries no header; "
        "the grant is one use and bound to the export's parameters",
    ),
    "/api/v1/notifications/photos/{filename}": (
        "anonymous",
        "a notification's short-lived photo copy; the 192-bit file name is the credential",
    ),
    # Truly public: the login page draws the OIDC button before anyone is
    # signed in, and a link's favicon is the site's own public icon.
    "/api/v1/external-links/{link_id}/icon": ("anonymous", "external-link favicon"),
    "/api/v1/auth/oidc/providers/{provider_id}/icon": ("anonymous", "OIDC button icon on the login page"),
    # Camera surface — long-lived scoped tokens in the URL, no session.
    "/api/v1/printers/{printer_id}/camera/stream": ("token-or-headers", "MJPEG stream"),
    "/api/v1/printers/{printer_id}/camera/snapshot": ("token-or-headers", "snapshot"),
    # A standalone camera — one that belongs to no printer — serves the same two
    # things through its own routes, behind the same two doors. Its CRUD is
    # settings work and is deliberately absent from this table.
    "/api/v1/cameras/{camera_id}/stream": ("token-or-headers", "standalone camera MJPEG stream"),
    "/api/v1/cameras/{camera_id}/snapshot": ("token-or-headers", "standalone camera snapshot"),
    "/api/v1/printers/{printer_id}/camera/plate-detection/references/{index}/thumbnail": (
        "token-or-headers",
        "calibration reference picture",
    ),
    "/api/v1/printers/{printer_id}/overlay-status": ("overlay-token", "OBS overlay feed"),
    # The one picture a long-lived token opens (owner, 2026-11-15): the installation's logo the overlay
    # draws — branding, not a user's resource, and OBS opens the overlay without a session.
    "/api/v1/overlay-branding/logo": ("overlay-token", "the installation's logo the overlay draws"),
    "/api/v1/camwall/printers": ("camwall-token", "kiosk wall feed"),
    "/api/v1/camwall/cameras": ("camwall-token", "kiosk wall feed, the cameras beside the printers"),
    "/api/v1/monitor/kiosk/snapshot": ("monitor-token", "read-only fleet projection via scoped Bearer"),
    "/api/v1/monitor/kiosk/forecast": ("monitor-token", "aggregate queue forecast via scoped Bearer"),
    # Token-in-the-path downloads for slicer protocol handlers.
    "/api/v1/archives/{archive_id}/dl/{token}/{filename}": ("slicer-token", "bambustudioopen:// download"),
    # The source 3MF beside it: a segment of its own, and so a pattern of its own
    # — without one, "Open source 3MF in slicer" was 401 on every install.
    "/api/v1/archives/{archive_id}/source-dl/{token}/{filename}": (
        "slicer-token",
        "bambustudioopen:// download of the source 3MF",
    ),
    "/api/v1/library/files/{file_id}/dl/{token}/{filename}": ("slicer-token", "orcaslicer:// download"),
    # The Obico ML service fetches a frame by one-shot nonce.
    "/api/v1/obico/cached-frame/{nonce}": ("nonce", "Obico frame by 32-byte single-use nonce"),
    # Login-flow routes the browser calls before it has a JWT.
    "/api/v1/auth/2fa/verify": ("pre-auth", "second factor trades a pre-auth token for a JWT"),
    "/api/v1/auth/2fa/email/send": ("pre-auth", "email OTP sender, pre-auth token only"),
    "/api/v1/auth/oidc/providers": ("anonymous", "the login page lists enabled providers"),
    "/api/v1/auth/oidc/authorize/{provider_id}": ("anonymous", "starts the PKCE flow, before any credential"),
    "/api/v1/auth/oidc/callback": ("pre-auth", "lands from the identity provider, bound by state + nonce"),
    "/api/v1/auth/oidc/exchange": ("pre-auth", "swaps the bridge token for a JWT"),
}

_PARAM = re.compile(r"\{([^}]+)\}")


def _fills(route: APIRoute, *, hostile: bool) -> list[str]:
    """Every shape of this template the middleware could see, as concrete paths.

    Each parameter is substituted TWICE — once as digits, once as a word — and
    the caller unions what the two match. Reading the handler's annotation to
    decide which shape a parameter takes was a second model of the router living
    in this file: ``\\d+`` in a pattern is a claim about what the MIDDLEWARE
    sees, and the middleware sees whatever the client sent, whatever the handler
    is annotated with. Both shapes, unioned, is the honest question.

    ``hostile`` fills every client-controlled segment with a word the old
    substring whitelist reacted to. The matched set must not change: that is
    the ``card-download/thumbnail.txt`` bug, asked of every route at once.
    """
    word = "thumbnail" if hostile else "name.png"
    tail = "x/thumbnail/cover-image" if hostile else "nested/name.png"

    def sub(as_digits: bool):
        def _one(m: re.Match[str]) -> str:
            if m.group(1).endswith(":path"):
                return tail
            return "7" if as_digits else word

        return _one

    return [_PARAM.sub(sub(True), route.path), _PARAM.sub(sub(False), route.path)]


def _matching(route: APIRoute, *, hostile: bool) -> list[str]:
    """Patterns that open this route in ANY of the shapes a client could send."""
    hits: list[str] = []
    for path in _fills(route, hostile=hostile):
        for pattern in PUBLIC_API_PATTERNS:
            # ``fullmatch``, the same call the middleware makes. Asking with
            # ``match`` would be asking a weaker question than production does.
            if pattern.fullmatch(path) and pattern.pattern not in hits:
                hits.append(pattern.pattern)
    return hits


def _intended(path: str) -> APIRoute:
    """The route an entry was written for: the GET, or the only method there is.

    A whitelisted path often carries writes too (``DELETE`` on a timelapse, the
    cover upload beside the cover GET) — they ride in because the middleware
    sees a path and not a method, and are stopped by their own permission. The
    gate tag describes the read the entry exists for.
    """
    here = [r for r in _api_routes() if r.path == path]
    assert here, f"the table lists a route that is not registered: {path}"
    return next((r for r in here if "GET" in r.methods), here[0])


def _gate_dependencies(route: APIRoute) -> list[str]:
    """Sub-dependencies that could BE a gate — ``get_db`` is plumbing, not one.

    ⚠️ "has at least one dependency" is not the question: every handler that
    touches the database has ``get_db``, so the naive count says every route is
    gated. What distinguishes them is a dependency that is not the session.

    ⚠️ ``__qualname__``, not ``__name__``. All three token dependencies are
    closures returned by a factory and every one of them is called ``checker``
    — and so is ``require_ownership_permission``'s. On the bare name a
    stream-token gate and an ordinary permission gate are the same string, so
    swapping one for the other on a whitelisted route left this file happy: the
    entry still said "stream-token", the route no longer had one, and the
    middleware had already stepped aside. The qualified name carries the
    factory (``require_camera_stream_token.<locals>.checker``), which is what
    :data:`_GATE_DEPENDENCY` matches the tag against.
    """
    names = []
    for dependency in route.dependant.dependencies:
        # The application's own, on every route alike: it refuses what is closed from afar and never lets anybody in.
        if dependency.call is remote_gate:
            continue
        name = _call_name(dependency.call)
        # Both own the same request DB; get_auth_db only maps storage outages
        # and never authenticates a caller or grants access to the route.
        if name.split(".")[0] not in {"get_db", "get_auth_db"}:
            names.append(name)
    return names


def _call_name(call) -> str:
    return getattr(call, "__qualname__", None) or getattr(call, "__name__", None) or type(call).__name__


def _is_factory_gate(call, factories: tuple[str, ...]) -> bool:
    """This callable came out of one of the named factories — the real one, in its own module."""
    factory = _call_name(call).split(".")[0]
    return factory in factories and getattr(call, "__module__", None) == _FACTORY_MODULE[factory]


def require_media_permission(*permissions):
    """An impostor for the regression below: the real factory's name, this module, no check."""

    async def checker():
        return None

    return checker


def _reachable_dependencies(dependant) -> list:
    """Every dependency FastAPI solves for this route, at any depth, as its ``Dependant``.

    A route may take its gate through a wrapper of its own — the archive
    pictures do (``_archive_media_read``: the media gate, then a note for the
    live proof that print history is not printer-scoped). FastAPI solves a
    wrapper's sub-dependencies before it calls the wrapper, and a gate that
    refuses there ends the request, so a gate at any depth of this tree is a
    gate of the route.

    ⚠️ The wrapper's NAME proves nothing and is never accepted: what is matched
    is the factory closure found inside it. A wrapper that loses its
    ``Depends(...)``, or trades the media gate for an ordinary permission, has
    no such closure in its tree and fails exactly as a bare route would.
    """
    found = []
    for dependency in dependant.dependencies:
        found.append(dependency)
        found.extend(_reachable_dependencies(dependency))
    return found


def _gate_problem(route: APIRoute, gate: str, label: str) -> str | None:
    """Why this route does not carry the gate its entry names — ``None`` when it does."""
    deps = _gate_dependencies(route)
    if gate in _DEPENDENCY_GATES:
        factories = _GATE_DEPENDENCY[gate]
        if any(_is_factory_gate(d.call, factories) for d in _reachable_dependencies(route.dependant)):
            return None
        return f"{label}: tagged {gate}, so it must carry one of {factories} – it carries {deps or 'no gate'}"
    if deps:
        return f"{label}: tagged {gate}, but {deps} now gates it – retag the entry"
    return None


def _api_routes() -> list[APIRoute]:
    return [r for r in app.routes if isinstance(r, APIRoute) and r.path.startswith("/api/")]


def test_every_pattern_is_anchored_at_both_ends():
    """``^`` says the start is anchored to the reader; ``$`` stops a
    client-named tail from widening the match.

    ⚠️ ``$`` alone is not the whole anchor: it also matches immediately before a
    final newline, and the ASGI path is percent-decoded, so ``…/thumbnail%0A``
    reaches the middleware as a path ending in a real newline. That is why the
    middleware and :func:`_matching` both call ``fullmatch`` — the anchors here
    are the readable half of the rule, the call is the enforcing half.
    """
    for pattern in PUBLIC_API_PATTERNS:
        assert pattern.pattern.startswith("^"), pattern.pattern
        assert pattern.pattern.endswith("$"), pattern.pattern


def test_a_trailing_newline_does_not_ride_in_on_the_dollar_anchor():
    """The decoded path of ``GET …/thumbnail%0A`` must not be whitelisted."""
    decoded = "/api/v1/archives/7/thumbnail" + chr(10)
    opened = [p.pattern for p in PUBLIC_API_PATTERNS if p.fullmatch(decoded)]
    assert not opened, f"a trailing newline still opens: {opened}"
    # ...and the same path WITH the newline is exactly what ``match`` would have let in.
    assert [p.pattern for p in PUBLIC_API_PATTERNS if p.match(decoded)], (
        "the fixture no longer demonstrates the hole ``fullmatch`` closes"
    )


@pytest.mark.parametrize("hostile", [False, True], ids=["ordinary", "hostile-segments"])
def test_the_whitelist_opens_exactly_the_routes_in_the_table(hostile):
    opened: set[str] = set()
    unexpected: dict[str, list[str]] = {}
    for route in _api_routes():
        hits = _matching(route, hostile=hostile)
        if hits:
            opened.add(route.path)
            if route.path not in PUBLIC_ROUTES:
                unexpected[route.path] = hits

    missing = sorted(set(PUBLIC_ROUTES) - opened)
    assert not unexpected, f"patterns open routes the table does not list: {unexpected}"
    assert not missing, f"table lists routes no pattern opens: {missing}"


def test_every_listed_route_carries_the_gate_its_entry_names():
    """The table's second column is a claim about the code, so it is checked.

    A whitelisted route with no gate of its own is only acceptable when it is
    MEANT to be anonymous — and then the entry says ``anonymous``. This fails in
    both directions: a token dependency appearing on a route tagged anonymous is
    as much a drift as one disappearing from a route tagged ``stream-token``.
    The handler-gated tags (a download token, a pre-auth token, a nonce) are the
    routes whose credential is not a dependency at all; they must carry none, or
    the tag is describing the wrong thing.
    """
    for path, (gate, why) in PUBLIC_ROUTES.items():
        assert gate in _GATES, f"{path}: unknown gate {gate!r}"
        problem = _gate_problem(_intended(path), gate, f"{path} ({why})")
        assert problem is None, problem


def _probe_route(dependency) -> APIRoute:
    """A route of a throwaway app that takes ``dependency`` — what the guard would be shown."""
    from fastapi import Depends, FastAPI

    probe = FastAPI()

    @probe.get("/probe")
    async def handler(auth=Depends(dependency)):
        return None

    return next(r for r in probe.routes if isinstance(r, APIRoute))


def _wrapping(dependency):
    from fastapi import Depends

    async def wrapper(auth=Depends(dependency)):
        return auth

    return wrapper


def test_every_gate_factory_the_table_names_is_where_the_guard_looks_for_it():
    """``_FACTORY_MODULE`` is a claim too: a factory that moved would make every entry fail obscurely."""
    import importlib

    for factory, module in _FACTORY_MODULE.items():
        assert callable(getattr(importlib.import_module(module), factory, None)), f"{factory} is not in {module}"


def test_a_gate_inside_a_wrapper_counts_only_while_the_real_factory_is_in_it():
    """The guard looks through a wrapper dependency, and only for the gate itself.

    The archive pictures take their media gate through ``_archive_media_read``.
    Reading only a route's direct dependencies called that "no gate"; accepting
    the wrapper by name would call anything "a gate". Each wrapper below is one
    way the protection could be lost while the route still names a wrapper.
    """
    from fastapi import Depends

    from backend.app.core.auth import require_media_ownership_permission, require_ownership_permission
    from backend.app.core.permissions import Permission

    media = require_media_ownership_permission(Permission.ARCHIVES_READ_ALL, Permission.ARCHIVES_READ_OWN)
    headers_only = require_ownership_permission(Permission.ARCHIVES_READ_ALL, Permission.ARCHIVES_READ_OWN)

    async def wrapped(auth=Depends(media)):
        return auth

    async def wrapped_twice(auth=Depends(wrapped)):
        return auth

    async def emptied():
        # The Depends is gone; calling the factory in the body gates nothing.
        require_media_ownership_permission(Permission.ARCHIVES_READ_ALL, Permission.ARCHIVES_READ_OWN)

    async def traded(auth=Depends(headers_only)):
        return auth

    # Named like the real gate's wrapper: a name is not a gate.
    async def _archive_media_read():
        return None

    assert _gate_problem(_probe_route(media), "media-token", "direct") is None
    assert _gate_problem(_probe_route(wrapped), "media-token", "wrapped") is None
    assert _gate_problem(_probe_route(wrapped_twice), "media-token", "wrapped twice") is None

    for name, lost in (("emptied", emptied), ("traded", traded), ("name only", _archive_media_read)):
        problem = _gate_problem(_probe_route(lost), "media-token", name)
        assert problem is not None and "must carry one of" in problem, f"{name}: the guard accepted a lost gate"

    # The real factory's name on a function from another module is not the factory.
    impostor = require_media_permission(Permission.ARCHIVES_READ_ALL)
    assert impostor.__qualname__.split(".")[0] in _GATE_DEPENDENCY["media-token"], "the impostor lost its disguise"
    for name, lost in (("impostor", impostor), ("wrapped impostor", _wrapping(impostor))):
        problem = _gate_problem(_probe_route(lost), "media-token", name)
        assert problem is not None and "must carry one of" in problem, f"{name}: a namesake passed for the gate"

    # A wrapper holding a token gate is still a gate on a route tagged as having none.
    assert "now gates it" in _gate_problem(_probe_route(wrapped), "anonymous", "anonymous")
    # ...and one gate is not another: the media gate does not satisfy a stream-token entry.
    assert _gate_problem(_probe_route(wrapped), "stream-token", "stream") is not None


def test_the_archive_media_wrapper_holds_the_archive_ownership_gate():
    """What ``_archive_media_read`` is trusted for, read off the routes that use it.

    Every archive picture and the timelapse video take the wrapper; inside it
    must sit the media OWNERSHIP gate for the two archive read permissions —
    the pair that lets an owner see their own print and nobody else's. A
    wrapper re-pointed at another permission pair would still "carry a media
    gate"; this is the test that says which one.
    """
    import inspect

    from backend.app.core.permissions import Permission

    checked = []
    for route in _api_routes():
        for dependency in route.dependant.dependencies:
            if _call_name(dependency.call) != "_archive_media_read":
                continue
            gates = [
                d.call
                for d in _reachable_dependencies(dependency)
                if _is_factory_gate(d.call, ("require_media_ownership_permission",))
            ]
            assert len(gates) == 1, f"{route.path}: the wrapper holds {len(gates)} media ownership gates"
            bound = inspect.getclosurevars(gates[0]).nonlocals
            assert (bound["all_perm"], bound["own_perm"]) == (
                Permission.ARCHIVES_READ_ALL.value,
                Permission.ARCHIVES_READ_OWN.value,
            ), f"{route.path}: the wrapper's gate asks {bound['all_perm']} / {bound['own_perm']}"
            checked.append(route.path)

    assert "/api/v1/archives/{archive_id}/thumbnail" in checked
    assert "/api/v1/archives/{archive_id}/timelapse" in checked


def test_every_pattern_earns_its_place():
    """A pattern matching no route at all is rot — that is how
    ``"/auth/2fa/send-code"`` survived beside the route actually called."""
    live = {path for r in _api_routes() for hostile in (False, True) for path in _fills(r, hostile=hostile)}
    dead = [p.pattern for p in PUBLIC_API_PATTERNS if not any(p.fullmatch(path) for path in live)]
    assert not dead, f"patterns matching no registered route: {dead}"


@pytest.mark.asyncio
async def test_a_whitelisted_word_in_a_client_named_tail_no_longer_opens_the_gate(async_client):
    """``card-download`` serves a member of a 3MF by a path the CLIENT names.

    A member called ``thumbnail.txt`` used to satisfy the ``"/thumbnail"``
    substring, so the request reached the route and was refused there instead.

    ⚠️ The status code alone cannot tell the two layers apart: the route's own
    ``require_ownership_permission`` answers 401 with the SAME body and the same
    ``WWW-Authenticate`` header the middleware uses. What CAN be observed is a
    path carrying the same word that reaches no route at all — the substring
    whitelist handed it to the router, which answered 404 to a caller holding
    nothing.
    """
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as anonymous:
        tail = await anonymous.get("/api/v1/library/files/1/card-download/thumbnail.txt")
        no_such_route = await anonymous.get("/api/v1/archives/1/thumbnail/not-a-route")

    assert tail.status_code == 401
    assert tail.json() == {"detail": "Authentication required"}
    assert tail.headers.get("WWW-Authenticate") == "Bearer"
    assert no_such_route.status_code == 401, "the router answered this one before any gate did"


@pytest.mark.asyncio
async def test_the_discovery_scan_is_not_a_cover(async_client):
    """ "dis-COVER" — the near miss that names the whole class.

    ``"/cover"`` did NOT reach this path, by the one character of luck that is
    the entry's leading slash: ``/smart-plugs/discover/scan`` has no ``/cover``
    in it. Drop that slash, or add a ``"cover"`` entry for some future route,
    and a substring whitelist opens the plug scanner. Pinned here so the
    anchored form is what a later reader copies.
    """
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as anonymous:
        refused = await anonymous.post("/api/v1/smart-plugs/discover/scan")
        wrong_method = await anonymous.get("/api/v1/smart-plugs/discover/scan")

    assert refused.status_code == 401
    assert refused.json() == {"detail": "Authentication required"}
    assert wrong_method.status_code == 401, "405 would mean the router saw an unauthenticated request"


@pytest.mark.asyncio
async def test_the_email_otp_sender_reaches_its_own_pre_auth_gate(async_client):
    """The login page calls this with a pre-auth token and no session.

    The substring list named ``"/auth/2fa/send-code"`` — a route that has never
    existed — so the middleware answered 401 to the sender the client actually
    calls and email as a second factor could never deliver its code. Here the
    two layers ARE distinguishable: the route rejects a bad pre-auth token in
    its own words.
    """
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as anonymous:
        refused = await anonymous.post("/api/v1/auth/2fa/email/send", json={"pre_auth_token": "not-a-real-token"})

    assert refused.status_code == 401
    assert refused.json() == {"detail": "Invalid or expired pre-auth token"}


@pytest.mark.asyncio
async def test_the_printer_cover_lives_on_its_own_segment_and_takes_a_media_token(
    async_client, printer_factory, monkeypatch
):
    """The route used to be ``/printers/{id}/cover``, whitelisted as the bare
    substring ``"/cover"``. It now has a segment no other route shares, so the
    pattern can be anchored to it. Its credential is the media token — the
    job's picture is not the camera, and the camera token opens it no more
    (audit D9 a2)."""
    from backend.app.api.routes import printers as printer_routes
    from backend.app.core.auth import create_camera_stream_token, create_media_token
    from backend.app.services.bambu_mqtt import PrinterState

    printer = await printer_factory(name="Cover", serial_number="COVER0001")
    state = PrinterState(connected=True, state="RUNNING", subtask_name="job")
    monkeypatch.setattr(printer_routes.printer_manager, "get_status", lambda pid: state)
    monkeypatch.setitem(printer_routes._cover_cache, printer.id, {("job", "default"): b"\x89PNG-cover"})

    url = f"/api/v1/printers/{printer.id}/camera-cover"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as anonymous:
        assert (await anonymous.get(url)).status_code == 401, "no token is still no entry"
        camera = await anonymous.get(
            url, params={"token": await create_camera_stream_token(authority=await mint_test_authority())}
        )
        assert camera.status_code == 401, "the camera token is for the camera"
        served = await anonymous.get(
            url, params={"token": await create_media_token(authority=await mint_test_authority(username="test_admin"))}
        )

    assert served.status_code == 200, served.text
    assert served.content == b"\x89PNG-cover"


@pytest.mark.asyncio
async def test_a_retention_cleaned_cover_serves_the_png_and_refuses_the_top_view(
    async_client, printer_factory, db_session, tmp_path, monkeypatch
):
    """Beside the test above because this is the only file that drives the route.

    A *cleaned* archive — retention deleted the 3MF and blanked ``file_path``,
    keeping the extracted PNG, which ``find_archive_for_sd_file`` accepts as an
    answer since 2026-09-12. The angled cover is that PNG. ``?view=top``
    (``SkipObjectsModal``) may NOT be answered with a ¾ render, so it falls
    through to the 3MF branch, where there is no 3MF — and must refuse with the
    404 the UI already handles. ⚠️ ``base_dir / ""`` IS ``base_dir``, a
    directory that ``exists()``, so an existence check let ``zipfile`` open a
    directory and answered 500.
    """
    from backend.app.api.routes import printers as printer_routes
    from backend.app.core.auth import create_media_token
    from backend.app.core.config import settings
    from backend.app.models.archive import PrintArchive
    from backend.app.services.bambu_mqtt import PrinterState

    monkeypatch.setattr(settings, "base_dir", tmp_path)
    png = tmp_path / "archive/1/cleaned/job.png"
    png.parent.mkdir(parents=True)
    png.write_bytes(b"\x89PNG-cleaned")

    printer = await printer_factory(name="Cleaned", serial_number="COVER0002")
    db_session.add(
        PrintArchive(
            printer_id=printer.id,
            filename="job.3mf",
            file_path="",  # retention deleted the 3MF and blanked the path
            thumbnail_path="archive/1/cleaned/job.png",  # the PNG it deliberately kept
            file_size=7,
            print_name="job",
            source_content_hash="b" * 64,
        )
    )
    await db_session.commit()

    state = PrinterState(connected=True, state="RUNNING", subtask_name="job")
    monkeypatch.setattr(printer_routes.printer_manager, "get_status", lambda pid: state)
    # The route caches what it serves; keep that out of the next test's way.
    monkeypatch.setitem(printer_routes._cover_cache, printer.id, {})

    url = f"/api/v1/printers/{printer.id}/camera-cover"
    token = await create_media_token(authority=await mint_test_authority(username="test_admin"))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as anonymous:
        top = await anonymous.get(url, params={"token": token, "view": "top"})
        angled = await anonymous.get(url, params={"token": token})

    assert top.status_code == 404, f"a cleaned row on ?view=top must refuse, not fail: {top.text}"
    assert angled.status_code == 200, angled.text
    assert angled.content == b"\x89PNG-cleaned"
