"""A label printer on the farm's network: its address, its medium, the picture it is sent.

Upstream #3612 (Brother QL over TCP 9100), adapted onto our label devices (spec G04
N29, F1–F4, F6): a network printer is a ``label_devices`` row a person creates
(``transport="network"``, ``installation_id="net:<uuid>"``, adopted at once), not a
global setting. The server reaches it itself, as it reaches the farm's 3D printers;
no bridge ever speaks for it.

The design is the truth and the medium is the gate, as for every label device: a
design is printed at its own size, turned if that is what makes it fit, and placed on
the medium's printable area — never scaled. Whether it fits is ``fits_within``, with the
medium's printable size and its own slack (2 dots at 300 dpi).
"""

from __future__ import annotations

import io
import uuid
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

from PIL import Image

from backend.app.services.label_printers.brother_ql import DEFAULT_PORT
from backend.app.services.label_printers.brother_ql_media import (
    DOTS_PER_MM,
    FEED_MARGIN_DOTS,
    FIT_TOLERANCE_DOTS,
    MODELS,
    TAPES,
    tape_spec,
)
from backend.app.services.label_raster import render_template_raster
from backend.app.services.label_template import LabelTemplateSpec, fits_within, orientation

#: The length of a continuous tape's test label (``brother_ql.sample_label_image`` draws 400 dots).
SAMPLE_LENGTH_MM = round(400 / DOTS_PER_MM, 1)

NETWORK_TRANSPORT = "network"
NETWORK_ID_PREFIX = "net:"
NETWORK_DRIVER = "brother_ql"
ADDRESS_LABEL = "Label printer address"

Turn = Literal["as_drawn", "rotated"]


def is_network(device: Any) -> bool:
    """A row the server reaches itself. Either mark is enough: a bridge can claim neither."""
    return (device.transport or "") == NETWORK_TRANSPORT or (device.installation_id or "").startswith(NETWORK_ID_PREFIX)


def is_network_report(report: Any) -> bool:
    """A bridge's poll that names a network printer: its id or its transport. Refused."""
    return (report.installation_id or "").startswith(NETWORK_ID_PREFIX) or (
        report.transport or ""
    ).strip().lower() == NETWORK_TRANSPORT


def new_installation_id() -> str:
    return f"{NETWORK_ID_PREFIX}{uuid.uuid4()}"


def parse_address(value: str) -> tuple[str, int]:
    """Split ``host`` or ``host:port`` (``[v6]:port`` for IPv6) and check the host.

    The LAN policy of every self-hosted integration (``assert_safe_lan_service_url``):
    loopback and private addresses are allowed, cloud metadata, multicast and
    unspecified addresses are not. The helper takes a URL, so the address is checked
    as ``http://host:port`` – the scheme is only for the check (upstream's
    ``parse_printer_address``). Asked again before every send: a stored address may
    come from a restore or a hand edit.
    """
    from backend.app.api.routes._url_safety import assert_safe_lan_service_url

    candidate = (value or "").strip()
    if not candidate or any(ch in candidate for ch in "/?#@ \t\r\n"):
        raise ValueError("Label printer address must be a host name or IP address, optionally with :port")
    # A bare IPv6 address has several colons and no port.
    if candidate.count(":") >= 2 and not candidate.startswith("["):
        candidate = f"[{candidate}]"
    try:
        assert_safe_lan_service_url(f"http://{candidate}", label=ADDRESS_LABEL)
    except ValueError as exc:
        if ADDRESS_LABEL in str(exc):
            raise
        raise ValueError("Label printer address is not a valid host name or IP address") from None
    try:
        parts = urlsplit(f"http://{candidate}")
        host, port = parts.hostname, parts.port
    except ValueError:
        raise ValueError("Label printer address has an invalid port") from None
    if not host:
        raise ValueError("Label printer address is not a valid host name or IP address")
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("Label printer address has an invalid port")
    return host, port or DEFAULT_PORT


def format_address(host: str, port: int) -> str:
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def check_model(model: str) -> str:
    if model not in MODELS:
        raise ValueError(f"Unknown label printer model: {model}")
    return model


def check_media(media: str) -> str:
    if media not in TAPES:
        raise ValueError(f"Unknown label media: {media}")
    return media


# ── The medium ───────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Medium:
    """What a medium prints: across the head, along the feed (``None`` = continuous)."""

    tape: str
    width_mm: float
    length_mm: float | None
    tolerance_mm: float


def medium(tape: str) -> Medium:
    spec = tape_spec(tape)
    return Medium(tape, spec.printable_width_mm, spec.printable_length_mm, FIT_TOLERANCE_DOTS / DOTS_PER_MM)


def medium_of(device: Any) -> Medium | None:
    """The medium a network device is set to; ``None`` for a bridge device or a bad value."""
    if not is_network(device) or device.media not in TAPES:
        return None
    return medium(device.media)


def placement(width_mm: float, height_mm: float, space: Medium) -> Turn | None:
    """How a design goes onto the medium, or ``None`` when it fits no way round.

    The side ``orientation`` puts across the head is tried first, then the other;
    ``fits_within`` judges both with the medium's own slack.
    """
    first = orientation(width_mm, height_mm, space.width_mm + space.tolerance_mm)
    for turn in (first, "rotated" if first == "as_drawn" else "as_drawn"):
        across, along = (width_mm, height_mm) if turn == "as_drawn" else (height_mm, width_mm)
        if fits_within(across, along, space.width_mm, space.length_mm, tolerance_mm=space.tolerance_mm):
            return turn
    return None


def fitting_ids(designs: list[tuple[int, float, float]], space: Medium) -> list[int]:
    return [design_id for design_id, width, height in designs if placement(width, height, space) is not None]


def label_length_mm(width_mm: float, height_mm: float, space: Medium, turn: Turn) -> float:
    """How much medium one label feeds: a die-cut label its own length, a strip of
    continuous tape the design plus the feed margins."""
    spec = tape_spec(space.tape)
    if spec.media_length_mm:
        return float(spec.media_length_mm)
    along = height_mm if turn == "as_drawn" else width_mm
    return along + 2 * FEED_MARGIN_DOTS / DOTS_PER_MM


def render_for_medium(spec: LabelTemplateSpec, context: dict[str, str], *, tape: str) -> tuple[bytes, list[str]]:
    """The label as the printer gets it: drawn at 300 dpi, turned if that is how it fits,
    centred on the printable area (width, and length for die-cut media). Pure; runs in
    the label gate like every other draw."""
    space = medium(tape)
    turn = placement(spec.width_mm, spec.height_mm, space)
    if turn is None:
        raise ValueError(f"'{spec.name}' does not fit the {tape} media")
    image, warnings = render_template_raster(spec, context, dots_per_mm=DOTS_PER_MM)
    # The canvas pads its width to whole bytes (a bridge's raster); the medium takes the
    # design's own dots, so the padding neither shifts a centred label nor lengthens a turned one.
    exact = (max(1, round(spec.width_mm * DOTS_PER_MM)), max(1, round(spec.height_mm * DOTS_PER_MM)))
    image = image.convert("L").crop((0, 0, min(exact[0], image.width), min(exact[1], image.height)))
    if turn == "rotated":
        image = image.transpose(Image.Transpose.ROTATE_90)
    tape_dots = tape_spec(tape)
    width = tape_dots.printable_dots
    height = tape_dots.printable_length_dots or image.height
    # Within the slack a design may be a dot or two larger than the area: cropped, not scaled.
    image = image.crop((0, 0, min(image.width, width), min(image.height, height)))
    canvas = Image.new("L", (width, height), 255)
    canvas.paste(image, ((width - image.width) // 2, (height - image.height) // 2))
    buffer = io.BytesIO()
    canvas.convert("1", dither=Image.Dither.NONE).save(buffer, format="PNG")
    return buffer.getvalue(), warnings


def render_sample(model: str, tape: str) -> tuple[bytes, list[str]]:
    """The device's test label, at the medium's printable size."""
    from backend.app.services.label_printers.brother_ql import sample_label_image

    image = sample_label_image(model, tape)
    tape_dots = tape_spec(tape)
    if tape_dots.printable_length_dots is not None and image.height != tape_dots.printable_length_dots:
        canvas = Image.new("L", (tape_dots.printable_dots, tape_dots.printable_length_dots), 255)
        canvas.paste(image, (0, 0))
        image = canvas
    buffer = io.BytesIO()
    image.convert("1", dither=Image.Dither.NONE).save(buffer, format="PNG")
    return buffer.getvalue(), []


__all__ = [
    "NETWORK_DRIVER",
    "NETWORK_ID_PREFIX",
    "NETWORK_TRANSPORT",
    "Medium",
    "check_media",
    "check_model",
    "fitting_ids",
    "format_address",
    "is_network",
    "is_network_report",
    "label_length_mm",
    "medium",
    "medium_of",
    "new_installation_id",
    "parse_address",
    "placement",
    "render_for_medium",
    "render_sample",
]
