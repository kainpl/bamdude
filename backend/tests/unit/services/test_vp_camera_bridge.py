"""The slicer's camera through a virtual printer signs in with the printer's code (N37, upstream 3711fa42a).

The printer checks the camera's access code itself, so a slicer bound with the virtual printer's
code or a personal access code was refused there. The bridge runs in the camera worker; the
codes it accepts come from the main process with the lease and again while it lives.
"""

import asyncio
import base64
import re
import socket
import ssl
import uuid

import pytest

from backend.app.services.camera_worker_live import CameraBridgeSpec, CameraCodesUpdate, RawProxyCommand
from backend.app.services.camera_worker_protocol import CameraWorkerProtocolError
from backend.app.services.virtual_printer.camera_bridge import (
    CAMERA_SIGN_IN_LIMIT,
    CHAMBER,
    RTSP,
    AcceptedCode,
    CameraBridge,
    digest_response,
    parse_digest,
    request_body_length,
    rewrite_chamber_auth,
    rewrite_rtsp_auth,
)
from backend.app.services.virtual_printer.sign_in_limit import SIGN_IN_LIMIT, SignInLimiter

# Synthetic codes: nothing here is a real printer's.
PRINTER_CODE = "12345678"
VP_CODE = "87654321"
PERSONAL = "11112222"
ACCEPTED = [AcceptedCode(VP_CODE), AcceptedCode(PERSONAL, user_id=7)]
REALM = "LIVE555 Streaming Media"
NONCE = "b0047e376b1831bbc8afa1461ba6c1ca"
URI = "rtsps://192.0.2.10:322/streaming/live/1"


def _signed(code: str, method: str = "DESCRIBE") -> dict[str, str]:
    params = {"username": "bblp", "realm": REALM, "nonce": NONCE, "uri": URI}
    params["response"] = digest_response(params, method, code)
    return params


def _request(code: str | None, method: str = "DESCRIBE", cseq: int = 2) -> bytes:
    lines = [f"{method} {URI} RTSP/1.0", f"CSeq: {cseq}"]
    if code is not None:
        p = _signed(code, method)
        lines.append(
            f'Authorization: Digest username="bblp", realm="{REALM}", nonce="{NONCE}", uri="{URI}", '
            f'response="{p["response"]}"'
        )
    return ("\r\n".join(lines) + "\r\n\r\n").encode()


def _response_of(head: bytes) -> str:
    return re.search(rb'response="([0-9a-f]+)"', head).group(1).decode()


def test_the_camera_counts_apart_from_the_main_process():
    """The worker is another process: its failed camera sign-ins are a count of their own."""
    assert CAMERA_SIGN_IN_LIMIT is not SIGN_IN_LIMIT
    assert PERSONAL not in repr(AcceptedCode(PERSONAL, 7))


class TestDigest:
    def test_rfc2617_example(self):
        params = parse_digest(
            'Digest username="Mufasa", realm="testrealm@host.com", '
            'nonce="dcd98b7102dd2f0e8b11d0f600bfb0c093", uri="/dir/index.html", qop=auth, '
            'nc=00000001, cnonce="0a4f113b", response="6629fae49393a05397450978507c4ef1", '
            'opaque="5ccc069c403ebaf9f0171e9517f40e41"'
        )
        assert digest_response(params, "GET", "Circle Of Life") == "6629fae49393a05397450978507c4ef1"

    def test_other_schemes_are_not_digest(self):
        assert parse_digest("Basic YmJscDoxMjM0") is None


class TestRtspRewrite:
    @pytest.mark.parametrize("code", [PERSONAL, VP_CODE])
    def test_an_accepted_code_is_signed_with_the_printers(self, code):
        head, matched, had_auth = rewrite_rtsp_auth(_request(code), ACCEPTED, PRINTER_CODE)

        assert had_auth and matched is not None and matched.code == code
        assert _response_of(head) == _signed(PRINTER_CODE)["response"]
        # Everything else stays as the slicer sent it.
        assert head.replace(_response_of(head).encode(), b"") == _request(code).replace(
            _signed(code)["response"].encode(), b""
        )

    def test_the_personal_code_names_its_user(self):
        _, matched, _ = rewrite_rtsp_auth(_request(PERSONAL), ACCEPTED, PRINTER_CODE)
        assert matched.user_id == 7

    def test_an_unknown_code_passes_unchanged(self):
        request = _request("99990000")
        assert rewrite_rtsp_auth(request, ACCEPTED, PRINTER_CODE) == (request, None, True)

    def test_a_request_without_auth_passes_unchanged(self):
        request = _request(None, method="OPTIONS", cseq=1)
        assert rewrite_rtsp_auth(request, ACCEPTED, PRINTER_CODE) == (request, None, False)


def _hidden_digest(code: str) -> bytes:
    p = _signed(code)
    return (f'username="bblp", realm="{REALM}", nonce="{NONCE}", uri="{URI}", response="{p["response"]}"').encode()


@pytest.mark.parametrize(
    "request_bytes",
    [
        # A Digest header inside another header's value, which the printer's server finds too.
        lambda: (
            f"DESCRIBE {URI} RTSP/1.0\r\nCSeq: 2\r\nX-A: Authorization: Digest ".encode()
            + _hidden_digest("99990000")
            + b"\r\n\r\n"
        ),
        # A Digest header after a Basic one.
        lambda: (
            f"DESCRIBE {URI} RTSP/1.0\r\nCSeq: 2\r\nAuthorization: Basic Zm9v\r\nAuthorization: Digest ".encode()
            + _hidden_digest("99990000")
            + b"\r\n\r\n"
        ),
        # A Basic header alone: not a sign-in the bridge can re-sign.
        lambda: f"DESCRIBE {URI} RTSP/1.0\r\nCSeq: 2\r\nAuthorization: Basic Zm9v\r\n\r\n".encode(),
        # Two Digest headers, the first one accepted.
        lambda: _request(PERSONAL)[:-2] + b"Authorization: Digest " + _hidden_digest("99990000") + b"\r\n\r\n",
    ],
)
def test_a_sign_in_it_does_not_re_sign_counts_as_one(request_bytes):
    head = request_bytes()
    assert rewrite_rtsp_auth(head, ACCEPTED, PRINTER_CODE) == (head, None, True)


def _as_live555_reads(head: bytes) -> dict[str, str] | None:
    """What live555's ``parseAuthorizationHeader`` (liveMedia/RTSPServer.cpp) keeps from a request.

    The first "Authorization: Digest " in any case, then ``<name>="<value>"`` pairs while a ","
    follows: spaces and tabs skipped, a name running to a space, a tab or "=", a value only in
    quotes, names compared in their own case and a later one kept. None when it fails. It reads a
    C string, so nothing past the first NUL.
    """
    text = head.decode("latin-1").split("\x00", 1)[0]
    at = text.lower().find("authorization: digest ")
    if at < 0:
        return None
    fields, p, kept = text[at + 22 :], 0, {}

    def skip(p: int) -> int:
        while p < len(fields) and fields[p] in " \t":
            p += 1
        return p

    while True:
        p = skip(p)
        start = p
        while p < len(fields) and fields[p] not in " \t=":
            p += 1
        name = fields[start:p]
        p = skip(p)
        if p >= len(fields) or fields[p] != "=":
            return None
        p = skip(p + 1)
        if p >= len(fields) or fields[p] != '"':
            return None
        start = p = p + 1
        while p < len(fields) and fields[p] != '"':
            p += 1
        if p >= len(fields):
            return None
        if name in ("username", "realm", "nonce", "uri", "response"):
            kept[name] = fields[start:p]
        p = skip(p + 1)
        if p < len(fields) and fields[p] == ",":
            p += 1
            continue
        return kept


def _as_live555_2018_reads(head: bytes) -> dict[str, str] | None:
    """The same, as live555 read it before 2019.02.27 (RTSPServer.cpp at 2018.08.28).

    Two ``sscanf`` patterns, ``%[^=]="%[^"]"`` and else ``%[^=]=""``, each judged only by how
    many fields it converted; then a jump over the name, the value and three characters. So a
    bare token counts as an empty quoted value, and reading goes on from inside it. ``sscanf``
    reads a C string, which ends at a NUL, while the jump moves on in the whole request: past a
    NUL it reads the bytes after it. Once the header is found it never fails: a pair it cannot
    read ends the reading with what it kept.
    """
    text = head.decode("latin-1")
    at = text.split("\x00", 1)[0].lower().find("authorization: digest ")
    if at < 0:
        return None
    fields, p, kept = text[at + 22 :], 0, {}
    while p < len(fields) and fields[p] == " ":
        p += 1
    while True:
        stop = fields.find("\x00", p)
        stop = len(fields) if stop < 0 else stop  # where sscanf's string ends
        end = fields.find("=", p, stop)
        end = stop if end < 0 else end
        if end == p:  # %[^=] converts nothing: neither pattern matches, the loop ends, True
            return kept
        name, value, q = fields[p:end], "", end + 1
        if end < stop and q < stop and fields[q] == '"':
            close = fields.find('"', q + 1, stop)
            close = stop if close < 0 else close
            if close > q + 1:  # %[^"] converts at least one character
                value = fields[q + 1 : close]
        if name in ("username", "realm", "nonce", "uri", "response"):
            kept[name] = value
        p += len(name) + 2 + len(value) + 1
        while p < len(fields) and fields[p] in ", ":
            p += 1
        if p >= len(fields) or fields[p] in "\x00\r\n":
            return kept


_LIVE555_READERS = [_as_live555_reads, _as_live555_2018_reads]
_FIELDS = f'username="bblp", realm="{REALM}", nonce="{NONCE}", uri="{URI}"'


@pytest.mark.parametrize(
    ("digest", "signed"),
    [
        # As live555's client and ffmpeg write it.
        (lambda ok, guess: f'{_FIELDS}, response="{ok}"', True),
        (lambda ok, guess: f'{_FIELDS}, response="{ok}", algorithm="MD5", opaque="5ccc069c"', True),
        # A name the printer does not read keeps its value; the response is the bridge's.
        (lambda ok, guess: f'{_FIELDS}, xresponse="{guess}", response="{ok}"', True),
        # Bare tokens of every length, and an empty quoted value: written quoted, so neither
        # live555 reads from inside one (review r5).
        (lambda ok, guess: f'{_FIELDS}, algorithm=MD5, response="{ok}"', True),
        (lambda ok, guess: f'{_FIELDS}, a=b, c=dd, e=fff, g=hhhh, response="{ok}"', True),
        (lambda ok, guess: f'x=yyy, {_FIELDS}, z="", response="{ok}"', True),
        # Names that differ only in case: the bridge judged the last, rewrote the first, and
        # live555 reads the one spelt "response" -- a guess nobody checked (review r4).
        (lambda ok, guess: f'{_FIELDS}, Response="0", response="{guess}", RESPONSE="{ok}"', False),
        (lambda ok, guess: f'{_FIELDS}, xresponse="0", response="{guess}", Response="{ok}"', False),
        # A separator live555 does not know ends its parse; text after the last parameter.
        (lambda ok, guess: f'{_FIELDS}, response="{guess}"; response="{ok}"', False),
        (lambda ok, guess: f'{_FIELDS}; response="{ok}"', False),
        (lambda ok, guess: f'{_FIELDS}, response="{ok}" x', False),
        (lambda ok, guess: f'{_FIELDS}, response="{ok}",', False),
        # A backslash in a quoted value: a server reading it as an escape ends the value elsewhere.
        (lambda ok, guess: f'{_FIELDS}, opaque="a\\", response="{ok}"', False),
        # A tab in a quoted value is RFC 7230 qdtext and reads one way; no other control byte is.
        # A NUL ends sscanf's C string: live555 before 2019.02.27 jumped past it into bytes
        # nobody judged.
        (lambda ok, guess: f'{_FIELDS}, response="{ok}", opaque="a\tb"', True),
        (lambda ok, guess: f'{_FIELDS}, response="{ok}", opaque="a\x00z="', False),
        (lambda ok, guess: f'{_FIELDS}, response="{ok}", opaque="a\x01"', False),
    ],
)
@pytest.mark.parametrize("reads", _LIVE555_READERS)
def test_the_printer_reads_only_the_response_the_bridge_signed(digest, signed, reads):
    """Read as live555 reads it, now or before 2019, a re-signed header holds the fields the
    bridge judged and the printer's response, nothing else; a header it could read otherwise is
    refused (review r4)."""
    ok, guess = _signed(PERSONAL)["response"], _signed("00000000")["response"]
    head = f"DESCRIBE {URI} RTSP/1.0\r\nCSeq: 2\r\nAuthorization: Digest {digest(ok, guess)}\r\n\r\n".encode()
    out, matched, had_auth = rewrite_rtsp_auth(head, ACCEPTED, PRINTER_CODE)
    assert had_auth
    if not signed:
        assert (out, matched) == (head, None)
        return
    assert matched is not None
    assert reads(out) == {
        "username": "bblp",
        "realm": REALM,
        "nonce": NONCE,
        "uri": URI,
        "response": _signed(PRINTER_CODE)["response"],
    }


@pytest.mark.parametrize("reads", _LIVE555_READERS)
def test_ffmpegs_header_with_qop_is_read_as_the_bridge_signed_it(reads):
    """ffmpeg (libavformat/httpauth.c) quotes every value but ``nc``; re-signed, it is read whole."""
    base = {"username": "bblp", "realm": REALM, "nonce": NONCE, "uri": URI}
    qop = {"qop": "auth", "nc": "00000001", "cnonce": "0a4f113b"}
    ok = digest_response({**base, **qop}, "DESCRIBE", PERSONAL)
    digest = f'{_FIELDS}, response="{ok}", algorithm="MD5", qop="auth", cnonce="0a4f113b", nc=00000001'
    head = f"DESCRIBE {URI} RTSP/1.0\r\nCSeq: 2\r\nAuthorization: Digest {digest}\r\n\r\n".encode()
    out, matched, _ = rewrite_rtsp_auth(head, ACCEPTED, PRINTER_CODE)
    assert matched is not None and matched.code == PERSONAL
    assert reads(out) == {**base, "response": digest_response({**base, **qop}, "DESCRIBE", PRINTER_CODE)}


def test_a_nul_in_a_quoted_value_is_refused_before_live555_reads_past_it():
    """live555 before 2019.02.27 jumped past a NUL in a quoted value and read on from the bytes
    after it -- here a response in another header that nobody judged. The bridge refuses the
    header; signed as it is, the printer would judge the guess (found after review r6)."""
    ok, guess = _signed(PERSONAL)["response"], _signed("00000000")["response"]

    def head(response: str) -> bytes:
        return (
            f"DESCRIBE {URI} RTSP/1.0\r\nCSeq: 2\r\nAuthorization: Digest {_FIELDS}, "
            f'response="{response}", opaque="a\x00z="\r\nX-Note: "response="{guess}"\r\n\r\n'
        ).encode()

    assert rewrite_rtsp_auth(head(ok), ACCEPTED, PRINTER_CODE)[:2] == (head(ok), None)
    as_signed = head(_signed(PRINTER_CODE)["response"])  # what the bridge of c990b9566 wrote
    assert _as_live555_2018_reads(as_signed)["response"] == guess
    assert _as_live555_reads(as_signed) is None


@pytest.mark.parametrize(
    ("head", "length"),
    [
        (b"OPTIONS * RTSP/1.0\r\nCSeq: 1\r\n\r\n", 0),
        (b"GET_PARAMETER * RTSP/1.0\r\nCSeq: 1\r\nContent-Length: 0\r\n\r\n", 0),
        (b"SET_PARAMETER * RTSP/1.0\r\nCSeq: 1\r\ncontent-length: 12\r\n\r\n", 12),
        # Another server could take the second length, or the one inside a value.
        (b"OPTIONS * RTSP/1.0\r\nContent-Length: 5\r\nContent-Length: 0\r\n\r\n", None),
        (b"OPTIONS * RTSP/1.0\r\nContent-Length: 5\r\nX-Pad: Content-Length: 0\r\n\r\n", None),
        (b"OPTIONS * RTSP/1.0\r\nContent-Length : 5\r\n\r\n", None),
        (b"OPTIONS * RTSP/1.0\r\nContent-Length: 5x\r\n\r\n", None),
        # A bare line end, or a folded line.
        (b"OPTIONS * RTSP/1.0\nContent-Length: 5\r\n\r\n", None),
        (b"OPTIONS * RTSP/1.0\r\nCSeq: 1\r\n Content-Length: 5\r\n\r\n", None),
        # No RTSP request: an HTTP request opens a tunnel, whose requests are Base64 (review r2).
        (b"GET /streaming/live/1 HTTP/1.0\r\nx-sessioncookie: c0ffee\r\n\r\n", None),
        (b"POST /streaming/live/1 HTTP/1.0\r\nx-sessioncookie: c0ffee\r\n\r\n", None),
        (base64.b64encode(b"OPTIONS * RTSP/1.0\r\nCSeq: 1\r\n\r\n") + b"\r\n\r\n", None),
        (b"options * RTSP/1.0\r\nCSeq: 1\r\n\r\n", None),
        (b"OPTIONS * RTSP/2.0\r\nCSeq: 1\r\n\r\n", None),
        (b"OPTIONS  * RTSP/1.0\r\nCSeq: 1\r\n\r\n", None),
        (b"OPTIONS *\r\nCSeq: 1\r\n\r\n", None),
    ],
)
def test_only_a_head_no_server_frames_otherwise_is_framed(head, length):
    assert request_body_length(head) == length


def _chamber_payload(code: str) -> bytes:
    from backend.app.services.camera import _create_chamber_auth_payload

    return _create_chamber_auth_payload(code)


class TestChamberRewrite:
    def test_an_accepted_code_is_replaced_by_the_printers(self):
        payload, matched = rewrite_chamber_auth(_chamber_payload(PERSONAL), ACCEPTED, PRINTER_CODE)
        assert payload == _chamber_payload(PRINTER_CODE)
        assert matched.user_id == 7

    def test_an_unknown_code_passes_unchanged(self):
        payload = _chamber_payload("99990000")
        assert rewrite_chamber_auth(payload, ACCEPTED, PRINTER_CODE) == (payload, None)


# -- the worker's commands ----------------------------------------------------


def _bridge_payload(**overrides):
    payload = {
        "protocol": "rtsp",
        "cert_path": "/data/vp/cert.pem",
        "key_path": "/data/vp/key.pem",
        "printer_code": PRINTER_CODE,
        "codes": [[VP_CODE, None], [PERSONAL, 7]],
    }
    payload.update(overrides)
    return payload


def _raw_payload(**extra):
    return {
        "identity": str(uuid.uuid4()),
        "bind_address": "127.0.0.1",
        "listen_port": 322,
        "target_host": "192.0.2.20",
        "target_port": 322,
        **extra,
    }


class TestTheCommands:
    def test_a_lease_without_a_bridge_passes_bytes_through(self):
        assert RawProxyCommand.from_payload(_raw_payload()).bridge is None

    def test_a_lease_with_a_bridge_carries_its_codes_out_of_sight(self):
        command = RawProxyCommand.from_payload(_raw_payload(bridge=_bridge_payload()))
        assert command.bridge.codes == ((VP_CODE, None), (PERSONAL, 7))
        assert command.bridge.printer_code == PRINTER_CODE
        for secret in (VP_CODE, PERSONAL, PRINTER_CODE):
            assert secret not in repr(command)

    @pytest.mark.parametrize(
        "bad",
        [
            {"protocol": "http"},
            {"printer_code": ""},
            {"printer_code": "x" * 33},
            {"printer_code": "with space"},
            {"codes": [[PERSONAL]]},
            {"codes": [[PERSONAL, True]]},
            {"codes": [[PERSONAL, 0]]},
            {"codes": [["", None]]},
            {"codes": [[PERSONAL, None]] * 2001},
            {"cert_path": ""},
            {"key_path": "a\x00b"},
            {"extra": 1},
        ],
    )
    def test_a_malformed_bridge_is_refused(self, bad):
        with pytest.raises(CameraWorkerProtocolError):
            RawProxyCommand.from_payload(_raw_payload(bridge=_bridge_payload(**bad)))

    def test_a_codes_update_names_a_lease(self):
        update = CameraCodesUpdate.from_payload(
            {"lease_id": str(uuid.uuid4()), "printer_code": PRINTER_CODE, "codes": [[PERSONAL, 7]]}
        )
        assert update.codes == ((PERSONAL, 7),)
        with pytest.raises(CameraWorkerProtocolError):
            CameraCodesUpdate.from_payload({"lease_id": "not-a-lease", "printer_code": PRINTER_CODE, "codes": []})
        with pytest.raises(CameraWorkerProtocolError):
            CameraCodesUpdate.from_payload({"lease_id": str(uuid.uuid4()), "codes": []})

    def test_the_spec_takes_what_the_virtual_printer_sends(self):
        assert CameraBridgeSpec.from_payload(_bridge_payload(protocol="chamber")).protocol == "chamber"


# -- end to end, against a printer that checks Digest itself -------------------


@pytest.fixture
def certs(tmp_path):
    from backend.app.services.virtual_printer.certificate import CertificateService

    return CertificateService(cert_dir=tmp_path, serial="09400A391800001").generate_certificates()


class FakePrinter:
    """RTSPS that answers 401 unless the Digest was made with the printer's code, and records what it got."""

    def __init__(self):
        self.received = bytearray()
        self.connections = 0
        self.server = None

    async def start(self, cert_path, key_path) -> int:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(cert_path), str(key_path))
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0, ssl=context)
        return self.server.sockets[0].getsockname()[1]

    async def _handle(self, reader, writer):
        self.connections += 1
        try:
            while True:
                first = await reader.readexactly(1)
                if first == b"$":
                    header = await reader.readexactly(3)
                    frame = await reader.readexactly(int.from_bytes(header[1:3], "big"))
                    self.received += first + header + frame
                    continue
                head = first + await reader.readuntil(b"\r\n\r\n")
                self.received += head
                cseq = re.search(rb"CSeq: (\d+)", head).group(1)
                auth = re.search(rb"Authorization: (.*)\r\n", head)
                ok = False
                if auth:
                    params = parse_digest(auth.group(1).decode())
                    ok = params["response"] == digest_response(params, head.split(b" ")[0].decode(), PRINTER_CODE)
                status = b"200 OK" if ok else b"401 Unauthorized"
                writer.write(b"RTSP/1.0 " + status + b"\r\nCSeq: " + cseq + b"\r\n\r\n")
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    async def stop(self):
        self.server.close()
        await self.server.wait_closed()


async def _listening(camera: CameraBridge) -> asyncio.Task:
    task = asyncio.create_task(camera.start())
    await asyncio.wait_for(camera.ready.wait(), timeout=5)
    camera.listen_port = camera._server.sockets[0].getsockname()[1]
    return task


def _rtsp_bridge(certs, port, limiter=None, protocol=RTSP) -> CameraBridge:
    cert_path, key_path = certs
    return CameraBridge(
        name="test",
        protocol=protocol,
        listen_port=0,
        bind_address="127.0.0.1",
        target_host="127.0.0.1",
        target_port=port,
        cert_path=cert_path,
        key_path=key_path,
        codes=ACCEPTED,
        printer_code=PRINTER_CODE,
        limiter=limiter or SignInLimiter(max_attempts=3),
    )


@pytest.fixture
async def bridge(certs):
    printer = FakePrinter()
    port = await printer.start(*certs)
    camera = _rtsp_bridge(certs, port)
    task = await _listening(camera)
    yield camera, printer
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await printer.stop()


async def _connect(port):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return await asyncio.open_connection("127.0.0.1", port, ssl=context)


async def _reply(reader) -> bytes:
    return await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5)


@pytest.mark.asyncio
async def test_a_personal_code_gets_the_stream_and_frames_pass_through(bridge):
    camera, printer = bridge
    reader, writer = await _connect(camera.listen_port)

    writer.write(_request(None, method="OPTIONS", cseq=1))
    assert b"401" in await _reply(reader)  # the fake asks for auth on everything
    writer.write(_request(PERSONAL, cseq=2))
    assert b"200 OK" in await _reply(reader)
    frame = b"$\x01\x00\x04RTCP"
    writer.write(frame + _request(PERSONAL, method="GET_PARAMETER", cseq=3))
    assert b"200 OK" in await _reply(reader)
    writer.close()

    assert frame in printer.received
    assert PERSONAL.encode() not in printer.received
    # Each sign-in that succeeded took its attempt back.
    assert not camera.limiter.is_limited("127.0.0.1")
    assert camera.limiter._recent("127.0.0.1") == []


@pytest.mark.asyncio
async def test_unknown_codes_never_reach_the_printer_and_are_rate_limited(bridge):
    camera, printer = bridge
    for attempt in range(3):
        reader, writer = await _connect(camera.listen_port)
        writer.write(_request("99990000", cseq=attempt + 2))
        # Cut off without an answer from the printer, which would say whether the guess was right.
        assert await asyncio.wait_for(reader.read(), timeout=5) == b""
    assert b"Authorization" not in printer.received
    # Three failures: the source stays out, even with a good code.
    reader, writer = await _connect(camera.listen_port)
    writer.write(_request(PERSONAL))
    assert await asyncio.wait_for(reader.read(), timeout=5) == b""


def _in_a_body(guess: str) -> bytes:
    smuggled = _request(guess, cseq=1000)
    return f"OPTIONS {URI} RTSP/1.0\r\nCSeq: 1\r\nContent-Length: {len(smuggled)}\r\n\r\n".encode() + smuggled


def _in_a_frame(guess: str) -> bytes:
    data = b"X\r\n\r\n" + _request(guess, cseq=1000)
    return b"$\x00" + len(data).to_bytes(2, "big") + data


def _run_from_a_frame_into_a_head(guess: str) -> bytes:
    # The frame ends "...Autho" and what the bridge reads next as a head goes on "rization: ...":
    # a server reading the stream as text sees one request with a Digest header.
    data = b"X\r\n\r\n" + _request(guess, cseq=1000)
    cut = data.lower().index(b"authorization") + 5
    return b"$\x00" + cut.to_bytes(2, "big") + data[:cut] + data[cut:]


@pytest.mark.parametrize(
    ("smuggle", "counted"),
    [
        (_in_a_body, 1),
        (_in_a_frame, 1),
        # Since review r2 the frame's own CRLF CRLF ends it first: refused, as no sign-in.
        (_run_from_a_frame_into_a_head, 0),
    ],
)
@pytest.mark.asyncio
async def test_a_sign_in_outside_a_request_head_never_reaches_the_printer(bridge, smuggle, counted):
    """A printer that frames the stream otherwise would read these bytes as a request of its own,
    and its answer would say whether a guess at its code was right (review r1, finding 1)."""
    camera, printer = bridge
    reader, writer = await _connect(camera.listen_port)
    writer.write(smuggle(PRINTER_CODE))
    assert await asyncio.wait_for(reader.read(), timeout=5) == b""
    assert b"authorization" not in bytes(printer.received).lower()
    assert len(camera.limiter._recent("127.0.0.1")) == counted


_TUNNEL_POST = b"POST /streaming/live/1 HTTP/1.0\r\nx-sessioncookie: c0ffee\r\n\r\n"


def _tunnel_get(_guess: str) -> bytes:
    return b"GET /streaming/live/1 HTTP/1.0\r\nx-sessioncookie: c0ffee\r\n\r\n"


def _tunnel_post(guess: str) -> bytes:
    return _TUNNEL_POST + base64.b64encode(_request(guess, cseq=1000)) + b"\r\n\r\n"


def _base64_head(guess: str) -> bytes:
    return base64.b64encode(_request(guess, cseq=1000)) + b"\r\n\r\n"


def _a_tunnel_in_a_frame(_guess: str) -> bytes:
    # Read as text, the frame ends one bad request at its CRLF CRLF and starts a tunnel after it.
    data = b"X\r\n\r\n" + _TUNNEL_POST
    return b"$\x00" + len(data).to_bytes(2, "big") + data


def _a_message_end_from_the_frame_header(_guess: str) -> bytes:
    # Channel "\r" and a length of 0x0A0D make "$\r\n\r", and the data goes on "\n".
    data = (b"\n" + _TUNNEL_POST).ljust(0x0A0D, b"x")
    return b"$\r\n\r" + data


@pytest.mark.parametrize(
    "smuggle", [_tunnel_get, _tunnel_post, _base64_head, _a_tunnel_in_a_frame, _a_message_end_from_the_frame_header]
)
@pytest.mark.asyncio
async def test_bytes_a_server_could_read_as_requests_of_their_own_never_reach_it(bridge, smuggle):
    """A live555 server takes RTSP-over-HTTP tunnelling on its RTSP port: the requests come in
    Base64, so a sign-in in them never shows the word the bridge looks for (review r2, finding 2)."""
    camera, printer = bridge
    reader, writer = await _connect(camera.listen_port)
    writer.write(smuggle(PRINTER_CODE))
    assert await asyncio.wait_for(reader.read(), timeout=5) == b""
    assert bytes(printer.received) == b""


def _frame(payload: bytes, channel: int = 0x00) -> bytes:
    return b"$" + bytes([channel]) + len(payload).to_bytes(2, "big") + payload


_TUNNEL_GET = b"GET /streaming/live/1 HTTP/1.0\r\nx-sessioncookie: c0ffee\r\nAccept: application/x-rtsp-tunnelled\r\n"


def _a_tunnel_in_a_body_live555_reads_as_requests(_guess: str) -> bytes:
    # Way A: live555 cannot parse a head without CSeq, so it ignores its Content-Length, answers
    # 400 and reads the body as its next request, in every server state.
    body = _TUNNEL_GET + b"\r\n"
    return f"SET_PARAMETER {URI} RTSP/1.0\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body


def _a_tunnel_where_a_frame_moves_the_message_start(_guess: str) -> bytes:
    # Way B, before PLAY: live555 joins the first frame with the request after it into one
    # message, takes the frame's Content-Length as its body (the next frame's header and filler),
    # and so starts its next message inside the second frame, at the tunnel's head. No frame
    # holds CRLF CRLF.
    filler = b"x" * 8
    first = _frame(b" rtsps://h/ RTSP/1.0\r\nCSeq: 9\r\nContent-Length: " + str(4 + len(filler)).encode() + b"\r\n")
    judged = f"OPTIONS {URI} RTSP/1.0\r\nCSeq: 10\r\n\r\n".encode()
    second = _frame(filler + _TUNNEL_GET + b"X-Pad: " + b"a" * 250)
    return first + judged + second + b"OPTIONS x RTSP/1.0\r\nCSeq: 11\r\n\r\n"


def _a_tunnel_header_in_a_request_head(_guess: str) -> bytes:
    # An RTSP request the bridge frames and judges, carrying the header a tunnel is bound by.
    return f"DESCRIBE {URI} RTSP/1.0\r\nCSeq: 1\r\nx-sessioncookie: c0ffee\r\n\r\n".encode()


@pytest.mark.parametrize(
    "smuggle",
    [
        _a_tunnel_in_a_body_live555_reads_as_requests,
        _a_tunnel_where_a_frame_moves_the_message_start,
        _a_tunnel_header_in_a_request_head,
    ],
)
@pytest.mark.asyncio
async def test_a_tunnel_never_reaches_the_printer_wherever_a_server_starts_a_request(bridge, smuggle):
    """Where a server cuts the stream into requests is not the bridge's to know: live555 reads a
    Content-Length only from a request it parses and honours one a ``$`` frame wrote, so a body
    or part of a frame can open a tunnel there (review r3, finding 1). No tunnel opens without
    its x-sessioncookie header in plain text, so the bridge never passes that word on, and
    counts it as a failed sign-in."""
    camera, printer = bridge
    reader, writer = await _connect(camera.listen_port)
    writer.write(smuggle(PRINTER_CODE))
    await asyncio.wait_for(reader.read(), timeout=5)  # the bridge ends the connection
    assert b"x-sessioncookie" not in bytes(printer.received).lower()
    assert len(camera.limiter._recent("127.0.0.1")) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "digest",
    [
        lambda ok, guess: f'{_FIELDS}, Response="0", response="{guess}", RESPONSE="{ok}"',
        lambda ok, guess: f'{_FIELDS}, response="{ok}", opaque="a\x00z="\r\nX-Note: "response="{guess}"',
    ],
    ids=["names-in-another-case", "nul-in-a-quoted-value"],
)
async def test_a_digest_the_printer_could_read_otherwise_never_reaches_it(bridge, digest):
    """A personal code's holder must not guess the printer's own code through the bridge: a
    header whose names differ only in case (review r4), or with a NUL in a quoted value (found
    after review r6), is refused and counted, not re-signed."""
    camera, printer = bridge
    ok, guess = _signed(PERSONAL)["response"], _signed("00000000")["response"]
    reader, writer = await _connect(camera.listen_port)
    head = f"DESCRIBE {URI} RTSP/1.0\r\nCSeq: 2\r\nAuthorization: Digest {digest(ok, guess)}\r\n\r\n"
    writer.write(head.encode())
    assert await asyncio.wait_for(reader.read(), timeout=5) == b""
    assert b"authorization" not in bytes(printer.received).lower()
    assert len(camera.limiter._recent("127.0.0.1")) == 1


@pytest.mark.asyncio
async def test_a_view_whose_code_goes_is_ended(bridge):
    """Review r2, G07: a renewed or withdrawn code stopped only the next sign-in; the view open
    with it went on. The refresh now ends it, and a view on a code still accepted goes on."""
    camera, _ = bridge
    reader, writer = await _connect(camera.listen_port)
    writer.write(_request(PERSONAL))
    assert b"200 OK" in await _reply(reader)
    kept_reader, kept_writer = await _connect(camera.listen_port)
    kept_writer.write(_request(VP_CODE))
    assert b"200 OK" in await _reply(kept_reader)

    camera.set_codes(list(ACCEPTED), PRINTER_CODE)  # the same codes again: nothing ends
    writer.write(_request(PERSONAL, method="GET_PARAMETER", cseq=3))
    assert b"200 OK" in await _reply(reader)

    camera.set_codes([AcceptedCode(VP_CODE)], PRINTER_CODE)
    assert await asyncio.wait_for(reader.read(), timeout=5) == b""
    kept_writer.write(_request(VP_CODE, method="GET_PARAMETER", cseq=3))
    assert b"200 OK" in await _reply(kept_reader)
    kept_writer.close()


@pytest.mark.asyncio
async def test_a_chamber_view_whose_code_goes_is_ended(certs):
    cert_path, key_path = certs

    async def printer_side(reader, writer):
        await reader.readexactly(80)
        try:
            while not writer.is_closing() and not reader.at_eof():
                writer.write(b"jpeg")
                await writer.drain()
                await asyncio.sleep(0.05)
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(cert_path), str(key_path))
    server = await asyncio.start_server(printer_side, "127.0.0.1", 0, ssl=context)
    camera = _rtsp_bridge(certs, server.sockets[0].getsockname()[1], protocol=CHAMBER)
    task = await _listening(camera)
    try:
        reader, writer = await _connect(camera.listen_port)
        writer.write(_chamber_payload(PERSONAL))
        await writer.drain()
        assert await asyncio.wait_for(reader.readexactly(4), timeout=5) == b"jpeg"

        camera.set_codes([AcceptedCode(VP_CODE)], PRINTER_CODE)

        async def until_ended():
            while await reader.read(65536):
                pass

        await asyncio.wait_for(until_ended(), timeout=5)
        assert camera._signed == {}
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        server.close()


@pytest.mark.asyncio
async def test_new_codes_reach_the_next_sign_in(bridge):
    """A renewed or withdrawn personal code is out as soon as the main process sends the new list."""
    camera, _ = bridge
    camera.set_codes([AcceptedCode(VP_CODE)], PRINTER_CODE)
    reader, writer = await _connect(camera.listen_port)
    writer.write(_request(PERSONAL))
    assert await asyncio.wait_for(reader.read(), timeout=5) == b""

    camera.set_codes([AcceptedCode(VP_CODE), AcceptedCode("33334444", user_id=8)], PRINTER_CODE)
    reader, writer = await _connect(camera.listen_port)
    writer.write(_request("33334444"))
    assert b"200 OK" in await _reply(reader)
    writer.close()


@pytest.mark.asyncio
async def test_a_connection_that_sends_nothing_opens_nothing_and_counts_nothing(certs, monkeypatch):
    from backend.app.services.virtual_printer import camera_bridge

    monkeypatch.setattr(camera_bridge, "FIRST_BYTES_TIMEOUT", 0.2)
    printer = FakePrinter()
    port = await printer.start(*certs)
    camera = _rtsp_bridge(certs, port)
    task = await _listening(camera)
    try:
        reader, _ = await _connect(camera.listen_port)
        assert await asyncio.wait_for(reader.read(), timeout=5) == b""
        assert printer.connections == 0
        assert camera.limiter._recent("127.0.0.1") == []
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await printer.stop()


@pytest.mark.asyncio
async def test_chamber_sign_in_uses_the_printers_code(certs):
    cert_path, key_path = certs
    got = asyncio.get_running_loop().create_future()

    async def printer_side(reader, writer):
        got.set_result(await reader.readexactly(80))
        writer.write(b"jpeg")
        await writer.drain()
        writer.close()

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(cert_path), str(key_path))
    server = await asyncio.start_server(printer_side, "127.0.0.1", 0, ssl=context)
    camera = _rtsp_bridge(certs, server.sockets[0].getsockname()[1], protocol=CHAMBER)
    task = await _listening(camera)
    try:
        reader, writer = await _connect(camera.listen_port)
        writer.write(_chamber_payload(PERSONAL))
        await writer.drain()
        assert await asyncio.wait_for(got, timeout=5) == _chamber_payload(PRINTER_CODE)
        assert await asyncio.wait_for(reader.read(4), timeout=5) == b"jpeg"
        writer.close()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_a_refused_chamber_sign_in_never_reaches_the_printer(certs):
    printer = FakePrinter()
    port = await printer.start(*certs)
    camera = _rtsp_bridge(certs, port, protocol=CHAMBER)
    task = await _listening(camera)
    try:
        reader, writer = await _connect(camera.listen_port)
        writer.write(_chamber_payload("99990000"))
        await writer.drain()
        assert await asyncio.wait_for(reader.read(), timeout=5) == b""
        assert printer.connections == 0
        assert len(camera.limiter._recent("127.0.0.1")) == 1
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await printer.stop()


@pytest.mark.asyncio
async def test_stopping_ends_a_connection_still_open(bridge):
    """The virtual printer stops even while a slicer is watching the camera."""
    camera, _ = bridge
    reader, writer = await _connect(camera.listen_port)
    writer.write(_request(PERSONAL))
    assert b"200 OK" in await _reply(reader)

    await asyncio.wait_for(camera.stop(), timeout=5)
    assert await asyncio.wait_for(reader.read(), timeout=5) == b""


class _LateWriter:
    """The slicer's side of a connection whose TLS handshake ended after the bridge stopped."""

    def __init__(self):
        self.closed = False

    def get_extra_info(self, name):
        return ("127.0.0.1", 50000) if name == "peername" else None

    def is_closing(self):
        return self.closed

    def close(self):
        self.closed = True


@pytest.mark.asyncio
async def test_a_connection_that_arrives_after_stop_opens_nothing(bridge):
    camera, printer = bridge
    await camera.stop()
    reader = asyncio.StreamReader()
    reader.feed_data(_request(PERSONAL))
    reader.feed_eof()
    writer = _LateWriter()

    await asyncio.wait_for(camera._handle(reader, writer), timeout=5)

    assert writer.closed
    assert printer.connections == 0
    assert camera._handlers == set()


@pytest.mark.asyncio
async def test_cancelling_the_bridge_ends_a_connection_still_open(certs):
    """Cancelling the listening task must not wait for the slicer to hang up."""
    printer = FakePrinter()
    port = await printer.start(*certs)
    camera = _rtsp_bridge(certs, port)
    task = await _listening(camera)
    try:
        reader, writer = await _connect(camera.listen_port)
        writer.write(_request(PERSONAL))
        assert b"200 OK" in await _reply(reader)

        task.cancel()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=5)
        assert await asyncio.wait_for(reader.read(), timeout=5) == b""
    finally:
        await printer.stop()


# -- through the real camera worker ---------------------------------------------


@pytest.mark.asyncio
async def test_the_worker_runs_the_bridge_and_takes_new_codes(certs):
    """The lease, the sign-in and the refreshed codes, over the worker's own control channel."""
    from backend.app.services.camera_worker_supervisor import CameraWorkerSupervisor

    cert_path, key_path = certs
    printer = FakePrinter()
    target_port = await printer.start(cert_path, key_path)
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        listen_port = reservation.getsockname()[1]

    supervisor = CameraWorkerSupervisor()
    try:
        await supervisor.start()
        lease_id = await supervisor.start_raw_proxy(
            identity=str(uuid.uuid4()),
            bind_address="127.0.0.1",
            listen_port=listen_port,
            target_host="127.0.0.1",
            target_port=target_port,
            bridge=_bridge_payload(cert_path=str(cert_path), key_path=str(key_path)),
        )
        reader, writer = await _connect(listen_port)
        writer.write(_request(PERSONAL))
        assert b"200 OK" in await _reply(reader)
        writer.close()

        assert await supervisor.update_camera_codes(lease_id, codes=[[VP_CODE, None]], printer_code=PRINTER_CODE)
        reader, writer = await _connect(listen_port)
        writer.write(_request(PERSONAL))
        assert await asyncio.wait_for(reader.read(), timeout=5) == b""
        reader, writer = await _connect(listen_port)
        writer.write(_request(VP_CODE))
        assert b"200 OK" in await _reply(reader)
        writer.close()

        await supervisor.stop_raw_proxy(lease_id)
        assert not await supervisor.update_camera_codes(lease_id, codes=[], printer_code=PRINTER_CODE)
        with pytest.raises(OSError):
            await asyncio.open_connection("127.0.0.1", listen_port)
    finally:
        await supervisor.stop()
        await printer.stop()
    assert PERSONAL.encode() not in printer.received
