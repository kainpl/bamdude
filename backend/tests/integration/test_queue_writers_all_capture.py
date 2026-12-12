"""The remaining queue writers capture, and the readers answer from the copy.

Spec: ``60-specs/queue-source-spool-spec.md`` §2 (the writer list, and the two
exemptions), §5 (capture before the rows exist), §7 (one descriptor: intake,
requirements, routing preview and eligibility read the same bytes) and S1/S2/S7.

Task 4 converted the three main producers. What is here is everything else that
creates a runnable job — the Telegram bot's two scenes, the virtual printer's two
modes — plus the half that makes those jobs survive the loss of the original: the
requirements reader and the auto-queue's eligibility answer for a row whose
``library_file_id`` and ``archive_id`` are both NULL.

Three shapes recur, each pinning one rule:

* **the read of the ORIGINAL is counted** (``reads``), because content dedup
  means one blob cannot tell one capture from three;
* **a stale id of the wrong kind refuses**, with no read at all — archive ids
  and library ids are independent sequences, so a fall-through would capture a
  stranger's bytes (Task 4's Major, repeated here for the writers that resolve
  their own source);
* **a refusal leaves nothing**: no blob, no job row, no ``.part``.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.core import database
from backend.app.core.config import settings
from backend.app.models.archive import PrintArchive
from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.library import LibraryFile
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.queue_source import FORMAT_3MF, QueueSource
from backend.app.services import queue_sources
from backend.app.services.archive import sd_stem
from backend.app.services.auto_queue_eligibility import find_eligible_printer
from backend.app.services.filament_intake import item_descriptor, read_item_requirements, routing_detail
from backend.app.services.filament_policy_write import routing_update
from backend.app.services.queue_source_descriptor import SOURCE_SNAPSHOT_VERSION, source_snapshot
from backend.app.services.virtual_printer.manager import VirtualPrinterInstance
from backend.tests.fixtures.filament_routing_cases import write_routing_3mf
from backend.tests.integration.queue_test_database import test_engine  # noqa: F401
from backend.tests.integration.test_filament_routing_dispatch import setup_source

pytestmark = pytest.mark.integration


PLATE_FILAMENTS = [{"id": 3, "type": "PLA", "color": "#FF0000", "used_g": "0.0001"}]


# --------------------------------------------------------------------------- #
# Harness (the same seams Task 4's suite uses — see test_queue_add_captures_once)
# --------------------------------------------------------------------------- #


@pytest.fixture(autouse=True)
def clean_spool_state():
    """Process-global capture state must not travel between tests."""
    queue_sources._reset_state()
    yield
    deadline = time.monotonic() + 10
    while queue_sources.active_captures() and time.monotonic() < deadline:  # pragma: no cover - drain
        time.sleep(0.01)
    queue_sources._reset_state()


@pytest.fixture
def sessions(test_engine, monkeypatch):
    """The publication owns its own transaction, so it needs the TEST factory."""
    factory = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database, "async_session", factory)
    return factory


@pytest.fixture
def add_announcement(monkeypatch, sessions):
    observed = []

    async def capture(*, db, job_name, target, printer_id, printer_name):
        # A different connection can see the committed rows at notification time.
        model = AutoQueueItem if printer_id is None else PrintQueueItem
        async with sessions() as observer:
            count = await observer.scalar(select(func.count()).select_from(model))
        observed.append((job_name, target, count))

    monkeypatch.setattr("backend.app.services.notification_service.notification_service.on_queue_job_added", capture)
    return observed


@pytest.fixture
def reads(monkeypatch):
    """Every read of an ORIGINAL file, in order — one per capture."""
    seen: list[Path] = []
    real = queue_sources._open_source

    def spy(path: Path):
        seen.append(Path(path))
        return real(path)

    monkeypatch.setattr(queue_sources, "_open_source", spy)
    return seen


async def blobs(db) -> list[QueueSource]:
    return list((await db.execute(select(QueueSource).order_by(QueueSource.id))).scalars())


def object_of(source: QueueSource) -> Path:
    return Path(settings.base_dir) / source.relative_path


def staging_litter() -> list[Path]:
    root = queue_sources.staging_root()
    return sorted(root.glob("*.part")) if root.is_dir() else []


async def count_of(db, model) -> int:
    return (await db.execute(select(func.count()).select_from(model))).scalar()


async def pending_count_of(db, queue_id: int) -> int:
    """The queue's CACHED counter -- what ``GET /queues/`` answers -- read fresh."""
    from backend.app.models.printer_queue import PrinterQueue

    return (await db.get(PrinterQueue, queue_id, populate_existing=True)).pending_count


def a_callback():
    return SimpleNamespace(answer=AsyncMock(), message=SimpleNamespace())


def a_state(data: dict):
    return SimpleNamespace(get_data=AsyncMock(return_value=data), clear=AsyncMock(), update_data=AsyncMock())


def answered(callback) -> str:
    return callback.answer.await_args.args[0]


async def published_blob(sessions, path: Path) -> QueueSource:
    """A real capture and publication of ``path`` with no job attached to it."""
    receipt = await queue_sources.capture(
        queue_sources.CaptureRequest(path=path, format=FORMAT_3MF, display_filename=path.name)
    )

    async def attach(session: AsyncSession, source: QueueSource) -> None:
        return None

    return await queue_sources.publish(receipt, attach, session_factory=sessions)


def snapshot_of(blob: QueueSource, *, filename: str, plate_fallback: int | None = None) -> dict:
    from backend.app.services.queue_source_descriptor import QueueSourceDescriptor

    return source_snapshot(
        QueueSourceDescriptor(
            path=object_of(blob),
            format=blob.format,
            sha256=blob.sha256,
            size_bytes=blob.size_bytes,
            display_filename=filename,
            plate_fallback=plate_fallback,
            provenance={"kind": "library_file", "id": 0},
        )
    )


# --------------------------------------------------------------------------- #
# The Telegram bot — library scene, "add to queue"
# --------------------------------------------------------------------------- #


async def test_the_bots_library_add_queues_from_a_captured_copy(
    db_session, tmp_path, printer_factory, monkeypatch, sessions, reads, add_announcement
):
    """``lib:add_queue`` used to build the row with nothing but an id.

    It is the bot's plainest door — no routing, no plate — which is exactly why
    it must still capture: the operator pressed the button, and the job has to
    outlive the laptop the file came from.
    """
    from backend.app.services.telegram_handlers.library_scene import cb_library_add_queue

    source, printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    await db_session.commit()
    original = Path(source.file_path)
    callback = a_callback()

    with patch("backend.app.services.telegram_handlers.start.cmd_start", new=AsyncMock()):
        await cb_library_add_queue(callback, a_state({"file_id": source.id, "printer_id": printer.id}), tg_chat=None)

    item = (await db_session.execute(select(PrintQueueItem))).scalar_one()
    rows = await blobs(db_session)
    assert len(rows) == 1
    assert reads == [original]
    assert item.queue_source_id == rows[0].id
    assert item.queue_id == queue.id
    assert item.library_file_id == source.id
    assert item.source_snapshot == {
        "version": SOURCE_SNAPSHOT_VERSION,
        # The row the bytes came from, with its incarnation (G03 B, A27).
        "provenance": {"kind": "library_file", "id": source.id, "incarnation": source.recovery_identity},
        "display_filename": source.filename,
        "format": "3mf",
        "plate_fallback": None,
        # The library row has no content hash, so its declaration cannot count.
        "swap_compatible": None,
        "swap_reason": "hash_missing",
    }
    assert rows[0].sha256 == hashlib.sha256(original.read_bytes()).hexdigest()
    assert object_of(rows[0]).is_file()
    assert staging_litter() == []
    assert callback.answer.await_args.kwargs.get("show_alert") is not True
    assert await pending_count_of(db_session, queue.id) == 1, "the card's counter is recounted (G03 D7.2)"
    assert add_announcement == [(sd_stem(source.filename), printer.name, 1)]


async def test_the_bots_library_add_refuses_a_file_id_that_names_an_archive(
    db_session, tmp_path, printer_factory, monkeypatch, sessions, reads
):
    """A stale ``file_id`` is a LIBRARY id, and nothing else (obligation A).

    The scene's id came from a library listing; if that row is gone, the same
    number very often names a real, unrelated **archive**, because the two tables
    count independently. Capturing that archive's bytes would queue a stranger's
    model under this file's name, and nothing afterwards would look wrong.
    """
    from backend.app.services.telegram_handlers.library_scene import cb_library_add_queue

    _source, printer, _queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    other = write_routing_3mf(tmp_path / "stranger.gcode.3mf", {1: PLATE_FILAMENTS})
    # An explicit id, because the two sequences are independent: what the scene
    # remembers is a library id, and here that number names only an archive.
    archive = PrintArchive(
        id=4242,
        filename=other.name,
        file_path=str(other),
        file_size=other.stat().st_size,
        print_name="stranger",
        status="completed",
    )
    db_session.add(archive)
    await db_session.commit()
    assert (
        await db_session.execute(select(LibraryFile).where(LibraryFile.id == archive.id))
    ).scalar_one_or_none() is None, "fixture no longer reproduces the id collision"
    callback = a_callback()

    with patch("backend.app.services.telegram_handlers.start.cmd_start", new=AsyncMock()) as menu:
        await cb_library_add_queue(callback, a_state({"file_id": archive.id, "printer_id": printer.id}), tg_chat=None)

    assert reads == [], "nothing may be read for a library id that names no library file"
    assert await blobs(db_session) == []
    assert await count_of(db_session, PrintQueueItem) == 0
    assert staging_litter() == []
    assert callback.answer.await_args.kwargs.get("show_alert") is True
    assert answered(callback) == routing_detail("source_unreadable")["message"], "say what was wrong, not 'failed'"
    assert menu.await_count == 1, "a refusal ends the scene where every other outcome does – at the menu"


async def test_the_bot_tells_the_operator_which_refusal_it_was(
    db_session, tmp_path, printer_factory, monkeypatch, sessions
):
    """Obligation D: "failed" taught an operator nothing about busy or no space.

    The taxonomy is not re-tabulated here — the message is the one the HTTP
    routes answer with, taken off the refusal the capture service raised.
    """
    from backend.app.services.telegram_handlers.library_scene import cb_library_add_queue

    source, printer, _queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    await db_session.commit()

    async def busy(_request):
        raise queue_sources.QueueSourceBusy()

    monkeypatch.setattr(queue_sources, "capture", busy)
    callback = a_callback()

    with patch("backend.app.services.telegram_handlers.start.cmd_start", new=AsyncMock()):
        await cb_library_add_queue(callback, a_state({"file_id": source.id, "printer_id": printer.id}), tg_chat=None)

    assert answered(callback) == routing_detail("source_copy_busy")["message"]
    assert await count_of(db_session, PrintQueueItem) == 0


# --------------------------------------------------------------------------- #
# The Telegram bot — queue scene, per-printer confirm and the auto-queue target
# --------------------------------------------------------------------------- #


async def test_the_bots_queue_confirm_captures_once_and_routes_off_the_copy(
    db_session, tmp_path, printer_factory, monkeypatch, sessions, reads
):
    """``qadd:confirm`` reads routing too — from the captured bytes (§5 step 4)."""
    from backend.app.services.telegram_handlers.queue_scene import cb_qadd_confirm

    source, printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    await db_session.commit()
    original = Path(source.file_path)
    real_capture = queue_sources.capture

    async def capture_then_lose_the_original(request):
        staged = await real_capture(request)
        original.unlink()
        return staged

    monkeypatch.setattr(queue_sources, "capture", capture_then_lose_the_original)
    callback = a_callback()

    with patch("backend.app.services.telegram_handlers.queue.render_queue", new=AsyncMock()):
        await cb_qadd_confirm(callback, a_state({"file_id": source.id, "printer_id": printer.id}), tg_chat=None)

    item = (await db_session.execute(select(PrintQueueItem))).scalar_one()
    rows = await blobs(db_session)
    assert len(rows) == 1 and reads == [original]
    assert not original.exists(), "the evidence below had to come from the copy"
    assert item.queue_source_id == rows[0].id
    assert item.queue_id == queue.id
    assert item.plate_id == 15
    assert item.filament_routing and json.loads(item.filament_routing)["resolved_plate_id"] == 15
    assert item.source_snapshot["display_filename"] == source.filename
    assert staging_litter() == []
    assert await pending_count_of(db_session, queue.id) == 1, "the card's counter is recounted (G03 D7.2)"


@pytest.mark.parametrize("door", ["library_queue", "queue_scene", "print_now"])
async def test_telegram_uses_the_linked_operators_saved_print_profile(
    db_session, tmp_path, printer_factory, monkeypatch, sessions, door
):
    from backend.app.models.macro import Macro
    from backend.app.models.print_options_preference import PrintOptionsPreference
    from backend.app.models.user import User
    from backend.app.services import swap_compatibility
    from backend.app.services.background_dispatch import background_dispatch
    from backend.app.services.telegram_handlers.library_scene import cb_library_add_queue, cb_library_print_now
    from backend.app.services.telegram_handlers.queue_scene import cb_qadd_confirm
    from backend.tests.integration.test_library_step_jobs_authority import _chat

    source, printer, queue, _ = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    printer.swap_mode_enabled = True
    source.file_hash = hashlib.sha256(Path(source.file_path).read_bytes()).hexdigest()
    swap_compatibility.write_source_declaration(source, value=False, sha256=source.file_hash, origin="classifier")
    owner = User(username="telegram-worker", email="telegram-worker@example.com", is_active=True)
    keep = Macro(name="Selected", event="print_started", printer_models='["P1P"]')
    omit = Macro(name="Deselected", event="print_started", printer_models='["P1P"]')
    db_session.add_all([owner, keep, omit])
    await db_session.flush()
    options = {
        "bed_levelling": "auto",
        "flow_cali": "off",
        "layer_inspect": True,
        "timelapse": True,
        "timelapse_storage": "external",
        "mesh_mode_fast_check": False,
        "gcode_injection": True,
        "nozzle_offset_cali": "off",
    }
    events = ["swap_mode_start"]
    db_session.add_all(
        [
            PrintOptionsPreference(
                user_id=owner.id,
                printer_model="C11",
                options={
                    "print_options": options,
                    "swap_macros": {"execute": True, "events": events},
                    "event_macros": {"deselected_ids": [omit.id]},
                },
            ),
            PrintOptionsPreference(
                user_id=None,
                printer_model="P1P",
                options={
                    "print_options": {**options, "timelapse": False, "bed_levelling": "on"},
                    "swap_macros": {"execute": False},
                },
            ),
        ]
    )
    chat = await _chat(db_session, ["queue:create", "library:read", "printers:control"])
    chat.user_id = owner.id
    await db_session.commit()
    callback = a_callback()
    state = a_state({"file_id": source.id, "file_name": source.filename, "printer_id": printer.id})

    if door == "print_now":
        dispatch = AsyncMock()
        monkeypatch.setattr(background_dispatch, "dispatch_print_library_file", dispatch)
        with patch("backend.app.services.telegram_handlers.start.cmd_start", new=AsyncMock()):
            await cb_library_print_now(callback, state, tg_chat=chat)
        request = dispatch.await_args.kwargs
        assert request["requested_by_user_id"] == owner.id
        assert request["options"] == {
            **options,
            "execute_swap_macros": True,
            "swap_macro_events": events,
            "selected_macro_ids": [keep.id],
        }
        return
    if door == "library_queue":
        with patch("backend.app.services.telegram_handlers.start.cmd_start", new=AsyncMock()):
            await cb_library_add_queue(callback, state, tg_chat=chat)
    else:
        with patch("backend.app.services.telegram_handlers.queue.render_queue", new=AsyncMock()):
            await cb_qadd_confirm(callback, state, tg_chat=chat)
    item = (await db_session.execute(select(PrintQueueItem))).scalar_one()
    assert (item.created_by_id, item.queue_id) == (owner.id, queue.id)
    assert (item.bed_levelling_mode, item.flow_cali_mode, item.nozzle_offset_cali_mode) == ("auto", "off", "off")
    assert item.timelapse is True and item.timelapse_storage == "external"
    assert item.gcode_injection is True and item.mesh_mode_fast_check is False
    assert item.execute_swap_macros is True and json.loads(item.swap_macro_events) == events
    assert json.loads(item.selected_macro_ids) == [keep.id]


@pytest.mark.parametrize("scene", ["library", "queue"])
async def test_telegram_queue_writers_reject_incompatible_captured_file(
    db_session, tmp_path, printer_factory, monkeypatch, sessions, scene
):
    """A stale library model cannot place A1 G-code on the selected P1P."""
    source, printer, _queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    source.file_metadata = {"sliced_for_model": "P1P"}
    await db_session.commit()
    write_routing_3mf(Path(source.file_path), {15: PLATE_FILAMENTS}, model="A1")
    callback = a_callback()
    state = a_state({"file_id": source.id, "printer_id": printer.id})

    if scene == "library":
        from backend.app.services.telegram_handlers.library_scene import cb_library_add_queue

        with patch("backend.app.services.telegram_handlers.start.cmd_start", new=AsyncMock()):
            await cb_library_add_queue(callback, state, tg_chat=None)
    else:
        from backend.app.services.telegram_handlers.queue_scene import cb_qadd_confirm

        with patch("backend.app.services.telegram_handlers.queue.render_queue", new=AsyncMock()):
            await cb_qadd_confirm(callback, state, tg_chat=None)

    assert await count_of(db_session, PrintQueueItem) == 0
    assert await blobs(db_session) == []
    assert callback.answer.await_args.kwargs.get("show_alert") is True


async def test_the_bots_auto_queue_target_reports_the_real_refusal(
    db_session, tmp_path, printer_factory, monkeypatch, sessions
):
    """The auto-queue half of the scene goes through the converted writer already,
    so what is left to prove is that its refusal survives the handler."""
    from backend.app.services.telegram_handlers.queue_scene import _add_to_auto_queue

    source, _printer, _queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    await db_session.commit()

    async def no_space(_request):
        raise queue_sources.NoSpace()

    monkeypatch.setattr(queue_sources, "capture", no_space)
    callback = a_callback()

    with patch("backend.app.services.telegram_handlers.queue.render_queue", new=AsyncMock()):
        await _add_to_auto_queue(callback, "en", source.id, "P1P", None)

    assert answered(callback) == routing_detail("source_spool_no_space")["message"]
    assert await count_of(db_session, AutoQueueItem) == 0
    assert staging_litter() == []


# --------------------------------------------------------------------------- #
# N52: the bot's four doors judge the chat's filaments — its group ∩ its person
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("door", ["print_now", "library_queue", "qadd", "auto_queue"])
async def test_the_bots_doors_refuse_a_filament_the_chat_may_not_print(
    db_session, tmp_path, printer_factory, monkeypatch, sessions, door
):
    """A chat whose group blocks PLA is told why, in the system language, and nothing is written or sent."""
    from backend.app.models.group import Group
    from backend.tests.integration.test_library_step_jobs_authority import _chat

    monkeypatch.setattr("backend.app.services.background_dispatch.async_session", sessions)
    source, printer, _queue, mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    chat = await _chat(db_session, ["queue:create", "library:read", "printers:control"])
    group = await db_session.get(Group, chat.group_id)
    group.restrict_filaments = True
    group.filament_rule_mode = "block"
    group.filament_rules = [{"match": "material", "value": "PLA"}]
    await db_session.commit()
    callback = a_callback()
    state = a_state({"file_id": source.id, "file_name": source.filename, "printer_id": printer.id})

    with (
        patch("backend.app.services.telegram_handlers.start.cmd_start", new=AsyncMock()),
        patch("backend.app.services.telegram_handlers.queue.render_queue", new=AsyncMock()),
    ):
        if door == "print_now":
            from backend.app.services.telegram_handlers.library_scene import cb_library_print_now

            await cb_library_print_now(callback, state, tg_chat=chat)
        elif door == "library_queue":
            from backend.app.services.telegram_handlers.library_scene import cb_library_add_queue

            await cb_library_add_queue(callback, state, tg_chat=chat)
        elif door == "qadd":
            from backend.app.services.telegram_handlers.queue_scene import cb_qadd_confirm

            await cb_qadd_confirm(callback, state, tg_chat=chat)
        else:
            from backend.app.services.telegram_handlers.queue_scene import _add_to_auto_queue

            await _add_to_auto_queue(callback, "en", source.id, "P1P", chat)

    assert answered(callback) == routing_detail("filament_not_allowed", slot=3, filament="PLA")["message"]
    assert await count_of(db_session, PrintQueueItem) == 0
    assert await count_of(db_session, AutoQueueItem) == 0
    mqtt._client.publish.assert_not_called()


# --------------------------------------------------------------------------- #
# The virtual printer — both modes
# --------------------------------------------------------------------------- #


async def a_vp(tmp_path, test_engine, printer, *, mode: str) -> VirtualPrinterInstance:
    return VirtualPrinterInstance(
        vp_id=1,
        name="Synthetic",
        mode=mode,
        model="C11",
        access_code="00000000",
        serial_suffix="000000001",
        target_printer_id=printer.id,
        auto_dispatch=True,
        base_dir=tmp_path,
        session_factory=async_sessionmaker(test_engine, expire_on_commit=False),
    )


async def test_a_slicer_send_all_captures_once_for_every_plate(
    db_session, test_engine, tmp_path, printer_factory, monkeypatch, sessions, reads, add_announcement
):
    """A multi-plate Send All is one upload: one capture, one blob, N rows (A01)."""
    source, printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    write_routing_3mf(Path(source.file_path), {1: PLATE_FILAMENTS, 2: PLATE_FILAMENTS})
    source.file_metadata = {"sliced_for_model": "P1P", "plates": [{"index": 1}, {"index": 2}]}
    source.file_size = Path(source.file_path).stat().st_size
    await db_session.commit()
    vp = await a_vp(tmp_path, test_engine, printer, mode="print_queue")
    monkeypatch.setattr(vp, "_save_to_library", AsyncMock(return_value=source))
    monkeypatch.setattr(vp, "_find_best_queue", AsyncMock(return_value=queue))

    await vp._add_to_print_queue(Path(source.file_path), "127.0.0.1")

    items = list((await db_session.execute(select(PrintQueueItem).order_by(PrintQueueItem.position))).scalars())
    rows = await blobs(db_session)
    assert len(items) == 2 and len(rows) == 1
    assert reads == [Path(source.file_path)], "one upload is one capture, never one per plate"
    assert {item.queue_source_id for item in items} == {rows[0].id}
    assert [item.plate_id for item in items] == [1, 2]
    assert [item.position for item in items] == [1, 2]
    assert all(item.source_snapshot["display_filename"] == source.filename for item in items)
    assert all(item.queue_id == queue.id for item in items)
    # The late-MQTT registry still names the rows it may retro-stamp.
    assert vp._recent_queue_items[Path(source.file_path).name][0] == [item.id for item in items]
    assert staging_litter() == []
    assert await pending_count_of(db_session, queue.id) == 2, "the card's counter is recounted (G03 D7.2)"
    assert add_announcement == [(sd_stem(source.filename), printer.name, 2)]


async def test_a_slicer_upload_naming_a_plate_the_file_lacks_leaves_nothing(
    db_session, test_engine, tmp_path, printer_factory, monkeypatch, sessions, reads
):
    """Obligation B, on the VP: the plate is checked between capture and publish."""
    source, printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    source.file_metadata = {"sliced_for_model": "P1P", "plates": [{"index": 9}]}
    await db_session.commit()
    vp = await a_vp(tmp_path, test_engine, printer, mode="print_queue")
    monkeypatch.setattr(vp, "_save_to_library", AsyncMock(return_value=source))
    monkeypatch.setattr(vp, "_find_best_queue", AsyncMock(return_value=queue))

    await vp._add_to_print_queue(Path(source.file_path), "127.0.0.1")

    assert len(reads) == 1, "the file is copied first – that is what makes the plate check real"
    assert await blobs(db_session) == [], "a refused add publishes nothing"
    assert await count_of(db_session, PrintQueueItem) == 0
    assert staging_litter() == [], "the staged copy must be discarded, not left for the grace window"


async def test_a_farm_distributed_slicer_upload_captures_too(
    db_session, test_engine, tmp_path, printer_factory, monkeypatch, sessions, reads, add_announcement
):
    """``auto_queue`` mode has no printer yet, and captures exactly the same."""
    source, printer, _queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    source.file_metadata = {"sliced_for_model": "P1P", "plates": [{"index": 15}]}
    await db_session.commit()
    original = Path(source.file_path)
    vp = await a_vp(tmp_path, test_engine, printer, mode="auto_queue")
    monkeypatch.setattr(vp, "_save_to_library", AsyncMock(return_value=source))
    real_capture = queue_sources.capture

    async def capture_then_lose_the_original(request):
        staged = await real_capture(request)
        original.unlink()
        return staged

    monkeypatch.setattr(queue_sources, "capture", capture_then_lose_the_original)

    await vp._add_to_auto_queue(original, "127.0.0.1")

    item = (await db_session.execute(select(AutoQueueItem))).scalar_one()
    rows = await blobs(db_session)
    assert len(rows) == 1 and reads == [original]
    assert not original.exists()
    assert item.queue_source_id == rows[0].id
    assert item.plate_id == 15, "resolved out of the captured bytes"
    assert item.target_model == "P1P"
    assert json.loads(item.required_filament_types) == ["PLA"]
    assert item.source_snapshot["display_filename"] == source.filename
    assert vp._recent_auto_items[original.name][0] == [item.id]
    assert staging_litter() == []
    assert add_announcement == [(sd_stem(source.filename), "AutoQueue", 1)]


async def test_a_failure_between_the_copy_and_the_publish_still_gives_the_bytes_back(
    db_session, test_engine, tmp_path, printer_factory, monkeypatch, sessions, reads
):
    """Everything between ``capture`` and ``publish`` sits inside one handler.

    The steps in that gap are unglamorous — a session for the saved print options,
    the nozzle parse, a JSON dump — and a failure in any of them used to leave the
    staged file waiting out the collector's one-hour orphan grace on behalf of a
    job nobody was ever going to get.
    """
    source, printer, _queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    source.file_metadata = {"sliced_for_model": "P1P", "plates": [{"index": 15}]}
    await db_session.commit()
    vp = await a_vp(tmp_path, test_engine, printer, mode="auto_queue")
    monkeypatch.setattr(vp, "_save_to_library", AsyncMock(return_value=source))
    monkeypatch.setattr(
        VirtualPrinterInstance,
        "_parse_nozzle_mapping",
        staticmethod(lambda _slicer_opts: 1 / 0),
    )

    await vp._add_to_auto_queue(Path(source.file_path), "127.0.0.1")

    assert len(reads) == 1, "the copy did happen – this is about what follows it"
    assert await count_of(db_session, AutoQueueItem) == 0
    assert await blobs(db_session) == []
    assert staging_litter() == []


# --------------------------------------------------------------------------- #
# §7 — the readers answer from the snapshot, with both original refs NULL
# --------------------------------------------------------------------------- #


async def a_snapshot_job(db, sessions, tmp_path, *, queue_id: int, model=PrintQueueItem, plate_id: int | None = 15):
    """A job that is nothing but its snapshot: both original refs are NULL.

    This is the row every other part of the feature exists for — the library file
    was trashed, the archive purged, the share unplugged — and it must still be
    read, routed and placed.
    """
    original = write_routing_3mf(tmp_path / "orphan.gcode.3mf", {plate_id or 15: PLATE_FILAMENTS})
    blob = await published_blob(sessions, original)
    original.unlink()
    payload = snapshot_of(blob, filename="orphan.gcode.3mf")
    row = (
        PrintQueueItem(
            queue_id=queue_id,
            status="pending",
            position=1,
            plate_id=plate_id,
            queue_source_id=blob.id,
            source_snapshot=payload,
        )
        if model is PrintQueueItem
        else AutoQueueItem(
            status="pending",
            position=1,
            plate_id=plate_id,
            target_model="P1P",
            required_filament_types=json.dumps(["PLA"]),
            queue_source_id=blob.id,
            source_snapshot=payload,
        )
    )
    db.add(row)
    await db.commit()
    return row, blob


async def test_the_requirements_of_a_job_whose_original_rows_are_gone(db_session, tmp_path, printer_factory, sessions):
    """``read_item_requirements`` is the choke point every reader goes through."""
    printer = await printer_factory(model="P1P")
    from backend.app.models.printer_queue import PrinterQueue

    db_session.add(PrinterQueue(id=printer.id, printer_id=printer.id))
    await db_session.commit()
    item, blob = await a_snapshot_job(db_session, sessions, tmp_path, queue_id=printer.id)

    descriptor = await item_descriptor(db_session, item)
    assert descriptor is not None
    assert descriptor.path == object_of(blob) and descriptor.format == "3mf"
    assert descriptor.display_filename == "orphan.gcode.3mf"

    req = await read_item_requirements(db_session, item)
    assert (item.archive_id, item.library_file_id) == (None, None)
    assert req.status == "ok"
    assert req.resolved_plate_id == 15
    assert [f["type"] for f in req.used_filaments] == ["PLA"]


async def test_the_snapshots_plate_fallback_answers_for_the_archive_that_is_gone(
    db_session, tmp_path, printer_factory, sessions
):
    """An archive-sourced job that names no plate used to read ``archive.plate_index``.

    That row can be purged, so the fallback travels in the snapshot — and it has to
    be read from there, or a multi-plate reprint would go back to being ambiguous
    (or, worse, silently resolve to plate 1: the mistake that made ``plate_number``
    inert for months).
    """
    from backend.app.models.printer_queue import PrinterQueue

    printer = await printer_factory(model="P1P")
    db_session.add(PrinterQueue(id=printer.id, printer_id=printer.id))
    original = write_routing_3mf(tmp_path / "two-plates.gcode.3mf", {1: PLATE_FILAMENTS, 2: PLATE_FILAMENTS})
    blob = await published_blob(sessions, original)
    original.unlink()
    item = PrintQueueItem(
        queue_id=printer.id,
        status="pending",
        position=1,
        plate_id=None,
        queue_source_id=blob.id,
        source_snapshot=snapshot_of(blob, filename="two-plates.gcode.3mf", plate_fallback=2),
    )
    db_session.add(item)
    await db_session.commit()

    req = await read_item_requirements(db_session, item)

    assert req.status == "ok", req.reason
    assert req.resolved_plate_id == 2


async def test_a_legacy_job_with_no_source_at_all_still_refuses(db_session, tmp_path, printer_factory, sessions):
    """The other half of the same assertion: it is the SNAPSHOT that made it work.

    A row with neither a snapshot nor an original is the pre-m173 shape after a
    hard delete, and it must keep reporting a refusal rather than acquiring a
    source from somewhere.
    """
    printer = await printer_factory(model="P1P")
    from backend.app.models.printer_queue import PrinterQueue

    db_session.add(PrinterQueue(id=printer.id, printer_id=printer.id))
    item = PrintQueueItem(queue_id=printer.id, status="pending", position=1)
    db_session.add(item)
    await db_session.commit()

    assert await item_descriptor(db_session, item) is None
    req = await read_item_requirements(db_session, item)
    assert req.status != "ok" and req.reason == "source_unreadable"


async def test_eligibility_places_a_job_whose_library_row_is_gone(
    db_session, tmp_path, printer_factory, monkeypatch, sessions
):
    """A17/A02 for the distributor: routing must not need the original row."""
    _source, printer, _queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    await db_session.commit()
    item, _blob = await a_snapshot_job(db_session, sessions, tmp_path, queue_id=printer.id, model=AutoQueueItem)

    result = await find_eligible_printer(db_session, item, set())

    assert result.printer is not None, result.reason
    assert result.printer.id == printer.id
    assert item.plate_id == 15


async def test_a_captured_job_stores_its_own_hash_as_the_revision_and_preflights_without_the_original(
    db_session, tmp_path, printer_factory, monkeypatch, sessions
):
    """A03/S2 at the preflight boundary, and what the stored revision became.

    The routing intent used to carry the ORIGINAL's ``(size, mtime_ns)`` so that
    dispatch could refuse a job whose source had changed underneath it. For a job
    that prints a frozen copy that question is answered differently — the job keeps
    the bytes it accepted — and asking the old way is worse than useless: the copy's
    mtime is not the original's, so every captured job would defer as
    ``source_changed``, and after a restore an mtime means nothing at all.

    So the revision is the captured copy's **hash**: preflight still asks whether
    these are the bytes the intent was written about, it can answer portably, and
    the job preflights fine with the original **deleted**.

    The version is asserted against ``filament_policy.VERSION`` rather than a
    literal - what this test is about is the SHAPE of the revision, and pinning
    the integer only made it fail the next time the policy grew a field.
    """
    from backend.app.schemas.print_queue import PrintQueueItemCreate
    from backend.app.services.filament_policy import VERSION as POLICY_VERSION
    from backend.app.services.filament_preflight import preflight_item
    from backend.app.services.queue_add import add_items_to_printer_queue

    source, printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    await db_session.commit()
    items, _queue = await add_items_to_printer_queue(
        db_session,
        PrintQueueItemCreate(queue_id=queue.id, library_file_id=source.id, plate_id=15),
        None,
    )
    item = items[0]
    stored = json.loads(item.filament_routing)
    blob = await db_session.get(QueueSource, item.queue_source_id)
    assert stored["version"] == POLICY_VERSION
    assert stored["source_identity"]["revision"] == {"sha256": blob.sha256, "size_bytes": blob.size_bytes}
    assert stored["source_identity"]["queue_source_id"] == blob.id
    assert "mtime_ns" not in json.dumps(stored)
    assert stored["resolved_plate_id"] == 15, "the plate is not the revision's to take with it"

    Path(source.file_path).unlink()
    guard = await preflight_item(db_session, item, printer.id)

    assert guard is not None and guard.plan is not None
    assert guard.plan.resolved_plate_id == 15


async def test_a_row_whose_blob_was_swapped_under_its_intent_is_refused(
    db_session, tmp_path, printer_factory, monkeypatch, sessions
):
    """What the hash revision is FOR (routing v2).

    The intent is evidence about a specific set of bytes. Repointing the row at a
    different blob — a cross-model conversion, a clone built from a detached id —
    leaves an intent that decided the plate, the pins and the mapping for the
    OTHER file, and every reader resolves through ``queue_source_id``. Comparing
    the recorded hash is what notices; comparing the recorded blob **id** would not
    be enough, since SQLite hands a deleted row's id to the next INSERT.
    """
    from backend.app.schemas.print_queue import PrintQueueItemCreate
    from backend.app.services.filament_preflight import preflight_item
    from backend.app.services.filament_routing import RoutingDeferred
    from backend.app.services.queue_add import add_items_to_printer_queue

    source, printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    other_path = write_routing_3mf(tmp_path / "other.gcode.3mf", {15: PLATE_FILAMENTS}, model="P1P")
    other = LibraryFile(
        filename=other_path.name, file_path=str(other_path), file_size=other_path.stat().st_size, file_type="gcode"
    )
    db_session.add(other)
    await db_session.commit()

    items, _queue = await add_items_to_printer_queue(
        db_session, PrintQueueItemCreate(queue_id=queue.id, library_file_id=source.id, plate_id=15), None
    )
    item = items[0]
    assert await preflight_item(db_session, item, printer.id) is not None

    others, _queue = await add_items_to_printer_queue(
        db_session, PrintQueueItemCreate(queue_id=queue.id, library_file_id=other.id, plate_id=15), None
    )
    mine, theirs = (await blobs(db_session))[0], (await blobs(db_session))[1]
    assert mine.sha256 != theirs.sha256
    item.queue_source_id = theirs.id
    item.source_snapshot = others[0].source_snapshot
    await db_session.commit()

    with pytest.raises(RoutingDeferred) as refusal:
        await preflight_item(db_session, item, printer.id)
    assert refusal.value.reason == "source_changed"


async def test_a_routing_block_recorded_under_the_old_fingerprint_does_not_park_the_job(
    db_session, tmp_path, printer_factory, monkeypatch, sessions
):
    """The upgrade's one visible side effect, pinned as fail-open.

    ``runtime.blocked_revision`` is a memo — "this exact (source revision, policy,
    feed) triple already failed downstream, do not spend the attempt again" — laid
    on top of the real gates and read only AFTER the resolver has produced a
    complete plan. Routing v2 changed the fingerprint's shape (a list became a
    dict), so every recorded block stops matching. A stale memo must therefore mean
    "not blocked", never "blocked for ever": the job is re-evaluated once, and the
    next refusal records the block again in the new shape.
    """
    from backend.app.schemas.print_queue import PrintQueueItemCreate
    from backend.app.services.filament_preflight import preflight_item
    from backend.app.services.filament_routing import RoutingDeferred
    from backend.app.services.queue_add import add_items_to_printer_queue

    source, printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    items, _queue = await add_items_to_printer_queue(
        db_session, PrintQueueItemCreate(queue_id=queue.id, library_file_id=source.id, plate_id=15), None
    )
    item = items[0]
    stored = json.loads(item.filament_routing)
    stored["runtime"] = {"reason": "feed_settle_timeout", "blocked_revision": "a fingerprint of the old shape"}
    item.filament_routing = json.dumps(stored)
    await db_session.commit()

    guard = await preflight_item(db_session, item, printer.id)
    assert guard is not None and guard.plan is not None
    # And the memo still bites when it DOES match, so nothing was disarmed.
    stored["runtime"]["blocked_revision"] = guard.revision
    item.filament_routing = json.dumps(stored)
    await db_session.commit()
    with pytest.raises(RoutingDeferred) as refusal:
        await preflight_item(db_session, item, printer.id)
    assert refusal.value.reason == "feed_settle_timeout"


async def test_an_edit_of_a_snapshot_job_re_reads_the_snapshot(
    db_session, tmp_path, printer_factory, monkeypatch, sessions
):
    """``routing_update`` re-reads the source on any scope change.

    Its source used to be the original, so editing a queued job — a different
    plate, another printer, AMS off — stopped working the moment the library row
    was trashed or the share went away, which is the opposite of what a
    self-contained job promises. Here the row is written by the real add and then
    loses BOTH its library row and the file on disk.
    """
    from backend.app.schemas.print_queue import PrintQueueItemCreate
    from backend.app.services.queue_add import add_items_to_printer_queue

    source, _printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    await db_session.commit()
    items, _queue = await add_items_to_printer_queue(
        db_session,
        PrintQueueItemCreate(queue_id=queue.id, library_file_id=source.id, plate_id=15),
        None,
    )
    item = items[0]
    assert item.queue_source_id is not None
    item.library_file_id = None
    await db_session.delete(source)
    await db_session.commit()
    Path(source.file_path).unlink()

    changes = await routing_update(db_session, item, {"plate_id": 15, "use_ams": False}, filament_scope=None)

    assert changes["plate_id"] == 15
    assert changes["filament_routing"]
    assert json.loads(changes["filament_routing"])["resolved_plate_id"] == 15
    assert json.loads(changes["filament_routing"])["feed_policy"] == "external_only"
