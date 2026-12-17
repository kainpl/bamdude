"""A queued job's «remove from the library once it has started printing» (N07, upstream #3880).

The job stores the library file's incarnation its author agreed to remove (``cleanup_library_identity``), never a
flag or a path; the AutoQueue's promotion carries it to the printer's row. The dispatch removes that file only
once the printer accepted the print -- through the same seam as the Direct-Print flow -- and only while it is
still that file and its author still may delete it. The file's other jobs print from their own copy
(``queue_sources``). Everything here drives the real add, promotion, scheduler and runner; only device I/O is mocked.
"""

from __future__ import annotations

import hashlib
import logging
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from backend.app.core.config import settings
from backend.app.models.archive import PrintArchive
from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.group import Group
from backend.app.models.library import LibraryFile
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.product import Product, product_files
from backend.app.models.queue_source import STATE_READY, QueueSource
from backend.app.models.user import User
from backend.app.schemas.auto_queue import AutoQueueItemCreate
from backend.app.schemas.print_queue import PrintQueueItemCreate
from backend.app.services.library_identity import LibraryIdentity
from backend.tests.integration.queue_test_database import test_engine  # noqa: F401
from backend.tests.integration.test_dispatch_without_original import (  # noqa: F401 -- fixtures
    PLATE,
    _settle_without_production_pacing,
    a_library_source,
    an_archive_source,
    clean_spool_state,
    dispatch_mocks,
    drain,
    scheduler_with_captured_dispatch,
    sessions,
)
from backend.tests.integration.test_filament_routing_dispatch import setup_source

pytestmark = pytest.mark.integration


async def _author(db, name: str, permissions: list[str]) -> User:
    group = Group(name=f"grp-{name}", description="test", permissions=permissions)
    db.add(group)
    await db.flush()
    user = User(username=name, email=f"{name}@example.com", password_hash="x", role="user")
    user.groups.append(group)
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user


async def _managed_file(db, name: str, owner: User | None) -> LibraryFile:
    """A file in the library's own storage, which is what a removal deletes from."""
    managed = settings.library_dir / "files"
    managed.mkdir(parents=True, exist_ok=True)
    row = await a_library_source(db, managed, name=name)
    row.created_by_id = owner.id if owner is not None else None
    await db.commit()
    await db.refresh(row)
    return row


def _incarnation(row: LibraryFile) -> dict:
    return asdict(LibraryIdentity.capture(row))


# --------------------------------------------------------------------------- #
# What a queued job stores
# --------------------------------------------------------------------------- #


async def test_the_add_stores_the_files_incarnation_and_an_archive_stores_none(
    db_session, tmp_path, printer_factory, monkeypatch, sessions
):
    from backend.app.services.queue_add import add_items_to_printer_queue

    _unused, printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    source = await _managed_file(db_session, "bracket.gcode.3mf", None)
    archive = await an_archive_source(db_session, tmp_path, printer.id)

    asked, _queue = await add_items_to_printer_queue(
        db_session,
        PrintQueueItemCreate(
            queue_id=queue.id,
            library_file_id=source.id,
            plate_id=PLATE,
            quantity=2,
            cleanup_library_after_dispatch=True,
        ),
        None,
    )
    plain, _queue = await add_items_to_printer_queue(
        db_session, PrintQueueItemCreate(queue_id=queue.id, library_file_id=source.id, plate_id=PLATE), None
    )
    from_archive, _queue = await add_items_to_printer_queue(
        db_session,
        PrintQueueItemCreate(
            queue_id=queue.id, archive_id=archive.id, plate_id=PLATE, cleanup_library_after_dispatch=True
        ),
        None,
    )

    await db_session.refresh(source)
    assert [row.cleanup_library_identity for row in asked] == [_incarnation(source)] * 2
    assert [row.cleanup_library_identity for row in plain + from_archive] == [None, None]


async def test_run_next_stores_it_on_the_plates_that_asked(
    db_session, tmp_path, printer_factory, monkeypatch, sessions
):
    from backend.app.services.queue_add import add_next_block_to_printer_queue

    _unused, _printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    source = await _managed_file(db_session, "bracket.gcode.3mf", None)

    rows, _queue = await add_next_block_to_printer_queue(
        db_session,
        [
            PrintQueueItemCreate(
                queue_id=queue.id,
                library_file_id=source.id,
                plate_id=PLATE,
                enqueue_position="next",
                cleanup_library_after_dispatch=True,
            ),
            PrintQueueItemCreate(queue_id=queue.id, library_file_id=source.id, plate_id=PLATE, enqueue_position="next"),
        ],
        None,
    )

    await db_session.refresh(source)
    assert [row.cleanup_library_identity for row in rows] == [_incarnation(source), None]


async def test_the_autoqueue_stores_it_and_the_promotion_carries_it(
    db_session, tmp_path, printer_factory, monkeypatch, sessions
):
    from backend.app.services.auto_queue_add import add_items_to_auto_queue
    from backend.app.services.auto_queue_scheduler import AutoQueueScheduler

    await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    source = await _managed_file(db_session, "bracket.gcode.3mf", None)

    (auto,) = await add_items_to_auto_queue(
        db_session,
        AutoQueueItemCreate(
            library_file_id=source.id, plate_ids=[PLATE], target_model="P1P", cleanup_library_after_dispatch=True
        ),
        None,
    )

    @asynccontextmanager
    async def session():
        yield db_session

    monkeypatch.setattr("backend.app.services.auto_queue_scheduler.async_session", session)
    await AutoQueueScheduler().tick()

    await db_session.refresh(source)
    promoted = (await db_session.execute(select(PrintQueueItem))).scalars().one()
    assert auto.cleanup_library_identity == _incarnation(source)
    assert promoted.source_auto_item_id == auto.id
    assert promoted.cleanup_library_identity == _incarnation(source)


# --------------------------------------------------------------------------- #
# What the dispatch removes
# --------------------------------------------------------------------------- #


async def _queue_two(db, queue, source: LibraryFile, author: User | None) -> list[PrintQueueItem]:
    """Two copies of ``source`` whose author asked to remove it once it prints."""
    from backend.app.services.queue_add import add_items_to_printer_queue

    rows, _queue = await add_items_to_printer_queue(
        db,
        PrintQueueItemCreate(
            queue_id=queue.id,
            library_file_id=source.id,
            plate_id=PLATE,
            quantity=2,
            cleanup_library_after_dispatch=True,
        ),
        None,
    )
    for row in rows:
        row.created_by_id = author.id if author is not None else None
    await db.commit()
    return rows


async def _start_one(test_engine, monkeypatch) -> None:
    factory = async_sessionmaker(test_engine, expire_on_commit=False)
    dispatch_mocks(monkeypatch, factory)
    scheduler, spawned = scheduler_with_captured_dispatch(monkeypatch)
    assert await scheduler.check_queue() is True
    assert await drain(spawned) == 1


async def test_the_file_is_removed_once_the_printer_accepted_and_its_other_job_keeps_its_copy(
    db_session, test_engine, tmp_path, printer_factory, monkeypatch, sessions
):
    _unused, _printer, queue, mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    settings.archive_dir.mkdir(parents=True, exist_ok=True)
    author = await _author(db_session, "olena", ["library:delete_own"])
    source = await _managed_file(db_session, "bracket.gcode.3mf", author)
    source_id, path = source.id, Path(source.file_path)
    first_id, second_id = (row.id for row in await _queue_two(db_session, queue, source, author))

    await _start_one(test_engine, monkeypatch)

    mqtt._client.publish.assert_called_once()
    db_session.expire_all()
    assert await db_session.get(LibraryFile, source_id) is None
    assert not path.exists()
    first = await db_session.get(PrintQueueItem, first_id)
    second = await db_session.get(PrintQueueItem, second_id)
    assert first.status == "printing" and first.library_file_id is None
    archive = await db_session.get(PrintArchive, first.archive_id)
    assert archive is not None and (Path(settings.base_dir) / archive.file_path).is_file()
    # The other copy still waits, on its own bytes: the removal cancelled nothing.
    assert second.status == "pending" and second.library_file_id is None
    blob = await db_session.get(QueueSource, second.queue_source_id)
    assert blob is not None and blob.state == STATE_READY


@pytest.mark.parametrize(
    "case",
    [
        "file_changed",
        "right_taken_away",
        "author_disabled",
        "no_author",
        "another_persons_file",
        "a_product_prints_from_it",
        "in_the_trash",
    ],
)
async def test_nothing_is_removed_unless_it_is_still_that_file_and_its_author_may_delete_it(
    db_session, test_engine, tmp_path, printer_factory, monkeypatch, sessions, case
):
    _unused, _printer, queue, mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    settings.archive_dir.mkdir(parents=True, exist_ok=True)
    author = await _author(db_session, "olena", ["library:delete_own"])
    owner = await _author(db_session, "taras", []) if case == "another_persons_file" else author
    source = await _managed_file(db_session, "bracket.gcode.3mf", owner)
    source_id, path = source.id, Path(source.file_path)
    first_id = (await _queue_two(db_session, queue, source, None if case == "no_author" else author))[0].id
    if case == "file_changed":
        # A new version of the file under the same row: not the bytes its author agreed to remove.
        source.file_hash = hashlib.sha256(b"another version").hexdigest()
    if case == "right_taken_away":
        group = (await db_session.execute(select(Group).where(Group.name == "grp-olena"))).scalars().one()
        group.permissions = []
    if case == "a_product_prints_from_it":
        # Linked after the job was queued: the removal would take the product's plates with it.
        product = Product(name="Bracket")
        db_session.add(product)
        await db_session.flush()
        await db_session.execute(insert(product_files).values(product_id=product.id, library_file_id=source_id))
    if case == "in_the_trash":
        # Someone moved it to the trash meanwhile: it is theirs to restore or empty, not this job's to destroy.
        source.deleted_at = datetime.now(timezone.utc).replace(tzinfo=None)
    await db_session.commit()
    if case == "author_disabled":
        # Disabled once the print is on its way: the job still prints, the removal asks the account again.
        from backend.app.services import background_dispatch

        start = background_dispatch.BackgroundDispatchService._run_print_library_file

        async def disabled_meanwhile(self, job):
            async with sessions() as db:
                await db.execute(update(User).where(User.id == author.id).values(is_active=False))
                await db.commit()
            return await start(self, job)

        monkeypatch.setattr(
            background_dispatch.BackgroundDispatchService, "_run_print_library_file", disabled_meanwhile
        )

    await _start_one(test_engine, monkeypatch)

    mqtt._client.publish.assert_called_once()
    db_session.expire_all()
    assert await db_session.get(LibraryFile, source_id) is not None
    assert path.exists()
    # A removal that does not happen leaves the printing job named on its file (review r1 #4).
    first = await db_session.get(PrintQueueItem, first_id)
    assert (first.status, first.library_file_id) == ("printing", source_id)


async def test_an_id_that_names_another_file_now_removes_nothing_and_frees_the_job(
    db_session, test_engine, tmp_path, printer_factory, monkeypatch, sessions
):
    """The id the job names is another row now (a legacy raw deletion reused it): that file stays, and the
    accepted claim stops naming it -- its own start proof owns that detach."""
    _unused, _printer, queue, mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    settings.archive_dir.mkdir(parents=True, exist_ok=True)
    author = await _author(db_session, "olena", ["library:delete_all"])
    source = await _managed_file(db_session, "bracket.gcode.3mf", author)
    source_id, path = source.id, Path(source.file_path)
    first_id = (await _queue_two(db_session, queue, source, author))[0].id
    source.recovery_identity = "the-next-row"
    await db_session.commit()

    await _start_one(test_engine, monkeypatch)

    mqtt._client.publish.assert_called_once()
    db_session.expire_all()
    assert await db_session.get(LibraryFile, source_id) is not None
    assert path.exists()
    first = await db_session.get(PrintQueueItem, first_id)
    assert (first.status, first.library_file_id) == ("printing", None)


async def test_a_direct_print_with_no_one_behind_it_removes_nothing(
    db_session, test_engine, tmp_path, printer_factory, monkeypatch, sessions
):
    """The Direct-Print flow's removal is a delayed write too: asked again of whoever printed, and of no one it is
    refused."""
    _unused, printer, _queue, mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    settings.archive_dir.mkdir(parents=True, exist_ok=True)
    source = await _managed_file(db_session, "transient.gcode.3mf", None)
    source_id, path = source.id, Path(source.file_path)
    service = dispatch_mocks(monkeypatch, async_sessionmaker(test_engine, expire_on_commit=False))

    await service.dispatch_print_library_file(
        file_id=source_id,
        filename=source.filename,
        printer_id=printer.id,
        printer_name=printer.name,
        options={"plate_id": PLATE},
        requested_by_user_id=None,
        requested_by_username=None,
        cleanup_library_after_dispatch=True,
    )
    job = service._queued_jobs[0]
    await service._run_active_job(job)

    assert job.outcome["success"] is True, job.outcome
    mqtt._client.publish.assert_called_once()
    db_session.expire_all()
    assert await db_session.get(LibraryFile, source_id) is not None
    assert path.exists()
    claim = await db_session.get(PrintQueueItem, job.queue_item_id)
    assert claim.library_file_id == source_id


async def test_the_author_is_asked_in_the_transaction_that_deletes(
    db_session, test_engine, tmp_path, printer_factory, monkeypatch, sessions
):
    """The recheck holds the author's account guard through the delete (review r1 #3, r2 #4): the guard is taken in
    the very transaction that purges the row, never in one committed before it."""
    from backend.app.core import auth_lifetime
    from backend.app.services.library_trash import library_trash_service

    _unused, _printer, queue, mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    settings.archive_dir.mkdir(parents=True, exist_ok=True)
    author = await _author(db_session, "olena", ["library:delete_own"])
    source = await _managed_file(db_session, "bracket.gcode.3mf", author)
    source_id = source.id
    await _queue_two(db_session, queue, source, author)
    seen: dict[str, object] = {}
    guard, purge = auth_lifetime.guard_accounts, library_trash_service.purge_rows

    async def guarded(session, accounts, *args, **kwargs):
        held = await guard(session, accounts, *args, **kwargs)
        seen["guard"] = session.sync_session.get_transaction()  # the transaction its proof was taken in
        return held

    async def purged(session, *args, **kwargs):
        seen["purge"] = session.sync_session.get_transaction()
        return await purge(session, *args, **kwargs)

    monkeypatch.setattr(auth_lifetime, "guard_accounts", guarded)
    monkeypatch.setattr(library_trash_service, "purge_rows", purged)

    await _start_one(test_engine, monkeypatch)

    mqtt._client.publish.assert_called_once()
    db_session.expire_all()
    assert await db_session.get(LibraryFile, source_id) is None
    assert seen["guard"] is not None and seen["guard"] is seen["purge"]


async def test_a_refusal_of_the_deleting_plan_leaves_the_file_and_is_no_dispatch_error(
    db_session, test_engine, tmp_path, printer_factory, monkeypatch, sessions, caplog
):
    """The plan's own refusal (the file changed under it, a product being edited) is an outcome of the removal: the
    file and the job's link stay, and the dispatch logs no failure (review r2, out of scope 6)."""
    from fastapi import HTTPException

    from backend.app.services.library_trash import library_trash_service

    _unused, _printer, queue, mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    settings.archive_dir.mkdir(parents=True, exist_ok=True)
    author = await _author(db_session, "olena", ["library:delete_all"])
    source = await _managed_file(db_session, "bracket.gcode.3mf", author)
    source_id, path = source.id, Path(source.file_path)
    first_id = (await _queue_two(db_session, queue, source, author))[0].id

    async def refused(*_args, **_kwargs):
        raise HTTPException(409, {"error": "source_changed", "message": "changed"})

    monkeypatch.setattr(library_trash_service, "purge_rows", refused)
    caplog.set_level(logging.INFO, logger="backend.app.services.background_dispatch")

    await _start_one(test_engine, monkeypatch)

    mqtt._client.publish.assert_called_once()
    db_session.expire_all()
    assert await db_session.get(LibraryFile, source_id) is not None
    assert path.exists()
    first = await db_session.get(PrintQueueItem, first_id)
    assert (first.status, first.library_file_id) == ("printing", source_id)
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR and "cleanup" in r.getMessage()]
    assert any("stays" in r.getMessage() for r in caplog.records)


def test_the_version_wizard_drops_it_when_it_moves_a_job_onto_other_bytes():
    """«Remove once it prints» was of the bytes the job leaves (review r1 #2): a moved job removes nothing."""
    from types import SimpleNamespace

    from backend.app.services import version_migration

    move = SimpleNamespace(new_plate=PLATE, fits=True, table="print_queue", recomputed={})
    target, source = SimpleNamespace(id=2), SimpleNamespace(id=3)
    printer_row = PrintQueueItem(library_file_id=1, cleanup_library_identity={"id": 1})
    auto_row = AutoQueueItem(library_file_id=1, cleanup_library_identity={"id": 1}, target_model="P1P")
    requirements = SimpleNamespace(used_filaments=[], print_time_seconds=60, model="P1P")

    version_migration._move_printer_row(printer_row, move, target, source, {"v": 1}, None)
    version_migration._move_auto_row(auto_row, move, target, source, {"v": 1}, requirements)

    assert (printer_row.library_file_id, printer_row.cleanup_library_identity) == (2, None)
    assert (auto_row.library_file_id, auto_row.cleanup_library_identity) == (2, None)


async def test_a_rebalanced_job_forgets_the_file_it_left(monkeypatch):
    """A rebalance moves an AutoQueue job onto another model's file: the removal was of the file it left."""
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from backend.app.services import queue_rebalance

    monkeypatch.setattr(queue_rebalance.queue_sources, "snapshot_for", lambda receipt, blob: {"v": 1})
    item = AutoQueueItem(library_file_id=1, cleanup_library_identity={"id": 1}, target_model="P1P")
    requirements = SimpleNamespace(resolved_plate_id=PLATE, used_filaments=[], print_time_seconds=60)

    await queue_rebalance._write_group(
        SimpleNamespace(flush=AsyncMock()),
        item,
        None,
        SimpleNamespace(id=2),
        requirements,
        SimpleNamespace(receipt=None),
        SimpleNamespace(id=3),
        companions=None,
        batch_id=None,
        from_model="P1P",
        to_model="X1C",
        now=datetime.now(timezone.utc),
    )

    assert (item.library_file_id, item.cleanup_library_identity) == (2, None)
