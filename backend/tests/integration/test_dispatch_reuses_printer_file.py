"""A dispatch reuses our bytes already on the printer before it uploads (spec reprint-from-printer-storage §5, §6).

Every run goes through the real runner with the card faked (``printer_file_doubles.FakeCard``). The
parked file is seeded at the moment the runner asks for it: the name and the bytes it hashes are
the runner's own.
"""

from __future__ import annotations

import hashlib

import pytest
from sqlalchemy import select

from backend.app.core import database
from backend.app.models.archive import PrintArchive
from backend.app.models.printer import Printer
from backend.app.models.printer_file_record import PrinterFileRecord
from backend.app.services import dispatch_phase, printer_file_guard, printer_file_reuse as reuse
from backend.app.services.background_dispatch import (
    RESPONSE_STALLED,
    DispatchNotStarted,
    PrintCommandRejectedError,
    UploadFailed,
)
from backend.app.services.filament_routing import RoutingDeferred
from backend.app.services.printer_file_reuse import PARKED, STARTED
from backend.tests.integration.printer_file_doubles import NOW, FakeCard
from backend.tests.integration.test_reprint_creates_new_archive import run_reprint


@pytest.fixture(autouse=True)
def _clean():
    reuse._locks.clear()
    reuse._reservations.clear()
    yield
    reuse._reservations.clear()


async def _records():
    async with database.async_session() as s:
        return (await s.execute(select(PrinterFileRecord).order_by(PrinterFileRecord.id))).scalars().all()


def seed(monkeypatch, card, *, where="cache", size=None, archive_id=None, before=None, after=None):
    """At the runner's take: our own earlier upload of the same bytes lies parked (or still in the root)."""
    real = reuse.take_for_dispatch
    seen = {}

    async def seeded(target, *, name, content_hash, **kw):
        path = reuse.cache_path(name) if where == "cache" else reuse.root_path(name)
        rid = await reuse.write_upload_obligation(
            target.printer_id,
            target.storage,
            path,
            archive_id=archive_id or 4242,
            archive_identity="id-old",
            source_hash="s" * 64,
            content_hash=content_hash,
        )
        state = PARKED if where == "cache" else reuse.ENDED
        await reuse.cas(
            rid, expect={}, state=state, proof_size=100, proof_mtime=NOW, proof_mtime_quality="year_inferred"
        )
        card.put(path, size=size or 100)
        seen.update(record_id=rid, name=name, content_hash=content_hash, printer_id=target.printer_id)
        if before is not None:
            before(target, name)
        result = await real(target, name=name, content_hash=content_hash, **kw)
        seen["taken"] = result
        if after is not None:
            after()
        if seen.get("after_async") is not None:
            await seen["after_async"]()
        return result

    monkeypatch.setattr(reuse, "take_for_dispatch", seeded)
    return seen


async def go(db_session, test_engine, tmp_path, monkeypatch, printer_factory, **kw):
    return await run_reprint(db_session, test_engine, tmp_path, monkeypatch, printer_factory, **kw)


async def test_a_reprint_of_parked_bytes_sends_no_stor(db_session, test_engine, tmp_path, monkeypatch, printer_factory):
    card = FakeCard()
    seen = seed(monkeypatch, card)
    ran = await go(db_session, test_engine, tmp_path, monkeypatch, printer_factory, card=card)
    assert seen["taken"] == seen["record_id"]
    assert ran["upload"].await_count == 0
    assert f"/{seen['name']}" in card.files and reuse.cache_path(seen["name"]) not in card.files
    kwargs = ran["start"].call_args.kwargs
    archive = await db_session.get(PrintArchive, ran["job"].execution_archive_id)
    local = tmp_path / archive.file_path
    assert kwargs["file_md5"] == hashlib.md5(local.read_bytes(), usedforsecurity=False).hexdigest()
    [record] = await _records()
    assert (record.path, record.state, record.archive_id) == (f"/{seen['name']}", STARTED, archive.id)


async def test_message_says_no_upload(db_session, test_engine, tmp_path, monkeypatch, printer_factory):
    card = FakeCard()
    seed(monkeypatch, card)
    ran = await go(db_session, test_engine, tmp_path, monkeypatch, printer_factory, card=card)
    messages = [call.args[1] for call in ran["message"].await_args_list]
    assert any("no upload needed" in m and "–" in m for m in messages), messages
    assert not any(m.startswith("Uploading") for m in messages)


async def test_a_failed_proof_falls_back_to_the_upload(db_session, test_engine, tmp_path, monkeypatch, printer_factory):
    card = FakeCard()
    seen = seed(monkeypatch, card, size=120)  # something else lies under our name now
    ran = await go(db_session, test_engine, tmp_path, monkeypatch, printer_factory, card=card)
    assert seen["taken"] is None
    assert ran["upload"].await_count == 1
    stale, fresh = await _records()
    # The parked row lost its proof; its file went with the runner's /cache sweep, and the next
    # listing or the sweep drops the row.
    assert (stale.path, stale.proof_void) == (reuse.cache_path(seen["name"]), True)
    assert (fresh.path, fresh.state) == (f"/{seen['name']}", STARTED)
    assert fresh.proof_size is not None  # the new upload's own baseline


async def test_a_guard_refusal_ends_the_job_as_today(db_session, test_engine, tmp_path, monkeypatch, printer_factory):
    card = FakeCard()
    seen = seed(monkeypatch, card, before=lambda target, name: reuse.reserve(target.printer_id, name, 999))
    doubles: dict = {}
    with pytest.raises(UploadFailed):
        await go(db_session, test_engine, tmp_path, monkeypatch, printer_factory, card=card, doubles=doubles)
    assert doubles["upload"].await_count == 0
    assert set(card.files) == {reuse.cache_path(seen["name"])}  # the RENAME was refused before its command


async def test_started_is_written_in_the_sending_transaction(
    db_session, test_engine, tmp_path, monkeypatch, printer_factory
):
    card = FakeCard()
    order: list = []
    real_advance, real_started = dispatch_phase.advance, reuse.mark_started

    async def advance(db, archive_id, to, **kw):
        order.append(("advance", to, id(db)))
        return await real_advance(db, archive_id, to, **kw)

    async def started(db, **kw):
        order.append(("started", id(db)))
        return await real_started(db, **kw)

    monkeypatch.setattr(dispatch_phase, "advance", advance)
    monkeypatch.setattr(reuse, "mark_started", started)

    def publish(*_a, **_kw):
        order.append(("publish",))
        return True

    await go(db_session, test_engine, tmp_path, monkeypatch, printer_factory, card=card, start_returns=publish)
    sending = next(i for i, e in enumerate(order) if e[:2] == ("advance", dispatch_phase.SENDING))
    assert order[sending + 1] == ("started", order[sending][2])
    assert order[sending + 2] == ("publish",)


async def test_send_start_false_parks_in_finally(db_session, test_engine, tmp_path, monkeypatch, printer_factory):
    card = FakeCard()
    with pytest.raises(RoutingDeferred):
        await go(db_session, test_engine, tmp_path, monkeypatch, printer_factory, card=card, start_returns=False)
    [record] = await _records()
    assert (record.state, record.path) == (PARKED, reuse.cache_path(record.path))
    assert set(card.files) == {record.path}


async def test_routing_deferred_parks_in_finally(db_session, test_engine, tmp_path, monkeypatch, printer_factory):
    card = FakeCard()

    def refuse(*_a, **_kw):
        raise RoutingDeferred("filament_missing")

    with pytest.raises(RoutingDeferred):
        await go(db_session, test_engine, tmp_path, monkeypatch, printer_factory, card=card, start_returns=refuse)
    [record] = await _records()
    assert record.state == PARKED and record.path.startswith("/cache/")


async def test_cancel_after_return_parks(db_session, test_engine, tmp_path, monkeypatch, printer_factory):
    from backend.app.services.background_dispatch import DispatchJobCancelled

    card = FakeCard()
    doubles: dict = {}
    seen = seed(monkeypatch, card, after=lambda: doubles["service"]._cancel_requested_job_ids.add(1))
    with pytest.raises(DispatchJobCancelled):
        await go(db_session, test_engine, tmp_path, monkeypatch, printer_factory, card=card, doubles=doubles)
    assert seen["taken"] == seen["record_id"]
    assert set(card.files) == {reuse.cache_path(seen["name"])}
    [record] = await _records()
    assert record.state == PARKED


async def test_unacknowledged_start_leaves_the_file(db_session, test_engine, tmp_path, monkeypatch, printer_factory):
    card = FakeCard()
    with pytest.raises(Exception):  # noqa: B017 -- the runner's own «did not start» verdict
        await go(
            db_session, test_engine, tmp_path, monkeypatch, printer_factory, card=card, response="no_acknowledgement"
        )
    [record] = await _records()
    assert record.state == STARTED and not record.path.startswith("/cache/")
    assert record.path in card.files
    assert not record.proof_void  # silence is no verdict on the bytes: the printer may still start them


@pytest.mark.parametrize(
    "answer",
    [RESPONSE_STALLED, PrintCommandRejectedError("the printer refused the command")],
    ids=["stalled", "rejected"],
)
async def test_bytes_the_printer_refused_to_start_are_never_reused(
    db_session, test_engine, tmp_path, monkeypatch, printer_factory, answer
):
    """Review: a reused file the printer will not start is uploaded afresh next time, not taken again."""
    card = FakeCard()
    seen = seed(monkeypatch, card)
    with pytest.raises((DispatchNotStarted, PrintCommandRejectedError)):
        await go(db_session, test_engine, tmp_path, monkeypatch, printer_factory, card=card, response=answer)
    record = await reuse.load(seen["record_id"])
    assert record.proof_void is True


async def test_an_upload_the_guard_refused_leaves_no_obligation(
    db_session, test_engine, tmp_path, monkeypatch, printer_factory
):
    """Review: a STOR the guard refused wrote nothing; the file under the name is someone else's to keep."""
    card = FakeCard()
    real = reuse.write_upload_obligation

    async def then_a_foreign_start(printer_id, storage, path, **kw):
        rid = await real(printer_id, storage, path, **kw)
        card.put(path, size=7)  # a same-named print started from the screen while we waited
        reuse.reserve(printer_id, path.lstrip("/"), 999)
        return rid

    monkeypatch.setattr(reuse, "write_upload_obligation", then_a_foreign_start)
    with pytest.raises(UploadFailed):
        await go(db_session, test_engine, tmp_path, monkeypatch, printer_factory, card=card)
    assert await _records() == []
    [foreign] = [path for path in card.files if not path.startswith("/cache/")]
    assert card.files[foreign]["size"] == 7  # the same-named print's file stays, and no record names it


async def test_take_in_place_when_the_previous_cleanup_lags(
    db_session, test_engine, tmp_path, monkeypatch, printer_factory
):
    card = FakeCard()
    seen = seed(monkeypatch, card, where="root", archive_id=4242)
    previous: dict = {}

    async def previous_cleanup():
        # N's cleanup comes now, while N+1 holds the name: it writes nothing and moves nothing.
        root = reuse.root_path(seen["name"])
        async with database.async_session() as s:
            printer = await s.get(Printer, seen["printer_id"])
        previous["outcome"] = await reuse.settle_after_print(
            printer,
            seen["record_id"],
            archive_id=4242,
            archive_identity="id-old",
            gate=lambda path: printer_file_guard.may_delete(seen["printer_id"], path),
            delete_mode=True,
            timeout=1,
        )
        previous["refusal"] = printer_file_guard.file_refusal(seen["printer_id"], root)

    seen["after_async"] = previous_cleanup
    ran = await go(db_session, test_engine, tmp_path, monkeypatch, printer_factory, card=card)
    assert seen["taken"] == seen["record_id"]
    assert ran["upload"].await_count == 0 and not card.renames()
    assert previous["outcome"] == "not_ours"
    assert previous["refusal"] is not None  # its RENAME or delete of the root file is refused
    assert not card.renames() and f"/{seen['name']}" in card.files
    [record] = await _records()
    assert record.archive_id == ran["job"].execution_archive_id
    async with database.async_session() as s:
        assert await reuse.record_for_archive(s, ran["printer_id"], 4242, "id-old") is None


async def test_library_runner_reuses_too(db_session, test_engine, tmp_path, monkeypatch, printer_factory):
    card = FakeCard()
    seen = seed(monkeypatch, card)
    ran = await go(db_session, test_engine, tmp_path, monkeypatch, printer_factory, card=card, from_library=True)
    assert seen["taken"] == seen["record_id"]
    assert ran["upload"].await_count == 0


async def test_obligation_failure_falls_back_to_todays_cleanup(
    db_session, test_engine, tmp_path, monkeypatch, printer_factory
):
    card = FakeCard()

    async def broken(*_a, **_k):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(reuse, "write_upload_obligation", broken)
    doubles: dict = {}
    with pytest.raises(RoutingDeferred):
        await go(
            db_session,
            test_engine,
            tmp_path,
            monkeypatch,
            printer_factory,
            card=card,
            start_returns=False,
            doubles=doubles,
        )
    assert doubles["upload"].await_count == 1
    assert card.files == {}  # today's delete of the file that never started
    assert await _records() == []
