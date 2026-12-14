"""A network label printer's address, medium and picture (upstream #3612, spec G04 N29 F1–F4, F6)."""

from __future__ import annotations

import io

import pytest
from PIL import Image

from backend.app.services import label_network
from backend.app.services.label_printers.brother_ql_media import TAPES
from backend.app.services.label_template import FIT_TOLERANCE_MM, LabelTemplateSpec, fits_within


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("192.168.1.40", ("192.168.1.40", 9100)),
        ("192.168.1.40:9101", ("192.168.1.40", 9101)),
        ("printer.local", ("printer.local", 9100)),
        ("localhost:9100", ("localhost", 9100)),
        ("fd00::12", ("fd00::12", 9100)),
        ("[fd00::12]:9200", ("fd00::12", 9200)),
    ],
)
def test_an_address_is_a_lan_host_with_an_optional_port(value, expected):
    assert label_network.parse_address(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "",
        "http://192.168.1.40",
        "192.168.1.40/x",
        "user@192.168.1.40",
        "169.254.169.254",
        "metadata.google.internal",
        "224.0.0.1",
        "0.0.0.0",
        "2130706433",
        "192.168.1.40:0",
        "192.168.1.40:70000",
        "192.168.1.40:port",
    ],
)
def test_an_unsafe_or_malformed_address_is_refused(value):
    with pytest.raises(ValueError):
        label_network.parse_address(value)


def test_an_address_is_written_back_the_same_way():
    assert label_network.format_address("printer.local", 9100) == "printer.local:9100"
    assert label_network.format_address("fd00::12", 9100) == "[fd00::12]:9100"


def test_model_and_media_come_from_the_catalogue():
    assert label_network.check_model("QL-820NWB") == "QL-820NWB"
    assert label_network.check_media("62x29") == "62x29"
    with pytest.raises(ValueError):
        label_network.check_model("QL-1100")
    with pytest.raises(ValueError):
        label_network.check_media("103")


def test_fits_within_keeps_the_sheet_slack_and_takes_the_mediums():
    """One function; the slack is the medium's."""
    assert fits_within(40.4, 20.4, 40.0, 20.0)
    assert not fits_within(40.6, 20.0, 40.0, 20.0)
    assert FIT_TOLERANCE_MM == 0.5
    # Continuous tape has no length: only the width is asked.
    assert fits_within(58.0, 900.0, 58.9, None, tolerance_mm=0.17)
    assert not fits_within(59.2, 10.0, 58.9, None, tolerance_mm=0.17)


@pytest.mark.parametrize(
    ("size", "tape", "turn"),
    [
        ((58.0, 22.0), "62", "as_drawn"),
        ((58.0, 22.0), "62x29", "as_drawn"),
        # 62 mm across does not fit the 58.9 mm the head prints; turned it goes along the tape.
        ((62.0, 29.0), "62", "rotated"),
        ((62.0, 29.0), "62x29", None),
        ((74.0, 33.0), "62", "rotated"),
        ((40.0, 20.0), "29", "rotated"),
        ((40.0, 30.0), "29", None),
        ((25.0, 80.0), "29x90", "as_drawn"),
        ((80.0, 25.0), "29x90", "rotated"),
    ],
)
def test_a_design_goes_on_as_drawn_turned_or_not_at_all(size, tape, turn):
    assert label_network.placement(*size, label_network.medium(tape)) == turn


def test_the_medium_slack_is_two_dots():
    space = label_network.medium("62x29")
    assert space.width_mm == pytest.approx(696 / (300 / 25.4))
    assert label_network.placement(space.width_mm + 0.16, 22.0, space) == "as_drawn"
    assert label_network.placement(space.width_mm + 0.2, 22.0, space) is None


def _spec(width: float, height: float) -> LabelTemplateSpec:
    return LabelTemplateSpec(
        name="T",
        width_mm=width,
        height_mm=height,
        elements=[{"type": "text", "x_mm": 1, "y_mm": 1, "w_mm": 10, "h_mm": 4, "content": "{id}", "size_mm": 3}],
    )


def _size(png: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(png)) as image:
        return image.size


def test_a_label_is_drawn_onto_the_medium_never_scaled():
    # Continuous: the head's printable width; the length is the design's.
    png, _ = label_network.render_for_medium(_spec(58.0, 22.0), {"id": "7"}, tape="62")
    assert _size(png) == (696, round(22.0 * 300 / 25.4))
    # Die-cut: the printable area, the design centred on it.
    png, _ = label_network.render_for_medium(_spec(40.0, 20.0), {"id": "7"}, tape="62x29")
    assert _size(png) == (696, 271)
    # Turned: the design's height goes across the head.
    png, _ = label_network.render_for_medium(_spec(74.0, 33.0), {"id": "7"}, tape="62")
    assert _size(png) == (696, round(74.0 * 300 / 25.4))


def test_a_design_that_fits_no_way_is_not_drawn():
    with pytest.raises(ValueError):
        label_network.render_for_medium(_spec(62.0, 29.0), {"id": "7"}, tape="62x29")


def test_a_label_feeds_its_own_length():
    die_cut = label_network.medium("62x29")
    assert label_network.label_length_mm(58.0, 22.0, die_cut, "as_drawn") == 29.0
    tape = label_network.medium("62")
    assert label_network.label_length_mm(58.0, 22.0, tape, "as_drawn") == pytest.approx(22.0 + 70 / (300 / 25.4))
    assert label_network.label_length_mm(74.0, 33.0, tape, "rotated") == pytest.approx(74.0 + 70 / (300 / 25.4))


def test_the_test_label_is_sized_for_every_medium():
    for tape, spec in TAPES.items():
        png, _ = label_network.render_sample("QL-820NWB", tape)
        width, height = _size(png)
        assert width == spec.printable_dots
        if spec.printable_length_dots is not None:
            assert height == spec.printable_length_dots


class _Row:
    def __init__(self, transport=None, installation_id="abc", media=None):
        self.transport, self.installation_id, self.media = transport, installation_id, media


def test_either_mark_makes_a_network_row():
    assert label_network.is_network(_Row(transport="network"))
    assert label_network.is_network(_Row(installation_id="net:1234"))
    assert not label_network.is_network(_Row(transport="serial"))
    assert label_network.medium_of(_Row(transport="network", media="62")) is not None
    assert label_network.medium_of(_Row(transport="network", media="bogus")) is None
    assert label_network.medium_of(_Row(transport="serial", media="62")) is None


async def test_one_printer_named_two_ways_takes_one_conversation_at_a_time(monkeypatch):
    """A QL named by its IP on one row and by its name on another shares the lock of that IP (review r1, I2)."""
    import socket

    from backend.app.services import label_sender

    stream = socket.SOCK_STREAM
    resolved = {
        "printer.local": [
            (socket.AF_INET6, stream, 6, "", ("FE80::1", 9100, 0, 0)),
            (socket.AF_INET, stream, 6, "", ("192.168.1.40", 9100)),
        ],
        "192.168.1.40": [(socket.AF_INET, stream, 6, "", ("192.168.1.40", 9100))],
    }

    async def fake_getaddrinfo(host, port):
        if host.lower() not in resolved:
            raise socket.gaierror("not known")
        return resolved[host.lower()]

    monkeypatch.setattr(label_sender, "_getaddrinfo", fake_getaddrinfo)
    sender = label_sender.LabelSender()

    by_name = await sender._conversation_keys("Printer.local", 9100)
    by_ip = await sender._conversation_keys("192.168.1.40", 9100)
    assert by_name == [("192.168.1.40", 9100), ("fe80::1", 9100)]
    assert by_ip == [("192.168.1.40", 9100)]
    # A name that does not resolve is held by its spelling; its connection says why it fails.
    assert await sender._conversation_keys("Gone.local", 9100) == [("gone.local", 9100)]

    for key in by_name:
        await sender._lock(key).acquire()
    assert all(sender._lock(key).locked() for key in by_ip)
