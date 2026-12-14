"""The Brother QL raster protocol and its conversation (upstream #3612, spec G04 N29 F4).

The encoder is a port: the golden hashes below were produced by upstream's encoder and
ours from the same images and matched byte for byte when it was ported (2026-12-14).
The conversation is ours (asyncio streams instead of a blocking socket), tested
against a fake printer on a local port.
"""

from __future__ import annotations

import asyncio
import hashlib
import random

import pytest
from PIL import Image

from backend.app.services.label_printers import brother_ql
from backend.app.services.label_printers.brother_ql_media import TAPES
from backend.tests.fake_brother_ql import FakePrinter, status_block

pytestmark = pytest.mark.asyncio


def _image(tape: str) -> Image.Image:
    spec = TAPES[tape]
    rnd = random.Random(tape)
    height = spec.printable_length_dots or 300
    image = Image.new("L", (spec.printable_dots, height), 255)
    px = image.load()
    for y in range(height):
        for x in range(spec.printable_dots):
            if rnd.random() < 0.3 or (x // 20 + y // 20) % 2 == 0:
                px[x, y] = rnd.randrange(0, 256)
    return image


@pytest.mark.parametrize(
    ("tape", "compress", "digest", "lines"),
    [
        ("62", True, "69106a4b055098f0c62aec1f8d4f982bd24903c4f885c0292475732e1271b6a0", 600),
        ("62", False, "fef32697f884f78b1c0951bc3e5b0f025770f832725d23e8ae47506c4c5b1413", 600),
        ("12", True, "78217331c621aa001f13e37b4b864ac578c66022632fd76a38ebe1e5e96366c9", 600),
        ("29x90", True, "3599bd762c2af645fae6b13c4925bf9fb4b849f118e39dd7b026f7d5d3fed313", 1982),
        ("62x29", True, "813df5d611e571e5ea9d83eeefd46827ab38c160409ad2a9580c853ed757981f", 542),
    ],
)
async def test_the_job_bytes_are_upstreams(tape, compress, digest, lines):
    image = _image(tape)
    job = brother_ql.prepare_job([image, image], tape, compress=compress)
    assert hashlib.sha256(job.data).hexdigest() == digest
    assert (job.pages, job.lines) == (2, lines)


async def test_packbits_is_upstreams_and_decodes_back():
    data = bytes([0] * 300 + list(range(200)) + [7, 7, 1, 1, 1, 9])
    packed = brother_ql.packbits(data)
    assert hashlib.sha256(packed).hexdigest() == "6be3adf6df35dcc17788ba948af0284ea0440b5bd0bb4f1f0e5b1aa906ed3b08"
    out, i = bytearray(), 0
    while i < len(packed):
        n = packed[i]
        if n < 128:
            out += packed[i + 1 : i + 2 + n]
            i += 2 + n
        else:
            out += bytes([packed[i + 1]]) * (257 - n)
            i += 2
    assert bytes(out) == data


async def test_a_status_block_reads_as_upstreams():
    status = brother_ql.parse_status(status_block(err2=0x10))
    assert (status.media_width_mm, status.media_type, status.errors, status.status_type) == (
        62,
        "continuous",
        ["cover open"],
        "reply",
    )
    cooling = brother_ql.parse_status(
        status_block(media=0x0B, length=29, err1=0x01, status_type=0x05, phase=0x01, notification=0x03)
    )
    assert cooling.cooling and cooling.media_type == "die-cut" and cooling.media_length_mm == 29
    with pytest.raises(ValueError):
        brother_ql.parse_status(b"\x00" * 32)


@pytest.mark.parametrize(
    ("block", "tape", "error"),
    [
        (status_block(err2=0x10), "62", brother_ql.PrinterReportedError),
        (status_block(width=0, media=0x00), "62", brother_ql.PrinterReportedError),
        (status_block(width=29), "62", brother_ql.WrongMedia),
        (status_block(media=0x0B, length=29), "62", brother_ql.WrongMedia),
        (status_block(media=0x0B, length=90), "62x29", brother_ql.WrongMedia),
    ],
    ids=["cover-open", "no-tape", "narrower-tape", "die-cut-for-continuous", "other-die-cut-length"],
)
async def test_the_status_refuses_a_problem_or_other_tape(block, tape, error):
    with pytest.raises(error):
        brother_ql.check_status(brother_ql.parse_status(block), TAPES[tape])


async def test_a_die_cut_label_takes_two_dots_of_slack_and_no_more():
    spec = TAPES["62x29"]
    ok = Image.new("L", (spec.printable_dots - 2, spec.printable_length_dots + 2), 255)
    assert brother_ql.fit_to_tape(ok, "62x29").size == (spec.printable_dots, spec.printable_length_dots)
    with pytest.raises(ValueError):
        brother_ql.fit_to_tape(Image.new("L", (spec.printable_dots, spec.printable_length_dots + 3), 255), "62x29")


async def test_the_sample_label_is_the_medias_size():
    for tape, spec in TAPES.items():
        image = brother_ql.sample_label_image("QL-820NWB", tape)
        assert image.width == spec.printable_dots
        if spec.printable_length_dots is not None:
            assert image.height == spec.printable_length_dots


# ── The conversation, against a fake printer ─────────────────────────────────


def _job(pages: int = 2) -> brother_ql.PreparedJob:
    image = Image.new("L", (TAPES["62"].printable_dots, 120), 255)
    return brother_ql.prepare_job([image] * pages, "62")


async def test_every_label_confirmed_is_printed():
    job = _job()
    async with FakePrinter(reply=status_block(), confirm=2, job_size=len(job.data)) as printer:
        status = await asyncio.wait_for(brother_ql.deliver("127.0.0.1", printer.port, "62", job), 10)
    assert status is not None and status.media_width_mm == 62
    assert printer.job_bytes == len(job.data)


async def test_a_printer_reporting_a_problem_is_sent_nothing():
    job = _job()
    async with FakePrinter(reply=status_block(err2=0x10), confirm=0, job_size=len(job.data)) as printer:
        with pytest.raises(brother_ql.PrinterReportedError) as caught:
            await asyncio.wait_for(brother_ql.deliver("127.0.0.1", printer.port, "62", job), 10)
    assert caught.value.reasons == ["cover open"]
    assert printer.job_bytes == 0


async def test_other_tape_is_refused_before_anything_is_sent():
    job = _job()
    async with FakePrinter(reply=status_block(width=29), confirm=0, job_size=len(job.data)) as printer:
        with pytest.raises(brother_ql.WrongMedia):
            await asyncio.wait_for(brother_ql.deliver("127.0.0.1", printer.port, "62", job), 10)
    assert printer.job_bytes == 0


async def test_a_printer_that_hangs_up_before_confirming_all_did_not_finish():
    job = _job()
    async with FakePrinter(reply=status_block(), confirm=2, job_size=len(job.data), hang_up_after=1) as printer:
        with pytest.raises(brother_ql.PrinterDidNotFinish):
            await asyncio.wait_for(brother_ql.deliver("127.0.0.1", printer.port, "62", job), 10)


async def test_a_printer_with_no_status_channel_counts_as_printed_once_sent():
    job = _job()
    async with FakePrinter(reply=None, confirm=0, job_size=len(job.data)) as printer:
        status = await asyncio.wait_for(
            brother_ql.deliver("127.0.0.1", printer.port, "62", job, status_timeout=0.2, silent_grace=0.2), 10
        )
    assert status is None
    assert printer.job_bytes == len(job.data)


async def test_nobody_listening_is_unreachable():
    server = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    server.close()
    await server.wait_closed()
    with pytest.raises(brother_ql.PrinterUnreachable):
        await asyncio.wait_for(brother_ql.deliver("127.0.0.1", port, "62", _job(), connect_timeout=2), 10)
