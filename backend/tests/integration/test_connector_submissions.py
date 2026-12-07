"""A connector operation publishes each entry once, and its receipt is the proof (OrcaBamDude spec r2 §7-8, C1-C3).

Driven through the real queue writers, so the receipt is claimed and recorded inside the very publication that
creates the jobs. What is pinned here:
- an entry publishes exactly ``quantity`` jobs, and running the operation again creates none;
- the same operation with other content is a conflict, another server's operation is refused;
- a printer whose id was reused, a key whose id was reused, a key restricted to other printers and an AutoQueue
  entry from a restricted key all publish nothing;
- bytes that are not the uploaded ones publish nothing;
- cancellation fences only unpublished entries;
- a writer that raised after its commit leaves the entry published, read back from the database.
"""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.core import auth, database
from backend.app.core.auth_lifetime import capture_key
from backend.app.models.api_key import APIKey
from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.connector_submission import ConnectorSubmissionEntry
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer import Printer
from backend.app.models.user import User
from backend.app.schemas.connector import SubmissionCreate
from backend.app.services import connector_submissions as cs, queue_sources
from backend.app.services.library_delete_scope import library_delete_scope
from backend.app.services.library_identity import LibraryIdentity
from backend.tests.auth_helpers import bind_test_key
from backend.tests.integration.test_filament_routing_dispatch import setup_source

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


@pytest.fixture(autouse=True)
def _clean_spool_state():
    queue_sources._reset_state()
    yield
    queue_sources._reset_state()


@pytest.fixture
def sessions(test_engine, monkeypatch):
    factory = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database, "async_session", factory)
    return factory


@pytest.fixture
async def farm(db_session, tmp_path, printer_factory, monkeypatch, sessions):
    source, printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    sha = hashlib.sha256(Path(source.file_path).read_bytes()).hexdigest()
    _raw, key_hash, prefix = auth.generate_api_key()
    owner = User(username="connector-owner", password_hash="unused", role="admin", is_active=True)
    db_session.add(owner)
    await db_session.flush()
    key = await bind_test_key(
        db_session,
        APIKey(name="orca", key_hash=key_hash, key_prefix=prefix, enabled=True, can_queue=True, can_read_status=True),
        owner,
    )
    db_session.add(key)
    await db_session.commit()
    actor = cs.ConnectorActor(
        key_id=key.id, key_identity=key.connector_identity, owner_id=owner.id, capture=capture_key(key)
    )
    async with sessions() as db:
        server_id, epoch = await cs.server_identity(db)
    return {
        "source": source,
        "sha": sha,
        "printer": printer,
        "queue": queue,
        "key": key,
        "actor": actor,
        "server_id": server_id,
        "epoch": epoch,
    }


def _printer_entry(farm, **overrides):
    entry = {
        "entry_id": str(uuid.uuid4()),
        "plate_id": 15,
        "quantity": 2,
        "target": {
            "kind": "printer",
            "printer_id": farm["printer"].id,
            "printer_identity": farm["printer"].connector_identity,
        },
        "action": "queue_manual",
    }
    entry.update(overrides)
    return entry


def _body(farm, *entries, **overrides) -> SubmissionCreate:
    body = {
        "protocol_version": 1,
        "operation_id": str(uuid.uuid4()),
        "server_id": farm["server_id"],
        "storage_epoch": farm["epoch"],
        "library_file_id": farm["source"].id,
        "source_sha256": farm["sha"],
        "entries": list(entries) or [_printer_entry(farm)],
    }
    body.update(overrides)
    return SubmissionCreate.model_validate(body)


async def _count(sessions, model) -> int:
    async with sessions() as db:
        return await db.scalar(select(func.count()).select_from(model))


async def _submit(farm, body):
    registered = await cs.register(farm["actor"], body)
    await cs.run(registered.submission_id, farm["actor"])
    return await cs.result(farm["actor"], body.operation_id)


async def test_an_entry_publishes_its_quantity_and_the_receipt_names_the_jobs(farm, sessions):
    result = await _submit(farm, _body(farm))

    assert result.state == "complete"
    [entry] = result.entries
    assert entry.state == "published" and len(entry.queue_item_ids) == 2 and entry.auto_item_ids == []
    async with sessions() as db:
        items = (await db.execute(select(PrintQueueItem))).scalars().all()
        receipt = await db.scalar(select(ConnectorSubmissionEntry.published_receipt))
    assert sorted(i.id for i in items) == sorted(entry.queue_item_ids)
    assert all(i.manual_start and not i.execute_swap_macros for i in items)
    assert receipt["source_sha256"] == farm["sha"] and receipt["target"]["printer_id"] == farm["printer"].id
    # The receipt names each job by its immutable identity too: a later reader follows that, never the id.
    by_id = {i.id: i.recovery_identity for i in items}
    assert receipt["jobs"] == [
        {"kind": "queue", "id": job_id, "identity": by_id[job_id]} for job_id in entry.queue_item_ids
    ]
    assert all(job["identity"] for job in receipt["jobs"])


async def test_running_a_published_operation_again_creates_no_job(farm, sessions):
    body = _body(farm)
    registered = await cs.register(farm["actor"], body)
    await cs.run(registered.submission_id, farm["actor"])
    again = await cs.register(farm["actor"], body)
    await cs.run(again.submission_id, farm["actor"])

    assert again.submission_id == registered.submission_id and not again.created
    assert await _count(sessions, PrintQueueItem) == 2


async def test_a_retryable_entry_that_published_meanwhile_is_not_published_twice(farm, sessions):
    body = _body(farm)
    registered = await cs.register(farm["actor"], body)
    await cs.run(registered.submission_id, farm["actor"])
    # A stale coordinator believes the entry failed: the receipt still decides.
    async with sessions() as db:
        await db.execute(update(ConnectorSubmissionEntry).values(state="retryable_failure"))
        await db.commit()
    await cs.run(registered.submission_id, farm["actor"])

    assert await _count(sessions, PrintQueueItem) == 2
    assert (await cs.result(farm["actor"], body.operation_id)).state == "complete"


async def test_the_same_operation_with_other_content_is_a_conflict(farm, sessions):
    body = _body(farm)
    await cs.register(farm["actor"], body)
    changed = _body(farm, _printer_entry(farm, quantity=3), operation_id=body.operation_id)

    with pytest.raises(cs.ConnectorRefusal) as refused:
        await cs.register(farm["actor"], changed)
    assert refused.value.code == "operation_conflict"


async def test_an_operation_made_for_another_server_is_refused(farm):
    with pytest.raises(cs.ConnectorRefusal) as refused:
        await cs.register(farm["actor"], _body(farm, server_id=str(uuid.uuid4())))
    assert refused.value.code == "context_changed"


async def test_a_printer_whose_id_was_reused_receives_nothing(farm, sessions):
    entry = _printer_entry(farm)
    entry["target"]["printer_identity"] = str(uuid.uuid4())

    result = await _submit(farm, _body(farm, entry))

    assert result.state == "rejected" and result.entries[0].error.error == "printer_not_found"
    assert await _count(sessions, PrintQueueItem) == 0


async def test_a_key_whose_id_was_reused_is_not_the_actor(farm, sessions):
    body = _body(farm)
    registered = await cs.register(farm["actor"], body)
    async with sessions() as db:
        await db.execute(update(APIKey).where(APIKey.id == farm["key"].id).values(connector_identity=str(uuid.uuid4())))
        await db.commit()

    await cs.run(registered.submission_id, farm["actor"])

    async with sessions() as db:
        state, code = (
            await db.execute(select(ConnectorSubmissionEntry.state, ConnectorSubmissionEntry.error_code))
        ).one()
    assert (state, code) == ("rejected", "invalid_key")
    assert await _count(sessions, PrintQueueItem) == 0


async def test_a_disabled_key_publishes_nothing(farm, sessions):
    body = _body(farm)
    registered = await cs.register(farm["actor"], body)
    async with sessions() as db:
        await db.execute(update(APIKey).where(APIKey.id == farm["key"].id).values(enabled=False))
        await db.commit()

    await cs.run(registered.submission_id, farm["actor"])

    result = await cs.result(farm["actor"], body.operation_id)
    assert result.entries[0].state == "rejected" and result.entries[0].error.error == "invalid_key"
    assert await _count(sessions, PrintQueueItem) == 0


async def test_a_key_restricted_to_other_printers_publishes_nothing(farm, sessions):
    async with sessions() as db:
        await db.execute(
            update(APIKey).where(APIKey.id == farm["key"].id).values(printer_ids=[farm["printer"].id + 99])
        )
        await db.commit()

    result = await _submit(farm, _body(farm))

    assert result.entries[0].error.error == "printer_scope"
    assert await _count(sessions, PrintQueueItem) == 0


async def test_an_auto_entry_publishes_into_the_auto_queue(farm, sessions):
    entry = {
        "entry_id": str(uuid.uuid4()),
        "plate_id": 15,
        "quantity": 3,
        "target": {"kind": "auto", "target_model": "P1P"},
        "action": "queue_asap",
    }

    result = await _submit(farm, _body(farm, entry))

    assert result.state == "complete" and len(result.entries[0].auto_item_ids) == 3
    assert await _count(sessions, AutoQueueItem) == 3 and await _count(sessions, PrintQueueItem) == 0
    async with sessions() as db:
        rows = {r.id: r.recovery_identity for r in (await db.execute(select(AutoQueueItem))).scalars().all()}
        receipt = await db.scalar(select(ConnectorSubmissionEntry.published_receipt))
    assert receipt["jobs"] == [
        {"kind": "auto", "id": job_id, "identity": rows[job_id]} for job_id in result.entries[0].auto_item_ids
    ]
    assert len({job["identity"] for job in receipt["jobs"]}) == 3


async def test_an_auto_entry_without_a_model_takes_the_one_the_file_was_sliced_for(farm, sessions):
    """The plugin's export-folder send names no model: the AutoQueue's writer reads it from the captured file, as it
    does for a person's AutoQueue add. The fixture's 3MF is sliced for C11, a P1P."""
    entry = {
        "entry_id": str(uuid.uuid4()),
        "plate_id": 15,
        "quantity": 1,
        "target": {"kind": "auto"},
        "action": "queue_asap",
    }

    result = await _submit(farm, _body(farm, entry))

    assert result.state == "complete" and len(result.entries[0].auto_item_ids) == 1
    async with sessions() as db:
        row = (await db.execute(select(AutoQueueItem))).scalar_one()
    assert row.target_model == "P1P"


async def test_an_auto_target_that_names_a_model_names_a_real_one():
    """Leaving the model out is allowed; an empty one is still a refusal, never "any model"."""
    with pytest.raises(ValueError):
        SubmissionCreate.model_validate(
            {
                "protocol_version": 1,
                "operation_id": str(uuid.uuid4()),
                "server_id": "s",
                "storage_epoch": "e",
                "library_file_id": 1,
                "source_sha256": "0" * 64,
                "entries": [
                    {
                        "entry_id": str(uuid.uuid4()),
                        "plate_id": 1,
                        "target": {"kind": "auto", "target_model": ""},
                        "action": "queue_asap",
                    }
                ],
            }
        )


async def test_the_plugins_options_reach_an_auto_queue_job_as_its_slicer_choices(farm, sessions):
    """G03 D2: a router row's option columns are inert -- promotion writes the key owner's saved profile --
    so the options ticked in the plugin were dropped for an AutoQueue target. They travel as the row's
    ``slicer_options`` (m243), which the assignment lays over the profile."""
    entry = {
        "entry_id": str(uuid.uuid4()),
        "plate_id": 15,
        "quantity": 1,
        "target": {"kind": "auto", "target_model": "P1P"},
        "action": "queue_asap",
        "options": {"bed_levelling": "off", "flow_cali": "on", "timelapse": True, "layer_inspect": True},
    }

    result = await _submit(farm, _body(farm, entry))

    assert result.state == "complete"
    async with sessions() as db:
        row = (await db.execute(select(AutoQueueItem))).scalar_one()
    assert row.slicer_options == {
        "bed_levelling": "off",
        "flow_cali": "on",
        "timelapse": True,
        "layer_inspect": True,
        # Forced off, as for a printer target: nothing the plugin did not offer.
        "execute_swap_macros": False,
        "swap_macro_events": None,
        "gcode_injection": False,
    }


async def test_a_printer_entry_writes_no_slicer_choices_of_its_own(farm, sessions):
    """The printer target takes the options on its own columns; ``slicer_options`` is the router's seam."""
    assert cs._auto_slicer_options(_printer_entry(farm, options={"timelapse": True})) is None


async def test_a_restricted_key_cannot_use_the_auto_queue(farm, sessions):
    async with sessions() as db:
        await db.execute(update(APIKey).where(APIKey.id == farm["key"].id).values(printer_ids=[farm["printer"].id]))
        await db.commit()
    entry = {
        "entry_id": str(uuid.uuid4()),
        "plate_id": 15,
        "target": {"kind": "auto", "target_model": "P1P"},
        "action": "queue_asap",
    }

    result = await _submit(farm, _body(farm, entry))

    assert result.entries[0].error.error == "auto_requires_unrestricted_key"
    assert await _count(sessions, AutoQueueItem) == 0


async def test_bytes_other_than_the_uploaded_ones_publish_nothing(farm, sessions):
    result = await _submit(farm, _body(farm, source_sha256="0" * 64))

    assert result.entries[0].error.error == "source_changed"
    assert await _count(sessions, PrintQueueItem) == 0


async def test_cancel_fences_unpublished_entries_only(farm, sessions):
    first, second = _printer_entry(farm, quantity=1), _printer_entry(farm, quantity=1)
    body = _body(farm, first, second)
    registered = await cs.register(farm["actor"], body)
    # Publish only the first entry, then cancel.
    async with sessions() as db:
        await db.execute(
            update(ConnectorSubmissionEntry)
            .where(ConnectorSubmissionEntry.entry_id == second["entry_id"])
            .values(state="preparing")
        )
        await db.commit()
    await cs.run(registered.submission_id, farm["actor"])
    await cs.cancel(registered.proof)
    await cs.run(registered.submission_id, farm["actor"])

    result = await cs.result(farm["actor"], body.operation_id)
    assert [e.state for e in result.entries] == ["published", "cancelled"]
    assert result.state == "partial"
    assert await _count(sessions, PrintQueueItem) == 1
    async with sessions() as db:
        stored = dict(
            (await db.execute(select(ConnectorSubmissionEntry.entry_id, ConnectorSubmissionEntry.state))).all()
        )
    assert stored == {first["entry_id"]: "published", second["entry_id"]: "cancelled"}


async def test_a_foreign_key_sees_no_operation_and_cannot_cancel_it(farm):
    body = _body(farm)
    await cs.register(farm["actor"], body)
    stranger = cs.ConnectorActor(key_id=farm["key"].id, key_identity=str(uuid.uuid4()), owner_id=None)

    assert await cs.result(stranger, body.operation_id) is None
    # A cancel is addressed by a proof of ownership, and a foreign key gets none: the same 404 as a missing one.
    with pytest.raises(cs.ConnectorRefusal) as refused:
        await cs.prove_own(stranger, body.operation_id, None, None)
    assert (refused.value.status, refused.value.code) == (404, "operation_not_found")


async def test_a_writer_that_raised_after_its_commit_leaves_the_entry_published(farm, sessions, monkeypatch):
    real_commit = AsyncSession.commit
    state = {"armed": True}

    async def commit_then_raise(self):
        await real_commit(self)
        published = await self.scalar(
            select(func.count())
            .select_from(ConnectorSubmissionEntry)
            .where(ConnectorSubmissionEntry.published_receipt.is_not(None))
        )
        if state["armed"] and published:
            state["armed"] = False
            raise ConnectionResetError("the commit's answer was lost")

    monkeypatch.setattr(AsyncSession, "commit", commit_then_raise)
    body = _body(farm)
    registered = await cs.register(farm["actor"], body)
    await cs.run(registered.submission_id, farm["actor"])
    monkeypatch.setattr(AsyncSession, "commit", real_commit)
    await cs.run(registered.submission_id, farm["actor"])

    assert not state["armed"]
    result = await cs.result(farm["actor"], body.operation_id)
    assert result.state == "complete"
    assert await _count(sessions, PrintQueueItem) == 2


async def test_an_archived_printer_receives_nothing(farm, sessions):
    async with sessions() as db:
        await db.execute(update(Printer).where(Printer.id == farm["printer"].id).values(archived=True))
        await db.commit()

    result = await _submit(farm, _body(farm))

    assert result.entries[0].error.error == "printer_not_found"
    assert await _count(sessions, PrintQueueItem) == 0


async def _backdate(sessions, days):
    from datetime import datetime, timedelta, timezone

    from backend.app.models.connector_submission import ConnectorSubmission

    async with sessions() as db:
        await db.execute(
            update(ConnectorSubmission).values(
                created_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)
            )
        )
        await db.commit()


async def test_a_finished_operation_compacts_to_a_tombstone_that_still_answers(farm, sessions):
    from backend.app.models.connector_submission import ConnectorSubmission

    body = _body(farm)
    before = await _submit(farm, body)
    await _backdate(sessions, cs.FULL_RETENTION_DAYS + 1)

    assert await cs.compact() == 1
    assert await cs.compact() == 0

    after = await cs.result(farm["actor"], body.operation_id)
    assert after.entries == before.entries and after.state == "complete"
    async with sessions() as db:
        manifest = (await db.execute(select(ConnectorSubmission.manifest))).scalar_one()
    assert manifest["compacted"] and "options" not in manifest["entries"][0]
    assert manifest["entries"][0]["target"]["printer_id"] == farm["printer"].id
    replay = await cs.register(farm["actor"], body)
    assert not replay.created
    with pytest.raises(cs.ConnectorRefusal) as refused:
        await cs.ensure_resumable(replay.proof)
    assert refused.value.status == 410 and refused.value.code == "receipt_compacted"
    await cs.run(replay.submission_id, farm["actor"])
    assert await _count(sessions, PrintQueueItem) == 2


async def test_an_operation_with_work_left_keeps_its_full_record(farm, sessions):
    body = _body(farm)
    await cs.register(farm["actor"], body)
    await _backdate(sessions, cs.FULL_RETENTION_DAYS + 1)

    assert await cs.compact() == 0
    await cs.ensure_resumable((await cs.register(farm["actor"], body)).proof)


async def test_a_recent_operation_is_not_compacted(farm, sessions):
    await _submit(farm, _body(farm))

    assert await cs.compact() == 0


@pytest.mark.parametrize("helper", ["works", "raises"])
async def test_only_a_fresh_publication_announces_and_a_failed_announcement_changes_nothing(
    farm, sessions, monkeypatch, helper
):
    # Plan r2 AC54 (A3): the printer-queue announcement goes once, after the fresh commit; a replay and a read send
    # nothing; a helper that fails leaves the receipt and the jobs as they were.
    from backend.app.services import queue_add_effects

    calls = []

    async def announce(item, queue):
        calls.append((item.id, queue.id))
        if helper == "raises":
            raise RuntimeError("notification channel down")

    monkeypatch.setattr(queue_add_effects, "announce_printer_queue_add", announce)
    body = _body(farm)
    registered = await cs.register(farm["actor"], body)
    await cs.run(registered.submission_id, farm["actor"])
    first = await cs.result(farm["actor"], body.operation_id)

    again = await cs.register(farm["actor"], body)
    await cs.run(again.submission_id, farm["actor"])
    second = await cs.result(farm["actor"], body.operation_id)

    assert len(calls) == 1
    assert first.entries[0].state == second.entries[0].state == "published"
    assert first.entries[0].queue_item_ids == second.entries[0].queue_item_ids
    assert await _count(sessions, PrintQueueItem) == len(first.entries[0].queue_item_ids)


async def test_a_key_that_lost_its_read_scope_publishes_nothing_for_a_printer_or_the_auto_queue(farm, sessions):
    # Plan r2 AC46 (B2): publication re-reads the key on its own session; library:read_all is the key's
    # can_read_status, so a key that lost it is refused for every entry, printer and AutoQueue alike.
    auto = {
        "entry_id": str(uuid.uuid4()),
        "plate_id": 15,
        "target": {"kind": "auto", "target_model": "P1P"},
        "action": "queue_asap",
    }
    body = _body(farm, _printer_entry(farm), auto)
    registered = await cs.register(farm["actor"], body)
    async with sessions() as db:
        await db.execute(update(APIKey).where(APIKey.id == farm["key"].id).values(can_read_status=False))
        await db.commit()

    await cs.run(registered.submission_id, farm["actor"])

    result = await cs.result(farm["actor"], body.operation_id)
    assert [e.state for e in result.entries] == ["rejected", "rejected"]
    assert {e.error.error for e in result.entries} == {"permission_denied"}
    assert await _count(sessions, PrintQueueItem) == 0 and await _count(sessions, AutoQueueItem) == 0


async def test_publication_never_asks_the_key_resolver_that_writes_last_used(farm, sessions, monkeypatch):
    # Plan r2 AC46 (B2): the resolver writes last_used through a session of its own and would wait on our own
    # SQLite writer inside a publication; the publication must decide on its own session only.
    async def trap(*args, **kwargs):
        raise AssertionError("the key resolver was called inside a publication")

    monkeypatch.setattr(auth, "resolve_api_key_authority", trap)
    body = _body(farm)
    registered = await cs.register(farm["actor"], body)
    await cs.run(registered.submission_id, farm["actor"])

    result = await cs.result(farm["actor"], body.operation_id)
    assert result.entries[0].state == "published"


async def test_a_print_for_a_busy_paused_queue_is_appended_and_the_queue_stays_as_it_was(farm, sessions):
    # Plan r2 AC04: "print when the queue allows" to a printer that is printing and whose queue is paused files the
    # jobs at the end; the queue's pause and status, the running job and the waiting one are left as they were.
    from backend.app.models.printer_queue import PrinterQueue

    first = await _submit(farm, _body(farm, _printer_entry(farm, action="queue_asap")))
    running_id, waiting_id = sorted(first.entries[0].queue_item_ids)
    async with sessions() as db:
        await db.execute(update(PrintQueueItem).where(PrintQueueItem.id == running_id).values(status="printing"))
        await db.execute(
            update(PrinterQueue)
            .where(PrinterQueue.id == farm["queue"].id)
            .values(is_paused=True, status="printing", current_item_id=running_id)
        )
        await db.commit()
        before = {r.id: (r.status, r.position) for r in (await db.execute(select(PrintQueueItem))).scalars()}

    second = await _submit(farm, _body(farm, _printer_entry(farm, action="queue_asap")))

    new_ids = set(second.entries[0].queue_item_ids)
    async with sessions() as db:
        queue = await db.get(PrinterQueue, farm["queue"].id)
        rows = {r.id: (r.status, r.position) for r in (await db.execute(select(PrintQueueItem))).scalars()}
    assert (queue.is_paused, queue.status, queue.current_item_id) == (True, "printing", running_id)
    assert {i: rows[i] for i in before} == before
    assert len(new_ids) == 2 and all(rows[i][0] == "pending" for i in new_ids)
    assert min(rows[i][1] for i in new_ids) > rows[waiting_id][1]


async def test_a_published_job_keeps_its_bytes_and_its_receipt_after_the_library_file_is_purged(farm, sessions):
    # Plan r2 AC21: the connector's jobs own a captured copy; purging the library file afterwards unhooks them and
    # nothing else -- the jobs wait with their bytes, and the operation still answers with the same jobs.
    from backend.app.core.config import settings
    from backend.app.models.library import LibraryFile
    from backend.app.models.queue_source import QueueSource
    from backend.app.services.library_trash import library_trash_service

    body = _body(farm, _printer_entry(farm, action="queue_asap"))
    published = await _submit(farm, body)
    ids = sorted(published.entries[0].queue_item_ids)
    async with sessions() as db:
        file = await db.get(LibraryFile, farm["source"].id)
        async with library_delete_scope(db, [LibraryIdentity.capture(file)]):
            if await library_trash_service.trash_or_purge(db, file):
                await library_trash_service.purge_rows(db, file)
            await db.commit()
        from backend.app.services.library_delete_cleanup import finish

        await finish(db)

    async with sessions() as db:
        assert await db.get(LibraryFile, farm["source"].id) is None
        jobs = [await db.get(PrintQueueItem, i) for i in ids]
        assert all(j is not None and j.status == "pending" and j.library_file_id is None for j in jobs)
        sources = {j.queue_source_id for j in jobs}
        assert len(sources) == 1 and None not in sources
        blob = await db.get(QueueSource, sources.pop())
        assert blob.state == "ready" and (Path(settings.base_dir) / blob.relative_path).is_file()
    again = await cs.result(farm["actor"], body.operation_id)
    assert again.state == "complete" and sorted(again.entries[0].queue_item_ids) == ids
