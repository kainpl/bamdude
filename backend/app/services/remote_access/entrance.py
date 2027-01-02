"""The second entrance: what comes through the tunnel arrives here, and nothing else does.

A listener of its own on ``127.0.0.1``, open only while the farm may be opened from afar. It knows that a request
came from afar because there is no other way to it, so the mark cannot be forged or forgotten; the home entrance
knows nothing of it. Cloudflare alone says who the visitor is.
"""

import asyncio
import contextlib
import logging
import socket
import sys
from collections.abc import Callable
from contextvars import ContextVar, copy_context
from ipaddress import ip_address

import uvicorn
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import PlainTextResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from backend.app.core.auth import is_api_key_token
from backend.app.core.remote_arrival import arriving_from_afar
from backend.app.i18n.api_errors import RequestLanguage, json_error
from backend.app.services.remote_access import rules
from backend.app.services.remote_access.routes import PAGE

# What a page is made of besides ``routes.PAGE``. Every other address of a page is ``index.html``.
_PAGE_FOLDERS = ("/assets/", "/img/", "/icons/", "/fonts/")
_API = "/api/"
PROBE = "/api/v1/remote/probe/"

# Who the visitor is and how they came is said by Cloudflare alone, in one header.
_VISITOR = "cf-connecting-ip"
_HEARSAY = frozenset({b"forwarded", b"x-real-ip", b"true-client-ip", _VISITOR.encode()})

_BEGUN_FINISHES = 3.0  # seconds a request already running may take once the entrance closes
_STOPPED = 5.0

_logger = logging.getLogger(__name__)
_of_the_entrance: ContextVar[bool] = ContextVar("of_the_remote_entrance", default=False)


class _NotTheFarmsWords(logging.Filter):
    """uvicorn tells of every server in the same words: «Shutting down» of this one is not the farm's."""

    def filter(self, record: logging.LogRecord) -> bool:
        return record.levelno > logging.INFO or not _of_the_entrance.get()


logging.getLogger("uvicorn.error").addFilter(_NotTheFarmsWords())


def kept_by_the_browser_alone(value: str | None) -> str:
    """A ``Cache-Control`` no shared cache may use: Cloudflare keeps a picture or an archive for hours otherwise."""
    said = [part.strip() for part in (value or "").split(",") if part.strip()]
    said = [part for part in said if part.lower() != "public" and not part.lower().startswith("s-maxage")]
    if not {"private", "no-store"} & {part.lower() for part in said}:
        said.insert(0, "private")
    return ", ".join(said)


def _visitor(headers: Headers) -> str | None:
    said = headers.getlist(_VISITOR)
    if len(said) != 1:
        return None
    with contextlib.suppress(ValueError):
        return str(ip_address(said[0].strip()))
    return None


def _has_api_key(headers: Headers) -> bool:
    scheme, _, token = headers.get("authorization", "").partition(" ")
    return "x-api-key" in headers or (scheme.lower() == "bearer" and is_api_key_token(token.strip()))


class _Door:
    def __init__(self, app: ASGIApp, host: str, probe: Callable[[str], str | None]) -> None:
        self._app = app
        self._host = host
        self._probe = probe
        self.closed = False
        self.inside: set[asyncio.Task] = set()

    def _refusal(self, scope: Scope, headers: Headers) -> Response | None:
        if self.closed or not rules.current.open_now():
            return json_error(503, {"error": "remote_closed", "message": "This farm is not open from afar now."})
        if headers.get("host", "").lower().removesuffix(":443") != self._host:
            return PlainTextResponse("Another address", 421)
        visitor = _visitor(headers)
        if visitor is None:
            return PlainTextResponse("No visitor", 400)
        if _has_api_key(headers):
            return json_error(401, {"error": "remote_people_only", "message": "API keys do not work from afar."})
        scope["client"] = (visitor, 0)
        scope["server"] = (self._host, 443)
        scope["scheme"] = "wss" if scope["type"] == "websocket" else "https"
        scope["headers"] = [
            (name, value)
            for name, value in scope["headers"]
            if name not in _HEARSAY and not name.startswith(b"x-forwarded-")
        ]
        path: str = scope["path"]
        if scope["type"] == "websocket":
            return None if path.startswith(_API) else PlainTextResponse("Not here", 404)
        if path.startswith(PROBE):
            answer = self._probe(path.removeprefix(PROBE)) if scope["method"] == "GET" else None
            return PlainTextResponse(answer or "", 200 if answer else 404, {"Cache-Control": "no-store"})
        if path.startswith(_API):
            return None
        if scope["method"] not in ("GET", "HEAD"):
            return PlainTextResponse("Not here", 405)
        if path not in PAGE and not path.startswith(_PAGE_FOLDERS):
            scope["path"], scope["raw_path"] = "/", b"/"
        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # In place: the line of the access log names the visitor too.
        refusal = self._refusal(scope, Headers(scope=scope))
        if refusal is not None:
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            else:
                await refusal(scope, receive, send)
            return

        async def answer(message: Message) -> None:
            if message["type"] == "http.response.start" and scope["path"].startswith(_API):
                headers = MutableHeaders(raw=message.setdefault("headers", []))
                headers["cache-control"] = kept_by_the_browser_alone(headers.get("cache-control"))
            await send(message)

        task = asyncio.current_task()
        self.inside.add(task)
        try:
            with arriving_from_afar():
                await self._app(scope, receive, answer)
        except asyncio.CancelledError:
            if not self.closed:
                raise
        finally:
            self.inside.discard(task)


class _Server(uvicorn.Server):
    @contextlib.contextmanager
    def capture_signals(self):
        """Ctrl+C and the service's stop are the farm's own server's."""
        yield


class RemoteEntrance:
    def __init__(self, app: ASGIApp, *, probe: Callable[[str], str | None]) -> None:
        self._app = app
        self._probe = probe
        self._door: _Door | None = None
        self._server: _Server | None = None
        self._serving: asyncio.Task | None = None

    async def open(self, host: str) -> int:
        """Take requests for ``host``; the port they are to be brought to."""
        assert self._server is None, "the entrance is open already"
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if sys.platform == "win32":
                # Without it another program of this computer could take the same port over.
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            self._door = _Door(self._app, host.lower(), self._probe)
            config = uvicorn.Config(
                RequestLanguage(self._door),
                interface="asgi3",
                lifespan="off",
                # Never ``access_log=False`` here: it would silence the farm's own log as well.
                log_config=None,
                proxy_headers=False,
                server_header=False,
                # Longer than the tunnel keeps an idle connection, so that it is never the one to close it.
                timeout_keep_alive=120,
                timeout_graceful_shutdown=int(_STOPPED),
            )
            self._server = _Server(config)
            context = copy_context()
            context.run(_of_the_entrance.set, True)
            self._serving = asyncio.create_task(
                self._server.serve(sockets=[sock]), name="remote-entrance", context=context
            )
            while not self._server.started:
                if self._serving.done():
                    self._serving.result()
                    raise RuntimeError("the entrance for the tunnel did not start")
                await asyncio.sleep(0.01)
        except BaseException:
            await self.close()
            sock.close()
            raise
        return port

    async def close(self) -> None:
        """Nobody new, every connection cut, what was begun finished or stopped: within five seconds."""
        server, serving, door = self._server, self._serving, self._door
        self._server = self._serving = self._door = None
        if server is None or serving is None or door is None:
            return
        door.closed = True
        for listener in getattr(server, "servers", ()):
            listener.close()
        # The connection first: a stream or a socket ends by itself once nobody is there, and a request that
        # changes something is not broken off in the middle.
        for connection in list(server.server_state.connections):
            connection.transport.abort()
        server.should_exit = True
        _, left = await asyncio.wait({serving}, timeout=_BEGUN_FINISHES)
        if left:
            for task in list(door.inside):
                task.cancel()
            _, left = await asyncio.wait({serving}, timeout=_STOPPED - _BEGUN_FINISHES)
        if left:
            server.force_exit = True
            serving.cancel()
            _logger.warning("The entrance for the tunnel was stopped before its last request ended")
            await asyncio.wait({serving}, timeout=1)
        if serving.done() and not serving.cancelled() and (error := serving.exception()) is not None:
            _logger.error("The entrance for the tunnel ended with an error", exc_info=error)
