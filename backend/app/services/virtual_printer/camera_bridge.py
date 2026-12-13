"""The slicer's camera view through a virtual printer, signed in for it (N37, upstream 3711fa42a).

A slicer bound to a virtual printer opens the camera on the virtual printer's address. A plain
pass-through to the real printer works only with the printer's own access code: the printer
checks the code itself, so a slicer signed in with the virtual printer's code or a personal
access code was refused there.

This bridge runs in the camera worker (cameras are worker-only). It ends the slicer's TLS with
the virtual printer's certificate (the one the slicer already trusts for MQTT and FTP), opens
its own TLS connection to the printer, and passes the printer's own code on when the slicer's
code is one it accepts:

* RTSPS (port 322, X1/X2/H2/P2S): the printer asks for Digest auth, so the code never crosses
  the wire, only a hash of it. Each ``Authorization`` header is checked against the accepted
  codes and, on a match, its hash is computed anew with the printer's code and the header
  written again from the parameters checked, so the printer reads no other response (review
  r4). Nonce and URI stay the slicer's.
* Chamber image (port 6000, A1/P1): the code is in plain text in the first 80 bytes; it is
  checked and replaced by the printer's.

The accepted codes -- the virtual printer's, the printer's own, and the personal codes of the
people who may watch this printer now -- come from the main process (``user_codes.camera_codes``)
with the lease, and again every 30 seconds while the lease lives (:meth:`CameraBridge.set_codes`).
A view signed in with a code the new list no longer holds is ended then.
A sign-in the bridge does not accept is never passed on: it counts against the worker's own
sign-in limit and ends the connection. Otherwise the camera would be a way to guess codes, the
printer's own among them, with no limit.

That holds only if no sign-in reaches the printer in bytes the bridge did not judge, and where
a server cuts the stream into requests is not the bridge's to know. live555 reads a
``Content-Length`` only from a request it can parse, and honours one written inside a ``$``
frame, so a request body or part of a frame becomes a request of its own (review r3); it also
takes RTSP-over-HTTP tunnelling on its RTSP port, whose requests are Base64 that no scan can
read. So the guarantee rests on what the bytes say, not on where a server cuts them. Of all it
passes on, the bridge lets the word "authorization" through only in a request head it judged,
with the Digest it re-signed written again from what it judged, and "x-sessioncookie" never: the header a tunnel's two connections are bound by, in plain text,
without which no tunnel opens. Each word is looked for together with the bytes before it, so
one split between two pieces is seen, and either ends the connection as a failed sign-in.
The bridge also frames only an RTSP request whose head it reads one way
(:func:`request_body_length`) and passes a ``$`` frame only with no CRLF CRLF in it: a first
fence for a server that reads the stream as the bridge does, not the proof.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import re
import ssl
import struct
from dataclasses import dataclass, field
from pathlib import Path

from backend.app.services.virtual_printer.sign_in_limit import SignInLimiter

logger = logging.getLogger(__name__)

RTSP = "rtsp"
CHAMBER = "chamber"
PROTOCOLS = (RTSP, CHAMBER)

# Chamber image sign-in: magic, command, padding, user (32), code (32).
_CHAMBER_AUTH = struct.Struct("<II8s32s32s")
_CHAMBER_MAGIC = 0x40
_CHAMBER_COMMAND = 0x3000

# A Digest value as clients write it: the scheme, then RFC 2617 parameters joined by commas, each
# a name, "=", and a token or a quoted string of RFC 7230 qdtext with no backslash: no quote, no
# control byte but a tab. A NUL ends the C string live555 reads, and before 2019.02.27 live555
# jumped past one into bytes the bridge never judged (found after review r6).
_DIGEST_SCHEME = re.compile(r"[ \t]*digest[ \t]+", re.IGNORECASE)
_DIGEST_ITEM = re.compile(
    r'[ \t]*([A-Za-z][A-Za-z0-9_-]*)[ \t]*=[ \t]*(?:"([\t \x21\x23-\x5b\x5d-\x7e\x80-\xff]*)"|([!#$%&\'*+.^_`|~0-9A-Za-z-]+))[ \t]*'
)
_MAX_RTSP_BODY = 1 << 20
# A client's request methods (RFC 2326). Anything else -- an HTTP GET or POST opening a tunnel,
# a line of Base64 -- is no RTSP request.
_RTSP_METHODS = frozenset(
    {
        b"ANNOUNCE",
        b"DESCRIBE",
        b"GET_PARAMETER",
        b"OPTIONS",
        b"PAUSE",
        b"PLAY",
        b"RECORD",
        b"SETUP",
        b"SET_PARAMETER",
        b"TEARDOWN",
    }
)
# Where a server reading the stream as text ends a message, and starts the next.
_MESSAGE_END = b"\r\n\r\n"
_AUTH_WORD = b"authorization"
# RTSP-over-HTTP tunnelling (live555, QuickTime) binds its GET and POST connections by this
# header, in plain text; no server opens a tunnel without it.
_TUNNEL_WORD = b"x-sessioncookie"
# The bytes kept from one piece of the stream to the next, so a word split between them is seen.
_CARRY = max(len(_AUTH_WORD), len(_TUNNEL_WORD)) - 1

FIRST_BYTES_TIMEOUT = 15.0
PRINTER_CONNECT_TIMEOUT = 10.0

#: The camera worker's own count of failed camera sign-ins (5 a minute per address): the
#: worker is another process, so it cannot share the main process's ``SIGN_IN_LIMIT``.
CAMERA_SIGN_IN_LIMIT = SignInLimiter()


@dataclass(frozen=True)
class AcceptedCode:
    """A code the camera accepts, and the person whose personal code it is (None for a shared one)."""

    code: str = field(repr=False)
    user_id: int | None = None


def _digest_items(value: str) -> list[tuple[str, str]] | None:
    """A ``Digest ...`` Authorization value's parameters in order: (name in lower case, value).

    None for another scheme, a name given twice in any case, a control byte other than a tab in a
    quoted value, or anything that is not exactly a list of parameters joined by commas. A server
    may read such a value otherwise -- live555 compares names in their own case and keeps the
    last, stops at a separator it does not know, and before 2019.02.27 read on past a NUL -- so
    the bridge would judge one response while the printer reads another (review r4).
    It is refused, not guessed.
    """
    scheme = _DIGEST_SCHEME.match(value)
    if scheme is None:
        return None
    items: list[tuple[str, str]] = []
    position = scheme.end()
    while True:
        item = _DIGEST_ITEM.match(value, position)
        if item is None:
            return None
        name = item.group(1).lower()
        if any(name == seen for seen, _ in items):
            return None
        items.append((name, item.group(2) if item.group(2) is not None else item.group(3)))
        position = item.end()
        if position == len(value):
            return items
        if value[position] != ",":
            return None
        position += 1


def parse_digest(value: str) -> dict[str, str] | None:
    """The parameters of a ``Digest ...`` Authorization value, or None (see :func:`_digest_items`)."""
    items = _digest_items(value)
    return None if items is None else dict(items)


def digest_response(params: dict[str, str], method: str, password: str) -> str | None:
    """The Digest ``response`` (RFC 2617, MD5) for ``params`` signed with ``password``.

    None when a field it needs is missing or the algorithm is not MD5.
    """
    if params.get("algorithm", "MD5").upper() != "MD5":
        return None
    try:
        username, realm, nonce, uri = params["username"], params["realm"], params["nonce"], params["uri"]
    except KeyError:
        return None

    def md5(text: str) -> str:
        return hashlib.md5(text.encode("latin-1"), usedforsecurity=False).hexdigest()

    ha1 = md5(f"{username}:{realm}:{password}")
    ha2 = md5(f"{method}:{uri}")
    qop = params.get("qop")
    if qop:
        nc, cnonce = params.get("nc"), params.get("cnonce")
        if nc is None or cnonce is None:
            return None
        return md5(f"{ha1}:{nonce}:{nc}:{cnonce}:{qop}:{ha2}")
    return md5(f"{ha1}:{nonce}:{ha2}")


def match_digest(params: dict[str, str], method: str, accepted: list[AcceptedCode]) -> AcceptedCode | None:
    """The accepted code the slicer's Digest response was made with, if any."""
    given = params.get("response", "").lower()
    found = None
    for candidate in accepted:
        expected = digest_response(params, method, candidate.code)
        # Every candidate is tried, so the time taken does not tell which matched.
        if expected is not None and hmac.compare_digest(expected, given) and found is None:
            found = candidate
    return found


def rewrite_rtsp_auth(
    head: bytes, accepted: list[AcceptedCode], printer_code: str
) -> tuple[bytes, AcceptedCode | None, bool]:
    """Sign an RTSP request's Digest header with the printer's code.

    Returns ``(head, matched, had_auth)``: the request head (rewritten when the slicer's code is
    accepted, else unchanged), the code it matched, and whether the request tries to sign in at
    all.

    Fail-closed: ``had_auth`` is True for any request that mentions "authorization" anywhere,
    and it is only re-signed when that is one ``Authorization: Digest`` header with an accepted
    code. The printer's server finds a Digest header wherever it is in the request (in another
    header's value, or after a Basic one), so a request the bridge does not re-sign must never
    reach it: its answer would tell whether a guessed code is right, without the guess being
    counted. The header it re-signs is written again from the parameters it judged -- each name
    once, in lower case, the response the printer's -- so the printer reads nothing the bridge
    did not judge (review r4). Every value is written quoted, a token too: live555 before
    2019.02.27 read a bare token as an empty quoted value and went on reading from inside it, and
    so it did past a NUL, which no judged value holds.
    """
    if b"authorization" not in head.lower():
        return head, None, False
    if head.lower().count(b"authorization") != 1:
        return head, None, True
    text = head.decode("latin-1")
    lines = text.split("\r\n")
    method = lines[0].split(" ", 1)[0] if lines else ""
    for i, line in enumerate(lines[1:], start=1):
        name, sep, value = line.partition(":")
        if not sep or name.strip().lower() != "authorization":
            continue
        items = _digest_items(value)
        if items is None:
            return head, None, True
        params = dict(items)
        matched = match_digest(params, method, accepted)
        if matched is None:
            return head, None, True
        new = digest_response(params, method, printer_code)
        if new is None:
            return head, None, True
        fields = (f'{key}="{new if key == "response" else text}"' for key, text in items)
        lines[i] = "Authorization: Digest " + ", ".join(fields)
        return "\r\n".join(lines).encode("latin-1"), matched, True
    return head, None, True


def request_body_length(head: bytes) -> int | None:
    """The body length an RTSP request head declares, or None for a head the bridge will not frame.

    The bridge frames only a head it reads one way: CRLF line ends only, no folded line, and
    "content-length" at most once in the whole head, as a header of its own with a value of
    digits. And only an RTSP request (``<method> <uri> RTSP/1.0``): an HTTP request opens
    RTSP-over-HTTP tunnelling on a server such as live555. Anything else is refused, not
    guessed. This keeps the stream as the bridge reads it for a server that reads it the same
    way; it proves nothing for one that does not (live555 ignores the ``Content-Length`` of a
    request it cannot parse, review r3). The proof is the word scan in
    :meth:`CameraBridge._pump_rtsp`.
    """
    bare = head.replace(b"\r\n", b"")
    if b"\r" in bare or b"\n" in bare:
        return None
    parts = head.split(b"\r\n", 1)[0].split(b" ")
    if len(parts) != 3 or parts[0] not in _RTSP_METHODS or not parts[1] or parts[2] != b"RTSP/1.0":
        return None
    lines = head.split(b"\r\n")[1:]
    if any(line[:1] in (b" ", b"\t") for line in lines):
        return None
    count = head.lower().count(b"content-length")
    if count == 0:
        return 0
    if count > 1:
        return None
    for line in lines:
        name, sep, value = line.partition(b":")
        if sep and name.lower() == b"content-length":
            value = value.strip()
            return int(value) if value.isdigit() else None
    return None


def rewrite_chamber_auth(
    payload: bytes, accepted: list[AcceptedCode], printer_code: str
) -> tuple[bytes, AcceptedCode | None]:
    """The chamber image sign-in with the printer's code, when the slicer's is accepted."""
    if len(payload) != _CHAMBER_AUTH.size:
        return payload, None
    magic, command, padding, user, code = _CHAMBER_AUTH.unpack(payload)
    if magic != _CHAMBER_MAGIC or command != _CHAMBER_COMMAND:
        return payload, None
    given = code.rstrip(b"\x00")
    found = None
    for candidate in accepted:
        if hmac.compare_digest(candidate.code.encode(), given) and found is None:
            found = candidate
    if found is None:
        return payload, None
    return _CHAMBER_AUTH.pack(magic, command, padding, user, printer_code.encode().ljust(32, b"\x00")), found


def _server_context(cert_path: Path, key_path: Path) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(cert_path), str(key_path))
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    # The suites real printers offer, as the virtual printer's MQTT server does.
    context.set_ciphers("DEFAULT:AES256-GCM-SHA384:AES128-GCM-SHA256")
    return context


def _printer_context() -> ssl.SSLContext:
    # The printer's certificate is self-signed by its maker; BamDude's own camera connection
    # does not check it either (services.camera).
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


class CameraBridge:
    """A virtual printer's camera port, signing the slicer in to the target printer with its own code.

    The worker's raw-lease owner runs it like the transparent proxy: ``start()`` in a task,
    ``ready`` once listening, ``stop()`` to end it.
    """

    def __init__(
        self,
        *,
        name: str,
        protocol: str,
        listen_port: int,
        bind_address: str,
        target_host: str,
        target_port: int,
        cert_path: Path,
        key_path: Path,
        codes: list[AcceptedCode],
        printer_code: str,
        limiter: SignInLimiter | None = None,
    ):
        if protocol not in PROTOCOLS:
            raise ValueError("camera bridge protocol is invalid")
        self.name = name
        self.protocol = protocol
        self.listen_port = listen_port
        self.bind_address = bind_address
        self.target_host = target_host
        self.target_port = target_port
        self.cert_path = cert_path
        self.key_path = key_path
        self._codes = list(codes)
        self._printer_code = printer_code
        self.limiter = limiter if limiter is not None else CAMERA_SIGN_IN_LIMIT
        self.ready = asyncio.Event()
        self._server: asyncio.Server | None = None
        self._handlers: set[asyncio.Task] = set()
        # The codes each open connection signed in with, by its handler.
        self._signed: dict[asyncio.Task, set[AcceptedCode]] = {}
        self._stopped = False

    def set_codes(self, codes: list[AcceptedCode], printer_code: str) -> None:
        """Replace the accepted codes; every check after this reads the new ones.

        An open connection signed in with a code the new list no longer holds is ended: a renewed
        or withdrawn code, or a person disabled or without the camera on this printer, loses the
        view it has open, not only the next sign-in (review r2, G07).
        """
        self._codes = list(codes)
        self._printer_code = printer_code
        for task, signed in list(self._signed.items()):
            gone = {code.user_id for code in signed if code not in self._codes}
            if gone:
                logger.info(
                    "%s camera: a view signed in as %s ended, its code is no longer accepted",
                    self.name,
                    ", ".join("the shared code" if user_id is None else f"user {user_id}" for user_id in gone),
                )
                task.cancel()

    async def start(self) -> None:
        """Listen until stopped."""
        try:
            self._server = await asyncio.start_server(
                self._handle,
                self.bind_address,
                self.listen_port,
                ssl=_server_context(self.cert_path, self.key_path),
            )
            logger.info("%s camera bridge listening on port %s", self.name, self.listen_port)
            self.ready.set()
            # Not ``serve_forever()`` nor ``async with``: once cancelled, both wait for every
            # connection to close (Python 3.12+), before stop() gets to end them, so a slicer
            # watching the camera would keep the virtual printer from stopping.
            await asyncio.get_running_loop().create_future()
        except OSError as exc:
            logger.error("%s camera bridge on port %s: %s", self.name, self.listen_port, type(exc).__name__)
        except asyncio.CancelledError:
            pass
        finally:
            await self.stop()

    async def stop(self) -> None:
        """Stop listening and end every open camera connection.

        A connection whose TLS handshake ends after this finds the bridge stopped and opens
        nothing (:meth:`_handle`), and the codes are dropped, so nothing signs in after a stop.
        """
        self._stopped = True
        self._codes = []
        self._printer_code = ""
        self.ready.clear()
        server, self._server = self._server, None
        if server is not None:
            server.close()
        handlers = list(self._handlers)
        for task in handlers:
            task.cancel()
        if handlers:
            await asyncio.gather(*handlers, return_exceptions=True)
        # No wait_closed(): since Python 3.12 it waits for each connection's TLS close, which a
        # slicer that stopped reading holds up for 30 s.

    async def _handle(self, client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter) -> None:
        current = asyncio.current_task()
        signed: set[AcceptedCode] = set()
        if current is not None:
            self._handlers.add(current)
            self._signed[current] = signed
        peer = client_writer.get_extra_info("peername")
        source_ip = peer[0] if peer else "?"
        printer_writer = None
        try:
            if self._stopped:
                return
            if not self._printer_code:
                logger.warning("%s camera: the target printer's access code is not known", self.name)
                return
            if self.limiter.is_limited(source_ip):
                logger.warning("%s camera from %s refused: too many failed attempts", self.name, source_ip)
                return
            # Nothing is checked or opened for a connection that sends nothing.
            first = await asyncio.wait_for(
                client_reader.readexactly(_CHAMBER_AUTH.size if self.protocol == CHAMBER else 1),
                timeout=FIRST_BYTES_TIMEOUT,
            )
            if self.protocol == CHAMBER:
                if not self.limiter.admit(source_ip):
                    return
                first, matched = rewrite_chamber_auth(first, self._codes, self._printer_code)
                if matched is None:
                    self._refused(source_ip)
                    return
                self.limiter.release(source_ip)
                self._signed_in(source_ip, matched, signed)
            printer_reader, printer_writer = await asyncio.wait_for(
                asyncio.open_connection(self.target_host, self.target_port, ssl=_printer_context()),
                timeout=PRINTER_CONNECT_TIMEOUT,
            )
            logger.info("%s camera: %s connected", self.name, source_ip)
            if self.protocol == CHAMBER:
                printer_writer.write(first)
                await printer_writer.drain()
                pump = self._pipe(client_reader, printer_writer)
            else:
                pump = self._pump_rtsp(first, client_reader, printer_writer, source_ip, signed)
            await asyncio.gather(pump, self._pipe(printer_reader, client_writer))
        except (ConnectionError, OSError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError) as exc:
            logger.debug("%s camera connection from %s ended: %s", self.name, source_ip, type(exc).__name__)
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001 -- one camera connection must not take the bridge down
            logger.error("%s camera connection from %s failed: %s", self.name, source_ip, type(exc).__name__)
        finally:
            if current is not None:
                self._handlers.discard(current)
                self._signed.pop(current, None)
            for writer in (client_writer, printer_writer):
                if writer is not None and not writer.is_closing():
                    try:
                        writer.close()
                    except (OSError, RuntimeError):
                        pass

    def _signed_in(self, source_ip: str, matched: AcceptedCode, signed: set[AcceptedCode]) -> None:
        """Note the code a connection signed in with: :meth:`set_codes` ends it once that code goes."""
        if matched not in signed:
            signed.add(matched)
            if matched.user_id is not None:
                logger.info("%s camera: %s signed in as user %s", self.name, source_ip, matched.user_id)

    def _refused(self, source_ip: str) -> None:
        """A sign-in the camera does not accept: its attempt stays counted, the caller ends the connection."""
        logger.warning("%s camera from %s: access code not accepted", self.name, source_ip)

    def _unjudged_sign_in(self, source_ip: str) -> None:
        """A sign-in outside a request head: counted as a failed one; the caller ends the connection."""
        self.limiter.admit(source_ip)
        logger.warning("%s camera from %s: a sign-in outside a request head, not passed on", self.name, source_ip)

    def _tunnel(self, source_ip: str) -> None:
        """An RTSP-over-HTTP tunnel, a way to carry sign-ins the bridge cannot read: counted as a
        failed sign-in; the caller ends the connection."""
        self.limiter.admit(source_ip)
        logger.warning("%s camera from %s: an RTSP-over-HTTP tunnel, not passed on", self.name, source_ip)

    async def _pump_rtsp(
        self,
        first: bytes,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        source_ip: str,
        signed: set[AcceptedCode],
    ) -> None:
        """Slicer -> printer: RTSP requests (Digest re-signed) and interleaved ``$`` frames as they are.

        A sign-in that is not re-signed ends the connection: it is never passed on (see
        ``rewrite_rtsp_auth``). Neither is one the bridge did not judge, wherever a server starts
        a request: "authorization" in a body or a ``$`` frame, or running into the next piece,
        and "x-sessioncookie" anywhere, a tunnel's requests being Base64. Nor, as a first fence,
        a head that is no RTSP request or that the bridge does not read one way
        (``request_body_length``), or a ``$`` frame with a message end in it.
        """
        tail = b""  # the last bytes passed on, lower-cased
        try:
            while True:
                if first == b"$":
                    header = await reader.readexactly(3)
                    frame = await reader.readexactly(int.from_bytes(header[1:3], "big"))
                    piece = first + header + frame
                    seen = tail + piece.lower()
                    if _TUNNEL_WORD in seen:
                        self._tunnel(source_ip)
                        return
                    if _AUTH_WORD in seen:
                        self._unjudged_sign_in(source_ip)
                        return
                    # A first fence, not the proof (the words above are): read as text, a frame
                    # with no message end runs into the request after it. Binary RTCP holds CRLF
                    # CRLF only by a 1 in 2^32 chance a position. A bare LF LF is not fenced: RTCP
                    # holds it about once in 1300 frames, and refusing it would cut the view that
                    # often.
                    if _MESSAGE_END in piece:
                        logger.warning(
                            "%s camera from %s: a frame a server could read as requests, not passed on",
                            self.name,
                            source_ip,
                        )
                        return
                    tail = seen[-_CARRY:]
                    writer.write(piece)
                else:
                    head = first + await reader.readuntil(b"\r\n\r\n")
                    length = request_body_length(head)
                    if length is None or length > _MAX_RTSP_BODY:
                        logger.warning(
                            "%s camera from %s: no RTSP request it can frame, not passed on", self.name, source_ip
                        )
                        return
                    body = await reader.readexactly(length) if length else b""
                    if _TUNNEL_WORD in tail + head.lower() + body.lower():
                        self._tunnel(source_ip)
                        return
                    # The head's own "authorization" is judged below; a word that runs into it from
                    # the bytes before, or sits in its body, is not.
                    lead = tail + head[: len(_AUTH_WORD) - 1].lower()
                    if _AUTH_WORD in lead or _AUTH_WORD in body.lower():
                        self._unjudged_sign_in(source_ip)
                        return
                    tail = (head + body)[-_CARRY:].lower()
                    if b"authorization" in head.lower():
                        if not self.limiter.admit(source_ip):
                            logger.warning("%s camera from %s refused: too many failed attempts", self.name, source_ip)
                            return
                        head, matched, _ = rewrite_rtsp_auth(head, self._codes, self._printer_code)
                        if matched is None:
                            self._refused(source_ip)
                            return
                        self.limiter.release(source_ip)
                        self._signed_in(source_ip, matched, signed)
                    writer.write(head + body)
                await writer.drain()
                first = await reader.readexactly(1)
        except asyncio.IncompleteReadError:
            pass
        finally:
            if not writer.is_closing():
                writer.close()

    @staticmethod
    async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                data = await reader.read(65536)
                if not data:
                    break
                writer.write(data)
                await writer.drain()
        except (ConnectionError, OSError, RuntimeError):
            pass
        finally:
            if not writer.is_closing():
                try:
                    writer.close()
                except (OSError, RuntimeError):
                    pass
