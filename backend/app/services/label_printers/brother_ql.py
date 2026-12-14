"""Brother QL raster protocol over TCP 9100 (upstream #3612, #3833, #3937), QL-600/800/810W/820NWB.

Written against Brother's "Raster Command Reference QL-800/810W/820NWB" and checked
byte for byte against brother_ql's output for the same image (reference only, not a
dependency). Everything before ``deliver`` is pure and runs on the sender's own
one-thread executor; ``deliver`` is the conversation, on asyncio streams with a time
limit on every step, so a printer that stops answering holds no thread.

Divergence from upstream: upstream talks over a blocking socket in a worker thread
watched by an ``abandon`` event; here the conversation is a coroutine (spec G04 F4).
The protocol, the status checks, the time limits and the outcomes are upstream's.
"""

from __future__ import annotations

import asyncio
import io
import logging
import socket
import struct
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from backend.app.services.label_printers.brother_ql_media import (
    BYTES_PER_LINE,
    FIT_TOLERANCE_DOTS,
    HEAD_PINS,
    MODELS_WITHOUT_COMPRESSION,
    TapeSpec,
    tape_spec,
)

logger = logging.getLogger(__name__)

DEFAULT_PORT = 9100

# Clears the command buffer of the QL-800 family (the reference: 400 bytes).
INVALIDATE = b"\x00" * 400
INITIALIZE = b"\x1b@"  # ESC @
STATUS_REQUEST = b"\x1biS"  # ESC i S
STATUS_SIZE = 32
# Everything that precedes the first page: clear the buffer, initialise, raster mode.
JOB_PREAMBLE = INVALIDATE + INITIALIZE + b"\x1bia\x01"

# Time limits. The printer is slow to take a big job and slower to print it, so the
# limits scale with the job; they only bite when the printer stops answering. After the
# connect and the status request, ONE deadline covers sending the job and printing it.
CONNECT_TIMEOUT_S = 5.0
STATUS_TIMEOUT_S = 2.0
SEND_BASE_S = 10.0
SEND_MIN_BYTES_PER_S = 20_000
FINISH_PAGE_S = 5.0
FINISH_LINE_S = 0.005
# A printer that answers the status request but then says nothing for this long after
# the job is taken to have no status channel; its job counts as printed.
SILENT_GRACE_S = 5.0
# "Cooling" notification: the printer pauses. Each one extends the deadline.
COOLING_EXTENSION_S = 120.0
MAX_COOLING_EXTENSIONS = 3
# After the job: half-close and read until the printer closes, so the close is a FIN
# and not a reset that could drop the tail of the job.
CLOSE_DRAIN_S = 1.0
SEND_CHUNK_BYTES = 65536
# Grey levels up to this print black.
BLACK_THRESHOLD = 128

# Error information 1 (byte 8) and 2 (byte 9) of the status, bit -> reason.
_ERRORS_1 = {
    0: "no tape loaded",
    1: "end of tape",
    2: "cutter jam",
    4: "printer in use",
    5: "printer turned off",
    7: "fan motor error",
}
_ERRORS_2 = {
    0: "wrong tape loaded",
    1: "printer buffer full",
    2: "communication error",
    4: "cover open",
    6: "tape cannot be fed",
    7: "system error",
}
_MEDIA_TYPES = {0x00: "none", 0x0A: "continuous", 0x0B: "die-cut"}
_STATUS_TYPES = {
    0x00: "reply",
    0x01: "completed",
    0x02: "error",
    0x04: "turned off",
    0x05: "notification",
    0x06: "phase",
}
_PHASES = {0x00: "waiting", 0x01: "printing"}
_STATUS_MAGIC = b"\x80\x20\x42"


# ── Outcomes ─────────────────────────────────────────────────────────────────


class LabelPrinterError(Exception):
    """A label could not be printed."""


class PrinterUnreachable(LabelPrinterError):
    """The printer did not accept a connection."""


class WrongMedia(LabelPrinterError):
    """The loaded tape is not the one in the settings."""

    def __init__(self, expected: str, loaded: str) -> None:
        super().__init__(f"The printer has {loaded} tape loaded, the settings say {expected}")
        self.expected = expected
        self.loaded = loaded


class PrinterBusy(LabelPrinterError):
    """Nothing reached the printer: it takes no data."""


class PrinterDidNotFinish(LabelPrinterError):
    """The job was (partly) sent, but the printer did not confirm all labels.

    Some labels may have been printed, so the caller must not retry blindly.
    """


class PrinterReportedError(LabelPrinterError):
    """The printer's own status names a problem (cover open, no tape, ...)."""

    def __init__(self, reasons: list[str]) -> None:
        super().__init__(", ".join(reasons))
        self.reasons = reasons


@dataclass
class PrinterStatus:
    media_width_mm: int
    media_type: str
    errors: list[str]
    status_type: str = "reply"
    phase: str = "waiting"
    cooling: bool = False
    media_length_mm: int = 0


@dataclass
class PreparedJob:
    """A rasterised print job, ready to send: the protocol bytes, the number of labels
    (pages) and of raster lines (the printing time scales with these)."""

    data: bytes
    pages: int
    lines: int


# ── Raster ───────────────────────────────────────────────────────────────────


def packbits(data: bytes) -> bytes:
    """TIFF PackBits: a run of 3 or more equal bytes becomes (1 - n, byte); the rest is
    copied in literal blocks of at most 128 bytes."""
    out = bytearray()
    literal = bytearray()

    def flush() -> None:
        for i in range(0, len(literal), 128):
            chunk = literal[i : i + 128]
            out.append(len(chunk) - 1)
            out.extend(chunk)
        literal.clear()

    i, n = 0, len(data)
    while i < n:
        run = 1
        while i + run < n and run < 128 and data[i + run] == data[i]:
            run += 1
        if run >= 3 or (run == 2 and not literal):
            flush()
            out.append(257 - run)
            out.append(data[i])
        else:
            literal += data[i : i + run]
        i += run
    flush()
    return bytes(out)


def fit_to_tape(image: Image.Image, tape: str) -> Image.Image:
    """Pad or crop a pixel or two to the printable width and, for die-cut media, the fixed
    printable length. Never resample the raster."""
    spec = tape_spec(tape)
    width = spec.printable_dots
    height = spec.printable_length_dots if spec.printable_length_dots is not None else image.height
    if abs(width - image.width) > FIT_TOLERANCE_DOTS:
        raise ValueError(f"Image is {image.width} dots wide, the {tape} mm tape prints {width}")
    if abs(height - image.height) > FIT_TOLERANCE_DOTS:
        raise ValueError(f"Image is {image.height} dots long, the {tape} mm media prints {height}")
    if image.size == (width, height):
        return image
    canvas = Image.new("L", (width, height), 255)
    canvas.paste(image.convert("L"), (0, 0))
    return canvas


def rasterize(image: Image.Image, tape: str) -> list[bytes]:
    """The 90-byte raster lines of ``image``, whose width is the tape's printable dots.

    Black is a set bit. The head is addressed right to left, so each line is the image
    row mirrored, placed ``left_margin_pins`` into the 720 pins.
    """
    spec = tape_spec(tape)
    if image.width != spec.printable_dots:
        raise ValueError(f"Image is {image.width} dots wide, the {tape} mm tape prints {spec.printable_dots}")
    black = image.convert("L").point([255 if v < BLACK_THRESHOLD else 0 for v in range(256)])
    canvas = Image.new("L", (HEAD_PINS, black.height), 0)
    canvas.paste(ImageOps.mirror(black), (spec.left_margin_pins, 0))
    raw = canvas.convert("1", dither=Image.Dither.NONE).tobytes()
    return [raw[i : i + BYTES_PER_LINE] for i in range(0, len(raw), BYTES_PER_LINE)]


def _page_header(spec: TapeSpec, line_count: int, *, cut: bool, compress: bool) -> bytes:
    header = bytearray()
    # ESC i z: valid flags, media type, width and length in mm (length 0 for continuous),
    # raster lines, page byte 0. Every page ends with 0x1A, so each is a complete job.
    header += b"\x1biz" + bytes([0xCE, spec.media_type, spec.media_width_byte, spec.media_length_mm])
    header += struct.pack("<L", line_count) + b"\x00\x00"
    header += b"\x1biM" + bytes([0x40 if cut else 0x00])  # auto cut
    if cut:
        header += b"\x1biA\x01"  # cut every label
    header += b"\x1biK" + bytes([0x08 if cut else 0x00])  # expanded mode: cut at end
    header += b"\x1bid" + struct.pack("<H", spec.feed_margin_dots)
    if compress:
        header += b"M\x02"  # TIFF (PackBits) compression
    return bytes(header)


def build_page(image: Image.Image, tape: str, *, cut: bool = True, compress: bool = True) -> tuple[bytes, int]:
    """One label as the bytes brother_ql sends per image, and its raster line count."""
    spec = tape_spec(tape)
    if spec.printable_length_dots is not None:
        image = fit_to_tape(image, tape)
    lines = rasterize(image, tape)
    page = bytearray(_page_header(spec, len(lines), cut=cut, compress=compress))
    for line in lines:
        data = packbits(line) if compress else line
        page += b"g\x00" + bytes([len(data)]) + data
    page += b"\x1a"  # print with feed
    return bytes(page), len(lines)


def prepare_job(images: Iterable[Image.Image], tape: str, *, cut: bool = True, compress: bool = True) -> PreparedJob:
    """Rasterise the images one at a time: only the current page's image and the compact
    bytes of the finished ones are alive, whatever the number of labels."""
    job = bytearray(JOB_PREAMBLE)
    pages = lines = 0
    iterator = iter(images)
    while (image := next(iterator, None)) is not None:
        page, line_count = build_page(fit_to_tape(image, tape), tape, cut=cut, compress=compress)
        del image
        job += page
        pages += 1
        lines += line_count
    if not pages:
        raise ValueError("Nothing to print")
    return PreparedJob(bytes(job), pages, lines)


def prepare_png(png: bytes, copies: int, *, tape: str, model: str) -> PreparedJob:
    """A stored label picture (already the medium's raster) as a job of ``copies`` labels."""
    compress = model not in MODELS_WITHOUT_COMPRESSION
    with Image.open(io.BytesIO(png)) as opened:
        image = opened.convert("L")
    return prepare_job((image for _ in range(max(1, copies))), tape, compress=compress)


# ── Status ───────────────────────────────────────────────────────────────────


def parse_status(data: bytes) -> PrinterStatus:
    """Decode the 32-byte status block (starts 80 20 42)."""
    if len(data) < STATUS_SIZE or data[:3] != _STATUS_MAGIC:
        raise ValueError("Not a Brother QL status block")
    errors = [text for bit, text in _ERRORS_1.items() if data[8] & (1 << bit)]
    errors += [text for bit, text in _ERRORS_2.items() if data[9] & (1 << bit)]
    status_type = data[18]
    return PrinterStatus(
        media_width_mm=data[10],
        media_length_mm=data[17],
        media_type=_MEDIA_TYPES.get(data[11], f"unknown ({data[11]:#04x})"),
        errors=errors,
        status_type=_STATUS_TYPES.get(status_type, f"unknown ({status_type:#04x})"),
        phase=_PHASES.get(data[19], f"unknown ({data[19]:#04x})"),
        # Notification 0x03: cooling started. The printer waits, nothing failed.
        cooling=status_type == 0x05 and data[22] == 0x03,
    )


def _unnamed_error(status: PrinterStatus) -> list[str]:
    """The reasons of an error report, with a fallback when no error bit is set."""
    if status.errors:
        return status.errors
    return ["printer turned off"] if status.status_type == "turned off" else ["printer reported an error"]


def check_status(status: PrinterStatus, spec: TapeSpec) -> None:
    """Refuse a printer reporting a problem or holding another tape than the settings say."""
    if status.errors:
        raise PrinterReportedError(status.errors)
    if status.status_type in ("error", "turned off"):
        raise PrinterReportedError(_unnamed_error(status))
    if status.media_type == "none" or status.media_width_mm == 0:
        raise PrinterReportedError(["no tape loaded"])
    expected_type = _MEDIA_TYPES[spec.media_type]
    expected = f"{spec.tape_mm} mm"
    if spec.media_length_mm:
        expected = f"{spec.tape_mm} × {spec.media_length_mm} mm"
    if status.media_type != expected_type:
        raise WrongMedia(expected, f"{status.media_width_mm} mm {status.media_type}")
    if status.media_width_mm != spec.tape_mm:
        raise WrongMedia(expected, f"{status.media_width_mm} mm")
    if spec.media_length_mm and status.media_length_mm != spec.media_length_mm:
        raise WrongMedia(expected, f"{status.media_width_mm} × {status.media_length_mm} mm")


def _plausible_status(block: bytes) -> bool:
    """The fixed bytes of a status block: series code 0x34, bytes 5 and 6 '0' (0x30) or 0,
    byte 7 zero. A match of the 3-byte magic inside other data fails this."""
    return block[3] == 0x34 and block[5] in (0x00, 0x30) and block[6] in (0x00, 0x30) and block[7] == 0x00


# ── Network ──────────────────────────────────────────────────────────────────


def send_timeout_s(job_size: int) -> float:
    return SEND_BASE_S + job_size / SEND_MIN_BYTES_PER_S


def finish_timeout_s(pages: int, lines: int) -> float:
    return FINISH_PAGE_S * pages + FINISH_LINE_S * lines


class _StatusReader:
    """Reads 32-byte status blocks from the printer, keeping partial ones between reads
    and skipping bytes that are not a status."""

    def __init__(self, reader: asyncio.StreamReader) -> None:
        self.reader = reader
        self.buf = bytearray()
        self.talked = False  # any status block seen on this connection

    def _pop(self) -> PrinterStatus | None:
        while True:
            at = self.buf.find(_STATUS_MAGIC)
            if at < 0:
                del self.buf[: max(len(self.buf) - 2, 0)]  # keep a possible start of the magic
                return None
            del self.buf[:at]
            if len(self.buf) < STATUS_SIZE:
                return None
            block = bytes(self.buf[:STATUS_SIZE])
            if not _plausible_status(block):
                del self.buf[:1]  # not a real block: resync one byte on
                continue
            del self.buf[:STATUS_SIZE]
            self.talked = True
            return parse_status(block)

    async def next(self, deadline: float) -> PrinterStatus | None:
        """The next status block, or ``None`` when ``deadline`` passes first. Raises
        ``EOFError`` when the printer closes or resets the connection."""
        while True:
            status = self._pop()
            if status is not None:
                return status
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            try:
                chunk = await asyncio.wait_for(self.reader.read(4096), remaining)
            except TimeoutError:
                return None
            except OSError as exc:  # reset by the printer
                raise EOFError from exc
            if not chunk:
                raise EOFError
            self.buf += chunk

    async def pending_error(self) -> list[str] | None:
        """The reasons of an error status that already arrived, if any (does not wait)."""
        try:
            while (status := await self.next(time.monotonic() + 0.05)) is not None:
                if status.errors or status.status_type in ("error", "turned off"):
                    return _unnamed_error(status)
        except EOFError:
            pass
        return None


class _SendError(Exception):
    """The job could not be sent completely; ``sent`` bytes did go out."""

    def __init__(self, sent: int, cause: BaseException) -> None:
        super().__init__(str(cause) or type(cause).__name__)
        self.sent = sent


def _sent(writer: asyncio.StreamWriter, written: int) -> int:
    try:
        pending = writer.transport.get_write_buffer_size()
    except Exception:  # a closed transport has nothing left to send
        pending = 0
    return max(0, written - pending)


async def _send_all(writer: asyncio.StreamWriter, data: bytes, deadline: float) -> None:
    """Write against one deadline, knowing how much went out."""
    view = memoryview(data)
    written = 0
    while written < len(view):
        chunk = view[written : written + SEND_CHUNK_BYTES]
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _SendError(_sent(writer, written), TimeoutError("send deadline passed"))
        try:
            writer.write(chunk)
            written += len(chunk)
            await asyncio.wait_for(writer.drain(), remaining)
        except (TimeoutError, OSError) as exc:
            raise _SendError(_sent(writer, written), exc) from exc


async def _close(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, *, graceful: bool) -> None:
    """Close after a job that went through: half-close, then read until the printer closes
    (or a moment passes), as closing with unread data sends a reset that can discard the
    end of the job. After an error the close is abortive (a reset), so a printer stuck
    mid-job is released and nothing lingers."""
    if not graceful:
        sock = writer.get_extra_info("socket")
        if sock is not None:
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            except OSError:
                pass
        writer.transport.abort()
        return
    try:
        if writer.can_write_eof():
            writer.write_eof()
        deadline = time.monotonic() + CLOSE_DRAIN_S
        while (remaining := deadline - time.monotonic()) > 0:
            if not await asyncio.wait_for(reader.read(4096), remaining):
                break
    except (OSError, TimeoutError):
        pass
    finally:
        writer.close()
        try:
            await asyncio.wait_for(writer.wait_closed(), CLOSE_DRAIN_S)
        except (OSError, TimeoutError):
            pass


async def deliver(
    host: str,
    port: int,
    tape: str,
    job: PreparedJob,
    *,
    connect_timeout: float = CONNECT_TIMEOUT_S,
    status_timeout: float = STATUS_TIMEOUT_S,
    silent_grace: float = SILENT_GRACE_S,
    on_progress: Callable[[int], None] | None = None,
) -> PrinterStatus | None:
    """Send ``job``; returns the printer's status block if it answered.

    Asks for the status first, to refuse a printer with an error or the wrong tape before
    anything is sent; a printer that does not answer is sent the job anyway. Then reads
    the printer's reports until every label is confirmed (one "completed" each). A
    printer that reports nothing at all after the job counts as done once the job is
    sent; one that talks but does not confirm all labels in time, or that hangs up,
    raises ``PrinterDidNotFinish`` (some labels may be printed). Sending and printing
    share one deadline, extended only by a cooling pause the printer announces. The
    connection is closed abortively on every error path and gracefully after success.
    """
    spec = tape_spec(tape)
    budget = send_timeout_s(len(job.data)) + finish_timeout_s(job.pages, job.lines)
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), connect_timeout)
    except (OSError, TimeoutError) as exc:
        raise PrinterUnreachable(type(exc).__name__) from exc
    done = False
    try:
        sock = writer.get_extra_info("socket")
        if sock is not None:
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
        result = await _converse(reader, writer, spec, job, status_timeout, budget, silent_grace, on_progress)
        done = True
        return result
    finally:
        await _close(reader, writer, graceful=done)


async def _converse(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    spec: TapeSpec,
    job: PreparedJob,
    status_timeout: float,
    budget: float,
    silent_grace: float,
    on_progress: Callable[[int], None] | None,
) -> PrinterStatus | None:
    status_reader = _StatusReader(reader)
    status: PrinterStatus | None = None
    try:
        writer.write(INVALIDATE + INITIALIZE + STATUS_REQUEST)
        await asyncio.wait_for(writer.drain(), status_timeout + 5.0)
    except (OSError, TimeoutError) as exc:
        raise PrinterUnreachable(f"connection lost before the job: {type(exc).__name__}") from exc
    try:
        # The reply to the request; anything the printer pushed before it is checked too.
        wait_until = time.monotonic() + status_timeout
        while (block := await status_reader.next(wait_until)) is not None:
            if block.status_type == "reply":
                check_status(block, spec)
                status = block
                break
            if block.errors or block.status_type in ("error", "turned off"):
                raise PrinterReportedError(_unnamed_error(block))
    except EOFError:
        pass  # no status channel; the send below tells whether the printer is there

    # One deadline for sending and printing, from here.
    deadline = time.monotonic() + budget
    try:
        await _send_all(writer, job.data, deadline)
    except _SendError as exc:
        if exc.sent == 0:
            raise PrinterBusy(f"the printer took no data: {exc}") from exc
        # A printer that stopped reading usually says why.
        reasons = await status_reader.pending_error()
        if reasons:
            raise PrinterReportedError(reasons) from exc
        raise PrinterDidNotFinish(f"the job was not fully sent: {exc}") from exc

    silent_until = time.monotonic() + silent_grace
    cooling_extensions = 0
    completed = 0
    spoke = False  # a status after the job
    while completed < job.pages:
        try:
            report = await status_reader.next(deadline if spoke else min(deadline, silent_until))
        except EOFError:
            if status_reader.talked:
                raise PrinterDidNotFinish("the printer closed the connection before confirming every label") from None
            break
        if report is None:
            if spoke:
                raise PrinterDidNotFinish(f"{completed} of {job.pages} labels confirmed before the time limit")
            logger.debug("Label printer sent no status after the job; taking it as printed")
            break
        spoke = True
        if report.errors or report.status_type in ("error", "turned off"):
            raise PrinterReportedError(_unnamed_error(report))
        if report.cooling and cooling_extensions < MAX_COOLING_EXTENSIONS:
            cooling_extensions += 1
            deadline = max(deadline, time.monotonic() + COOLING_EXTENSION_S)
        if report.status_type == "completed":
            completed += 1
            status = status or report
            if on_progress is not None:
                on_progress(completed)
    return status


# ── The test label ───────────────────────────────────────────────────────────

_FONT = Path(__file__).resolve().parent.parent.parent / "data" / "fonts" / "Arimo-Regular.ttf"
_FONT_BOLD = _FONT.with_name("Arimo-Bold.ttf")


def _font(path: Path, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """The bundled font, or Pillow's own when an install lacks it: a test label must never
    fail over a font."""
    try:
        return ImageFont.truetype(str(path), size)
    except OSError:
        return ImageFont.load_default(size)


def sample_label_image(model: str, tape: str) -> Image.Image:
    """A small landscape test label at the tape's printable width, turned to the tape
    unless a die-cut label is wider than it is long (62x29), which prints as drawn.

    No words to translate on paper: the product's name, the model, the tape and the date.
    """
    spec = tape_spec(tape)
    width, length = spec.printable_dots, spec.printable_length_dots or 400
    across = spec.printable_length_dots is not None and length < width
    canvas_w, canvas_h = (width, length) if across else (length, width)
    image = Image.new("L", (canvas_w, canvas_h), 255)
    draw = ImageDraw.Draw(image)
    size = max(12, min(40, canvas_h // 5))
    title, body = _font(_FONT_BOLD, size), _font(_FONT, max(10, size * 2 // 3))
    draw.rectangle((2, 2, canvas_w - 3, canvas_h - 3), outline=0, width=3)
    draw.text((16, 10), "BamDude", font=title, fill=0)
    draw.text((16, 14 + size), f"{model} · {tape}", font=body, fill=0)
    draw.text((16, 18 + size + size * 2 // 3), date.today().isoformat(), font=body, fill=0)
    return image if across else image.transpose(Image.Transpose.ROTATE_90)


__all__ = [
    "DEFAULT_PORT",
    "LabelPrinterError",
    "PreparedJob",
    "PrinterBusy",
    "PrinterDidNotFinish",
    "PrinterReportedError",
    "PrinterStatus",
    "PrinterUnreachable",
    "WrongMedia",
    "build_page",
    "check_status",
    "deliver",
    "fit_to_tape",
    "packbits",
    "parse_status",
    "prepare_job",
    "prepare_png",
    "rasterize",
    "sample_label_image",
]
