"""«Send» goes to the library: the slicer's button decides where an upload goes (#153).

With ``send_to_library`` on in a queue mode, an upload is stored at once and queued only by a print
command of its own -- the same sender and name, the same bytes when the command names a digest, no more
than ``_PRINT_COMMAND_WINDOW`` apart in either order. Everything else is a Send and stays in the library;
a stale command never turns one into a print.
"""

from __future__ import annotations

import asyncio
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


def _write(tmp_path, folder: str, data: bytes):
    path = tmp_path / folder / NAME
    path.parent.mkdir()
    path.write_bytes(data)
    return path


SEND_FILE = SimpleNamespace(id=51, filename=NAME, file_metadata={"plates": [{"index": 1}, {"index": 2}]})
PRINT_FILE = SimpleNamespace(id=52, filename=NAME, file_metadata={"plates": [{"index": 1}]})


async def test_a_print_right_after_a_send_of_its_name_queues_its_own_upload(vp, tmp_path):
    # Bambu Studio 2.7+: the FTP 226 comes before the upload is stored, and Print's command arrives while the
    # second upload is still being saved. It is that upload's -- never the earlier Send's (review r1, F1).
    send, printed = _write(tmp_path, "send", b"send all: two plates"), _write(tmp_path, "print", b"plate 1")

    async def save(file_path, source_ip, sender=None):
        if file_path == send:
            return SEND_FILE
        await vp.on_print_command("part", {"file": NAME, "sequence_id": "7"})
        return PRINT_FILE

    vp._save_to_library = save
    await vp.on_file_received(send, "10.0.0.5")
    await vp.on_file_received(printed, "10.0.0.5")

    vp._enqueue_print_queue.assert_awaited_once()
    assert vp._enqueue_print_queue.call_args.args[0] is PRINT_FILE
    assert vp._kept_uploads == {}


async def test_a_command_during_a_slow_save_is_still_this_uploads(vp, upload, monkeypatch):
    # The window is measured from the upload's arrival, not after its storing (review r1, F2).
    clock = [1000.0]
    monkeypatch.setattr(vp_manager, "time", SimpleNamespace(monotonic=lambda: clock[0], time=time.time))

    async def slow_save(file_path, source_ip, sender=None):
        await vp.on_print_command("part", {"file": NAME})
        clock[0] += vp_manager._PRINT_COMMAND_WINDOW * 2  # a large file on a busy host
        return LIBRARY_FILE

    vp._save_to_library = slow_save
    await vp.on_file_received(upload, "10.0.0.5")

    vp._enqueue_print_queue.assert_awaited_once()


async def test_a_repeat_of_the_used_command_never_prints_the_next_send(vp, tmp_path):
    # A slicer that sends project_file twice: the copy must not wait in the stash for a Send (review r1, F3).
    first, later = _write(tmp_path, "first", b"printed"), _write(tmp_path, "later", b"sent")
    vp._save_to_library = AsyncMock(side_effect=[LIBRARY_FILE, SEND_FILE])

    await vp.on_file_received(first, "10.0.0.5")
    await vp.on_print_command("part", {"file": NAME, "sequence_id": "7"})
    await vp.on_print_command("part", {"file": NAME, "sequence_id": "7"})
    await vp.on_file_received(later, "10.0.0.5")

    vp._enqueue_print_queue.assert_awaited_once()
    assert NAME in vp._kept_uploads


async def test_the_next_plates_print_under_the_same_name_is_queued_too(vp, tmp_path):
    # Bambu Studio uploads every plate of a project under one name and numbers each command anew.
    plate1, plate2 = _write(tmp_path, "plate1", b"plate 1"), _write(tmp_path, "plate2", b"plate 2")
    vp._save_to_library = AsyncMock(side_effect=[LIBRARY_FILE, PRINT_FILE])

    await vp.on_file_received(plate1, "10.0.0.5")
    await vp.on_print_command("part", {"file": NAME, "sequence_id": "7"})
    await vp.on_file_received(plate2, "10.0.0.5")
    await vp.on_print_command("part", {"file": NAME, "sequence_id": "8"})

    assert [call.args[0] for call in vp._enqueue_print_queue.call_args_list] == [LIBRARY_FILE, PRINT_FILE]


class _GatedSave:
    """A library save that, per path, waits for the test to let it end (a slow host)."""

    def __init__(self, results):
        self.results = results
        self.gates = {path: asyncio.Event() for path in results}
        self.entered = {path: asyncio.Event() for path in results}

    async def __call__(self, file_path, source_ip, sender=None):
        self.entered[file_path].set()
        await self.gates[file_path].wait()
        return self.results[file_path]


async def test_a_send_still_being_stored_never_takes_the_next_prints_command(vp, tmp_path):
    # Only the newest arrival of a name decides (review r2): the Send's storing ends first, after the Print
    # of the same name arrived and its command came.
    send, printed = _write(tmp_path, "send", b"send all"), _write(tmp_path, "print", b"plate 1")
    save = _GatedSave({send: SEND_FILE, printed: PRINT_FILE})
    vp._save_to_library = save

    send_task = asyncio.create_task(vp.on_file_received(send, "10.0.0.5"))
    await save.entered[send].wait()
    print_task = asyncio.create_task(vp.on_file_received(printed, "10.0.0.5"))
    await save.entered[printed].wait()
    await vp.on_print_command("part", {"file": NAME, "sequence_id": "9"})
    save.gates[send].set()
    await send_task
    save.gates[printed].set()
    await print_task

    assert [call.args[0] for call in vp._enqueue_print_queue.call_args_list] == [PRINT_FILE]
    assert vp._kept_uploads == {}


async def test_a_send_ending_after_the_print_was_kept_leaves_it_in_place(vp, tmp_path):
    # The second order: the Print is stored and waits for its command; the older Send's storing ends later.
    send, printed = _write(tmp_path, "send", b"send all"), _write(tmp_path, "print", b"plate 1")
    save = _GatedSave({send: SEND_FILE, printed: PRINT_FILE})
    vp._save_to_library = save

    send_task = asyncio.create_task(vp.on_file_received(send, "10.0.0.5"))
    await save.entered[send].wait()
    save.gates[printed].set()
    await vp.on_file_received(printed, "10.0.0.5")
    save.gates[send].set()
    await send_task
    await vp.on_print_command("part", {"file": NAME, "sequence_id": "9"})

    assert [call.args[0] for call in vp._enqueue_print_queue.call_args_list] == [PRINT_FILE]
    assert vp._arrivals == {}


async def _print_then_send(vp, tmp_path, *, md5_in_command: bool, print_ends_first: bool):
    # Print U1, its command during U1's storing (right after its 226), then a Send U2 of the name arrives
    # while U1 is still being stored (review r3).
    printed, send = _write(tmp_path, "print", b"plate 1"), _write(tmp_path, "send", b"send all")
    save = _GatedSave({printed: PRINT_FILE, send: SEND_FILE})
    vp._save_to_library = save

    print_task = asyncio.create_task(vp.on_file_received(printed, "10.0.0.5"))
    await save.entered[printed].wait()
    command = {"file": NAME, "sequence_id": "9"}
    if md5_in_command:
        command["md5"] = _md5(printed)
    await vp.on_print_command("part", command)
    send_task = asyncio.create_task(vp.on_file_received(send, "10.0.0.5"))
    await save.entered[send].wait()
    first, second = (print_task, send_task) if print_ends_first else (send_task, print_task)
    save.gates[printed if print_ends_first else send].set()
    await first
    save.gates[send if print_ends_first else printed].set()
    await second


@pytest.mark.parametrize("md5_in_command", [False, True])
@pytest.mark.parametrize("print_ends_first", [True, False])
async def test_a_print_whose_command_came_keeps_it_when_a_send_of_its_name_follows(
    vp, tmp_path, md5_in_command, print_ends_first
):
    await _print_then_send(vp, tmp_path, md5_in_command=md5_in_command, print_ends_first=print_ends_first)

    assert [call.args[0] for call in vp._enqueue_print_queue.call_args_list] == [PRINT_FILE]
    assert vp._kept_uploads[NAME].library_file is SEND_FILE
    assert vp._arrivals == {} and vp._bound_commands == {}


async def test_two_plates_printed_back_to_back_under_one_name_are_both_queued(vp, tmp_path):
    # Plate 2 of the same project arrives while plate 1 is still being stored (review r3).
    plate1, plate2 = _write(tmp_path, "p1", b"plate 1"), _write(tmp_path, "p2", b"plate 2")
    save = _GatedSave({plate1: LIBRARY_FILE, plate2: PRINT_FILE})
    vp._save_to_library = save

    t1 = asyncio.create_task(vp.on_file_received(plate1, "10.0.0.5"))
    await save.entered[plate1].wait()
    await vp.on_print_command("part", {"file": NAME, "sequence_id": "9"})
    t2 = asyncio.create_task(vp.on_file_received(plate2, "10.0.0.5"))
    await save.entered[plate2].wait()
    save.gates[plate1].set()
    await t1
    await vp.on_print_command("part", {"file": NAME, "sequence_id": "10"})
    save.gates[plate2].set()
    await t2

    assert [call.args[0] for call in vp._enqueue_print_queue.call_args_list] == [LIBRARY_FILE, PRINT_FILE]


async def test_a_command_bound_to_an_upload_whose_save_fails_is_dropped(vp, tmp_path):
    # The upload it was bound to never reached the library: the command does not wait for a later one.
    failed, later = _write(tmp_path, "failed", b"plate 1"), _write(tmp_path, "later", b"sent")
    save = _GatedSave({failed: None, later: SEND_FILE})
    vp._save_to_library = save

    task = asyncio.create_task(vp.on_file_received(failed, "10.0.0.5"))
    await save.entered[failed].wait()
    await vp.on_print_command("part", {"file": NAME, "sequence_id": "9"})
    save.gates[failed].set()
    await task
    save.gates[later].set()
    await vp.on_file_received(later, "10.0.0.5")

    vp._enqueue_print_queue.assert_not_awaited()
    assert vp._slicer_print_options == {} and vp._bound_commands == {}


THIRD_FILE = SimpleNamespace(id=53, filename=NAME, file_metadata={})


async def test_a_repeat_while_its_upload_is_stored_never_prints_the_next_send(vp, tmp_path):
    # The slicer sends the same command twice while the upload is being stored (review r4).
    printed, later = _write(tmp_path, "print", b"plate 1"), _write(tmp_path, "later", b"sent")
    save = _GatedSave({printed: PRINT_FILE, later: THIRD_FILE})
    vp._save_to_library = save

    task = asyncio.create_task(vp.on_file_received(printed, "10.0.0.5"))
    await save.entered[printed].wait()
    await vp.on_print_command("part", {"file": NAME, "sequence_id": "9"})
    await vp.on_print_command("part", {"file": NAME, "sequence_id": "9"})
    save.gates[printed].set()
    await task
    save.gates[later].set()
    await vp.on_file_received(later, "10.0.0.5")

    assert [call.args[0] for call in vp._enqueue_print_queue.call_args_list] == [PRINT_FILE]
    assert vp._kept_uploads[NAME].library_file is THIRD_FILE


async def test_a_command_first_print_repeated_while_stored_never_prints_the_next_send(vp, tmp_path):
    # An older slicer: the command before the upload, its copy while the upload is stored (review r4).
    printed, later = _write(tmp_path, "print", b"plate 1"), _write(tmp_path, "later", b"sent")
    save = _GatedSave({printed: PRINT_FILE, later: THIRD_FILE})
    vp._save_to_library = save

    await vp.on_print_command("part", {"file": NAME, "sequence_id": "9"})
    task = asyncio.create_task(vp.on_file_received(printed, "10.0.0.5"))
    await save.entered[printed].wait()
    await vp.on_print_command("part", {"file": NAME, "sequence_id": "9"})
    save.gates[printed].set()
    await task
    save.gates[later].set()
    await vp.on_file_received(later, "10.0.0.5")

    assert [call.args[0] for call in vp._enqueue_print_queue.call_args_list] == [PRINT_FILE]
    assert vp._slicer_print_options == {}


async def test_every_plates_number_is_remembered_when_they_are_queued_out_of_order(vp, tmp_path):
    # Two plates of one name, plate 2 queued first; then a repeat of plate 2's command and a Send (review r4).
    plate1, plate2 = _write(tmp_path, "p1", b"plate 1"), _write(tmp_path, "p2", b"plate 2")
    later = _write(tmp_path, "later", b"sent")
    save = _GatedSave({plate1: LIBRARY_FILE, plate2: PRINT_FILE, later: THIRD_FILE})
    vp._save_to_library = save

    t1 = asyncio.create_task(vp.on_file_received(plate1, "10.0.0.5"))
    await save.entered[plate1].wait()
    await vp.on_print_command("part", {"file": NAME, "sequence_id": "9"})
    t2 = asyncio.create_task(vp.on_file_received(plate2, "10.0.0.5"))
    await save.entered[plate2].wait()
    await vp.on_print_command("part", {"file": NAME, "sequence_id": "10"})
    save.gates[plate2].set()
    await t2
    save.gates[plate1].set()
    await t1
    await vp.on_print_command("part", {"file": NAME, "sequence_id": "10"})
    save.gates[later].set()
    await vp.on_file_received(later, "10.0.0.5")

    assert [call.args[0] for call in vp._enqueue_print_queue.call_args_list] == [PRINT_FILE, LIBRARY_FILE]
    assert vp._kept_uploads[NAME].library_file is THIRD_FILE


async def test_a_stashed_copy_goes_when_its_number_is_noted_and_never_prints_a_slow_send(vp, tmp_path, monkeypatch):
    # A command-first slicer firing twice: the original waits in the stash, the copy binds to the upload. The
    # original must not outlive the record and print a Send of the name stored slowly (review r5).
    clock = [1000.0]
    monkeypatch.setattr(vp_manager, "time", SimpleNamespace(monotonic=lambda: clock[0], time=time.time))
    printed, later = _write(tmp_path, "print", b"plate 1"), _write(tmp_path, "later", b"sent")
    save = _GatedSave({printed: PRINT_FILE, later: THIRD_FILE})
    vp._save_to_library = save

    await vp.on_print_command("part", {"file": NAME, "sequence_id": "9"})
    task = asyncio.create_task(vp.on_file_received(printed, "10.0.0.5"))
    await save.entered[printed].wait()
    await vp.on_print_command("part", {"file": NAME, "sequence_id": "9"})
    assert vp._slicer_print_options == {}
    clock[0] += 3
    save.gates[printed].set()
    await task
    clock[0] += 10
    task = asyncio.create_task(vp.on_file_received(later, "10.0.0.5"))
    await save.entered[later].wait()
    clock[0] += 6  # the Send's storing ends after the record of the number has run out
    save.gates[later].set()
    await task

    assert [call.args[0] for call in vp._enqueue_print_queue.call_args_list] == [PRINT_FILE]
    assert vp._kept_uploads[NAME].library_file is THIRD_FILE
