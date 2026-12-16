"""Implicit FTPS server for receiving 3MF uploads from slicers.

Implements an implicit FTPS server (TLS from byte 0) that accepts file uploads
from Bambu Studio and OrcaSlicer, matching the real Bambu printer behavior.

Unlike explicit FTPS (AUTH TLS), implicit FTPS wraps the connection in TLS
immediately upon connection, before any FTP commands are exchanged.
"""

import asyncio
import hmac
import logging
import os
import random
import shutil
import ssl
import uuid
import zipfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING

from .lifecycle import (
    TLS_CLOSE_GRACE,
    TLS_HANDSHAKE_TIMEOUT,
    Activities,
    AdmissionClosed,
    Connections,
    PeerDisconnected,
    close_writer,
)
from .sign_in_limit import SIGN_IN_LIMIT, SignInLimiter

if TYPE_CHECKING:
    from .user_codes import Sender

logger = logging.getLogger(__name__)

# Hard cap on a single FTP upload (upstream Bambuddy v0.2.4.5). Server-internal
# DoS guard — a runaway or malicious client can no longer drive RSS/disk to
# exhaustion. Well above any realistic multi-plate .gcode.3mf.
MAX_UPLOAD_BYTES = 4 * 1024 * 1024 * 1024  # 4 GiB

# Default FTP port for Bambu printers (implicit FTPS).
# Must be 990 (same as real printers) to avoid iptables REDIRECT,
# which rewrites the destination IP to the incoming interface's primary
# address - breaking multi-VP setups with different bind IPs.
# Requires CAP_NET_BIND_SERVICE or root.
FTP_PORT = 990

# Every upload is written in a folder of its own, ``incoming/<id>/<name>``: two uploads of one name
# (two slicers, a Send and a Print from two windows) never share a file, and the name stays the
# file's own – the print command is matched by it. The upload's FTP session removes its folder once
# the handler has returned.
INCOMING_DIR = "incoming"

# The folders of the uploads this process is receiving or handing over, across every virtual
# printer and every server instance of one. A starting server clears only the folders not held
# here: what is not, a process that died left behind.
_HELD_ARRIVALS: set[Path] = set()


_ON_WINDOWS = os.name == "nt"
# Characters a Windows file name cannot hold; ``:`` would also name an NTFS stream or a device (``NUL:``).
_WINDOWS_FORBIDDEN = frozenset('<>:"|?*') | frozenset(chr(code) for code in range(32))


def _is_windows_device(path: Path) -> bool:
    r"""Whether the running Windows opens ``path`` as a device, decided by Windows itself: it resolves a device to
    ``\\.\<device>``. Asked of the path the upload is written to, never of a bare name: which names are devices
    depends on the version and on where the name stands (Windows 11 opens only ``NUL`` as a device inside a local
    folder, and none on a network share). False elsewhere."""
    return os.path.abspath(path).startswith("\\\\.\\")


def _names_no_file(arg: str, filename: str, windows: bool, folder: Path) -> str | None:
    """Why a STOR names no ordinary file here, or None. ``filename`` is ``Path(arg).name``, the name the upload is
    stored and handed on under; ``folder`` the upload's own. Everywhere: empty (``.``, ``/``) or ``..``. On Windows
    also a name that is not what the slicer sent after its last separator (a drive, ``A:Frame.gcode.3mf``, or a
    trailing separator, ``Cube:stream/``, would make ``Path`` hand on another name), a character Windows forbids,
    trailing dots or spaces (Windows would store the file without them), or a path Windows opens as a device. On
    Linux and macOS ``Con.gcode.3mf`` is an ordinary file – Bambu Studio names an upload after its project."""
    if filename in ("", ".", ".."):
        return "it names no file"
    if not windows:
        return None
    if filename != arg.replace("\\", "/").rsplit("/", 1)[-1]:
        return "Windows would take another name from it than the one sent"
    if any(char in _WINDOWS_FORBIDDEN for char in filename):
        return "it holds a character Windows does not allow in a file name"
    if filename != filename.rstrip(" ."):
        return "Windows drops its trailing dots and spaces"
    if _is_windows_device(folder / filename):  # SEC-PATH-OK: filename is a basename, "" "." ".." refused above
        return "Windows opens it as a device"
    return None


def _clear_unheld_arrivals(upload_dir: Path) -> None:
    """Remove what no upload of this process holds: unheld upload folders, and the files an
    earlier version wrote straight into ``upload_dir`` (``cache`` and other folders stay).

    Best effort: what cannot be listed or removed (read-only, held by a virus scanner, written by
    another user) is logged and left – a leftover never stops the virtual printer from starting.
    """

    def entries(folder: Path) -> list[Path]:
        try:
            return list(folder.iterdir()) if folder.is_dir() else []
        except OSError as e:
            logger.warning("Could not list %s to clear old uploads: %s", folder, e)
            return []

    def remove(entry: Path, *, files_only: bool = False) -> None:
        # The kind is read inside the guard too: ``is_file`` / ``is_dir`` let EACCES, EIO and ESTALE
        # through (a link into a folder the service may not open, a network share).
        try:
            if files_only and not entry.is_file():
                return
            if entry.is_dir():
                shutil.rmtree(entry)
            else:
                entry.unlink(missing_ok=True)
        except OSError as e:
            logger.warning("Could not remove the old upload %s: %s", entry, e)

    incoming = upload_dir / INCOMING_DIR  # SEC-PATH-OK: INCOMING_DIR is this module's constant
    for folder in entries(incoming):
        if folder not in _HELD_ARRIVALS:
            remove(folder)
    for entry in entries(upload_dir):
        remove(entry, files_only=True)


class FTPSession:
    """Handles a single FTP client session."""

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        upload_dir: Path,
        access_code: str,
        ssl_context: ssl.SSLContext,
        on_file_received: Callable[..., object] | None,
        passive_port_range: tuple[int, int] = (50000, 51000),
        pasv_address: str = "",
        bind_address: str = "0.0.0.0",  # nosec B104
        vp_name: str = "",
        on_upload_start: Callable[[], None] | None = None,
        on_upload_end: Callable[[], None] | None = None,
        activities: Activities | None = None,
        authenticate_user: "Callable[[str], Awaitable[Sender | None]] | None" = None,
        limiter: SignInLimiter | None = None,
    ):
        self.reader = reader
        self.writer = writer
        self.upload_dir = upload_dir
        self.access_code = access_code
        self.ssl_context = ssl_context
        self.on_file_received = on_file_received
        # Bracketing callbacks fired around every STOR (success OR failure) so
        # the MQTT side can tell whether an upload is actually in flight and
        # avoid advertising a stale PREPARE ("busy with another print job").
        self.on_upload_start = on_upload_start
        self.on_upload_end = on_upload_end
        self.activities = activities or Activities()
        self.passive_port_range = passive_port_range
        self.pasv_address = pasv_address
        self.bind_address = bind_address
        self.vp_name = vp_name
        self._log_prefix = f"[{vp_name}] " if vp_name else ""

        # A personal access code (``user_codes``): who it stands for, or None.
        self.authenticate_user = authenticate_user
        self.limiter = limiter or SIGN_IN_LIMIT

        self.data_connections = Connections()
        self.authenticated = False
        # The person whose personal code signed in; None for the virtual printer's own code.
        self.sender: Sender | None = None
        self.username: str | None = None
        self.current_dir = upload_dir
        self.transfer_type = "A"  # ASCII by default
        self.data_server: asyncio.Server | None = None
        self.data_port: int | None = None

        # For data transfer coordination
        self._data_reader: asyncio.StreamReader | None = None
        self._data_writer: asyncio.StreamWriter | None = None
        self._data_connected = asyncio.Event()
        self._transfer_done = asyncio.Event()

        peername = writer.get_extra_info("peername")
        self.remote_ip = peername[0] if peername else "unknown"

    async def send(self, code: int, message: str) -> None:
        """Send an FTP response."""
        response = f"{code} {message}\r\n"
        logger.debug("%sFTP -> %s: %s", self._log_prefix, self.remote_ip, response.strip())
        try:
            self.writer.write(response.encode("utf-8"))
            await self.writer.drain()
        except OSError as exc:
            raise PeerDisconnected(type(exc).__name__) from exc

    async def handle(self) -> None:
        """Handle the FTP session."""
        try:
            # Send welcome banner
            await self.send(220, "BamDude Virtual Printer FTP ready")

            while True:
                try:
                    line = await asyncio.wait_for(
                        self.reader.readline(),
                        timeout=300,  # 5 minute timeout
                    )
                except TimeoutError:
                    logger.debug("%sFTP session timeout from %s", self._log_prefix, self.remote_ip)
                    break

                if not line:
                    break

                try:
                    command_line = line.decode("utf-8").strip()
                except UnicodeDecodeError:
                    command_line = line.decode("latin-1").strip()

                if not command_line:
                    continue

                # Never log passwords
                if command_line.upper().startswith("PASS"):
                    logger.debug("%sFTP <- %s: PASS ********", self._log_prefix, self.remote_ip)
                else:
                    logger.debug("%sFTP <- %s: %s", self._log_prefix, self.remote_ip, command_line)

                # Parse command and argument
                parts = command_line.split(" ", 1)
                cmd = parts[0].upper()
                arg = parts[1] if len(parts) > 1 else ""

                # Dispatch command
                handler = getattr(self, f"cmd_{cmd}", None)
                if handler:
                    await handler(arg)
                else:
                    logger.debug("%sFTP command not implemented: %s", self._log_prefix, cmd)
                    await self.send(502, f"Command {cmd} not implemented")

        except asyncio.CancelledError:
            logger.info("%sFTP session cancelled from %s", self._log_prefix, self.remote_ip)
        except PeerDisconnected as exc:
            logger.info("%sFTP peer disconnected from %s: %s", self._log_prefix, self.remote_ip, exc)
        except Exception as e:
            logger.error("%sFTP session error from %s: %s", self._log_prefix, self.remote_ip, e)
        finally:
            logger.info("%sFTP session ended from %s", self._log_prefix, self.remote_ip)
            await self._cleanup()

    async def _cleanup(self):
        await self._close_data_connection()
        await self.data_connections.disconnect()
        await close_writer(self.writer)

    async def cmd_USER(self, arg: str) -> None:
        """Handle USER command."""
        self.username = arg
        if arg.lower() == "bblp":
            await self.send(331, "Password required")
        else:
            await self.send(530, "Invalid user")

    async def cmd_PASS(self, arg: str) -> None:
        """Handle PASS command."""
        if not (self.username and self.username.lower() == "bblp"):
            await self.send(503, "Login with USER first")
            return
        if self.authenticated:
            # One sign-in per session: no guessing on a session already in (upstream #1430).
            await self.send(503, "Already logged in")
            return
        # Counted before the code is checked, so sign-ins in parallel cannot all pass the limit
        # first; one that succeeds takes back only its own attempt (``sign_in_limit``).
        if not self.limiter.admit(self.remote_ip):
            await self.send(530, "Login incorrect")
            logger.warning("%sFTP login from %s refused: too many failed attempts", self._log_prefix, self.remote_ip)
            return
        # Constant-time compare closes the access-code timing side-channel.
        sender = None
        ok = hmac.compare_digest(arg, self.access_code)
        if not ok and self.authenticate_user is not None:
            sender = await self.authenticate_user(arg)
            ok = sender is not None
        if ok:
            self.authenticated = True
            self.sender = sender
            self.limiter.release(self.remote_ip)
            await self.send(230, "Login successful")
            if sender is None:
                logger.info("%sFTP login from %s", self._log_prefix, self.remote_ip)
            else:
                logger.info("%sFTP login from %s as user %s", self._log_prefix, self.remote_ip, sender.user_id)
        else:
            await self.send(530, "Login incorrect")
            logger.warning("%sFTP failed login from %s (access code mismatch)", self._log_prefix, self.remote_ip)

    async def cmd_SYST(self, arg: str) -> None:
        """Handle SYST command."""
        await self.send(215, "UNIX Type: L8")

    async def cmd_FEAT(self, arg: str) -> None:
        """Handle FEAT command."""
        features = [
            "211-Features:",
            " PASV",
            " EPSV",
            " UTF8",
            " SIZE",
            "211 End",
        ]
        for line in features[:-1]:
            self.writer.write(f"{line}\r\n".encode())
        await self.writer.drain()
        self.writer.write(f"{features[-1]}\r\n".encode())
        await self.writer.drain()

    async def cmd_PWD(self, arg: str) -> None:
        """Handle PWD command."""
        if not self.authenticated:
            await self.send(530, "Not logged in")
            return
        await self.send(257, '"/" is current directory')

    async def cmd_CWD(self, arg: str) -> None:
        """Handle CWD command."""
        if not self.authenticated:
            await self.send(530, "Not logged in")
            return
        # Accept any directory change (we use a flat structure)
        await self.send(250, "Directory changed")

    async def cmd_TYPE(self, arg: str) -> None:
        """Handle TYPE command."""
        if not self.authenticated:
            await self.send(530, "Not logged in")
            return
        if arg.upper() in ("A", "I"):
            self.transfer_type = arg.upper()
            type_name = "ASCII" if arg.upper() == "A" else "Binary"
            await self.send(200, f"Type set to {type_name}")
        else:
            await self.send(504, "Type not supported")

    async def _bind_passive_port(self) -> bool:
        """Try to bind a passive data port with retries.

        Returns True if a port was successfully bound, False otherwise.
        Sets self.data_server and self.data_port on success.
        """
        port_min, port_max = self.passive_port_range
        for attempt in range(10):
            port = random.randint(port_min, port_max)
            try:
                self.data_server = await asyncio.start_server(
                    self._handle_data_connection,
                    self.bind_address,
                    port,
                    ssl=self.ssl_context,
                    ssl_handshake_timeout=TLS_HANDSHAKE_TIMEOUT,
                    ssl_shutdown_timeout=TLS_CLOSE_GRACE,
                )
                self.data_port = port
                return True
            except OSError:
                logger.debug("FTP passive port %s in use, retrying (%s/10)", port, attempt + 1)
        return False

    async def cmd_EPSV(self, arg: str) -> None:
        """Handle EPSV command - Extended Passive Mode (IPv6 compatible)."""
        if not self.authenticated:
            await self.send(530, "Not logged in")
            return

        # Close any existing data connection/server
        await self._close_data_connection()

        # Reset connection state for the new transfer
        self._data_connected.clear()
        self._data_reader = None
        self._data_writer = None
        self._transfer_done = asyncio.Event()

        if await self._bind_passive_port():
            # EPSV response format: 229 Entering Extended Passive Mode (|||port|)
            await self.send(229, f"Entering Extended Passive Mode (|||{self.data_port}|)")
            logger.info("FTP EPSV listening on port %s", self.data_port)
        else:
            logger.error("Failed to bind any passive port for EPSV")
            await self.send(425, "Cannot open data connection")

    async def cmd_PASV(self, arg: str) -> None:
        """Handle PASV command - set up passive data connection."""
        if not self.authenticated:
            await self.send(530, "Not logged in")
            return

        # Close any existing data connection/server
        await self._close_data_connection()

        # Reset connection state for the new transfer
        self._data_connected.clear()
        self._data_reader = None
        self._data_writer = None
        self._transfer_done = asyncio.Event()

        if await self._bind_passive_port():
            # Determine the IP to advertise in PASV response
            if self.pasv_address:
                # Explicit override (e.g., for Docker bridge mode behind NAT)
                ip = self.pasv_address
            else:
                # Use the local IP of the control connection
                sockname = self.writer.get_extra_info("sockname")
                ip = sockname[0] if sockname else "127.0.0.1"
                # 0.0.0.0 is not routable - fall back to control connection IP
                if ip == "0.0.0.0":  # nosec B104
                    ip = "127.0.0.1"

            # Format IP and port for PASV response
            ip_parts = ip.split(".")
            port_hi = self.data_port // 256
            port_lo = self.data_port % 256

            await self.send(
                227,
                f"Entering Passive Mode ({ip_parts[0]},{ip_parts[1]},{ip_parts[2]},{ip_parts[3]},{port_hi},{port_lo})",
            )
            logger.info("FTP PASV listening on %s:%s", ip, self.data_port)
        else:
            logger.error("Failed to bind any passive port for PASV")
            await self.send(425, "Cannot open data connection")

    async def _handle_data_connection(self, reader, writer):
        with self.data_connections.track(writer):
            await self._owned_handle_data_connection(reader, writer)

    async def _owned_handle_data_connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Handle incoming data connection (used by PASV/EPSV).

        This callback stays alive until the transfer completes to ensure the
        asyncio task holds strong references to the reader/writer throughout
        the data transfer.  If the callback returned immediately, the task
        would complete and the StreamReaderProtocol could release its strong
        reader reference, potentially destabilising the connection.
        """
        # Reject duplicate connections - only one data connection per transfer
        if self._data_reader is not None:
            logger.warning("FTP rejecting duplicate data connection from %s", self.remote_ip)
            try:
                writer.close()
                await close_writer(writer)
            except OSError:
                pass
            return

        # Log TLS details for debugging
        ssl_obj = writer.get_extra_info("ssl_object")
        if ssl_obj:
            logger.info(
                f"FTP data TLS from {self.remote_ip}: cipher={ssl_obj.cipher()}, "
                f"version={ssl_obj.version()}, session_reused={ssl_obj.session_reused}"
            )
        else:
            logger.warning("FTP data connection from %s has no SSL!", self.remote_ip)

        logger.info("FTP data connection established from %s", self.remote_ip)
        self._data_reader = reader
        self._data_writer = writer

        # Stop accepting further connections on the passive port
        if self.data_server:
            self.data_server.close()

        self._data_connected.set()

        # Keep this callback alive until the transfer command (STOR/RETR)
        # finishes. This ensures the asyncio server-handler task holds strong
        # references to reader/writer for the entire transfer lifetime.
        await self._transfer_done.wait()

    async def _close_data_connection(self) -> None:
        """Close the data connection and server."""
        had_connection = self._data_writer is not None or self.data_server is not None

        # Signal the _handle_data_connection callback to return, allowing
        # its asyncio task to complete cleanly.
        self._transfer_done.set()

        if self._data_writer:
            try:
                self._data_writer.close()
                await close_writer(self._data_writer)
            except OSError:
                pass  # Best-effort data writer cleanup; peer may have closed already
            self._data_writer = None
            self._data_reader = None

        if self.data_server:
            try:
                self.data_server.close()
                await self.data_server.wait_closed()
            except OSError:
                pass  # Best-effort data server shutdown; port may already be released
            self.data_server = None

        # Only delay if we actually closed something
        if had_connection:
            await asyncio.sleep(0.1)

    async def _notify_upload_start(self) -> None:
        """Fire the on_upload_start callback (sync or coroutine), best-effort."""
        if not self.on_upload_start:
            return
        try:
            result = self.on_upload_start()
            if asyncio.iscoroutine(result):
                await result
        except Exception as e:
            logger.debug("%supload-start callback error: %s", self._log_prefix, e)

    async def _notify_upload_end(self) -> None:
        """Fire the on_upload_end callback (sync or coroutine), best-effort."""
        if not self.on_upload_end:
            return
        try:
            result = self.on_upload_end()
            if asyncio.iscoroutine(result):
                await result
        except Exception as e:
            logger.debug("%supload-end callback error: %s", self._log_prefix, e)

    async def cmd_STOR(self, arg: str) -> None:
        try:
            with self.activities.business():
                await self._receive_file(arg)
        except AdmissionClosed:
            await self.send(421, "Virtual printer is stopping")

    async def _receive_file(self, arg: str) -> None:
        """Handle STOR command - receive file upload."""
        if not self.authenticated:
            await self.send(530, "Not logged in")
            return

        if not self.data_server and not self._data_connected.is_set():
            await self.send(425, "Use PASV first")
            return

        # Bracket the whole transfer: ``_notify_upload_end`` MUST run on every
        # exit path (timeout, transfer error, write failure, success) so the
        # MQTT side's in-flight-upload counter is balanced and a failed upload
        # can't leave the slicer reading "busy with another print job".
        await self._notify_upload_start()
        # Held before the folder exists, so a server starting meanwhile never clears it.
        arrival = self.upload_dir / INCOMING_DIR / uuid.uuid4().hex  # SEC-PATH-OK: a constant and a generated id
        _HELD_ARRIVALS.add(arrival)
        try:
            filename = Path(arg).name  # Sanitize filename
            # ``.name`` is ``..`` for ``..`` and empty for ``.`` or ``/``; on Windows a name other than the one
            # sent, a forbidden character, a trailing dot or a device names no file either (``_names_no_file``).
            refusal = _names_no_file(arg, filename, _ON_WINDOWS, arrival)
            if refusal is not None:
                logger.warning("FTP upload %r from %s refused: %s", arg, self.remote_ip, refusal)
                await self.send(553, "File name not allowed")
                await self._close_data_connection()
                return
            file_path = (
                arrival / filename
            )  # SEC-PATH-OK: filename = Path(arg).name, a basename; "", "." and ".." are refused above

            logger.info("FTP receiving file: %s from %s", filename, self.remote_ip)

            await self.send(150, f"Opening data connection for {filename}")

            # Wait for data connection to be established (client connects after 150)
            try:
                await asyncio.wait_for(self._data_connected.wait(), timeout=30)
            except TimeoutError:
                logger.error("FTP data connection timeout - client didn't connect")
                await self.send(425, "Data connection timeout")
                await self._close_data_connection()
                return

            if not self._data_reader:
                await self.send(425, "Data connection failed")
                await self._close_data_connection()
                return

            # Receive + stream each chunk straight to disk (upstream v0.2.4.5)
            # instead of buffering the whole upload in a list then joining —
            # peak RSS drops from ~2× file size to one 64 KiB chunk, so a
            # multi-GB .gcode.3mf can't OOM a low-memory host. MAX_UPLOAD_BYTES
            # caps a runaway/malicious upload; on any failure the partial file
            # is unlinked so it can't masquerade as a complete upload.
            total_received = 0
            write_failed: Exception | None = None
            try:
                arrival.mkdir(parents=True)
                with file_path.open("wb") as f:
                    while True:
                        chunk = await asyncio.wait_for(self._data_reader.read(65536), timeout=60)
                        if not chunk:
                            break
                        total_received += len(chunk)
                        if total_received > MAX_UPLOAD_BYTES:
                            raise OSError(f"upload exceeded size cap ({total_received} > {MAX_UPLOAD_BYTES} bytes)")
                        f.write(chunk)
                        logger.debug("FTP received chunk: %s bytes (total: %s)", len(chunk), total_received)
            except TimeoutError:
                logger.error("FTP data transfer timeout after %s bytes for %s", total_received, filename)
                write_failed = TimeoutError("Transfer timeout")
            except Exception as e:
                logger.error(
                    "FTP data transfer error after %s bytes for %s: %s(%s)",
                    total_received,
                    filename,
                    type(e).__name__,
                    e,
                )
                write_failed = e

            # Close data connection
            await self._close_data_connection()

            if write_failed is not None:
                try:
                    file_path.unlink(missing_ok=True)
                except OSError:
                    pass
                await self.send(426, f"Transfer failed: {write_failed}")
                return

            # Defense in depth (#1896): a clean read-loop EOF does NOT prove the
            # upload arrived intact. Under uvloop, the SSL layer can silently drop
            # already-received but still-buffered data when the client closes the
            # data connection without a TLS close_notify (a "ragged EOF") while the
            # transport is flow-control-paused on slow storage — read() then returns
            # b"" and we would otherwise reply 226 for a tail-truncated file, archive
            # it, queue it, and forward the corrupt job to the real printer.
            #
            # Bambu 3MF uploads are ZIP containers whose End-Of-Central-Directory
            # record sits at the very end of the file, so any lost tail makes the
            # archive impossible to open. Verify that before acknowledging success:
            # a truncated file is treated exactly like a failed transfer (426 +
            # drop) so the slicer surfaces an actionable send error instead of the
            # printer choking on a half-written job later. Only ZIP-based (.3mf)
            # uploads are validated — other filetypes keep the prior pass-through
            # behaviour. Reading the central directory is O(dir), not O(file): no
            # decompression, negligible next to the write loop above.
            if filename.lower().endswith(".3mf"):
                try:
                    with zipfile.ZipFile(file_path) as zf:
                        zf.namelist()
                except Exception as e:
                    logger.error(
                        "FTP upload of %s is a corrupt/truncated 3MF (%s bytes): %s(%s) — "
                        "rejecting with 426 instead of archiving a broken file",
                        filename,
                        total_received,
                        type(e).__name__,
                        e,
                    )
                    try:
                        file_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                    await self.send(426, "Transfer failed: uploaded 3MF is incomplete or corrupt")
                    return

            logger.info("FTP saved file: %s (%s bytes)", file_path, total_received)
            await self.send(226, "Transfer complete")

            # Notify callback
            if self.on_file_received:
                try:
                    # With the sender only when a personal code signed in, so a callback that
                    # takes just (path, ip) keeps working.
                    if self.sender is None:
                        result = self.on_file_received(file_path, self.remote_ip)
                    else:
                        result = self.on_file_received(file_path, self.remote_ip, sender=self.sender)
                    if asyncio.iscoroutine(result):
                        await result
                except Exception as e:
                    logger.error("File received callback error: %s", e)
        finally:
            # The handler has returned (or never ran): nothing reads this upload's folder any more.
            shutil.rmtree(arrival, ignore_errors=True)
            _HELD_ARRIVALS.discard(arrival)
            await self._notify_upload_end()

    async def cmd_SIZE(self, arg: str) -> None:
        """Handle SIZE command."""
        if not self.authenticated:
            await self.send(530, "Not logged in")
            return
        # We don't store files for SIZE queries
        await self.send(550, "File not found")

    async def cmd_QUIT(self, arg: str) -> None:
        """Handle QUIT command."""
        await self.send(221, "Goodbye")
        raise asyncio.CancelledError()

    async def cmd_NOOP(self, arg: str) -> None:
        """Handle NOOP command."""
        await self.send(200, "OK")

    async def cmd_OPTS(self, arg: str) -> None:
        """Handle OPTS command."""
        if arg.upper().startswith("UTF8"):
            await self.send(200, "UTF8 mode enabled")
        else:
            await self.send(501, "Option not supported")

    async def cmd_PBSZ(self, arg: str) -> None:
        """Handle PBSZ (Protection Buffer Size) command.

        Required for FTP security extensions. With TLS, buffer size is 0.
        """
        await self.send(200, "PBSZ=0")

    async def cmd_PROT(self, arg: str) -> None:
        """Handle PROT (Data Channel Protection Level) command.

        P = Private (encrypted), which we always use with implicit FTPS.
        """
        if arg.upper() == "P":
            await self.send(200, "Protection level set to Private")
        elif arg.upper() == "C":
            # Clear (unprotected) - we don't support this
            await self.send(536, "Protection level C not supported")
        else:
            await self.send(504, f"Protection level {arg} not supported")

    async def cmd_MKD(self, arg: str) -> None:
        """Handle MKD (Make Directory) command."""
        if not self.authenticated:
            await self.send(530, "Not logged in")
            return
        # We don't really create directories, just pretend it works
        await self.send(257, f'"{arg}" directory created')

    async def cmd_LIST(self, arg: str) -> None:
        """Handle LIST command - list directory contents."""
        if not self.authenticated:
            await self.send(530, "Not logged in")
            return
        # We don't support listing, return empty
        await self.send(150, "Opening data connection")
        await self.send(226, "Transfer complete")


PASSIVE_PORT_BASE = 50000
PASSIVE_SLICE_SIZE = 10
PASSIVE_MAX_SLOTS = 100


def compute_passive_port_slice(vp_id: int) -> tuple[int, int]:
    """Return the (min, max) passive-mode data port range for VP ``vp_id``.

    Each VP gets a unique non-overlapping slice so bridge-mode Docker users only
    need to expose ``PASSIVE_SLICE_SIZE * <vp count>`` ports instead of the full
    historical 1001-port pool (#1646 — a wide pool × Docker's default userland
    proxy spawned ~2000 host processes at ~3.5 GB RAM). ``vp_id`` is taken modulo
    ``PASSIVE_MAX_SLOTS`` so installs that have churned through many VPs over time
    still produce a valid in-range slice; a same-slot collision falls back to the
    existing per-session 10-attempt random retry (the pre-#1646 behaviour), which
    recovers gracefully.
    """
    slot = (max(vp_id, 1) - 1) % PASSIVE_MAX_SLOTS
    port_min = PASSIVE_PORT_BASE + slot * PASSIVE_SLICE_SIZE
    port_max = port_min + PASSIVE_SLICE_SIZE - 1
    return port_min, port_max


class VirtualPrinterFTPServer:
    """Implicit FTPS server that accepts uploads from slicers.

    Each VP is given a small non-overlapping passive-mode data-port slice via
    ``passive_port_min``/``passive_port_max`` (typically computed by
    ``compute_passive_port_slice(vp_id)`` at the call site). The slice is
    intentionally narrow — 10 ports per VP fits Bambu-style one-passive-socket-
    per-upload sessions with safe headroom, and bridge-mode docker setups only
    have to expose ``N_vps * 10`` ports instead of the historical 1001-port
    pool (#1646).
    """

    def __init__(
        self,
        upload_dir: Path,
        access_code: str,
        cert_path: Path,
        key_path: Path,
        port: int = FTP_PORT,
        on_file_received: Callable[..., object] | None = None,
        bind_address: str = "0.0.0.0",  # nosec B104
        vp_name: str = "",
        on_upload_start: Callable[[], None] | None = None,
        on_upload_end: Callable[[], None] | None = None,
        activities: Activities | None = None,
        passive_port_min: int = PASSIVE_PORT_BASE,
        passive_port_max: int = PASSIVE_PORT_BASE + PASSIVE_SLICE_SIZE - 1,
        authenticate_user: "Callable[[str], Awaitable[Sender | None]] | None" = None,
        limiter: SignInLimiter | None = None,
    ):
        """Initialize the FTPS server.

        Args:
            upload_dir: Directory to store uploaded files
            access_code: Password for authentication (bblp user)
            cert_path: Path to TLS certificate file
            key_path: Path to TLS private key file
            port: Port to listen on (default 990)
            on_file_received: Callback when file upload completes (path, source_ip)
            bind_address: IP address to bind to (default 0.0.0.0)
            vp_name: Virtual printer name for log identification
            on_upload_start: Callback fired when a STOR begins (no args)
            on_upload_end: Callback fired when a STOR ends, success or failure (no args)
            passive_port_min: Low end of this VP's passive-mode data port slice
                (inclusive). Per-VP slicing eliminates cross-VP collisions on
                shared 0.0.0.0 binds without paying for a 1001-port pool (#1646).
            passive_port_max: High end of the slice (inclusive). Defaults produce
                a 10-port window starting at PASSIVE_PORT_BASE.
            authenticate_user: Who a personal access code stands for, or None (``user_codes``).
            limiter: Sign-in attempts per IP; the one shared by every VP by default.
        """
        self.upload_dir = upload_dir
        self.access_code = access_code
        self.cert_path = cert_path
        self.key_path = key_path
        self.port = port
        self.on_file_received = on_file_received
        self.bind_address = bind_address
        self.vp_name = vp_name
        self.on_upload_start = on_upload_start
        self.on_upload_end = on_upload_end
        self.activities = activities or Activities()
        self.passive_port_min = passive_port_min
        self.passive_port_max = passive_port_max
        self.authenticate_user = authenticate_user
        self.limiter = limiter
        self._server: asyncio.Server | None = None
        self._running = False
        self._ssl_context: ssl.SSLContext | None = None
        self.connections = Connections()
        self._sessions = set()
        self._stop_task = None
        self._active_sessions: list[asyncio.Task] = []
        # Set once the listening socket is bound (V6 readiness barrier).
        self.ready = asyncio.Event()
        # Override PASV response IP for Docker bridge mode / NAT environments
        self._pasv_address = os.environ.get("VIRTUAL_PRINTER_PASV_ADDRESS", "")

    async def start(self) -> None:
        """Start the implicit FTPS server."""
        if self.activities.closed or self._running:
            return

        logger.info("[%s] Starting virtual printer implicit FTPS on %s:%s", self.vp_name, self.bind_address, self.port)

        # Ensure upload directory exists
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        # ``cache`` comes from upstream; no upload uses it (``CWD`` accepts any folder), so a folder
        # that cannot be made or read – a network data folder answering EIO – never stops the server.
        cache_dir = self.upload_dir / "cache"
        try:
            cache_dir.mkdir(exist_ok=True)
        except OSError as e:
            logger.warning("[%s] Could not make %s: %s", self.vp_name, cache_dir, e)
        await asyncio.to_thread(_clear_unheld_arrivals, self.upload_dir)

        # Create SSL context for implicit FTPS (TLS from byte 0)
        self._ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._ssl_context.load_cert_chain(str(self.cert_path), str(self.key_path))
        self._ssl_context.minimum_version = ssl.TLSVersion.TLSv1_2
        self._ssl_context.maximum_version = ssl.TLSVersion.TLSv1_2

        # Keep the historical HIGH:!aNULL:!MD5:!RC4 baseline (a strict superset —
        # never narrow a compat surface without proof) but additionally pin the
        # plain-RSA AES-GCM suites real Bambu printers offer, so a hardened
        # crypto policy that strips them from HIGH can't break the FTPS upload
        # handshake (#1610).
        self._ssl_context.set_ciphers("HIGH:AES256-GCM-SHA384:AES128-GCM-SHA256:!aNULL:!MD5:!RC4")

        logger.info("FTP SSL context created with standard settings")

        try:
            # Create server with SSL - TLS handshake happens before any FTP data
            self._server = await asyncio.start_server(
                self._handle_client,
                self.bind_address,
                self.port,
                ssl=self._ssl_context,
                ssl_handshake_timeout=TLS_HANDSHAKE_TIMEOUT,
                ssl_shutdown_timeout=TLS_CLOSE_GRACE,
            )
            if self.activities.closed:
                self._server.close()
                await self._server.wait_closed()
                return
            self._running = True
            self.ready.set()

            logger.info("Implicit FTPS server started on port %s", self.port)
            logger.info(
                "FTP passive data port range: %s-%s",
                self.passive_port_min,
                self.passive_port_max,
            )
            if self._pasv_address:
                logger.info("FTP PASV address override: %s", self._pasv_address)

            async with self._server:
                await self._server.serve_forever()

        except OSError as e:
            if e.errno == 98:  # Address already in use
                logger.error("[%s] FTP port %s is already in use", self.vp_name, self.port)
            else:
                logger.error("[%s] FTP server error: %s", self.vp_name, e)
        except asyncio.CancelledError:
            logger.debug("FTP server task cancelled")
        except Exception as e:
            logger.error("[%s] FTP server error: %s", self.vp_name, e)
        finally:
            await self.stop()

    async def _handle_client(self, reader, writer):
        with self.connections.track(writer):
            if self.activities.closed:
                await close_writer(writer)
                return
            await self._owned_handle_client(reader, writer)

    async def _owned_handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Handle a new FTP client connection."""
        peername = writer.get_extra_info("peername")
        log_prefix = f"[{self.vp_name}] " if self.vp_name else ""
        logger.info("%sFTP connection from %s", log_prefix, peername)

        session = FTPSession(
            reader=reader,
            writer=writer,
            upload_dir=self.upload_dir,
            access_code=self.access_code,
            ssl_context=self._ssl_context,
            on_file_received=self.on_file_received,
            activities=self.activities,
            passive_port_range=(self.passive_port_min, self.passive_port_max),
            pasv_address=self._pasv_address,
            bind_address=self.bind_address,
            vp_name=self.vp_name,
            on_upload_start=self.on_upload_start,
            on_upload_end=self.on_upload_end,
            authenticate_user=self.authenticate_user,
            limiter=self.limiter,
        )

        # Track the session task so we can cancel it on stop
        self._sessions.add(session)
        task = asyncio.current_task()
        if task:
            self._active_sessions.append(task)
        try:
            await session.handle()
        finally:
            if task and task in self._active_sessions:
                self._active_sessions.remove(task)
            self._sessions.discard(session)

    def close_admission(self):
        self.activities.closing = True
        self.ready.clear()
        if self._server:
            self._server.close()

    async def stop(self):
        if self._stop_task is None:
            self.close_admission()
            self._stop_task = asyncio.create_task(self._stop_owned())
        await asyncio.shield(self._stop_task)

    async def _stop_owned(self):
        await self.activities.join()
        self._running = False
        await asyncio.gather(*(s._cleanup() for s in tuple(self._sessions)))
        await self.connections.disconnect()
        if self._server:
            await self._server.wait_closed()
            self._server = None
