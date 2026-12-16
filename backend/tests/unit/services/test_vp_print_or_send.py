"""«Send» goes to the library: the slicer's button decides where an upload goes (#153).

With ``send_to_library`` on in a queue mode, an upload is stored at once and queued only by a print
command of its own -- the same sender and name, the same bytes when the command names a digest, no more
than ``_PRINT_COMMAND_WINDOW`` apart in either order. Everything else is a Send and stays in the library;
a stale command never turns one into a print.
"""

from __future__ import annotations

import hashlib
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.app.services.virtual_printer import manager as vp_manager
from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

NAME = "part.gcode.3mf"
LIBRARY_FILE = SimpleNamespace(id=41, filename=NAME, file_metadata={})


@pytest.fixture
def vp(tmp_path):
    instance = VirtualPrinterInstance(
        vp_id=1,
        name="vp",
        mode="print_queue",
        model="C11",
        access_code="00000000",
        serial_suffix="000000001",
        base_dir=tmp_path / "vp",
        session_factory=MagicMock(),
        send_to_library=True,
    )
    instance._save_to_library = AsyncMock(return_value=LIBRARY_FILE)
    instance._enqueue_print_queue = AsyncMock()
    instance._enqueue_auto_queue = AsyncMock()
    instance._add_to_print_queue = AsyncMock()
    instance._add_to_auto_queue = AsyncMock()
    return instance


@pytest.fixture
def upload(tmp_path):
    path = tmp_path / NAME
    path.write_bytes(b"sliced bytes")
    return path


def _md5(path) -> str:
    return hashlib.md5(path.read_bytes(), usedforsecurity=False).hexdigest()


async def test_a_send_stays_in_the_library(vp, upload):
    await vp.on_file_received(upload, "10.0.0.5")

    vp._save_to_library.assert_awaited_once()
    vp._enqueue_print_queue.assert_not_awaited()
    vp._add_to_print_queue.assert_not_awaited()


async def test_a_print_after_its_upload_is_queued_with_the_commands_options(vp, upload):
    await vp.on_file_received(upload, "10.0.0.5")
    await vp.on_print_command("part", {"file": NAME, "timelapse": True})

    vp._enqueue_print_queue.assert_awaited_once()
    args, kwargs = vp._enqueue_print_queue.call_args
    assert args == (LIBRARY_FILE, {"file": NAME, "timelapse": True}, None, NAME)
    assert kwargs == {"retro": False}
    assert vp._kept_uploads == {}


async def test_a_print_before_its_upload_is_queued(vp, upload):
    await vp.on_print_command("part", {"file": NAME, "bed_leveling": False})
    await vp.on_file_received(upload, "10.0.0.5")

    vp._enqueue_print_queue.assert_awaited_once()
    assert vp._enqueue_print_queue.call_args.args[1] == {"file": NAME, "bed_leveling": False}
    assert vp._slicer_print_options == {}
    assert vp._slicer_print_options_at == {}


async def test_the_auto_queue_mode_queues_on_the_auto_tier(vp, upload):
    vp.mode = "auto_queue"
    await vp.on_file_received(upload, "10.0.0.5")
    await vp.on_print_command("part", {"file": NAME})

    vp._enqueue_auto_queue.assert_awaited_once()
    assert vp._enqueue_auto_queue.call_args.kwargs == {"retro": False}
    vp._enqueue_print_queue.assert_not_awaited()


async def test_a_command_past_the_window_queues_nothing(vp, upload):
    await vp.on_file_received(upload, "10.0.0.5")
    kept = vp._kept_uploads[NAME]
    vp._kept_uploads[NAME] = vp_manager._KeptUpload(
        kept.library_file, kept.md5, kept.sender, time.monotonic() - vp_manager._PRINT_COMMAND_WINDOW - 1
    )

    await vp.on_print_command("part", {"file": NAME})

    vp._enqueue_print_queue.assert_not_awaited()
    assert NAME not in vp._kept_uploads
    # It waits for an upload of its own, as a command that came first does.
    assert NAME in vp._slicer_print_options


async def test_a_stale_stashed_command_never_prints_the_next_send(vp, upload):
    await vp.on_print_command("part", {"file": NAME})
    vp._slicer_print_options_at[NAME] -= vp_manager._PRINT_COMMAND_WINDOW + 1

    await vp.on_file_received(upload, "10.0.0.5")

    vp._enqueue_print_queue.assert_not_awaited()
    assert vp._slicer_print_options == {}
    assert NAME in vp._kept_uploads


async def test_a_command_naming_other_bytes_is_not_this_uploads(vp, upload):
    await vp.on_file_received(upload, "10.0.0.5")

    await vp.on_print_command("part", {"file": NAME, "md5": "0" * 32})
    vp._enqueue_print_queue.assert_not_awaited()

    await vp.on_print_command("part", {"file": NAME, "md5": _md5(upload).upper()})
    vp._enqueue_print_queue.assert_awaited_once()


async def test_a_digest_sentinel_proves_nothing_either_way(vp, upload):
    await vp.on_file_received(upload, "10.0.0.5")
    await vp.on_print_command("part", {"file": NAME, "md5": "from_sd_card"})

    vp._enqueue_print_queue.assert_awaited_once()


async def test_another_senders_command_is_not_this_upload(vp, upload):
    person = SimpleNamespace(user_id=7)
    await vp.on_file_received(upload, "10.0.0.5", sender=person)
    await vp.on_print_command("part", {"file": NAME}, None)

    vp._enqueue_print_queue.assert_not_awaited()

    await vp.on_print_command("part", {"file": NAME}, person)
    assert vp._enqueue_print_queue.call_args.args[2] is person


async def test_without_the_setting_every_upload_takes_the_queue_path(vp, upload):
    vp.send_to_library = False
    await vp.on_file_received(upload, "10.0.0.5")

    vp._add_to_print_queue.assert_awaited_once()
    vp._save_to_library.assert_not_awaited()


async def test_a_send_is_no_missing_print_options(vp, upload):
    vp.activities.closing = True
    await vp.on_file_received(upload, "10.0.0.5")

    assert vp.missing_options == 0


async def test_an_upload_that_is_no_job_is_not_kept(vp, tmp_path):
    cover = tmp_path / "cover.png"
    cover.write_bytes(b"png")
    vp._save_to_library = AsyncMock(return_value=None)

    await vp.on_file_received(cover, "10.0.0.5")

    assert vp._kept_uploads == {}
    vp._enqueue_print_queue.assert_not_awaited()


async def test_a_failed_library_save_is_not_kept(vp, upload):
    vp._save_to_library = AsyncMock(return_value=None)
    await vp.on_file_received(upload, "10.0.0.5")
    await vp.on_print_command("part", {"file": NAME})

    assert vp._kept_uploads == {}
    vp._enqueue_print_queue.assert_not_awaited()
