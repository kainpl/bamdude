"""Duplicate a job: a printing one into its own queue, a waiting AutoQueue one into the AutoQueue (G02 N11).

Upstream #3441 / #3440 duplicate queued and printing jobs. Ours already cloned a waiting printer-queue
row; what these pin is the rest: a copy of a print that is running -- a job that owns its bytes never
takes the run's own archive with it (it would become the plate gate's row once the run ends), an
external print names it as its only source (A27, TA40) -- and the AutoQueue's own Clone.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import func, select, update

from backend.app.core import database
from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer import Printer
from backend.tests.integration.test_filament_routing_dispatch import setup_source

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

STARTED = datetime(2026, 12, 14, 9, 0, 0)


async def _count(model) -> int:
    async with database.async_session() as db:
        return await db.scalar(select(func.count()).select_from(model))


async def _row(model, row_id):
    async with database.async_session() as db:
        return await db.get(model, row_id)


async def _printing_job(client, db_session, tmp_path, printer_factory, archive_factory, monkeypatch):
    """A captured printer-queue job from a library file, now printing: its link re-pointed to the run's archive."""
    source, printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    created = await client.post("/api/v1/queue/", json={"queue_id": queue.id, "library_file_id": source.id})
    assert created.status_code == 200, created.text
    item_id = created.json()["id"]
    run = await archive_factory(printer.id, status="printing")
    async with database.async_session() as db:
        await db.execute(
            update(PrintQueueItem)
            .where(PrintQueueItem.id == item_id)
            .values(status="printing", archive_id=run.id, started_at=STARTED)
        )
        await db.commit()
    return source.id, printer.id, queue.id, run.id, item_id


class TestAPrintingJob:
    async def test_its_copy_waits_at_the_end_of_its_queue_naming_the_original_not_the_run(
        self, committing_client, db_session, tmp_path, printer_factory, archive_factory, monkeypatch
    ):
        source_id, printer_id, queue_id, run_id, item_id = await _printing_job(
            committing_client, db_session, tmp_path, printer_factory, archive_factory, monkeypatch
        )
        response = await committing_client.post(f"/api/v1/queue/{item_id}/clone")
        assert response.status_code == 200, response.text
        copy = await _row(PrintQueueItem, response.json()["id"])
        original = await _row(PrintQueueItem, item_id)

        assert (copy.queue_id, copy.status, copy.started_at) == (queue_id, "pending", None)
        assert copy.queue_source_id == original.queue_source_id
        assert (copy.archive_id, copy.library_file_id) == (None, source_id)
        assert (original.status, original.archive_id) == ("printing", run_id)

    async def test_once_the_run_ends_its_copy_is_not_the_plate_gates_row(
        self, committing_client, db_session, tmp_path, printer_factory, archive_factory, monkeypatch
    ):
        """The run's archive on a waiting row of the same printer is what the plate gate reads as its own row
        put back in the queue (plate_hold.plate_gate_owner_predicate): a copy must not carry it."""
        from backend.app.services.plate_hold import plate_gate_owner_ids

        _source, printer_id, _queue, run_id, item_id = await _printing_job(
            committing_client, db_session, tmp_path, printer_factory, archive_factory, monkeypatch
        )
        copy_id = (await committing_client.post(f"/api/v1/queue/{item_id}/clone")).json()["id"]
        async with database.async_session() as db:
            await db.execute(update(PrintQueueItem).where(PrintQueueItem.id == item_id).values(status="completed"))
            await db.execute(
                update(Printer)
                .where(Printer.id == printer_id)
                .values(awaiting_plate_clear=True, awaiting_plate_clear_archive_id=run_id)
            )
            await db.commit()
            assert await plate_gate_owner_ids(db, [item_id, copy_id]) == {item_id}

    async def test_an_external_prints_copy_names_its_run_as_the_source(
        self, committing_client, db_session, printer_factory, archive_factory
    ):
        """No captured bytes, no library file: its only source is the run's archive, and the copy prints that."""
        from backend.app.models.printer_queue import PrinterQueue

        printer = await printer_factory()
        db_session.add(PrinterQueue(id=printer.id, printer_id=printer.id))
        run = await archive_factory(printer.id, status="printing")
        row = PrintQueueItem(
            queue_id=printer.id,
            queue_source_id=None,
            source_snapshot=None,
            archive_id=run.id,
            status="printing",
            position=0,
            started_at=STARTED,
        )
        db_session.add(row)
        await db_session.commit()

        response = await committing_client.post(f"/api/v1/queue/{row.id}/clone")

        assert response.status_code == 200, response.text
        copy = await _row(PrintQueueItem, response.json()["id"])
        assert (copy.status, copy.started_at, copy.archive_id) == ("pending", None, run.id)


class TestTheAutoQueueClone:
    async def _waiting_job(self, client, db_session, tmp_path, printer_factory, monkeypatch, **body):
        source, _printer, _queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
        created = await client.post("/api/v1/auto-queue/", json={"library_file_id": source.id, **body})
        assert created.status_code == 200, created.text
        return source.id, created.json()["id"]

    async def test_the_copy_waits_last_with_the_same_bytes_and_choices(
        self, committing_client, db_session, tmp_path, printer_factory, monkeypatch
    ):
        source_id, job_id = await self._waiting_job(
            committing_client,
            db_session,
            tmp_path,
            printer_factory,
            monkeypatch,
            force_color_match=True,
            timelapse=True,
            manual_start=True,
            quantity=2,
        )
        response = await committing_client.post(f"/api/v1/auto-queue/{job_id}/clone")
        assert response.status_code == 200, response.text
        copy = await _row(AutoQueueItem, response.json()["id"])
        job = await _row(AutoQueueItem, job_id)

        assert copy.id != job.id and copy.recovery_identity != job.recovery_identity
        assert copy.status == "pending"
        async with database.async_session() as db:
            last = await db.scalar(select(func.max(AutoQueueItem.position)).where(AutoQueueItem.id != copy.id))
        assert copy.position == last + 1
        assert copy.queue_source_id == job.queue_source_id
        assert (copy.archive_id, copy.library_file_id) == (None, source_id)
        assert (copy.force_color_match, copy.timelapse, copy.manual_start) == (True, True, True)
        assert (copy.target_model, copy.plate_id, copy.batch_id) == (job.target_model, job.plate_id, job.batch_id)
        assert copy.swap_declaration_identity != job.swap_declaration_identity

    async def test_a_job_no_longer_waiting_is_refused(
        self, committing_client, db_session, tmp_path, printer_factory, monkeypatch
    ):
        _source, job_id = await self._waiting_job(committing_client, db_session, tmp_path, printer_factory, monkeypatch)
        async with database.async_session() as db:
            await db.execute(update(AutoQueueItem).where(AutoQueueItem.id == job_id).values(status="failed"))
            await db.commit()

        response = await committing_client.post(f"/api/v1/auto-queue/{job_id}/clone")

        assert response.status_code == 409, response.text
        assert response.json()["detail"]["error"] == "auto_item_not_waiting"
        assert await _count(AutoQueueItem) == 1

    async def test_a_missing_job_is_not_found(self, committing_client):
        assert (await committing_client.post("/api/v1/auto-queue/987654/clone")).status_code == 404
