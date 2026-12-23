"""Park, return, repair, settle and the printer sweep (spec reprint-from-printer-storage §2, §5–§8).

The card is a dict behind the FTP wrappers the service calls; the file guard runs for real on a
fresh IDLE observation.
"""

from types import SimpleNamespace

import pytest

from backend.app import main
from backend.app.core import database
from backend.app.models.printer import Printer
from backend.app.services import bambu_ftp, printer_file_guard as guard, printer_file_reuse as reuse
from backend.app.services.printer_file_reuse import PARKED, STAGED, STARTED
from backend.tests.integration.printer_file_doubles import FakeCard, FakeTunnel

OURS = "c" * 64
SHA = "a" * 64


class RefusingGate:
    """A dispatch ``_FileGate`` whose guard refuses ``refuse`` (and remembers it)."""

    def __init__(self, printer_id, refuse=()):
        self.printer_id = printer_id
        self.refuse = set(refuse)
        self.refused = None

    def __call__(self, path):
        def check():
            if self.refused is not None or path in self.refuse:
                self.refused = self.refused or "expected_print"
                return False
            return guard.file_refusal(self.printer_id, path) is None

        return check


@pytest.fixture
def idle(monkeypatch):
    state = SimpleNamespace(connected=True, state="IDLE", gcode_file=None, subtask_name=None)
    monkeypatch.setattr(guard.printer_manager, "peek_status", lambda _: (state, 1.0, False))
    monkeypatch.setattr(main, "expected_print_archive", lambda *_a, **_k: None)
    monkeypatch.setattr(main, "printer_has_expected_print", lambda *_a, **_k: False)
    reuse._locks.clear()
    reuse._reservations.clear()
    yield state
    reuse._reservations.clear()


@pytest.fixture
async def card(test_engine, printer_factory, idle, monkeypatch):
    fake = FakeCard()
    monkeypatch.setattr(bambu_ftp, "list_files_checked_async", fake.list_checked)
    monkeypatch.setattr(bambu_ftp, "rename_file_async", fake.rename)
    monkeypatch.setattr(bambu_ftp, "delete_file_async", fake.delete)
    printer = await printer_factory(cleanup_after_print=True)
    target = reuse.PrinterFiles.for_printer(printer, "external")
    return SimpleNamespace(
        printer=printer,
        fake=fake,
        target=target,
        gate=lambda path: guard.may_delete(printer.id, path),
    )


async def _set_cleanup(printer_id, value):
    async with database.async_session() as s:
        printer = await s.get(Printer, printer_id)
        printer.cleanup_after_print = value
        await s.commit()


async def uploaded(card, *, archive_id=5, size=100, content=OURS, proof=True) -> int:
    """Our own upload of /Cube.3mf: the obligation, the STOR, the baseline."""
    async with reuse.upload_obligation(
        card.target,
        name="Cube.3mf",
        job_archive_id=archive_id,
        archive_identity=f"id-{archive_id}",
        source_hash=SHA,
        content_hash=content,
    ) as ob:
        card.fake.put("/Cube.3mf", size=size)
    if proof:
        assert await ob.prove(size)
    return ob.record_id


async def parked(card, **kw) -> int:
    rid = await uploaded(card, **kw)
    async with reuse.printer_lock(card.printer.id, timeout=None):
        assert await reuse.park(card.target, rid, gate=card.gate, keep_unproven=True) == "parked"
    return rid


async def take(card, *, content=OURS, gate=None, archive_id=9):
    return await reuse.take_for_dispatch(
        card.target,
        name="Cube.3mf",
        job_archive_id=archive_id,
        archive_identity=f"id-{archive_id}",
        source_hash=SHA,
        content_hash=content,
        gate=gate or card.gate,
    )


async def test_reuse_after_park_renames_back_and_uploads_nothing(card):
    rid = await parked(card)
    assert set(card.fake.files) == {"/cache/Cube.3mf"}
    assert await take(card) == rid
    assert set(card.fake.files) == {"/Cube.3mf"}
    record = await reuse.load(rid)
    assert (record.path, record.state, record.archive_id, record.moving_to) == ("/Cube.3mf", STAGED, 9, None)


async def test_studio_send_between_end_and_park_voids_the_proof(card):
    rid = await uploaded(card)
    card.fake.put("/Cube.3mf", size=120)  # BambuStudio «Send» of another file under our name
    async with reuse.printer_lock(card.printer.id, timeout=None):
        assert await reuse.park(card.target, rid, gate=card.gate, keep_unproven=True) == "parked"
    record = await reuse.load(rid)
    assert record.proof_void and record.path == "/cache/Cube.3mf"
    assert await take(card) is None
    assert set(card.fake.files) == {"/cache/Cube.3mf"}


async def test_other_options_other_bytes_upload(card):
    rid = await parked(card)
    assert await take(card, content="d" * 64) is None
    record = await reuse.load(rid)
    assert (record.path, record.state, record.proof_void) == ("/cache/Cube.3mf", PARKED, False)


async def test_a_failed_listing_does_not_void(card):
    rid = await parked(card)
    card.fake.unreadable = {"/cache"}
    assert await take(card) is None
    assert not (await reuse.load(rid)).proof_void
    assert not card.fake.renames()[1:]


async def test_rename_between_two_listings_is_found_in_cache(card):
    rid = await uploaded(card)
    card.fake.files["/cache/Cube.3mf"] = card.fake.files.pop("/Cube.3mf")  # a cleanup without our record
    assert await take(card) == rid
    assert set(card.fake.files) == {"/Cube.3mf"}
    assert (await reuse.load(rid)).state == STAGED


async def test_a_lost_write_ahead_cancels_its_rename(card, monkeypatch):
    rid = await parked(card)
    real = reuse.cas

    async def losing(record_id, *, expect, **values):
        if values.get("moving_to") == "/Cube.3mf":
            return False
        return await real(record_id, expect=expect, **values)

    monkeypatch.setattr(reuse, "cas", losing)
    before = len(card.fake.renames())
    assert await take(card) is None
    assert len(card.fake.renames()) == before
    record = await reuse.load(rid)
    assert (record.path, record.moving_to, record.archive_id) == ("/cache/Cube.3mf", None, 5)


@pytest.mark.parametrize(
    ("outcome", "path", "state"), [("error_after_move", "/Cube.3mf", STAGED), ("error", "/cache/Cube.3mf", PARKED)]
)
async def test_unknown_rename_outcome_repairs_at_once(card, outcome, path, state):
    rid = await parked(card)
    card.fake.rename_outcome = outcome
    assert await take(card) is None
    record = await reuse.load(rid)
    assert (record.path, record.state, record.moving_to) == (path, state, None)


async def test_a_guard_refusal_clears_moving_to_and_returns_none(card):
    rid = await parked(card)
    gate = RefusingGate(card.printer.id, refuse={"/Cube.3mf"})
    assert await take(card, gate=gate) is None
    assert gate.refused
    assert set(card.fake.files) == {"/cache/Cube.3mf"}
    record = await reuse.load(rid)
    assert (record.path, record.state, record.moving_to, record.archive_id) == ("/cache/Cube.3mf", PARKED, None, 5)


@pytest.mark.parametrize("started", [False, True])
async def test_settle_unstarted_parks_proven_and_deletes_unproven(card, started):
    rid = await uploaded(card)
    if started:
        assert await reuse.cas(rid, expect={"state": STAGED}, state=STARTED)
    await reuse.settle_unstarted(card.target, record_id=rid, gate=card.gate)
    record = await reuse.load(rid)
    assert (record.path, record.state) == ("/cache/Cube.3mf", PARKED)

    card.fake.files.clear()
    other = await uploaded(card, archive_id=6, proof=False)
    await reuse.settle_unstarted(card.target, record_id=other, gate=card.gate)
    assert "/Cube.3mf" not in card.fake.files
    assert await reuse.load(other) is None


async def test_failed_park_deletes(card):
    rid = await uploaded(card)
    card.fake.rename_outcome = "error"
    async with reuse.printer_lock(card.printer.id, timeout=None):
        assert await reuse.park(card.target, rid, gate=card.gate, keep_unproven=False) == "deleted"
    assert card.fake.files == {}
    assert await reuse.load(rid) is None


async def test_sweep_skips_a_locked_printer(card):
    rid = await uploaded(card)
    async with reuse.printer_lock(card.printer.id, timeout=None):
        await reuse.sweep_printer(card.printer.id)
    assert set(card.fake.files) == {"/Cube.3mf"}
    assert (await reuse.load(rid)).state == STAGED


async def test_sweep_leaves_a_started_record_without_proof(card):
    rid = await uploaded(card)
    assert await reuse.cas(rid, expect={"state": STAGED}, state=STARTED)
    await reuse.sweep_printer(card.printer.id)
    assert set(card.fake.files) == {"/Cube.3mf"}
    assert (await reuse.load(rid)).state == STARTED


async def test_sweep_parks_a_staged_record_after_a_crash(card):
    rid = await uploaded(card)
    await reuse.sweep_printer(card.printer.id)
    record = await reuse.load(rid)
    assert (record.path, record.state) == ("/cache/Cube.3mf", PARKED)
    assert set(card.fake.files) == {"/cache/Cube.3mf"}


async def test_sweep_ends_a_proven_run_as_after_a_print(card):
    rid = await uploaded(card)
    assert await reuse.cas(rid, expect={"state": STAGED}, state=STARTED)
    await reuse.note_live_end(card.printer.id, 5)
    await reuse.sweep_printer(card.printer.id)  # delete mode, nothing holds it
    assert card.fake.files == {}
    assert await reuse.load(rid) is None


@pytest.mark.parametrize("delete_mode", [True, False])
async def test_sweep_deletes_an_unheld_parked_file_in_delete_mode_only(card, delete_mode):
    rid = await parked(card)
    await _set_cleanup(card.printer.id, delete_mode)
    await reuse.sweep_printer(card.printer.id)
    if delete_mode:
        assert card.fake.files == {}
        assert await reuse.load(rid) is None
    else:
        assert set(card.fake.files) == {"/cache/Cube.3mf"}
        assert (await reuse.load(rid)).state == PARKED


async def test_sweep_waits_for_a_reservation(card):
    rid = await uploaded(card)
    reuse.reserve(card.printer.id, "Other.3mf", 77)
    await reuse.sweep_printer(card.printer.id)
    assert (await reuse.load(rid)).state == STAGED


async def test_a_record_whose_file_is_gone_goes(card):
    rid = await parked(card)
    card.fake.files.clear()
    await reuse.sweep_printer(card.printer.id)  # delete mode: it lists before it deletes
    assert await reuse.load(rid) is None


async def test_spawn_sweep_runs_one_task_per_printer(card):
    await uploaded(card)
    reuse.spawn_sweep(card.printer.id)
    task = reuse._idle_tasks[card.printer.id]
    reuse.spawn_sweep(card.printer.id)
    assert reuse._idle_tasks[card.printer.id] is task
    await task
    assert card.printer.id not in reuse._idle_tasks
    assert set(card.fake.files) == {"/cache/Cube.3mf"}


async def test_schedule_sweeps_picks_printers_with_work(card):
    await uploaded(card)
    assert await reuse.printers_with_work() == [card.printer.id]
    await reuse.sweep_printer(card.printer.id)
    await _set_cleanup(card.printer.id, False)
    assert await reuse.printers_with_work() == []  # parked, kept on purpose


async def test_deleting_a_parked_file_takes_its_print_parameters_file(card):
    """Review: the .bbl the park neutralised goes with the file, never left behind in /cache."""
    rid = await parked(card)
    card.fake.put("/cache/1_Cube.bbl")
    card.fake.put("/cache/1_Cube2.bbl")  # another file's
    async with reuse.printer_lock(card.printer.id, timeout=None):
        assert await reuse.delete_owned(card.target, rid, gate=card.gate)
    assert set(card.fake.files) == {"/cache/1_Cube2.bbl"}


async def test_a_repair_keeps_moving_to_while_the_cache_copy_stays(card):
    """Review: a /cache copy whose delete did not go through keeps its record, and the next repair retries."""
    rid = await uploaded(card)
    await reuse.cas(rid, expect={}, moving_to="/cache/Cube.3mf")
    card.fake.put("/cache/Cube.3mf")
    refusing = RefusingGate(card.printer.id, refuse={"/cache/Cube.3mf"})
    async with reuse.printer_lock(card.printer.id, timeout=None):
        await reuse.repair(card.target, rid, gate=refusing)
    record = await reuse.load(rid)
    assert record.moving_to == "/cache/Cube.3mf" and "/cache/Cube.3mf" in card.fake.files
    async with reuse.printer_lock(card.printer.id, timeout=None):
        await reuse.repair(card.target, rid, gate=card.gate)
    record = await reuse.load(rid)
    assert (record.path, record.moving_to, record.proof_void) == ("/Cube.3mf", None, True)
    assert "/cache/Cube.3mf" not in card.fake.files


async def test_the_uploads_repair_may_clear_its_own_reserved_name(card):
    """Review: the obligation's repair asks the guard as the dispatch does -- its own reservation is its own."""
    rid = await uploaded(card, archive_id=4)
    await reuse.cas(rid, expect={}, moving_to="/cache/Cube.3mf")
    card.fake.put("/cache/Cube.3mf")
    reuse.reserve(card.printer.id, "Cube.3mf", 5)
    async with reuse.upload_obligation(
        card.target, name="Cube.3mf", job_archive_id=5, archive_identity="id-5", source_hash=SHA, content_hash=OURS
    ):
        pass
    assert "/cache/Cube.3mf" not in card.fake.files


def _why(caplog) -> list[str]:
    return [m.split(" – ", 1)[1] for m in (r.getMessage() for r in caplog.records) if " is uploaded for archive " in m]


@pytest.mark.parametrize(
    "case, reason",
    [
        ("first", "no earlier upload of ours"),
        ("other_bytes", "holds other bytes"),
        ("unproven", "could not be confirmed"),
        ("gone", "no longer there"),
        ("gone_from_root", "no longer there"),
        ("changed", "is not the one we uploaded: 120 bytes"),
        ("voided", "no longer trusted"),
        ("no_listing", "did not list its files"),
    ],
)
async def test_every_upload_says_why_once(card, caplog, case, reason):
    if case in ("unproven", "gone_from_root"):
        await uploaded(card, proof=case != "unproven")
    elif case != "first":
        await parked(card)
    if case in ("gone", "gone_from_root"):
        card.fake.files.clear()
    elif case in ("changed", "voided"):
        card.fake.put("/cache/Cube.3mf", size=120)
    elif case == "no_listing":
        card.fake.unreadable = {"/cache"}
    if case == "voided":
        assert await take(card) is None
    caplog.clear()
    with caplog.at_level("INFO", logger=reuse.logger.name):
        assert await take(card, content="d" * 64 if case == "other_bytes" else OURS) is None
    assert len(_why(caplog)) == 1 and reason in _why(caplog)[0]


async def test_a_reuse_and_a_guard_refusal_name_no_upload(card, caplog):
    await parked(card)
    with caplog.at_level("INFO", logger=reuse.logger.name):
        assert await take(card, gate=RefusingGate(card.printer.id, refuse={"/Cube.3mf"})) is None
        assert await take(card) is not None
    assert _why(caplog) == []


async def test_internal_storage_reuse_in_place(test_engine, printer_factory, idle):
    printer = await printer_factory()
    tunnel = FakeTunnel()
    target = reuse.PrinterFiles(
        printer.id, "internal", printer.ip_address, printer.access_code, printer.model, None, tunnel
    )
    gate = lambda path: guard.may_delete(printer.id, path)  # noqa: E731
    async with reuse.upload_obligation(
        target, name="Cube.3mf", job_archive_id=5, archive_identity="id-5", source_hash=SHA, content_hash=OURS
    ) as ob:
        tunnel.put("Cube.3mf")
    assert await ob.prove(100)
    await reuse.settle_unstarted(target, record_id=ob.record_id, gate=gate)
    assert (await reuse.load(ob.record_id)).state == PARKED
    assert "Cube.3mf" in tunnel.files
    rid = await reuse.take_for_dispatch(
        target,
        name="Cube.3mf",
        job_archive_id=9,
        archive_identity="id-9",
        source_hash=SHA,
        content_hash=OURS,
        gate=gate,
    )
    assert rid == ob.record_id
    record = await reuse.load(rid)
    assert (record.path, record.state, record.archive_id) == ("/Cube.3mf", STAGED, 9)
    assert tunnel.deleted == []
