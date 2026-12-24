"""Whether slicers trust a virtual printer's certificate (upstream #4030).

A slicer without the BamDude CA (or on a computer with a wrong clock) ends the TLS handshake with an alert
and shows only ``code=-1``. Inside ``asyncio.start_server(ssl=...)`` that alert is dropped silently: no log
line, and the connection handler never runs. The listeners a slicer meets first – discovery (3002), MQTT and
the proxy mode's MQTT – therefore accept plain TCP and run the handshake here, under the same time limits; the
last refusal and the last completed handshake of each port are remembered for the setup check. FTPS and the
camera bridge come after a trusted MQTT session and keep ``ssl=``.

Observation only: nothing here admits, refuses or ends a connection that the listener would have treated
otherwise. In memory only, and a listener that starts forgets its port: the certificate may be another one.
"""

import asyncio
import contextlib
import logging
import ssl
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from .lifecycle import TLS_CLOSE_GRACE, TLS_HANDSHAKE_TIMEOUT

logger = logging.getLogger(__name__)

# The alerts of a client that refuses the server's certificate: a CA it does not have, a certificate outside
# its validity (a wrong clock), or one it rejects for another reason.
_REFUSALS = frozenset(
    {
        "TLSV1_ALERT_UNKNOWN_CA",
        "SSLV3_ALERT_BAD_CERTIFICATE",
        "SSLV3_ALERT_CERTIFICATE_UNKNOWN",
        "SSLV3_ALERT_CERTIFICATE_EXPIRED",
    }
)

Handler = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


@dataclass(frozen=True)
class TlsEvent:
    at: float  # time.time()
    client: str
    reason: str | None = None


_refused: dict[tuple[str, int], TlsEvent] = {}
_completed: dict[tuple[str, int], TlsEvent] = {}
# The computers whose refusal the log has named already.
_named: dict[tuple[str, int], set[str]] = {}


def reset() -> None:
    """Forget everything (tests)."""
    _refused.clear()
    _completed.clear()
    _named.clear()


def verdict(bind_address: str, control_port: int) -> tuple[bool, TlsEvent] | None:
    """Whether the last slicer at ``bind_address`` trusted the certificate, and that handshake; None when
    nothing is known.

    Only a session on ``control_port`` proves trust: a slicer may take any certificate on the discovery
    port, which it asks again and again. A refusal counts until its own port, or the control port, completes
    a later handshake.
    """
    trusted = _completed.get((bind_address, control_port))
    standing = []
    for key, refusal in _refused.items():
        later = (_completed.get(key), trusted)
        if key[0] == bind_address and not any(done is not None and done.at >= refusal.at for done in later):
            standing.append(refusal)
    if standing:
        return False, max(standing, key=lambda refusal: refusal.at)
    return None if trusted is None else (True, trusted)


def _note_refusal(key: tuple[str, int], label: str, client: str, reason: str) -> None:
    _refused[key] = TlsEvent(time.time(), client, reason)
    # A slicer tries again every few seconds: each computer is named once, and again after a success of its own.
    named = _named.setdefault(key, set())
    again = client in named
    named.add(client)
    logger.log(
        logging.DEBUG if again else logging.WARNING,
        "%s: the slicer at %s refused this virtual printer's certificate (%s). It does not trust the BamDude CA, "
        "or its computer's clock is wrong; the slicer shows code=-1.",
        label,
        client,
        reason,
    )


def _note_success(key: tuple[str, int], client: str) -> None:
    _completed[key] = TlsEvent(time.time(), client)
    _named.get(key, set()).discard(client)


def tls_handler(context: ssl.SSLContext, handler: Handler, bind_address: str, port: int, label: str) -> Handler:
    """A handler for ``start_server`` WITHOUT ``ssl=``: the TLS handshake, then ``handler`` over TLS.

    Any other failed handshake (a port probe, plain data, a client that goes away) says nothing about trust.
    """
    key = (bind_address, port)
    _refused.pop(key, None)
    _completed.pop(key, None)
    _named.pop(key, None)

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        client = str(peer[0]) if peer else "unknown"
        try:
            await writer.start_tls(
                context, ssl_handshake_timeout=TLS_HANDSHAKE_TIMEOUT, ssl_shutdown_timeout=TLS_CLOSE_GRACE
            )
        except (OSError, EOFError) as exc:  # ssl.SSLError and TimeoutError are OSErrors
            reason = getattr(exc, "reason", None)
            if reason in _REFUSALS:
                _note_refusal(key, label, client, reason)
            else:
                logger.debug("%s: TLS handshake with %s did not complete: %s", label, client, type(exc).__name__)
            with contextlib.suppress(Exception):
                writer.close()
            return
        _note_success(key, client)
        await handler(reader, writer)

    return handle
